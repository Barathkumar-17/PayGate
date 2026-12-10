"""Approval records: creation, and (from later tasks) human decisions and expiry. 05-approvals.md."""

import json
import sqlite3

from app import store


def create(
    conn: sqlite3.Connection, action_id: str, reasons: tuple[str, ...], now: str, expires_at: str
) -> str:
    """Insert the single pending approval for an action. Caller holds the transaction that also
    moves the action to awaiting_approval, so the two can never exist without each other."""
    approval_id = store.new_id("apr")
    conn.execute(
        "INSERT INTO approvals (id, action_id, status, reasons_json, requested_at, expires_at)"
        " VALUES (?, ?, 'pending', ?, ?, ?)",
        (approval_id, action_id, json.dumps(list(reasons)), now, expires_at),
    )
    return approval_id


def get(conn: sqlite3.Connection, approval_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()


def decide(
    conn: sqlite3.Connection,
    approval_id: str,
    status: str,
    now: str,
    decided_by: str,
    note: str | None,
) -> bool:
    """Conditional pending -> approved/denied. False means another decision got there first."""
    cursor = conn.execute(
        "UPDATE approvals SET status = ?, decided_at = ?, decided_by = ?, decision_note = ?"
        " WHERE id = ? AND status = 'pending'",
        (status, now, decided_by, note, approval_id),
    )
    return cursor.rowcount == 1


def expire_overdue(conn: sqlite3.Connection, now: str) -> list[str]:
    """The expiry sweep from 05-approvals.md. Idempotent: a second run at the same `now` finds
    nothing. Caller holds the transaction. Returns the action ids it expired."""
    expired = [
        row["id"]
        for row in conn.execute(
            "SELECT id FROM actions WHERE state = 'awaiting_approval' AND expires_at <= ?", (now,)
        ).fetchall()
    ]
    conn.execute(
        "UPDATE actions SET state = 'expired', reason_code = 'expired', updated_at = ?"
        " WHERE state = 'awaiting_approval' AND expires_at <= ?",
        (now, now),
    )
    conn.execute(
        "UPDATE approvals SET status = 'expired' WHERE status = 'pending' AND expires_at <= ?",
        (now,),
    )
    return expired


_WITH_ACTION = (
    "SELECT approvals.*, actions.client_action_id, actions.agent_id, agents.name AS agent_name,"
    " actions.endpoint, actions.payee, actions.amount_cents, actions.currency,"
    " actions.risk_tier"
    " FROM approvals JOIN actions ON actions.id = approvals.action_id"
    " JOIN agents ON agents.id = actions.agent_id"
)


def list_with_actions(conn: sqlite3.Connection, status: str, limit: int) -> list[sqlite3.Row]:
    return conn.execute(
        f"{_WITH_ACTION} WHERE approvals.status = ?"
        " ORDER BY approvals.requested_at, approvals.id LIMIT ?",
        (status, limit),
    ).fetchall()


def get_with_action(conn: sqlite3.Connection, approval_id: str) -> sqlite3.Row | None:
    return conn.execute(f"{_WITH_ACTION} WHERE approvals.id = ?", (approval_id,)).fetchone()


def format_major(amount_cents: int) -> str:
    # Integer arithmetic: money never passes through a float, even for display.
    return f"{amount_cents // 100}.{amount_cents % 100:02d}"


def summary(row: sqlite3.Row) -> str:
    return (
        f"{row['agent_name']} asks to send {format_major(row['amount_cents'])} {row['currency']}"
        f" to {row['payee']} via {row['endpoint']}, risk {row['risk_tier']}"
    )
