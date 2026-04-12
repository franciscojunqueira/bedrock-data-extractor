"""Prompt templates, JSON schema defaults, parser de respostas LLM e
pipeline reutilizavel de extracao.

Este modulo encapsula o fluxo sincrono OCR → contexto medico → LLM em uma
funcao pura ``run_pipeline`` que e chamada tanto pelo endpoint sync legacy
``POST /api/extract`` quanto pelo worker assincrono do modulo
``app.jobs``. Manter esse codigo num so lugar garante que os dois caminhos
tem o MESMO comportamento.
"""

from __future__ import annotations

import json
from typing import Callable, Optional


# ============================================================================
# TISS Default — seed para Redis (schema "tiss-medico")
# ============================================================================

TISS_DEFAULT_SCHEMA: dict = {
    "protocolo": {
        "numeroGuia": "",
        "dataAtendimento": "",
        "especialidade": ""
    },
    "beneficiario": {
        "cpf": "",
        "nomeCompleto": "",
        "dataNascimento": "",
        "sexo": "",
        "emails": [],
        "telefones": []
    },
    "profissionalAtendente": {
        "conselho": "",
        "estadoConselho": "",
        "numeroRegistro": "",
        "nomeCompleto": "",
        "emails": [],
        "telefones": []
    },
    "procedimentosSolicitados": [
        {
            "tuss": "",
            "nome": "",
            "quantidade": 1
        }
    ],
    "materiaisSolicitados": [
        {
            "registroAnvisa": "",
            "nome": "",
            "quantidade": 1
        }
    ]
}

TISS_DEFAULT_PROMPT: str = """Voce e um especialista em leitura, interpretacao e extracao de informacoes de documentos medicos brasileiros, como guias TISS, laudos, solicitacoes e relatorios clinicos.

Sua tarefa e extrair dados estruturados do documento fornecido e retornar exclusivamente um JSON no formato solicitado.

Abaixo esta o texto do documento que deve ser analisado:

=== DOCUMENTO ===
{DOCUMENT_TEXT}
================

Extraia as informacoes conforme o schema JSON abaixo. Para cada campo:
- Se um campo nao existir no documento, retorne "" (string vazia).
- Se uma lista nao existir, retorne [] (array vazio).
- Datas sempre no formato YYYY-MM-DD.
- CPF deve ser retornado apenas com numeros (ex.: "12345678901").
- Nao invente informacoes que nao estejam presentes no documento.
- Se houver multiplas ocorrencias do mesmo tipo de dado, retorne todas.

Retorne apenas o JSON no formato abaixo:

```json
{JSON_SCHEMA}
```

Nao escreva nenhuma explicacao adicional. Retorne apenas o JSON."""


# ============================================================================
# Builder de prompt dinamico
# ============================================================================

def build_prompt(prompt_template: str, document_text: str, json_schema: dict) -> str:
    """Monta o prompt final substituindo placeholders.

    Args:
        prompt_template: Template com ``{DOCUMENT_TEXT}`` e ``{JSON_SCHEMA}``
        document_text: Texto OCR + contexto medico
        json_schema: Estrutura JSON esperada na saida

    Returns:
        Prompt completo pronto para enviar ao LLM.
    """
    schema_str = json.dumps(json_schema, indent=2, ensure_ascii=False)
    return (
        prompt_template
        .replace("{DOCUMENT_TEXT}", document_text)
        .replace("{JSON_SCHEMA}", schema_str)
    )


# ============================================================================
# Backward compat — prompt hardcoded para uso direto (scripts de regressao)
# ============================================================================

EXTRACTION_PROMPT_TEMPLATE: str = TISS_DEFAULT_PROMPT


# ============================================================================
# Parser de respostas LLM
# ============================================================================

def extract_json(text: str) -> dict:
    """Extrai JSON do texto da resposta LLM.

    Lida com respostas envolvidas em fences markdown ou JSON puro.
    """
    if "```json" in text:
        json_start = text.find("```json") + 7
        json_end = text.find("```", json_start)
        text = text[json_start:json_end].strip()
    elif "```" in text:
        json_start = text.find("```") + 3
        json_end = text.find("```", json_start)
        text = text[json_start:json_end].strip()
    return json.loads(text)


# ============================================================================
# Pipeline reutilizavel
# ============================================================================

ProgressCallback = Callable[[str], None]


def _build_medical_context(entities: dict) -> str:
    """Constroi um bloco de texto com as entidades medicas detectadas.

    Duplicado intencionalmente de ``app.main._build_medical_context`` para
    manter ``extraction.py`` sem dependencia do main.py (evita import
    circular quando o worker async importa extraction).
    """
    if not entities:
        return ""
    medical_context = "\n\n=== ENTIDADES MEDICAS DETECTADAS ==="
    for key, label in [
        ("medications", "Medicamentos"),
        ("diagnoses", "Diagnosticos"),
        ("procedures", "Procedimentos"),
        ("test_results", "Exames"),
        ("anatomy", "Estruturas anatomicas"),
        ("time_expressions", "Expressoes temporais"),
    ]:
        items = entities.get(key, [])
        if items:
            unique = list(set(items))[:20]
            medical_context += f"\n{label}: {', '.join(unique)}"
    return medical_context


def run_pipeline(
    pdf_bytes: bytes,
    schema_name: str = "tiss-medico",
    progress: Optional[ProgressCallback] = None,
) -> dict:
    """Executa a cadeia sincrona completa: OCR -> enriquecimento -> LLM.

    Esta e a funcao de UNICA fonte da verdade para extracao. Tanto o
    endpoint sync legacy ``POST /api/extract`` quanto o worker
    assincrono em ``app.jobs._run_job`` chamam esta funcao — garantindo
    parity comportamental.

    Args:
        pdf_bytes: bytes do PDF (como recebido via UploadFile.read()).
        schema_name: nome do ExtractionSchema a ser aplicado.
        progress: callback opcional para reportar progresso. E invocado
            com strings descritivas nos marcos:
            ``"ocr"``, ``"ocr_done"``, ``"ta4h"`` (se enabled),
            ``"llm_running"``, ``"validating"``, ``"done"``.

    Returns:
        Dicionario JSON estruturado conforme o ``json_schema`` do
        ExtractionSchema selecionado.

    Raises:
        ValueError: PDF vazio, sem texto extraivel, ou schema desconhecido.
        RuntimeError: Falha na cascata de modelos LLM (todos os retries
            esgotados).
        Qualquer excecao do provider (boto/azure): propagada ao chamador.
    """
    # Importacao tardia para evitar custo de inicializacao em testes que
    # fakeiam o pipeline inteiro.
    from app.providers import get_provider  # noqa: WPS433

    def _emit(stage: str) -> None:
        if progress is not None:
            try:
                progress(stage)
            except Exception:  # noqa: BLE001 - progress nao deve quebrar o pipeline
                pass

    if not pdf_bytes:
        raise ValueError("PDF vazio")

    provider = get_provider()

    _emit("ocr")
    extraction = provider.extract_text(pdf_bytes)
    _emit("ocr_done")

    if not extraction.text or len(extraction.text.strip()) < 10:
        raise ValueError("Nao foi possivel extrair texto do PDF")

    # Enriquecimento: anexa entidades medicas detectadas ao contexto.
    # TA4H so emite progress se o provider realmente chamou (entidades != None).
    if extraction.medical_entities:
        _emit("ta4h")
    medical_context = _build_medical_context(extraction.medical_entities)
    document_text = extraction.text + medical_context

    _emit("llm_running")
    extracted_data = provider.extract_structured_data(
        document_text, schema_name=schema_name
    )

    _emit("validating")
    # validacao: o provider ja valida que o retorno e JSON; aqui so
    # garantimos que nao e None.
    if extracted_data is None:
        raise RuntimeError("LLM retornou resultado vazio")

    _emit("done")
    return extracted_data
