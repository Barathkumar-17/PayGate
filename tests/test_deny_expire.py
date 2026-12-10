import time

from fastapi.testclient import TestClient

from conftest import _fresh_app, action_body, mock_stats

APPROVER = {"decided_by": "barath", "note": "not this one"}


def _hold(client, agent, client_action_id="expire-0001"):
    body = action_body(client_action_id=client_action_id, amount_cents=30000)
    response = client.post("/v1/actions", json=body, headers=agent["headers"])
    assert response.json()["state"] == "awaiting_approval"
    return response.json()


def test_deny_blocks_execution(client, admin, demo_agent, db):
    held = _hold(client, demo_agent)
    response = client.post(
        f"/v1/approvals/{held['approval']['id']}/deny", json=APPROVER, headers=admin
    )
    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "denied"
    assert body["approval"]["status"] == "denied"
    assert body["execution"] is None and body["receipt"] is None
    row = db.execute("SELECT reason_code FROM actions WHERE id = ?", (held["id"],)).fetchone()
    assert row["reason_code"] == "approval_denied"
    assert mock_stats(client, admin)["calls"] == 0
    approve = client.post(
        f"/v1/approvals/{held['approval']['id']}/approve", json=APPROVER, headers=admin
    )
    assert approve.status_code == 409
    assert approve.json()["error"]["details"]["status"] == "denied"


def test_risky_action_expires_if_not_approved(ttl_one, client, admin, demo_agent, db):
    held = _hold(client, demo_agent)
    time.sleep(1.2)
    # Any request that reads actions or approvals runs the lazy sweep first.
    pending = client.get("/v1/approvals?status=pending", headers=admin).json()["approvals"]
    assert pending == []
    action = db.execute("SELECT state, reason_code FROM actions WHERE id = ?", (held["id"],)).fetchone()
    assert tuple(action) == ("expired", "expired")
    approval = db.execute("SELECT status FROM approvals").fetchone()
    assert approval["status"] == "expired"
    assert db.execute("SELECT count(*) FROM receipts").fetchone()[0] == 0
    assert mock_stats(client, admin)["calls"] == 0


def test_approve_after_expiry_is_409(ttl_one, client, admin, demo_agent):
    held = _hold(client, demo_agent)
    time.sleep(1.2)
    response = client.post(
        f"/v1/approvals/{held['approval']['id']}/approve", json=APPROVER, headers=admin
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "approval_not_pending"
    assert response.json()["error"]["details"]["status"] == "expired"
    assert mock_stats(client, admin)["calls"] == 0


def test_replay_of_expired_returns_first_response(ttl_one, client, admin, demo_agent):
    held = _hold(client, demo_agent)
    time.sleep(1.2)
    client.get("/v1/approvals", headers=admin)
    replay = client.post(
        "/v1/actions",
        json=action_body(client_action_id="expire-0001", amount_cents=30000),
        headers=demo_agent["headers"],
    )
    assert replay.json() == held


def test_expired_action_stops_reserving_budget(ttl_one, client, demo_agent, db):
    db_policy = "UPDATE policies SET window_cap_cents = 40000"
    db.execute(db_policy)
    _hold(client, demo_agent, "expire-budget-1")
    time.sleep(1.2)
    second = _hold(client, demo_agent, "expire-budget-2")
    assert second["decision"]["allowed"] is True


def test_background_sweep_runs_and_stops_on_shutdown(ttl_one, env, admin, db):
    app = _fresh_app()
    import app.main as main

    main.SWEEP_INTERVAL_SECONDS = 0.1
    with TestClient(app) as client:
        client.post(
            "/v1/admin/policies",
            json={
                "name": "p",
                "max_amount_cents": 50000,
                "window_cap_cents": 100000,
                "window_seconds": 86400,
                "require_approval_above_cents": 0,
                "max_risk_tier": "low",
                "endpoint_allowlist": ["POST /v1/transfers"],
                "payee_allowlist": ["acct_vendor_a"],
            },
            headers=admin,
        )
        policy_id = db.execute("SELECT id FROM policies").fetchone()[0]
        agent = client.post(
            "/v1/admin/agents", json={"name": "bg", "policy_id": policy_id}, headers=admin
        ).json()
        client.post(
            "/v1/actions",
            json=action_body(client_action_id="background-1"),
            headers={"Authorization": f"Bearer {agent['api_key']}"},
        )
        time.sleep(1.4)
        # No request ran in between: only the background task can have expired it.
        state = db.execute("SELECT state FROM actions").fetchone()[0]
        assert state == "expired"
        task = app.state.sweep_task
    assert task.done()


def test_approve_past_expiry_before_any_sweep_expires_in_same_request(
    client, admin, demo_agent, db, monkeypatch
):
    import sys

    held = _hold(client, demo_agent)
    monkeypatch.setattr(sys.modules["app.main"], "run_expiry_sweep", lambda conn: [])
    db.execute("UPDATE approvals SET expires_at = '2000-01-01T00:00:00Z'")
    db.execute("UPDATE actions SET expires_at = '2000-01-01T00:00:00Z'")
    response = client.post(
        f"/v1/approvals/{held['approval']['id']}/approve", json=APPROVER, headers=admin
    )
    assert response.status_code == 409
    assert response.json()["error"]["details"]["status"] == "expired"
    state = db.execute("SELECT state FROM actions WHERE id = ?", (held["id"],)).fetchone()[0]
    assert state == "expired"
    assert mock_stats(client, admin)["calls"] == 0
