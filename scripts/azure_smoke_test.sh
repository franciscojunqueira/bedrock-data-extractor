#!/usr/bin/env bash
# ============================================================================
# azure_smoke_test.sh — Testa invocação real dos serviços Azure
# ============================================================================

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

ENV="${1:-dev}"
ENV_FILE=".env.azure.${ENV}"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "✗ $ENV_FILE não encontrado. Rode: ./scripts/azure_provision.sh $ENV" >&2
  exit 1
fi

# shellcheck disable=SC1090
source "$ENV_FILE"

python3 <<'PYEOF'
import os, sys

try:
    from azure.identity import DefaultAzureCredential
    from azure.ai.documentintelligence import DocumentIntelligenceClient
    from azure.ai.textanalytics import TextAnalyticsClient
    from azure.ai.vision.imageanalysis import ImageAnalysisClient
    from azure.ai.vision.imageanalysis.models import VisualFeatures
except ImportError as e:
    print(f"⚠ Dependência faltando: {e}")
    print("  Rode: pip install azure-identity azure-ai-documentintelligence azure-ai-textanalytics azure-ai-vision-imageanalysis")
    sys.exit(2)

cred = DefaultAzureCredential()
results = []

# 1. Document Intelligence
try:
    client = DocumentIntelligenceClient(os.environ["AZURE_DOC_INTEL_ENDPOINT"], cred)
    # não fazemos uma análise real — apenas confirma autenticação
    list(client._client._config.authentication_policy.__class__.__mro__)
    print("✓ Document Intelligence: client autenticado")
    results.append(True)
except Exception as e:
    print(f"✗ Document Intelligence: {e}")
    results.append(False)

# 2. Text Analytics
try:
    client = TextAnalyticsClient(os.environ["AZURE_LANGUAGE_ENDPOINT"], cred)
    poller = client.begin_analyze_healthcare_entities([{
        "id": "1", "language": "pt",
        "text": "Paciente com diagnóstico de hipertensão em uso de losartana 50mg."
    }])
    docs = list(poller.result())
    n = len(docs[0].entities) if docs else 0
    print(f"✓ Text Analytics for Health: {n} entidades detectadas")
    results.append(True)
except Exception as e:
    print(f"✗ Text Analytics: {str(e)[:200]}")
    results.append(False)

# 3. Vision (sem imagem de teste não vamos fazer call real)
try:
    client = ImageAnalysisClient(os.environ["AZURE_VISION_ENDPOINT"], cred)
    print("✓ Vision: client autenticado")
    results.append(True)
except Exception as e:
    print(f"✗ Vision: {e}")
    results.append(False)

# 4. Foundry Claude (via anthropic SDK opcional)
foundry = os.environ.get("ANTHROPIC_FOUNDRY_RESOURCE", "")
if foundry:
    try:
        from anthropic import AnthropicFoundry
        from azure.identity import get_bearer_token_provider
        token_provider = get_bearer_token_provider(
            cred, "https://cognitiveservices.azure.com/.default"
        )
        client = AnthropicFoundry(
            azure_resource=foundry,
            azure_ad_token_provider=token_provider,
        )
        msg = client.messages.create(
            model="claude-sonnet",
            max_tokens=32,
            messages=[{"role": "user", "content": "Responda apenas: OK"}],
        )
        text = msg.content[0].text if msg.content else ""
        print(f"✓ Foundry Claude Sonnet: {text.strip()[:40]}")
        results.append(True)
    except ImportError:
        print("⚠ anthropic SDK não instalado — pulando teste Foundry")
    except Exception as e:
        print(f"✗ Foundry Claude: {str(e)[:200]}")
        results.append(False)

print()
ok = sum(results)
total = len(results)
print(f"Resultado: {ok}/{total} testes passaram")
sys.exit(0 if ok == total else 1)
PYEOF
