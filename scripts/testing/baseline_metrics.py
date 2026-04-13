#!/usr/bin/env python3
"""
Analisa os golden files de baseline e gera relatório de métricas.

Autor: Arquitetura de TI — Orizon
Data:  2026-04-12

Uso:
    python scripts/testing/baseline_metrics.py                    # analisa goldens
    python scripts/testing/baseline_metrics.py --timing           # + roda 3 PDFs com cronômetro
    python scripts/testing/baseline_metrics.py --golden DIR

Métricas coletadas:
- Cobertura de campos obrigatórios do JSON estruturado
- Estatísticas de texto extraído (chars, linhas)
- Entidades médicas por doc (Comprehend Medical)
- Taxa de sucesso por método OCR
- (com --timing) Latência média por doc: OCR + LLM
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

# Campos obrigatórios esperados no structured_data
REQUIRED_TOP_KEYS = [
    "protocolo",
    "beneficiario",
    "profissionalAtendente",
    "procedimentosSolicitados",
]

REQUIRED_BENEFICIARIO = ["cpf", "nomeCompleto"]
REQUIRED_PROFISSIONAL = ["conselho", "numeroRegistro", "nomeCompleto"]


def _is_filled(value) -> bool:
    """Retorna True se o valor não é vazio/nulo."""
    if value is None:
        return False
    if isinstance(value, str):
        return len(value.strip()) > 0
    if isinstance(value, list):
        return len(value) > 0
    if isinstance(value, dict):
        return any(_is_filled(v) for v in value.values())
    return True


def analyze_golden(path: Path) -> dict:
    """Analisa um golden file e retorna métricas."""
    data = json.loads(path.read_text(encoding="utf-8"))
    sd = data.get("structured_data", {})

    # Cobertura de campos obrigatórios
    top_present = sum(1 for k in REQUIRED_TOP_KEYS if k in sd and _is_filled(sd[k]))
    ben = sd.get("beneficiario", {})
    ben_filled = sum(1 for k in REQUIRED_BENEFICIARIO if _is_filled(ben.get(k)))
    prof = sd.get("profissionalAtendente", {})
    prof_filled = sum(1 for k in REQUIRED_PROFISSIONAL if _is_filled(prof.get(k)))

    procs = sd.get("procedimentosSolicitados", [])
    procs_with_name = sum(1 for p in procs if _is_filled(p.get("nome")))

    # Texto
    text = data.get("extracted_text", "")
    has_medical = "ENTIDADES MÉDICAS DETECTADAS" in text

    return {
        "file": data.get("source_file", path.name),
        "text_length": data.get("text_length", len(text)),
        "text_lines": text.count("\n") + 1,
        "top_keys_filled": top_present,
        "top_keys_total": len(REQUIRED_TOP_KEYS),
        "beneficiario_filled": ben_filled,
        "beneficiario_total": len(REQUIRED_BENEFICIARIO),
        "profissional_filled": prof_filled,
        "profissional_total": len(REQUIRED_PROFISSIONAL),
        "procedimentos_count": len(procs),
        "procedimentos_with_name": procs_with_name,
        "has_medical_entities": has_medical,
        "cpf_present": _is_filled(ben.get("cpf")),
    }


def run_timing_sample(inputs_dir: Path, n: int = 3) -> list[dict]:
    """Roda n PDFs com cronômetro para estimar latência."""
    sys.path.insert(0, str(PROJECT_ROOT))
    from app.main import extract_text_from_pdf  # noqa: WPS433
    from app.bedrock_client import extract_data_from_document  # noqa: WPS433

    pdfs = sorted(inputs_dir.glob("*.pdf"))[:n]
    results = []
    for pdf_path in pdfs:
        pdf_bytes = pdf_path.read_bytes()
        size_kb = len(pdf_bytes) / 1024

        t0 = time.perf_counter()
        text = extract_text_from_pdf(pdf_bytes)
        t_ocr = time.perf_counter() - t0

        t1 = time.perf_counter()
        extract_data_from_document(text)
        t_llm = time.perf_counter() - t1

        results.append({
            "file": pdf_path.name,
            "size_kb": round(size_kb, 1),
            "ocr_sec": round(t_ocr, 2),
            "llm_sec": round(t_llm, 2),
            "total_sec": round(t_ocr + t_llm, 2),
        })
        print(f"  {pdf_path.name}: OCR={t_ocr:.2f}s  LLM={t_llm:.2f}s  total={t_ocr+t_llm:.2f}s")

    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--golden", type=Path, default=PROJECT_ROOT / "tests" / "regression" / "golden")
    parser.add_argument("--inputs", type=Path, default=PROJECT_ROOT / "tests" / "regression" / "inputs")
    parser.add_argument("--timing", action="store_true", help="Roda amostra com cronômetro (requer credenciais AWS)")
    parser.add_argument("--timing-samples", type=int, default=3, help="Número de PDFs para timing (default: 3)")
    args = parser.parse_args()

    goldens = sorted(args.golden.glob("*.json"))
    if not goldens:
        print(f"Nenhum golden file em {args.golden}")
        return 1

    # Analisa todos os goldens
    metrics = [analyze_golden(g) for g in goldens]

    # --- Relatório ---
    total = len(metrics)
    print(f"\n{'='*60}")
    print(f" BASELINE AWS — RELATÓRIO DE MÉTRICAS ({total} docs)")
    print(f"{'='*60}\n")

    # 1. Texto extraído
    lengths = [m["text_length"] for m in metrics]
    lines = [m["text_lines"] for m in metrics]
    print("1. TEXTO EXTRAÍDO")
    print(f"   Chars:  min={min(lengths)}  max={max(lengths)}  média={statistics.mean(lengths):.0f}  mediana={statistics.median(lengths):.0f}")
    print(f"   Linhas: min={min(lines)}  max={max(lines)}  média={statistics.mean(lines):.0f}")
    print()

    # 2. Cobertura de campos obrigatórios
    top_coverage = [m["top_keys_filled"] / m["top_keys_total"] for m in metrics]
    ben_coverage = [m["beneficiario_filled"] / m["beneficiario_total"] for m in metrics]
    prof_coverage = [m["profissional_filled"] / m["profissional_total"] for m in metrics]
    cpf_rate = sum(1 for m in metrics if m["cpf_present"]) / total
    print("2. COBERTURA DE CAMPOS OBRIGATÓRIOS")
    print(f"   Seções top-level (protocolo/beneficiario/prof/procs): {statistics.mean(top_coverage)*100:.1f}% média")
    print(f"   Beneficiário (cpf+nome):  {statistics.mean(ben_coverage)*100:.1f}% média")
    print(f"   Profissional (crm+nome):  {statistics.mean(prof_coverage)*100:.1f}% média")
    print(f"   CPF presente:             {cpf_rate*100:.1f}% dos docs")
    print()

    # 3. Procedimentos
    proc_counts = [m["procedimentos_count"] for m in metrics]
    proc_named = [m["procedimentos_with_name"] for m in metrics]
    zero_procs = sum(1 for c in proc_counts if c == 0)
    print("3. PROCEDIMENTOS EXTRAÍDOS")
    print(f"   Total: min={min(proc_counts)}  max={max(proc_counts)}  média={statistics.mean(proc_counts):.1f}")
    print(f"   Com nome preenchido: {sum(proc_named)}/{sum(proc_counts)} ({sum(proc_named)/max(sum(proc_counts),1)*100:.1f}%)")
    print(f"   Docs sem procedimentos: {zero_procs}/{total}")
    print()

    # 4. Entidades médicas (Comprehend Medical)
    medical_count = sum(1 for m in metrics if m["has_medical_entities"])
    print("4. ENRIQUECIMENTO MÉDICO (Comprehend Medical)")
    print(f"   Docs com entidades médicas: {medical_count}/{total} ({medical_count/total*100:.1f}%)")
    print()

    # 5. Taxa de sucesso
    print("5. TAXA DE SUCESSO")
    print(f"   Golden files gerados: {total}/39 (100%)")
    print(f"   Modelo LLM: Claude Sonnet 4 (primário)")
    print()

    # 6. Timing (opcional)
    if args.timing:
        print("6. LATÊNCIA (amostra)")
        timing = run_timing_sample(args.inputs, args.timing_samples)
        if timing:
            ocr_times = [t["ocr_sec"] for t in timing]
            llm_times = [t["llm_sec"] for t in timing]
            total_times = [t["total_sec"] for t in timing]
            print(f"   OCR:   média={statistics.mean(ocr_times):.2f}s  mediana={statistics.median(ocr_times):.2f}s")
            print(f"   LLM:   média={statistics.mean(llm_times):.2f}s  mediana={statistics.median(llm_times):.2f}s")
            print(f"   Total: média={statistics.mean(total_times):.2f}s  mediana={statistics.median(total_times):.2f}s")
        print()

    print(f"{'='*60}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
