#!/usr/bin/env python3
"""
Gera golden files de baseline rodando o pipeline AWS atual sobre cada PDF
em ``tests/regression/inputs/`` e salvando o JSON resultante em
``tests/regression/golden/<basename>.json``.

Uso:
    python scripts/generate_baseline.py                # idempotente
    python scripts/generate_baseline.py --force        # sobrescreve goldens
    python scripts/generate_baseline.py --inputs DIR --golden DIR

Pré-requisitos:
- Variáveis AWS configuradas (.env carregado pelos módulos da app)
- Dependências instaladas (requirements.txt)

Saída por PDF:
{
  "source_file": "exemplo.pdf",
  "provider": "aws",
  "generated_at": "2026-04-07T12:34:56Z",
  "text_length": 12345,
  "text_preview": "primeiros 500 chars...",
  "extracted_text": "...",
  "structured_data": { ... }
}
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

# Garante que a raiz do projeto está no sys.path para importar `app.*`
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _import_pipeline():
    """Importa lazy para que --help funcione sem credenciais AWS."""
    from app.main import extract_text_from_pdf  # noqa: WPS433
    from app.bedrock_client import extract_data_from_document  # noqa: WPS433

    return extract_text_from_pdf, extract_data_from_document


def process_pdf(
    pdf_path: Path,
    golden_path: Path,
    force: bool,
    extract_text_from_pdf,
    extract_data_from_document,
) -> str:
    """Processa um PDF e grava o golden. Retorna status: skipped|ok|error."""
    if golden_path.exists() and not force:
        return "skipped"

    pdf_bytes = pdf_path.read_bytes()
    extracted_text = extract_text_from_pdf(pdf_bytes)
    structured_data = extract_data_from_document(extracted_text)

    payload = {
        "source_file": pdf_path.name,
        "provider": "aws",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "text_length": len(extracted_text),
        "text_preview": extracted_text[:500],
        "extracted_text": extracted_text,
        "structured_data": structured_data,
    }

    golden_path.parent.mkdir(parents=True, exist_ok=True)
    golden_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return "ok"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--inputs",
        type=Path,
        default=PROJECT_ROOT / "tests" / "regression" / "inputs",
        help="Diretório contendo PDFs de entrada (default: tests/regression/inputs)",
    )
    parser.add_argument(
        "--golden",
        type=Path,
        default=PROJECT_ROOT / "tests" / "regression" / "golden",
        help="Diretório de saída dos golden files (default: tests/regression/golden)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Sobrescreve goldens existentes (default: skipa)",
    )
    args = parser.parse_args()

    inputs_dir: Path = args.inputs
    golden_dir: Path = args.golden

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
        print("Copie >= 30 PDFs reais (TISS, laudos, solicitações) e rode novamente.")
        return 0

    print(f"Encontrados {len(pdfs)} PDF(s). Importando pipeline AWS...")
    try:
        extract_text_from_pdf, extract_data_from_document = _import_pipeline()
    except Exception as exc:  # pragma: no cover - import-time fail
        print(f"ERRO ao importar pipeline: {exc}", file=sys.stderr)
        traceback.print_exc()
        return 3

    counts = {"ok": 0, "skipped": 0, "error": 0}
    for pdf_path in pdfs:
        golden_path = golden_dir / f"{pdf_path.stem}.json"
        try:
            status = process_pdf(
                pdf_path,
                golden_path,
                args.force,
                extract_text_from_pdf,
                extract_data_from_document,
            )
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
