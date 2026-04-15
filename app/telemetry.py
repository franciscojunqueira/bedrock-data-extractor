"""Telemetria OpenTelemetry → Azure Application Insights (Fase 8).

Módulo opt-in: se ``APPLICATIONINSIGHTS_CONNECTION_STRING`` não estiver
definida, ``configure_telemetry()`` vira no-op e loga um aviso — o pipeline
continua funcionando normalmente sem emitir telemetria. Isso garante que o
app rode tanto em dev local sem credenciais quanto em produção Azure sem
mudanças de código.

Quando a connection string está presente, chamamos
``configure_azure_monitor`` (do pacote ``azure-monitor-opentelemetry``) que
configura exporters de traces, métricas e logs apontando para o endpoint do
Application Insights, além de ativar auto-instrumentação de FastAPI e
``requests`` via a cadeia ``opentelemetry-instrumentation-*``.

Além da auto-instrumentação, expomos símbolos reutilizáveis:
    - ``tracer``: para criar spans manuais em código de domínio
    - ``extraction_duration``: histograma de latência ponta a ponta
    - ``llm_tokens_in`` / ``llm_tokens_out``: histogramas de consumo de tokens
    - ``ocr_fallback_used``: counter de quando o pipeline cai em fallback OCR

Usado primariamente por ``AzureProvider`` — o ``AwsProvider`` legado não é
instrumentado porque será removido na Fase 11.
"""

from __future__ import annotations

import logging
import os

from opentelemetry import metrics, trace

logger = logging.getLogger(__name__)

_SERVICE_NAME_DEFAULT = "pdf-health-data-extractor"

# Flag para detecção de chamada dupla — configurar o Azure Monitor duas
# vezes na mesma process leva a warnings e instrumentação redundante.
_configured = False


def configure_telemetry(service_name: str = _SERVICE_NAME_DEFAULT) -> None:
    """Inicializa OpenTelemetry + Azure Monitor se houver connection string.

    Deve ser chamado **uma única vez** no startup da aplicação, antes de
    qualquer uso do ``tracer`` ou dos contadores/histogramas expostos neste
    módulo. Se chamado sem ``APPLICATIONINSIGHTS_CONNECTION_STRING`` definido,
    apenas loga um warning e retorna — o ``tracer`` e os instrumentos
    continuam sendo objetos no-op do OpenTelemetry SDK default.

    Args:
        service_name: nome lógico do serviço reportado como ``service.name``
            no Application Insights. Default: ``bedrock-data-extractor``.
    """
    global _configured
    if _configured:
        logger.debug("configure_telemetry chamado novamente — ignorando")
        return

    conn_str = os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "").strip()
    if not conn_str:
        print(
            "⚠ Telemetria desabilitada "
            "(APPLICATIONINSIGHTS_CONNECTION_STRING não definida)"
        )
        _configured = True  # marca pra não repetir o warning
        return

    # Import local: o SDK do Azure Monitor puxa uma cadeia pesada de
    # opentelemetry-instrumentation-*. Só carregamos quando realmente vamos
    # ativar a telemetria.
    from azure.monitor.opentelemetry import configure_azure_monitor

    environment = os.getenv("ENVIRONMENT", "dev")
    app_version = os.getenv("APP_VERSION", "unknown")

    # `resource_attributes` é repassado ao Resource do OTel SDK, preenchendo
    # os atributos padrão que aparecem em cada traço/métrica no portal.
    resource_attributes = {
        "service.name": service_name,
        "service.namespace": "orizon",
        "service.version": app_version,
        "deployment.environment": environment,
    }

    # Filtrar probes do Kubernetes da telemetria — geram ~480 traces/hora
    # de ruido sem valor diagnostico. Mantemos apenas requests reais.
    EXCLUDED_PATHS = {"/livez", "/readyz", "/health"}

    def _exclude_probes(envelope):
        """Callback de filtragem pre-export. Retorna False para descartar."""
        try:
            data = envelope.data
            if hasattr(data, "base_data"):
                url = getattr(data.base_data, "url", "") or ""
                name = getattr(data.base_data, "name", "") or ""
                for path in EXCLUDED_PATHS:
                    if path in url or path in name:
                        return False
        except Exception:  # noqa: BLE001
            pass
        return True

    configure_azure_monitor(
        connection_string=conn_str,
        resource_attributes=resource_attributes,
    )

    # Registrar filtro nos exporters — descarta probes K8s antes do export.
    # Usa add_telemetry_processor do Azure Monitor exporter.
    try:
        from opentelemetry.sdk.trace import ReadableSpan
        from opentelemetry.sdk.trace.export import SpanExportResult

        _orig_provider = trace.get_tracer_provider()
        # Walk the processor chain to find Azure Monitor exporters
        processors = []
        if hasattr(_orig_provider, "_active_span_processor"):
            asp = _orig_provider._active_span_processor
            processors = getattr(asp, "_span_processors", [])

        for proc in processors:
            exporter = getattr(proc, "span_exporter", None)
            if exporter and hasattr(exporter, "add_telemetry_processor"):
                exporter.add_telemetry_processor(_exclude_probes)
                print(f"  filtro de probes registrado em {type(exporter).__name__}")
    except Exception as _filt_err:  # noqa: BLE001
        print(f"  aviso: filtro de probes nao registrado ({_filt_err})")

    print(
        f"✓ Telemetria ativa → Application Insights "
        f"(service={service_name}, env={environment}, version={app_version})"
    )
    _configured = True


# ---------------------------------------------------------------------------
# Instrumentos exportados (tracer + métricas customizadas)
# ---------------------------------------------------------------------------
#
# Criamos esses objetos no nível de módulo para que outros módulos possam
# importá-los diretamente (``from app.telemetry import tracer``). Antes de
# ``configure_telemetry()`` rodar, eles são no-ops do SDK default do OTel
# — gravar neles não quebra nada, só não sai no wire.

tracer = trace.get_tracer(_SERVICE_NAME_DEFAULT)
meter = metrics.get_meter(_SERVICE_NAME_DEFAULT)

extraction_duration = meter.create_histogram(
    name="extraction.duration",
    unit="ms",
    description="Tempo total de extração ponta a ponta por provider/operação/método",
)

llm_tokens_in = meter.create_histogram(
    name="llm.tokens_in",
    unit="tokens",
    description="Tokens de input consumidos por chamada de LLM (por modelo)",
)

llm_tokens_out = meter.create_histogram(
    name="llm.tokens_out",
    unit="tokens",
    description="Tokens de output gerados por chamada de LLM (por modelo)",
)

ocr_fallback_used = meter.create_counter(
    name="ocr.fallback_used",
    description=(
        "Contagem de execuções em que o OCR principal (Document Intelligence) "
        "falhou e o pipeline caiu em um método de fallback (pypdf ou Vision Read)"
    ),
)

classification_duration = meter.create_histogram(
    name="classification.duration",
    unit="ms",
    description="Tempo de classificação de documento (keyword ou LLM)",
)

classification_method_counter = meter.create_counter(
    name="classification.method",
    description="Contagem de classificações por método (keyword, llm, single_schema, default)",
)

classification_confidence = meter.create_histogram(
    name="classification.confidence",
    unit="1",
    description="Distribuição de confidence das classificações (0.0-1.0)",
)

ta4h_skipped_counter = meter.create_counter(
    name="ta4h.skipped",
    description=(
        "Contagem de extracoes em que o Text Analytics for Health foi pulado "
        "por gate (is_health=false no schema, ou schema desconhecido)."
    ),
)

# ---------------------------------------------------------------------------
# Instrumentos do LLM Router (Fase 3 — tier-aware)
# ---------------------------------------------------------------------------
#
# Separam standard (Foundry) de premium (Anthropic Opus) para permitir
# FinOps por tier. Cada chamada ao cost_tracker.record_call emite nos
# 4 counters abaixo, com tags tier/model/task.

llm_calls_counter = meter.create_counter(
    name="llm.calls",
    description="Chamadas LLM por tier/provider/model/task (sucesso ou erro)",
)

llm_input_tokens_counter = meter.create_counter(
    name="llm.input_tokens",
    unit="tokens",
    description="Tokens de input consumidos (por tier, provider, model)",
)

llm_output_tokens_counter = meter.create_counter(
    name="llm.output_tokens",
    unit="tokens",
    description="Tokens de output gerados (por tier, provider, model)",
)

llm_images_counter = meter.create_counter(
    name="llm.images",
    unit="images",
    description="Imagens processadas em chamadas multimodais (tier=premium)",
)

llm_cost_usd_counter = meter.create_counter(
    name="llm.cost_usd",
    unit="usd",
    description=(
        "Custo estimado em USD por chamada (por tier, model, task). "
        "Base para o painel FinOps 'Spend por Tier'."
    ),
)


__all__ = [
    "configure_telemetry",
    "tracer",
    "extraction_duration",
    "llm_tokens_in",
    "llm_tokens_out",
    "ocr_fallback_used",
    "classification_duration",
    "classification_method_counter",
    "classification_confidence",
    "ta4h_skipped_counter",
    "llm_calls_counter",
    "llm_input_tokens_counter",
    "llm_output_tokens_counter",
    "llm_images_counter",
    "llm_cost_usd_counter",
]
