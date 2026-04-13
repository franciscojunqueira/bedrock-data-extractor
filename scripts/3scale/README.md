# scripts/3scale — Gestao do API Gateway 3scale

Scripts imperativos para configuracao do Red Hat 3scale API Management.
Usados como fallback quando o 3scale Operator nao esta disponivel ou para
operacoes que exigem controle fino (dev portal, CORS, metricas).

## Pre-requisitos

- `curl` e `jq` instalados
- Arquivo de credenciais `env.<env>.sh` neste diretorio (veja `env.example.sh`)
- Acesso de rede ao 3scale Admin API e ao RHSSO

## Credenciais

```bash
cp env.example.sh env.dev.sh
vim env.dev.sh  # preencher THREESCALE_ADMIN_URL, TOKEN, etc.
```

Os arquivos `env.*.sh` sao gitignored (contem secrets).

## Scripts

### apply.sh

Gestao completa do Product + Backend + mapping rules + policies.

```bash
./scripts/3scale/apply.sh dev plan      # mostra o que sera feito
./scripts/3scale/apply.sh dev apply     # cria/atualiza tudo
./scripts/3scale/apply.sh dev promote   # promove sandbox -> production
./scripts/3scale/apply.sh dev test      # smoke test (cria account, app, chama /health)
./scripts/3scale/apply.sh dev delete    # remove tudo (requer --yes)
```

Idempotente — detecta drift antes de cada operacao. Configura:
- Product `pdf-extractor` com OIDC
- Backend `pdf_extractor_backend`
- Mapping rules para todos os endpoints
- Policy chain: CORS, upstream timeout 120s, rate limit, cache, apicast

### apply-devportal.sh

Configuracao do Developer Portal (planos, ActiveDocs, templates CMS).

```bash
./scripts/3scale/apply-devportal.sh dev plan             # mostra o que sera feito
./scripts/3scale/apply-devportal.sh dev apply             # aplica tudo
./scripts/3scale/apply-devportal.sh dev apply-plan        # somente plano "API Access"
./scripts/3scale/apply-devportal.sh dev apply-activedoc   # somente OpenAPI/Swagger
./scripts/3scale/apply-devportal.sh dev apply-templates   # somente templates CMS
```

Componentes:
- Application Plan "API Access" com `approval_required=true`
- ActiveDoc (OpenAPI 3) a partir de `threescale/devportal/activedocs/`
- Templates CMS (Liquid): layout, menu, homepage, docs, guia

### apply-keycloak-cors.sh

Configuracao de CORS no Keycloak para o Swagger UI do Dev Portal.

```bash
./scripts/3scale/apply-keycloak-cors.sh dev plan              # mostra o que sera feito
./scripts/3scale/apply-keycloak-cors.sh dev apply              # cria client + web origins
./scripts/3scale/apply-keycloak-cors.sh dev apply-app <cid>   # adiciona CORS para app aprovada
./scripts/3scale/apply-keycloak-cors.sh dev delete             # remove client
```

Cria client publico `devportal-swagger` (CORS-only, sem auth flows) e
adiciona Web Origins para que o Swagger UI do Dev Portal possa chamar
a API via browser.

### reset-metric.sh

Operacao one-shot para zerar contadores do 3scale.

```bash
./scripts/3scale/reset-metric.sh
```

Cria uma nova metrica (`requests`) e redireciona todos os mapping rules
do built-in `hits` para ela. Como os contadores do 3scale sao append-only,
trocar a metrica e o unico modo de "zerar". Ja executado — manter para
referencia e eventual necessidade futura.

## Fluxo tipico

```bash
./scripts/3scale/apply.sh dev apply        # 1. product + backend
./scripts/3scale/apply.sh dev promote      # 2. promover config
./scripts/3scale/apply-devportal.sh dev apply  # 3. dev portal
./scripts/3scale/apply-keycloak-cors.sh dev apply  # 4. CORS
./scripts/3scale/apply.sh dev test         # 5. smoke test
```
