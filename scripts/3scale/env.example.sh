# =============================================================================
# Template de config por ambiente — copiar para env.<dev|hml|prd>.sh
# e preencher com os valores reais. Os arquivos env.*.sh sao gitignored.
# =============================================================================

# URL admin da tenant 3scale (sem barra final)
export THREESCALE_ADMIN_URL="https://lab-arquitetura-dev-admin.api.ocpdh.orizon.com.br"

# Access token com escopo "Account Management API" (read+write)
export THREESCALE_TOKEN="REPLACE_ME"

# URL privada do backend (Route OpenShift do extract-documents)
export BACKEND_PRIVATE_URL="https://extract-documents-route-lab-arquitetura.apps.ocpdh.orizon.local:443"

# OIDC issuer do RHSSO, com credenciais do client Zync embutidas:
#   https://<client_id>:<client_secret>@<sso-host>/auth/realms/<realm>
export OIDC_ISSUER_ENDPOINT="https://3scale-admin:REPLACE_ME@sso-dev.orizon.com.br/auth/realms/lab-arquitetura"

# (opcionais — defaults em apply.sh)
# export PRODUCT_NAME="pdf-extractor"
# export PRODUCT_SYSTEM_NAME="pdf_extractor"
# export BACKEND_NAME="pdf-extractor-backend"
# export BACKEND_SYSTEM_NAME="pdf_extractor_backend"
# export PLAN_NAME="Basic"
# export PLAN_SYSTEM_NAME="basic"
