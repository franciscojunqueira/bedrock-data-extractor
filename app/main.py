from fastapi import FastAPI, File, Form, UploadFile, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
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

app = FastAPI(title="Document Extractor API")
templates = Jinja2Templates(directory="app/templates")


@app.on_event("startup")
async def startup():
    """Seed do schema TISS no Redis na primeira execucao."""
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
# Pages
# ============================================================================

@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


@app.get("/schemas", response_class=HTMLResponse)
async def schemas_page(request: Request):
    return templates.TemplateResponse("schemas.html", {"request": request})


# ============================================================================
# Extraction API
# ============================================================================

@app.post("/api/extract")
async def extract_data(
    file: UploadFile = File(...),
    schema: str = Form("tiss-medico"),
):
    """Extrai dados estruturados de um PDF usando o schema selecionado."""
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
# Schema CRUD API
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
async def api_list_schemas():
    """Lista todos os schemas disponveis."""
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
async def api_get_schema(name: str):
    """Retorna um schema completo."""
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
async def api_create_schema(body: SchemaCreate):
    """Cria um novo schema."""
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
async def api_update_schema(name: str, body: SchemaUpdate):
    """Atualiza um schema existente."""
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
async def api_delete_schema(name: str):
    """Deleta um schema."""
    if name == "tiss-medico":
        raise HTTPException(status_code=403, detail="Schema 'tiss-medico' nao pode ser deletado (seed)")

    if not delete_schema(name):
        raise HTTPException(status_code=404, detail=f"Schema '{name}' nao encontrado")
    return {"message": f"Schema '{name}' deletado"}


# ============================================================================
# Health
# ============================================================================

@app.get("/health")
async def health_check():
    connected, count = redis_healthy()
    return {
        "status": "ok",
        "redis": "connected" if connected else "disconnected",
        "schemas_count": count,
    }
