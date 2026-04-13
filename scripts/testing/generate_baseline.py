#!/usr/bin/env python3
"""
Gera golden files de baseline rodando o pipeline sobre cada PDF
em ``tests/regression/inputs/`` e salvando o JSON resultante.

Autor: Arquitetura de TI — Orizon
Data:  2026-04-12

Uso:
    python scripts/testing/generate_baseline.py                          # provider aws
    python scripts/testing/generate_baseline.py --provider azure         # provider azure
    python scripts/testing/generate_baseline.py --force                  # sobrescreve goldens
    python scripts/testing/generate_baseline.py --inputs DIR --golden DIR

Pré-requisitos:
- Variáveis do provider configuradas (.env / .env.azure.dev)
- Dependências instaladas (requirements.txt)

Saída por PDF:
{
  "source_file": "exemplo.pdf",
  "provider": "aws|azure",
  "generated_at": "2026-04-07T12:34:56Z",
  "text_length": 12345,
  "text_preview": "primeiros 500 chars...",
  "extracted_text": "...",
  "structured_data": { ... },
  "medical_entities": { ... }
}
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _load_pipeline(provider: str) -> Callable[[bytes], tuple[str, dict, dict]]:
    """Importa lazy para que --help funcione sem credenciais."""
    if provider == "aws":
        from app.main import extract_text_from_pdf  # noqa: WPS433
        from app.bedrock_client import extract_data_from_document  # noqa: WPS433

        def run(pdf_bytes: bytes) -> tuple[str, dict, dict]:
            text = extract_text_from_pdf(pdf_bytes)
            data = extract_data_from_document(text)
            return text, data, {}

        return run

    if provider == "azure":
        from app.providers.factory import get_provider  # noqa: WPS433
        from app.main import _build_medical_context  # noqa: WPS433

        provider_obj = get_provider("azure")

        def run(pdf_bytes: bytes) -> tuple[str, dict, dict]:
            result = provider_obj.extract_text(pdf_bytes)
            text = result.text
            medical_entities = getattr(result, "medical_entities", {}) or {}
            medical_context = _build_medical_context(medical_entities)
            full_text = text + medical_context
            data = provider_obj.extract_structured_data(full_text)
            return full_text, data, medical_entities

        return run

    raise SystemExit(f"Provider desconhecido: {provider}")


def process_pdf(
    pdf_path: Path,
    golden_path: Path,
    force: bool,
    provider: str,
    run: Callable,
) -> str:
    """Processa um PDF e grava o golden. Retorna status: skipped|ok|error."""
    if golden_path.exists() and not force:
        return "skipped"

    pdf_bytes = pdf_path.read_bytes()
    extracted_text, structured_data, medical_entities = run(pdf_bytes)

    payload: dict[str, Any] = {
        "source_file": pdf_path.name,
        "provider": provider,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "text_length": len(extracted_text),
        "text_preview": extracted_text[:500],
        "extracted_text": extracted_text,
        "structured_data": structured_data,
    }
    if medical_entities:
        payload["medical_entities"] = medical_entities

    golden_path.parent.mkdir(parents=True, exist_ok=True)
    golden_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return "ok"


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
        default=None,
        help="Diretório de saída (default: tests/regression/golden para aws, golden-azure para azure)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Sobrescreve goldens existentes",
    )
    args = parser.parse_args()

    inputs_dir: Path = args.inputs
    golden_dir: Path = args.golden or (
        PROJECT_ROOT / "tests" / "regression" / (
            "golden" if args.provider == "aws" else "golden-azure"
        )
    )

    if not inputs_dir.exists():
        inputs_dir.mkdir(parents=True, exist_ok=True)
        print(
            f"AVISO: diretório de inputs criado agora: {inputs_dir}\n"
            "Copie >= 30 PDFs reais (TISS, laudos, solicitações) e rode novamente."
        )
        return 0
    golden_dir.mkdir(parents=True, exist_ok=True)

    pdfs = sorted(p for p in inputs_dir.glob("*.pdf") if p.is_file())
    if not pdfs:
        print(f"AVISO: nenhum PDF encontrado em {inputs_dir}.")
        return 0

    print(f"Encontrados {len(pdfs)} PDF(s). Importando pipeline {args.provider}...")
    try:
        run = _load_pipeline(args.provider)
    except Exception as exc:
        print(f"ERRO ao importar pipeline: {exc}", file=sys.stderr)
        traceback.print_exc()
        return 3

    counts = {"ok": 0, "skipped": 0, "error": 0}
    for pdf_path in pdfs:
        golden_path = golden_dir / f"{pdf_path.stem}.json"
        try:
            status = process_pdf(pdf_path, golden_path, args.force, args.provider, run)
        except Exception as exc:
            counts["error"] += 1
            print(f"  [ERRO] {pdf_path.name}: {exc}")
            traceback.print_exc()
            continue

        counts[status] += 1
        marker = {"ok": "+", "skipped": "=", "error": "x"}[status]
        print(f"  [{marker}] {pdf_path.name} -> {golden_path.relative_to(PROJECT_ROOT)}")

    print()
    print(f"Resumo: ok={counts['ok']} skipped={counts['skipped']} error={counts['error']}")
    return 0 if counts["error"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
