# Exam Assistant backend: built and run by docker-compose.yml (Oracle Cloud server).
FROM python:3.12-slim

# OCR for scanned textbook pages (English and Tamil); fonts for PDFs.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-tam tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/*

# Runs as an ordinary user, not root.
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
# Where textbook files, search data and the search model live (kept in Docker volumes).
RUN mkdir -p /home/app/data/storage /home/app/data/qdrant /home/app/.cache/fastembed

ENV PORT=8000
EXPOSE 8000
# Apply database migrations, then start the API.
CMD ["sh", "-c", "uv run --no-dev alembic upgrade head && uv run --no-dev uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
