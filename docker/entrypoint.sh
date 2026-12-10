#!/bin/sh
# Container start: optional demo seed, then the server. All configuration comes from the env.
set -eu

export PORT="${PORT:-8000}"
# The mock upstream lives in this same process unless a real one is configured.
export UPSTREAM_BASE_URL="${UPSTREAM_BASE_URL:-http://127.0.0.1:${PORT}/mock}"

if [ "${PAYGATE_SEED_ON_BOOT:-0}" = "1" ]; then
  if [ -n "${DEMO_AGENT_KEY:-}" ]; then
    # A failed seed must not keep the server, and so /healthz, from starting.
    python -m demo.seed --if-empty || echo '{"event": "seed_failed"}' >&2
  else
    # Seeding without a supplied key would print a fresh key into the deploy log.
    echo '{"event": "seed_skipped", "reason": "DEMO_AGENT_KEY not set"}' >&2
  fi
fi

exec uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
