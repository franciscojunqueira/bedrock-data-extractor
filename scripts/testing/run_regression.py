#!/usr/bin/env python3
"""
Roda o pipeline atual contra ``tests/regression/inputs/`` e compara os
resultados com os golden files em ``tests/regression/golden/``.

Autor: Arquitetura de TI — Orizon
Data:  2026-04-12

Reporta:
- Campos faltando / extras
- Divergências por campo (com diff resumido)
- Paridade total e por documento
- Exit code != 0 se a paridade global for < threshold

Uso:
    python scripts/testing/run_regression.py                          # provider aws
    python scripts/testing/run_regression.py --provider azure         # quando disponível
    python scripts/testing/run_regression.py --threshold 0.98
    python scripts/testing/run_regression.py --json reports/last.json
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _load_pipeline(provider: str):
    """Importa o pipeline de extração para o provider escolhido.

    Por enquanto só ``aws`` está implementado (Fase 0). ``azure`` será
    plugado a partir da Fase 3 via ``app.providers.factory.get_provider``.
    """
    if provider == "aws":
        from app.main import extract_text_from_pdf  # noqa: WPS433
        from app.bedrock_client import extract_data_from_document  # noqa: WPS433

        def run(pdf_bytes: bytes) -> tuple[str, dict]:
            text = extract_text_from_pdf(pdf_bytes)
            return text, extract_data_from_document(text)

        return run

    if provider == "azure":
        try:
            from app.providers.factory import get_provider  # type: ignore  # noqa: WPS433
        except ImportError as exc:
            raise SystemExit(
                "Provider 'azure' ainda não disponível (Fase 3 pendente). "
                f"Detalhe: {exc}"
            )

        provider_obj = get_provider("azure")

        def run(pdf_bytes: bytes) -> tuple[str, dict]:
            result = provider_obj.extract_text(pdf_bytes)
            text = getattr(result, "text", result)
            data = provider_obj.extract_structured_data(text)
            return text, data

        return run

    raise SystemExit(f"Provider desconhecido: {provider}")


def _flatten(prefix: str, value: Any, out: dict[str, Any]) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            _flatten(f"{prefix}.{k}" if prefix else k, v, out)
    elif isinstance(value, list):
        out[prefix] = json.dumps(value, ensure_ascii=False, sort_keys=True)
    else:
        out[prefix] = value


def diff_structured(expected: dict, actual: dict) -> dict[str, Any]:
    """Compara dois dicts estruturados e retorna métricas + diffs."""
    flat_exp: dict[str, Any] = {}
    flat_act: dict[str, Any] = {}
    _flatten("", expected or {}, flat_exp)
    _flatten("", actual or {}, flat_act)

    all_keys = set(flat_exp) | set(flat_act)
    matches: list[str] = []
    mismatches: list[dict[str, Any]] = []
    missing_in_actual: list[str] = []
    extra_in_actual: list[str] = []

    for key in sorted(all_keys):
        in_exp = key in flat_exp
        in_act = key in flat_act
        if in_exp and not in_act:
            missing_in_actual.append(key)
        elif in_act and not in_exp:
            extra_in_actual.append(key)
        elif flat_exp[key] == flat_act[key]:
            matches.append(key)
        else:
            mismatches.append(
                {
                    "field": key,
                    "expected": flat_exp[key],
                    "actual": flat_act[key],
                }
            )

    total = len(all_keys) or 1
    parity = len(matches) / total
    return {
        "total_fields": total,
        "matches": len(matches),
        "mismatches": mismatches,
        "missing_in_actual": missing_in_actual,
        "extra_in_actual": extra_in_actual,
        "parity": parity,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--provider", choices=["aws", "azure"], default="aws")
    parser.add_argument(
        "--inputs",
        type=Path,
        default=PROJECT_ROOT / "tests" / "regression" / "inputs",
    )
    parser.add_argument(
        "--golden",
        type=Path,
        default=PROJECT_ROOT / "tests" / "regression" / "golden",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=0.98,
        help="Paridade mínima global aceitável (default: 0.98)",
    )
    parser.add_argument(
        "--json",
        type=Path,
        default=None,
        help="Caminho opcional para salvar relatório completo em JSON",
    )
    args = parser.parse_args()

    if not args.inputs.exists():
        print(f"ERRO: diretório de inputs não existe: {args.inputs}", file=sys.stderr)
        return 2
    if not args.golden.exists():
        print(f"ERRO: diretório de golden não existe: {args.golden}", file=sys.stderr)
        return 2

    pdfs = sorted(p for p in args.inputs.glob("*.pdf") if p.is_file())
    if not pdfs:
        print(f"AVISO: nenhum PDF em {args.inputs}. Nada a comparar.")
        return 0

    run = _load_pipeline(args.provider)

    per_doc: list[dict[str, Any]] = []
    global_total = 0
    global_matches = 0
    errors = 0

    for pdf_path in pdfs:
        golden_path = args.golden / f"{pdf_path.stem}.json"
        if not golden_path.exists():
            print(f"  [SKIP] {pdf_path.name}: golden ausente ({golden_path.name})")
            continue

        try:
            golden = json.loads(golden_path.read_text(encoding="utf-8"))
            expected = golden.get("structured_data", {})
            pdf_bytes = pdf_path.read_bytes()
            _, actual = run(pdf_bytes)
        except Exception as exc:
            errors += 1
            print(f"  [ERRO] {pdf_path.name}: {exc}")
            traceback.print_exc()
            continue

        report = diff_structured(expected, actual)
        global_total += report["total_fields"]
        global_matches += report["matches"]
        per_doc.append({"file": pdf_path.name, **report})
        print(
            f"  [{report['parity']:.2%}] {pdf_path.name} "
            f"matches={report['matches']}/{report['total_fields']} "
            f"missing={len(report['missing_in_actual'])} "
            f"extra={len(report['extra_in_actual'])} "
            f"diff={len(report['mismatches'])}"
        )
        for mm in report["mismatches"][:5]:
            exp_s = str(mm["expected"])[:60]
            act_s = str(mm["actual"])[:60]
            print(f"      - {mm['field']}: expected={exp_s!r} actual={act_s!r}")

    global_parity = (global_matches / global_total) if global_total else 0.0
    print()
    print(f"Provider: {args.provider}")
    print(f"Documentos comparados: {len(per_doc)}")
    print(f"Erros de execução: {errors}")
    print(f"Paridade global: {global_parity:.2%} (threshold {args.threshold:.2%})")

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(
                {
                    "provider": args.provider,
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                    "threshold": args.threshold,
                    "global_parity": global_parity,
                    "errors": errors,
                    "documents": per_doc,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"Relatório salvo em: {args.json}")

    if errors > 0:
        return 1
    if global_parity < args.threshold:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
