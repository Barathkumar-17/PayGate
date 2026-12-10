"""In-process stand-in for the money-moving API, mounted at /mock.

State is in memory on purpose: it is a demo double, and a restart starting from zero is fine.
"""

import hmac
import secrets
import threading
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app import config, executor

router = APIRouter()

_lock = threading.Lock()
_transfers: dict[str, dict[str, Any]] = {}
_by_idempotency_key: dict[str, dict[str, Any]] = {}
_calls = 0


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code}}, status_code=status)


def _bearer(request: Request) -> str:
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    return key.strip() if scheme.lower() == "bearer" else ""


def _is_admin(request: Request) -> bool:
    if hmac.compare_digest(_bearer(request).encode("utf-8"), config.ADMIN_KEY.encode("utf-8")):
        return True
    # The demo console reads _stats with its session cookie, the same rule app.main applies.
    if config.DEMO_MODE and not request.headers.get("authorization"):
        from app.main import DEMO_COOKIE, demo_token  # deferred: app.main imports this module

        cookie = request.cookies.get(DEMO_COOKIE, "")
        return hmac.compare_digest(cookie.encode("utf-8"), demo_token().encode("utf-8"))
    return False


def _has_upstream_key(request: Request) -> bool:
    return executor.is_upstream_key(request.headers.get("x-upstream-key", ""))


@router.post("/v1/transfers")
async def create_transfer(request: Request) -> JSONResponse:
    global _calls
    if not _has_upstream_key(request):
        return _error(401, "upstream_auth_required")
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "upstream_bad_request")
    amount = body.get("amount_cents") if isinstance(body, dict) else None
    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
        return _error(400, "upstream_bad_request")

    idempotency_key = request.headers.get("idempotency-key")
    with _lock:
        if idempotency_key and idempotency_key in _by_idempotency_key:
            return JSONResponse(_by_idempotency_key[idempotency_key], status_code=201)
        _calls += 1
        if body.get("payee") == "acct_fail":
            return _error(500, "upstream_internal")
        transfer = {
            "transfer_id": f"tr_{secrets.token_hex(6)}",
            "status": "settled",
            "amount_cents": amount,
            "currency": body.get("currency"),
            "payee": body.get("payee"),
            "settled_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        _transfers[transfer["transfer_id"]] = transfer
        if idempotency_key:
            _by_idempotency_key[idempotency_key] = transfer
    return JSONResponse(transfer, status_code=201)


@router.get("/v1/transfers/{transfer_id}")
def get_transfer(transfer_id: str, request: Request) -> JSONResponse:
    if not (_is_admin(request) or _has_upstream_key(request)):
        return _error(401, "upstream_auth_required")
    with _lock:
        transfer = _transfers.get(transfer_id)
    if transfer is None:
        return _error(404, "not_found")
    return JSONResponse(transfer)


@router.get("/v1/_stats")
def stats(request: Request) -> JSONResponse:
    if not _is_admin(request):
        return _error(401, "upstream_auth_required")
    with _lock:
        return JSONResponse({"calls": _calls, "transfers": len(_transfers)})


@router.post("/v1/_reset")
def reset(request: Request) -> JSONResponse:
    global _calls
    if not _is_admin(request):
        return _error(401, "upstream_auth_required")
    with _lock:
        _transfers.clear()
        _by_idempotency_key.clear()
        _calls = 0
    return JSONResponse({"calls": 0, "transfers": 0})
