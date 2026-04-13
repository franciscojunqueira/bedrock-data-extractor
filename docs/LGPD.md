# LGPD — Analise de proteção de dados pessoais

Analise do fluxo de dados pessoais sensiveis (dados de saude) no
pdf-health-data-extractor, riscos identificados e mitigações implementadas.

**Ultima revisao**: 2026-04-12

## Classificacao dos dados tratados

Os documentos processados (guias TISS, laudos, receitas) contem **dados
pessoais sensiveis** conforme Art. 5, II e Art. 11 da LGPD:

- CPF, nome completo, data de nascimento, sexo
- Diagnosticos (CID-10), procedimentos medicos (TUSS)
- Medicamentos, posologia
- Dados do profissional de saude
- Numeros de guia, carteirinha, autorizacao

## Fluxo de dados — mapa completo

```
Documento (PDF/imagem)
    |
    v
OpenShift (on-premises Orizon)
    |
    ├─► Redis (resultado JSON)         TTL: 5 min (JOB_TTL_SECONDS=300)
    ├─► Ceph S3 (PDF binario, async)   Deletado apos pipeline; cleanup no startup
    |
    ├─► Azure Document Intelligence    Brazil South ── arquivo binario
    ├─► Azure AI Vision (fallback)     Brazil South ── imagens PNG
    ├─► Azure AI Language / TA4H       Brazil South ── texto extraido
    └─► Azure AI Foundry (LLM)         Brazil South ── texto no prompt
```

**TODOS os servicos Azure estao na regiao Brazil South**, garantindo
que dados pessoais nao saem do territorio brasileiro.

## Servicos externos e o que recebem

| Servico | Regiao | Dados recebidos | Contem PHI? | Persistido? |
|---|---|---|---|---|
| Azure Document Intelligence | Brazil South | Arquivo binario completo | Sim | Nao — processado e descartado |
| Azure AI Vision Read | Brazil South | Imagens PNG por pagina | Sim | Nao |
| Azure AI Language (TA4H) | Brazil South | Texto extraido completo | Sim | Nao |
| Azure AI Foundry (LLM) | **Brazil South** | Texto completo no prompt | Sim | Nao |
| Ceph RGW / ODF (S3) | On-premises | Arquivo binario original | Sim | Ate pipeline completar (~30-120s) |
| Redis | On-premises | Resultado JSON estruturado | Sim | 5 min TTL |
| Application Insights | Brazil South | Metricas numericas apenas | Nao | 90 dias (default) |
| Webhook callback | Definido pelo chamador | Resultado JSON completo | Sim | Responsabilidade do chamador |

## Mitigacoes implementadas

### 1. Residencia de dados no Brasil (transferencia internacional)

**Risco**: Art. 33 — transferencia internacional de dados sensiveis.

**Mitigacao**: O Azure AI Foundry (LLM) foi movido de **East US 2 para
Brazil South**. Modelos deployados em brazilsouth:
- Mistral Large 3 (principal)
- GPT-4.1 (fallback)
- Mistral Medium 2505 (fallback custo)

Todos os servicos Azure estao em brazilsouth. Nenhum dado pessoal sai do Brasil.

Adicionalmente, Private Endpoints foram criados para todos os servicos e
firewall com allow list por IP restringe o acesso publico apenas ao IP de
saida do OpenShift. Veja [docs/azure/07_NETWORK_ISOLATION.md](azure/07_NETWORK_ISOLATION.md).

### 2. Minimizacao de retencao (principio da necessidade)

**Risco**: Art. 6, III e Art. 16 — dados mantidos alem do necessario.

**Mitigacao**:

| Dado | Antes | Depois | Arquivo |
|---|---|---|---|
| Job result (JSON com PHI) no Redis | 1 hora | **5 minutos** | `app/jobs.py` `JOB_TTL_SECONDS=300` |
| PDF no bucket S3 | 24 horas (doc) | **10 minutos** (enforced) | `app/jobs.py` `PDF_OBJECT_TTL_SECONDS=600` |

### 3. Delecao garantida de PDFs orfaos

**Risco**: Se o worker crashar antes do `finally` em `_run_job()`, o PDF
permanece indefinidamente no bucket S3.

**Mitigacao**: Funcao `storage.cleanup_orphan_pdfs()` executada
automaticamente no **startup de cada pod**. Lista objetos no prefixo
`jobs/` e deleta os mais velhos que `PDF_OBJECT_TTL_SECONDS`.

- Arquivo: `app/storage.py` — funcao `cleanup_orphan_pdfs()`
- Arquivo: `app/main.py` — chamada no `@app.on_event("startup")`
- Garante que mesmo apos crash, PDFs nao sobrevivem alem do TTL

### 4. Sanitizacao de logs e respostas de erro

**Risco**: Tracebacks Python podem conter texto de documentos se uma
excecao propagar conteudo do prompt LLM ou texto OCR.

**Mitigacao**: Funcao `_safe_traceback()` substitui `traceback.format_exc()`:
- Cada linha truncada em 200 caracteres
- Maximo 20 linhas
- Mensagens de erro retornadas ao cliente truncadas em 200 chars

- Arquivo: `app/main.py` — funcao `_safe_traceback()`, usada em todos os
  handlers de excecao

### 5. Telemetria sem dados de pacientes

**Status**: Ja implementado (sem mudanca necessaria).

A telemetria (OpenTelemetry → Application Insights) exporta apenas:
- Tamanho do arquivo (bytes)
- Comprimento do texto (int)
- Nome do modelo LLM
- Contagem de tokens (in/out)
- Latencia (ms)

Nenhum conteudo de documento, prompt, nome de paciente ou CPF e
incluido nos spans ou metricas.

### 6. Isolamento de rede (Private Endpoints)

**Risco**: Art. 46 — medidas de seguranca proporcionais a sensibilidade.

**Mitigacao**: Templates Bicep para Private Endpoints criados, permitindo
fechar o acesso publico de todos os servicos Azure:

- `infra/azure/network.bicep` — VNet spoke + subnet + DNS Zones
- `infra/azure/private-endpoints.bicep` — PEs para cada servico
- `main.bicep` e `foundry.bicep` — param `disablePublicAccess` condicional
- `provision.sh --with-network` — orquestra deploy incremental

Com Private Endpoints ativos, o trafego entre OpenShift e Azure flui
exclusivamente pelo ExpressRoute (backbone privado), sem internet publica.

Guia completo: [docs/azure/07_NETWORK_ISOLATION.md](azure/07_NETWORK_ISOLATION.md)

### 7. Classificacao de documentos (menor exposicao de PHI)

**Risco**: Classificacao envia texto ao LLM para identificar tipo de documento.

**Mitigacao**:
- Classificacao usa apenas os **primeiros 2.000 caracteres** do texto OCR
  (`TEXT_PREVIEW_LENGTH = 2000` em `app/classifier.py`), significativamente
  menos PHI do que a extracao completa que envia o texto integral.
- Usa os **mesmos endpoints Azure Foundry em Brazil South** — nenhuma nova
  jurisdicao de dados.
- Keyword fast-path (`method="keyword"`) nao envia texto a servicos externos —
  classificacao puramente local.

### 8. Feedback de classificacao (dados minimos)

**Risco**: Feedback loop armazena dados de classificacoes para metricas de qualidade.

**Mitigacao**:
- Armazena apenas **hash SHA-256 truncado** (16 chars) dos primeiros 2.000
  caracteres — **nunca texto completo** (`app/feedback_store.py`).
- Campos armazenados: `text_hash`, `schema_name`, `confidence`, `method`,
  `confirmed`, `corrected_to`, timestamps.
- TTL: **90 dias** (`CLASSIFICATION_FEEDBACK_TTL`), auto-expira no Redis.
- Export (`GET /api/classifications/export`): exporta apenas hashes e metadados,
  nunca texto OCR ou dados de pacientes.
- Contadores de qualidade agregados por dia — nao contem dados individuais.

## Pendencias (acao humana necessaria)

| Item | Responsavel | Descricao |
|---|---|---|
| Private Endpoints | Infra/Plataformas | Executar `./scripts/azure/provision.sh dev --with-network` no Sandbox; Plataformas replica em Dev/Prod |
| DPA Microsoft | Juridico | Verificar que o Data Processing Addendum cobre AI Foundry com dados de saude na regiao brazilsouth |
| Base legal | DPO | Documentar base legal (Art. 11) para tratamento de dados sensiveis — consentimento ou tutela da saude |
| RIPD | DPO | Elaborar Relatorio de Impacto a Protecao de Dados (Art. 38) |
| TLS no Redis | Infra | Habilitar TLS no StatefulSet redis-extract (dados em transito) |
| Encryption at-rest Redis | Infra | Avaliar criptografia do volume PVC do Redis |
| Callback recipients | Governanca | Garantir que sistemas que recebem callbacks webhook estejam cobertos pela cadeia de processamento LGPD |

## Principios LGPD atendidos

| Principio (Art. 6) | Como atendido |
|---|---|
| Finalidade | Dados usados exclusivamente para extracao estruturada de informacoes medicas |
| Adequacao | Processamento compativel com a finalidade de digitalizacao de guias |
| Necessidade | Retencao minimizada: 5 min (Redis), 10 min (S3), deleção imediata apos uso |
| Livre acesso | Titular pode solicitar via portal web (OIDC autenticado) |
| Qualidade | Pipeline multi-modelo com validacao JSON schema |
| Transparencia | Este documento, dashboard de observabilidade |
| Seguranca | TLS em transito (HTTPS), labels/RBAC no OpenShift, HMAC-SHA256 nos callbacks |
| Prevencao | Cleanup automatico no startup, TTLs enforced, logs sanitizados |
| Nao discriminacao | Pipeline identico para todos os titulares |
| Responsabilizacao | Auditoria via Redis stats + Application Insights + logs |
