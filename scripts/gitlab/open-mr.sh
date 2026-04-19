#!/usr/bin/env bash
# open-mr: abre Merge Request em gitlab.orizon.local a partir da branch
# atual, usando o remote "gitlab" e PAT vindo do git credential helper
# (osxkeychain no macOS). Zero input interativo se o PAT já está cacheado.
#
# Uso:
#   open-mr.sh [options]
#
# Options:
#   -t <title>     Título do MR (default: subject do último commit).
#   -b <branch>    Branch de destino (default: main).
#   -d             Draft/WIP MR.
#   -r <user,...>  Reviewers por username (comma-separated).
#   -m <text>      Descrição/message explícita. Default: template automático.
#   --push         Faz `git push -u gitlab HEAD` antes de abrir o MR.
#   --dry-run      Imprime o payload JSON + URL alvo sem chamar a API.
#   -h|--help      Esta ajuda.
#
# Pré-requisitos:
#   - Remote "gitlab" apontando para um projeto em gitlab.orizon.local.
#   - PAT cacheado no git credential helper (ou em $GITLAB_TOKEN).
#   - Branch commitada localmente e, idealmente, já pushed (ou use --push).

set -u

log()     { printf '[open-mr] %s\n' "$*" >&2; }
log_err() { printf '[open-mr] ERRO: %s\n' "$*" >&2; }
die()     { log_err "$*"; exit 1; }

usage() {
  sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'
  exit 0
}

# --- parse flags ---
TITLE=""
TARGET_BRANCH="main"
DRAFT=0
REVIEWERS=""
MESSAGE=""
DO_PUSH=0
DRY_RUN=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    -t) TITLE="$2"; shift 2 ;;
    -b) TARGET_BRANCH="$2"; shift 2 ;;
    -d) DRAFT=1; shift ;;
    -r) REVIEWERS="$2"; shift 2 ;;
    -m) MESSAGE="$2"; shift 2 ;;
    --push) DO_PUSH=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage ;;
    *) die "flag desconhecida: $1" ;;
  esac
done

# --- pré-flight ---
command -v curl >/dev/null || die "curl não está no PATH"
command -v jq   >/dev/null || die "jq não está no PATH"
command -v git  >/dev/null || die "git não está no PATH"

REMOTE_URL=$(git remote get-url gitlab 2>/dev/null || true)
[[ -z "$REMOTE_URL" ]] && die "remote 'gitlab' não configurado (git remote -v)"

# Extrai host e project path do URL (HTTP ou SSH).
# Ex: http://gitlab.orizon.local/group/sub/proj.git
#     git@gitlab.orizon.local:group/sub/proj.git
HOST=$(printf '%s' "$REMOTE_URL" | sed -E 's#^(https?://|git@)##; s#[:/].*$##')
PROJECT_PATH=$(printf '%s' "$REMOTE_URL" \
  | sed -E 's#^https?://[^/]+/##; s#^git@[^:]+:##; s#\.git$##')

[[ -z "$HOST" || -z "$PROJECT_PATH" ]] && die "não consegui parsear host/project de: $REMOTE_URL"

# Scheme: mantém o do remote (http no caso Orizon on-prem).
SCHEME=$(printf '%s' "$REMOTE_URL" | grep -oE '^https?' || echo "https")
API_BASE="${SCHEME}://${HOST}/api/v4"
PROJECT_ENC=$(printf '%s' "$PROJECT_PATH" | jq -sRr @uri)

CURRENT_BRANCH=$(git rev-parse --abbrev-ref HEAD)
[[ "$CURRENT_BRANCH" == "$TARGET_BRANCH" ]] && \
  die "branch atual ($CURRENT_BRANCH) é igual ao target ($TARGET_BRANCH)"

# Title default: subject do último commit.
if [[ -z "$TITLE" ]]; then
  TITLE=$(git log -1 --pretty=%s)
fi

# Draft prefix (convenção GitLab).
if [[ "$DRAFT" == "1" ]] && [[ "$TITLE" != Draft:* ]]; then
  TITLE="Draft: $TITLE"
fi

# Description default: template com commits da branch. Usa refs remotas
# (gitlab/main ou origin/main) quando disponíveis, pois main local costuma
# estar desatualizada; fallback para ref local.
if [[ -z "$MESSAGE" ]]; then
  BASE_REF="$TARGET_BRANCH"
  for candidate in "gitlab/$TARGET_BRANCH" "origin/$TARGET_BRANCH" "$TARGET_BRANCH"; do
    if git rev-parse --verify --quiet "$candidate" >/dev/null; then
      BASE_REF="$candidate"
      break
    fi
  done
  COMMITS=$(git log "${BASE_REF}..${CURRENT_BRANCH}" --pretty='- %s' 2>/dev/null \
    | head -10 || true)
  [[ -z "$COMMITS" ]] && COMMITS="- (nenhum commit novo detectado em relação a $BASE_REF)"
  MESSAGE=$(cat <<EOF
## Summary

$COMMITS

## Test plan

- [ ] TODO

EOF
)
fi

# --- resolve PAT ---
PAT="${GITLAB_TOKEN:-}"
if [[ -z "$PAT" ]]; then
  cred=$(printf 'protocol=%s\nhost=%s\n\n' "$SCHEME" "$HOST" | git credential fill 2>/dev/null || true)
  PAT=$(printf '%s' "$cred" | awk -F= '/^password=/{sub(/^password=/,""); print}')
fi
[[ -z "$PAT" ]] && die "PAT não encontrado. Exporte GITLAB_TOKEN ou cache no git credential helper"

# --- opcional push ---
if [[ "$DO_PUSH" == "1" ]]; then
  log "git push -u gitlab $CURRENT_BRANCH"
  git push -u gitlab "$CURRENT_BRANCH" >&2
fi

# --- payload ---
PAYLOAD=$(jq -n \
  --arg src "$CURRENT_BRANCH" \
  --arg tgt "$TARGET_BRANCH" \
  --arg title "$TITLE" \
  --arg desc "$MESSAGE" \
  --arg reviewers "$REVIEWERS" \
  '{
     source_branch: $src,
     target_branch: $tgt,
     title: $title,
     description: $desc,
     remove_source_branch: true,
     squash: false
   }
   + (if $reviewers == "" then {} else {reviewer_ids: ($reviewers | split(",") | map(tonumber))} end)')

TARGET_URL="${API_BASE}/projects/${PROJECT_ENC}/merge_requests"

if [[ "$DRY_RUN" == "1" ]]; then
  echo "=== dry-run ==="
  echo "POST $TARGET_URL"
  echo "project path: $PROJECT_PATH"
  echo "source: $CURRENT_BRANCH  ->  target: $TARGET_BRANCH"
  echo "title:  $TITLE"
  echo "payload:"
  echo "$PAYLOAD" | jq .
  exit 0
fi

# --- call API ---
log "POST $TARGET_URL"
HTTP_CODE_FILE=$(mktemp)
BODY=$(curl -sS --max-time 30 \
  -H "PRIVATE-TOKEN: $PAT" \
  -H "Content-Type: application/json" \
  -X POST \
  -w "%{http_code}" \
  -o >(cat) \
  "$TARGET_URL" \
  --data "$PAYLOAD" 2>&1) || true

# Último bloco do output é o http_code (por -w) — separar.
HTTP_CODE="${BODY##*$'\n'}"
BODY_CONTENT="${BODY%$'\n'*}"

# Fallback de parsing se -w não separar via \n (depende do curl).
if ! [[ "$HTTP_CODE" =~ ^[0-9]{3}$ ]]; then
  HTTP_CODE=$(printf '%s' "$BODY" | tail -c 4 | head -c 3)
  BODY_CONTENT="${BODY%"$HTTP_CODE"}"
fi

rm -f "$HTTP_CODE_FILE"

if [[ "$HTTP_CODE" =~ ^2 ]]; then
  WEB_URL=$(printf '%s' "$BODY_CONTENT" | jq -r '.web_url // empty' 2>/dev/null || true)
  IID=$(printf '%s' "$BODY_CONTENT" | jq -r '.iid // empty' 2>/dev/null || true)
  log "MR criado: !$IID"
  [[ -n "$WEB_URL" ]] && echo "$WEB_URL"
  exit 0
fi

# Se já existe, GitLab retorna 409 com msg amigável. Tenta extrair URL via listing.
if [[ "$HTTP_CODE" == "409" ]]; then
  log "MR já existe para essa branch. Buscando..."
  EXISTING=$(curl -sS --max-time 15 \
    -H "PRIVATE-TOKEN: $PAT" \
    "${API_BASE}/projects/${PROJECT_ENC}/merge_requests?source_branch=${CURRENT_BRANCH}&state=opened" \
    | jq -r '.[0].web_url // empty' 2>/dev/null || true)
  if [[ -n "$EXISTING" ]]; then
    echo "$EXISTING"
    exit 0
  fi
fi

log_err "API retornou HTTP $HTTP_CODE"
printf '%s\n' "$BODY_CONTENT" | jq . 2>/dev/null || printf '%s\n' "$BODY_CONTENT"
exit 1
