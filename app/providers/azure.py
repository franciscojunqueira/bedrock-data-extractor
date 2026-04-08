"""Provider Azure — cascata de modelos OpenAI via Azure AI Foundry.

Introduzido na Fase 3 da migração AWS → Azure. Substitui o Bedrock pela
cascata OpenAI (``gpt-4-1`` → ``gpt-5`` → ``gpt-5-mini``) rodando no endpoint
Foundry autenticado via Managed Identity (``DefaultAzureCredential``).

Decisão D1 (Fase 1.5): Claude não está disponível em assinaturas MSDN/DevTest
("only Enterprise and MCA-E subscriptions are eligible for Claude"), por isso
usamos o SDK ``openai`` apontado para o endpoint Foundry em vez do SDK
``anthropic``. Esse padrão foi validado ao vivo no benchmark da Fase 1.5.

Provider híbrido transitório: ``extract_text`` ainda delega ao ``AwsProvider``
(Textract/pypdf/fallback). A troca do OCR por Document Intelligence acontece
na Fase 4.
"""

from __future__ import annotations

import os
import time
from typing import Any, Optional

from app.providers.base import ExtractionResult, ExtractorProvider


# Modelos padrão alinhados com a Fase 1.5 (cascata validada no benchmark).
DEFAULT_FOUNDRY_MODELS = ["gpt-4-1", "gpt-5", "gpt-5-mini"]

# API version testada no benchmark da Fase 1.5 contra o endpoint Foundry.
FOUNDRY_API_VERSION = "2024-10-21"


def _get_foundry_models() -> list[str]:
    """Lê ``FOUNDRY_MODELS`` (csv) do ambiente ou usa os defaults."""
    env_models = os.getenv("FOUNDRY_MODELS", "")
    if env_models.strip():
        return [m.strip() for m in env_models.split(",") if m.strip()]
    return list(DEFAULT_FOUNDRY_MODELS)


def _get_foundry_endpoint() -> str:
    """Resolve o endpoint Foundry a partir das env vars disponíveis.

    Prioridade:
        1. ``AZURE_FOUNDRY_ENDPOINT`` (literal)
        2. ``AZURE_FOUNDRY_RESOURCE`` → constrói URL padrão
        3. ``ANTHROPIC_FOUNDRY_RESOURCE`` (compat com scripts antigos)
    """
    explicit = os.getenv("AZURE_FOUNDRY_ENDPOINT", "").strip()
    if explicit:
        return explicit.rstrip("/") + "/"

    resource = (
        os.getenv("AZURE_FOUNDRY_RESOURCE", "").strip()
        or os.getenv("ANTHROPIC_FOUNDRY_RESOURCE", "").strip()
    )
    if not resource:
        raise RuntimeError(
            "Endpoint Foundry não configurado. Defina AZURE_FOUNDRY_ENDPOINT "
            "ou AZURE_FOUNDRY_RESOURCE no ambiente (.env.azure.dev)."
        )
    return f"https://{resource}.cognitiveservices.azure.com/"


class AzureProvider(ExtractorProvider):
    """Provider Azure — LLM via Foundry OpenAI; OCR ainda delegado ao AWS."""

    def __init__(self) -> None:
        # Imports locais: só custam quando o provider Azure é efetivamente
        # selecionado (PROVIDER=azure), e falham cedo se houver problema.
        from azure.identity import DefaultAzureCredential, get_bearer_token_provider
        from openai import AzureOpenAI

        from app.bedrock_client import EXTRACTION_PROMPT_TEMPLATE, _extract_json
        from app.providers.aws import AwsProvider

        # Reutilização intencional: o prompt e o parser de JSON são
        # compartilhados com o provider AWS para garantir paridade de saída.
        self._prompt_template = EXTRACTION_PROMPT_TEMPLATE
        self._extract_json = _extract_json

        # Provider híbrido transitório: OCR delega ao AWS até a Fase 4.
        self._aws = AwsProvider()

        credential = DefaultAzureCredential()
        token_provider = get_bearer_token_provider(
            credential, "https://cognitiveservices.azure.com/.default"
        )

        endpoint = _get_foundry_endpoint()
        self._endpoint = endpoint
        self._client = AzureOpenAI(
            azure_endpoint=endpoint,
            azure_ad_token_provider=token_provider,
            api_version=FOUNDRY_API_VERSION,
        )

        self._models: list[str] = _get_foundry_models()

    # ------------------------------------------------------------------
    # Interface ExtractorProvider
    # ------------------------------------------------------------------

    def extract_text(self, pdf_bytes: bytes) -> ExtractionResult:
        """Delega ao AwsProvider (provider híbrido transitório — Fase 4)."""
        return self._aws.extract_text(pdf_bytes)

    def extract_structured_data(self, text: str) -> dict:
        """Extrai JSON estruturado via cascata OpenAI no endpoint Foundry.

        Porta de ``app.bedrock_client.call_bedrock_llm`` com:
            - Loop de cascata sobre ``FOUNDRY_MODELS``
            - Até 3 tentativas por modelo com exponential backoff em rate
              limits (``RateLimitError`` / HTTP 429)
            - Quirks do GPT-5: usa ``max_completion_tokens`` em vez de
              ``max_tokens`` e omite ``temperature`` (apenas o default 1.0 é
              aceito em alguns endpoints).
        """
        # Imports locais para evitar custo em importação de módulo e manter
        # a classe de exceção consistente com a versão instalada do SDK.
        from openai import APIStatusError, RateLimitError

        prompt = self._prompt_template.replace("{DOCUMENT_TEXT}", text)

        print(f"📋 Modelos Foundry configurados: {self._models}")

        last_error: Optional[BaseException] = None
        max_retries_per_model = 3

        for model_id in self._models:
            for attempt in range(max_retries_per_model):
                try:
                    print(
                        f"⏳ Tentando modelo Foundry: {model_id} "
                        f"(tentativa {attempt + 1}/{max_retries_per_model})..."
                    )

                    kwargs: dict[str, Any] = {
                        "model": model_id,
                        "messages": [
                            {
                                "role": "user",
                                "content": prompt,
                            }
                        ],
                    }
                    # Quirks por família de modelo (descoberta do benchmark
                    # Fase 1.5).
                    if model_id.lower().startswith("gpt-5"):
                        kwargs["max_completion_tokens"] = 4096
                        # GPT-5 rejeita temperature custom em alguns endpoints;
                        # aceita apenas o default (1.0). Omitimos.
                    else:
                        kwargs["max_tokens"] = 4096
                        kwargs["temperature"] = 0.1

                    response = self._client.chat.completions.create(**kwargs)

                    text_content = response.choices[0].message.content or ""
                    extracted_json = self._extract_json(text_content)
                    print(f"✓ Sucesso com {model_id}")
                    return extracted_json

                except RateLimitError as e:
                    last_error = e
                    wait_time = 2 ** (attempt + 1)  # 2s, 4s, 8s
                    print(
                        f"✗ Rate limit em {model_id}: {str(e)[:150]}"
                    )
                    print(f"⏳ Aguardando {wait_time}s antes de retentar...")
                    time.sleep(wait_time)
                    continue

                except APIStatusError as e:
                    last_error = e
                    status = getattr(e, "status_code", None)
                    error_msg = str(e)
                    print(
                        f"✗ Falha HTTP {status} em {model_id}: {error_msg[:150]}"
                    )

                    # 429 com erro de status (caso o SDK não levante
                    # RateLimitError): tratamos como throttling.
                    if status == 429:
                        wait_time = 2 ** (attempt + 1)
                        print(
                            f"⏳ Rate limited (status). Aguardando {wait_time}s..."
                        )
                        time.sleep(wait_time)
                        continue

                    # 4xx não-retryable (404 modelo inexistente, 403 sem
                    # permissão, 400 payload inválido): pula para o próximo
                    # modelo da cascata.
                    break

                except Exception as e:  # noqa: BLE001 — logamos e seguimos
                    last_error = e
                    error_msg = str(e)
                    print(f"✗ Falha com {model_id}: {error_msg[:150]}")
                    # Outros erros (JSON parse, rede inesperada): pula modelo.
                    break

        raise Exception(
            f"Todos os modelos falharam. Último erro: {str(last_error)}"
        )
