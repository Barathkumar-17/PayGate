# AGENTS.md

Rules for the coding agent working in this repo. Read this file first, then the spec files in order.

## Read order

1. `AGENTS.md` (this file).
2. `01-architecture.md`, `02-data-model.md`, `03-api.md`, `04-policy.md`, `05-approvals.md`, `06-receipts.md`, `07-tasks.md`, `08-tests.md`, `09-demo.md`.

Read the spec file that covers a task before you implement that task. Do not implement ahead of the task order in `07-tasks.md`.

## Commits

- One commit per task in `07-tasks.md`. Put the task id at the start of the subject: `T05: add POST /v1/actions with policy decision`.
- Keep commits small. If a change touches two tasks, split it into two commits.
- English only, in commit messages, code comments, docstrings and docs.
- Conventional-ish format: `<type>(<scope>): <subject>`. `type` is one of `feat`, `fix`, `test`, `docs`, `refactor`, `chore`. Subject is lowercase, no trailing period, 72 characters or fewer.
- Never add a `Co-authored-by`, `Generated-by`, `Signed-off-by`, `Made-with` or any other trailer. Never mention a tool, model or assistant in the message.
- Never commit `CLAUDE.md` or any of `01-architecture.md` through `09-demo.md`. They are local working documents. `.gitignore` lists `CLAUDE.md` and `0[1-9]-*.md`. `AGENTS.md` is committed.
- Never commit `data/`, `*.db`, `*.db-wal`, `*.db-shm`, `.env`, or any generated receipt key file. `.gitignore` covers them.
- Never amend, rebase or force push a commit that a test run already reported on.

## Tests

- Test first where practical. Write the failing test for the acceptance criterion, run it, watch it fail for the right reason, then implement. If you implement first, add one line to the commit body saying why.
- Every acceptance criterion in `07-tasks.md` has at least one test in `tests/`. Test names state the rule, for example `test_window_cap_denies_when_reserved_total_exceeds_cap`.
- `pytest -q` must pass before every commit. No skipped tests, no `xfail`, no `# pragma: no cover` on policy branches.
- No test may use the network. The money-moving API in tests is the in-repo mock described in `09-demo.md`, called over the FastAPI test client.
- Tests set their own environment variables through a fixture. A test must not depend on variables set in your shell.

## Dependencies

- Allowed runtime dependencies in the core path: `fastapi`, `uvicorn`, `pydantic` (v2), `pytest`. Use the standard library for everything else: `sqlite3`, `hmac`, `hashlib`, `json`, `secrets`, `uuid`, `datetime`, `os`.
- No new dependency without one line in `README.md` under a `## Dependencies` heading saying what it is for and why the standard library is not enough. That line goes in the same commit as the dependency.
- No model, no LLM client and no paid API key in the core path. If an optional model call is added, it is off by default, and with it off every test still passes.

## Scope

- Do not write code that no task in `07-tasks.md` asks for. If you believe a task is missing, stop and report instead of adding it.
- Do not rename, re-case or pluralise an endpoint, field, column, state, error code or reason code that appears in `02` through `06`. Other files and the tests depend on the exact strings.
- Do not add features behind flags. If it is not in the spec, it does not go in.

## Stop and report

Stop, do not guess, and report to the human when:

- a spec line is ambiguous, or two spec files disagree;
- an acceptance criterion cannot be checked by a test as written;
- the work needs a column, endpoint, state, error code or reason code that is not in the spec;
- you are 30 minutes into a task with no passing test.

Report format: task id, what you tried, the exact spec line you cannot resolve with its file and heading, the two or three readings you see, your pick and why. Then wait for an answer. Do not continue with a guessed reading.

## Code style

- Python 3.11 or newer. Type hints on every public function. No `Any` in `app/policy.py`.
- Money is integer cents, in a field or column whose name ends in `_cents`. Never a float, never a string.
- Time is UTC ISO 8601 with a `Z` suffix and no microseconds, for example `2026-12-10T14:05:00Z`. Store it as `TEXT` in SQLite in that exact format so string comparison sorts correctly.
- One module per concern: `app/main.py` (HTTP), `app/store.py` (SQLite), `app/policy.py` (pure decision), `app/approvals.py`, `app/executor.py` (upstream calls), `app/receipts.py` (signing), `app/mock_upstream.py` (fake transfer API).
- The policy engine is pure: it takes values in and returns a decision. No database, no clock, no HTTP. `now` is passed in.
- Comments explain why, not what. No commented-out code, no `TODO` left in a commit.
- Log lines are single-line JSON with at least `event`, `action_id` and `state`. Never log a key, a signature secret or a full API key.
