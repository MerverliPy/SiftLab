FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /srv/worker

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl libatomic1 && \
    rm -rf /var/lib/apt/lists/*

RUN pip install "fastapi>=0.115.0,<1.0.0" "uvicorn[standard]>=0.30.0,<1.0.0" "scrapling[fetchers]>=0.2.99" && \
    python -m playwright install --with-deps chromium && \
    python -m patchright install --with-deps chromium

COPY browser_worker ./browser_worker

# No /data volume mount, no SQLite, no API key hashes.
EXPOSE 8001

CMD ["uvicorn", "browser_worker.server:app", "--host", "0.0.0.0", "--port", "8001", "--workers", "1"]
