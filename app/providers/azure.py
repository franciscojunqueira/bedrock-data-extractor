"""Provider Azure — cascata de modelos LLM via Azure AI Foundry.

Introduzido na Fase 3 da migração AWS → Azure. Substitui o Bedrock pela
cascata ``mistral-large-3`` → ``gpt-4-1`` → ``mistral-medium-2505`` rodando
no endpoint Foundry em **Brazil South** (LGPD — residência de dados).

O Mistral Large 3 é o modelo principal da solução, com melhor qualidade
na extração de guias TISS. GPT-4.1 e Mistral Medium servem como fallback.

Autenticação via Managed Identity (``DefaultAzureCredential``) ou API key.

Fase 4: ``extract_text`` agora usa **Document Intelligence** (``prebuilt-layout``)
como OCR principal, com ``pypdf`` como fallback leve para PDFs nativos bem
formados. A delegação híbrida ao ``AwsProvider`` foi removida — com
``PROVIDER=azure`` o pipeline não depende mais de credenciais AWS.

Fase 5: ``extract_text`` ganha um terceiro nível de fallback — **Azure AI
Vision Read** — que renderiza cada página do PDF como PNG 300 DPI (via
PyMuPDF) e chama o serviço de OCR. Só é acionado se DI e pypdf falharem ou
produzirem texto insuficiente. Feature flag ``USE_VISION_OCR`` (default
``true``) permite desativar.

Fase 6: após obter o texto, se a flag ``USE_HEALTH_ANALYTICS=true`` (default
``false``, paridade com o legado ``USE_COMPREHEND_MEDICAL``), o texto é
enviado ao **Azure AI Language — Text Analytics for Health** para enriquecer
o resultado com entidades médicas (medicamentos, diagnósticos, exames).
A resposta usa as mesmas chaves do Comprehend Medical para manter
compatibilidade com ``_build_medical_context()`` em ``app/main.py``.
"""

from __future__ import annotations

import os
import time
from typing import Any, Optional

from app.providers.base import ExtractionResult, ExtractorProvider
from app.telemetry import (
    extraction_duration,
    llm_tokens_in,
    llm_tokens_out,
    ocr_fallback_used,
    ta4h_skipped_counter,
    tracer,
)


# Modelos padrão alinhados com o benchmark (2026-04-10).
DEFAULT_FOUNDRY_MODELS = ["mistral-large-3", "gpt-4-1", "mistral-medium-2505"]

# API version testada no benchmark da Fase 1.5 contra o endpoint Foundry.
FOUNDRY_API_VERSION = "2024-10-21"

# Configuração per-model: temperatura ótima descoberta no benchmark.
DEFAULT_MODEL_CONFIG: dict[str, dict] = {
    "mistral-large-3":     {"temperature": 0.1},
    "gpt-4-1":             {"temperature": 0.0},
    "mistral-medium-2505": {"temperature": 0.1},
}


def _get_foundry_models() -> list[str]:
    """Lê ``FOUNDRY_MODELS`` (csv) do ambiente ou usa os defaults."""
    env_models = os.getenv("FOUNDRY_MODELS", "")
    if env_models.strip():
        return [m.strip() for m in env_models.split(",") if m.strip()]
    return list(DEFAULT_FOUNDRY_MODELS)


def _get_model_config(model_id: str) -> dict:
    """Retorna config per-model (temperatura, etc.).

    Prioridade:
        1. ``FOUNDRY_MODEL_CONFIG`` env var (formato: ``model:key=val,model:key=val``)
        2. ``DEFAULT_MODEL_CONFIG`` hardcoded (benchmark-validated)

    Exemplo de env var::

        FOUNDRY_MODEL_CONFIG=mistral-large-3:temperature=0.1,gpt-4-1:temperature=0.0
    """
    # 1. Env var override
    env_cfg = os.getenv("FOUNDRY_MODEL_CONFIG", "").strip()
    if env_cfg:
        for entry in env_cfg.split(","):
            entry = entry.strip()
            if ":" not in entry:
                continue
            name, _, params = entry.partition(":")
            if name.strip().lower() == model_id.lower():
                config: dict = {}
                for kv in params.split(";"):
                    if "=" in kv:
                        k, v = kv.split("=", 1)
                        config[k.strip()] = float(v.strip()) if v.strip().replace(".", "").isdigit() else v.strip()
                return config

    # 2. Defaults do benchmark
    return dict(DEFAULT_MODEL_CONFIG.get(model_id, DEFAULT_MODEL_CONFIG.get(model_id.lower(), {})))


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
    """Provider Azure — OCR via Document Intelligence + LLM via Foundry OpenAI."""

    def __init__(self) -> None:
        # Imports locais: só custam quando o provider Azure é efetivamente
        # selecionado (PROVIDER=azure), e falham cedo se houver problema.
        from openai import AzureOpenAI

        from app.azure.auth import get_openai_auth
        from app.extraction import build_prompt, extract_json

        self._build_prompt = build_prompt
        self._extract_json = extract_json

        endpoint = _get_foundry_endpoint()
        self._endpoint = endpoint
        self._client = AzureOpenAI(
            azure_endpoint=endpoint,
            **get_openai_auth(),
            api_version=FOUNDRY_API_VERSION,
        )

        self._models: list[str] = _get_foundry_models()

    # ------------------------------------------------------------------
    # Public accessors (used by app.classifier for LLM reuse)
    # ------------------------------------------------------------------

    @property
    def llm_client(self):
        """AzureOpenAI client — reutilizado pelo classificador."""
        return self._client

    @property
    def models(self) -> list[str]:
        """Lista de model IDs configurados na cascata Foundry."""
        return list(self._models)

    # ------------------------------------------------------------------
    # Interface ExtractorProvider
    # ------------------------------------------------------------------

    @staticmethod
    def _is_pdf(data: bytes) -> bool:
        return data[:5] == b'%PDF-'

    def extract_text(
        self,
        pdf_bytes: bytes,
        schema_name: Optional[str] = None,
    ) -> ExtractionResult:
        """Cascata OCR Azure-only: Document Intelligence → pypdf → Vision Read.

        - **Tentativa 1 — Document Intelligence** (``prebuilt-layout`` com
          output markdown): é o OCR principal. Cobre PDFs nativos e
          escaneados, imagens, formulários e tabelas. Suporta até 500 MB
          nativamente — por isso não há mais heurística de ``pdf_size_mb > 5``
          para desviar para um ramo async (como existia no Textract).
        - **Tentativa 2 — pypdf** (local, síncrono): fallback leve para PDFs
          nativos bem formados quando DI estiver desativado ou falhar. Rápido
          e sem chamada de rede.
        - **Tentativa 3 — Vision Read** (Fase 5): último recurso. Renderiza
          cada página do PDF como PNG 300 DPI via PyMuPDF e envia para o
          Azure AI Vision Read (``ImageAnalysisClient``). Cobre o caso raro
          de PDFs escaneados onde DI falhou **e** o PDF não tem texto
          embutido para o pypdf ler.

        Limiares:
            - DI e pypdf: exigem ``len(text) > 50`` (paridade com o pipeline
              AWS original — ``app/main.py`` legado e ``AwsProvider``).
            - Vision Read: aceita ``len(text) > 10`` por ser o último recurso
              — qualquer texto OCR é melhor que falhar completamente.

        Feature flags:
            - ``USE_DOC_INTELLIGENCE=false``: pula direto para pypdf. Útil
              para dev offline ou debugging local sem consumir quota do DI.
            - ``USE_VISION_OCR=false``: desativa o fallback Vision Read —
              nesse caso, se DI e pypdf falharem, propagamos a exceção.
        """
        import io

        from opentelemetry.trace import Status, StatusCode
        from pypdf import PdfReader

        use_di = os.getenv("USE_DOC_INTELLIGENCE", "true").lower() == "true"
        use_vision = os.getenv("USE_VISION_OCR", "true").lower() == "true"

        extracted_text: Optional[str] = None
        method: Optional[str] = None

        # Span raiz da extração de texto — envolve toda a cascata OCR.
        # Em caso de erro final propagamos depois de marcar o span.
        span_cm = tracer.start_as_current_span("azure.extract_text")
        span = span_cm.__enter__()
        start_ts = time.perf_counter()
        try:
            pdf_size_mb = round(len(pdf_bytes) / (1024 * 1024), 2)
            span.set_attribute("provider", "azure")
            span.set_attribute("pdf.size_mb", pdf_size_mb)
            span.set_attribute("pdf.size_bytes", len(pdf_bytes))

            # Tentativa 1 — Document Intelligence (prebuilt-layout, markdown)
            if use_di:
                try:
                    from app.azure.doc_intelligence import extract_with_doc_intelligence

                    text = extract_with_doc_intelligence(pdf_bytes)
                    if text and len(text.strip()) > 50:
                        print(
                            f"✓ Texto extraído com Document Intelligence: "
                            f"{len(text)} caracteres"
                        )
                        extracted_text = text.strip()
                        method = "doc_intelligence_layout"
                    else:
                        print("⚠ Document Intelligence retornou texto vazio/curto, tentando pypdf")
                except Exception as e:
                    print(
                        f"⚠ Document Intelligence falhou: {str(e)[:150]}... "
                        "tentando pypdf"
                    )

            # Tentativa 2 — pypdf (fallback leve, PDF-only)
            if extracted_text is None and self._is_pdf(pdf_bytes):
                try:
                    reader = PdfReader(io.BytesIO(pdf_bytes))
                    text = ""
                    for page in reader.pages:
                        text += page.extract_text() + "\n"
                    if len(text.strip()) > 50:
                        print(f"✓ Texto extraído com pypdf: {len(text)} caracteres")
                        extracted_text = text.strip()
                        method = "pypdf"
                    else:
                        print("⚠ pypdf extraiu pouco texto")
                except Exception as e:
                    print(f"⚠ pypdf falhou: {str(e)[:150]}")

            # Tentativa 3 — Vision Read (Fase 5)
            if extracted_text is None and use_vision:
                try:
                    from app.azure.vision_ocr import extract_with_vision_read

                    text = extract_with_vision_read(pdf_bytes)
                    if text and len(text.strip()) > 10:
                        print(
                            f"✓ Texto extraído com Vision Read: {len(text)} caracteres"
                        )
                        extracted_text = text.strip()
                        method = "vision_read"
                    else:
                        print("⚠ Vision Read retornou texto vazio/curto")
                except Exception as e:
                    print(f"⚠ Vision Read falhou: {str(e)[:150]}")

            if extracted_text is None or method is None:
                # ValueError para sinalizar erro de INPUT (PDF sem texto
                # extraivel) em vez de Exception generica que vira 500. Os
                # handlers HTTP em app/main.py mapeiam ValueError -> 400.
                raise ValueError(
                    "Nao foi possivel extrair texto do documento "
                    "(OCR esgotou Document Intelligence, pypdf e Vision Read)"
                )

            # Anota o span com o resultado e emite métricas.
            span.set_attribute("ocr.method", method)
            span.set_attribute("text.length", len(extracted_text))
            if method != "doc_intelligence_layout":
                # OCR principal não foi suficiente — caiu em fallback.
                ocr_fallback_used.add(1, {"method": method})
                span.set_attribute("ocr.fallback", True)
            else:
                span.set_attribute("ocr.fallback", False)

            # Fase 6 — Enriquecimento opcional com Text Analytics for Health.
            # Flag default: false (paridade com USE_COMPREHEND_MEDICAL legado).
            # Gate de custo: se schema_name resolve para um schema com
            # is_health=False, pulamos TA4H (documentos administrativos nao
            # precisam de inferencia medica). Quando schema_name eh None ou
            # "auto" (schema ainda nao resolvido no pipeline), mantemos o
            # comportamento legado controlado apenas por USE_HEALTH_ANALYTICS.
            medical_entities: dict = {}
            env_enabled = os.getenv("USE_HEALTH_ANALYTICS", "false").lower() == "true"
            schema_allows_ta4h = True
            gate_reason = ""
            if schema_name and schema_name != "auto":
                try:
                    from app.schema_store import get_schema

                    resolved = get_schema(schema_name)
                    if resolved is not None and not resolved.is_health:
                        schema_allows_ta4h = False
                        gate_reason = "not_health"
                except Exception as e:  # noqa: BLE001 — gate nao deve quebrar extracao
                    print(f"⚠ gate is_health falhou (preservando comportamento default): {str(e)[:150]}")

            if env_enabled and schema_allows_ta4h:
                print("📋 USE_HEALTH_ANALYTICS=true → chamando Text Analytics for Health...")
                try:
                    from app.azure.health_analytics import analyze_health_entities

                    medical_entities = analyze_health_entities(
                        extracted_text, language="pt"
                    )
                except Exception as e:  # noqa: BLE001 — enhancer é opcional
                    print(f"⚠ TA4H falhou (resultado OCR preservado): {str(e)[:150]}")
                    medical_entities = {}
            elif env_enabled and not schema_allows_ta4h:
                ta4h_skipped_counter.add(1, {"reason": gate_reason or "not_health"})
                span.set_attribute("ta4h.skipped", True)
                span.set_attribute("ta4h.skip_reason", gate_reason or "not_health")

            elapsed_ms = (time.perf_counter() - start_ts) * 1000.0
            extraction_duration.record(
                elapsed_ms,
                {
                    "provider": "azure",
                    "operation": "extract_text",
                    "method": method,
                },
            )
            span.set_attribute("duration_ms", round(elapsed_ms, 2))

            return ExtractionResult(
                text=extracted_text,
                method=method,
                medical_entities=medical_entities,
            )
        except BaseException as exc:
            span.set_status(Status(StatusCode.ERROR, str(exc)[:200]))
            span.record_exception(exc)
            raise
        finally:
            span_cm.__exit__(None, None, None)

    def extract_structured_data(self, text: str, schema_name: str = "tiss-medico") -> dict:
        """Extrai JSON estruturado via cascata OpenAI no endpoint Foundry.

        Args:
            text: Texto OCR + contexto medico.
            schema_name: Nome do schema no Redis (default: ``tiss-medico``).
        """
        from openai import APIStatusError, RateLimitError
        from opentelemetry.trace import Status, StatusCode
        from app.schema_store import get_schema

        schema = get_schema(schema_name)
        if schema is None:
            raise ValueError(f"Schema '{schema_name}' nao encontrado no Redis.")

        prompt = self._build_prompt(schema.prompt_template, text, schema.json_schema)

        print(f"📋 Modelos Foundry configurados: {self._models}")

        last_error: Optional[BaseException] = None
        max_retries_per_model = 3

        # Span raiz da extração estruturada. Emitimos métricas só uma vez
        # (no caminho de sucesso) pra evitar inflar o histograma com as
        # tentativas que cascateiam.
        with tracer.start_as_current_span("azure.extract_structured_data") as span:
            span.set_attribute("provider", "azure")
            span.set_attribute("text.length", len(text))
            span.set_attribute("models.configured", ",".join(self._models))
            start_ts = time.perf_counter()

            for model_id in self._models:
                for attempt in range(max_retries_per_model):
                    try:
                        print(
                            f"⏳ Tentando modelo Foundry: {model_id} "
                            f"(tentativa {attempt + 1}/{max_retries_per_model})..."
                        )

                        messages: list[dict[str, str]] = []
                        system_prompt = os.getenv("FOUNDRY_SYSTEM_PROMPT", "").strip()
                        if system_prompt:
                            messages.append({"role": "system", "content": system_prompt})
                        messages.append({"role": "user", "content": prompt})

                        kwargs: dict[str, Any] = {
                            "model": model_id,
                            "messages": messages,
                        }

                        # JSON mode: garante saída JSON válida (sem fences markdown)
                        if os.getenv("FOUNDRY_JSON_MODE", "").lower() == "true":
                            kwargs["response_format"] = {"type": "json_object"}

                        # Quirks por família de modelo + config per-model
                        model_lower = model_id.lower()
                        model_cfg = _get_model_config(model_id)

                        if model_lower.startswith("gpt-5"):
                            kwargs["max_completion_tokens"] = 4096
                            # GPT-5 rejeita temperature custom em alguns endpoints
                        else:
                            kwargs["max_tokens"] = 4096
                            if "temperature" in model_cfg:
                                kwargs["temperature"] = model_cfg["temperature"]

                        # Span filho por tentativa de invocação do LLM.
                        with tracer.start_as_current_span(
                            "azure.llm.invoke"
                        ) as llm_span:
                            llm_span.set_attribute("model", model_id)
                            llm_span.set_attribute("attempt", attempt + 1)
                            llm_span.set_attribute(
                                "llm.max_tokens",
                                kwargs.get(
                                    "max_completion_tokens",
                                    kwargs.get("max_tokens", 0),
                                ),
                            )

                            response = self._client.chat.completions.create(**kwargs)

                            text_content = response.choices[0].message.content or ""
                            extracted_json = self._extract_json(text_content)

                            # Registra tokens por chamada bem-sucedida.
                            usage = getattr(response, "usage", None)
                            if usage is not None:
                                prompt_tok = getattr(usage, "prompt_tokens", 0) or 0
                                comp_tok = (
                                    getattr(usage, "completion_tokens", 0) or 0
                                )
                                llm_tokens_in.record(
                                    prompt_tok, {"model": model_id}
                                )
                                llm_tokens_out.record(
                                    comp_tok, {"model": model_id}
                                )
                                llm_span.set_attribute(
                                    "llm.tokens_in", prompt_tok
                                )
                                llm_span.set_attribute(
                                    "llm.tokens_out", comp_tok
                                )

                        print(f"✓ Sucesso com {model_id}")
                        span.set_attribute("llm.model_used", model_id)
                        elapsed_ms = (time.perf_counter() - start_ts) * 1000.0
                        span.set_attribute("duration_ms", round(elapsed_ms, 2))
                        extraction_duration.record(
                            elapsed_ms,
                            {
                                "provider": "azure",
                                "operation": "extract_structured_data",
                                "model": model_id,
                            },
                        )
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

            # Todos os modelos falharam — marca span e propaga.
            err_msg = f"Todos os modelos falharam. Último erro: {str(last_error)}"
            span.set_status(Status(StatusCode.ERROR, err_msg[:200]))
            if last_error is not None:
                span.record_exception(last_error)
            raise Exception(err_msg)
