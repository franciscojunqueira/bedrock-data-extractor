#!/usr/bin/env python3
"""Migracao idempotente: adiciona ``is_health`` aos schemas legados no Redis.

Regras:
- Schemas sem a chave ``is_health`` recebem ``False`` (default conservador).
- O seed ``tiss-medico`` e promovido para ``is_health=True``.
- Schemas ja contendo ``is_health`` sao preservados (idempotente).

Uso:
    python scripts/migrations/2026-04-is-health.py            # dry-run (default)
    python scripts/migrations/2026-04-is-health.py --apply    # grava no Redis

A conexao usa ``REDIS_URL`` (default ``redis://localhost:6379``).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# Garante que ``app`` esteja no sys.path quando rodando direto.
# Robusto: funciona quando o script vive em scripts/migrations/ (layout do repo)
# e e no-op quando o script foi copiado para /tmp dentro de um pod (o app ja
# esta instalado via pip, entao sys.path injection nao e necessario).
try:
    _REPO_ROOT = Path(__file__).resolve().parents[2]
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))
except IndexError:
    pass

import redis  # noqa: E402

_KEY_PREFIX = "schema:"
_INDEX_KEY = "schema:__index__"
_HEALTH_SEED = "tiss-medico"


def _connect() -> redis.Redis:
    url = os.getenv("REDIS_URL", "redis://localhost:6379")
    return redis.Redis.from_url(url, decode_responses=True)


def _plan_changes(client: redis.Redis) -> list[dict]:
    """Enumera schemas e classifica em: unchanged | add_default | promote_seed."""
    names = sorted(client.smembers(_INDEX_KEY))
    plan: list[dict] = []
    for name in names:
        raw = client.get(f"{_KEY_PREFIX}{name}")
        if raw is None:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            plan.append({"name": name, "action": "error", "reason": f"JSON invalido: {exc}"})
            continue

        current = data.get("is_health")
        if name == _HEALTH_SEED:
            if current is True:
                plan.append({"name": name, "action": "unchanged", "is_health": True})
            else:
                plan.append({
                    "name": name,
                    "action": "promote_seed",
                    "from": current,
                    "to": True,
                })
        else:
            if current is None:
                plan.append({
                    "name": name,
                    "action": "add_default",
                    "from": None,
                    "to": False,
                })
            else:
                plan.append({"name": name, "action": "unchanged", "is_health": current})
    return plan


def _apply(client: redis.Redis, plan: list[dict]) -> None:
    for item in plan:
        if item["action"] in ("unchanged", "error"):
            continue
        name = item["name"]
        raw = client.get(f"{_KEY_PREFIX}{name}")
        if raw is None:
            continue
        data = json.loads(raw)
        data["is_health"] = item["to"]
        client.set(f"{_KEY_PREFIX}{name}", json.dumps(data, ensure_ascii=False))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Grava mudancas no Redis (sem este flag, apenas imprime o plano).",
    )
    args = parser.parse_args()

    client = _connect()
    try:
        client.ping()
    except redis.exceptions.ConnectionError as exc:
        print(f"ERRO: nao foi possivel conectar em Redis ({os.getenv('REDIS_URL', 'redis://localhost:6379')}): {exc}")
        return 2

    plan = _plan_changes(client)

    summary = {"unchanged": 0, "add_default": 0, "promote_seed": 0, "error": 0}
    for item in plan:
        summary[item["action"]] = summary.get(item["action"], 0) + 1

    print("=== Plano de migracao is_health ===")
    for item in plan:
        if item["action"] == "unchanged":
            print(f"  [skip]    {item['name']:30s} is_health={item['is_health']}")
        elif item["action"] == "add_default":
            print(f"  [add]     {item['name']:30s} is_health: (ausente) -> False")
        elif item["action"] == "promote_seed":
            print(f"  [promote] {item['name']:30s} is_health: {item['from']!r} -> True")
        elif item["action"] == "error":
            print(f"  [error]   {item['name']:30s} {item['reason']}")

    print(
        f"\nResumo: {summary['add_default']} add_default, "
        f"{summary['promote_seed']} promote_seed, "
        f"{summary['unchanged']} unchanged, "
        f"{summary['error']} erro(s)."
    )

    if args.apply:
        if summary["error"]:
            print("\nABORTADO: existem schemas com JSON invalido. Corrija antes de aplicar.")
            return 1
        _apply(client, plan)
        print("\n[apply] Mudancas gravadas no Redis.")
    else:
        print("\n[dry-run] Nenhuma mudanca gravada. Re-rode com --apply para persistir.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
