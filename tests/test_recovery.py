import hashlib
import json
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from conftest import _fresh_app, action_body


def _ago(seconds):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _plant(db, agent_id, action_id, state, decided_seconds_ago, response_status=0):
    created = _ago(decided_seconds_ago + 1)
    db.execute(
        "INSERT INTO actions (id, client_action_id, agent_id, endpoint, payee, amount_cents,"
        " currency, risk_tier, request_hash, state, reason_code, response_status,"
        " response_body_json, created_at, updated_at, decided_at)"
        " VALUES (?, ?, ?, 'POST /v1/transfers', 'acct_vendor_a', 100, 'USD', 'low', 'h',"
        " ?, 'ok', ?, '{}', ?, ?, ?)",
        (
            action_id,
            "client-" + action_id,
            agent_id,
            state,
            response_status,
            created,
            created,
            None if state == "requested" else _ago(decided_seconds_ago),
        ),
    )


def _restart():
    with TestClient(_fresh_app()):
        pass


def _row(db, action_id):
    return db.execute(
        "SELECT state, failure_reason, response_status FROM actions WHERE id = ?", (action_id,)
    ).fetchone()


def test_orphan_requested_fails_at_startup(client, demo_agent, db):
    _plant(db, demo_agent["id"], "act_00000000000a", "requested", 0)
    _restart()
    row = _row(db, "act_00000000000a")
    assert (row["state"], row["failure_reason"]) == ("failed", "request_interrupted")


def test_stale_approved_fails_at_startup(client, demo_agent, db):
    _plant(db, demo_agent["id"], "act_00000000000b", "approved", 120, response_status=201)
    _restart()
    row = _row(db, "act_00000000000b")
    assert (row["state"], row["failure_reason"]) == ("failed", "execution_interrupted")
    assert row["response_status"] == 201


def test_stale_allowed_fails_at_startup(client, demo_agent, db):
    _plant(db, demo_agent["id"], "act_00000000000c", "allowed", 120)
    _restart()
    row = _row(db, "act_00000000000c")
    assert (row["state"], row["failure_reason"]) == ("failed", "execution_interrupted")


def test_fresh_approved_is_untouched_at_startup(client, demo_agent, db):
    _plant(db, demo_agent["id"], "act_00000000000d", "approved", 10, response_status=201)
    _plant(db, demo_agent["id"], "act_00000000000e", "allowed", 10)
    _restart()
    assert _row(db, "act_00000000000d")["state"] == "approved"
    assert _row(db, "act_00000000000e")["state"] == "allowed"


def test_recovered_in_flight_action_replays_instead_of_hanging(client, demo_agent, db):
    body = action_body(client_action_id="client-act_00000000000f")
    _plant(db, demo_agent["id"], "act_00000000000f", "allowed", 120)
    _restart()
    with TestClient(_fresh_app()) as restarted:
        request_hash = hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        db.execute(
            "UPDATE actions SET request_hash = ? WHERE id = 'act_00000000000f'", (request_hash,)
        )
        replay = restarted.post("/v1/actions", json=body, headers=demo_agent["headers"])
    assert replay.status_code == 502
    assert replay.headers["X-Idempotent-Replay"] == "true"
    assert replay.json()["error"]["details"]["action_id"] == "act_00000000000f"
