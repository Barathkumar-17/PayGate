# PayGate

PayGate is a gateway for teams that let AI agents move money. It sits between the agent and a money-moving API and enforces four things: a policy check before any call, human approval when the amount or risk needs it, at-most-once execution per request, and an HMAC-signed receipt for every execution. The agent holds only a scoped PayGate key and never the upstream credential. It is one process with one SQLite file and no queue or external service. The money-moving API in this repo is an in-process mock mounted at `/mock`.

Walkthrough: [DEMO.md](DEMO.md)

## Architecture

- Policy engine: `app/policy.py`. A pure decision function with no I/O and no clock.
- Store: `app/store.py` and `app/schema.sql`. SQLite schema, conditional state updates, queries.
- Executor: `app/executor.py`. The only reader of `UPSTREAM_API_KEY` and the only caller of the upstream.
- Approvals: `app/approvals.py`. Approval records, decisions, expiry sweep.
- Receipts: `app/receipts.py`. Canonical JSON, HMAC-SHA256 signing and verification, chained per agent with `prev_receipt_hash`. The only holder of receipt keys.
- API: `app/main.py`. Auth, validation, response shaping, error mapping, orchestration.
- Console: `app/ui.py` and `app/ui_static/`. Operator console served at `/ui`.
- Mock upstream: `app/mock_upstream.py`. Fake transfer API at `/mock`, state in memory.

Behaviour worth knowing:

- A policy deny is a `201` with a structured `reason_code`, `rule` and message, and never reaches the upstream.
- Actions at or above the approval threshold, or at `high` risk, wait in `awaiting_approval` until an admin approves or denies. Pending approvals expire after `APPROVAL_TTL_SECONDS`.
- `client_action_id` is the idempotency key per agent. The same body replays the first response (`X-Idempotent-Replay: true`); a different body is `409 idempotency_conflict`. The executor sends `Idempotency-Key: <action id>` upstream.
- At startup, actions interrupted before or during execution are marked `failed`, never re-executed.

## Quickstart

### Local

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt

export PAYGATE_ADMIN_KEY=demo-admin-key
export UPSTREAM_API_KEY=demo-upstream-key
export UPSTREAM_BASE_URL=http://127.0.0.1:8000/mock
export PAYGATE_DEMO=1                # console opens without a key; leave unset for real use

uvicorn app.main:app --port 8000
```

Open <http://localhost:8000/ui>; with `PAYGATE_DEMO=1` it opens without a key (otherwise type the admin key into the top bar). In a second terminal run the demo script. It needs only the admin key: it creates its own policy and agent through `/v1/admin/*`, keeps the one-time agent key in memory, and runs three beats. Each run uses a fresh run id, so it can be repeated against the same database. It exits 0 when all three beats match.

```bash
ADMIN_KEY=demo-admin-key bash demo/run_demo.sh
```

Without `PAYGATE_RECEIPT_KEYS` the server runs in development mode and writes a generated signing key to `data/dev_receipt.key`. Otherwise set `PAYGATE_RECEIPT_KEYS='{"k1":"<64 hex>"}'` and `PAYGATE_RECEIPT_KEY_ID=k1`.

`python -m demo.seed` creates a fixed `demo-policy` and `claude-code` agent and prints that agent's key once.

### Docker Compose

```bash
export PAYGATE_ADMIN_KEY=demo-admin-key
export UPSTREAM_API_KEY=demo-upstream-key
docker compose up --build            # http://localhost:8000/healthz
```

`docker-compose.yml` publishes `${HOST_PORT:-8000}` and keeps the SQLite file and the development receipt key on the named volume `paygate-data`. The image runs as a non-root user with a `HEALTHCHECK` on `/healthz`.

### Render

`render.yaml` is a Render Blueprint: a free Docker web service, health check on `/healthz`, auto deploy. Choose New > Blueprint, pick the repository, and enter `PAYGATE_ADMIN_KEY` and optionally `PAYGATE_RECEIPT_KEYS`; Render generates `UPSTREAM_API_KEY`. Live at https://paygate-vo6w.onrender.com. Demo against it:

```bash
ADMIN_KEY=<your PAYGATE_ADMIN_KEY> BASE_URL=https://paygate-vo6w.onrender.com bash demo/run_demo.sh
```

## Routes

"Agent" means an agent key, "admin" the admin key. A missing or wrong key is `401 invalid_api_key`; a disabled agent is `403 agent_disabled`.

| Method | Path | Caller | Purpose |
| --- | --- | --- | --- |
| GET | `/healthz` | none | Liveness |
| POST | `/v1/admin/policies` | admin | Create a policy |
| GET | `/v1/admin/policies` | admin | List policies |
| POST | `/v1/admin/agents` | admin | Create an agent; returns its key once |
| GET | `/v1/admin/agents` | admin | List agents |
| POST | `/v1/admin/agents/{agent_id}/disable` | admin | Disable an agent |
| POST | `/v1/admin/agents/{agent_id}/enable` | admin | Enable an agent |
| POST | `/v1/actions` | agent | Submit an action: policy, approval or execution |
| GET | `/v1/actions/{action_id}` | agent (own), admin | Fetch an action |
| GET | `/v1/actions` | agent (own), admin (all) | List actions |
| GET | `/v1/approvals` | admin | List approvals |
| GET | `/v1/approvals/{approval_id}` | admin | Fetch an approval |
| POST | `/v1/approvals/{approval_id}/approve` | admin | Approve and execute |
| POST | `/v1/approvals/{approval_id}/deny` | admin | Deny |
| GET | `/v1/receipts/{receipt_id}` | agent (own), admin | Fetch a signed receipt |
| POST | `/v1/receipts/verify` | agent, admin | Verify a receipt envelope; names the failing field |
| POST | `/mock/v1/transfers` | upstream key (`X-Upstream-Key`) | Mock transfer; idempotent on `Idempotency-Key` |
| GET | `/mock/v1/transfers/{transfer_id}` | upstream key or admin | Fetch a mock transfer |
| GET | `/mock/v1/_stats` | admin | Mock call counts |
| POST | `/mock/v1/_reset` | admin | Clear mock state |

Console and docs, served without a key (the console asks for the admin key in the browser and holds it in tab memory only):

- `/` redirects to `/ui`; `/docs` is the OpenAPI explorer.
- `/ui`: pending approvals, actions and receipts, filters, per-receipt Verify, a Run demo action button.
- `/ui/actions/{id}`: decision trace, approval record, upstream result, receipt.
- `/ui/receipts/{id}`: signed payload, key id, signature, verify and tamper check.
- `/ui/policies`: policies with caps, threshold, risk ceiling and allowlists.
- `/ui/agents`: agents with key prefix, status and an enable/disable toggle.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `PAYGATE_ADMIN_KEY` | required | Admin bearer key |
| `PAYGATE_DEMO` | off | `1` serves the console a session cookie derived from the admin key, so anyone with the URL is admin. Demo only |
| `UPSTREAM_API_KEY` | required | Upstream credential, read only by `app/executor.py` |
| `PAYGATE_DB_PATH` | `data/paygate.db` | SQLite file (`/app/data/paygate.db` in the image) |
| `UPSTREAM_BASE_URL` | `http://127.0.0.1:8000/mock` | Base URL of the money-moving API; in the container `http://127.0.0.1:$PORT/mock` |
| `APPROVAL_TTL_SECONDS` | `900` | Approval window, 1 to 86400; under 60 is for tests only |
| `PAYGATE_RECEIPT_KEYS` | dev key file | JSON object of key id to 64 hex characters |
| `PAYGATE_RECEIPT_KEY_ID` | `k1` | Key id used for signing; must exist in the key map |
| `PORT` | `8000` | Container only: port uvicorn binds on `0.0.0.0` (`docker/entrypoint.sh`) |

The server refuses to start without `PAYGATE_ADMIN_KEY` and `UPSTREAM_API_KEY`.

## Tests and CI

```bash
pytest -q          # 182 tests
```

`.github/workflows/ci.yml` runs on pushes to `main` and on pull requests:

- `tests`: installs `requirements.txt` on Python 3.12 and runs `pytest -q`.
- `container`: builds the image; runs pytest inside it; checks the image runs as a non-root user; starts the container and waits for the Docker healthcheck to report healthy; runs `demo/run_demo.sh` against it with only the admin key, then a second time against the same database; checks that neither the upstream key nor any `pgk_live_` agent key appears in the container log or demo output.

Dependabot (`.github/dependabot.yml`) checks pip and GitHub Actions weekly.

## Security

Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md), which also lists scope.

## Known limitations

- One shared admin key; there are no per-operator identities.
- SQLite on ephemeral storage on the free Render instance: the database resets on redeploy or sleep.
- No rate limiting.
- No live payment provider; the only upstream is the mock.
- Inside `app/main.py`, request bodies and database rows travel as dicts and `sqlite3.Row`; typed models exist only at the policy boundary (`Policy`, `ActionRequest`, `Decision`).
- The mock upstream keeps its transfers in memory, so `/mock` starts empty after every restart.
- There is no route to edit a policy after creation.

## Roadmap

Not built yet:

- Stripe connector
- Slack approvals
- Organisations and Postgres

## Dependencies

- `fastapi`: HTTP framework for the API and console routes.
- `uvicorn`: ASGI server.
- `pydantic`: v2, installed with fastapi, which uses it; PayGate code does not import it directly.
- `pytest`: test runner.
- `httpx`: needed by FastAPI's `TestClient`; tests only.

Everything else is the standard library.
