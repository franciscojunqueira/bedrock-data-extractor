# Runbook: Timeout 30s da Route do APIcast (pdf-extractor)

## Sintoma

Endpoints que levam mais de 30s caem em `HTTP 504 Gateway Time-out` (servido pelo HAProxy do cluster) — mesmo que o backend conclua com sucesso (logs do pod mostram `200 OK`). No Swagger UI do dev portal o erro aparece como `Failed to fetch / CORS / Network Failure` porque o browser aborta a request antes do response chegar.

## Endpoint atualmente afetado

`POST /api/schemas/suggest` — pipeline OCR (Document Intelligence) + LLM meta-análise, tempo típico 30-60s em PDFs >1MB.

## Diagnóstico

| Componente | Timeout atual | Gerenciado por |
|---|---|---|
| Route do backend (`extract-documents-route` em `lab-arquitetura`) | **120s** ✓ | Operações internas |
| Route do APIcast production (`zync-3scale-api-lfcv7` em `3scale-corp`) | **30s** (default) ✗ | **Zync / 3scale operator** |
| Route do APIcast staging (`zync-3scale-api-ftzjv` em `3scale-corp`) | **30s** (default) ✗ | **Zync / 3scale operator** |

O APIcast corta a conexão do cliente antes que o backend (que tem 120s) consiga responder.

## Correção

Adicionar annotation `haproxy.router.openshift.io/timeout=120s` nas 2 Routes do APIcast no namespace `3scale-corp`.

**Requer**: permissão de edit em `routes.route.openshift.io` no ns `3scale-corp` (tipicamente `3scale-admin` ou `cluster-admin`).

```bash
oc annotate route zync-3scale-api-lfcv7 -n 3scale-corp \
  "haproxy.router.openshift.io/timeout=120s" --overwrite

oc annotate route zync-3scale-api-ftzjv -n 3scale-corp \
  "haproxy.router.openshift.io/timeout=120s" --overwrite
```

**Efeito colateral**: **nenhum**. Clientes continuam podendo abortar em 30s se quiserem; só estamos aumentando o máximo que o HAProxy aguarda.

**Risco do Zync reverter**: baixo — o Zync gerencia o Route em si mas tipicamente preserva annotations não-`3scale.net/*` / `zync.3scale.net/*` em reconciliation. Se reverter, a alternativa definitiva é tornar o endpoint async (seção abaixo).

## Validação pós-correção

```bash
TOKEN=$(curl -sS -X POST "https://sso-dev.orizon.com.br/auth/realms/lab-arquitetura/protocol/openid-connect/token" \
  -d grant_type=client_credentials -d client_id=document-extractor-api -d client_secret=... \
  | jq -r .access_token)

time curl -sS -X POST "https://pdf-extractor-lab-arquitetura-dev-apicast-production.api.ocpdh.orizon.com.br/api/schemas/suggest" \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@pdf-grande.pdf" \
  -w "\nHTTP=%{http_code} time=%{time_total}s\n"
```

Esperado: HTTP 200 em até 120s. Se ainda der 504 em 30s: Zync reverteu — seguir para alternativa async.

## Alternativa definitiva (se 504 persistir)

Refactor do endpoint `/api/schemas/suggest` para pattern assíncrono, idêntico ao `/api/extract/async`:

- `POST /api/schemas/suggest` → HTTP 202 + `{ "suggestion_id": "s_<hash>", "poll_url": "..." }`
- `GET /api/schemas/suggest/jobs/{id}` → HTTP 200 com schema sugerido quando pronto
- Reusa `app/jobs.py` adicionando um novo `JOB_TYPE_SUGGEST`

Escopo estimado: 1 dia.

## Referências

- [scripts/3scale/apply.sh](../../scripts/3scale/apply.sh) — gerenciamento do product/backend via API admin 3scale
- [k8s/base/route.yaml](../../k8s/base/route.yaml) — Route do backend (`120s` já aplicado aqui)
- [docs/ARCHITECTURE.md §2](../ARCHITECTURE.md) — justificativa histórica do `/api/extract/async`
