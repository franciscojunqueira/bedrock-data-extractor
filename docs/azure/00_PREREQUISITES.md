# Pré-requisitos — Migração Azure

Antes de provisionar qualquer recurso, garanta que tudo abaixo está pronto. Tempo estimado: ~30 min.

## 1. Conta e subscription Azure

- [ ] **Subscription ativa** com método de pagamento válido (pay-as-you-go, MCA, EA — não serve free trial para Foundry Claude)
- [ ] **Role mínima**: `Contributor` + `User Access Administrator` no escopo da subscription (ou no resource group que vai criar)
- [ ] **Cota verificada**: nenhum recurso exige aprovação prévia, mas confirme a cota de Cognitive Services na região Brazil South

Verifique com:

```bash
az account show
az account list-locations -o table
az role assignment list --assignee $(az ad signed-in-user show --query id -o tsv) -o table
```

## 2. Ferramentas CLI locais

| Ferramenta | Versão mínima | Verificação |
|---|---|---|
| Azure CLI | 2.60.0 | `az version` |
| Bicep | 0.28.0 | `az bicep version` (instala automático) |
| jq | 1.6 | `jq --version` |
| Python | 3.12 | `python3 --version` |
| Docker | 24.x | `docker --version` |
| Git | 2.40+ | `git --version` |

Instalação macOS:

```bash
brew install azure-cli jq python@3.12 docker git
az bicep install
az login
```

## 3. Acesso a recursos Azure específicos

- [ ] **Microsoft Foundry**: acesso a deploy de modelos Anthropic. Claude está em preview e disponível apenas em **East US 2** e **Sweden Central**. Verifique em https://ai.azure.com
- [ ] **Azure Marketplace**: permissão para assinar ofertas de terceiros (necessário para Claude). Usuários com Enterprise Agreement podem precisar do admin liberar.
- [ ] **Registro de providers**: rode uma vez por subscription:

```bash
az provider register --namespace Microsoft.CognitiveServices
az provider register --namespace Microsoft.Storage
az provider register --namespace Microsoft.KeyVault
az provider register --namespace Microsoft.App
az provider register --namespace Microsoft.ContainerRegistry
az provider register --namespace Microsoft.Insights
az provider register --namespace Microsoft.OperationalInsights
az provider register --namespace Microsoft.ManagedIdentity
```

## 4. Naming conventions

Os scripts de provisionamento usam estas convenções (ajuste em `infra/azure/parameters.json`):

| Recurso | Padrão | Exemplo |
|---|---|---|
| Resource Group | `rg-{app}-{env}` | `rg-bedrock-extractor-dev` |
| Document Intelligence | `di-{app}-{env}-{region}` | `di-bedrock-dev-brs` |
| Language Service | `lang-{app}-{env}-{region}` | `lang-bedrock-dev-brs` |
| Vision | `vis-{app}-{env}-{region}` | `vis-bedrock-dev-brs` |
| Foundry Hub | `fh-{app}-{env}-{region}` | `fh-bedrock-dev-eus2` |
| Foundry Project | `fp-{app}-{env}` | `fp-bedrock-dev` |
| Key Vault | `kv-{app}-{env}-{rand}` | `kv-bedrock-dev-a3f2` |
| Storage Account | `st{app}{env}{rand}` | `stbedrockdeva3f2` |
| Managed Identity | `id-{app}-{env}` | `id-bedrock-dev` |
| Container Registry | `cr{app}{env}{rand}` | `crbedrockdeva3f2` |
| Container App | `ca-{app}-{env}` | `ca-bedrock-dev` |
| Log Analytics | `log-{app}-{env}` | `log-bedrock-dev` |
| App Insights | `appi-{app}-{env}` | `appi-bedrock-dev` |

## 5. Variáveis de entrada

Copie `infra/azure/parameters.example.json` para `infra/azure/parameters.json` e preencha:

```json
{
  "appName": "bedrock",
  "environment": "dev",
  "primaryRegion": "brazilsouth",
  "foundryRegion": "eastus2",
  "ownerEmail": "seu-email@org.com",
  "allowedIpRanges": ["0.0.0.0/0"]
}
```

## 6. Dataset de regressão (Fase 0 do plano)

Antes de qualquer provisionamento produtivo, tenha o dataset pronto:

```bash
mkdir -p tests/regression/inputs tests/regression/golden
# Copie ≥ 30 PDFs reais (TISS, laudos, solicitações) para tests/regression/inputs/
ls tests/regression/inputs/ | wc -l   # deve ser ≥ 30
```

Gerar golden files rodando o pipeline AWS atual:

```bash
python scripts/generate_baseline.py
```

## 7. Checklist final

- [ ] `az login` funcionando
- [ ] `az account show` mostra a subscription correta
- [ ] `az bicep version` retorna ≥ 0.28
- [ ] `parameters.json` preenchido
- [ ] Dataset de regressão com ≥ 30 PDFs
- [ ] Golden files gerados em `tests/regression/golden/`
- [ ] DPO/segurança ciente da migração (dados de saúde)

Com tudo marcado, prossiga para [01_PROVISION_INFRASTRUCTURE.md](01_PROVISION_INFRASTRUCTURE.md).
