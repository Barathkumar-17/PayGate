from conftest import action_body, mock_stats


def _deny_over_cap(client, demo_agent):
    response = client.post(
        "/v1/actions", json=action_body(amount_cents=75000), headers=demo_agent["headers"]
    )
    assert response.status_code == 201
    return response.json()


def test_over_cap_action_is_denied(client, admin, demo_agent, db):
    body = _deny_over_cap(client, demo_agent)
    assert body["state"] == "denied"
    assert body["decision"]["allowed"] is False
    assert body["decision"]["reason_code"] == "amount_cap_exceeded"
    assert body["decision"]["rule"] == "per_action_cap"
    assert body["approval"] is None
    assert body["receipt"] is None
    assert mock_stats(client, admin)["calls"] == 0
    assert db.execute("SELECT count(*) FROM approvals").fetchone()[0] == 0


def test_deny_makes_no_upstream_call(client, admin, demo_agent, db):
    body = _deny_over_cap(client, demo_agent)
    assert mock_stats(client, admin)["calls"] == 0
    assert body["execution"] is None
    row = db.execute(
        "SELECT upstream_status, upstream_ref, executed_at FROM actions WHERE id = ?", (body["id"],)
    ).fetchone()
    assert tuple(row) == (None, None, None)


def test_deny_message_contains_both_numbers(client, demo_agent):
    body = _deny_over_cap(client, demo_agent)
    assert body["decision"]["message"] == "amount_cents 75000 exceeds policy max_amount_cents 50000"


def test_denied_row_carries_the_decision_reason_code(client, demo_agent, db):
    body = _deny_over_cap(client, demo_agent)
    row = db.execute(
        "SELECT state, reason_code, decided_at, expires_at FROM actions WHERE id = ?", (body["id"],)
    ).fetchone()
    assert row["state"] == "denied"
    assert row["reason_code"] == "amount_cap_exceeded"
    assert row["decided_at"] is not None
    assert row["expires_at"] is None
