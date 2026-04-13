#!/usr/bin/env python3
"""
Benchmark de modelos LLM para extração de documentos médicos.

Autor: Arquitetura de TI — Orizon
Data:  2026-04-12

Roda cada modelo isoladamente nos PDFs de regressão e coleta:
- Paridade vs golden files AWS
- Latência por doc (somente LLM, OCR é constante)
- Tokens in/out
- Taxa de sucesso

Uso:
    python scripts/testing/benchmark_models.py
    python scripts/testing/benchmark_models.py --models gpt-4-1,mistral-large-3
    python scripts/testing/benchmark_models.py --samples 5   # amostra rápida
    python scripts/testing/benchmark_models.py --json reports/benchmark.json
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Importa depois do sys.path
from scripts.testing.run_regression import diff_structured  # noqa: E402

DEFAULT_MODELS = ["mistral-large-3", "gpt-4-1", "mistral-medium-2505"]

# Configs a testar por modelo (além do default)
CONFIGS = [
    {"label": "default", "env": {}},
    {"label": "json-mode", "env": {"FOUNDRY_JSON_MODE": "true"}},
    {"label": "system-prompt+json", "env": {
        "FOUNDRY_JSON_MODE": "true",
        "FOUNDRY_SYSTEM_PROMPT": "Você é um sistema de extração de dados médicos brasileiros. Retorne APENAS JSON válido no formato solicitado, sem explicações.",
    }},
    {"label": "temp-0", "env": {"FOUNDRY_TEMPERATURE": "0.0"}},
]


def _load_azure_provider():
    """Carrega o provider Azure (reutiliza OCR, troca modelo por env var)."""
    from app.providers.factory import get_provider
    return get_provider("azure")


def _run_extraction(provider, pdf_bytes: bytes, text_cache: dict, pdf_name: str) -> tuple[float, dict, int, int]:
    """Roda extração com o provider. Cacheia texto OCR entre configs.

    Returns: (llm_seconds, structured_data, tokens_in, tokens_out)
    """
    # OCR é constante — cacheia para isolar tempo do LLM
    if pdf_name not in text_cache:
        result = provider.extract_text(pdf_bytes)
        text_cache[pdf_name] = result.text

    text = text_cache[pdf_name]

    t0 = time.perf_counter()
    data = provider.extract_structured_data(text)
    llm_sec = time.perf_counter() - t0

    return llm_sec, data, 0, 0  # tokens are logged via telemetry, not returned


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--models", type=str, default=",".join(DEFAULT_MODELS),
        help=f"Modelos a testar (csv). Default: {','.join(DEFAULT_MODELS)}",
    )
    parser.add_argument(
        "--configs", type=str, default=None,
        help="Configs a testar (csv de labels). Default: todas",
    )
    parser.add_argument(
        "--inputs", type=Path,
        default=PROJECT_ROOT / "tests" / "regression" / "inputs",
    )
    parser.add_argument(
        "--golden", type=Path,
        default=PROJECT_ROOT / "tests" / "regression" / "golden",
    )
    parser.add_argument("--samples", type=int, default=0, help="Limita a N PDFs (0=todos)")
    parser.add_argument("--json", type=Path, default=None, help="Salvar relatório JSON")
    args = parser.parse_args()

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    config_labels = (
        [c.strip() for c in args.configs.split(",")]
        if args.configs else [c["label"] for c in CONFIGS]
    )
    configs = [c for c in CONFIGS if c["label"] in config_labels]

    pdfs = sorted(args.inputs.glob("*.pdf"))
    if args.samples > 0:
        pdfs = pdfs[:args.samples]

    goldens = {}
    for p in pdfs:
        gp = args.golden / f"{p.stem}.json"
        if gp.exists():
            g = json.loads(gp.read_text(encoding="utf-8"))
            goldens[p.name] = g.get("structured_data", {})

    print(f"Benchmark: {len(models)} modelos × {len(configs)} configs × {len(pdfs)} PDFs")
    print(f"Modelos: {models}")
    print(f"Configs: {[c['label'] for c in configs]}")
    print()

    results: list[dict[str, Any]] = []
    text_cache: dict[str, str] = {}

    for model_id in models:
        for config in configs:
            label = f"{model_id}/{config['label']}"
            print(f"\n{'='*60}")
            print(f"  {label}")
            print(f"{'='*60}")

            # Set env vars for this config
            old_env = {}
            os.environ["FOUNDRY_MODELS"] = model_id
            for k, v in config["env"].items():
                old_env[k] = os.environ.get(k)
                os.environ[k] = v

            try:
                provider = _load_azure_provider()
            except Exception as e:
                print(f"  ERRO ao carregar provider: {e}")
                # Restore env
                for k in config["env"]:
                    if old_env.get(k) is not None:
                        os.environ[k] = old_env[k]
                    else:
                        os.environ.pop(k, None)
                continue

            doc_results = []
            for pdf_path in pdfs:
                golden = goldens.get(pdf_path.name)
                if not golden:
                    continue

                try:
                    llm_sec, data, tok_in, tok_out = _run_extraction(
                        provider, pdf_path.read_bytes(), text_cache, pdf_path.name
                    )
                    report = diff_structured(golden, data)
                    doc_results.append({
                        "file": pdf_path.name,
                        "parity": report["parity"],
                        "llm_sec": round(llm_sec, 2),
                        "matches": report["matches"],
                        "total": report["total_fields"],
                    })
                    print(f"  [{report['parity']:.0%}] {pdf_path.name} ({llm_sec:.1f}s)")

                except Exception as e:
                    doc_results.append({
                        "file": pdf_path.name,
                        "parity": 0.0,
                        "llm_sec": 0,
                        "error": str(e)[:100],
                    })
                    print(f"  [ERRO] {pdf_path.name}: {str(e)[:80]}")

            # Restore env
            for k in config["env"]:
                if old_env.get(k) is not None:
                    os.environ[k] = old_env[k]
                else:
                    os.environ.pop(k, None)
            os.environ.pop("FOUNDRY_MODELS", None)

            # Aggregate
            parities = [d["parity"] for d in doc_results if "error" not in d]
            latencies = [d["llm_sec"] for d in doc_results if "error" not in d]
            errors = sum(1 for d in doc_results if "error" in d)

            agg = {
                "model": model_id,
                "config": config["label"],
                "label": label,
                "docs": len(doc_results),
                "errors": errors,
                "parity_mean": round(statistics.mean(parities), 4) if parities else 0,
                "parity_median": round(statistics.median(parities), 4) if parities else 0,
                "parity_min": round(min(parities), 4) if parities else 0,
                "latency_mean": round(statistics.mean(latencies), 2) if latencies else 0,
                "latency_median": round(statistics.median(latencies), 2) if latencies else 0,
                "latency_p95": round(sorted(latencies)[int(len(latencies) * 0.95)] if latencies else 0, 2),
                "per_doc": doc_results,
            }
            results.append(agg)

            print(f"\n  Resumo {label}:")
            print(f"    Paridade: média={agg['parity_mean']:.2%} mediana={agg['parity_median']:.2%} min={agg['parity_min']:.2%}")
            print(f"    Latência: média={agg['latency_mean']:.1f}s mediana={agg['latency_median']:.1f}s p95={agg['latency_p95']:.1f}s")
            print(f"    Erros: {errors}/{len(doc_results)}")

    # Final summary table
    print(f"\n\n{'='*80}")
    print(f" RESUMO DO BENCHMARK")
    print(f"{'='*80}\n")
    print(f"{'Modelo/Config':<40} {'Paridade':>10} {'Latência':>10} {'Erros':>8}")
    print(f"{'-'*40} {'-'*10} {'-'*10} {'-'*8}")
    for r in sorted(results, key=lambda x: -x["parity_mean"]):
        print(f"{r['label']:<40} {r['parity_mean']:>9.2%} {r['latency_mean']:>9.1f}s {r['errors']:>8}")

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps({
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "models": models,
                "configs": [c["label"] for c in configs],
                "results": results,
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"\nRelatório JSON salvo em: {args.json}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
