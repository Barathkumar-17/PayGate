import importlib
import json
import sys
from datetime import timedelta

import pytest

from conftest import action_body, mock_stats


def _hold(client, agent, **overrides):
    body = action_body(**{"client_action_id": "hold-0001", "amount_cents": 30000, **overrides})
    response = client.post("/v1/actions", json=body, headers=agent["headers"])
    assert response.status_code == 201, response.text
    return response.json()


def _parse(value):
    from app import store

    return store.parse_time(value)


def test_risky_action_awaits_approval(client, admin, demo_agent, db):
    db.execute("UPDATE policies SET max_risk_tier = 'high'")
    body = _hold(client, demo_agent, risk_tier="high")
    assert body["state"] == "awaiting_approval"
    assert body["decision"]["reason_code"] == "requires_approval"
    assert body["decision"]["rule"] == "require_approval_threshold"
    approval = body["approval"]
    assert approval["status"] == "pending"
    assert approval["reasons"] == ["requires_approval", "high_risk_tier"]
    assert approval["expires_at"] == body["expires_at"]
    assert _parse(approval["expires_at"]) - _parse(body["created_at"]) == timedelta(seconds=900)
    assert body["receipt"] is None and body["execution"] is None
    assert mock_stats(client, admin)["calls"] == 0


def test_one_approval_row_per_action(client, demo_agent, db):
    body = _hold(client, demo_agent)
    rows = db.execute("SELECT * FROM approvals WHERE action_id = ?", (body["id"],)).fetchall()
    assert len(rows) == 1
    assert json.loads(rows[0]["reasons_json"]) == body["approval"]["reasons"] == ["requires_approval"]
    action = db.execute("SELECT approval_id, reason_code, expires_at FROM actions").fetchone()
    assert action["approval_id"] == rows[0]["id"] == body["approval"]["id"]
    assert action["reason_code"] == "requires_approval"
    assert action["expires_at"] == rows[0]["expires_at"]


def test_approval_list_includes_summary(client, admin, demo_agent):
    body = _hold(client, demo_agent, payee="acct_vendor_b")
    response = client.get("/v1/approvals?status=pending", headers=admin)
    assert response.status_code == 200
    [entry] = response.json()["approvals"]
    assert entry["id"] == body["approval"]["id"]
    assert entry["summary"] == (
        "claude-code asks to send 300.00 USD to acct_vendor_b via POST /v1/transfers, risk low"
    )
    assert entry["action"]["agent_name"] == "claude-code"
    assert entry["action"]["amount_cents"] == 30000
    assert entry["reasons"] == ["requires_approval"]
    assert entry["approve_url"] == f"/v1/approvals/{entry['id']}/approve"
    assert entry["deny_url"] == f"/v1/approvals/{entry['id']}/deny"


def test_summary_formats_cents_without_thousands_separator(client, admin, demo_agent, db):
    db.execute("UPDATE policies SET max_amount_cents = 2000000, window_cap_cents = 5000000")
    _hold(client, demo_agent, amount_cents=1234505)
    [entry] = client.get("/v1/approvals", headers=admin).json()["approvals"]
    assert "send 12345.05 USD" in entry["summary"]


def test_agent_key_cannot_list_approvals(client, demo_agent):
    response = client.get("/v1/approvals", headers=demo_agent["headers"])
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_scope"


def test_replay_of_held_action_creates_no_second_approval(client, demo_agent, db):
    first = _hold(client, demo_agent)
    replay = _hold(client, demo_agent)
    assert replay == first
    assert db.execute("SELECT count(*) FROM approvals").fetchone()[0] == 1


@pytest.mark.parametrize("ttl", ["0", "86401", "soon"])
def test_approval_ttl_outside_range_fails_startup(monkeypatch, env, ttl):
    monkeypatch.setenv("APPROVAL_TTL_SECONDS", ttl)
    sys.modules.pop("app.config", None)
    with pytest.raises(Exception, match="APPROVAL_TTL_SECONDS"):
        importlib.import_module("app.config")
