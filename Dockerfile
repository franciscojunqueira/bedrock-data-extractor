# ---- build stage: instala deps em camada cacheável ----
FROM python:3.12-slim AS builder

WORKDIR /build

# PyMuPDF precisa de headers mínimos para compilar bindings
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc \
        libffi-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

# ---- runtime stage ----
FROM python:3.12-slim

WORKDIR /app

# Libs compartilhadas que PyMuPDF/pymupdf precisa em runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
        libmupdf-dev \
    && rm -rf /var/lib/apt/lists/*

# Copia pacotes instalados do builder
COPY --from=builder /install /usr/local

# Copia código da aplicação
COPY app/ ./app/

# Porta padrão do uvicorn
EXPOSE 8000

# Healthcheck nativo do container (complementa probes do OpenShift)
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

# Executa como non-root (OpenShift random UID compat)
RUN useradd -r -s /bin/false appuser
USER appuser

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
