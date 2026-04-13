# Isolamento de rede — Private Endpoints (LGPD)

Este guia descreve como isolar os servicos Azure via Private Endpoints,
eliminando o acesso publico e roteando todo o trafego pelo ExpressRoute.

**Autor**: Arquitetura de TI — Orizon
**Data**: 2026-04-12

## Por que isso e necessario

A aplicacao processa **dados de saude** (guias TISS com CPF, diagnosticos,
medicamentos). A LGPD Art. 46 exige medidas de seguranca proporcionais a
sensibilidade dos dados. Endpoints publicos na internet para PHI nao atendem
esse requisito.

Com Private Endpoints, o trafego entre OpenShift (on-premises) e Azure flui
exclusivamente pelo **backbone privado da Microsoft** (ExpressRoute), sem
exposicao a internet publica.

## Arquitetura

```
OpenShift (on-premises Orizon)
    |
    | ExpressRoute (backbone privado Microsoft)
    |
    v
Hub VNet (Plataformas)
    | DNS Private Resolver
    | Private DNS Zones:
    |   privatelink.cognitiveservices.azure.com
    |   privatelink.vaultcore.azure.net
    |   privatelink.blob.core.windows.net
    |
    | VNet Peering
    v
Spoke VNet: vnet-pdfhealth-<env>
    +-- snet-private-endpoints (/26)
        |-- PE: Document Intelligence
        |-- PE: Language Service
        |-- PE: Computer Vision
        |-- PE: AI Foundry (Mistral/GPT)
        |-- PE: Key Vault
        +-- PE: Storage Account (blob)

    publicNetworkAccess: Disabled (em todos)
```

## Templates Bicep

| Arquivo | O que cria |
|---|---|
| `infra/azure/network.bicep` | VNet spoke, subnet para PEs, Private DNS Zones (opcioal) |
| `infra/azure/private-endpoints.bicep` | Private Endpoints + DNS A-records |
| `infra/azure/main.bicep` | Servicos com `disablePublicAccess` condicional |
| `infra/azure/foundry.bicep` | AI Foundry com `disablePublicAccess` condicional |

## Cenario 1 — Sandbox (standalone, sem Hub)

Para ambientes de teste sem Hub VNet. Cria VNet isolada com DNS Zones locais.

### Parametros

```json
{
  "vnetAddressPrefix": "10.200.0.0/24",
  "subnetPePrefix": "10.200.0.0/26",
  "hubVnetId": "",
  "createDnsZones": true,
  "existingDnsZoneResourceGroup": ""
}
```

### Execucao

```bash
# Copiar e preencher parametros de rede
cp infra/azure/network.parameters.example.json infra/azure/network.parameters.json

# Provisionar servicos + rede + Private Endpoints + fechar acesso publico
./scripts/azure/provision.sh dev --with-network

# Validar
./scripts/azure/verify.sh dev
```

## Cenario 2 — Hub-Spoke (Dev/Prod)

Para ambientes conectados ao Hub corporativo. Usa VNet spoke peered com Hub
e DNS Zones centralizadas.

### Pre-requisitos (equipe Plataformas)

1. **VNet Hub** com ExpressRoute Gateway operacional
2. **DNS Private Resolver** no Hub (ou Azure Firewall com DNS proxy)
3. **Private DNS Zones** criadas no Hub (se nao existirem):
   - `privatelink.cognitiveservices.azure.com`
   - `privatelink.vaultcore.azure.net`
   - `privatelink.blob.core.windows.net`
4. **CIDR alocado** pela equipe de Telecom para a VNet spoke

### Pre-requisitos (equipe Telecom)

1. **Alocar CIDR** /24 para a VNet spoke (ex: `10.100.50.0/24`)
2. **Alocar subnet** /26 dentro do /24 para Private Endpoints
3. **Confirmar** que o CIDR nao colide com o Hub ou outros spokes
4. **Conditional forwarder** on-premises para `*.privatelink.*` apontando
   para o DNS Private Resolver do Hub (ou `168.63.129.16` via ExpressRoute)

### Parametros

```json
{
  "vnetAddressPrefix": "10.100.50.0/24",
  "subnetPePrefix": "10.100.50.0/26",
  "hubVnetId": "/subscriptions/<sub-id>/resourceGroups/<rg-hub>/providers/Microsoft.Network/virtualNetworks/<vnet-hub>",
  "createDnsZones": false,
  "existingDnsZoneResourceGroup": "<rg-hub-dns>",
  "existingDnsZoneSubscriptionId": "<sub-id-hub>"
}
```

### Execucao

```bash
# 1. Plataformas: criar peering do Hub → Spoke (se necessario)
#    O network.bicep cria peering Spoke → Hub automaticamente.
#    O peering Hub → Spoke precisa ser criado no lado do Hub:
az network vnet peering create \
  --name peer-to-pdfhealth-<env> \
  --resource-group <rg-hub> \
  --vnet-name <vnet-hub> \
  --remote-vnet /subscriptions/<sub-spoke>/resourceGroups/rg-pdfhealth-<env>/providers/Microsoft.Network/virtualNetworks/vnet-pdfhealth-<env> \
  --allow-vnet-access true \
  --allow-forwarded-traffic true \
  --allow-gateway-transit true

# 2. Plataformas: linkar DNS Zones do Hub à VNet spoke
for zone in privatelink.cognitiveservices.azure.com privatelink.vaultcore.azure.net privatelink.blob.core.windows.net; do
  az network private-dns link vnet create \
    --name "link-pdfhealth-<env>" \
    --resource-group <rg-hub-dns> \
    --zone-name "$zone" \
    --virtual-network /subscriptions/<sub-spoke>/resourceGroups/rg-pdfhealth-<env>/providers/Microsoft.Network/virtualNetworks/vnet-pdfhealth-<env> \
    --registration-enabled false
done

# 3. Arquitetura: provisionar servicos + rede + PEs
./scripts/azure/provision.sh prod --with-network

# 4. Validar
./scripts/azure/verify.sh prod
```

## Private DNS Zones necessarias

| DNS Zone | Servicos que usam | groupId |
|---|---|---|
| `privatelink.cognitiveservices.azure.com` | Document Intelligence, Language, Vision, AI Foundry | `account` |
| `privatelink.vaultcore.azure.net` | Key Vault | `vault` |
| `privatelink.blob.core.windows.net` | Storage Account | `blob` |

No cenario Hub-Spoke, essas zones devem existir **uma unica vez** no Hub e
serem linkadas a cada VNet spoke via VNet Link.

## Checklist de validacao

```bash
# 1. DNS resolve para IP privado (10.x.x.x ao inves de IP publico)
nslookup di-pdfhealth-<env>-xxxx.cognitiveservices.azure.com

# 2. Private Endpoints em estado Approved
az network private-endpoint list -g rg-pdfhealth-<env> --query "[].{name:name, status:privateLinkServiceConnections[0].privateLinkServiceConnectionState.status}" -o table

# 3. Acesso publico bloqueado
az cognitiveservices account show -n di-pdfhealth-<env>-xxxx -g rg-pdfhealth-<env> --query "properties.publicNetworkAccess" -o tsv
# Esperado: Disabled

# 4. Smoke test via rede privada (do OpenShift via ExpressRoute)
./scripts/azure/smoke_test.sh <env>

# 5. Verificacao completa
./scripts/azure/verify.sh <env>
```

## Tabela de parametros por ambiente

| Parametro | Sandbox | Dev (Produtos) | Prod (Produtos) |
|---|---|---|---|
| `vnetName` | `vnet-pdfhealth-sandbox` | `vnet-pdfhealth-dev` | `vnet-pdfhealth-prd` |
| `vnetAddressPrefix` | `10.200.0.0/24` | *Telecom define* | *Telecom define* |
| `subnetPePrefix` | `10.200.0.0/26` | *Telecom define* | *Telecom define* |
| `hubVnetId` | `''` (standalone) | *Plataformas fornece* | *Plataformas fornece* |
| `createDnsZones` | `true` | `false` | `false` |
| `existingDnsZoneResourceGroup` | `''` | *Plataformas fornece* | *Plataformas fornece* |
| `disablePublicAccess` | `true` | `true` | `true` |

## Cenario 3 — Workaround com IP firewall (sem ExpressRoute)

Quando o ambiente **nao tem ExpressRoute** conectado a VNet (ex: Sandbox),
o trafego do OpenShift sai pela internet publica. Nesse caso os Private
Endpoints existem mas nao sao utilizados — o acesso ocorre pelo IP publico.

Para manter seguranca sem ExpressRoute: habilitar `publicNetworkAccess`
com firewall restritivo (allow list por IP):

```bash
# Obter IP de saida do OpenShift
OCP_IP=$(oc exec deployment/extract-documents -n lab-arquitetura -- \
  python3 -c "import urllib.request; print(urllib.request.urlopen('https://ifconfig.me', timeout=5).read().decode())")

# Aplicar firewall em Cognitive Services
for name in di-pdfhealth-dev-wwpk lang-pdfhealth-dev-wwpk vis-pdfhealth-dev-wwpk; do
  az resource update \
    --ids "/subscriptions/<sub>/resourceGroups/rg-pdfhealth-dev/providers/Microsoft.CognitiveServices/accounts/$name" \
    --set properties.publicNetworkAccess=Enabled \
    --set "properties.networkAcls={\"defaultAction\":\"Deny\",\"ipRules\":[{\"value\":\"$OCP_IP\"}]}"
done

# Foundry
az resource update \
  --ids "/subscriptions/<sub>/resourceGroups/rg-pdfhealth-dev-foundry/providers/Microsoft.CognitiveServices/accounts/fh-pdfhealth-dev-wwpk" \
  --set properties.publicNetworkAccess=Enabled \
  --set "properties.networkAcls={\"defaultAction\":\"Deny\",\"ipRules\":[{\"value\":\"$OCP_IP\"}]}"

# Key Vault
az keyvault update -n kv-pdfhealth-dev-wwpk -g rg-pdfhealth-dev \
  --public-network-access Enabled --default-action Deny --bypass AzureServices
az keyvault network-rule add -n kv-pdfhealth-dev-wwpk -g rg-pdfhealth-dev \
  --ip-address "$OCP_IP/32"

# Storage
az storage account update -n stpdfhealthdevwwpk -g rg-pdfhealth-dev \
  --public-network-access Enabled --default-action Deny --bypass AzureServices
az storage account network-rule add -g rg-pdfhealth-dev \
  --account-name stpdfhealthdevwwpk --ip-address "$OCP_IP"
```

Postura resultante: **acesso publico habilitado, mas firewall bloqueia tudo
exceto o IP do OpenShift**. Private Endpoints continuam ativos — quando
ExpressRoute/DNS for configurado, remover as excecoes e voltar para Disabled.

**NOTA**: se o IP de saida do OpenShift mudar (ex: rotacao de NAT gateway),
as regras de firewall precisam ser atualizadas.

## Responsabilidades por equipe

| Equipe | Responsabilidade |
|---|---|
| **Arquitetura de TI** | Templates Bicep, scripts, documentacao, deploy no Sandbox |
| **Plataformas** | Hub VNet, ExpressRoute Gateway, DNS Private Resolver, peering, DNS Zone links |
| **Telecom** | Alocacao de CIDRs, conditional forwarders DNS on-premises, IP NAT do OpenShift |
| **Seguranca** | Validacao da postura (firewall rules, auditoria de PEs, revisao periodica de IPs) |
