import re

from conftest import DEMO_POLICY


def test_create_agent_returns_key_once(client, admin, demo_policy):
    created = client.post(
        "/v1/admin/agents", json={"name": "claude-code", "policy_id": demo_policy["id"]}, headers=admin
    )
    assert created.status_code == 201
    body = created.json()
    assert re.fullmatch(r"pgk_live_[0-9a-f]{32}", body["api_key"])
    assert re.fullmatch(r"agt_[0-9a-f]{12}", body["id"])

    listed = client.get("/v1/admin/agents", headers=admin)
    assert listed.status_code == 200
    agents = listed.json()["agents"]
    assert [a["id"] for a in agents] == [body["id"]]
    assert "api_key" not in agents[0]
    assert body["api_key"] not in listed.text


def test_agent_key_is_stored_only_as_hash_and_prefix(client, admin, demo_agent, db):
    row = db.execute("SELECT api_key_prefix, api_key_hash FROM agents").fetchone()
    assert row["api_key_prefix"] == demo_agent["api_key"][:17]
    assert demo_agent["api_key"] not in row["api_key_hash"]


def test_missing_key_is_401(client):
    response = client.get("/v1/admin/agents")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"


def test_bad_key_is_401(client):
    for header in ("Bearer nope", "Bearer pgk_live_" + "0" * 32, "Basic abc"):
        response = client.get("/v1/admin/agents", headers={"Authorization": header})
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "invalid_api_key"


def test_agent_key_cannot_reach_admin(client, demo_agent):
    response = client.post("/v1/admin/policies", json=DEMO_POLICY, headers=demo_agent["headers"])
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_scope"


def test_disabled_agent_is_forbidden(client, demo_agent, db):
    db.execute("UPDATE agents SET status = 'disabled' WHERE id = ?", (demo_agent["id"],))
    response = client.get("/v1/admin/agents", headers=demo_agent["headers"])
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "agent_disabled"


def test_duplicate_agent_name_is_409(client, admin, demo_policy, demo_agent):
    response = client.post(
        "/v1/admin/agents", json={"name": "claude-code", "policy_id": demo_policy["id"]}, headers=admin
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "state_conflict"


def test_agent_with_unknown_policy_is_404(client, admin):
    response = client.post(
        "/v1/admin/agents", json={"name": "x", "policy_id": "pol_000000000000"}, headers=admin
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_policy_create_returns_stored_policy(client, admin):
    response = client.post("/v1/admin/policies", json=DEMO_POLICY, headers=admin)
    assert response.status_code == 201
    body = response.json()
    assert re.fullmatch(r"pol_[0-9a-f]{12}", body["id"])
    assert body["payee_allowlist"] == ["acct_vendor_a", "acct_vendor_b"]
    assert body["max_amount_cents"] == 50000


def test_policy_rule_violation_is_422(client, admin):
    response = client.post(
        "/v1/admin/policies", json={**DEMO_POLICY, "window_seconds": 10}, headers=admin
    )
    assert response.status_code == 422
    assert response.json()["error"]["details"]["field"] == "window_seconds"


def test_unknown_path_is_404(client):
    response = client.get("/v1/nothing-here")
    assert response.status_code == 404
    assert response.json() == {"error": {"code": "not_found", "message": "not found", "details": {}}}


def test_wrong_method_is_405(client):
    response = client.delete("/healthz")
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"


def test_auth_is_checked_before_the_body(client):
    response = client.post("/v1/admin/policies", content=b"{not json")
    assert response.status_code == 401
