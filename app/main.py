from fastapi import FastAPI, File, Form, UploadFile, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
import asyncio
import json
import traceback
import os
from typing import Optional
from dotenv import load_dotenv

load_dotenv()

from app.telemetry import configure_telemetry  # noqa: E402
configure_telemetry(service_name="document-extractor")

from app.providers import ExtractionResult, get_provider
from app.schema_store import (
    ExtractionSchema,
    ensure_seed,
    get_schema,
    list_schemas,
    save_schema,
    delete_schema,
    redis_healthy,
)
from app.auth import (
    get_current_user,
    require_web_auth,
    require_api_auth,
    handle_callback,
    handle_logout,
    warmup_oidc,
)
from app import feedback_store, jobs, stats, storage

ALLOWED_EXTENSIONS = ('.pdf', '.jpg', '.jpeg', '.png', '.tiff', '.tif', '.bmp')

app = FastAPI(title="Document Extractor API")

# Instrumentacao explicita do FastAPI para Application Insights.
# Deve rodar APOS configure_telemetry (exporter configurado) e APOS
# a criacao do app. excluded_urls filtra probes K8s na origem.
try:
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    FastAPIInstrumentor.instrument_app(
        app,
        excluded_urls="livez,readyz,health",
    )
    print("✓ FastAPIInstrumentor.instrument_app OK", flush=True)
except Exception as _inst_err:  # noqa: BLE001
    print(f"⚠ FastAPIInstrumentor falhou: {_inst_err}", flush=True)

app.mount("/static", StaticFiles(directory="app/static"), name="static")
templates = Jinja2Templates(directory="app/templates")


def _app_context() -> dict:
    """Contexto global injetado em todos os templates.

    Valores dinamicos:
    - namespace: via env NAMESPACE (Downward API → metadata.namespace)
    - app_version: via env APP_VERSION (Downward API ou build tag)
    - app_environment: inferido do namespace ou via env APP_ENVIRONMENT
    - tech_badges: lista dinamica baseada nas feature flags ativas
    - footer_stack: string do stack com modelos/providers ativos
    """
    namespace = os.getenv("NAMESPACE", "local-dev")
    app_version = os.getenv("APP_VERSION", "dev")
    app_env = os.getenv("APP_ENVIRONMENT", "")
    if not app_env:
        ns_lower = namespace.lower()
        if "prd" in ns_lower or "prod" in ns_lower:
            app_env = "production"
        elif "hml" in ns_lower or "stag" in ns_lower:
            app_env = "staging"
        elif "local" in ns_lower:
            app_env = "local"
        else:
            app_env = "development"

    # Tech badges: montadas com base em feature flags / env vars ativos
    tech_badges = []
    if os.getenv("AZURE_FOUNDRY_ENDPOINT") or os.getenv("AZURE_DOC_INTEL_ENDPOINT"):
        tech_badges.append("Azure AI")
    # Primeiro modelo LLM configurado
    models = [m.strip() for m in os.getenv("FOUNDRY_MODELS", "").split(",") if m.strip()]
    if models:
        primary = models[0]
        if "mistral" in primary.lower():
            tech_badges.append("Mistral")
        elif "gpt" in primary.lower():
            tech_badges.append("GPT")
        elif "claude" in primary.lower():
            tech_badges.append("Claude")
    if os.getenv("REDIS_URL"):
        tech_badges.append("Redis")

    # Footer stack: OCR + LLM primario + (TA4H se ativo)
    stack_parts = []
    if os.getenv("USE_DOC_INTELLIGENCE", "true").lower() == "true":
        stack_parts.append("DI")
    if models:
        # Formata nome legivel
        primary = models[0]
        pretty = {
            "mistral-large-3": "Mistral Large 3",
            "mistral-medium-2505": "Mistral Medium 2505",
            "gpt-4-1": "GPT-4.1",
            "gpt-5": "GPT-5",
            "gpt-5-mini": "GPT-5-mini",
        }.get(primary, primary)
        stack_parts.append(pretty)
    if os.getenv("USE_HEALTH_ANALYTICS", "false").lower() == "true":
        stack_parts.append("TA4H")
    footer_stack = " + ".join(stack_parts) if stack_parts else "document-extractor"

    # Extrai realm do OIDC_ISSUER (ex: https://sso/auth/realms/lab-arquitetura)
    oidc_issuer = os.getenv("OIDC_ISSUER", "")
    realm = ""
    if "/realms/" in oidc_issuer:
        realm = oidc_issuer.rsplit("/realms/", 1)[-1].strip("/")

    # Extrai cluster domain do APP_BASE_URL (ex: https://<route>.apps.ocpdh.orizon.local)
    # -> "ocpdh.orizon.local"
    app_base = os.getenv("APP_BASE_URL", "").rstrip("/")
    cluster_domain = ""
    if ".apps." in app_base:
        cluster_domain = app_base.split(".apps.", 1)[-1]

    # Models legiveis (para página Sobre)
    models_pretty = []
    for m in models:
        pretty = {
            "mistral-large-3": "Mistral Large 3",
            "mistral-medium-2505": "Mistral Medium 2505",
            "gpt-4-1": "GPT-4.1",
            "gpt-5": "GPT-5",
            "gpt-5-mini": "GPT-5-mini",
        }.get(m, m)
        models_pretty.append(pretty)

    return {
        "namespace": namespace,
        "app_version": app_version,
        "app_environment": app_env,
        "namespace_display": namespace.replace("-", " ").upper(),
        "tech_badges": tech_badges,
        "footer_stack": footer_stack,
        "oidc_realm": realm,
        "cluster_domain": cluster_domain or "on-prem",
        "models_pretty": models_pretty,
        "use_doc_intelligence": os.getenv("USE_DOC_INTELLIGENCE", "true").lower() == "true",
        "use_vision_ocr": os.getenv("USE_VISION_OCR", "true").lower() == "true",
        "use_health_analytics": os.getenv("USE_HEALTH_ANALYTICS", "false").lower() == "true",
    }


@app.on_event("startup")
async def startup():
    # Seed Redis in a thread so a slow ping doesn't delay the event loop.
    try:
        await asyncio.to_thread(ensure_seed)
    except Exception as e:
        print(f"AVISO: Redis indisponivel no startup — seed adiado: {e}")
    # Pre-fetch OIDC discovery + JWKS so the first authed request doesn't
    # pay for it. Runs in a thread: if SSO is slow, startup still completes
    # and lazy-load takes over on first request.
    try:
        await asyncio.to_thread(warmup_oidc)
    except Exception as e:
        print(f"AVISO: OIDC warmup falhou: {e}")
    # Inicializa o semaforo do worker async no mesmo event loop que o FastAPI
    # vai usar pra aceitar requests — necessario pra asyncio.Semaphore funcionar.
    try:
        jobs.init_semaphore()
    except Exception as e:
        print(f"AVISO: falha ao inicializar semaforo de jobs: {e}")
    # LGPD: limpa PDFs orfaos no bucket que possam ter sobrevivido a crashes
    # anteriores do worker. Garante que dados de saude nao permaneçam alem
    # do TTL configurado (PDF_OBJECT_TTL_SECONDS).
    try:
        deleted = await asyncio.to_thread(storage.cleanup_orphan_pdfs)
        if deleted:
            print(f"LGPD: {deleted} PDFs orfaos removidos do bucket no startup")
    except Exception as e:
        print(f"AVISO: limpeza de PDFs orfaos falhou: {e}")


# ============================================================================
# Helpers
# ============================================================================

def _safe_traceback() -> str:
    """Retorna traceback truncado sem conteudo de documentos (LGPD).

    Tracebacks podem conter texto de pacientes se uma exceção propagar
    strings do prompt LLM ou do texto OCR. Truncamos cada linha do
    traceback e limitamos o total para evitar vazamento de PHI em logs.
    """
    MAX_LINE_LEN = 200
    MAX_LINES = 20
    tb = _safe_traceback()
    lines = tb.splitlines()[:MAX_LINES]
    return "\n".join(line[:MAX_LINE_LEN] for line in lines)

def _build_medical_context(entities: dict) -> str:
    if not entities:
        return ""

    total_entities = sum(len(v) for v in entities.values())
    is_ta4h = bool(entities.get("anatomy") or entities.get("time_expressions"))
    provider_name = "Text Analytics for Health" if is_ta4h else "Comprehend Medical"
    print(f"  {provider_name} detectou {total_entities} entidades medicas")

    medical_context = "\n\n=== ENTIDADES MEDICAS DETECTADAS ==="
    for key, label in [
        ("medications", "Medicamentos"),
        ("diagnoses", "Diagnosticos"),
        ("procedures", "Procedimentos"),
        ("test_results", "Exames"),
        ("anatomy", "Estruturas anatomicas"),
        ("time_expressions", "Expressoes temporais"),
    ]:
        items = entities.get(key, [])
        if items:
            unique = list(set(items))[:20]
            medical_context += f"\n{label}: {', '.join(unique)}"
    return medical_context


# ============================================================================
# Auth routes
# ============================================================================

@app.get("/auth/callback")
async def auth_callback(request: Request):
    """Callback do Authorization Code flow (RHSSO redirect)."""
    return await handle_callback(request)


@app.get("/auth/logout")
async def auth_logout(request: Request):
    """Logout: limpa sessao + redirect para SSO logout."""
    return await handle_logout(request)


@app.get("/auth/me")
async def auth_me(request: Request):
    """Retorna o usuario atual (sessao web ou anonymous)."""
    user = get_current_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="Nao autenticado")
    return user


# ============================================================================
# Pages (protected by web auth)
# ============================================================================

@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    redirect = require_web_auth(request)
    if redirect is not None:
        return redirect
    user = get_current_user(request)
    return templates.TemplateResponse(
        "index.html",
        {"request": request, "user": user, **_app_context()},
    )


@app.get("/schemas", response_class=HTMLResponse)
async def schemas_page(request: Request):
    redirect = require_web_auth(request)
    if redirect is not None:
        return redirect
    user = get_current_user(request)
    return templates.TemplateResponse(
        "schemas.html",
        {"request": request, "user": user, **_app_context()},
    )


@app.get("/estatisticas", response_class=HTMLResponse, include_in_schema=False)
async def estatisticas_redirect():
    """Redirect legado — /estatisticas foi renomeado para /finops."""
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/finops", status_code=301)


@app.get("/finops", response_class=HTMLResponse)
async def finops_page(request: Request):
    redirect = require_web_auth(request)
    if redirect is not None:
        return redirect
    user = get_current_user(request)
    return templates.TemplateResponse(
        "finops.html",
        {"request": request, "user": user, **_app_context()},
    )


@app.get("/observability", response_class=HTMLResponse)
async def observability_page(request: Request):
    redirect = require_web_auth(request)
    if redirect is not None:
        return redirect
    user = get_current_user(request)
    return templates.TemplateResponse(
        "observability.html",
        {"request": request, "user": user, **_app_context()},
    )


@app.get("/classify", response_class=HTMLResponse)
async def classify_page(request: Request):
    """UI de triagem rapida (OCR + classificacao)."""
    redirect = require_web_auth(request)
    if redirect is not None:
        return redirect
    user = get_current_user(request)
    return templates.TemplateResponse(
        "classify.html",
        {"request": request, "user": user, **_app_context()},
    )


@app.get("/suggest", response_class=HTMLResponse)
async def suggest_page(request: Request):
    """UI do wizard de sugestao de schema (async)."""
    redirect = require_web_auth(request)
    if redirect is not None:
        return redirect
    user = get_current_user(request)
    return templates.TemplateResponse(
        "suggest.html",
        {"request": request, "user": user, **_app_context()},
    )


@app.get("/insights", response_class=HTMLResponse)
async def insights_page(request: Request):
    """UI de qualidade, keyword analysis e gaps."""
    redirect = require_web_auth(request)
    if redirect is not None:
        return redirect
    user = get_current_user(request)
    return templates.TemplateResponse(
        "insights.html",
        {"request": request, "user": user, **_app_context()},
    )


@app.get("/schema-train", response_class=HTMLResponse)
async def schema_train_page(request: Request):
    """UI de bootstrap de schema a partir de N imagens-exemplo (premium/Opus Vision)."""
    redirect = require_web_auth(request)
    if redirect is not None:
        return redirect
    user = get_current_user(request)
    return templates.TemplateResponse(
        "schema_train.html",
        {"request": request, "user": user, **_app_context()},
    )


@app.get("/schema-refine", response_class=HTMLResponse)
async def schema_refine_page(request: Request):
    """UI de refino de schema existente com novos exemplares (premium/Opus Vision)."""
    redirect = require_web_auth(request)
    if redirect is not None:
        return redirect
    user = get_current_user(request)
    return templates.TemplateResponse(
        "schema_refine.html",
        {"request": request, "user": user, **_app_context()},
    )


@app.get("/api/observability")
async def api_observability(
    request: Request,
    preset: str = "month",
    start: Optional[str] = None,
    end: Optional[str] = None,
    client: Optional[str] = None,
    schema: Optional[str] = None,
    status: Optional[str] = None,
):
    """Observability payload — latência, throughput, erros, config.

    Aceita os mesmos filtros de ``/api/stats``:
    - preset: today|last24h|7d|30d|month|prev_month|custom
    - start, end: ISO date (obrigatorios quando preset=custom)
    - client, schema, status: filtros opcionais
    """
    _ = _get_api_user(request)
    try:
        payload = await stats.build_observability_payload(
            preset=preset,
            start=start,
            end=end,
            client_filter=client,
            schema_filter=schema,
            status_filter=status,
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:  # noqa: BLE001
        print(f"ERRO build_observability_payload: {e}")
        print(f"TRACEBACK: {_safe_traceback()}")
        raise HTTPException(status_code=500, detail=f"Falha ao montar observability: {e}")
    return JSONResponse(content=payload)


@app.get("/api/stats")
async def api_stats(
    request: Request,
    preset: str = "30d",
    start: Optional[str] = None,
    end: Optional[str] = None,
    granularity: Optional[str] = None,
    client: Optional[str] = None,
    schema: Optional[str] = None,
    status: Optional[str] = None,
):
    """Dashboard payload consumido pelo frontend de /estatisticas.

    Query params aceitos:
    - preset: today|last24h|7d|30d|month|prev_month|custom (default 30d)
    - start, end: ISO date (obrigatorios quando preset=custom)
    - granularity: hour|day|week|month (default: auto pelo span)
    - client: filtra por azp (client_id)
    - schema: filtra por schema name
    - status: done|error
    """
    _ = _get_api_user(request)
    try:
        payload = await stats.build_dashboard_payload(
            preset=preset,
            start=start,
            end=end,
            granularity=granularity,
            client_filter=client,
            schema_filter=schema,
            status_filter=status,
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:  # noqa: BLE001
        print(f"ERRO build_dashboard_payload: {e}")
        print(f"TRACEBACK: {_safe_traceback()}")
        raise HTTPException(status_code=500, detail=f"Falha ao montar estatisticas: {e}")
    return JSONResponse(content=payload)


@app.get("/api/stats/export")
async def api_stats_export(request: Request, format: str = "json", month: Optional[str] = None):
    """Exporta o breakdown FinOps em CSV ou JSON para download."""
    _ = _get_api_user(request)
    try:
        bundle = await stats.generate_export(month=month, fmt=format)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Falha ao gerar export: {e}")
    return Response(
        content=bundle.content,
        media_type=bundle.mimetype,
        headers={"Content-Disposition": f'attachment; filename="{bundle.filename}"'},
    )


# ============================================================================
# FinOps por tier (LLM Router — Fase 3)
# ============================================================================

@app.get("/api/finops/spend-by-tier")
async def api_finops_spend_by_tier(request: Request, period_days: int = 30):
    """Agrega consumo LLM por tier (standard/premium) na janela de ``period_days``.

    Retorna:
    - ``period_days``, ``total_cost_usd``
    - ``by_tier``: dict tier -> {cost_usd, calls, input_tokens, output_tokens, images}
    - ``daily``: lista de rows {date, tier, model, ...} para graficos
    """
    _ = _get_api_user(request)
    from app import cost_tracker
    try:
        period_days = max(1, min(int(period_days), 365))
    except (TypeError, ValueError):
        period_days = 30
    payload = await asyncio.to_thread(cost_tracker.spend_by_tier, period_days)
    return JSONResponse(content=payload)


@app.get("/api/finops/estimate")
async def api_finops_estimate(
    request: Request,
    task: str = "suggest",
    tier: str = "premium",
    image_count: int = 0,
):
    """Pré-estimativa de custo para a UI exibir antes do usuário submeter.

    Usado pelo modal de confirmação do toggle Premium. Retorna ``available=False``
    se o tier premium está indisponível (ANTHROPIC_API_KEY ausente).

    Query params:
    - ``task``: ``extract|classify|suggest|train|refine`` (default: suggest)
    - ``tier``: ``standard|premium`` (default: premium)
    - ``image_count``: nº de imagens que serão enviadas (default: 0)
    """
    _ = _get_api_user(request)
    from app.llm_router import pre_estimate_for_task

    valid_tasks = {"extract", "classify", "suggest", "train", "refine"}
    valid_tiers = {"standard", "premium"}
    if task not in valid_tasks:
        raise HTTPException(400, f"task inválida (use: {sorted(valid_tasks)})")
    if tier not in valid_tiers:
        raise HTTPException(400, f"tier inválido (use: {sorted(valid_tiers)})")
    try:
        image_count = max(0, min(int(image_count), 500))
    except (TypeError, ValueError):
        image_count = 0

    payload = pre_estimate_for_task(task=task, tier=tier, image_count=image_count)  # type: ignore[arg-type]
    return JSONResponse(content=payload)


@app.get("/sobre", response_class=HTMLResponse)
async def about_page(request: Request):
    redirect = require_web_auth(request)
    if redirect is not None:
        return redirect
    user = get_current_user(request)
    return templates.TemplateResponse(
        "about.html",
        {"request": request, "user": user, **_app_context()},
    )


# ============================================================================
# Extraction API (protected by bearer token OR web session)
# ============================================================================

def _get_api_user(request: Request) -> dict:
    """Aceita bearer token (API) ou sessao web (browser)."""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        return require_api_auth(request)
    # Fallback para sessao web (browser usando a API via fetch)
    user = get_current_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="Nao autenticado")
    return user


def _caller_azp(user: dict, request: Optional[Request] = None) -> str:
    """Identificador estavel do caller para isolamento de jobs async.

    Prioridade:
    1. ``azp`` — API clients (client_credentials via 3scale, hex client_id)
    2. ``department`` — Web users logados (LDAP attribute via Keycloak mapper)
    3. ``sub`` — Fallback (UUID do user no Keycloak)
    4. ``anonymous`` — Sem OIDC / dev local

    O department agrega todos os usuarios do mesmo departamento em um
    unico caller nos dashboards, permitindo rateio de custo e volume
    por area de negocio (ex: "Auditoria Medica", "TI").

    Dev override: when OIDC is disabled, accepts ``X-Test-Azp`` header
    so load-test scripts can simulate multiple client_ids without a real
    token. The header is ignored when OIDC is enabled.
    """
    if request and not os.getenv("OIDC_ISSUER") and request.headers.get("X-Test-Azp"):
        return request.headers["X-Test-Azp"]
    return user.get("azp") or user.get("department") or user.get("sub") or "anonymous"


@app.post("/api/classify")
async def classify_document_endpoint(
    request: Request,
    file: UploadFile = File(...),
):
    """Classifica o tipo do documento sem extrair dados.

    Executa OCR + classificacao automatica. **Nao** executa LLM de
    extracao, sendo significativamente mais rapido e barato que
    ``/api/extract``.

    Util para pre-triagem, roteamento de documentos e integrações que
    precisam decidir qual schema usar antes de disparar a extracao.
    """
    caller = _get_api_user(request)

    try:
        if not file.filename.lower().endswith(ALLOWED_EXTENSIONS):
            raise HTTPException(status_code=400, detail="Formato nao suportado. Aceitos: PDF, JPG, PNG, TIFF, BMP")

        file_content = await file.read()
        from app.extraction import classify_only
        try:
            result = await asyncio.to_thread(classify_only, file_content)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

        return JSONResponse(content={
            "document_type": result.document_type,
            "recommended_schema": result.schema_name,
            "confidence": result.confidence,
            "method": result.method,
            "candidates": result.candidates,
            "is_health": result.is_health,
        })

    except HTTPException:
        raise
    except Exception as e:
        err_msg = str(e)[:200]
        print(f"ERRO classify: {err_msg}")
        print(f"TRACEBACK: {_safe_traceback()}")
        return JSONResponse(
            status_code=500,
            content={"error": err_msg}
        )


@app.post("/api/extract")
async def extract_data(
    request: Request,
    file: UploadFile = File(...),
    schema: str = Form("tiss-medico"),
):
    """Extrai dados estruturados de um PDF usando o schema selecionado.

    [LEGACY/SYNC] Este endpoint processa o PDF sincronamente e devolve o
    JSON na mesma request. Pode levar 20-60s por PDF. Por causa do
    timeout default de 30s do Route HAProxy do OpenShift, PDFs grandes
    frequentemente retornam 504 Gateway Timeout ao cliente (mesmo quando
    o backend completa com sucesso). Para uso em producao com PDFs
    arbitrarios, prefira ``POST /api/extract/async`` que usa pattern
    assincrono com polling ou callback.

    Quando ``schema="auto"`` o pipeline classifica o documento
    automaticamente antes da extracao.
    """
    caller = _get_api_user(request)
    azp = _caller_azp(caller, request)
    status = jobs.STATUS_DONE
    started_at = jobs._now_iso()

    try:
        if not file.filename.lower().endswith(ALLOWED_EXTENSIONS):
            raise HTTPException(status_code=400, detail="Formato nao suportado. Aceitos: PDF, JPG, PNG, TIFF, BMP")

        file_content = await file.read()
        from app.extraction import run_pipeline
        try:
            result = await asyncio.to_thread(
                run_pipeline, file_content, schema
            )
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        except Exception:
            status = jobs.STATUS_ERROR
            raise

        response: dict = {
            "success": True,
            "schema": result.schema_used,
            "data": result.data,
        }
        if result.classification is not None:
            import uuid
            classif_id = f"c_{uuid.uuid4().hex[:12]}"
            response["classification"] = {
                "id": classif_id,
                "detected_type": result.classification.document_type,
                "confidence": result.classification.confidence,
                "method": result.classification.method,
                "selected_schema": result.classification.schema_name,
                "candidates": result.classification.candidates,
                "is_health": result.classification.is_health,
            }
            try:
                await asyncio.to_thread(
                    feedback_store.register_classification,
                    job_id=classif_id,
                    document_type=result.classification.document_type,
                    confidence=result.classification.confidence,
                    method=result.classification.method,
                    schema_name=result.classification.schema_name,
                )
            except Exception:  # noqa: BLE001
                pass
        return JSONResponse(content=response)

    except HTTPException:
        raise
    except Exception as e:
        status = jobs.STATUS_ERROR
        err_msg = str(e)[:200]  # LGPD: trunca para evitar PHI em logs/response
        print(f"ERRO: {err_msg}")
        print(f"TRACEBACK: {_safe_traceback()}")
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": err_msg}
        )
    finally:
        # Increment the same Redis stats counters used by the dashboard,
        # so sync extractions contribute to volume/cost metrics too.
        try:
            resolved_schema = result.schema_used if 'result' in dir() else schema
            state = jobs.JobState(
                job_id="sync",
                status=status,
                progress="done" if status == jobs.STATUS_DONE else "",
                schema=resolved_schema,
                azp=azp,
                created_at=started_at,
                updated_at=jobs._now_iso(),
                pdf_key="",
                pdf_size=len(file_content) if 'file_content' in dir() else 0,
                callback_status=jobs.CALLBACK_SKIPPED,
                callback_attempts=0,
            )
            await asyncio.to_thread(jobs._increment_stats, state)
        except Exception:  # noqa: BLE001
            pass


# ----------------------------------------------------------------------------
# Async extraction API (hybrid polling + webhook callback)
# ----------------------------------------------------------------------------

@app.post("/api/extract/async", status_code=202)
async def extract_async(
    request: Request,
    file: UploadFile = File(...),
    schema: str = Form("tiss-medico"),
    callback_url: Optional[str] = Form(None),
    callback_secret: Optional[str] = Form(None),
):
    """Submete um job assincrono de extracao — retorna 202 imediatamente.

    - Storage: PDF e salvo num bucket ODF dedicado; processamento roda
      em background; estado do job fica em Redis com TTL de 1h.
    - Resposta: 202 com ``job_id``, ``poll_url`` e ``expires_at``. Cliente
      pode escolher entre:
        1. **Polling** — fazer GET ``/api/extract/jobs/{job_id}``
           periodicamente. Retry-After e fornecido no response header.
        2. **Callback** — informar ``callback_url`` + ``callback_secret``
           (min 16 chars) no submit. Quando o job termina, o backend faz
           POST assinado com HMAC-SHA256 no header X-Signature.
    - Isolamento: o job e associado ao ``azp`` do JWT; apenas o mesmo
      caller pode recuperar o resultado via GET.
    - Quando ``schema="auto"`` o pipeline classifica o documento
      automaticamente antes da extracao.
    """
    caller = _get_api_user(request)
    azp = _caller_azp(caller)

    if not file.filename.lower().endswith(ALLOWED_EXTENSIONS):
        raise HTTPException(status_code=400, detail="Formato nao suportado. Aceitos: PDF, JPG, PNG, TIFF, BMP")

    file_bytes = await file.read()

    try:
        state = await jobs.submit_job(
            file_bytes=file_bytes,
            schema_name=schema,
            azp=azp,
            filename=file.filename or "document.pdf",
            callback_url=callback_url,
            callback_secret=callback_secret,
        )
    except jobs.JobError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        print(f"ERRO submit_job: {e}")
        print(f"TRACEBACK: {_safe_traceback()}")
        raise HTTPException(status_code=500, detail=f"Falha ao submeter job: {e}")

    return JSONResponse(
        status_code=202,
        content={
            "job_id": state.job_id,
            "status": state.status,
            "poll_url": f"/api/extract/jobs/{state.job_id}",
            "expires_at": jobs._expires_at_iso(),  # noqa: SLF001
            "callback": {"status": state.callback_status} if state.callback_url else None,
        },
        headers={
            "Location": f"/api/extract/jobs/{state.job_id}",
            "Retry-After": "5",
        },
    )


@app.get("/api/extract/jobs/{job_id}")
async def get_job(request: Request, job_id: str):
    """Retorna o estado atual de um job de extracao assincrona.

    - 200 + state (com ``result`` se ``status=done``, com ``error`` se
      ``status=error``)
    - 404 se o job nao existe ou expirou
    - 403 se o caller nao e o azp dono do job
    """
    caller = _get_api_user(request)
    azp = _caller_azp(caller)

    try:
        state = jobs.get_job_state(job_id, azp)
    except jobs.JobNotFound:
        raise HTTPException(status_code=404, detail="job nao encontrado ou expirado")
    except jobs.JobForbidden:
        raise HTTPException(status_code=403, detail="job pertence a outro caller")

    # Retry-After dinamico: se ainda processando, pede pra esperar mais
    headers = {}
    if state.status in (jobs.STATUS_QUEUED, jobs.STATUS_PROCESSING):
        headers["Retry-After"] = "5"

    return JSONResponse(content=state.to_api_dict(), headers=headers)


# ============================================================================
# Schema CRUD API (protected)
# ============================================================================

class SchemaCreate(BaseModel):
    name: str
    display_name: str
    description: str = ""
    prompt_template: str
    json_schema: dict
    classification_hints: list[str] = []
    is_health: bool = False


class SchemaUpdate(BaseModel):
    display_name: Optional[str] = None
    description: Optional[str] = None
    prompt_template: Optional[str] = None
    json_schema: Optional[dict] = None
    classification_hints: Optional[list[str]] = None
    is_health: Optional[bool] = None


@app.get("/api/schemas")
async def api_list_schemas(request: Request):
    _get_api_user(request)
    schemas = await asyncio.to_thread(list_schemas)
    return [
        {
            "name": s.name,
            "display_name": s.display_name,
            "description": s.description,
            "classification_hints": s.classification_hints,
            "is_health": s.is_health,
            "created_at": s.created_at,
            "updated_at": s.updated_at,
        }
        for s in schemas
    ]


@app.get("/api/schemas/keyword-analysis")
async def api_keyword_analysis(request: Request):
    """Analise de eficacia dos classification_hints por schema."""
    _get_api_user(request)
    analysis = await asyncio.to_thread(feedback_store.get_keyword_analysis)
    return JSONResponse(content=analysis)


@app.get("/api/schemas/gaps")
async def api_schema_gaps(request: Request):
    """Detecta lacunas no catalogo de schemas (docs com baixa confidence)."""
    _get_api_user(request)
    result = await asyncio.to_thread(feedback_store.detect_gaps)
    return JSONResponse(content=result)


@app.post("/api/schemas/suggest", status_code=202)
async def api_schema_suggest(
    request: Request,
    file: UploadFile = File(...),
    model_tier: str = Form("standard"),
):
    """Submete um job assincrono de sugestao de schema — retorna 202 imediato.

    Pipeline varia por ``model_tier``:

    - ``standard`` (default): OCR (Document Intelligence) + LLM meta-analise
      via Azure Foundry. Barato, rapido, sem vision direta.
    - ``premium``: vision multimodal direta (Claude Opus 4.6) — preserva
      layout e contexto visual. Requer ``ANTHROPIC_API_KEY`` no ambiente;
      caso contrario retorna 400 com mensagem clara. Custo adicional.

    - 202: ``{suggestion_id, status, poll_url, expires_at, model_tier}``
    - Cliente faz polling via GET /api/schemas/suggest/jobs/{id}
    - Job expira em ~5min apos criacao
    - Isolamento: apenas o mesmo ``azp`` do JWT pode recuperar o resultado
    """
    from app import suggest_jobs

    caller = _get_api_user(request)
    azp = _caller_azp(caller, request)

    file_content = await file.read()

    try:
        state = await suggest_jobs.submit_suggest_job(
            file_bytes=file_content,
            azp=azp,
            filename=file.filename or "document.pdf",
            model_tier=model_tier,
        )
    except suggest_jobs.SuggestJobError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        print(f"ERRO submit_suggest_job: {e}")
        raise HTTPException(status_code=500, detail=f"Falha ao submeter job: {e}")

    return JSONResponse(
        status_code=202,
        content={
            "suggestion_id": state.job_id,
            "status": state.status,
            "poll_url": f"/api/schemas/suggest/jobs/{state.job_id}",
            "expires_at": suggest_jobs._expires_at_iso(),  # noqa: SLF001
            "model_tier": state.model_tier,
        },
        headers={
            "Location": f"/api/schemas/suggest/jobs/{state.job_id}",
            "Retry-After": "5",
            "X-Model-Tier": state.model_tier,
        },
    )


@app.get("/api/schemas/suggest/jobs/{job_id}")
async def api_get_suggest_job(request: Request, job_id: str):
    """Retorna o estado atual de um job de sugestao de schema.

    - 200 + state (com ``result`` se ``status=done``, com ``error`` se
      ``status=error``)
    - 404 se o job nao existe ou expirou
    - 403 se o caller nao e o azp dono do job
    """
    from app import suggest_jobs

    caller = _get_api_user(request)
    azp = _caller_azp(caller, request)

    try:
        state = suggest_jobs.get_suggest_job_state(job_id, azp)
    except suggest_jobs.SuggestJobNotFound:
        raise HTTPException(status_code=404, detail="sugestao nao encontrada ou expirada")
    except suggest_jobs.SuggestJobForbidden:
        raise HTTPException(status_code=403, detail="sugestao pertence a outro caller")

    headers = {}
    if state.status in (suggest_jobs.STATUS_QUEUED, suggest_jobs.STATUS_PROCESSING):
        headers["Retry-After"] = "5"
    if state.status == suggest_jobs.STATUS_DONE and state.result:
        if "model_used" in state.result:
            headers["X-Model-Used"] = str(state.result["model_used"])
        if "estimated_cost_usd" in state.result:
            headers["X-Cost-Estimate-USD"] = f"{state.result['estimated_cost_usd']:.4f}"

    return JSONResponse(content=state.to_api_dict(), headers=headers)


# ============================================================================
# Training (bootstrap multi-imagem — premium/Opus Vision)
# ============================================================================

@app.post("/api/schemas/train", status_code=202)
async def api_schema_train(
    request: Request,
    files: list[UploadFile] = File(...),
    type_name: str = Form(...),
    display_name: str = Form(""),
    model_tier: str = Form("premium"),
):
    """Bootstrap de um novo schema a partir de múltiplas imagens-exemplo.

    Recebe N arquivos (PDF/TIFF/PNG/JPEG) do mesmo tipo de documento e usa
    Claude Opus Vision para analisar a variabilidade visual agregada,
    produzindo um schema candidato com campos required/optional, hints de
    classificação e is_health inferidos das imagens.

    - 202: ``{job_id, status, poll_url, expires_at, model_tier}``
    - Polling: ``GET /api/schemas/train/jobs/{id}``
    - **Premium-only**: requer ``ANTHROPIC_API_KEY``; standard é rejeitado.
    """
    from app import train_jobs

    caller = _get_api_user(request)
    azp = _caller_azp(caller, request)

    file_contents = []
    filenames = []
    for f in files:
        file_contents.append(await f.read())
        filenames.append(f.filename or "sample.bin")

    try:
        state = await train_jobs.submit_train_job(
            files=file_contents,
            filenames=filenames,
            type_name=type_name,
            display_name=display_name,
            azp=azp,
            model_tier=model_tier,
        )
    except train_jobs.TrainJobError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        print(f"ERRO submit_train_job: {e}")
        raise HTTPException(status_code=500, detail=f"Falha ao submeter job: {e}")

    return JSONResponse(
        status_code=202,
        content={
            "job_id": state.job_id,
            "status": state.status,
            "poll_url": f"/api/schemas/train/jobs/{state.job_id}",
            "expires_at": train_jobs._expires_at_iso(),  # noqa: SLF001
            "model_tier": state.model_tier,
            "file_count": len(state.file_keys),
        },
        headers={
            "Location": f"/api/schemas/train/jobs/{state.job_id}",
            "Retry-After": "10",
            "X-Model-Tier": state.model_tier,
        },
    )


@app.get("/api/schemas/train/jobs/{job_id}")
async def api_get_train_job(request: Request, job_id: str):
    from app import train_jobs

    caller = _get_api_user(request)
    azp = _caller_azp(caller, request)

    try:
        state = train_jobs.get_train_job_state(job_id, azp)
    except train_jobs.TrainJobNotFound:
        raise HTTPException(status_code=404, detail="train job nao encontrado ou expirado")
    except train_jobs.TrainJobForbidden:
        raise HTTPException(status_code=403, detail="train job pertence a outro caller")

    headers = {}
    if state.status in (train_jobs.STATUS_QUEUED, train_jobs.STATUS_PROCESSING):
        headers["Retry-After"] = "10"
    if state.status == train_jobs.STATUS_DONE and state.result:
        if "model_used" in state.result:
            headers["X-Model-Used"] = str(state.result["model_used"])
        if "estimated_cost_usd" in state.result:
            headers["X-Cost-Estimate-USD"] = f"{state.result['estimated_cost_usd']:.4f}"

    return JSONResponse(content=state.to_api_dict(), headers=headers)


# ============================================================================
# Refine (delta de schema existente — premium/Opus Vision)
# ============================================================================

@app.post("/api/schemas/{name}/refine", status_code=202)
async def api_schema_refine(
    request: Request,
    name: str,
    files: list[UploadFile] = File(...),
    model_tier: str = Form("premium"),
):
    """Refina um schema existente com novos exemplares — gera diff + revised_schema.

    Opus analisa os novos documentos contra o schema atual e propõe:
    - campos novos observados (``diff.added_fields``)
    - campos que deveriam virar opcionais (``diff.newly_optional``)
    - hints adicionais/removidas
    - ``revised_schema`` completo aplicando os deltas

    A proposta nunca é aplicada automaticamente — cliente deve revisar e
    chamar ``PUT /api/schemas/{name}`` com o revised_schema para persistir.

    - 202: ``{job_id, status, poll_url, expires_at, schema_name, model_tier}``
    - Polling: ``GET /api/schemas/refine/jobs/{id}``
    """
    from app import refine_jobs

    caller = _get_api_user(request)
    azp = _caller_azp(caller, request)

    file_contents = []
    filenames = []
    for f in files:
        file_contents.append(await f.read())
        filenames.append(f.filename or "new.bin")

    try:
        state = await refine_jobs.submit_refine_job(
            files=file_contents,
            filenames=filenames,
            schema_name=name,
            azp=azp,
            model_tier=model_tier,
        )
    except refine_jobs.RefineJobError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        print(f"ERRO submit_refine_job: {e}")
        raise HTTPException(status_code=500, detail=f"Falha ao submeter job: {e}")

    return JSONResponse(
        status_code=202,
        content={
            "job_id": state.job_id,
            "status": state.status,
            "poll_url": f"/api/schemas/refine/jobs/{state.job_id}",
            "expires_at": refine_jobs._expires_at_iso(),  # noqa: SLF001
            "schema_name": state.schema_name,
            "model_tier": state.model_tier,
            "file_count": len(state.file_keys),
        },
        headers={
            "Location": f"/api/schemas/refine/jobs/{state.job_id}",
            "Retry-After": "10",
            "X-Model-Tier": state.model_tier,
        },
    )


@app.get("/api/schemas/refine/jobs/{job_id}")
async def api_get_refine_job(request: Request, job_id: str):
    from app import refine_jobs

    caller = _get_api_user(request)
    azp = _caller_azp(caller, request)

    try:
        state = refine_jobs.get_refine_job_state(job_id, azp)
    except refine_jobs.RefineJobNotFound:
        raise HTTPException(status_code=404, detail="refine job nao encontrado ou expirado")
    except refine_jobs.RefineJobForbidden:
        raise HTTPException(status_code=403, detail="refine job pertence a outro caller")

    headers = {}
    if state.status in (refine_jobs.STATUS_QUEUED, refine_jobs.STATUS_PROCESSING):
        headers["Retry-After"] = "10"
    if state.status == refine_jobs.STATUS_DONE and state.result:
        if "model_used" in state.result:
            headers["X-Model-Used"] = str(state.result["model_used"])
        if "estimated_cost_usd" in state.result:
            headers["X-Cost-Estimate-USD"] = f"{state.result['estimated_cost_usd']:.4f}"

    return JSONResponse(content=state.to_api_dict(), headers=headers)


@app.get("/api/schemas/{name}")
async def api_get_schema(request: Request, name: str):
    _get_api_user(request)
    schema = await asyncio.to_thread(get_schema, name)
    if schema is None:
        raise HTTPException(status_code=404, detail=f"Schema '{name}' nao encontrado")
    return {
        "name": schema.name,
        "display_name": schema.display_name,
        "description": schema.description,
        "prompt_template": schema.prompt_template,
        "json_schema": schema.json_schema,
        "classification_hints": schema.classification_hints,
        "is_health": schema.is_health,
        "created_at": schema.created_at,
        "updated_at": schema.updated_at,
    }


@app.post("/api/schemas", status_code=201)
async def api_create_schema(request: Request, body: SchemaCreate):
    _get_api_user(request)
    if (await asyncio.to_thread(get_schema, body.name)) is not None:
        raise HTTPException(status_code=409, detail=f"Schema '{body.name}' ja existe")

    if "{DOCUMENT_TEXT}" not in body.prompt_template:
        raise HTTPException(status_code=400, detail="prompt_template deve conter {DOCUMENT_TEXT}")
    if "{JSON_SCHEMA}" not in body.prompt_template:
        raise HTTPException(status_code=400, detail="prompt_template deve conter {JSON_SCHEMA}")

    schema = ExtractionSchema(
        name=body.name,
        display_name=body.display_name,
        description=body.description,
        prompt_template=body.prompt_template,
        json_schema=body.json_schema,
        classification_hints=body.classification_hints,
        is_health=body.is_health,
    )
    await asyncio.to_thread(save_schema, schema)
    return {"message": f"Schema '{body.name}' criado", "name": body.name}


@app.put("/api/schemas/{name}")
async def api_update_schema(request: Request, name: str, body: SchemaUpdate):
    _get_api_user(request)
    schema = await asyncio.to_thread(get_schema, name)
    if schema is None:
        raise HTTPException(status_code=404, detail=f"Schema '{name}' nao encontrado")

    if body.display_name is not None:
        schema.display_name = body.display_name
    if body.description is not None:
        schema.description = body.description
    if body.prompt_template is not None:
        if "{DOCUMENT_TEXT}" not in body.prompt_template:
            raise HTTPException(status_code=400, detail="prompt_template deve conter {DOCUMENT_TEXT}")
        if "{JSON_SCHEMA}" not in body.prompt_template:
            raise HTTPException(status_code=400, detail="prompt_template deve conter {JSON_SCHEMA}")
        schema.prompt_template = body.prompt_template
    if body.json_schema is not None:
        schema.json_schema = body.json_schema
    if body.classification_hints is not None:
        schema.classification_hints = body.classification_hints
    if body.is_health is not None:
        schema.is_health = body.is_health

    await asyncio.to_thread(save_schema, schema)
    return {"message": f"Schema '{name}' atualizado"}


@app.delete("/api/schemas/{name}")
async def api_delete_schema(request: Request, name: str):
    _get_api_user(request)
    if name == "tiss-medico":
        raise HTTPException(status_code=403, detail="Schema 'tiss-medico' nao pode ser deletado (seed)")

    if not await asyncio.to_thread(delete_schema, name):
        raise HTTPException(status_code=404, detail=f"Schema '{name}' nao encontrado")
    return {"message": f"Schema '{name}' deletado"}


# ----------------------------------------------------------------------------
# Classification feedback
# ----------------------------------------------------------------------------

class ClassificationFeedback(BaseModel):
    confirmed: bool
    corrected_schema: Optional[str] = None


@app.get("/api/classifications/quality")
async def api_classification_quality(request: Request, days: int = 30):
    _get_api_user(request)
    payload = await asyncio.to_thread(feedback_store.get_quality_payload, days)
    return JSONResponse(content=payload)


@app.get("/api/classifications/export")
async def api_classifications_export(
    request: Request, format: str = "json"
):
    """Exporta feedbacks confirmados/corrigidos (LGPD: sem texto OCR)."""
    _get_api_user(request)
    records = await asyncio.to_thread(feedback_store.export_feedbacks)
    if format == "csv":
        import csv
        import io
        buf = io.StringIO()
        if records:
            writer = csv.DictWriter(buf, fieldnames=records[0].keys())
            writer.writeheader()
            writer.writerows(records)
        return Response(
            content=buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=classification_feedbacks.csv"},
        )
    return JSONResponse(content=records)


@app.post("/api/classifications/{job_id}/feedback")
async def api_classification_feedback(
    request: Request, job_id: str, body: ClassificationFeedback
):
    _get_api_user(request)
    record = await asyncio.to_thread(feedback_store.get_classification, job_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Classificacao nao encontrada")

    if not body.confirmed and body.corrected_schema:
        schema = await asyncio.to_thread(get_schema, body.corrected_schema)
        if schema is None:
            raise HTTPException(
                status_code=400,
                detail=f"Schema '{body.corrected_schema}' nao existe",
            )

    ok = await asyncio.to_thread(
        feedback_store.save_feedback,
        job_id,
        body.confirmed,
        body.corrected_schema,
    )
    if not ok:
        raise HTTPException(status_code=404, detail="Classificacao nao encontrada")
    return {"message": "Feedback registrado"}



# ============================================================================
# Health endpoints (public — sem auth)
#
# Three distinct contracts, each with its own failure semantics:
#
#   /livez   — "is the process alive?" (liveness probe)
#              No external I/O. Only fails if the event loop is dead.
#              Kubernetes restarts the pod on failure.
#
#   /readyz  — "can this pod serve traffic?" (readiness probe)
#              Checks critical dependencies (Redis always, bucket in
#              production). Returns 503 when a dependency is down so
#              Kubernetes removes the pod from LB rotation (NO restart).
#
#   /health  — "give me the detailed state of every dependency"
#              Human/observability endpoint. Always returns 200 with a
#              rich JSON payload. Used by the dashboard status badge
#              and monitoring scrapes.
#
# Full rationale in docs/adr/ADR-002-statistics-dashboard.md.
# ============================================================================


def _storage_required_for_readiness() -> bool:
    """Bucket criticality toggle.

    Production (OpenShift): bucket is critical — async extract depends
    on it, so readiness should drop the pod from rotation if the bucket
    is unreachable. Local dev: bucket is typically a dangling MinIO
    address, don't want readiness to fail.

    Controlled by env ``STORAGE_REQUIRED_FOR_READINESS``:
      - ``true``  → always critical (OpenShift prd/hml/dev)
      - ``false`` → always optional (local dev, CI)
      - unset     → auto-detect: critical when ``BUCKET_HOST`` is set
    """
    raw = os.getenv("STORAGE_REQUIRED_FOR_READINESS", "").strip().lower()
    if raw in ("true", "1", "yes"):
        return True
    if raw in ("false", "0", "no"):
        return False
    return bool(os.getenv("BUCKET_HOST", "").strip())


@app.get("/livez")
async def livez():
    """Liveness probe — processo vivo e event loop respondendo.

    NAO verifica dependencias externas. Uma falha aqui significa que o
    processo precisa ser reiniciado pelo Kubernetes; se o Redis cair,
    reiniciar o pod nao conserta nada — por isso dependencias externas
    ficam no /readyz.
    """
    return {"status": "alive"}


@app.get("/readyz")
async def readyz():
    """Readiness probe — o pod pode receber trafego?

    Verifica dependencias criticas em paralelo:
    - Redis (sempre critico — schema store, jobs, sessoes, stats)
    - Bucket S3/ODF (critico quando ``STORAGE_REQUIRED_FOR_READINESS``
      esta ativo — async extract depende dele)

    Retorna 200 com detalhes quando tudo ok, 503 com o mesmo payload
    quando qualquer critico esta down. Kubernetes remove o pod do LB
    sem reiniciar, permitindo recovery automatico quando a dependencia
    voltar.

    O 3scale Admin API nao e verificado: o dashboard degrada
    graciosamente e a API transacional nao depende dele.
    """
    connected_task = asyncio.to_thread(redis_healthy)
    bucket_task = asyncio.to_thread(storage.storage_healthy)
    (connected, count), bucket_ok = await asyncio.gather(connected_task, bucket_task)

    storage_required = _storage_required_for_readiness()
    checks = {
        "redis": {
            "status": "ok" if connected else "down",
            "critical": True,
            "schemas_count": count,
        },
        "storage": {
            "status": "ok" if bucket_ok else "down",
            "critical": storage_required,
        },
    }
    failed_critical = [
        name for name, info in checks.items()
        if info["critical"] and info["status"] != "ok"
    ]
    body = {
        "status": "ready" if not failed_critical else "not_ready",
        "failed": failed_critical,
        "checks": checks,
    }
    if failed_critical:
        return JSONResponse(status_code=503, content=body)
    return body


@app.get("/health")
async def health_check():
    """Observability endpoint — detailed state of every dependency.

    Always returns HTTP 200 regardless of dependency state (use /readyz
    for a boolean ready/not-ready). Consumed by:
    - Frontend status badge in the header (base.html)
    - Human debugging via dev portal or curl
    - External monitoring scrapes (optional)

    The bucket check is NOT wrapped in a short cache here — the
    storage_healthy() function already caches internally with separate
    TTLs for success/failure (see app/storage.py).
    """
    connected_task = asyncio.to_thread(redis_healthy)
    bucket_task = asyncio.to_thread(storage.storage_healthy)
    (connected, count), bucket_ok = await asyncio.gather(connected_task, bucket_task)

    storage_required = _storage_required_for_readiness()

    # Overall status classification:
    # - down: any critical dependency is down
    # - degraded: a non-critical dependency is down
    # - ok: everything green
    critical_down = (not connected) or (storage_required and not bucket_ok)
    any_down = (not connected) or (not bucket_ok)
    if critical_down:
        status = "down"
    elif any_down:
        status = "degraded"
    else:
        status = "ok"

    return {
        "status": status,
        "redis": "connected" if connected else "disconnected",
        "schemas_count": count,
        "bucket": "ready" if bucket_ok else "unavailable",
        "storage_required_for_readiness": storage_required,
    }
