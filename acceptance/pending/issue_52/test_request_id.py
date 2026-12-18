"""Acceptance for issue #52: correlate requests with an X-Request-ID header.

Every response, errors included, carries X-Request-ID. A valid client value
(1-64 chars of letters, digits, . _ -) is echoed; anything else is replaced
by a fresh UUID4, never echoed.
"""

from uuid import UUID

import pytest

from security_fixtures import authenticated_client

MISSING_ORDER = "/orders/00000000-0000-4000-8000-000000000000"


def assert_uuid4(value):
    assert value, "no X-Request-ID on the response"
    assert UUID(value).version == 4


def test_1_generated_when_absent_and_unique(app_target, app_accounts):
    with authenticated_client(app_accounts[1]["operator"]) as client:
        first = client.get("/orders").headers.get("X-Request-ID")
        second = client.get("/orders").headers.get("X-Request-ID")
    assert_uuid4(first)
    assert_uuid4(second)
    assert first != second


@pytest.mark.parametrize("value", ["abc", "client-trace_42.retry", "a" * 64])
def test_2_valid_client_value_is_echoed(app_target, app_accounts, value):
    with authenticated_client(app_accounts[1]["operator"]) as client:
        response = client.get("/orders", headers={"X-Request-ID": value})
    assert response.headers.get("X-Request-ID") == value


@pytest.mark.parametrize("value", ["a" * 65, "has space", "semi;colon", "<script>"])
def test_3_invalid_client_value_is_replaced(app_target, app_accounts, value):
    with authenticated_client(app_accounts[1]["operator"]) as client:
        response = client.get("/orders", headers={"X-Request-ID": value})
    returned = response.headers.get("X-Request-ID")
    assert returned != value
    assert_uuid4(returned)


def test_4_error_responses_carry_it(app_target, app_accounts):
    with authenticated_client(app_accounts[1]["operator"]) as client:
        not_found = client.get(MISSING_ORDER)
        invalid = client.post("/orders", json={"items": []})
    assert not_found.status_code == 404
    assert_uuid4(not_found.headers.get("X-Request-ID"))
    assert invalid.status_code in (400, 422)
    assert_uuid4(invalid.headers.get("X-Request-ID"))
