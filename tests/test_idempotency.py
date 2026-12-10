import threading

from conftest import action_body, mock_stats


def _post(client, agent, **overrides):
    return client.post("/v1/actions", json=action_body(**overrides), headers=agent["headers"])


def test_duplicate_request_does_not_execute_twice(client, admin, demo_agent, db):
    first = _post(client, demo_agent, client_action_id="dup-0001", amount_cents=12000)
    assert first.status_code == 201
    assert first.json()["state"] == "executed"
    calls_before = mock_stats(client, admin)["calls"]
    assert calls_before == 1

    second = _post(client, demo_agent, client_action_id="dup-0001", amount_cents=12000)
    assert second.status_code == 201
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["state"] == "executed"
    assert second.headers["X-Idempotent-Replay"] == "true"

    assert mock_stats(client, admin)["calls"] == calls_before
    receipts = db.execute(
        "SELECT count(*) FROM receipts WHERE action_id = ?", (first.json()["id"],)
    ).fetchone()[0]
    assert receipts == 1


def test_replay_returns_the_stored_bytes(client, demo_agent):
    first = _post(client, demo_agent, client_action_id="dup-bytes")
    second = _post(client, demo_agent, client_action_id="dup-bytes")
    assert second.content == first.content
    assert "X-Idempotent-Replay" not in first.headers


def test_duplicate_with_different_body_is_409(client, admin, demo_agent):
    first = _post(client, demo_agent, client_action_id="dup-0002", amount_cents=12000)
    conflict = _post(client, demo_agent, client_action_id="dup-0002", amount_cents=12001)
    assert conflict.status_code == 409
    error = conflict.json()["error"]
    assert error["code"] == "idempotency_conflict"
    assert error["details"]["action_id"] == first.json()["id"]
    assert mock_stats(client, admin)["calls"] == 1


def test_replay_of_denied_returns_stored_body(client, admin, demo_agent):
    first = _post(client, demo_agent, client_action_id="dup-deny", amount_cents=75000)
    replay = _post(client, demo_agent, client_action_id="dup-deny", amount_cents=75000)
    assert replay.status_code == 201
    assert replay.json() == first.json()
    assert replay.json()["decision"]["reason_code"] == "amount_cap_exceeded"
    assert mock_stats(client, admin)["calls"] == 0


def test_replay_sets_idempotent_replay_header(client, demo_agent):
    _post(client, demo_agent, client_action_id="dup-header")
    replay = _post(client, demo_agent, client_action_id="dup-header")
    assert replay.headers["X-Idempotent-Replay"] == "true"


def test_replay_does_not_reevaluate_policy(client, demo_agent, db):
    first = _post(client, demo_agent, client_action_id="dup-policy", amount_cents=12000)
    assert first.json()["state"] == "executed"
    # v1 has no PATCH route, so the policy changes underneath the agent directly in the table.
    db.execute("UPDATE policies SET max_amount_cents = 100")
    replay = _post(client, demo_agent, client_action_id="dup-policy", amount_cents=12000)
    assert replay.status_code == 201
    assert replay.json() == first.json()
    fresh = _post(client, demo_agent, client_action_id="new-after-change", amount_cents=12000)
    assert fresh.json()["decision"]["reason_code"] == "amount_cap_exceeded"


def test_replay_of_failed_returns_stored_failure(client, admin, demo_agent, db):
    db.execute(
        "UPDATE policies SET payee_allowlist = ?", ('["acct_vendor_a", "acct_fail"]',)
    )
    first = _post(client, demo_agent, client_action_id="dup-fail", payee="acct_fail")
    replay = _post(client, demo_agent, client_action_id="dup-fail", payee="acct_fail")
    assert first.status_code == replay.status_code == 502
    assert replay.content == first.content
    assert mock_stats(client, admin)["calls"] == 1


def test_same_client_id_is_scoped_per_agent(client, admin, demo_agent, demo_policy):
    other = client.post(
        "/v1/admin/agents", json={"name": "other-agent", "policy_id": demo_policy["id"]}, headers=admin
    ).json()
    other_headers = {"Authorization": f"Bearer {other['api_key']}"}
    first = _post(client, demo_agent, client_action_id="shared-id-1")
    second = client.post(
        "/v1/actions", json=action_body(client_action_id="shared-id-1"), headers=other_headers
    )
    assert second.status_code == 201
    assert second.json()["id"] != first.json()["id"]
    assert "X-Idempotent-Replay" not in second.headers


def test_concurrent_same_key_executes_once(client, admin, demo_agent):
    results = []
    barrier = threading.Barrier(2)

    def send():
        barrier.wait()
        results.append(_post(client, demo_agent, client_action_id="race-0001"))

    threads = [threading.Thread(target=send) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    statuses = sorted(r.status_code for r in results)
    assert statuses in ([201, 201], [201, 409])
    for response in results:
        if response.status_code == 409:
            assert response.json()["error"]["code"] == "state_conflict"
            assert response.json()["error"]["details"]["retry_after_ms"] == 250
    assert mock_stats(client, admin)["calls"] == 1
