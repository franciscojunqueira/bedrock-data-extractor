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
from dataclasses import dataclass, field
from typing import Any, Callable, Optional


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


@dataclass
class PipelineResult:
    """Resultado do pipeline de extracao, incluindo classificacao opcional."""

    data: dict
    schema_used: str
    classification: Any = None  # ClassificationResult | None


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
    file_bytes: bytes,
    schema_name: str = "tiss-medico",
    progress: Optional[ProgressCallback] = None,
) -> PipelineResult:
    """Executa a cadeia sincrona completa: OCR -> classificacao -> LLM.

    Esta e a funcao de UNICA fonte da verdade para extracao. Tanto o
    endpoint sync legacy ``POST /api/extract`` quanto o worker
    assincrono em ``app.jobs._run_job`` chamam esta funcao — garantindo
    parity comportamental.

    Quando ``schema_name`` e ``"auto"``, o pipeline classifica o documento
    automaticamente antes da extracao LLM. Caso contrario, usa o schema
    informado diretamente (sem custo adicional de classificacao).

    Args:
        file_bytes: bytes do arquivo (PDF ou imagem JPG/PNG/TIFF/BMP).
        schema_name: nome do ExtractionSchema ou ``"auto"`` para
                     classificacao dinamica.
        progress: callback opcional para reportar progresso.

    Returns:
        PipelineResult com dados extraidos + metadados de classificacao.

    Raises:
        ValueError: Arquivo vazio, sem texto extraivel, ou schema desconhecido.
        RuntimeError: Falha na cascata de modelos LLM.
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

    if not file_bytes:
        raise ValueError("Arquivo vazio")

    provider = get_provider()

    _emit("ocr")
    # Passamos schema_name para o provider decidir se aciona TA4H.
    # Quando schema_name == "auto", o provider mantem o comportamento legado
    # (TA4H habilitado apenas por env) — o gate por is_health so vale quando
    # o schema esta resolvido antes do OCR.
    extraction = provider.extract_text(file_bytes, schema_name=schema_name)
    _emit("ocr_done")

    if not extraction.text or len(extraction.text.strip()) < 10:
        raise ValueError("Nao foi possivel extrair texto do documento")

    # Enriquecimento: anexa entidades medicas detectadas ao contexto.
    # TA4H so emite progress se o provider realmente chamou (entidades != None).
    if extraction.medical_entities:
        _emit("ta4h")
    medical_context = _build_medical_context(extraction.medical_entities)
    document_text = extraction.text + medical_context

    # Classificacao dinamica quando schema_name == "auto"
    classification = None
    if schema_name == "auto":
        _emit("classifying")
        from app import classifier, schema_store  # noqa: WPS433

        schemas = schema_store.list_schemas()
        llm_client = getattr(provider, "llm_client", None)
        classification = classifier.classify_document(document_text, schemas, llm_client)
        schema_name = classification.schema_name
        _emit("classified")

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
    return PipelineResult(
        data=extracted_data,
        schema_used=schema_name,
        classification=classification,
    )


def classify_only(
    file_bytes: bytes,
    progress: Optional[ProgressCallback] = None,
) -> Any:
    """Executa OCR + classificacao SEM extracao LLM.

    Usado pelo endpoint ``POST /api/classify`` para pre-triagem e
    roteamento de documentos sem o custo da extracao completa.

    Returns:
        ClassificationResult com o schema recomendado.
    """
    from app.providers import get_provider  # noqa: WPS433

    def _emit(stage: str) -> None:
        if progress is not None:
            try:
                progress(stage)
            except Exception:  # noqa: BLE001
                pass

    if not file_bytes:
        raise ValueError("Arquivo vazio")

    provider = get_provider()

    _emit("ocr")
    # classify_only nunca tem schema pre-selecionado — passa "auto" para
    # preservar o comportamento default de TA4H (gated apenas por env).
    extraction = provider.extract_text(file_bytes, schema_name="auto")
    _emit("ocr_done")

    if not extraction.text or len(extraction.text.strip()) < 10:
        raise ValueError("Nao foi possivel extrair texto do documento")

    if extraction.medical_entities:
        _emit("ta4h")
    medical_context = _build_medical_context(extraction.medical_entities)
    document_text = extraction.text + medical_context

    _emit("classifying")
    from app import classifier, schema_store  # noqa: WPS433

    schemas = schema_store.list_schemas()
    llm_client = getattr(provider, "llm_client", None)
    result = classifier.classify_document(document_text, schemas, llm_client)
    _emit("classified")
    return result
