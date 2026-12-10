"""Seed the demo policy and agent from 09-demo.md. Run with `python -m demo.seed`.

Prints the agent key exactly once, as AGENT_KEY=..., so a shell can capture it.
"""

import sqlite3
import sys

from app import config, store
from app.main import issue_agent

DEMO_POLICY = {
    "name": "demo-policy",
    "currency": "USD",
    "max_amount_cents": 50000,
    "window_cap_cents": 100000,
    "window_seconds": 86400,
    "require_approval_above_cents": 20000,
    "max_risk_tier": "medium",
    "endpoint_allowlist": ["POST /v1/transfers"],
    "payee_allowlist": ["acct_vendor_a", "acct_vendor_b"],
}
DEMO_AGENT_NAME = "claude-code"


def main() -> int:
    store.init_db(config.DB_PATH)
    conn = store.connect(config.DB_PATH)
    now = store.fmt_time(store.utcnow())
    try:
        with store.transaction(conn):
            policy_id = store.insert_policy(conn, DEMO_POLICY, now)
            _, api_key = issue_agent(conn, DEMO_AGENT_NAME, policy_id, now)
    except sqlite3.IntegrityError:
        print(
            "demo policy or agent already exists; remove the database to reseed",
            file=sys.stderr,
        )
        return 1
    finally:
        conn.close()
    print(f"POLICY_ID={policy_id}")
    print(f"AGENT_KEY={api_key}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
