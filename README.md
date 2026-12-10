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

## Operator UI

`/ui` is the operator console; `/` redirects to it and `/docs` is the OpenAPI explorer. Type the admin key once into the top bar: it is held in that browser tab's memory only, never stored, never in the page source or a URL, and every page is served with a strict Content-Security-Policy. All `/ui` routes serve one shell and navigate in-page, so the key survives moving between them.

- `/ui`: pending approvals as cards (approve with `a`, deny with `d` on a focused card), a **Run demo action** button that provisions a demo agent through the admin API and sends a real 300.00 USD transfer that lands in Pending approvals, a filter bar (state, agent, id search, date range), and Actions and Receipts with cursor pagination, per-receipt Verify and Verify all. It refreshes every 2 seconds, updating rows in place.
- `/ui/actions/{id}`: the full decision trace: the request as submitted, every policy rule with pass, fail, flagged or not evaluated, the approval record with who decided and when, the upstream result and the receipt with its verification.
- `/ui/receipts/{id}`: the signed payload, key id and signature, Verify and a tamper check that shows the failing field, and a link back to the action.
- `/ui/policies` and `/ui/agents`: every policy with its caps, approval threshold, risk ceiling and allowlists; every agent with its key prefix, status, created date, last action and an enable/disable toggle.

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
| `app/ui.py`, `app/ui_static/` | Operator console at `/ui`: shell, design tokens, router and pages |
| `demo/seed.py`, `demo/run_demo.sh` | Demo data and the three beat demo |

## Run

Install:

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Configure:

```bash
export PAYGATE_ADMIN_KEY=demo-admin-key
export UPSTREAM_API_KEY=demo-upstream-key
export UPSTREAM_BASE_URL=http://127.0.0.1:8000/mock
```

Serve:

```bash
rm -rf data/
uvicorn app.main:app --port 8000
```

Demo, in a second terminal. It needs only the admin key: it creates its own policy and agent through `/v1/admin/*`, keeps the one-time agent key in memory and never prints it, then runs the three beats from 09-demo. Each run uses a fresh run id, so it can be repeated against the same database.

```bash
ADMIN_KEY=demo-admin-key bash demo/run_demo.sh    # exit 0 when all three beats match
```

Test:

```bash
pytest -q
```

`python -m demo.seed` also creates the fixed `demo-policy` and `claude-code` agent and prints that agent's key once, for exploring the API by hand.

Without `PAYGATE_RECEIPT_KEYS` the server runs in development mode and writes a generated signing key to `data/dev_receipt.key`. For anything else set `PAYGATE_RECEIPT_KEYS='{"k1":"<64 hex>"}'` and `PAYGATE_RECEIPT_KEY_ID=k1`.

## Docker

```bash
export PAYGATE_ADMIN_KEY=demo-admin-key
export UPSTREAM_API_KEY=demo-upstream-key
docker compose up --build            # http://localhost:8000/healthz
```

The image runs as a non-root user on `0.0.0.0:$PORT` (default `8000`) with a `HEALTHCHECK` on `/healthz`. Nothing secret is baked in; every value comes from the environment. The compose file keeps the SQLite database and the development receipt key on the named volume `paygate-data`, so a restart keeps all actions and old receipts still verify.

Tests and the demo against the container (CI runs exactly this on every push):

```bash
docker build -t paygate .
docker run --rm --entrypoint pytest paygate -q -p no:cacheprovider
ADMIN_KEY=$PAYGATE_ADMIN_KEY BASE_URL=http://localhost:8000 bash demo/run_demo.sh
```

## Deploy on Render

`render.yaml` is a Render Blueprint: a free Docker web service, health check on `/healthz`, auto deploy on push. In Render choose **New > Blueprint**, pick this repository, and fill in the secrets it asks for:

- `PAYGATE_ADMIN_KEY`: any long random string.
- `PAYGATE_RECEIPT_KEYS`: `{"k1":"<64 hex>"}`, or leave it empty to use a generated key that lasts until the next restart.

`UPSTREAM_API_KEY` is generated by Render. The free plan has no persistent disk, so the database resets on every redeploy or sleep; the demo provisions what it needs each run. The service sleeps when idle, so the first request after a nap is slow. Run the demo against it with:

```bash
ADMIN_KEY=<your PAYGATE_ADMIN_KEY> BASE_URL=https://<your-service>.onrender.com bash demo/run_demo.sh
```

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

Required: `PAYGATE_ADMIN_KEY` and `UPSTREAM_API_KEY`. The server refuses to start without them. In the container `UPSTREAM_BASE_URL` defaults to the in-process mock at `http://127.0.0.1:$PORT/mock`.

## Security

Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md), which also lists what is in and out of scope. Dependabot checks the pip requirements and the GitHub Actions versions weekly.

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
