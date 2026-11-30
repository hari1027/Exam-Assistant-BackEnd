# Exam Assistant backend: for Hugging Face Spaces (Docker) or any Docker host.
FROM python:3.12-slim

# OCR for scanned textbook pages (English and Tamil); fonts for PDFs.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-tam tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/*

# Hugging Face Spaces runs the container as user 1000.
RUN useradd -m -u 1000 app
USER app
ENV HOME=/home/app \
    PATH=/home/app/.local/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    FASTEMBED_CACHE_PATH=/home/app/.cache/fastembed
WORKDIR /home/app/backend

RUN pip install --user --no-cache-dir uv
COPY --chown=app pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY --chown=app . .
RUN uv sync --frozen --no-dev

# Spaces expects port 7860 (other hosts can set PORT).
ENV PORT=7860
EXPOSE 7860
# Apply database migrations, then start the API.
CMD ["sh", "-c", "uv run --no-dev alembic upgrade head && uv run --no-dev uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
