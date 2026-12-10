# PayGate

PayGate sits between an AI agent and a money-moving API. The agent asks PayGate to move money; PayGate checks the request against a policy, holds it for a human when the amount or risk needs one, calls the money-moving API at most once per request, and writes a signed receipt for every execution. The agent never holds the upstream credential, only a scoped PayGate key.

One process, one SQLite file, no queue and no external service. The money-moving API in this repo is an in-process mock mounted at `/mock`.

## What it does

- **Policy before money.** `POST /v1/actions` runs a pure policy engine (`app/policy.py`): currency, endpoint allowlist, payee allowlist (exact or `prefix:`), per-action cap, risk ceiling, rolling window cap. A deny is a `201` with a structured `reason_code`, `rule` and message, and never reaches the upstream.
- **Human approval.** Actions at or above the approval threshold, or at `high` risk, wait in `awaiting_approval`. An admin approves or denies through `/v1/approvals/{id}/approve|deny`; pending approvals expire after `APPROVAL_TTL_SECONDS`. Expiry is applied at the start of every request that reads or writes actions or approvals, with a 5 second background sweep as backstop.
- **Exactly once.** `client_action_id` is the idempotency key per agent. A repeat with the same body replays the first stored response byte for byte (`X-Idempotent-Replay: true`); a repeat with a different body is `409 idempotency_conflict`. Every state change is a conditional update, so two approvals or two retries cannot both execute. The executor sends `Idempotency-Key: <action id>` upstream.
- **Signed receipts.** Each execution writes one HMAC-SHA256 receipt in the same transaction that marks the action `executed`, chained per agent with `prev_receipt_hash`. `POST /v1/receipts/verify` names the tampered field.
- **Crash recovery.** At startup, actions interrupted before or during execution are marked `failed`, never silently re-executed.

`PATCH /v1/admin/policies/{id}` is planned and not in v1.

## Layout

| File | Responsibility |
| --- | --- |
| `app/main.py` | HTTP surface: auth, validation, response shaping, error mapping, orchestration |
| `app/policy.py` | Pure decision function, no I/O and no clock |
| `app/store.py`, `app/schema.sql` | SQLite schema, conditional state updates, queries |
| `app/approvals.py` | Approval records, decisions, expiry sweep |
| `app/executor.py` | The only reader of `UPSTREAM_API_KEY` and the only upstream caller |
| `app/receipts.py` | Canonical JSON, signing, verification; the only holder of receipt keys |
| `app/mock_upstream.py` | Fake transfer API at `/mock` |
| `demo/seed.py`, `demo/run_demo.sh` | Demo data and the three beat demo |

## Run

Install:

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Configure (the server and the seed read these):

```bash
export PAYGATE_ADMIN_KEY=demo-admin-key
export UPSTREAM_API_KEY=demo-upstream-key
export UPSTREAM_BASE_URL=http://127.0.0.1:8000/mock
```

Seed the demo policy and agent, and keep the printed key:

```bash
rm -rf data/
python -m demo.seed                  # prints POLICY_ID=... and AGENT_KEY=pgk_live_...
export AGENT_KEY=pgk_live_...        # the value printed above
export ADMIN_KEY=$PAYGATE_ADMIN_KEY
```

Serve:

```bash
uvicorn app.main:app --port 8000
```

Demo, in a second terminal with the same variables exported:

```bash
bash demo/run_demo.sh                # exit 0 when all three beats match 09-demo
```

Test:

```bash
pytest -q
```

Without `PAYGATE_RECEIPT_KEYS` the server runs in development mode and writes a generated signing key to `data/dev_receipt.key`. For anything else set `PAYGATE_RECEIPT_KEYS='{"k1":"<64 hex>"}'` and `PAYGATE_RECEIPT_KEY_ID=k1`.

## Docker

```bash
export PAYGATE_ADMIN_KEY=demo-admin-key
export UPSTREAM_API_KEY=demo-upstream-key
export DEMO_AGENT_KEY=pgk_live_$(python -c "import secrets; print(secrets.token_hex(16))")
docker compose up --build            # http://localhost:8000/healthz
```

The image runs as a non-root user on `0.0.0.0:$PORT` (default `8000`) with a `HEALTHCHECK` on `/healthz`. Nothing secret is baked in; every value comes from the environment. The compose file keeps the SQLite database and the development receipt key on the named volume `paygate-data`, so a restart keeps all actions and old receipts still verify.

With `PAYGATE_SEED_ON_BOOT=1` and `DEMO_AGENT_KEY` set, the container seeds the demo policy and agent on first boot (`python -m demo.seed --if-empty`) using that key, which is stored only as a hash and never printed. Without `DEMO_AGENT_KEY` the boot seed is skipped, because a generated key would land in the logs. A failed seed never stops the server.

Tests and the demo against the container:

```bash
docker build -t paygate .
docker run --rm --entrypoint pytest paygate -q -p no:cacheprovider
AGENT_KEY=$DEMO_AGENT_KEY ADMIN_KEY=$PAYGATE_ADMIN_KEY BASE_URL=http://localhost:8000 bash demo/run_demo.sh
```

## Deploy on Render

`render.yaml` is a Render Blueprint: a free Docker web service, health check on `/healthz`, auto deploy on push. In Render choose **New > Blueprint**, pick this repository, and fill in the secrets it asks for:

- `PAYGATE_ADMIN_KEY`: any long random string.
- `DEMO_AGENT_KEY`: `pgk_live_` plus 32 lowercase hex characters, for example from `python -c "import secrets; print('pgk_live_' + secrets.token_hex(16))"`.
- `PAYGATE_RECEIPT_KEYS`: `{"k1":"<64 hex>"}`, or leave it empty to use a generated key that lasts until the next restart.

The free plan has no persistent disk, so the database resets on every redeploy or sleep, and the container reseeds the demo data on boot. The service sleeps when idle; the first request after a nap is slow. Run the demo against it with:

```bash
AGENT_KEY=$DEMO_AGENT_KEY ADMIN_KEY=$PAYGATE_ADMIN_KEY BASE_URL=https://<your-service>.onrender.com bash demo/run_demo.sh
```

The demo uses fixed `client_action_id` values, so it passes once per fresh database; a second run replays the first and fails beat 2 by design.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `PAYGATE_ADMIN_KEY` | required | Admin bearer key |
| `UPSTREAM_API_KEY` | required | Credential for the money-moving API, read only by `app/executor.py` |
| `PAYGATE_DB_PATH` | `data/paygate.db` | SQLite file |
| `UPSTREAM_BASE_URL` | `http://127.0.0.1:8000/mock` | Base URL of the money-moving API |
| `APPROVAL_TTL_SECONDS` | `900` | Approval window, 1 to 86400; under 60 is for tests only |
| `PAYGATE_RECEIPT_KEYS` | dev key file | JSON object of key id to 64 hex characters |
| `PAYGATE_RECEIPT_KEY_ID` | `k1` | Key id used for signing; must exist in the key map |
| `PORT` | `8000` | Container only: port uvicorn binds on `0.0.0.0` |
| `PAYGATE_SEED_ON_BOOT` | `0` (`1` in compose) | Container only: seed the demo data on an empty database |
| `DEMO_AGENT_KEY` | unset | Container only: the demo agent key to seed, `pgk_live_` plus 32 hex |

Required: `PAYGATE_ADMIN_KEY` and `UPSTREAM_API_KEY`. The server refuses to start without them. In the container `UPSTREAM_BASE_URL` defaults to the in-process mock at `http://127.0.0.1:$PORT/mock`.

## Known limitations

- Inside `app/main.py`, validated request bodies and database rows travel as dicts and `sqlite3.Row`; only the policy boundary uses typed models (`Policy`, `ActionRequest`, `Decision`).
- `PATCH /v1/admin/policies/{id}` is planned, not shipped; policy rows change only by direct database edit in v1.
- The mock upstream keeps its transfers in memory, so `/mock` starts empty after every restart.

## Dependencies

- `fastapi`: HTTP surface.
- `uvicorn`: ASGI server for running the app.
- `pydantic` (v2): used by FastAPI for path and query parameters.
- `pytest`: test runner.
- `httpx`: required by FastAPI's `TestClient`; used only by the tests, never in the core path.

Everything else is the standard library: `sqlite3`, `hmac`, `hashlib`, `json`, `secrets`, `urllib`.
