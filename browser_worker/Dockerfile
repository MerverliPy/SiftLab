FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    SIFTLAB_STRICT_SECRETS=true

WORKDIR /srv/worker

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl libatomic1 && \
    rm -rf /var/lib/apt/lists/*

RUN pip install "fastapi>=0.115.0,<1.0.0" "uvicorn[standard]>=0.30.0,<1.0.0" "scrapling[fetchers]>=0.2.99,<1.0.0" && \
    python -m playwright install --with-deps chromium && \
    python -m patchright install --with-deps chromium

COPY browser_worker ./browser_worker

RUN useradd --create-home --shell /usr/sbin/nologin siftlab && \
    chown -R siftlab:siftlab /srv/worker /ms-playwright

USER siftlab

# No /data volume mount, no SQLite, no API key hashes.
EXPOSE 8001

CMD ["uvicorn", "browser_worker.server:create_worker_app", "--factory", "--host", "0.0.0.0", "--port", "8001", "--workers", "1"]
