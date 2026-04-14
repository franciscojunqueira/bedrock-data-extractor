"""Schema store — persiste ExtractionSchemas no Redis.

Cada schema define um prompt template e um JSON schema de saída para a
extração LLM. O schema ``tiss-medico`` é inserido como seed na primeira
execução (ver ``ensure_seed``).

Chaves Redis:
    schema:{name}    → JSON serializado do ExtractionSchema
    schema:__index__ → SET com todos os nomes de schema
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Optional

import redis


@dataclass
class ExtractionSchema:
    name: str
    display_name: str
    description: str
    prompt_template: str
    json_schema: dict
    classification_hints: list[str] = field(default_factory=list)
    is_health: bool = False
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str | bytes) -> ExtractionSchema:
        data = json.loads(raw)
        data.setdefault("classification_hints", [])
        data.setdefault("is_health", False)
        return cls(**data)


_KEY_PREFIX = "schema:"
_INDEX_KEY = "schema:__index__"

_pool: Optional[redis.ConnectionPool] = None


def _get_client() -> redis.Redis:
    global _pool
    if _pool is None:
        url = os.getenv("REDIS_URL", "redis://localhost:6379")
        _pool = redis.ConnectionPool.from_url(url, decode_responses=True)
    return redis.Redis(connection_pool=_pool)


def list_schemas() -> list[ExtractionSchema]:
    r = _get_client()
    names = r.smembers(_INDEX_KEY)
    schemas = []
    for name in sorted(names):
        raw = r.get(f"{_KEY_PREFIX}{name}")
        if raw:
            schemas.append(ExtractionSchema.from_json(raw))
    return schemas


def get_schema(name: str) -> Optional[ExtractionSchema]:
    r = _get_client()
    raw = r.get(f"{_KEY_PREFIX}{name}")
    if raw is None:
        return None
    return ExtractionSchema.from_json(raw)


def save_schema(schema: ExtractionSchema) -> None:
    r = _get_client()
    schema.updated_at = datetime.now(timezone.utc).isoformat()
    r.set(f"{_KEY_PREFIX}{schema.name}", schema.to_json())
    r.sadd(_INDEX_KEY, schema.name)


def delete_schema(name: str) -> bool:
    r = _get_client()
    deleted = r.delete(f"{_KEY_PREFIX}{name}")
    r.srem(_INDEX_KEY, name)
    return deleted > 0


def redis_healthy() -> tuple[bool, int]:
    """Retorna (connected, schemas_count)."""
    try:
        r = _get_client()
        r.ping()
        count = r.scard(_INDEX_KEY)
        return True, count
    except Exception:
        return False, 0


def ensure_seed() -> None:
    """Insere o schema TISS médico como seed se Redis estiver vazio."""
    from app.extraction import TISS_DEFAULT_PROMPT, TISS_DEFAULT_SCHEMA

    if get_schema("tiss-medico") is not None:
        return

    seed = ExtractionSchema(
        name="tiss-medico",
        display_name="TISS - Guia Medica",
        description="Extracao de dados de guias TISS, laudos, solicitacoes e relatorios clinicos brasileiros.",
        prompt_template=TISS_DEFAULT_PROMPT,
        json_schema=TISS_DEFAULT_SCHEMA,
        classification_hints=["GUIA TISS", "SP/SADT", "SADT", "TUSS", "TISS"],
        is_health=True,
    )
    save_schema(seed)
    print(f"Seed inserido: schema 'tiss-medico'")
