"""Receipt canonicalisation, signing and verification. 06-receipts.md.

The only module that holds the signing keys. They are loaded once at import and never leave
this process: no endpoint, log line, error or receipt contains one.
"""

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
from typing import Any

from app import config, store

DEV_KEY_PATH = os.path.join("data", "dev_receipt.key")
KEY_PATTERN = re.compile(r"^[0-9a-f]{64}$")

PAYLOAD_FIELDS = (
    "receipt_version",
    "receipt_id",
    "action_id",
    "client_action_id",
    "agent_id",
    "agent_name",
    "policy_id",
    "endpoint",
    "payee",
    "amount_cents",
    "currency",
    "risk_tier",
    "policy_reason_code",
    "approved_by",
    "approved_at",
    "upstream_status",
    "upstream_ref",
    "executed_at",
    "issued_at",
    "prev_receipt_hash",
)

logger = logging.getLogger("paygate")


def _parse_keys(raw: str, source: str) -> dict[str, bytes]:
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise config.ConfigError(f"{source} is not valid JSON") from None
    if not isinstance(parsed, dict) or not parsed:
        raise config.ConfigError(f"{source} must be a JSON object of key_id to 64 hex characters")
    keys: dict[str, bytes] = {}
    for key_id, value in parsed.items():
        if not isinstance(value, str) or not KEY_PATTERN.match(value.lower()):
            # Name the key id only; the value itself must never reach an error message.
            raise config.ConfigError(f"{source}: key {key_id!r} must be 64 hex characters")
        keys[key_id] = bytes.fromhex(value)
    return keys


def _load_dev_keys() -> dict[str, bytes]:
    if not os.path.exists(DEV_KEY_PATH):
        os.makedirs(os.path.dirname(DEV_KEY_PATH), exist_ok=True)
        fd = os.open(DEV_KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"k1": secrets.token_hex(32)}, handle)
        logger.info(json.dumps({"event": "receipt_key_generated", "path": "data/dev_receipt.key"}))
    with open(DEV_KEY_PATH, encoding="utf-8") as handle:
        return _parse_keys(handle.read(), DEV_KEY_PATH)


_KEYS: dict[str, bytes] = (
    _parse_keys(config.RECEIPT_KEYS_JSON, "PAYGATE_RECEIPT_KEYS")
    if config.RECEIPT_KEYS_JSON
    else _load_dev_keys()
)
ACTIVE_KEY_ID: str = config.RECEIPT_KEY_ID
if ACTIVE_KEY_ID not in _KEYS:
    raise config.ConfigError(
        f"PAYGATE_RECEIPT_KEY_ID {ACTIVE_KEY_ID!r} is not a key id in the receipt key map"
    )


def canonical(payload: dict[str, Any]) -> bytes:
    return store.canonical_json(payload).encode("utf-8")


def _sign_bytes(key_id: str, data: bytes) -> str:
    return hmac.new(_KEYS[key_id], data, hashlib.sha256).hexdigest()


def issue(
    conn: sqlite3.Connection,
    action: sqlite3.Row,
    agent_name: str,
    approval: sqlite3.Row | None,
    now: str,
) -> str:
    """Sign and insert the receipt for an executed action. Caller holds the transaction that
    moved the action to `executed`, so the state change and the receipt commit together."""
    previous = conn.execute(
        "SELECT payload_json FROM receipts WHERE agent_id = ? ORDER BY seq DESC LIMIT 1",
        (action["agent_id"],),
    ).fetchone()
    prev_hash = (
        hashlib.sha256(previous["payload_json"].encode("utf-8")).hexdigest() if previous else None
    )
    receipt_id = store.new_id("rcp")
    payload = {
        "receipt_version": "1",
        "receipt_id": receipt_id,
        "action_id": action["id"],
        "client_action_id": action["client_action_id"],
        "agent_id": action["agent_id"],
        "agent_name": agent_name,
        "policy_id": action["policy_id"],
        "endpoint": action["endpoint"],
        "payee": action["payee"],
        "amount_cents": action["amount_cents"],
        "currency": action["currency"],
        "risk_tier": action["risk_tier"],
        "policy_reason_code": action["reason_code"],
        "approved_by": approval["decided_by"] if approval else None,
        "approved_at": approval["decided_at"] if approval else None,
        "upstream_status": action["upstream_status"],
        "upstream_ref": action["upstream_ref"],
        "executed_at": action["executed_at"],
        "issued_at": now,
        "prev_receipt_hash": prev_hash,
    }
    signed = canonical(payload)
    conn.execute(
        "INSERT INTO receipts (id, action_id, agent_id, payload_json, signature, key_id,"
        " prev_receipt_hash, issued_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            receipt_id,
            action["id"],
            action["agent_id"],
            signed.decode("utf-8"),
            _sign_bytes(ACTIVE_KEY_ID, signed),
            ACTIVE_KEY_ID,
            prev_hash,
            now,
        ),
    )
    return receipt_id


def envelope(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "payload": json.loads(row["payload_json"]),
        "key_id": row["key_id"],
        "signature": row["signature"],
    }


def verify(envelope: dict[str, Any]) -> dict[str, Any]:
    """Steps 2 to 6 of the verify endpoint: a pure check on the bytes given."""
    payload = envelope.get("payload")
    key_id = envelope.get("key_id")
    signature = envelope.get("signature")
    if not isinstance(payload, dict) or not isinstance(key_id, str) or not isinstance(signature, str):
        return {"valid": False, "reason": "malformed"}
    for field in PAYLOAD_FIELDS:
        if field not in payload:
            return {"valid": False, "reason": "field_missing", "field": field}
    if key_id not in _KEYS:
        return {"valid": False, "reason": "unknown_key_id"}
    expected = _sign_bytes(key_id, canonical(payload))
    if not hmac.compare_digest(expected, signature.lower()):
        return {"valid": False, "reason": "signature_mismatch"}
    return {
        "valid": True,
        "reason": "ok",
        "receipt_id": payload["receipt_id"],
        "action_id": payload["action_id"],
    }


def first_differing_field(given: dict[str, Any], stored_json: str) -> str | None:
    stored = json.loads(stored_json)
    for key in sorted(set(given) | set(stored)):
        if key not in given or key not in stored or given[key] != stored[key]:
            return f"payload.{key}"
    return None
