# Security policy

PayGate sits between an AI agent and a money-moving API, so a flaw here can move money. Reports are welcome and taken seriously.

## Reporting a vulnerability

Report privately through GitHub: **Security > Report a vulnerability** on this repository (private vulnerability reporting). Please do not open a public issue, pull request or discussion for a suspected vulnerability.

Include what you can of:

- the affected endpoint, file or commit;
- steps or a request sequence that reproduces it;
- what an attacker gains (for example, money moved outside policy, a receipt that verifies but should not).

You should get an acknowledgement within 7 days. Once a fix is ready it is released on `main` and the advisory is published with credit, unless you ask to stay anonymous.

## Supported versions

Only the latest commit on `main` is supported. There are no release branches; fixes land on `main`.

## Demo mode

Demo mode (`PAYGATE_DEMO=1`, on for the hosted demo) issues a session cookie derived from the admin key on every `/ui` page so reviewers can explore without setup. The raw key never reaches the browser, but anyone with the URL gets admin access to that instance. It must be off for any real deployment.

## Scope

In scope:

- **Auth bypass**: reaching an agent or admin endpoint without a valid key, an agent key acting outside its scope (admin routes, another agent's actions or receipts), or a disabled agent still acting.
- **Receipt forgery or replay**: producing a receipt that verifies without the signing key, a tampered receipt that still verifies, a second receipt for one action, or breaking the per-agent `prev_receipt_hash` chain undetected.
- **Policy bypass**: an action executing despite a deny (caps, allowlists, risk ceiling, rolling window), an action needing approval executing without one, an approval used twice or after expiry, or one `client_action_id` moving money twice.
- **Key handling**: any agent key, admin key, upstream credential or receipt signing key exposed through a response, log line, error, URL or the operator UI, or the upstream credential reachable by an agent.

Out of scope:

- findings that rely on demo mode being on (see Demo mode above);
- the mock upstream (`app/mock_upstream.py`, `/mock/*`), which stands in for a real money-moving API;
- the development receipt key (`data/dev_receipt.key`, generated when `PAYGATE_RECEIPT_KEYS` is unset);
- anything in `demo/`, including the seed script and the demo run script;
- findings that need the admin key, since its holder already controls the gateway;
- denial of service through request volume, and issues in third-party dependencies with no PayGate-specific impact (report those upstream).
