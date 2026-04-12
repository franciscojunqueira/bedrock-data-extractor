# 3scale Dev Portal — Arquitetura de TI Orizon

Dev Portal do tenant 3scale da area de Arquitetura de TI. Serve como
auto-atendimento para equipes de produtos Orizon e parceiros Advice
solicitarem credenciais OIDC para consumo das APIs internas expostas pela
Arquitetura (hoje: `pdf-extractor`).

**Governanca minima:** toda solicitacao de credencial passa por aprovacao
manual de um administrador do tenant — o plano `API Access` tem
`approval_required=true`. Assim o portal pode ficar exposto na internet
(em dev, protegido adicionalmente por Site Access Code).

## Estrutura

```
threescale/devportal/
├── activedocs/
│   └── pdf-extractor.openapi.json     # OpenAPI 3.0 do pdf-extractor (ActiveDoc)
├── templates/
│   ├── layouts/
│   │   └── main_layout.liquid         # layout base (Orizon brand)
│   ├── partials/
│   │   └── menu.liquid                # navbar + user menu
│   └── pages/
│       ├── homepage.liquid            # "/" — landing com CTA
│       ├── documentation.liquid       # "/docs" — Swagger UI do ActiveDoc
│       └── guia.liquid                # "/guia" — guia de integracao
└── README.md
```

Script de aplicacao: [scripts/3scale/apply-devportal.sh](../../scripts/3scale/apply-devportal.sh)

## O que o apply-devportal.sh configura

| Componente | System name | Descricao |
|---|---|---|
| **Application Plan** | `api_access` | "API Access", published, `approval_required=true` |
| **ActiveDoc** (OpenAPI) | `pdf-extractor` | OpenAPI 3.0 com 5 operacoes + schema OIDC |
| **Layout** | `main_layout` | Brand Orizon (cores `#000029` / `#1769FF`) |
| **Partial** | `menu` | Navbar com items dinamicos (Entrar/Minhas Apps) |
| **Page** | `homepage` (path `/`) | Landing com loop dinamico sobre Products OIDC |
| **Page** | `documentation` (path `/docs`) | Swagger UI renderizando o ActiveDoc |
| **Page** | `guia` (path `/guia`) | Guia passo-a-passo de integracao |

## Uso

### Pre-requisitos
- `apply.sh dev apply` deve ja ter rodado (o Product `pdf_extractor`
  precisa existir antes, pois o ActiveDoc e o `{% for service %}` do
  template o referenciam).
- Arquivo `scripts/3scale/env.dev.sh` preenchido (compartilhado com `apply.sh`).

### Comandos

```bash
# dry-run: mostra o que sera criado/atualizado
./scripts/3scale/apply-devportal.sh dev plan

# apply completo (plan + ActiveDoc + todos os templates)
./scripts/3scale/apply-devportal.sh dev apply

# sub-comandos (util em iteracoes durante desenvolvimento dos templates)
./scripts/3scale/apply-devportal.sh dev apply-plan
./scripts/3scale/apply-devportal.sh dev apply-activedoc
./scripts/3scale/apply-devportal.sh dev apply-templates

# destruir o plan (apenas — nao mexe no ActiveDoc nem nos templates)
./scripts/3scale/apply-devportal.sh dev delete-plan --yes
```

O script e **idempotente estrito**: ele fetcha o estado atual de cada
recurso e so faz `PUT`/`POST` quando detecta drift. Rodar `apply` duas
vezes seguidas com zero mudancas locais nao cria nenhuma versao nova
de template nem dispara o Zync.

## Governanca — fluxo de aprovacao

1. **Usuario** acessa `https://<portal>/signup`, cadastra org + user.
2. **Usuario** vai em "Minhas Aplicacoes" e cria uma Application
   apontando para o plano `API Access`.
3. A Application entra em estado `pending`. O Zync **ainda nao**
   sincroniza o client no RHSSO.
4. **Administrador** recebe notificacao no Admin Portal
   (Accounts -> Pending). Clica em "Accept" apos validar:
   - Email corporativo (dominio orizon.com.br ou advice.com.br)
   - Caso de uso descrito
   - Alinhamento com politicas de consumo da Arquitetura
5. Ao aprovar, a Application vai para `live`. Zync sincroniza
   automaticamente o client no realm `lab-arquitetura` do RHSSO e o
   `client_secret` fica visivel para o usuario em "Minhas Aplicacoes".

**Revogacao:** administrador muda estado da Application para `suspended`
ou deleta — Zync remove o client do RHSSO via webhook.

## Site Access Code (dev only)

Em dev, o portal tem um Site Access Code ativado
(`provider.json.site_access_code`). A URL de acesso e:

```
https://lab-arquitetura-dev.api.ocpdh.orizon.com.br/
```

Na primeira visita, o usuario precisa informar o access code para ver
qualquer pagina. Isso e um airlock extra em dev/hml antes do portal ficar
publico em prd.

## Paths e navegacao

| URL | Template | Auth necessaria |
|---|---|---|
| `/` | homepage | publica (apos access code) |
| `/docs` | documentation (Swagger UI) | publica (apos access code) |
| `/guia` | guia | publica (apos access code) |
| `/signup` | builtin 3scale | publica |
| `/login` | builtin 3scale | publica |
| `/apps` | builtin 3scale | precisa user logado |
| `/admin/account` | builtin 3scale | precisa user logado |

## Edicao dos templates

1. Edite o `.liquid` correspondente em `templates/`.
2. Rode `./scripts/3scale/apply-devportal.sh dev apply-templates`.
3. Acesse o portal (`/`, `/docs`, `/guia`) — templates sao publicados
   automaticamente pelo script (passam de `draft` para `published`).

**Variaveis Liquid uteis** (ver [referencia](https://lab-arquitetura-dev-admin.api.ocpdh.orizon.com.br/p/admin/liquid_docs)):
- `provider.name`, `provider.services`, `provider.api_specs`
- `current_user`, `current_account`
- `page.title`, `page.url`
- `service.name`, `service.system_name`, `service.description`
- `spec.url`, `spec.api_product_production_public_base_url`

## Edicao do ActiveDoc

1. Edite `activedocs/pdf-extractor.openapi.json` (OpenAPI 3.0).
2. Rode `./scripts/3scale/apply-devportal.sh dev apply-activedoc`.
3. A `/docs` re-renderiza automaticamente com Swagger UI da nova spec.

Para validar o JSON localmente antes:

```bash
python3 -c "import json; json.load(open('threescale/devportal/activedocs/pdf-extractor.openapi.json'))"
```

## Promocao para hml/prd

O mesmo script aceita `hml` e `prd` como primeiro argumento. Cada
ambiente usa seu proprio `env.<env>.sh` com URL/token da tenant
correspondente:

```bash
./scripts/3scale/apply-devportal.sh hml apply
./scripts/3scale/apply-devportal.sh prd apply
```

Na abordagem ArgoCD (ver [../README.md](../README.md)) os templates
Liquid **nao** sao gerenciados por 3scale Operator (nao ha CRD) — o
caminho pro ArgoCD e rodar o script via **PreSync Hook** ou via
**ArgoCD Job resource** que executa o script numa imagem com `curl` +
`python3`. Alternativa mais avancada: 3scale-toolbox ou o CRD
`DeveloperPortal` do Operator (se disponivel na versao instalada).

## Pendencias

- [ ] ArgoCD integration (rodar o script via Job PreSync Hook ou
      migrar templates para CRD quando disponivel)
- [ ] Custom signup form: hoje usa o built-in — poderia ter campos
      customizados (time, squad, proposito de uso) via CMS override
      de `signup/show`
- [ ] E-mail transacional de aprovacao: hoje usa default do 3scale;
      personalizar via templates CMS do tipo `email`
- [ ] i18n: todas as strings estao em pt-BR hardcoded — extrair para
      locales se houver demanda
