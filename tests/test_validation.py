import pytest

from conftest import action_body


def _post(client, agent, body):
    return client.post("/v1/actions", json=body, headers=agent["headers"])


def _assert_422(response, field):
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["details"]["field"] == field


@pytest.mark.parametrize(
    "field", ["client_action_id", "endpoint", "payee", "amount_cents", "currency", "risk_tier"]
)
def test_missing_field_is_422_with_field_name(client, demo_agent, field):
    body = action_body()
    del body[field]
    _assert_422(_post(client, demo_agent, body), field)


def test_amount_as_float_is_422(client, demo_agent):
    _assert_422(_post(client, demo_agent, action_body(amount_cents=120.0)), "amount_cents")


def test_amount_as_string_is_422(client, demo_agent):
    _assert_422(_post(client, demo_agent, action_body(amount_cents="12000")), "amount_cents")


def test_amount_zero_is_422(client, demo_agent):
    _assert_422(_post(client, demo_agent, action_body(amount_cents=0)), "amount_cents")


def test_amount_over_limit_is_422(client, demo_agent):
    _assert_422(_post(client, demo_agent, action_body(amount_cents=100000001)), "amount_cents")


def test_bad_client_action_id_charset_is_422(client, demo_agent):
    _assert_422(_post(client, demo_agent, action_body(client_action_id="bad id!!")), "client_action_id")


def test_client_action_id_too_short_is_422(client, demo_agent):
    _assert_422(_post(client, demo_agent, action_body(client_action_id="short")), "client_action_id")


def test_lowercase_currency_is_422(client, demo_agent):
    _assert_422(_post(client, demo_agent, action_body(currency="usd")), "currency")


def test_unknown_risk_tier_is_422(client, demo_agent):
    _assert_422(_post(client, demo_agent, action_body(risk_tier="extreme")), "risk_tier")


def test_metadata_over_2048_bytes_is_422(client, demo_agent):
    _assert_422(_post(client, demo_agent, action_body(metadata={"note": "x" * 2100})), "metadata")


def test_metadata_over_20_keys_is_422(client, demo_agent):
    metadata = {f"k{i}": i for i in range(21)}
    _assert_422(_post(client, demo_agent, action_body(metadata=metadata)), "metadata")


def test_unknown_top_level_field_is_400(client, demo_agent):
    response = _post(client, demo_agent, action_body(surprise=True))
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


def test_malformed_json_is_400(client, demo_agent):
    response = client.post(
        "/v1/actions",
        content=b'{"client_action_id": ',
        headers={**demo_agent["headers"], "Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"
