#!/usr/bin/env bash
# =============================================================================
# Build local + push da imagem extract-documents pro quay-corp.
# Autor: Arquitetura de TI — Orizon
# Data:  2026-04-12
#
#
# Produz imagem linux/amd64 (x86) mesmo em hosts arm64 (Apple Silicon) via
# --platform. A imagem e tagueada em quay-corp.orizon.com.br/ocpdh_lab-arquitetura,
# que e o registry corporativo ja usado pelos demais deployments do namespace.
#
# PRE-REQUISITOS
#   - podman instalado (macOS/Linux)
#   - podman login em quay-corp.orizon.com.br
#   - Dockerfile na raiz do repo
#
# USO
#   ./scripts/openshift/build-push.sh [tag]     # default tag: v5-async-hybrid
#   ./scripts/openshift/build-push.sh v5.1-rc
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT"

REGISTRY="${REGISTRY:-quay-corp.orizon.com.br}"
ORG="${ORG:-ocpdh_lab-arquitetura}"
IMAGE_NAME="${IMAGE_NAME:-extract-documents}"
TAG="${1:-v5-async-hybrid}"

FULL_REF="${REGISTRY}/${ORG}/${IMAGE_NAME}:${TAG}"

err()  { printf '\033[31m[erro]\033[0m %s\n' "$*" >&2; exit 1; }
info() { printf '\033[36m[info]\033[0m %s\n' "$*" >&2; }
ok()   { printf '\033[32m[ ok ]\033[0m %s\n' "$*" >&2; }

command -v podman >/dev/null 2>&1 || err "podman nao encontrado no PATH"

if ! podman login --get-login "$REGISTRY" >/dev/null 2>&1; then
  err "podman nao esta logado em $REGISTRY — rode 'podman login $REGISTRY' primeiro"
fi

info "image: $FULL_REF"
info "platform: linux/amd64 (x86) — OpenShift nodes sao x86 mesmo buildando em arm64"
info "building..."
podman build --platform=linux/amd64 -f Dockerfile -t "$FULL_REF" .
ok "build ok"

info "pushing..."
podman push "$FULL_REF"
ok "push ok"

printf '\n'
ok "imagem pronta: $FULL_REF"
info "para deployar: ./scripts/openshift/deploy.sh dev $TAG"
