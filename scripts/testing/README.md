# scripts/testing — Testes de carga, regressao e benchmark

Scripts para carga de testes em massa, regressao contra golden files,
benchmark de modelos LLM e comparacao de providers.

## Pre-requisitos

- Python 3.10+ com dependencias do projeto (`pip install -r requirements.txt`)
- Para load-test: `.env.loadtest` na raiz do repo (veja `.env.loadtest.example`)
- Para regressao/benchmark: `.env` ou `.env.azure.dev` com credenciais do provider

## Scripts

### test-classification.sh

Testa as capacidades de classificacao automatica contra endpoints reais,
com selecao de fases para evitar re-executar testes ja validados.

```bash
./scripts/testing/test-classification.sh                        # todas as fases
./scripts/testing/test-classification.sh --phase classify       # so POST /api/classify
./scripts/testing/test-classification.sh --phase sync           # so POST /api/extract schema=auto
./scripts/testing/test-classification.sh --phase async          # so POST /api/extract/async schema=auto
./scripts/testing/test-classification.sh --phase classify,sync  # duas fases
./scripts/testing/test-classification.sh -n 5                   # primeiros 5 arquivos
./scripts/testing/test-classification.sh --images-only          # so imagens (JPEG, PNG, TIFF, BMP)
./scripts/testing/test-classification.sh --pdfs-only -n 10      # primeiros 10 PDFs
./scripts/testing/test-classification.sh --json report.json     # salvar relatorio JSON
```

Fases:
- **classify** — `POST /api/classify` (classificacao sem extracao, rapido e barato)
- **sync** — `POST /api/extract schema=auto` (classificacao + extracao sincrona)
- **async** — `POST /api/extract/async schema=auto` (classificacao + extracao assincrona com polling)

Opcoes:
- `--phase FASES` — fases a executar, separadas por virgula (default: todas)
- `-n NUM` — maximo de arquivos (default: todos)
- `-d DIR` — diretorio de inputs (default: `tests/regression/inputs/`)
- `--pdfs-only` / `--images-only` — filtrar por tipo de arquivo
- `--min-conf N` — confidence minima aceitavel (default: 0.0)
- `--json PATH` — salvar relatorio JSON

Usa `.env.loadtest` (mesmo do load-test.sh) para autenticacao.

### load-test.sh

Carga de testes em massa via API, distribuindo arquivos entre multiplos
clients 3scale.

```bash
./scripts/testing/load-test.sh                  # todos os arquivos, 4 paralelos
./scripts/testing/load-test.sh -c 8             # 8 paralelos
./scripts/testing/load-test.sh -n 20            # primeiros 20 arquivos
./scripts/testing/load-test.sh -s tiss-medico   # schema especifico
```

Opcoes:
- `-c NUM` — concorrencia (default: 4)
- `-n NUM` — maximo de arquivos (default: todos)
- `-s NAME` — schema de extracao (default: tiss-medico)
- `-d DIR` — diretorio de inputs (default: `tests/regression/inputs/`)
- `-b NUM` — batch size para renovar tokens (default: 12)

Tokens OIDC sao renovados automaticamente a cada batch.

### client_async_demo.py

Cliente CLI para testar o fluxo async (polling ou callback webhook).

```bash
# Modo polling
python scripts/testing/client_async_demo.py poll --pdf arquivo.pdf

# Modo callback (levanta server HTTP para receber webhook)
python scripts/testing/client_async_demo.py callback \
  --pdf arquivo.pdf \
  --listen-port 9000 \
  --callback-url http://localhost:9000/webhook
```

- Autenticacao via client_credentials (env vars `CLIENT_ID`, `CLIENT_SECRET`)
- Validacao HMAC-SHA256 do callback
- Tambem usado dentro do cluster via ConfigMap (veja `k8s/samples/`)

### run_regression.py

Regressao automatizada contra golden files.

```bash
python scripts/testing/run_regression.py                          # provider aws
python scripts/testing/run_regression.py --provider azure         # provider azure
python scripts/testing/run_regression.py --threshold 0.95         # threshold custom
python scripts/testing/run_regression.py --json report.json       # saida JSON
```

Compara saida atual do pipeline com golden files em `tests/regression/golden/`.
Reporta campos faltando, divergencias por campo e paridade total.
Exit code != 0 se paridade < threshold.

### generate_baseline.py

Gera golden files rodando o pipeline sobre PDFs de teste.

```bash
python scripts/testing/generate_baseline.py                          # provider aws
python scripts/testing/generate_baseline.py --provider azure         # provider azure
python scripts/testing/generate_baseline.py --force                  # sobrescreve
```

Processa cada PDF em `tests/regression/inputs/` e salva resultado em
`tests/regression/golden/`. Saida inclui texto extraido, dados estruturados
e (para Azure) entidades medicas.

### benchmark_models.py

Benchmark comparativo de modelos LLM.

```bash
python scripts/testing/benchmark_models.py                                    # todos os modelos
python scripts/testing/benchmark_models.py --models gpt-4-1,mistral-large-3   # modelos especificos
python scripts/testing/benchmark_models.py --samples 5                        # amostra rapida
python scripts/testing/benchmark_models.py --json report.json                 # saida JSON
```

Roda cada modelo contra golden files e coleta:
- Paridade vs baseline
- Latencia (media, mediana, p95)
- Taxa de sucesso

Modelos testados: mistral-large-3, gpt-4-1, mistral-medium-2505.
Configs: default, json-mode, system-prompt+json, temp-0.

### baseline_metrics.py

Analise de metricas dos golden files (baseline AWS).

```bash
python scripts/testing/baseline_metrics.py                 # analisa goldens
python scripts/testing/baseline_metrics.py --timing        # + latencia (3 PDFs)
```

Metricas: cobertura de campos, estatisticas de texto, entidades medicas
(Comprehend Medical), taxa de sucesso por metodo OCR.

### compare_medical_entities.py

Comparacao de entidades medicas entre providers AWS e Azure.

```bash
python scripts/testing/compare_medical_entities.py
python scripts/testing/compare_medical_entities.py --aws-golden DIR --azure-golden DIR
```

Categorias comparadas: medicamentos, diagnosticos, procedimentos,
resultados de exames, anatomia, expressoes temporais.

## Fluxo tipico

```bash
# 1. Gerar baseline (uma vez por provider)
python scripts/testing/generate_baseline.py --provider azure

# 2. Rodar regressao
python scripts/testing/run_regression.py --provider azure

# 3. Benchmark de modelos
python scripts/testing/benchmark_models.py --json reports/benchmark.json

# 4. Validar classificacao automatica (por fases)
./scripts/testing/test-classification.sh --phase classify -n 10   # rapido, so classify
./scripts/testing/test-classification.sh --phase sync              # sync com auto
./scripts/testing/test-classification.sh --phase async -n 5        # async com auto

# 5. Carga de testes (validar performance)
./scripts/testing/load-test.sh -c 8
```
