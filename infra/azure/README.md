# infra/azure — Infrastructure as Code (Bicep)

Templates Bicep para provisionamento declarativo dos servicos Azure usados
pelo pdf-health-data-extractor.

## Arquitetura

A infraestrutura e dividida em dois resource groups. Todos os recursos
em **brazilsouth** (LGPD — residencia de dados no Brasil):

```
Subscription
├── rg-pdfhealth-dev                          (Brazil South)
│   ├── Managed Identity        id-pdfhealth-dev
│   ├── Document Intelligence   di-pdfhealth-dev-xxxx     (OCR)
│   ├── Language Service        lang-pdfhealth-dev-xxxx   (Text Analytics for Health)
│   ├── Computer Vision         vis-pdfhealth-dev-xxxx    (OCR fallback)
│   ├── Key Vault               kv-pdfhealth-dev-xxxx     (secrets)
│   ├── Storage Account         stpdfhealthdevxxxx        (blob temp)
│   ├── Log Analytics           log-pdfhealth-dev
│   └── Application Insights    appi-pdfhealth-dev
│
└── rg-pdfhealth-dev-foundry                  (Brazil South)
    └── AI Services (Foundry)   fh-pdfhealth-dev-xxxx
        ├── mistral-large-3     (GlobalStandard — principal)
        ├── gpt-4-1             (GlobalStandard — fallback)
        └── mistral-medium-2505 (GlobalStandard — fallback custo)
│
├── vnet-pdfhealth-dev                        (network.bicep, opcional)
│   └── snet-private-endpoints (/26)
│       ├── PE: Document Intelligence
│       ├── PE: Language Service
│       ├── PE: Vision
│       ├── PE: AI Foundry
│       ├── PE: Key Vault
│       └── PE: Storage (blob)
│
├── Private DNS Zones (3)
│   ├── privatelink.cognitiveservices.azure.com
│   ├── privatelink.vaultcore.azure.net
│   └── privatelink.blob.core.windows.net
│
└── Firewall: defaultAction=Deny, allow list por IP
```

O sufixo `xxxx` e gerado por `uniqueString()` para evitar colisao de nomes.
A VNet e Private Endpoints sao criados com `--with-network`.

## Arquivos

### Templates Bicep

| Arquivo | Scope | Descricao |
|---|---|---|
| `main.bicep` | Resource Group | Infra principal: Doc Intelligence, Language, Vision, Key Vault, Storage, Log Analytics, App Insights, Managed Identity + RBAC |
| `foundry.bicep` | Resource Group | AI Services (Foundry) com modelos LLM: Mistral Large 3 (principal), GPT-4.1 (fallback), Mistral Medium 2505 (fallback custo) |
| `cost_mgmt_rbac.bicep` | Subscription | Module chamado por `main.bicep` — atribui Cost Management Reader a Managed Identity (requer Owner/UAA na subscription) |
| `network.bicep` | Resource Group | VNet spoke + subnet para Private Endpoints + Private DNS Zones (LGPD) |
| `private-endpoints.bicep` | Resource Group | Private Endpoints para todos os servicos + DNS A-records |

### Parametros

| Arquivo | Descricao |
|---|---|
| `main.parameters.example.json` | Template de parametros para `main.bicep` — copiar e preencher |
| `main.parameters.json` | Parametros reais (gitignored via convencao, pode conter email) |
| `foundry.parameters.example.json` | Template de parametros para `foundry.bicep` |
| `foundry.parameters.json` | Parametros reais do Foundry |
| `network.parameters.example.json` | Template de parametros de rede — CIDR, Hub VNet, DNS Zones |

### Helper

| Arquivo | Descricao |
|---|---|
| `load_params.sh` | Carrega parametros dos JSONs e exporta como env vars para os scripts de `scripts/azure/` |

## Parametros

### main.bicep

| Parametro | Tipo | Default | Descricao |
|---|---|---|---|
| `appName` | string | — | Nome curto da app (sem hifens, minusculas) |
| `environment` | string | — | `dev`, `staging` ou `prod` |
| `primaryRegion` | string | `brazilsouth` | Regiao principal |
| `ownerEmail` | string | — | Email do dono (tag) |
| `department` | string | `Arquitetura de TI` | Departamento (tag) |
| `logRetentionDays` | int | `30` | Retencao do Log Analytics |

### foundry.bicep

| Parametro | Tipo | Default | Descricao |
|---|---|---|---|
| `appName` | string | — | Nome curto da app |
| `environment` | string | — | `dev`, `staging` ou `prod` |
| `foundryRegion` | string | `brazilsouth` | `brazilsouth` (LGPD), `eastus2` ou `swedencentral` |
| `ownerEmail` | string | — | Email do dono (tag) |
| `department` | string | `Arquitetura de TI` | Departamento (tag) |
| `managedIdentityPrincipalId` | string | — | Principal ID da MI (output de main.bicep) |

## Recursos provisionados

### main.bicep

| Recurso | Tipo Azure | SKU | Funcao |
|---|---|---|---|
| Managed Identity | `Microsoft.ManagedIdentity` | — | Identidade para RBAC |
| Document Intelligence | `Microsoft.CognitiveServices` (FormRecognizer) | S0 | OCR principal |
| Language Service | `Microsoft.CognitiveServices` (TextAnalytics) | S | Text Analytics for Health (PT-BR) |
| Computer Vision | `Microsoft.CognitiveServices` (ComputerVision) | S1 | OCR fallback (imagens) |
| Key Vault | `Microsoft.KeyVault` | Standard | Secrets (chaves dos servicos) |
| Storage Account | `Microsoft.Storage` (StorageV2) | Standard_LRS | Blob temp (lifecycle: 1 dia) |
| Log Analytics | `Microsoft.OperationalInsights` | PerGB2018 | Workspace de logs |
| Application Insights | `Microsoft.Insights` | web | Telemetria e APM |

### RBAC (main.bicep)

| Role | Scope | Descricao |
|---|---|---|
| Cognitive Services User | Doc Intelligence, Language, Vision | MI acessa servicos cognitivos |
| Key Vault Secrets User | Key Vault | MI le secrets |
| Storage Blob Data Contributor | Storage Account | MI le/escreve blobs |

### RBAC (cost_mgmt_rbac.bicep)

| Role | Scope | Descricao |
|---|---|---|
| Cost Management Reader | Subscription | MI le dados de custo para dashboard FinOps |

### foundry.bicep

| Modelo | Formato | Papel | Versao |
|---|---|---|---|
| mistral-large-3 | Mistral AI / GlobalStandard | **Principal** | 1 |
| gpt-4-1 | OpenAI / GlobalStandard | Fallback | 2025-04-14 |
| mistral-medium-2505 | Mistral AI / GlobalStandard | Fallback custo | 1 |

## Uso

### Configurar parametros

```bash
cp infra/azure/main.parameters.example.json infra/azure/main.parameters.json
cp infra/azure/foundry.parameters.example.json infra/azure/foundry.parameters.json
# editar e preencher appName, environment, ownerEmail
```

### Provisionar via script

```bash
./scripts/azure/provision.sh dev
```

O script `provision.sh` usa `load_params.sh` internamente para ler os
parametros e orquestrar o deploy de ambos os templates.

### Provisionar manualmente

```bash
# 1. Infra principal
az deployment group create \
  --resource-group rg-pdfhealth-dev \
  --template-file infra/azure/main.bicep \
  --parameters @infra/azure/main.parameters.json

# 2. Foundry (requer principalId do output anterior)
az deployment group create \
  --resource-group rg-pdfhealth-dev-foundry \
  --template-file infra/azure/foundry.bicep \
  --parameters @infra/azure/foundry.parameters.json \
  --parameters managedIdentityPrincipalId=<principalId>
```

## Tagging

Todos os recursos recebem tags padronizadas:

```json
{
  "app": "pdfhealth",
  "environment": "dev",
  "owner": "user@example.com",
  "department": "Arquitetura de TI",
  "managedBy": "bicep",
  "project": "pdf-health-data-extractor"
}
```

## Decisoes de design

- **Regiao unica (LGPD)**: todos os servicos em Brazil South, incluindo o
  Foundry. Garante que dados pessoais sensiveis (dados de saude) nao saiam
  do territorio brasileiro. Modelos Mistral e GPT-4.1 disponiveis em brazilsouth.
- **Managed Identity**: sem chaves hardcoded — RBAC via MI para todos os
  servicos. Chaves armazenadas no Key Vault apenas para CI/CD e dev local.
- **Cost Management Reader**: module separado com `targetScope=subscription`
  porque esta role nao pode ser scoped a resource group.
- **Sem Container Apps/ACR**: deploy migrou para OpenShift. Templates
  removidos em 2026-04 (recuperaveis via git history).
- **Blob lifecycle**: container `textract-temp` com expiracao de 1 dia —
  PDFs temporarios do pipeline async.
