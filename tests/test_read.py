import time

from conftest import action_body, mock_stats


def _post(client, agent, client_action_id, **overrides):
    body = action_body(client_action_id=client_action_id, **overrides)
    return client.post("/v1/actions", json=body, headers=agent["headers"])


def test_get_action_returns_current_state(client, admin, demo_agent):
    held = _post(client, demo_agent, "read-0001", amount_cents=30000).json()
    polled = client.get(f"/v1/actions/{held['id']}", headers=demo_agent["headers"])
    assert polled.status_code == 200
    assert polled.json()["state"] == "awaiting_approval"
    assert polled.json()["retry_after_ms"] == 2000
    assert polled.json()["decision"] == held["decision"]

    client.post(
        f"/v1/approvals/{held['approval']['id']}/approve",
        json={"decided_by": "barath"},
        headers=admin,
    )
    after = client.get(f"/v1/actions/{held['id']}", headers=demo_agent["headers"]).json()
    assert after["state"] == "executed"
    assert after["approval"]["status"] == "approved"
    assert after["receipt"]["id"].startswith("rcp_")
    assert after["execution"]["upstream_status"] == 201
    assert "retry_after_ms" not in after


def test_risky_action_blocks_until_approved(client, admin, demo_agent):
    held = _post(client, demo_agent, "read-held-1", amount_cents=30000, risk_tier="low")
    assert held.status_code == 201
    body = held.json()
    assert body["state"] == "awaiting_approval"
    assert body["approval"]["status"] == "pending"
    assert body["receipt"] is None
    assert mock_stats(client, admin)["calls"] == 0
    polled = client.get(f"/v1/actions/{body['id']}", headers=demo_agent["headers"]).json()
    assert polled["state"] == "awaiting_approval"
    assert polled["retry_after_ms"] == 2000
    assert mock_stats(client, admin)["calls"] == 0


def test_risky_action_expires_if_not_approved_seen_through_get(ttl_one, client, admin, demo_agent):
    body = _post(client, demo_agent, "read-expire-1", amount_cents=30000).json()
    time.sleep(1.2)
    polled = client.get(f"/v1/actions/{body['id']}", headers=demo_agent["headers"]).json()
    assert polled["state"] == "expired"
    assert polled["execution"] is None
    assert polled["receipt"] is None
    assert polled["approval"]["status"] == "expired"
    assert "retry_after_ms" not in polled
    assert mock_stats(client, admin)["calls"] == 0
    approve = client.post(
        f"/v1/approvals/{body['approval']['id']}/approve",
        json={"decided_by": "barath"},
        headers=admin,
    )
    assert approve.status_code == 409
    assert approve.json()["error"]["code"] == "approval_not_pending"
    assert approve.json()["error"]["details"]["status"] == "expired"
    assert mock_stats(client, admin)["calls"] == 0


def test_cross_agent_read_is_404(client, admin, demo_agent, demo_policy):
    mine = _post(client, demo_agent, "read-mine-1").json()
    other = client.post(
        "/v1/admin/agents", json={"name": "other", "policy_id": demo_policy["id"]}, headers=admin
    ).json()
    response = client.get(
        f"/v1/actions/{mine['id']}", headers={"Authorization": f"Bearer {other['api_key']}"}
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert client.get(f"/v1/actions/{mine['id']}", headers=admin).status_code == 200


def test_get_failed_action_shows_failure_reason(client, demo_agent, db):
    db.execute("UPDATE policies SET payee_allowlist = ?", ('["acct_fail"]',))
    failed = _post(client, demo_agent, "read-fail-1", payee="acct_fail")
    action_id = failed.json()["error"]["details"]["action_id"]
    body = client.get(f"/v1/actions/{action_id}", headers=demo_agent["headers"]).json()
    assert body["state"] == "failed"
    assert body["failure_reason"] == "upstream_error"
    assert body["decision"]["reason_code"] == "ok"
    assert body["execution"] is None


def test_get_denied_action_keeps_its_decision(client, demo_agent):
    denied = _post(client, demo_agent, "read-deny-1", amount_cents=75000).json()
    body = client.get(f"/v1/actions/{denied['id']}", headers=demo_agent["headers"]).json()
    assert body == denied


def test_list_filters_and_paginates(client, demo_agent):
    for index in range(7):
        _post(client, demo_agent, f"read-list-{index:02d}", amount_cents=1000 + index)
    _post(client, demo_agent, "read-list-denied", amount_cents=75000)

    first = client.get("/v1/actions?state=executed&limit=5", headers=demo_agent["headers"])
    assert first.status_code == 200
    page = first.json()
    assert len(page["actions"]) == 5
    assert all(a["state"] == "executed" for a in page["actions"])
    assert page["next_cursor"]

    second = client.get(
        f"/v1/actions?state=executed&limit=5&cursor={page['next_cursor']}",
        headers=demo_agent["headers"],
    ).json()
    assert len(second["actions"]) == 2
    assert second["next_cursor"] is None

    ids = [a["id"] for a in page["actions"] + second["actions"]]
    assert len(set(ids)) == 7
    amounts = [a["amount_cents"] for a in page["actions"] + second["actions"]]
    assert amounts == sorted(amounts, reverse=True)


def test_list_rejects_bad_state_and_limit(client, demo_agent):
    for query in ("state=nope", "limit=0", "limit=101", "cursor=%%%"):
        response = client.get(f"/v1/actions?{query}", headers=demo_agent["headers"])
        assert response.status_code == 422, query
        assert response.json()["error"]["code"] == "validation_error"


def test_list_only_shows_own_actions(client, admin, demo_agent, demo_policy):
    _post(client, demo_agent, "read-own-1")
    other = client.post(
        "/v1/admin/agents", json={"name": "other", "policy_id": demo_policy["id"]}, headers=admin
    ).json()
    response = client.get("/v1/actions", headers={"Authorization": f"Bearer {other['api_key']}"})
    assert response.json() == {"actions": [], "next_cursor": None}


def test_admin_lists_actions_of_every_agent(client, admin, demo_agent, demo_policy):
    _post(client, demo_agent, "read-admin-1")
    other = client.post(
        "/v1/admin/agents", json={"name": "other", "policy_id": demo_policy["id"]}, headers=admin
    ).json()
    client.post(
        "/v1/actions",
        json=action_body(client_action_id="read-admin-2"),
        headers={"Authorization": f"Bearer {other['api_key']}"},
    )
    listed = client.get("/v1/actions", headers=admin).json()["actions"]
    assert {a["agent_id"] for a in listed} == {demo_agent["id"], other["id"]}
    assert [a["client_action_id"] for a in listed] == ["read-admin-2", "read-admin-1"]
