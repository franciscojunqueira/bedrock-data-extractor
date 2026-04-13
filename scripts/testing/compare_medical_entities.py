#!/usr/bin/env python3
"""
Compara entidades médicas entre golden files AWS e Azure.

Autor: Arquitetura de TI — Orizon
Data:  2026-04-12

AWS: entidades embarcadas como texto em ``extracted_text``
     (bloco ``=== ENTIDADES MÉDICAS DETECTADAS ===``)
Azure: entidades estruturadas no campo ``medical_entities``

Uso:
    python scripts/testing/compare_medical_entities.py
    python scripts/testing/compare_medical_entities.py --aws-golden DIR --azure-golden DIR
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

# Mapa do header em texto → chave do dict
HEADER_TO_KEY = {
    "Medicamentos": "medications",
    "Diagnósticos": "diagnoses",
    "Procedimentos": "procedures",
    "Exames": "test_results",
    "Estruturas anatômicas": "anatomy",
    "Expressões temporais": "time_expressions",
}


def parse_aws_entities(extracted_text: str) -> dict[str, list[str]]:
    """Parseia o bloco '=== ENTIDADES MÉDICAS DETECTADAS ===' do texto AWS."""
    result: dict[str, list[str]] = {}
    marker = "=== ENTIDADES MÉDICAS DETECTADAS ==="
    idx = extracted_text.find(marker)
    if idx == -1:
        return result

    block = extracted_text[idx + len(marker):]
    for line in block.split("\n"):
        line = line.strip()
        if not line:
            continue
        for header, key in HEADER_TO_KEY.items():
            if line.startswith(f"{header}:"):
                items = line[len(header) + 1:].strip()
                result[key] = [i.strip() for i in items.split(",") if i.strip()]
                break
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--aws-golden", type=Path,
        default=PROJECT_ROOT / "tests" / "regression" / "golden",
    )
    parser.add_argument(
        "--azure-golden", type=Path,
        default=PROJECT_ROOT / "tests" / "regression" / "golden-azure",
    )
    args = parser.parse_args()

    aws_files = sorted(args.aws_golden.glob("*.json"))
    azure_files = {p.stem: p for p in args.azure_golden.glob("*.json")}

    if not aws_files:
        print(f"Nenhum golden AWS em {args.aws_golden}")
        return 1
    if not azure_files:
        print(f"Nenhum golden Azure em {args.azure_golden}")
        return 1

    categories = ["medications", "diagnoses", "procedures", "test_results", "anatomy", "time_expressions"]
    aws_totals = {c: 0 for c in categories}
    azure_totals = {c: 0 for c in categories}
    aws_docs_with = 0
    azure_docs_with = 0
    compared = 0
    per_doc = []

    for aws_path in aws_files:
        stem = aws_path.stem
        azure_path = azure_files.get(stem)
        if not azure_path:
            continue
        compared += 1

        aws_data = json.loads(aws_path.read_text(encoding="utf-8"))
        azure_data = json.loads(azure_path.read_text(encoding="utf-8"))

        aws_ent = parse_aws_entities(aws_data.get("extracted_text", ""))
        azure_ent = azure_data.get("medical_entities", {})

        has_aws = any(aws_ent.get(c) for c in categories)
        has_azure = any(azure_ent.get(c) for c in categories)
        if has_aws:
            aws_docs_with += 1
        if has_azure:
            azure_docs_with += 1

        doc_row = {"file": aws_data.get("source_file", stem)}
        for c in categories:
            aws_items = aws_ent.get(c, [])
            azure_items = azure_ent.get(c, [])
            aws_totals[c] += len(aws_items)
            azure_totals[c] += len(azure_items)
            doc_row[f"aws_{c}"] = len(aws_items)
            doc_row[f"azure_{c}"] = len(azure_items)

        per_doc.append(doc_row)

    # --- Report ---
    print(f"\n{'='*70}")
    print(f" COMPARAÇÃO DE ENTIDADES MÉDICAS — AWS vs Azure ({compared} docs)")
    print(f"{'='*70}\n")

    print("1. TAXA DE DETECÇÃO")
    print(f"   AWS  (Comprehend Medical, EN): {aws_docs_with}/{compared} docs ({aws_docs_with/compared*100:.0f}%)")
    print(f"   Azure (TA4H, PT-BR):           {azure_docs_with}/{compared} docs ({azure_docs_with/compared*100:.0f}%)")
    print()

    print("2. ENTIDADES POR CATEGORIA")
    print(f"   {'Categoria':<25} {'AWS':>6} {'Azure':>8} {'Delta':>8} {'Ganho':>8}")
    print(f"   {'-'*25} {'-'*6} {'-'*8} {'-'*8} {'-'*8}")
    for c in categories:
        a = aws_totals[c]
        z = azure_totals[c]
        delta = z - a
        ganho = f"+{delta/a*100:.0f}%" if a > 0 else ("+" if z > 0 else "=")
        print(f"   {c:<25} {a:>6} {z:>8} {delta:>+8} {ganho:>8}")

    total_aws = sum(aws_totals.values())
    total_azure = sum(azure_totals.values())
    print(f"   {'-'*25} {'-'*6} {'-'*8} {'-'*8}")
    print(f"   {'TOTAL':<25} {total_aws:>6} {total_azure:>8} {total_azure-total_aws:>+8}")
    print()

    print("3. CATEGORIAS EXCLUSIVAS DO AZURE (TA4H)")
    for c in ["anatomy", "time_expressions"]:
        if azure_totals[c] > 0 and aws_totals[c] == 0:
            print(f"   {c}: {azure_totals[c]} entidades (não disponível no Comprehend Medical)")
    print()

    # Top docs by Azure advantage
    print("4. DOCS COM MAIOR GANHO AZURE")
    for doc in sorted(per_doc, key=lambda d: sum(d.get(f"azure_{c}", 0) - d.get(f"aws_{c}", 0) for c in categories), reverse=True)[:5]:
        aws_sum = sum(doc.get(f"aws_{c}", 0) for c in categories)
        azure_sum = sum(doc.get(f"azure_{c}", 0) for c in categories)
        print(f"   {doc['file']}: AWS={aws_sum} → Azure={azure_sum} (+{azure_sum-aws_sum})")

    print(f"\n{'='*70}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
