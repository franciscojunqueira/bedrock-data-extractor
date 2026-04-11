from fastapi import FastAPI, File, Form, UploadFile, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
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
)

app = FastAPI(title="Document Extractor API")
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
    try:
        ensure_seed()
    except Exception as e:
        print(f"AVISO: Redis indisponivel no startup — seed adiado: {e}")


# ============================================================================
# Helpers
# ============================================================================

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


@app.post("/api/extract")
async def extract_data(
    request: Request,
    file: UploadFile = File(...),
    schema: str = Form("tiss-medico"),
):
    """Extrai dados estruturados de um PDF usando o schema selecionado."""
    caller = _get_api_user(request)

    try:
        if not file.filename.lower().endswith('.pdf'):
            raise HTTPException(status_code=400, detail="Apenas arquivos PDF sao suportados")

        file_content = await file.read()
        provider = get_provider()

        extraction = provider.extract_text(file_content)
        medical_context = _build_medical_context(extraction.medical_entities)
        document_text = extraction.text + medical_context

        if not document_text or len(document_text.strip()) < 10:
            raise HTTPException(status_code=400, detail="Nao foi possivel extrair texto do PDF")

        extracted_data = provider.extract_structured_data(document_text, schema_name=schema)

        return JSONResponse(content={
            "success": True,
            "schema": schema,
            "data": extracted_data,
        })

    except HTTPException:
        raise
    except Exception as e:
        print(f"ERRO: {str(e)}")
        print(f"TRACEBACK: {traceback.format_exc()}")
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": str(e)}
        )


# ============================================================================
# Schema CRUD API (protected)
# ============================================================================

class SchemaCreate(BaseModel):
    name: str
    display_name: str
    description: str = ""
    prompt_template: str
    json_schema: dict


class SchemaUpdate(BaseModel):
    display_name: Optional[str] = None
    description: Optional[str] = None
    prompt_template: Optional[str] = None
    json_schema: Optional[dict] = None


@app.get("/api/schemas")
async def api_list_schemas(request: Request):
    _get_api_user(request)
    schemas = list_schemas()
    return [
        {
            "name": s.name,
            "display_name": s.display_name,
            "description": s.description,
            "created_at": s.created_at,
            "updated_at": s.updated_at,
        }
        for s in schemas
    ]


@app.get("/api/schemas/{name}")
async def api_get_schema(request: Request, name: str):
    _get_api_user(request)
    schema = get_schema(name)
    if schema is None:
        raise HTTPException(status_code=404, detail=f"Schema '{name}' nao encontrado")
    return {
        "name": schema.name,
        "display_name": schema.display_name,
        "description": schema.description,
        "prompt_template": schema.prompt_template,
        "json_schema": schema.json_schema,
        "created_at": schema.created_at,
        "updated_at": schema.updated_at,
    }


@app.post("/api/schemas", status_code=201)
async def api_create_schema(request: Request, body: SchemaCreate):
    _get_api_user(request)
    if get_schema(body.name) is not None:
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
    )
    save_schema(schema)
    return {"message": f"Schema '{body.name}' criado", "name": body.name}


@app.put("/api/schemas/{name}")
async def api_update_schema(request: Request, name: str, body: SchemaUpdate):
    _get_api_user(request)
    schema = get_schema(name)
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

    save_schema(schema)
    return {"message": f"Schema '{name}' atualizado"}


@app.delete("/api/schemas/{name}")
async def api_delete_schema(request: Request, name: str):
    _get_api_user(request)
    if name == "tiss-medico":
        raise HTTPException(status_code=403, detail="Schema 'tiss-medico' nao pode ser deletado (seed)")

    if not delete_schema(name):
        raise HTTPException(status_code=404, detail=f"Schema '{name}' nao encontrado")
    return {"message": f"Schema '{name}' deletado"}


# ============================================================================
# Health (public — sem auth)
# ============================================================================

@app.get("/health")
async def health_check():
    connected, count = redis_healthy()
    return {
        "status": "ok",
        "redis": "connected" if connected else "disconnected",
        "schemas_count": count,
    }
