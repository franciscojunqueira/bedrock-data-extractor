"""Integração com Azure AI Language — Text Analytics for Health (TA4H).

Introduzido na Fase 6 da migração AWS → Azure. Substitui o Amazon Comprehend
Medical como enhancer opcional do pipeline de extração: detecta entidades
médicas (medicamentos, diagnósticos, exames, anatomia, expressões temporais)
em texto livre e devolve um dicionário no mesmo formato produzido por
``app.aws_fallback.enhance_with_comprehend_medical``. Essa compatibilidade é
intencional — o consumidor do resultado é ``_build_medical_context()`` em
``app/main.py``, que espera exatamente as chaves abaixo:

    {
      "medications": [...],
      "diagnoses": [...],
      "procedures": [...],
      "test_results": [...],
      "anatomy": [...],
      "protected_health_info": [...],
      "time_expressions": [...],
    }

**Motivação principal**: TA4H suporta **português nativamente**, enquanto
Comprehend Medical só funciona em inglês. Para o domínio de guias TISS e
prontuários médicos brasileiros, a diferença é decisiva.

## Mapa de tradução TA4H → taxonomia interna

| TA4H ``category``  | Bucket interno            | Observação |
|--------------------|---------------------------|------------|
| MedicationName     | medications               | Anexa Dosage/Route/Form mais próximos |
| Dosage             | (anexada a medications)   | Via relação ``DosageOfMedication`` |
| MedicationRoute    | (anexada a medications)   | Via relação ``RouteOfMedication``   |
| MedicationForm     | (anexada a medications)   | Via relação ``FormOfMedication``    |
| Diagnosis          | diagnoses                 | |
| SymptomOrSign      | diagnoses                 | Paridade com ``MEDICAL_CONDITION`` do Comprehend |
| ExaminationName    | test_results              | |
| TreatmentName      | procedures                | |
| BodyStructure      | anatomy                   | |
| Age                | protected_health_info     | PHI conforme HIPAA |
| Date               | time_expressions          | |
| Time               | time_expressions          | |
| Frequency          | time_expressions          | |
| (demais)           | ignorada (logada no fim)  | Ex.: Gene, Variant, Course, Expression, ... |

**Decisão de design — medicamentos**: o Comprehend Medical agrega tudo num
único objeto ``MEDICATION``. O TA4H quebra em entidades separadas
(``MedicationName``, ``Dosage``, ``Frequency``, ...) e expõe relações entre
elas. Para preservar o contrato do dict original:

    1. Se a entidade ``MedicationName`` tiver relações ``DosageOfMedication``,
       ``RouteOfMedication`` ou ``FormOfMedication``, **concatenamos** os
       textos (ex.: ``"losartana 50mg VO"``) em uma única string em
       ``medications``.
    2. Se não houver relações, apenas ``MedicationName.text`` é usado.
    3. Frequência (``Frequency``) NÃO é anexada aos meds — vai para
       ``time_expressions`` (paridade com Comprehend, que emitia
       ``TIME_EXPRESSION``).

## Limites e filtros

- **Filtro de confiança** (paridade com ``aws_fallback.py:229``):
    - 0.4 para medicamentos e diagnósticos (``MedicationName``, ``Diagnosis``,
      ``SymptomOrSign``)
    - 0.5 para o restante
- **Tamanho de entrada**: TA4H aceita até 125KB por request (vs. 20KB do
  Comprehend Medical). Por isso não truncamos o texto aqui — se algum dia
  ultrapassarmos o limite, a API retorna 400 e tratamos no except genérico.

## Autenticação e client

- ``DefaultAzureCredential`` (dev: Azure CLI; prod: Managed Identity)
- Singleton thread-safe do ``TextAnalyticsClient`` no padrão dos módulos
  ``doc_intelligence.py`` e ``vision_ocr.py``
- Endpoint via ``AZURE_LANGUAGE_ENDPOINT``

## Erro handling

Qualquer falha é logada como warning e retorna ``{}`` (dict vazio). Não
propaga exceção — o enhancer é opcional e não deve derrubar o pipeline de OCR
principal. Paridade com ``aws_fallback.py:254-256``.
"""

from __future__ import annotations

import os
import threading
from typing import Any

_client_lock = threading.Lock()
_cached_client = None  # type: ignore[var-annotated]


# Mapa de categoria TA4H → bucket interno. ``None`` = ignorada mas logada.
_CATEGORY_MAP: dict[str, str] = {
    "MedicationName": "medications",
    "Diagnosis": "diagnoses",
    "SymptomOrSign": "diagnoses",
    "ExaminationName": "test_results",
    "TreatmentName": "procedures",
    "BodyStructure": "anatomy",
    "Age": "protected_health_info",
    "Date": "time_expressions",
    "Time": "time_expressions",
    "Frequency": "time_expressions",
}

# Categorias que recebem threshold mais permissivo (0.4 em vez de 0.5),
# alinhado com ``aws_fallback.py:229``.
_LOW_THRESHOLD_CATEGORIES = {"MedicationName", "Diagnosis", "SymptomOrSign"}


def _get_endpoint() -> str:
    endpoint = os.getenv("AZURE_LANGUAGE_ENDPOINT", "").strip()
    if not endpoint:
        raise RuntimeError(
            "AZURE_LANGUAGE_ENDPOINT não configurado. Defina no .env.azure.dev "
            "(ex.: https://lang-bedrock-dev-xxxx.cognitiveservices.azure.com/)."
        )
    return endpoint.rstrip("/") + "/"


def _get_client():
    """Retorna um ``TextAnalyticsClient`` singleton (thread-safe)."""
    global _cached_client
    if _cached_client is not None:
        return _cached_client

    with _client_lock:
        if _cached_client is not None:
            return _cached_client

        # Imports locais: só custam quando TA4H é efetivamente invocado.
        from azure.ai.textanalytics import TextAnalyticsClient

        from app.azure.auth import get_credential

        endpoint = _get_endpoint()
        credential = get_credential("AZURE_LANGUAGE_KEY")
        _cached_client = TextAnalyticsClient(
            endpoint=endpoint,
            credential=credential,
        )
        return _cached_client


def _empty_result() -> dict[str, list[str]]:
    return {
        "medications": [],
        "diagnoses": [],
        "procedures": [],
        "test_results": [],
        "anatomy": [],
        "protected_health_info": [],
        "time_expressions": [],
    }


def _passes_confidence(entity: Any) -> bool:
    """Filtro de confiança por categoria (paridade com Comprehend Medical)."""
    score = getattr(entity, "confidence_score", 0.0) or 0.0
    category = getattr(entity, "category", "") or ""
    threshold = 0.4 if category in _LOW_THRESHOLD_CATEGORIES else 0.5
    return score >= threshold


def _index_by_id(entities: list[Any]) -> dict[int, Any]:
    """Indexa entidades por ``id(...)`` para resolver relações.

    A API do ``azure-ai-textanalytics`` expõe relações como objetos
    ``HealthcareRelation`` com ``roles`` apontando para as entidades via
    referência de objeto. Usamos ``id(entity)`` como chave estável durante a
    vida do resultado.
    """
    return {id(e): e for e in entities}


def _build_medication_label(
    med_entity: Any,
    relations: list[Any],
) -> str:
    """Concatena MedicationName + Dosage/Route/Form via relações TA4H.

    Se o medicamento não tiver relações conhecidas, devolve apenas o texto
    original. Se tiver, ordena os anexos numa string como
    ``"losartana 50mg VO comprimido"``.
    """
    parts: list[str] = [str(med_entity.text or "").strip()]
    seen_texts: set[str] = {parts[0].lower()}

    # Relações de interesse: qualquer relação que inclua essa entity como role
    # E que tenha categoria "DosageOfMedication", "RouteOfMedication" ou
    # "FormOfMedication". A API pode também emitir o nome genérico
    # "TimeOfMedication" (ignorado — Frequency vai pra time_expressions).
    interesting = {
        "DosageOfMedication",
        "RouteOfMedication",
        "FormOfMedication",
    }

    for relation in relations:
        rel_type = getattr(relation, "relation_type", "") or ""
        if rel_type not in interesting:
            continue

        roles = getattr(relation, "roles", []) or []
        # A relação só nos interessa se uma das roles for o med_entity atual.
        if not any(getattr(r, "entity", None) is med_entity for r in roles):
            continue

        for role in roles:
            role_entity = getattr(role, "entity", None)
            if role_entity is None or role_entity is med_entity:
                continue
            role_text = str(getattr(role_entity, "text", "") or "").strip()
            if role_text and role_text.lower() not in seen_texts:
                parts.append(role_text)
                seen_texts.add(role_text.lower())

    return " ".join(parts)


def analyze_health_entities(
    text: str,
    language: str = "pt",
) -> dict[str, list[str]]:
    """Analisa texto médico via Text Analytics for Health.

    Args:
        text: Texto bruto para análise (até 125KB).
        language: Código ISO do idioma (default ``"pt"`` para português).

    Returns:
        Dict com as chaves fixas definidas em ``_empty_result()``. Em caso de
        falha, retorna o dict vazio (com as chaves presentes, listas vazias)
        em vez de lançar — paridade com ``enhance_with_comprehend_medical``.
    """
    if not text or not text.strip():
        return _empty_result()

    print("🏥 Analisando com Text Analytics for Health...")

    try:
        client = _get_client()
        poller = client.begin_analyze_healthcare_entities(
            documents=[{"id": "1", "language": language, "text": text}],
        )
        results = list(poller.result())

        if not results:
            print("⚠ TA4H retornou resultado vazio")
            return _empty_result()

        doc_result = results[0]

        if getattr(doc_result, "is_error", False):
            err = getattr(doc_result, "error", None)
            print(f"⚠ TA4H retornou erro no documento: {err}")
            return _empty_result()

        entities = list(getattr(doc_result, "entities", []) or [])
        relations = list(getattr(doc_result, "entity_relations", []) or [])

        bucket = _empty_result()
        unmapped: dict[str, int] = {}

        # Quais entidades são meds (para ignorá-las no "normal flow" quando já
        # forem anexadas ao seu MedicationName via relação). Entidades de
        # Dosage, Route e Form NÃO devem ser emitidas separadamente.
        attached_categories = {"Dosage", "MedicationRoute", "MedicationForm"}

        for entity in entities:
            if not _passes_confidence(entity):
                continue

            category = getattr(entity, "category", "") or ""

            # Dosage/Route/Form: absorvidas via relação, não emitir isolado.
            if category in attached_categories:
                continue

            bucket_name = _CATEGORY_MAP.get(category)
            if bucket_name is None:
                unmapped[category] = unmapped.get(category, 0) + 1
                continue

            if category == "MedicationName":
                label = _build_medication_label(entity, relations)
                bucket[bucket_name].append(label)
            else:
                bucket[bucket_name].append(str(entity.text or "").strip())

        # Dedup preservando ordem
        for key, values in bucket.items():
            seen: set[str] = set()
            unique: list[str] = []
            for v in values:
                vk = v.lower()
                if vk and vk not in seen:
                    seen.add(vk)
                    unique.append(v)
            bucket[key] = unique

        total = sum(len(v) for v in bucket.values())
        print(
            f"🏥 Text Analytics for Health: detectadas {total} entidades "
            f"(med={len(bucket['medications'])}, "
            f"diag={len(bucket['diagnoses'])}, "
            f"proc={len(bucket['procedures'])}, "
            f"exam={len(bucket['test_results'])}, "
            f"anat={len(bucket['anatomy'])}, "
            f"phi={len(bucket['protected_health_info'])}, "
            f"time={len(bucket['time_expressions'])})"
        )

        if unmapped:
            # Categorias desconhecidas: só logamos — candidatas a entrar no
            # mapa numa próxima iteração (ex.: Gene, Variant, Course, ...).
            summary = ", ".join(f"{k}={v}" for k, v in sorted(unmapped.items()))
            print(f"ℹ TA4H — categorias não mapeadas (ignoradas): {summary}")

        return bucket

    except Exception as e:  # noqa: BLE001 — paridade com Comprehend Medical
        print(f"⚠ Erro ao usar Text Analytics for Health: {str(e)[:200]}")
        return _empty_result()
