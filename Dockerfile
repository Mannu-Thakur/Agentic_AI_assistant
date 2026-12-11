FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8000

WORKDIR /app

# Install system dependencies including PostgreSQL dev tools and OCR tools
RUN apt-get update -o Acquire::Retries=3 && apt-get install -y -o Acquire::Retries=3 --no-install-recommends \
    build-essential \
    libpq-dev \
    tesseract-ocr \
    poppler-utils \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies first (layer cache)
# NOTE: torch/sentence-transformers/easyocr are NOT installed here (requirements-ml.txt only).
# The server falls back gracefully without them.
COPY backend/requirements.txt .
RUN pip install --no-cache-dir --prefer-binary --default-timeout=120 --retries 5 -r requirements.txt

# Copy backend application source
COPY backend/ .

EXPOSE 8000

RUN groupadd -r appuser && useradd -r -g appuser appuser
RUN chown -R appuser:appuser /app
USER appuser

HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -f http://localhost:${PORT:-8000}/api/v1/health || exit 1

# Render free tier provides 512MB RAM. Use 1 worker to prevent OOM.
# Bind dynamically to $PORT provided by Render (default to 8000).
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --proxy-headers --forwarded-allow-ips ${FORWARDED_ALLOW_IPS:-127.0.0.1}"]
