FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8000 \
    PAYGATE_DB_PATH=/app/data/paygate.db

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt \
 && useradd --create-home --uid 10001 paygate \
 && mkdir -p /app/data \
 && chown paygate:paygate /app/data

COPY app ./app
COPY demo ./demo
COPY tests ./tests
COPY pytest.ini .
COPY --chmod=0755 docker/entrypoint.sh /usr/local/bin/paygate-entrypoint

USER paygate
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8000') + '/healthz', timeout=4)"

ENTRYPOINT ["paygate-entrypoint"]
