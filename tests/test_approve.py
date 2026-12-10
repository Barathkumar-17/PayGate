import threading

from conftest import action_body, mock_stats

APPROVER = {"decided_by": "barath", "note": "invoice checked"}


def _hold(client, agent, client_action_id="approve-0001", **overrides):
    body = action_body(client_action_id=client_action_id, amount_cents=30000, **overrides)
    response = client.post("/v1/actions", json=body, headers=agent["headers"])
    assert response.json()["state"] == "awaiting_approval"
    return response.json()


def _approve(client, headers, approval_id, body=APPROVER):
    return client.post(f"/v1/approvals/{approval_id}/approve", json=body, headers=headers)


def test_approve_executes_action(client, admin, demo_agent, db):
    held = _hold(client, demo_agent)
    response = _approve(client, admin, held["approval"]["id"])
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == held["id"]
    assert body["state"] == "executed"
    assert body["approval"]["status"] == "approved"
    assert body["execution"]["upstream_status"] == 201
    approval = db.execute("SELECT * FROM approvals WHERE id = ?", (held["approval"]["id"],)).fetchone()
    assert approval["decided_by"] == "barath"
    assert approval["decision_note"] == "invoice checked"
    assert approval["decided_at"] is not None
    assert mock_stats(client, admin)["calls"] == 1


def test_second_approve_is_409(client, admin, demo_agent):
    held = _hold(client, demo_agent)
    _approve(client, admin, held["approval"]["id"])
    again = _approve(client, admin, held["approval"]["id"])
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "approval_not_pending"
    assert again.json()["error"]["details"]["status"] == "approved"
    assert mock_stats(client, admin)["calls"] == 1


def test_agent_key_cannot_approve(client, admin, demo_agent):
    held = _hold(client, demo_agent)
    response = _approve(client, demo_agent["headers"], held["approval"]["id"])
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_scope"
    assert mock_stats(client, admin)["calls"] == 0


def test_approve_is_single_use_under_race(client, admin, demo_agent):
    held = _hold(client, demo_agent)
    results = []
    barrier = threading.Barrier(2)

    def approve():
        barrier.wait()
        results.append(_approve(client, admin, held["approval"]["id"]))

    threads = [threading.Thread(target=approve) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(r.status_code for r in results) == [200, 409]
    assert mock_stats(client, admin)["calls"] == 1


def test_approval_does_not_change_action_fields(client, admin, demo_agent):
    held = _hold(client, demo_agent, payee="acct_vendor_b")
    body = _approve(client, admin, held["approval"]["id"]).json()
    for field in ("client_action_id", "endpoint", "payee", "amount_cents", "currency", "risk_tier"):
        assert body[field] == held[field]


def test_denied_action_cannot_be_approved(client, admin, demo_agent):
    denied = client.post(
        "/v1/actions", json=action_body(amount_cents=75000), headers=demo_agent["headers"]
    ).json()
    assert denied["approval"] is None
    response = _approve(client, admin, "apr_" + denied["id"][4:])
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_approved_upstream_failure_is_200_failed(client, admin, demo_agent, db):
    db.execute("UPDATE policies SET payee_allowlist = ?", ('["acct_fail"]',))
    held = _hold(client, demo_agent, payee="acct_fail")
    response = _approve(client, admin, held["approval"]["id"])
    assert response.status_code == 200
    assert response.json()["state"] == "failed"
    assert response.json()["failure_reason"] == "upstream_error"


def test_approve_body_requires_decided_by(client, admin, demo_agent):
    held = _hold(client, demo_agent)
    response = _approve(client, admin, held["approval"]["id"], body={"note": "x"})
    assert response.status_code == 422
    assert response.json()["error"]["details"]["field"] == "decided_by"


def test_replay_after_approval_still_returns_first_response(client, admin, demo_agent):
    held = _hold(client, demo_agent)
    _approve(client, admin, held["approval"]["id"])
    replay = client.post(
        "/v1/actions",
        json=action_body(client_action_id="approve-0001", amount_cents=30000),
        headers=demo_agent["headers"],
    )
    assert replay.json() == held
    assert mock_stats(client, admin)["calls"] == 1
