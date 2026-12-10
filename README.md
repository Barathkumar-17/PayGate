# PayGate

PayGate sits between an AI agent and a money-moving API. The agent asks PayGate to move money; PayGate checks the request against a policy, holds it for a human when the amount or risk needs one, calls the money-moving API at most once per request, and writes a signed receipt for every execution. The agent never holds the upstream credential.

## Dependencies

- `fastapi`: HTTP surface.
- `uvicorn`: ASGI server for running the app.
- `pydantic` (v2): request validation, used by FastAPI.
- `pytest`: test runner.
- `httpx`: required by FastAPI's `TestClient`; used only by the tests, never in the core path.
