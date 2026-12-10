#!/bin/sh
# Container start: the server, configured entirely from the environment.
set -eu

export PORT="${PORT:-8000}"
# The mock upstream lives in this same process unless a real one is configured.
export UPSTREAM_BASE_URL="${UPSTREAM_BASE_URL:-http://127.0.0.1:${PORT}/mock}"

exec uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
