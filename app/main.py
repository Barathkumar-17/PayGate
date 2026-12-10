import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException


from app import approvals, config, executor, mock_upstream, policy, receipts, store, ui
from app.log import action_event as log_event
from app.log import event as log_plain

AGENT_KEY_PATTERN = re.compile(r"^pgk_live_[0-9a-f]{32}$")
AGENT_KEY_PREFIX_LEN = 17
CURRENCY_PATTERN = re.compile(r"^[A-Z]{3}$")
RISK_TIERS = ("low", "medium", "high")
CLIENT_ACTION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
ACTION_REQUEST_FIELDS = {
    "client_action_id",
    "endpoint",
    "payee",
    "amount_cents",
    "currency",
    "risk_tier",
    "metadata",
}
MAX_AMOUNT_CENTS = 100_000_000
MAX_METADATA_BYTES = 2048
MAX_METADATA_KEYS = 20
ACTION_STATES = (
    "requested",
    "allowed",
    "denied",
    "awaiting_approval",
    "approved",
    "executed",
    "failed",
    "expired",
)
POLL_RETRY_AFTER_MS = 2000
DECISION_STATE = {"allow": "allowed", "deny": "denied", "allow_with_approval": "awaiting_approval"}


# ---------------------------------------------------------------- errors


class ApiError(Exception):
    def __init__(
        self, status: int, code: str, message: str, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def error_body(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": details or {}}}


def invalid(field: str, message: str) -> ApiError:
    return ApiError(422, "validation_error", message, {"field": field})


def bad_request(message: str, field: str | None = None) -> ApiError:
    return ApiError(400, "invalid_request", message, {"field": field} if field else {})


SWEEP_INTERVAL_SECONDS: float = 5.0


def run_expiry_sweep(conn: sqlite3.Connection) -> list[str]:
    now = store.fmt_time(store.utcnow())
    with store.transaction(conn):
        expired = approvals.expire_overdue(conn, now)
    for action_id in expired:
        log_event("action_expired", action_id, "expired")
    return expired


def _sweep_once() -> None:
    conn = store.connect(config.DB_PATH)
    try:
        run_expiry_sweep(conn)
    finally:
        conn.close()


async def _sweep_forever() -> None:
    # Backstop for held actions nobody reads; the lazy sweep covers everything a request touches.
    while True:
        await asyncio.sleep(SWEEP_INTERVAL_SECONDS)
        try:
            await asyncio.to_thread(_sweep_once)
        except sqlite3.Error as exc:
            log_plain("sweep_failed", logging.WARNING, error=type(exc).__name__)


RECOVERY_STALE_SECONDS = 60


def recover_at_startup() -> None:
    now_dt = store.utcnow()
    now = store.fmt_time(now_dt)
    stale_before = store.fmt_time(now_dt - timedelta(seconds=RECOVERY_STALE_SECONDS))
    conn = store.connect(config.DB_PATH)
    try:
        with store.transaction(conn):
            failed = store.recover_interrupted(conn, now, stale_before)
            for action_id in failed:
                # An interrupted first request never stored its response; give replays the
                # same failure body a live upstream failure would have produced.
                store.store_response_if_missing(
                    conn,
                    action_id,
                    502,
                    error_body(
                        "upstream_error",
                        "the money-moving API did not settle the transfer",
                        {"action_id": action_id},
                    ),
                )
    finally:
        conn.close()
    for action_id in failed:
        log_event("action_recovered", action_id, "failed")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    store.init_db(config.DB_PATH)
    recover_at_startup()
    app.state.sweep_task = asyncio.create_task(_sweep_forever())
    try:
        yield
    finally:
        app.state.sweep_task.cancel()
        try:
            await app.state.sweep_task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="PayGate", version="1", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=500)
app.include_router(mock_upstream.router, prefix="/mock")
app.include_router(ui.router)


@app.exception_handler(ApiError)
async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(error_body(exc.code, exc.message, exc.details), status_code=exc.status)


@app.exception_handler(StarletteHTTPException)
async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
    if exc.status_code == 405:
        return JSONResponse(error_body("method_not_allowed", "method not allowed"), status_code=405)
    return JSONResponse(error_body("not_found", "not found"), status_code=404)


@app.exception_handler(RequestValidationError)
async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    # Bodies are parsed by hand; this only fires for path or query parameters.
    errors = exc.errors()
    field = str(errors[0]["loc"][-1]) if errors else ""
    return JSONResponse(
        error_body("validation_error", "invalid parameter", {"field": field}), status_code=422
    )


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
    # The body stays generic; the log keeps the error type and path for whoever is on call.
    log_plain(
        "internal_error",
        logging.ERROR,
        error=type(exc).__name__,
        method=request.method,
        path=request.url.path,
    )
    return JSONResponse(error_body("internal_error", "internal error"), status_code=500)


# ---------------------------------------------------------------- dependencies


def get_conn() -> Iterator[sqlite3.Connection]:
    conn = store.connect(config.DB_PATH)
    try:
        yield conn
    finally:
        conn.close()


@dataclass(frozen=True)
class Principal:
    kind: str  # "admin" or "agent"
    agent: sqlite3.Row | None = None


def _hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


DEMO_COOKIE = "paygate_demo"


def demo_token() -> str:
    """Session token for demo mode: a keyed hash, so the cookie never carries the admin key."""
    return hmac.new(
        config.ADMIN_KEY.encode("utf-8"), b"paygate-demo-session-v1", hashlib.sha256
    ).hexdigest()


def authenticate(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Principal:
    header = request.headers.get("authorization", "")
    # Only a request with no Authorization header at all may fall back to the demo cookie, so a
    # wrong bearer still fails closed.
    if not header and config.DEMO_MODE:
        cookie = request.cookies.get(DEMO_COOKIE, "")
        if hmac.compare_digest(cookie.encode("utf-8"), demo_token().encode("utf-8")):
            return Principal("admin")
    scheme, _, key = header.partition(" ")
    key = key.strip()
    if scheme.lower() != "bearer" or not key:
        raise ApiError(401, "invalid_api_key", "missing or invalid API key")
    if hmac.compare_digest(key.encode("utf-8"), config.ADMIN_KEY.encode("utf-8")):
        return Principal("admin")
    if AGENT_KEY_PATTERN.match(key):
        agent = store.find_agent_by_prefix(conn, key[:AGENT_KEY_PREFIX_LEN])
        if agent is not None and hmac.compare_digest(agent["api_key_hash"], _hash_key(key)):
            if agent["status"] != "active":
                raise ApiError(403, "agent_disabled", "agent is disabled")
            return Principal("agent", agent)
    raise ApiError(401, "invalid_api_key", "missing or invalid API key")


def swept_conn(conn: sqlite3.Connection = Depends(get_conn)) -> sqlite3.Connection:
    """Every request that reads or writes actions or approvals sees expiry already applied, so a
    read can never show a live-looking approval whose window has closed."""
    run_expiry_sweep(conn)
    return conn


def require_agent(principal: Principal = Depends(authenticate)) -> Principal:
    if principal.kind != "agent":
        raise ApiError(403, "forbidden_scope", "this key cannot call this path")
    return principal


def require_admin(principal: Principal = Depends(authenticate)) -> Principal:
    if principal.kind != "admin":
        raise ApiError(403, "forbidden_scope", "this key cannot call this path")
    return principal


async def json_body(request: Request) -> Any:
    raw = await request.body()
    try:
        return json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise bad_request("request body is not valid JSON") from None


# ---------------------------------------------------------------- field validation


def require_object(body: Any, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise bad_request("request body must be a JSON object")
    for name in body:
        if name not in allowed:
            raise bad_request(f"unknown field {name}", field=name)
    return body


def take_str(
    body: dict[str, Any],
    name: str,
    *,
    required: bool = True,
    min_len: int = 1,
    max_len: int = 10_000,
    pattern: re.Pattern[str] | None = None,
    choices: tuple[str, ...] | None = None,
) -> str | None:
    if name not in body:
        if required:
            raise invalid(name, f"{name} is required")
        return None
    value = body[name]
    if not isinstance(value, str):
        raise bad_request(f"{name} must be a string", field=name)
    if not min_len <= len(value) <= max_len:
        raise invalid(name, f"{name} must be {min_len} to {max_len} characters")
    if pattern is not None and not pattern.match(value):
        raise invalid(name, f"{name} has an invalid format")
    if choices is not None and value not in choices:
        raise invalid(name, f"{name} must be one of {', '.join(choices)}")
    return value


def take_int(
    body: dict[str, Any],
    name: str,
    *,
    required: bool = True,
    minimum: int | None = None,
    maximum: int | None = None,
    type_error_status: int = 400,
) -> int | None:
    if name not in body:
        if required:
            raise invalid(name, f"{name} is required")
        return None
    value = body[name]
    # bool is an int subclass in Python, and money must never arrive as true/false.
    if isinstance(value, bool) or not isinstance(value, int):
        if type_error_status == 422:
            raise invalid(name, f"{name} must be an integer")
        raise bad_request(f"{name} must be an integer", field=name)
    if minimum is not None and value < minimum:
        raise invalid(name, f"{name} must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise invalid(name, f"{name} must be at most {maximum}")
    return value


def take_str_list(body: dict[str, Any], name: str, *, required: bool = True) -> list[str] | None:
    if name not in body:
        if required:
            raise invalid(name, f"{name} is required")
        return None
    value = body[name]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise bad_request(f"{name} must be an array of strings", field=name)
    return value


# ---------------------------------------------------------------- health


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "version": "1"}


# ---------------------------------------------------------------- admin

POLICY_REQUEST_FIELDS = {
    "name",
    "currency",
    "max_amount_cents",
    "window_cap_cents",
    "window_seconds",
    "require_approval_above_cents",
    "max_risk_tier",
    "endpoint_allowlist",
    "payee_allowlist",
}


def _policy_view(policy: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": policy["id"],
        "name": policy["name"],
        "currency": policy["currency"],
        "max_amount_cents": policy["max_amount_cents"],
        "window_cap_cents": policy["window_cap_cents"],
        "window_seconds": policy["window_seconds"],
        "require_approval_above_cents": policy["require_approval_above_cents"],
        "max_risk_tier": policy["max_risk_tier"],
        "endpoint_allowlist": policy["endpoint_allowlist"],
        "payee_allowlist": policy["payee_allowlist"],
        "enabled": policy["enabled"],
        "created_at": policy["created_at"],
        "updated_at": policy["updated_at"],
    }


def _agent_view(agent: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": agent["id"],
        "name": agent["name"],
        "policy_id": agent["policy_id"],
        "status": agent["status"],
        # Only the hex after the fixed scheme: the stored prefix is never echoed key-shaped.
        "key_prefix_hex": agent["api_key_prefix"][len("pgk_live_"):],
        "last_action_at": agent["last_action_at"],
        "created_at": agent["created_at"],
    }


@app.post("/v1/admin/policies", status_code=201)
def create_policy(
    _: Principal = Depends(require_admin),
    body: Any = Depends(json_body),
    conn: sqlite3.Connection = Depends(get_conn),
) -> dict[str, Any]:
    body = require_object(body, POLICY_REQUEST_FIELDS)
    fields = {
        "name": take_str(body, "name", max_len=128),
        "currency": take_str(body, "currency", required=False, pattern=CURRENCY_PATTERN) or "USD",
        "max_amount_cents": take_int(body, "max_amount_cents", minimum=1),
        "window_cap_cents": take_int(body, "window_cap_cents", minimum=1),
        "window_seconds": take_int(body, "window_seconds", minimum=60, maximum=2592000),
        "require_approval_above_cents": take_int(body, "require_approval_above_cents", minimum=0),
        "max_risk_tier": take_str(body, "max_risk_tier", choices=RISK_TIERS),
        "endpoint_allowlist": take_str_list(body, "endpoint_allowlist"),
        "payee_allowlist": take_str_list(body, "payee_allowlist"),
    }
    now = store.fmt_time(store.utcnow())
    try:
        with store.transaction(conn):
            policy_id = store.insert_policy(conn, fields, now)
    except sqlite3.IntegrityError:
        raise ApiError(409, "state_conflict", "a policy with this name already exists") from None
    policy = store.get_policy(conn, policy_id)
    assert policy is not None
    return _policy_view(policy)


def issue_agent(
    conn: sqlite3.Connection, name: str, policy_id: str | None, now: str
) -> tuple[str, str]:
    """Create an agent and its key. The key is returned to the caller once and only its
    prefix and hash are stored. Caller holds the transaction."""

    def insert(api_key: str) -> str:
        return store.insert_agent(
            conn, name, policy_id, api_key[:AGENT_KEY_PREFIX_LEN], _hash_key(api_key), now
        )

    api_key = "pgk_live_" + secrets.token_hex(16)
    try:
        return insert(api_key), api_key
    except sqlite3.IntegrityError:
        if store.agent_name_taken(conn, name):
            raise
    # The prefix index is UNIQUE; one regeneration turns a freak collision into a non-event.
    api_key = "pgk_live_" + secrets.token_hex(16)
    return insert(api_key), api_key


@app.post("/v1/admin/agents", status_code=201)
def create_agent(
    _: Principal = Depends(require_admin),
    body: Any = Depends(json_body),
    conn: sqlite3.Connection = Depends(get_conn),
) -> dict[str, Any]:
    body = require_object(body, {"name", "policy_id"})
    name = take_str(body, "name", max_len=64)
    policy_id = body.get("policy_id")
    if policy_id is not None and not isinstance(policy_id, str):
        raise bad_request("policy_id must be a string or null", field="policy_id")
    now = store.fmt_time(store.utcnow())
    with store.transaction(conn):
        if policy_id is not None and store.get_policy(conn, policy_id) is None:
            raise ApiError(404, "not_found", "policy not found")
        if store.agent_name_taken(conn, name):
            raise ApiError(409, "state_conflict", "an agent with this name already exists")
        agent_id, api_key = issue_agent(conn, name, policy_id, now)
    agent = store.get_agent_with_activity(conn, agent_id)
    return {**_agent_view(agent), "api_key": api_key}


@app.get("/v1/admin/agents")
def list_agents(
    _: Principal = Depends(require_admin), conn: sqlite3.Connection = Depends(get_conn)
) -> dict[str, Any]:
    return {"agents": [_agent_view(agent) for agent in store.list_agents(conn)]}


@app.get("/v1/admin/policies")
def list_policies(
    _: Principal = Depends(require_admin), conn: sqlite3.Connection = Depends(get_conn)
) -> dict[str, Any]:
    return {"policies": [_policy_view(policy) for policy in store.list_policies(conn)]}


def _set_agent_status(conn: sqlite3.Connection, agent_id: str, status: str) -> dict[str, Any]:
    now = store.fmt_time(store.utcnow())
    with store.transaction(conn):
        if not store.set_agent_status(conn, agent_id, status, now):
            raise ApiError(404, "not_found", "agent not found")
    agent = store.get_agent_with_activity(conn, agent_id)
    assert agent is not None
    return _agent_view(agent)


@app.post("/v1/admin/agents/{agent_id}/disable")
def disable_agent(
    agent_id: str,
    _: Principal = Depends(require_admin),
    conn: sqlite3.Connection = Depends(get_conn),
) -> dict[str, Any]:
    return _set_agent_status(conn, agent_id, "disabled")


@app.post("/v1/admin/agents/{agent_id}/enable")
def enable_agent(
    agent_id: str,
    _: Principal = Depends(require_admin),
    conn: sqlite3.Connection = Depends(get_conn),
) -> dict[str, Any]:
    return _set_agent_status(conn, agent_id, "active")


# ---------------------------------------------------------------- actions


def json_response(status: int, body: dict[str, Any], headers: dict[str, str] | None = None) -> Response:
    """Every action response goes out as canonical JSON, so a replay of the stored bytes is
    byte-identical to the first response."""
    return Response(
        store.canonical_json(body).encode("utf-8"),
        status_code=status,
        media_type="application/json",
        headers=headers,
    )


def parse_action_request(body: Any) -> dict[str, Any]:
    body = require_object(body, ACTION_REQUEST_FIELDS)
    fields: dict[str, Any] = {
        "client_action_id": take_str(
            body, "client_action_id", min_len=8, max_len=128, pattern=CLIENT_ACTION_ID_PATTERN
        ),
        "endpoint": take_str(body, "endpoint", max_len=256),
        "payee": take_str(body, "payee", max_len=64),
        "amount_cents": take_int(
            body, "amount_cents", minimum=1, maximum=MAX_AMOUNT_CENTS, type_error_status=422
        ),
        "currency": take_str(body, "currency", pattern=CURRENCY_PATTERN),
        "risk_tier": take_str(body, "risk_tier", choices=RISK_TIERS),
    }
    metadata = body.get("metadata", {})
    if not isinstance(metadata, dict):
        raise bad_request("metadata must be an object", field="metadata")
    metadata_json = store.canonical_json(metadata)
    if len(metadata_json.encode("utf-8")) > MAX_METADATA_BYTES:
        raise invalid("metadata", f"metadata must be at most {MAX_METADATA_BYTES} bytes")
    if len(metadata) > MAX_METADATA_KEYS:
        raise invalid("metadata", f"metadata must have at most {MAX_METADATA_KEYS} keys")
    fields["metadata_json"] = metadata_json
    return fields


def to_policy(row: dict[str, Any] | None) -> policy.Policy | None:
    if row is None:
        return None
    return policy.Policy(
        id=row["id"],
        currency=row["currency"],
        max_amount_cents=row["max_amount_cents"],
        window_cap_cents=row["window_cap_cents"],
        window_seconds=row["window_seconds"],
        require_approval_above_cents=row["require_approval_above_cents"],
        max_risk_tier=row["max_risk_tier"],
        endpoint_allowlist=tuple(row["endpoint_allowlist"]),
        payee_allowlist=tuple(row["payee_allowlist"]),
        enabled=row["enabled"],
    )


def decision_view(decision: policy.Decision, evaluated_at: str) -> dict[str, Any]:
    view: dict[str, Any] = {
        "allowed": decision.outcome != "deny",
        "reason_code": decision.reason_code,
        "rule": decision.rule,
    }
    if decision.outcome == "deny":
        view["message"] = decision.message
    view["evaluated_at"] = evaluated_at
    return view


def execution_view(action: sqlite3.Row) -> dict[str, Any] | None:
    if action["executed_at"] is None:
        return None
    return {
        "upstream_status": action["upstream_status"],
        "upstream_ref": action["upstream_ref"],
        "executed_at": action["executed_at"],
    }


def approval_view(approval: sqlite3.Row | None) -> dict[str, Any] | None:
    if approval is None:
        return None
    return {
        "id": approval["id"],
        "status": approval["status"],
        "expires_at": approval["expires_at"],
        "reasons": json.loads(approval["reasons_json"]),
    }


def receipt_view(receipt_id: str | None) -> dict[str, str] | None:
    if receipt_id is None:
        return None
    return {"id": receipt_id, "url": f"/v1/receipts/{receipt_id}"}


def action_view(
    action: sqlite3.Row,
    decision: dict[str, Any],
    approval: sqlite3.Row | None = None,
    receipt_id: str | None = None,
) -> dict[str, Any]:
    view = {
        "id": action["id"],
        "client_action_id": action["client_action_id"],
        "state": action["state"],
        "agent_id": action["agent_id"],
        "policy_id": action["policy_id"],
        "endpoint": action["endpoint"],
        "payee": action["payee"],
        "amount_cents": action["amount_cents"],
        "currency": action["currency"],
        "risk_tier": action["risk_tier"],
        "decision": decision,
        "approval": approval_view(approval),
        "execution": execution_view(action),
        "receipt": receipt_view(receipt_id),
        "created_at": action["created_at"],
        "expires_at": action["expires_at"],
    }
    if action["state"] == "failed":
        view["failure_reason"] = action["failure_reason"]
    return view


def run_execution(
    conn: sqlite3.Connection,
    action_id: str,
    from_state: str,
    decision: dict[str, Any],
    *,
    first_response: bool,
) -> tuple[int, dict[str, Any]]:
    """One upstream call for a committed `allowed` or `approved` action, then the final state.

    The call happens outside any transaction; the result is applied with a conditional update
    so a second writer can never move the action twice.
    """
    action = store.get_action(conn, action_id)
    result = executor.execute(action)
    now = store.fmt_time(store.utcnow())
    with store.transaction(conn):
        if result.settled:
            moved = store.transition(
                conn,
                action_id,
                from_state,
                "executed",
                now,
                upstream_status=result.status,
                upstream_ref=result.ref,
                executed_at=now,
            )
        else:
            moved = store.transition(
                conn,
                action_id,
                from_state,
                "failed",
                now,
                upstream_status=result.status,
                failure_reason=result.outcome,
            )
        if moved != 1:
            raise ApiError(409, "state_conflict", "action changed state during execution")
        action = store.get_action(conn, action_id)
        approval = approvals.get(conn, action["approval_id"]) if action["approval_id"] else None
        receipt_id = None
        if result.settled:
            # Same transaction as the move to executed: there is no executed without a receipt.
            agent = store.get_agent(conn, action["agent_id"])
            receipt_id = receipts.issue(conn, action, agent["name"], approval, now)
        if not first_response:
            # After a human decision the caller gets the action object; the stored first
            # response (the awaiting_approval body) stays what a replay returns.
            status, body = 200, action_view(action, decision, approval, receipt_id)
        elif result.settled:
            status, body = 201, action_view(action, decision, approval, receipt_id)
        else:
            status, body = 502, error_body(
                "upstream_error",
                "the money-moving API did not settle the transfer",
                {"action_id": action_id},
            )
        if first_response:
            store.store_response(conn, action_id, status, body)
    log_event("action_" + action["state"], action_id, action["state"])
    return status, body


def replay_existing(existing: sqlite3.Row, request_hash: str) -> Response:
    """The idempotency contract: same key and body replays, anything else is 409."""
    if existing["request_hash"] != request_hash:
        raise ApiError(
            409,
            "idempotency_conflict",
            "client_action_id already used with a different request body",
            {"action_id": existing["id"]},
        )
    if existing["response_status"] == 0:
        raise ApiError(
            409,
            "state_conflict",
            "the first request with this client_action_id is still in flight",
            {"action_id": existing["id"], "retry_after_ms": 250},
        )
    return Response(
        existing["response_body_json"].encode("utf-8"),
        status_code=existing["response_status"],
        media_type="application/json",
        headers={"X-Idempotent-Replay": "true"},
    )


@app.post("/v1/actions")
def create_action(
    principal: Principal = Depends(require_agent),
    body: Any = Depends(json_body),
    conn: sqlite3.Connection = Depends(swept_conn),
) -> Response:
    agent = principal.agent
    assert agent is not None
    fields = parse_action_request(body)
    request_hash = hashlib.sha256(store.canonical_json(body).encode("utf-8")).hexdigest()
    existing = store.get_action_by_client_id(conn, agent["id"], fields["client_action_id"])
    if existing is not None:
        return replay_existing(existing, request_hash)

    now_dt = store.utcnow()
    now = store.fmt_time(now_dt)
    try:
        return decide_new_action(conn, agent, fields, request_hash, now_dt, now)
    except sqlite3.IntegrityError:
        # Lost the race on uq_actions_agent_client: the winner's row is the action.
        existing = store.get_action_by_client_id(conn, agent["id"], fields["client_action_id"])
        if existing is None:
            raise
        return replay_existing(existing, request_hash)


def decide_new_action(
    conn: sqlite3.Connection,
    agent: sqlite3.Row,
    fields: dict[str, Any],
    request_hash: str,
    now_dt: Any,
    now: str,
) -> Response:
    with store.transaction(conn):
        policy_id = agent["policy_id"]
        active_policy = to_policy(store.get_policy(conn, policy_id) if policy_id else None)
        reserved = 0
        if active_policy is not None:
            window_start = store.fmt_time(now_dt - timedelta(seconds=active_policy.window_seconds))
            reserved = store.reserved_cents(conn, agent["id"], window_start)
        action_id = store.insert_action(
            conn,
            {
                **fields,
                "agent_id": agent["id"],
                "policy_id": policy_id,
                "request_hash": request_hash,
            },
            now,
        )
        decision = policy.evaluate(
            active_policy,
            policy.ActionRequest(
                endpoint=fields["endpoint"],
                payee=fields["payee"],
                amount_cents=fields["amount_cents"],
                currency=fields["currency"],
                risk_tier=fields["risk_tier"],
            ),
            reserved,
            now_dt,
        )
        extra: dict[str, Any] = {}
        approval = None
        if decision.outcome == "allow_with_approval":
            expires_at = store.fmt_time(now_dt + timedelta(seconds=config.APPROVAL_TTL_SECONDS))
            approval_id = approvals.create(conn, action_id, decision.reasons, now, expires_at)
            approval = approvals.get(conn, approval_id)
            extra = {"approval_id": approval_id, "expires_at": expires_at}
        store.transition(
            conn,
            action_id,
            "requested",
            DECISION_STATE[decision.outcome],
            now,
            reason_code=decision.reason_code,
            decided_at=now,
            **extra,
        )
        action = store.get_action(conn, action_id)
        response = action_view(action, decision_view(decision, now), approval)
        # An allowed action's first response is the execution result, stored after the call.
        if action["state"] != "allowed":
            store.store_response(conn, action_id, 201, response)
    log_event("action_decided", action_id, action["state"], reason_code=decision.reason_code)
    if action["state"] != "allowed":
        return json_response(201, response)
    status, response = run_execution(
        conn, action_id, "allowed", response["decision"], first_response=True
    )
    return json_response(status, response)


# ---------------------------------------------------------------- approvals

APPROVAL_STATUSES = ("pending", "approved", "denied", "expired")


def _approval_entry(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "status": row["status"],
        "action": {
            "id": row["action_id"],
            "client_action_id": row["client_action_id"],
            "agent_id": row["agent_id"],
            "agent_name": row["agent_name"],
            "endpoint": row["endpoint"],
            "payee": row["payee"],
            "amount_cents": row["amount_cents"],
            "currency": row["currency"],
            "risk_tier": row["risk_tier"],
        },
        "summary": approvals.summary(row),
        "reasons": json.loads(row["reasons_json"]),
        "requested_at": row["requested_at"],
        "expires_at": row["expires_at"],
        "approve_url": f"/v1/approvals/{row['id']}/approve",
        "deny_url": f"/v1/approvals/{row['id']}/deny",
    }


@app.get("/v1/approvals")
def list_approvals(
    status: str = "pending",
    limit: int = 20,
    _: Principal = Depends(require_admin),
    conn: sqlite3.Connection = Depends(swept_conn),
) -> dict[str, Any]:
    if status not in APPROVAL_STATUSES:
        raise invalid("status", f"status must be one of {', '.join(APPROVAL_STATUSES)}")
    if not 1 <= limit <= 100:
        raise invalid("limit", "limit must be 1 to 100")
    return {
        "approvals": [
            _approval_entry(row) for row in approvals.list_with_actions(conn, status, limit)
        ]
    }


@app.get("/v1/approvals/{approval_id}")
def get_approval(
    approval_id: str,
    _: Principal = Depends(require_admin),
    conn: sqlite3.Connection = Depends(swept_conn),
) -> dict[str, Any]:
    row = approvals.get_with_action(conn, approval_id)
    if row is None:
        raise ApiError(404, "not_found", "approval not found")
    return {
        **_approval_entry(row),
        "decided_by": row["decided_by"],
        "decided_at": row["decided_at"],
        "decision_note": row["decision_note"],
    }


def parse_decision_body(body: Any) -> tuple[str, str | None]:
    body = require_object(body, {"decided_by", "note"})
    decided_by = take_str(body, "decided_by", max_len=64)
    note = take_str(body, "note", required=False, min_len=0, max_len=280)
    return decided_by, note


def stored_decision(action: sqlite3.Row) -> dict[str, Any]:
    """A decision is never re-evaluated: the one in the first response is the decision.

    Two first responses carry no decision object: an allowed action still executing, and
    the 502 of an allowed action whose upstream call failed. Both were plain allows."""
    first = json.loads(action["response_body_json"])
    if "decision" in first:
        return first["decision"]
    return {
        "allowed": True,
        "reason_code": "ok",
        "rule": "allow",
        "evaluated_at": action["decided_at"],
    }


def current_view(conn: sqlite3.Connection, action: sqlite3.Row) -> dict[str, Any]:
    approval = approvals.get(conn, action["approval_id"]) if action["approval_id"] else None
    view = action_view(
        action,
        stored_decision(action),
        approval,
        store.receipt_id_for_action(conn, action["id"]),
    )
    if action["state"] == "awaiting_approval":
        view["retry_after_ms"] = POLL_RETRY_AFTER_MS
    return view


def decide_approval(
    conn: sqlite3.Connection, approval_id: str, verdict: str, decided_by: str, note: str | None
) -> sqlite3.Row:
    """Approve and deny share these steps, in one transaction. Returns the
    action row after its conditional update."""
    now = store.fmt_time(store.utcnow())
    action: sqlite3.Row | None = None
    with store.transaction(conn):
        approval = approvals.get(conn, approval_id)
        if approval is None:
            raise ApiError(404, "not_found", "approval not found")
        if approval["status"] != "pending":
            raise not_pending(approval["status"])
        if now >= approval["expires_at"]:
            # The window closed after this request's sweep. The expiry must commit, so the
            # refusal is raised only once the transaction is closed.
            approvals.expire_overdue(conn, now)
        elif not approvals.decide(conn, approval_id, verdict, now, decided_by, note):
            current = approvals.get(conn, approval_id)
            raise not_pending(current["status"] if current else "unknown")
        else:
            action = _apply_verdict(conn, approval["action_id"], verdict, now)
    if action is None:
        raise not_pending("expired")
    log_event("approval_" + verdict, action["id"], action["state"])
    return action


def not_pending(status: str) -> ApiError:
    return ApiError(409, "approval_not_pending", "approval is not pending", {"status": status})


def _apply_verdict(
    conn: sqlite3.Connection, action_id: str, verdict: str, now: str
) -> sqlite3.Row:
    fields: dict[str, Any] = {"decided_at": now}
    if verdict == "denied":
        fields["reason_code"] = "approval_denied"
    moved = store.transition(conn, action_id, "awaiting_approval", verdict, now, **fields)
    if moved != 1:
        raise ApiError(409, "state_conflict", "action is no longer awaiting approval")
    return store.get_action(conn, action_id)


@app.post("/v1/approvals/{approval_id}/approve")
def approve(
    approval_id: str,
    _: Principal = Depends(require_admin),
    body: Any = Depends(json_body),
    conn: sqlite3.Connection = Depends(swept_conn),
) -> Response:
    decided_by, note = parse_decision_body(body)
    action = decide_approval(conn, approval_id, "approved", decided_by, note)
    status, response = run_execution(
        conn, action["id"], "approved", stored_decision(action), first_response=False
    )
    return json_response(status, response)


@app.post("/v1/approvals/{approval_id}/deny")
def deny(
    approval_id: str,
    _: Principal = Depends(require_admin),
    body: Any = Depends(json_body),
    conn: sqlite3.Connection = Depends(swept_conn),
) -> Response:
    decided_by, note = parse_decision_body(body)
    action = decide_approval(conn, approval_id, "denied", decided_by, note)
    approval = approvals.get(conn, approval_id)
    return json_response(200, action_view(action, stored_decision(action), approval))


# ---------------------------------------------------------------- receipts


@app.get("/v1/receipts/{receipt_id}")
def get_receipt(
    receipt_id: str,
    principal: Principal = Depends(authenticate),
    conn: sqlite3.Connection = Depends(get_conn),
) -> Response:
    row = store.get_receipt(conn, receipt_id)
    if row is None or (principal.kind == "agent" and row["agent_id"] != principal.agent["id"]):
        raise ApiError(404, "not_found", "receipt not found")
    # Spliced, not re-encoded: the payload goes out as the exact bytes that were signed.
    body = (
        '{"receipt":{"key_id":' + json.dumps(row["key_id"])
        + ',"payload":' + row["payload_json"]
        + ',"signature":' + json.dumps(row["signature"]) + "}}"
    )
    return Response(body.encode("utf-8"), media_type="application/json")


@app.post("/v1/receipts/verify")
def verify_receipt(
    _: Principal = Depends(authenticate),
    body: Any = Depends(json_body),
    conn: sqlite3.Connection = Depends(get_conn),
) -> dict[str, Any]:
    if not isinstance(body, dict) or not isinstance(body.get("receipt"), dict):
        raise bad_request("body must be an object with a receipt object")
    result = receipts.verify(body["receipt"])
    if result["reason"] == "signature_mismatch":
        payload = body["receipt"]["payload"]
        receipt_id = payload.get("receipt_id")
        stored = store.get_receipt(conn, receipt_id) if isinstance(receipt_id, str) else None
        if stored is not None:
            field = receipts.first_differing_field(payload, stored["payload_json"])
            if field is not None:
                result["field"] = field
    return result


# ---------------------------------------------------------------- reads


def _encode_cursor(row: sqlite3.Row) -> str:
    raw = f"{row['created_at']}|{row['row_seq']}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor(cursor: str) -> tuple[str, int]:
    try:
        decoded = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        created_at, _, seq = decoded.partition("|")
        store.parse_time(created_at)
        return created_at, int(seq)
    except (ValueError, UnicodeError, binascii.Error):
        raise invalid("cursor", "cursor is not valid") from None


@app.get("/v1/actions/{action_id}")
def get_action(
    action_id: str,
    principal: Principal = Depends(authenticate),
    conn: sqlite3.Connection = Depends(swept_conn),
) -> Response:
    action = store.get_action(conn, action_id)
    if action is None or (principal.kind == "agent" and action["agent_id"] != principal.agent["id"]):
        raise ApiError(404, "not_found", "action not found")
    return json_response(200, current_view(conn, action))


@app.get("/v1/actions")
def list_actions(
    state: str | None = None,
    limit: int = 20,
    cursor: str | None = None,
    principal: Principal = Depends(authenticate),
    conn: sqlite3.Connection = Depends(swept_conn),
) -> Response:
    """An agent lists its own actions; the admin key lists every agent's, for the operator UI."""
    if state is not None and state not in ACTION_STATES:
        raise invalid("state", f"state must be one of {', '.join(ACTION_STATES)}")
    if not 1 <= limit <= 100:
        raise invalid("limit", "limit must be 1 to 100")
    before = _decode_cursor(cursor) if cursor else None
    agent_id = principal.agent["id"] if principal.agent is not None else None
    rows = store.list_actions(conn, agent_id, state, limit + 1, before)
    page = rows[:limit]
    next_cursor = _encode_cursor(page[-1]) if len(rows) > limit else None
    return json_response(
        200, {"actions": [current_view(conn, row) for row in page], "next_cursor": next_cursor}
    )
