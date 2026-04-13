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

- [ ] **Microsoft Foundry**: acesso a deploy de modelos. A cascata usa Mistral Large 3 (principal) + GPT-4.1 (fallback), ambos em **Brazil South** (LGPD). Verifique em https://ai.azure.com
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

Os scripts de provisionamento usam estas convencoes. O sufixo `xxxx` e
gerado por `uniqueString()` do Bicep para evitar colisao de nomes globais.

| Recurso | Padrao | Exemplo |
|---|---|---|
| Resource Group | `rg-{app}-{env}` | `rg-pdfhealth-dev` |
| Resource Group Foundry | `rg-{app}-{env}-foundry` | `rg-pdfhealth-dev-foundry` |
| Document Intelligence | `di-{app}-{env}-{xxxx}` | `di-pdfhealth-dev-wwpk` |
| Language Service | `lang-{app}-{env}-{xxxx}` | `lang-pdfhealth-dev-wwpk` |
| Vision | `vis-{app}-{env}-{xxxx}` | `vis-pdfhealth-dev-wwpk` |
| AI Foundry | `fh-{app}-{env}-{xxxx}` | `fh-pdfhealth-dev-wwpk` |
| Key Vault | `kv-{app}-{env}-{xxxx}` | `kv-pdfhealth-dev-wwpk` |
| Storage Account | `st{app}{env}{xxxx}` | `stpdfhealthdevwwpk` |
| Managed Identity | `id-{app}-{env}` | `id-pdfhealth-dev` |
| Log Analytics | `log-{app}-{env}` | `log-pdfhealth-dev` |
| App Insights | `appi-{app}-{env}` | `appi-pdfhealth-dev` |
| VNet (rede) | `vnet-{app}-{env}` | `vnet-pdfhealth-dev` |

Todos os recursos em **brazilsouth** (LGPD — residencia de dados).

## 5. Variaveis de entrada

Copie os parameter files de exemplo e preencha:

```bash
cp infra/azure/main.parameters.example.json infra/azure/main.parameters.json
cp infra/azure/foundry.parameters.example.json infra/azure/foundry.parameters.json
cp infra/azure/network.parameters.example.json infra/azure/network.parameters.json
```

Parametros principais (`main.parameters.json`):
```json
{
  "appName": "pdfhealth",
  "environment": "dev",
  "primaryRegion": "brazilsouth",
  "ownerEmail": "seu-email@orizon.com.br"
}
```

Parametros de rede (`network.parameters.json`) — ver [07_NETWORK_ISOLATION.md](07_NETWORK_ISOLATION.md):
```json
{
  "vnetAddressPrefix": "10.200.0.0/24",
  "subnetPePrefix": "10.200.0.0/26",
  "hubVnetId": "",
  "createDnsZones": true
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
python scripts/testing/generate_baseline.py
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
