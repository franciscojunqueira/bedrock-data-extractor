# k8s/samples — Cliente async de demonstracao

Manifests de exemplo que rodam um cliente do `pdf-extractor` dentro do
mesmo namespace do backend, para demonstrar e testar o fluxo assincrono
com callback webhook ponta a ponta.

## Conteudo

- **`async-client-demo.yaml`** — Deployment + Service + ConfigMap placeholder.
  Executa em loop: submete um PDF via `POST /api/extract/async`, aguarda
  o callback assinado via HMAC-SHA256 e loga o resultado.

## Pre-requisitos

- Namespace `lab-arquitetura` ativo
- Credenciais OIDC de uma Application aprovada no dev portal (ou do
  `document-extractor-api` que criamos diretamente)
- Um PDF de amostra (existe em `tests/regression/inputs/`)

## Deploy

```bash
# 1. Secret com as credenciais do cliente
oc create secret generic async-client-demo-creds \
  --from-literal=CLIENT_ID=document-extractor-api \
  --from-literal=CLIENT_SECRET='<seu-secret>' \
  -n lab-arquitetura

# 2. ConfigMap com o script Python (sobrescreve o placeholder do manifest)
oc create configmap async-client-demo-script \
  --from-file=client_async_demo.py=../../scripts/testing/client_async_demo.py \
  --dry-run=client -o yaml | oc apply -n lab-arquitetura -f -

# 3. ConfigMap com um PDF de teste
oc create configmap async-client-demo-pdf \
  --from-file=sample.pdf=../../tests/regression/inputs/2717129319022026-125012.pdf \
  --dry-run=client -o yaml | oc apply -n lab-arquitetura -f -

# 4. Aplica o Deployment + Service
oc apply -f async-client-demo.yaml -n lab-arquitetura
```

## Observacao

Note que o `callback_url` aponta para o DNS interno:

```
http://async-client-demo.lab-arquitetura.svc.cluster.local:9000/webhook
```

O pod do `pdf-extractor` alcanca esse hostname diretamente via Service DNS
do cluster — sem sair para a internet, sem Route publico. Em producao um
cliente real que roda fora do cluster teria que expor um endpoint HTTPS
publico.

## Logs

```bash
oc logs -f deployment/async-client-demo -n lab-arquitetura
```

Saida esperada a cada ~2min (uma iteracao do loop):

```
=== iteration 2026-04-11T18:30:12-03:00 ===
[step 1] obtendo token OIDC de https://sso-dev.orizon.com.br/...
  token ok (len=1392)
[step 2] starting callback server on 0.0.0.0:9000
listening for callback on http://0.0.0.0:9000/webhook (timeout 300s)
[step 3] submit async pdf=/data/sample.pdf schema=tiss-medico callback_url=http://async-client-demo...
  accepted job_id=j_a1b2c3d4e5f6
[step 4] aguardando callback (timeout 300s)
[callback-srv] 10.106.X.X - - [11/Apr/2026 18:30:45] "POST /webhook HTTP/1.1" 200 -
[callback-srv] OK job_id=j_a1b2c3d4e5f6 status=done
[step 5] callback recebido status=done
{
  "protocolo": { ... },
  ...
}
```

## Re-executar apos atualizar o script

```bash
oc create configmap async-client-demo-script \
  --from-file=client_async_demo.py=../../scripts/testing/client_async_demo.py \
  --dry-run=client -o yaml | oc apply -n lab-arquitetura -f -

oc rollout restart deployment/async-client-demo -n lab-arquitetura
```

## Limpar

```bash
oc delete -f async-client-demo.yaml -n lab-arquitetura
oc delete configmap async-client-demo-script async-client-demo-pdf -n lab-arquitetura
oc delete secret async-client-demo-creds -n lab-arquitetura
```
