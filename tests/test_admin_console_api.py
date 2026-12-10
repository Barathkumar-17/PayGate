from conftest import DEMO_POLICY, action_body

AGENT_KEY_LITERAL = "pgk_live_"


def _create_approval(client, demo_agent, **overrides):
    response = client.post(
        "/v1/actions",
        json=action_body(amount_cents=30000, **overrides),
        headers=demo_agent["headers"],
    )
    assert response.status_code == 201, response.text
    return response.json()["approval"]["id"]


# ---------------------------------------------------------------- policies list


def test_policies_list_shape_and_order(client, admin, demo_policy):
    second = client.post(
        "/v1/admin/policies", json={**DEMO_POLICY, "name": "second-policy"}, headers=admin
    )
    assert second.status_code == 201
    response = client.get("/v1/admin/policies", headers=admin)
    assert response.status_code == 200
    policies = response.json()["policies"]
    assert [p["id"] for p in policies] == [demo_policy["id"], second.json()["id"]]
    assert policies[0] == demo_policy


def test_policies_list_requires_admin(client, admin, demo_agent):
    assert client.get("/v1/admin/policies", headers=demo_agent["headers"]).status_code == 403
    assert client.get("/v1/admin/policies").status_code == 401


# ---------------------------------------------------------------- disable / enable


def test_disable_then_enable_agent(client, admin, demo_agent):
    disabled = client.post(f"/v1/admin/agents/{demo_agent['id']}/disable", headers=admin)
    assert disabled.status_code == 200
    assert disabled.json()["id"] == demo_agent["id"]
    assert disabled.json()["status"] == "disabled"

    blocked = client.post("/v1/actions", json=action_body(), headers=demo_agent["headers"])
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "agent_disabled"

    enabled = client.post(f"/v1/admin/agents/{demo_agent['id']}/enable", headers=admin)
    assert enabled.status_code == 200
    assert enabled.json()["status"] == "active"
    restored = client.post("/v1/actions", json=action_body(), headers=demo_agent["headers"])
    assert restored.status_code == 201


def test_disable_and_enable_are_idempotent(client, admin, demo_agent):
    base = f"/v1/admin/agents/{demo_agent['id']}"
    for _ in range(2):
        assert client.post(f"{base}/disable", headers=admin).json()["status"] == "disabled"
    for _ in range(2):
        assert client.post(f"{base}/enable", headers=admin).json()["status"] == "active"


def test_disable_enable_unknown_agent_is_404(client, admin):
    for verb in ("disable", "enable"):
        response = client.post(f"/v1/admin/agents/agt_missing/{verb}", headers=admin)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"


def test_disable_enable_require_admin(client, demo_agent):
    base = f"/v1/admin/agents/{demo_agent['id']}"
    for verb in ("disable", "enable"):
        response = client.post(f"{base}/{verb}", headers=demo_agent["headers"])
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "forbidden_scope"
        assert client.post(f"{base}/{verb}").status_code == 401


# ---------------------------------------------------------------- agents list additions


def test_agents_list_has_key_prefix_hex_and_last_action_at(client, admin, demo_agent):
    def entry():
        agents = client.get("/v1/admin/agents", headers=admin).json()["agents"]
        return next(a for a in agents if a["id"] == demo_agent["id"])

    prefix = demo_agent["api_key"][len(AGENT_KEY_LITERAL) :][:8]
    before = entry()
    assert before["key_prefix_hex"] == prefix
    assert before["last_action_at"] is None

    action = client.post("/v1/actions", json=action_body(), headers=demo_agent["headers"]).json()
    assert entry()["last_action_at"] == action["created_at"]


def test_agents_list_never_exposes_key_literal(client, admin, demo_agent):
    response = client.get("/v1/admin/agents", headers=admin)
    assert AGENT_KEY_LITERAL not in response.text
    disabled = client.post(f"/v1/admin/agents/{demo_agent['id']}/disable", headers=admin)
    assert AGENT_KEY_LITERAL not in disabled.text


# ---------------------------------------------------------------- approval detail


def test_get_approval_pending(client, admin, demo_agent):
    approval_id = _create_approval(client, demo_agent)
    response = client.get(f"/v1/approvals/{approval_id}", headers=admin)
    assert response.status_code == 200
    body = response.json()
    listed = client.get("/v1/approvals", headers=admin).json()["approvals"][0]
    assert {k: body[k] for k in listed} == listed
    assert body["status"] == "pending"
    assert body["decided_by"] is None
    assert body["decided_at"] is None
    assert body["decision_note"] is None


def test_get_approval_approved(client, admin, demo_agent):
    approval_id = _create_approval(client, demo_agent)
    decided = client.post(
        f"/v1/approvals/{approval_id}/approve", json={"decided_by": "alice"}, headers=admin
    )
    assert decided.status_code == 200
    body = client.get(f"/v1/approvals/{approval_id}", headers=admin).json()
    assert body["status"] == "approved"
    assert body["decided_by"] == "alice"
    assert body["decided_at"]
    assert body["decision_note"] is None


def test_get_approval_denied_with_note(client, admin, demo_agent):
    approval_id = _create_approval(client, demo_agent)
    client.post(
        f"/v1/approvals/{approval_id}/deny",
        json={"decided_by": "bob", "note": "too risky"},
        headers=admin,
    )
    body = client.get(f"/v1/approvals/{approval_id}", headers=admin).json()
    assert body["status"] == "denied"
    assert body["decided_by"] == "bob"
    assert body["decision_note"] == "too risky"


def test_get_approval_unknown_and_scope(client, admin, demo_agent):
    missing = client.get("/v1/approvals/apr_missing", headers=admin)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"
    approval_id = _create_approval(client, demo_agent)
    assert client.get(f"/v1/approvals/{approval_id}", headers=demo_agent["headers"]).status_code == 403
    assert client.get(f"/v1/approvals/{approval_id}").status_code == 401
