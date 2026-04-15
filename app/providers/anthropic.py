"""Provider Anthropic Claude — tier premium com visão multimodal nativa.

Introduzido na Fase 1 do LLM Router (abr/2026). Complementa o ``AzureProvider``
(Foundry cascade, tier ``standard``) oferecendo análise visual direta de
imagens (TIFF/PNG/JPG) via Claude Opus 4.6. Usado principalmente para:

- ``POST /api/schemas/suggest?model_tier=premium`` — sugestão com vision
- ``POST /api/schemas/train`` — bootstrap multi-imagem de novos tipos de documento
- ``POST /api/schemas/{name}/refine`` — refino de schema existente com novos exemplares

O provider **não** substitui o pipeline de extração textual (OCR → LLM) que
continua sendo a rota padrão e barata via ``AzureProvider``. É uma capacidade
premium, opt-in, com custo adicional transparente (headers ``X-Cost-Estimate-USD``
e body ``estimated_cost_usd``).

Autenticação via ``ANTHROPIC_API_KEY`` (env). Se ausente, construtor lança
``RuntimeError`` — o router deve checar ``is_available()`` antes de rotear
premium.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
from typing import Any, Optional

from app.providers.base import ExtractionResult

logger = logging.getLogger(__name__)


DEFAULT_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-opus-4-6")
DEFAULT_MAX_TOKENS = int(os.getenv("ANTHROPIC_MAX_TOKENS", "8192"))
DEFAULT_TIMEOUT_S = int(os.getenv("ANTHROPIC_TIMEOUT_S", "300"))


def is_available() -> bool:
    """Indica se ``ANTHROPIC_API_KEY`` está definida e a lib está instalada."""
    if not os.getenv("ANTHROPIC_API_KEY", "").strip():
        return False
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    return True


_SUGGEST_SYSTEM_PROMPT = """Você é um analista sênior de documentos. Seu trabalho é
examinar imagens de documentos e produzir um **schema profissional de extração**
que será usado para processar futuras imagens similares.

Para cada análise, você deve:

1. **Observar visualmente** o documento: identificar cabeçalho/timbre, zonas de
   conteúdo, tabelas, campos estruturados, carimbos, assinaturas, totais.
2. **Extrair campos reutilizáveis**: liste todos os campos que aparecem de forma
   consistente entre exemplares — não invente campos que não existem nas imagens.
3. **Separar campos obrigatórios vs opcionais**: required = presente em ≥80% dos
   exemplares analisados; optional = presente em minoria ou apenas em variantes.
4. **Detectar classification_hints**: frases-chave visíveis no cabeçalho/timbre
   que sirvam para classificar automaticamente documentos desse tipo (exemplo:
   "GUIA DE SP/SADT", "NOTA FISCAL DE SERVIÇO"). Evite palavras genéricas.
5. **Marcar is_health**: True apenas se o documento contém códigos TUSS/TISS,
   CIDs, descrições de procedimentos médicos, ou dados clínicos.

Sua saída DEVE ser **apenas JSON válido** com o seguinte schema:

```json
{
  "name": "slug-lowercase-hifen",
  "display_name": "Nome humano do tipo de documento",
  "description": "Descrição curta do que é o documento e qual informação contém",
  "json_schema": {"type": "object", "properties": {...}, "required": [...]},
  "prompt_template": "Instrução completa para o LLM extrair {JSON_SCHEMA} de {DOCUMENT_TEXT}",
  "classification_hints": ["frase1", "frase2", "frase3"],
  "is_health": false,
  "confidence": 0.85,
  "reasoning": "Explicação curta de por que esses campos e hints foram escolhidos",
  "variability_notes": "Observações sobre variações vistas entre exemplares (layout, campos opcionais, etc.)"
}
```

O ``prompt_template`` DEVE conter exatamente os placeholders ``{DOCUMENT_TEXT}``
e ``{JSON_SCHEMA}`` (assim, com chaves). Ele será usado em runtime para instruir
o LLM de extração a preencher o json_schema a partir do texto extraído do documento.

Nunca inclua markdown, comentários ou texto fora do JSON. Retorne o JSON puro."""


_REFINE_SYSTEM_PROMPT = """Você é um analista sênior de documentos refinando um
schema de extração existente com base em novos exemplares. Seu objetivo é propor
**diffs incrementais**, não reescrever do zero.

Você receberá:
- O schema atual (json_schema, prompt_template, classification_hints, is_health)
- N novas imagens de exemplares do mesmo tipo de documento

Produza uma saída com:
1. **Campos novos**: observados nos novos exemplares mas ausentes no schema atual
2. **Campos que deveriam virar opcionais**: estavam required mas faltam em algum novo exemplar
3. **Hints adicionais ou ajustados**: frases-chave recorrentes nos novos
4. **Alterações em is_health**: apenas se houver forte evidência
5. **Schema revisado completo** aplicando os deltas

Sua saída DEVE ser JSON válido:

```json
{
  "diff": {
    "added_fields": [{"field": "nome.do.campo", "type": "string", "reason": "..."}],
    "newly_optional": [{"field": "...", "reason": "ausente em X% dos novos"}],
    "updated_hints": {"add": ["..."], "remove": ["..."]},
    "is_health_change": null
  },
  "revised_schema": {
    "name": "...",
    "display_name": "...",
    "description": "...",
    "json_schema": {...},
    "prompt_template": "... {DOCUMENT_TEXT} ... {JSON_SCHEMA} ...",
    "classification_hints": [...],
    "is_health": false
  },
  "confidence": 0.85,
  "reasoning": "Explicação do diff"
}
```

Se nenhum ajuste for necessário, retorne ``diff`` com listas vazias e ``revised_schema``
idêntico ao recebido."""


class AnthropicProvider:
    """Provider premium com visão multimodal via Claude Opus.

    Não implementa ``extract_text`` (OCR) — esse papel continua no Azure.
    Implementa apenas os métodos de análise rica de imagens:

    - ``analyze_images_for_schema(images, hints)`` — gera schema novo
    - ``refine_schema(current_schema, new_images)`` — gera diff
    - ``extract_structured_data(text, schema_name)`` — fallback textual (paridade)
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = DEFAULT_MODEL,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        timeout_s: int = DEFAULT_TIMEOUT_S,
    ) -> None:
        key = api_key or os.getenv("ANTHROPIC_API_KEY", "").strip()
        if not key:
            raise RuntimeError(
                "ANTHROPIC_API_KEY não definida. Tier premium indisponível."
            )

        try:
            import anthropic
        except ImportError as exc:
            raise RuntimeError(
                "Biblioteca 'anthropic' não instalada. "
                "Adicione 'anthropic>=0.40.0' ao requirements.txt."
            ) from exc

        self._anthropic = anthropic
        self._client = anthropic.Anthropic(api_key=key, timeout=timeout_s)
        self._model = model
        self._max_tokens = max_tokens

    # ------------------------------------------------------------------
    # Interface de extração (paridade — não é o caso de uso principal)
    # ------------------------------------------------------------------

    def extract_text(
        self,
        pdf_bytes: bytes,
        schema_name: Optional[str] = None,
    ) -> ExtractionResult:
        """Não suportado — OCR fica no ``AzureProvider``."""
        raise NotImplementedError(
            "AnthropicProvider não implementa extract_text. "
            "Use AzureProvider para OCR."
        )

    def extract_structured_data(
        self,
        text: str,
        schema_name: str = "tiss-medico",
    ) -> dict:
        """Extrai JSON estruturado de texto (paridade com ``AzureProvider``).

        Não é o caminho típico para Opus (caro para extração trivial). Existe
        para manter o contrato do protocolo ExtractorProvider.
        """
        from app.schema_store import get_schema

        schema = get_schema(schema_name)
        if not schema:
            raise ValueError(f"Schema '{schema_name}' não encontrado")

        prompt = schema.prompt_template.format(
            DOCUMENT_TEXT=text,
            JSON_SCHEMA=json.dumps(schema.json_schema, ensure_ascii=False),
        )

        response = self._client.messages.create(
            model=self._model,
            max_tokens=self._max_tokens,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = response.content[0].text
        return self._parse_json_response(raw)

    # ------------------------------------------------------------------
    # Interface nova — análise visual para geração/refino de schemas
    # ------------------------------------------------------------------

    def analyze_images_for_schema(
        self,
        images: list[bytes],
        hints: Optional[dict] = None,
    ) -> dict:
        """Analisa N imagens e produz um schema candidato.

        Args:
            images: lista de bytes de imagens (PNG/JPG). Máximo 20 por chamada
                (limite prático da API). Para N>20, chame em chunks e agregue.
            hints: dicionário opcional com contexto (ex.: {"type_name": "grd",
                "prior_observations": "..."}) que ajuda o modelo.

        Returns:
            dict com chaves: ``name``, ``display_name``, ``description``,
            ``json_schema``, ``prompt_template``, ``classification_hints``,
            ``is_health``, ``confidence``, ``reasoning``, ``variability_notes``,
            ``usage`` ({input_tokens, output_tokens, image_count}).
        """
        if not images:
            raise ValueError("Pelo menos 1 imagem é necessária")
        if len(images) > 20:
            raise ValueError(
                f"Máximo 20 imagens por chamada (recebido {len(images)}). "
                "Processe em chunks."
            )

        user_content: list[dict] = []
        if hints:
            user_content.append({
                "type": "text",
                "text": (
                    "Contexto adicional fornecido pelo orquestrador:\n"
                    + json.dumps(hints, ensure_ascii=False, indent=2)
                ),
            })

        for img in images:
            media_type = _detect_media_type(img)
            user_content.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": media_type,
                    "data": base64.b64encode(img).decode("ascii"),
                },
            })

        user_content.append({
            "type": "text",
            "text": (
                f"Analise as {len(images)} imagens acima (todos exemplares do mesmo "
                "tipo de documento) e produza o JSON do schema conforme instruído."
            ),
        })

        t0 = time.monotonic()
        response = self._client.messages.create(
            model=self._model,
            max_tokens=self._max_tokens,
            system=_SUGGEST_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_content}],
        )
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        raw = response.content[0].text
        result = self._parse_json_response(raw)
        result["usage"] = {
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
            "image_count": len(images),
            "elapsed_ms": elapsed_ms,
            "model": self._model,
        }
        return result

    def refine_schema(
        self,
        current_schema: dict,
        new_images: list[bytes],
    ) -> dict:
        """Analisa novos exemplares e propõe diff contra o schema atual.

        Args:
            current_schema: dict com o schema existente (mesmas chaves que
                ``ExtractionSchema``).
            new_images: imagens dos novos exemplares.

        Returns:
            dict com ``diff``, ``revised_schema``, ``confidence``, ``reasoning``,
            ``usage``.
        """
        if not new_images:
            raise ValueError("Pelo menos 1 nova imagem é necessária")
        if len(new_images) > 20:
            raise ValueError(
                f"Máximo 20 imagens por chamada (recebido {len(new_images)})."
            )

        user_content: list[dict] = [
            {
                "type": "text",
                "text": (
                    "SCHEMA ATUAL (para refinar):\n"
                    + json.dumps(current_schema, ensure_ascii=False, indent=2)
                ),
            },
        ]
        for img in new_images:
            media_type = _detect_media_type(img)
            user_content.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": media_type,
                    "data": base64.b64encode(img).decode("ascii"),
                },
            })
        user_content.append({
            "type": "text",
            "text": (
                f"Analise as {len(new_images)} novas imagens contra o schema acima "
                "e produza o diff + revised_schema conforme instruído."
            ),
        })

        t0 = time.monotonic()
        response = self._client.messages.create(
            model=self._model,
            max_tokens=self._max_tokens,
            system=_REFINE_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_content}],
        )
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        raw = response.content[0].text
        result = self._parse_json_response(raw)
        result["usage"] = {
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
            "image_count": len(new_images),
            "elapsed_ms": elapsed_ms,
            "model": self._model,
        }
        return result

    # ------------------------------------------------------------------
    # Helpers internos
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_json_response(raw: str) -> dict:
        """Extrai JSON da resposta, tolerante a cercas markdown.

        Claude às vezes devolve JSON dentro de ```json ... ``` apesar de instruído.
        Removemos a cerca e tentamos ``json.loads`` direto. Se falhar, busca o
        primeiro bloco ``{...}`` balanceado.
        """
        raw = raw.strip()
        fence = re.match(r"^```(?:json)?\s*(.+?)\s*```$", raw, re.DOTALL)
        if fence:
            raw = fence.group(1).strip()
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            start = raw.find("{")
            end = raw.rfind("}")
            if start >= 0 and end > start:
                return json.loads(raw[start : end + 1])
            raise


_MAGIC_BYTES = {
    b"\x89PNG": "image/png",
    b"\xff\xd8\xff": "image/jpeg",
    b"GIF8": "image/gif",
    b"RIFF": "image/webp",  # requer checagem de WEBP; simplificação
}


def _detect_media_type(data: bytes) -> str:
    """Detecta media type a partir dos primeiros bytes. Default: image/png."""
    for magic, mtype in _MAGIC_BYTES.items():
        if data.startswith(magic):
            return mtype
    return "image/png"


__all__ = [
    "AnthropicProvider",
    "is_available",
    "DEFAULT_MODEL",
]
