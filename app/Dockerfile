FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    SIFTLAB_STRICT_SECRETS=true

WORKDIR /srv/siftlab

RUN apt-get update && apt-get install -y --no-install-recommends \
    libxml2 libxslt1.1 curl && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.lock .
RUN pip install --no-deps -r requirements.lock

COPY app ./app

RUN useradd --create-home --shell /usr/sbin/nologin siftlab && \
    mkdir -p /data/artifacts /data/adaptive && \
    chown -R siftlab:siftlab /srv/siftlab /data

USER siftlab

EXPOSE 8000

# Enforced --workers 1 so SQLite WAL has strictly one writer/dispatcher process
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
