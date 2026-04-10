"""Autenticação Azure — API key ou Managed Identity.

Quando rodando fora do Azure (ex.: OpenShift on-prem), ``DefaultAzureCredential``
não encontra identidade gerenciada nem token CLI. Nesse caso, usamos API keys
diretamente. A env var ``AZURE_API_KEY`` serve como chave universal para todos
os serviços Cognitive Services do mesmo recurso multi-serviço, ou pode-se usar
chaves por serviço (``AZURE_DOC_INTEL_KEY``, ``AZURE_VISION_KEY``,
``AZURE_LANGUAGE_KEY``, ``AZURE_OPENAI_API_KEY``).

Prioridade por serviço:
    1. Chave específica do serviço (env var dedicada)
    2. ``AZURE_API_KEY`` (chave universal)
    3. ``DefaultAzureCredential`` (Managed Identity / Azure CLI)
"""

from __future__ import annotations

import os


def get_credential(service_key_env: str | None = None):
    """Retorna a credential adequada para o ambiente.

    Args:
        service_key_env: Nome da env var com API key específica do serviço
            (ex.: ``AZURE_DOC_INTEL_KEY``). Se definida e preenchida, retorna
            ``AzureKeyCredential(value)``.

    Returns:
        ``AzureKeyCredential`` se houver API key, ou ``DefaultAzureCredential``
        caso contrário.
    """
    # 1. Chave específica do serviço
    if service_key_env:
        key = os.getenv(service_key_env, "").strip()
        if key:
            from azure.core.credentials import AzureKeyCredential
            return AzureKeyCredential(key)

    # 2. Chave universal
    universal = os.getenv("AZURE_API_KEY", "").strip()
    if universal:
        from azure.core.credentials import AzureKeyCredential
        return AzureKeyCredential(universal)

    # 3. Managed Identity / Azure CLI
    from azure.identity import DefaultAzureCredential
    return DefaultAzureCredential()


def get_openai_auth() -> dict:
    """Retorna kwargs para ``AzureOpenAI(...)`` com API key ou token provider.

    Returns:
        dict com ``api_key`` ou ``azure_ad_token_provider`` (não ambos).
    """
    # 1. Chave específica do OpenAI
    key = os.getenv("AZURE_OPENAI_API_KEY", "").strip()
    if not key:
        key = os.getenv("AZURE_API_KEY", "").strip()

    if key:
        return {"api_key": key}

    # 2. Managed Identity via token provider
    from azure.identity import DefaultAzureCredential, get_bearer_token_provider
    credential = DefaultAzureCredential()
    token_provider = get_bearer_token_provider(
        credential, "https://cognitiveservices.azure.com/.default"
    )
    return {"azure_ad_token_provider": token_provider}
