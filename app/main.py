import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import config, store

AGENT_KEY_PATTERN = re.compile(r"^pgk_live_[0-9a-f]{32}$")
AGENT_KEY_PREFIX_LEN = 17
CURRENCY_PATTERN = re.compile(r"^[A-Z]{3}$")
RISK_TIERS = ("low", "medium", "high")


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


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    store.init_db(config.DB_PATH)
    yield


app = FastAPI(title="PayGate", version="1", lifespan=lifespan)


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
async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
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


def authenticate(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Principal:
    header = request.headers.get("authorization", "")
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
        # The prefix index is UNIQUE; one regeneration turns a freak collision into a non-event.
        for attempt in range(2):
            api_key = "pgk_live_" + secrets.token_hex(16)
            try:
                agent_id = store.insert_agent(
                    conn, name, policy_id, api_key[:AGENT_KEY_PREFIX_LEN], _hash_key(api_key), now
                )
                break
            except sqlite3.IntegrityError:
                if attempt == 1:
                    raise
    agent = store.get_agent(conn, agent_id)
    return {**_agent_view(agent), "api_key": api_key}


@app.get("/v1/admin/agents")
def list_agents(
    _: Principal = Depends(require_admin), conn: sqlite3.Connection = Depends(get_conn)
) -> dict[str, Any]:
    return {"agents": [_agent_view(agent) for agent in store.list_agents(conn)]}
