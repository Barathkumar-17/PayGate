import sqlite3

import pytest

from app import store

INDEXES = {
    "uq_actions_agent_client",
    "idx_actions_agent_state_created",
    "idx_actions_state_expires",
    "idx_approvals_pending_action",
    "idx_approvals_status_expires",
    "idx_receipts_agent_seq",
    "idx_agents_policy",
}
NOW = "2026-12-10T14:05:00Z"


@pytest.fixture
def conn(tmp_path):
    connection = store.connect(str(tmp_path / "store.db"))
    store.apply_schema(connection)
    yield connection
    connection.close()


def _names(conn, kind):
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = ?", (kind,)).fetchall()
    return {row["name"] for row in rows}


def _insert_agent(conn, agent_id="agt_000000000001"):
    conn.execute(
        "INSERT INTO agents (id, name, api_key_prefix, api_key_hash, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (agent_id, agent_id, agent_id[:10], "hash", NOW, NOW),
    )


def _insert_action(conn, action_id="act_000000000001", agent_id="agt_000000000001", client_id="client-0001"):
    conn.execute(
        "INSERT INTO actions (id, client_action_id, agent_id, endpoint, payee, amount_cents,"
        " currency, risk_tier, request_hash, state, reason_code, response_status,"
        " response_body_json, created_at, updated_at)"
        " VALUES (?, ?, ?, 'POST /v1/transfers', 'acct_vendor_a', 100, 'USD', 'low', 'h',"
        " 'requested', '', 0, '{}', ?, ?)",
        (action_id, client_id, agent_id, NOW, NOW),
    )


def test_schema_creates_all_tables(conn):
    tables = _names(conn, "table")
    assert {"agents", "policies", "actions", "approvals", "receipts"} <= tables
    assert INDEXES <= _names(conn, "index")
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_schema_is_idempotent(conn):
    store.apply_schema(conn)
    assert INDEXES <= _names(conn, "index")


def test_foreign_key_rejects_unknown_agent(conn):
    with pytest.raises(sqlite3.IntegrityError):
        _insert_action(conn, agent_id="agt_doesnotexist")


def test_conditional_update_returns_zero_when_state_differs(conn):
    _insert_agent(conn)
    _insert_action(conn)
    assert store.transition(conn, "act_000000000001", "allowed", "executed", NOW) == 0
    assert store.transition(conn, "act_000000000001", "requested", "allowed", NOW) == 1
    state = conn.execute("SELECT state FROM actions").fetchone()["state"]
    assert state == "allowed"


def test_unique_agent_client_index_rejects_second_insert(conn):
    _insert_agent(conn)
    _insert_action(conn)
    with pytest.raises(sqlite3.IntegrityError):
        _insert_action(conn, action_id="act_000000000002")
