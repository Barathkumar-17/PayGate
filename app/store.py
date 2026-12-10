"""SQLite access: connections, schema, ids, timestamps and conditional state updates."""

import json
import os
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def fmt_time(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime(TIME_FORMAT)


def parse_time(value: str) -> datetime:
    return datetime.strptime(value, TIME_FORMAT).replace(tzinfo=timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def connect(db_path: str) -> sqlite3.Connection:
    parent = os.path.dirname(db_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    # Autocommit mode: every multi-statement write goes through transaction() explicitly.
    conn = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def apply_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))


def init_db(db_path: str) -> None:
    conn = connect(db_path)
    try:
        apply_schema(conn)
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE so a read-then-write (window total, conditional update) cannot interleave."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def transition(
    conn: sqlite3.Connection, action_id: str, old: str, new: str, now: str, **fields: object
) -> int:
    """Single writer rule: move an action only if it is still in the state the caller saw."""
    assignments = ["state = ?", "updated_at = ?"] + [f"{name} = ?" for name in fields]
    params = [new, now, *fields.values(), action_id, old]
    cursor = conn.execute(
        f"UPDATE actions SET {', '.join(assignments)} WHERE id = ? AND state = ?", params
    )
    return cursor.rowcount



def policy_from_row(row: sqlite3.Row) -> dict[str, object]:
    policy = dict(row)
    policy["endpoint_allowlist"] = json.loads(row["endpoint_allowlist"])
    policy["payee_allowlist"] = json.loads(row["payee_allowlist"])
    policy["enabled"] = bool(row["enabled"])
    return policy


def insert_policy(conn: sqlite3.Connection, fields: dict[str, object], now: str) -> str:
    policy_id = new_id("pol")
    conn.execute(
        "INSERT INTO policies (id, name, currency, max_amount_cents, window_cap_cents,"
        " window_seconds, require_approval_above_cents, max_risk_tier, endpoint_allowlist,"
        " payee_allowlist, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            policy_id,
            fields["name"],
            fields.get("currency", "USD"),
            fields["max_amount_cents"],
            fields["window_cap_cents"],
            fields["window_seconds"],
            fields["require_approval_above_cents"],
            fields["max_risk_tier"],
            json.dumps(fields["endpoint_allowlist"]),
            json.dumps(fields["payee_allowlist"]),
            now,
            now,
        ),
    )
    return policy_id


def get_policy(conn: sqlite3.Connection, policy_id: str) -> dict[str, object] | None:
    row = conn.execute("SELECT * FROM policies WHERE id = ?", (policy_id,)).fetchone()
    return policy_from_row(row) if row else None


def insert_agent(
    conn: sqlite3.Connection,
    name: str,
    policy_id: str | None,
    key_prefix: str,
    key_hash: str,
    now: str,
) -> str:
    agent_id = new_id("agt")
    conn.execute(
        "INSERT INTO agents (id, name, api_key_prefix, api_key_hash, policy_id, created_at,"
        " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (agent_id, name, key_prefix, key_hash, policy_id, now, now),
    )
    return agent_id


def get_agent(conn: sqlite3.Connection, agent_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()


def find_agent_by_prefix(conn: sqlite3.Connection, key_prefix: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM agents WHERE api_key_prefix = ?", (key_prefix,)
    ).fetchone()


def agent_name_taken(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM agents WHERE name = ?", (name,)).fetchone() is not None


# last_action_at is derived, not stored, so it can never drift from the actions table.
_AGENT_WITH_ACTIVITY = (
    "SELECT agents.*, (SELECT MAX(created_at) FROM actions WHERE actions.agent_id = agents.id)"
    " AS last_action_at FROM agents"
)


def list_agents(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(f"{_AGENT_WITH_ACTIVITY} ORDER BY created_at, id").fetchall()


def get_agent_with_activity(conn: sqlite3.Connection, agent_id: str) -> sqlite3.Row | None:
    return conn.execute(f"{_AGENT_WITH_ACTIVITY} WHERE id = ?", (agent_id,)).fetchone()


def set_agent_status(conn: sqlite3.Connection, agent_id: str, status: str, now: str) -> bool:
    """Unconditional on the old status, which is what makes disable and enable idempotent.
    False means no such agent. Caller holds the transaction."""
    cursor = conn.execute(
        "UPDATE agents SET status = ?, updated_at = ? WHERE id = ?", (status, now, agent_id)
    )
    return cursor.rowcount == 1


def list_policies(conn: sqlite3.Connection) -> list[dict[str, object]]:
    rows = conn.execute("SELECT * FROM policies ORDER BY created_at, rowid").fetchall()
    return [policy_from_row(row) for row in rows]


def insert_action(conn: sqlite3.Connection, fields: dict[str, object], now: str) -> str:
    """Insert in `requested`. The response columns hold placeholders until the decision lands
    in the same transaction; response_status 0 means no response has been finalised yet."""
    action_id = new_id("act")
    conn.execute(
        "INSERT INTO actions (id, client_action_id, agent_id, policy_id, endpoint, payee,"
        " amount_cents, currency, risk_tier, metadata_json, request_hash, state, reason_code,"
        " response_status, response_body_json, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'requested', '', 0, '{}', ?, ?)",
        (
            action_id,
            fields["client_action_id"],
            fields["agent_id"],
            fields["policy_id"],
            fields["endpoint"],
            fields["payee"],
            fields["amount_cents"],
            fields["currency"],
            fields["risk_tier"],
            fields["metadata_json"],
            fields["request_hash"],
            now,
            now,
        ),
    )
    return action_id


def reserved_cents(conn: sqlite3.Connection, agent_id: str, window_start: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM actions"
        " WHERE agent_id = ? AND created_at >= ?"
        " AND state IN ('awaiting_approval', 'approved', 'executed', 'failed')",
        (agent_id, window_start),
    ).fetchone()
    return int(row[0])


def get_action(conn: sqlite3.Connection, action_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM actions WHERE id = ?", (action_id,)).fetchone()


def get_action_by_client_id(
    conn: sqlite3.Connection, agent_id: str, client_action_id: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM actions WHERE agent_id = ? AND client_action_id = ?",
        (agent_id, client_action_id),
    ).fetchone()


def store_response(
    conn: sqlite3.Connection, action_id: str, status: int, body: dict[str, object]
) -> None:
    conn.execute(
        "UPDATE actions SET response_status = ?, response_body_json = ? WHERE id = ?",
        (status, canonical_json(body), action_id),
    )


def store_response_if_missing(
    conn: sqlite3.Connection, action_id: str, status: int, body: dict[str, object]
) -> None:
    conn.execute(
        "UPDATE actions SET response_status = ?, response_body_json = ?"
        " WHERE id = ? AND response_status = 0",
        (status, canonical_json(body), action_id),
    )


def get_receipt(conn: sqlite3.Connection, receipt_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM receipts WHERE id = ?", (receipt_id,)).fetchone()


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def list_actions(
    conn: sqlite3.Connection,
    agent_id: str | None,
    state: str | None,
    limit: int,
    before: tuple[str, int] | None,
) -> list[sqlite3.Row]:
    """Newest first. rowid breaks ties inside one second, so the order is insertion order.
    agent_id None lists every agent's actions."""
    clauses = ["1 = 1"]
    params: list[object] = []
    if agent_id is not None:
        clauses.append("agent_id = ?")
        params.append(agent_id)
    if state is not None:
        clauses.append("state = ?")
        params.append(state)
    if before is not None:
        clauses.append("(created_at < ? OR (created_at = ? AND rowid < ?))")
        params.extend([before[0], before[0], before[1]])
    params.append(limit)
    return conn.execute(
        f"SELECT rowid AS row_seq, * FROM actions WHERE {' AND '.join(clauses)}"
        " ORDER BY created_at DESC, rowid DESC LIMIT ?",
        params,
    ).fetchall()


def receipt_id_for_action(conn: sqlite3.Connection, action_id: str) -> str | None:
    row = conn.execute("SELECT id FROM receipts WHERE action_id = ?", (action_id,)).fetchone()
    return row["id"] if row else None


def recover_interrupted(conn: sqlite3.Connection, now: str, stale_before: str) -> list[str]:
    """Startup sweep from 01-architecture.md. Never re-executes: after an unknown upstream
    outcome a second call is exactly the double payment this service exists to prevent.
    Returns the ids it failed. Caller holds the transaction."""
    failed = [
        row["id"]
        for row in conn.execute(
            "SELECT id FROM actions WHERE state = 'requested'"
            " OR (state IN ('allowed', 'approved') AND decided_at <= ?)",
            (stale_before,),
        ).fetchall()
    ]
    conn.execute(
        "UPDATE actions SET state = 'failed', failure_reason = 'request_interrupted',"
        " updated_at = ? WHERE state = 'requested'",
        (now,),
    )
    conn.execute(
        "UPDATE actions SET state = 'failed', failure_reason = 'execution_interrupted',"
        " updated_at = ? WHERE state IN ('allowed', 'approved') AND decided_at <= ?",
        (now, stale_before),
    )
    return failed
