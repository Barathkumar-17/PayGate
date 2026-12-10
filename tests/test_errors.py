import json
import logging
import sys

from fastapi.testclient import TestClient

from conftest import action_body


def _events(caplog):
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == "paygate"]


def test_unhandled_exception_is_500_with_no_detail_and_is_logged(client, demo_agent, monkeypatch, caplog):
    main = sys.modules["app.main"]

    def explode(*_args, **_kwargs):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(main.policy, "evaluate", explode)
    quiet = TestClient(main.app, raise_server_exceptions=False)
    with caplog.at_level(logging.INFO, logger="paygate"):
        response = quiet.post("/v1/actions", json=action_body(), headers=demo_agent["headers"])
    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "internal_error", "message": "internal error", "details": {}}
    }
    assert "secret internal detail" not in response.text
    [logged] = [e for e in _events(caplog) if e["event"] == "internal_error"]
    assert logged["error"] == "RuntimeError"
    assert logged["path"] == "/v1/actions"


def test_execution_events_are_logged_with_action_id_and_state(client, demo_agent, caplog):
    with caplog.at_level(logging.INFO, logger="paygate"):
        body = client.post("/v1/actions", json=action_body(), headers=demo_agent["headers"]).json()
    events = [e for e in _events(caplog) if e.get("action_id") == body["id"]]
    assert [(e["event"], e["state"]) for e in events] == [
        ("action_decided", "allowed"),
        ("action_executed", "executed"),
    ]


def test_paygate_logger_has_its_own_handler(client):
    logger = logging.getLogger("paygate")
    assert logger.handlers
    assert logger.isEnabledFor(logging.INFO)
