# Plano de Migração — AWS → Azure

**Projeto:** pdf-health-data-extractor
**Data:** 2026-04-07
**Documento base:** [AZURE_PORTABILITY_ANALYSIS.md](AZURE_PORTABILITY_ANALYSIS.md)
**Branch:** `feature/azure-migration`
**Estratégia:** migração incremental com abstração de provider, feature flags e execução dual (AWS + Azure) durante transição.

---

## 0. Decisões registradas durante a execução

Decisões tomadas após descobertas concretas durante o provisionamento. Este bloco deve ser lido **antes** do plano original, pois substitui parte dele.

### D1 — LLM: OpenAI em vez de Claude (decidido 2026-04-07)

**Contexto:** planejamos usar Claude Sonnet 4.6 / Haiku 4.5 no Foundry para manter paridade com o BEDROCK_MODELS original.

**Descoberta:** a subscription `Orizon-Sandbox` tem `quotaId=MSDNDevTest_2014-09-01`. A documentação oficial Microsoft ([use-foundry-models-claude#api-quotas-and-limits](https://learn.microsoft.com/azure/foundry/foundry-models/how-to/use-foundry-models-claude)) é explícita:

> *"Currently, only Enterprise and MCA-E subscriptions are eligible for Claude model usage in Foundry."*

Quotas Claude em subscriptions DevTest = **0 por design**, não via quota request comum. Das 10 subscriptions da Orizon, 5 são Enterprise (ex.: `Orizon-HUB`, `Orizon-Produtos-e-Serviços-PRD`) mas estão fora de escopo para dev.

**Decisão:** usar OpenAI nativo do Foundry como substituto funcional. Testes reais com prompt de extração TISS sintético confirmaram qualidade equivalente em todos os 3 modelos testados.

**Cascata escolhida (equivale ao `BEDROCK_MODELS`):**

| Posição | Modelo Foundry | Substitui | Justificativa |
|---|---|---|---|
| 1 primário | `gpt-4-1` (GPT-4.1, GA) | claude-sonnet-4-6 | 3.65s, 264 tok out — extração idêntica com 7× menos latência |
| 2 fallback | `gpt-5` (GA) | — | Reasoning profundo para casos ambíguos (26.6s, 1565 tok) |
| 3 fallback | `gpt-5-mini` (GA) | claude-haiku-4-5 | Meio-termo custo/latência (16.2s, 838 tok) |

**Reversibilidade:** se no futuro o projeto migrar para subscription Enterprise, rodar `DEPLOY_CLAUDE=true ./scripts/azure/deploy_models.sh dev` adiciona Claude à cascata sem mudar nenhum código de aplicação.

**Impacto no plano:** Fase 3 (LLM swap) agora adapta `bedrock_client.py` para `AzureProvider` que usa o **openai SDK (`AzureOpenAI`)** ao invés do `anthropic SDK (AnthropicFoundry)`. A lógica de retry/backoff/fallback de modelos é portada 1:1, só muda a API do cliente.

### D2 — Baseline AWS: adiado (decidido 2026-04-07)

**Contexto:** Fase 0 previa gerar golden files rodando o pipeline AWS atual contra dataset de regressão para validação de paridade nas fases seguintes.

**Descoberta:** a conta AWS `168949692203` tem quota Bedrock = 0 (mesma natureza do bloqueio Azure Claude: todas as cotas Claude Sonnet / Haiku / Llama estão zeradas conta-wide). Um caso de suporte está aberto desde 13/mar/2026 pedindo cotas — sem resolução.

**Decisão:** prosseguir com as fases Azure sem baseline. Validação de paridade nas Fases 3-10 será **manual/visual** até que AWS libere cotas. Quando isso acontecer, retomaremos Fase 0 retroativamente.

**Impacto no plano:** critério "paridade ≥ 98%" das Fases 3-10 fica como **goal futuro**, não gate imediato. Validação interina é confirmar que JSONs gerados são estruturalmente válidos e contêm os campos esperados.

**Status 2026-04-10:** superado por **D3** — baseline executado com stack completo na conta original. Ver D3.

---

### D3 — Baseline AWS: executado com stack completo (2026-04-10)

**Contexto:** D2 havia adiado a Fase 0 por falta de cotas Bedrock na conta `168949692203`. A Orizon forneceu novas credenciais (`fjunqueira-orizon`) na mesma conta, agora com acesso completo a Claude Sonnet 4, Haiku 4.5, Llama 4 Maverick, Comprehend Medical e Rekognition.

**Execução:** `python scripts/testing/generate_baseline.py --force` → **39/39 sucesso, 0 erros**. Golden files em [tests/regression/golden/](../tests/regression/golden/) (39 JSONs).

**Stack efetivo do baseline:**

| Componente | Serviço usado | Notas |
|---|---|---|
| LLM | `us.anthropic.claude-sonnet-4-20250514-v1:0` | Modelo primário da cascata, sem fallback necessário |
| OCR (PDFs nativos) | Amazon Textract (direto) | Minoria dos docs |
| OCR (PDFs escaneados) | Amazon Rekognition `DetectText` | Maioria dos docs |
| Enriquecimento médico | Amazon Comprehend Medical | Ativo, ~50-228 entidades por doc |

**Bug corrigido durante a execução:** Rekognition `DetectText` tem limite de 5MB por imagem. Duas páginas renderizadas a 300 DPI estouravam o limite. Fix em `aws_fallback.py`: (1) redução automática de DPI 300→150 para páginas PNG > 5MB, e (2) generalização do fallback Rekognition → Textract-PNG para qualquer erro (antes só tratava `AccessDeniedException`).

**Impacto no plano:**

- ✅ Fase 0.5 concluída — baseline limpo com o stack AWS completo.
- ✅ Critério "paridade de JSON ≥ 98%" das Fases 3-10 agora é mensurável contra a configuração real de produção (Claude Sonnet 4 + Comprehend Medical + Rekognition).
- Pendente: item 0.6 (métricas de tempo/custo por doc).

**Métricas coletadas:** pendente — o script atual não mede tempo/custo por doc. Criar `scripts/testing/baseline_metrics.py` em follow-up se necessário para cumprir item 0.6 do plano.

### D4 — Deploy em OpenShift on-prem ao invés de Azure Container Apps (decidido 2026-04-10)

**Contexto:** o plano original (Fase 9) previa Azure Container Apps como runtime. A Orizon já possui cluster OpenShift (`ocpdh.orizon.local`) com namespace `lab-arquitetura` e um deploy `extract-documents` v1 ativo (mas falhando em PDFs escaneados por usar apenas pypdf).

**Decisão:** deploy no OpenShift da Orizon via build local com `podman` e push para `quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents`. Reutilizar deployment, service, route e secret já existentes — apenas atualizar imagem e secret.

**Justificativa:**
- Infra OpenShift já existe e está operacional (deployment, route, service, secret provisionados)
- Reduz dependência de runtime Azure — serviços AI Azure são consumidos como APIs remotas, mas o compute fica on-prem
- Alinhamento com padrão de deploy da Orizon (Quay + OpenShift)
- Sem custo incremental de compute Azure (Container Apps)

**Impacto no plano:**
- Fase 9 reescrita para OpenShift + Podman + Quay
- Fase 11 (cutover) e runbook ajustados para `oc` CLI
- Removido Azure Container Registry da lista de recursos
- Autenticação nos serviços Azure via API keys em secret OpenShift (não Managed Identity — a MI só se aplica a workloads rodando dentro do Azure)

---

## 1. Princípios norteadores

1. **Zero downtime lógico**: o endpoint `/api/extract` nunca deve quebrar durante a migração. Provider é selecionado em runtime por env var.
2. **Paridade antes de corte**: só migrar tráfego depois de validar paridade ≥ 98% em suite de regressão com documentos reais TISS/laudos.
3. **Interface estável**: o contrato `extract_data_from_document(text) → dict` e `extract_text_from_pdf(bytes) → str` permanece. Só a implementação muda.
4. **Secrets nunca no código**: Key Vault + Managed Identity desde o dia 1 em ambientes não-locais.
5. **Observabilidade antes de carga**: instrumentar com Application Insights antes de promover Azure a produção.
6. **Rollback trivial**: reverter é mudar `PROVIDER=aws` e reiniciar o processo.

---

## 2. Arquitetura-alvo

```
┌─────────────────────────────────────────────────────────────────┐
│                     FastAPI (app/main.py)                       │
│                                                                 │
│   POST /api/extract                                             │
│         │                                                       │
│         ▼                                                       │
│   ┌─────────────────────┐                                       │
│   │ ExtractorProvider   │  ← selecionado por env PROVIDER       │
│   │ (interface)         │                                       │
│   └──────────┬──────────┘                                       │
│              │                                                  │
│       ┌──────┴──────┐                                           │
│       ▼             ▼                                           │
│  AwsProvider   AzureProvider                                    │
│  (legado)      (novo)                                           │
└──────────────────────┬──────────────────────────────────────────┘
                       │
          ┌────────────┼─────────────┐
          ▼            ▼             ▼
   Document       Vision v4.0    Text Analytics
   Intelligence   Read OCR       for Health
   (prebuilt-     (fallback)     (enrichment)
    layout)
                       │
                       ▼
            Foundry Models (Claude Sonnet 4.6)
                       │
                       ▼
                 JSON estruturado
```

**Recursos Azure a provisionar:**

| Recurso | SKU/Tier | Região | Finalidade |
|---|---|---|---|
| Resource Group `rg-pdfhealth-dev` (+ `rg-pdfhealth-dev-foundry`) | — | Brazil South (infra) + East US 2 (Foundry) | Contêiner lógico |
| Microsoft Foundry project | Standard | East US 2 | Deploy Claude Sonnet 4.6, Haiku 4.5 |
| Azure AI Document Intelligence | S0 | Brazil South | OCR principal |
| Azure AI Language (Text Analytics) | S | Brazil South | Text Analytics for Health |
| Azure AI Vision | S1 | Brazil South | OCR fallback |
| Azure Storage Account | Standard LRS | Brazil South | Blob temp (opcional) + logs |
| Azure Key Vault | Standard | Brazil South | Secrets, keys |
| Application Insights | — | Brazil South | Telemetria |
| Managed Identity (user-assigned) | — | — | Auth para todos os serviços |
| OpenShift (Orizon on-prem) | Deployment `extract-documents` | `lab-arquitetura` @ `ocpdh.orizon.local` | Hospedar o FastAPI |
| Quay Registry (Orizon on-prem) | `quay-corp.orizon.com.br/ocpdh_lab-arquitetura` | — | Registry de imagens |

---

## 3. Fases do plano

### Fase 0 — Preparação (pré-requisitos)

**Objetivo:** garantir infra, acessos e baseline antes de tocar código.

- [x] 0.1. Criar subscription Azure (ou validar existente) com billing ativo — obrigatório para Foundry Marketplace
- [x] 0.2. Verificar disponibilidade de Claude na região East US 2 *(bloqueado por quotaId DevTest — ver D1)*
- [x] 0.3. Congelar versão atual como release `v3.0-aws-final` (tag git) — `505752e`
- [x] 0.4. Coletar **dataset de regressão**: 39 PDFs reais em [tests/regression/inputs/](../tests/regression/inputs/) (TISS + laudos + solicitações)
- [x] 0.5. Executar a suite atual e registrar JSON de saída por documento como **baseline AWS** (golden files) — 39/39 em [tests/regression/golden/](../tests/regression/golden/). Ver **D3** para ressalvas (Llama-4 ao invés de Claude, sem Comprehend Medical).
- [x] 0.6. Documentar métricas atuais — via `scripts/testing/baseline_metrics.py --timing`:
    - Texto: média 2105 chars/doc, mediana 1736
    - Cobertura campos obrigatórios: 98.1% seções top-level, 82.1% beneficiário, 96.6% profissional
    - Procedimentos: média 41.6/doc, 99.9% com nome preenchido
    - Comprehend Medical: 41% dos docs com entidades médicas
    - Latência (amostra 3 docs): OCR média 11.05s, LLM média 11.40s, total média 22.45s
    - Taxa de sucesso: 39/39 (100%)

**Saída:** baseline de qualidade, dataset versionado, tag `v3.0-aws-final`.

---

### Fase 1 — Provisionamento de infra Azure

**Objetivo:** ter todos os recursos Azure criados e acessíveis.

- [ ] 1.1. Criar Resource Group `rg-pdfhealth-dev` (e `rg-pdfhealth-dev-foundry`)
- [ ] 1.2. Provisionar Document Intelligence, Language, Vision em Brazil South
- [ ] 1.3. Criar Foundry project em East US 2 e deploy dos modelos: `claude-sonnet-4-6`, `claude-haiku-4-5` (como fallback), `gpt-4.1` (backup GA)
- [ ] 1.4. Criar Storage Account + container `textract-temp` (lifecycle: expirar blobs após 1 hora)
- [ ] 1.5. Criar Key Vault e armazenar todas as chaves/connection strings
- [ ] 1.6. Criar User-Assigned Managed Identity e conceder roles:
    - `Cognitive Services User` nos recursos AI
    - `Storage Blob Data Contributor` no Storage
    - `Key Vault Secrets User` no Key Vault
    - `Cognitive Services OpenAI User` no Foundry
- [ ] 1.7. Provisionar Application Insights + workspace Log Analytics
- [ ] 1.8. Script Bicep/Terraform versionado em `infra/azure/` para reprodutibilidade

**Saída:** infra reproducível via IaC, credenciais no Key Vault, Managed Identity pronta.

**Critério de aceite:** script Bicep aplica do zero em ambiente limpo sem erro.

---

### Fase 2 — Introdução da camada de abstração

**Objetivo:** refatorar código atual para permitir troca de provider sem tocar em `main.py`.

Arquivos novos:
- `app/providers/__init__.py`
- `app/providers/base.py` — interface `ExtractorProvider`
- `app/providers/aws.py` — move lógica de [textract_client.py](app/textract_client.py), [aws_fallback.py](app/aws_fallback.py), [bedrock_client.py](app/bedrock_client.py) para trás da interface
- `app/providers/factory.py` — seleciona provider via `PROVIDER` env var

Interface proposta:
```python
class ExtractorProvider(Protocol):
    def extract_text(self, pdf_bytes: bytes) -> ExtractionResult: ...
    def extract_structured_data(self, text: str) -> dict: ...

@dataclass
class ExtractionResult:
    text: str
    method: str
    medical_entities: dict | None
```

- [ ] 2.1. Criar `providers/base.py` com `Protocol` e `ExtractionResult`
- [ ] 2.2. Mover lógica AWS atual para `providers/aws.py` sem alterar comportamento
- [ ] 2.3. Atualizar [main.py](app/main.py) para usar `get_provider()` da factory
- [ ] 2.4. Rodar suite de regressão — **deve continuar passando 100% com PROVIDER=aws**
- [ ] 2.5. Commit: `refactor: introduz camada de provider para extração`

**Saída:** código modular, comportamento idêntico, regressão verde.

**Critério de aceite:** diff de JSON entre antes e depois do refactor = 0.

---

### Fase 3 — Implementação do AzureProvider (LLM primeiro)

**Objetivo:** trocar o Bedrock por Foundry Claude mantendo extração de texto ainda em AWS.

**Por que LLM primeiro?** É o componente mais isolado e de maior valor (reutiliza prompt), com rollback trivial.

- [ ] 3.1. Adicionar dependências: `anthropic[foundry]`, `azure-identity`
- [ ] 3.2. Criar `app/providers/azure.py` com classe `AzureProvider` herdando interface
- [ ] 3.3. Implementar `extract_structured_data()` usando `AnthropicFoundryClient` + `DefaultAzureCredential`
- [ ] 3.4. Portar loop de retry/backoff/fallback de modelos de [bedrock_client.py:162-204](app/bedrock_client.py#L162-L204), adaptando exceções (`anthropic.RateLimitError` etc.)
- [ ] 3.5. Por ora, delegar `extract_text()` ao provider AWS (provider híbrido transitório)
- [ ] 3.6. Criar variáveis: `FOUNDRY_MODELS=claude-sonnet-4-6,claude-haiku-4-5`
- [ ] 3.7. Teste local com `PROVIDER=azure` contra o dataset de regressão
- [ ] 3.8. Validar paridade de JSON ≥ 98% vs baseline (campos obrigatórios 100%)
- [ ] 3.9. Commit: `feat: adiciona AzureProvider com Foundry Claude para LLM`

**Critério de aceite:** 98% de campos preenchidos idênticos ao baseline para o dataset. Divergências analisadas e documentadas.

**Rollback:** `PROVIDER=aws`.

---

### Fase 4 — OCR principal: Document Intelligence

**Objetivo:** substituir Textract sync+async por Document Intelligence `prebuilt-layout`.

- [ ] 4.1. Adicionar dependência `azure-ai-documentintelligence`
- [ ] 4.2. Criar `app/azure/doc_intelligence.py` com função `extract_with_doc_intelligence(pdf_bytes) → str`
- [ ] 4.3. Usar `prebuilt-layout` com `features=["keyValuePairs"]` e saída markdown (`output_content_format=MARKDOWN`)
- [ ] 4.4. Avaliar em amostra de 10 docs se markdown melhora/piora a extração do LLM. Se piorar, usar `prebuilt-read`
- [ ] 4.5. Remover lógica `pdf_size_mb > 5` — DI suporta 500 MB nativo
- [ ] 4.6. Integrar em `AzureProvider.extract_text()` com fallback para pypdf local
- [ ] 4.7. Rodar regressão. Métrica: **texto extraído contém ≥ 95% dos tokens do baseline AWS**
- [ ] 4.8. Teste com PDFs escaneados (NAPS2) e PDFs > 5 MB
- [ ] 4.9. Commit: `feat: Document Intelligence como OCR principal no AzureProvider`

**Critério de aceite:** paridade de JSON final ≥ 98% mantida após troca de OCR.

---

### Fase 5 — OCR fallback: Vision Read

**Objetivo:** substituir Rekognition por Azure AI Vision Read no caminho de fallback.

- [ ] 5.1. Adicionar dependência `azure-ai-vision-imageanalysis`
- [ ] 5.2. Criar `app/azure/vision_ocr.py` — função que recebe PNG bytes (render PyMuPDF) e retorna texto linha-a-linha
- [ ] 5.3. Integrar como segundo fallback: `DI → pypdf → Vision Read sobre PNG`
- [ ] 5.4. Teste com PDF corrompido que hoje força o ramo Rekognition
- [ ] 5.5. Commit: `feat: Vision Read como fallback OCR`

**Critério de aceite:** documentos que hoje caem no ramo Rekognition continuam sendo extraídos com sucesso.

---

### Fase 6 — Enriquecimento médico: Text Analytics for Health

**Objetivo:** substituir Comprehend Medical por Text Analytics for Health com suporte nativo a português.

**⚠ Parte de maior risco semântico** — taxonomia de entidades muda.

- [ ] 6.1. Adicionar dependência `azure-ai-textanalytics`
- [ ] 6.2. Criar `app/azure/health_analytics.py` com função `enhance_with_health_analytics(text, language="pt")`
- [ ] 6.3. Implementar mapa de tradução TA4H → taxonomia interna (usada no prompt):
    | TA4H category | Bucket interno |
    |---|---|
    | `MedicationName`, `Dosage`, `MedicationRoute` | `medications` |
    | `Diagnosis`, `SymptomOrSign` | `diagnoses` |
    | `ExaminationName` | `test_results` |
    | `TreatmentName` | `procedures` |
    | `BodyStructure` | `anatomy` |
- [ ] 6.4. Avaliar ganho de qualidade habilitando `pt` vs Comprehend (que era só `en`) — espera-se melhora relevante
- [ ] 6.5. Atualizar template de prompt em `bedrock_client.py` caso os nomes dos campos mudem
- [ ] 6.6. Flag `USE_HEALTH_ANALYTICS` default `false` até validar
- [ ] 6.7. Rodar regressão com a flag ligada em subset de docs médicos
- [ ] 6.8. Commit: `feat: Text Analytics for Health para enriquecimento em PT-BR`

**Critério de aceite:** número de entidades médicas detectadas ≥ 90% do que Comprehend detectava em inglês, **ou** melhora documentada para documentos em português.

---

### Fase 7 — Segurança e Secrets

**Objetivo:** zerar Access Keys estáticos no código e `.env`.

- [ ] 7.1. Armazenar todas as keys no Key Vault
- [ ] 7.2. Atualizar `AzureProvider` para usar `DefaultAzureCredential` em produção (Managed Identity) e `AzureCliCredential` em dev local
- [ ] 7.3. Remover chaves do `.env.example`, substituir por variáveis de endpoint apenas
- [ ] 7.4. Adicionar seção no README explicando `az login` para dev local
- [ ] 7.5. Rodar scan de secrets no repo (gitleaks) para garantir que nada vazou no histórico
- [ ] 7.6. Commit: `chore: migra autenticação para Managed Identity + Key Vault`

**Critério de aceite:** `grep -r "AccessKey\|ApiKey\|sk-" .` retorna apenas `.env.example` sem valores reais.

---

### Fase 8 — Observabilidade

**Objetivo:** trocar `print()` por telemetria estruturada em Application Insights.

- [ ] 8.1. Adicionar `opentelemetry-api`, `opentelemetry-sdk`, `azure-monitor-opentelemetry`
- [ ] 8.2. Configurar exporter OTel no startup do FastAPI
- [ ] 8.3. Instrumentar spans: `extract_text`, `extract_structured_data`, por provider/método
- [ ] 8.4. Métricas customizadas: tempo por documento, método OCR vencedor, modelo LLM vencedor, tamanho do PDF, custo estimado
- [ ] 8.5. Dashboard Azure Monitor com comparativo AWS vs Azure (enquanto rodam em paralelo)
- [ ] 8.6. Alertas: error rate > 5%, latência p95 > 30s
- [ ] 8.7. Commit: `feat: telemetria OpenTelemetry → Application Insights`

**Critério de aceite:** dashboard mostra tráfego das últimas 24h segmentado por provider.

---

### Fase 9 — Hospedagem e deploy (OpenShift on-prem)

**Objetivo:** rodar o FastAPI no OpenShift da Orizon, substituindo o deploy `v1` existente (que falha em PDFs escaneados por usar apenas pypdf).

**Infra existente (já provisionada):**

| Recurso | Valor |
|---|---|
| Cluster | `ocpdh.orizon.local` |
| Namespace | `lab-arquitetura` |
| Deployment | `extract-documents` (já existe, imagem `v1`) |
| Service | `extract-documents-service` (80→8000) |
| Route | `extract-documents-route-lab-arquitetura.apps.ocpdh.orizon.local` |
| Secret | `extract-documents` (montado como `/app/.env`) |
| Registry | `quay-corp.orizon.com.br/ocpdh_lab-arquitetura/extract-documents` |
| Build local | `podman` (v5.3.2) |

- [x] 9.1. Criar `Dockerfile` multi-stage (Python 3.12-slim + uvicorn) — cross-build arm64→amd64
- [x] 9.2. Build local com podman + push para Quay (`v2-azure`)
- [x] 9.3. Atualizar secret `extract-documents` com variáveis Azure (API keys para Foundry, Doc Intelligence, Vision, Language, App Insights)
- [x] 9.4. Atualizar deployment para nova imagem + health/readiness/startup probes
- [x] 9.5. Probes: liveness/readiness `GET /health`, startup `failureThreshold=10`
- [x] 9.6. Resources: requests 100m/256Mi, limits 1 CPU/1Gi
- [x] 9.7. Health check via route HTTP: `200 OK` ✓
- [x] 9.8. Smoke test: `POST /api/extract` com PDF real → extração completa com DI + GPT-4.1 ✓
- [x] 9.9. Route timeout: `haproxy.router.openshift.io/timeout=120s` (DI + LLM levam ~30-60s)
- [ ] 9.10. Commit: `feat(fase-9): Dockerfile + deploy OpenShift on-prem com auth API key`

**Adaptação extra (D4):** criado `app/azure/auth.py` — módulo de autenticação dual (API key para OpenShift on-prem, Managed Identity para Azure). Atualizado `AzureProvider`, `doc_intelligence.py`, `vision_ocr.py` e `health_analytics.py`.

**Critério de aceite:** ✅ `curl /health` retorna 200 e `/api/extract` processa PDF escaneado com sucesso via DI + GPT-4.1.

---

### Fase 10 — Execução paralela e validação

**Objetivo:** rodar os dois providers em paralelo em produção e comparar.

- [x] 10.1. Regressão Azure: `run_regression.py --provider azure` contra 39 golden files AWS
- [x] 10.2. Resultado: **39/39 sucesso, 0 erros, paridade bruta 85.22%**
- [x] 10.3. Análise de divergências: ~60% são ganhos Azure (mais procs extraídos), ~15% cosmético, ~5% regressão real
- [x] 10.4. Relatório formal: [`docs/PARITY_REPORT.md`](PARITY_REPORT.md) — veredicto **GO CONDICIONAL**
- [ ] 10.5. Reunião de go/no-go com stakeholders
- [ ] 10.6. Se aprovado: flipar `PROVIDER=azure` como default no secret OpenShift

**Critério de aceite:** ✅ relatório de comparação formal com recomendação entregue.

---

### Fase 11 — Cutover e decomissionamento AWS

**Objetivo:** mover 100% do tráfego para Azure e desligar AWS.

- [ ] 11.1. Atualizar secret `extract-documents` no OpenShift: `PROVIDER=azure` como default
- [ ] 11.2. Rollout: `oc rollout restart deployment/extract-documents -n lab-arquitetura`
- [ ] 11.3. Monitorar por 72h com alertas sensíveis (App Insights + `oc logs`)
- [ ] 11.4. Manter AWS como hot-standby por 30 dias (rollback: editar secret, `PROVIDER=aws`, rollout restart)
- [ ] 11.5. Após 30 dias estáveis: remover `app/providers/aws.py`, dependência `boto3`, variáveis AWS_*
- [ ] 11.6. Deletar recursos AWS: bucket S3 temp, IAM user (manter apenas o necessário para histórico de billing)
- [ ] 11.7. Atualizar [README.md](README.md), [ARCHITECTURE.md](docs/ARCHITECTURE.md), [.env.example](.env.example) para refletir arquitetura Azure-only
- [ ] 11.8. Tag final: `v4.0-azure`
- [ ] 11.9. Commit: `chore: remove AWS provider após migração completa`

**Critério de aceite:** 30 dias de produção Azure no OpenShift sem incidente crítico. Custos AWS = 0.

---

## 4. Cronograma sugerido (ordem, não datas)

```
F0 Preparação       ████
F1 Infra Azure          ████
F2 Abstração                ████
F3 LLM Foundry                  ██████
F4 DI (OCR)                           ██████
F5 Vision (fallback)                        ████
F6 TA4H                                         ██████
F7 Secrets                                            ████
F8 Observabilidade                                        ████
F9 OpenShift deploy                                               ████
F10 Paralelo                                                      ██████
F11 Cutover                                                             ████
```

Fases **F2 → F6** podem avançar sequencialmente com releases intermediárias — cada uma é mergível para `main` atrás de feature flag.

---

## 5. Matriz de riscos

| # | Risco | Prob. | Impacto | Mitigação |
|---|---|---|---|---|
| R1 | Claude em Foundry permanece em preview muito tempo | Média | Alto | Fallback para `gpt-4.1` (GA) em `FOUNDRY_MODELS` |
| R2 | Qualidade de extração cai ao trocar OCR | Baixa | Alto | Regressão contra baseline em cada fase; rollback por flag |
| R3 | Custo Azure sobe vs AWS | Média | Médio | Usar `prebuilt-read` por default, `prebuilt-layout` só com heurística de tabelas |
| R4 | Latência maior por chamada cross-region (BR South ↔ East US 2) | Média | Médio | Cache de resultados; avaliar região única se Foundry chegar em BR |
| R5 | Taxonomia Health Analytics diverge demais do esperado pelo prompt | Média | Médio | Camada de tradução explícita; manter `USE_HEALTH_ANALYTICS=false` inicialmente |
| R6 | Vazamento de PHI durante migração paralela (dois clouds) | Baixa | Crítico | Criptografia em trânsito, logs sem payload, auditoria de acesso, DPO ciente |
| R7 | Rate limits diferentes no Foundry | Alta | Médio | Manter backoff exponencial; monitor de 429 em App Insights |
| R8 | Managed Identity não propaga permissão a tempo | Baixa | Baixo | Scripts idempotentes de role assignment; retry no startup |
| R9 | Secrets antigos AWS expostos em git history | Média | Alto | `git filter-repo` se encontrado; rotação imediata |
| R10 | Latência OpenShift on-prem → Azure APIs (rede corporativa → internet) | Média | Médio | Validar latência na Fase 9 smoke test; se alta, avaliar ExpressRoute ou VPN site-to-site |
| R11 | Managed Identity indisponível (workload fora do Azure) | — | — | Usar API keys armazenadas em secret OpenShift; rotação via Key Vault + script periódico |

---

## 6. Critérios de sucesso da migração

A migração é considerada **bem-sucedida** quando **todos** os critérios abaixo estiverem verdadeiros:

1. ✅ `PROVIDER=azure` em produção por 30 dias consecutivos sem incidente P1/P2
2. ✅ Paridade de JSON ≥ 98% vs baseline AWS no dataset de regressão
3. ✅ Latência p95 ≤ 1.2× da baseline AWS
4. ✅ Custo por documento ≤ 1.3× do custo AWS (aceitável devido a ganhos em PT-BR)
5. ✅ Zero Access Keys estáticas no código ou configuração
6. ✅ 100% dos documentos em português detectados corretamente por TA4H (ganho vs Comprehend)
7. ✅ Dashboard de observabilidade operacional
8. ✅ IaC Bicep/Terraform aplicável do zero em ambiente limpo
9. ✅ Runbook de rollback documentado e testado

---

## 7. Runbook de rollback

**Cenário:** produção Azure apresenta problema crítico pós-cutover.

```bash
# 1. Editar secret para reverter provider
oc get secret extract-documents -n lab-arquitetura -o json \
  | jq '.data[".env"] |= @base64d | sub("PROVIDER=azure";"PROVIDER=aws") | @base64' \
  | oc apply -f -
# Alternativa rápida: editar via console OpenShift → Secrets → extract-documents

# 2. Rollout restart
oc rollout restart deployment/extract-documents -n lab-arquitetura

# 3. Acompanhar
oc rollout status deployment/extract-documents -n lab-arquitetura --timeout=120s
```

4. Validar `/health` e 1 extração teste
5. Abrir incidente interno descrevendo sintoma
6. Ativar pipeline de re-deploy Azure após correção

**Tempo estimado de rollback:** < 3 minutos.

**Pré-requisito:** AWS ainda ativo (primeiros 30 dias pós-cutover).

---

## 8. Dependências e responsáveis (preencher)

| Item | Responsável | Status |
|---|---|---|
| Aprovação de subscription Azure | — | ⬜ |
| Orçamento aprovado | — | ⬜ |
| Dataset de regressão curado | — | ⬜ |
| Acesso ao Foundry (East US 2) | — | ⬜ |
| DPO ciente (migração de PHI) | — | ⬜ |
| Review de segurança | — | ⬜ |

---

## 9. Próximo passo imediato

Executar **Fase 0**: criar tag `v3.0-aws-final`, curar o dataset de regressão (item 0.4) e gerar os golden files de baseline (item 0.5). Sem isso, nenhuma fase subsequente tem como validar paridade e a migração vira aposta.

Sugestão concreta:

```bash
git tag v3.0-aws-final
git push origin v3.0-aws-final
mkdir -p tests/regression/{inputs,golden}
# copiar PDFs reais para tests/regression/inputs/
# script de geração de golden files
python scripts/testing/generate_baseline.py tests/regression/inputs tests/regression/golden
```
