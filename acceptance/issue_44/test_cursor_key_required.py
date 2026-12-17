"""Acceptance for issue #44: refuse to start without a cursor signing key.

A missing or weak key must stop the PostgreSQL app at startup with an error
that names the variable but never its value. With a shared key, cursors work
across app instances (restarts, replicas); under a different key they get a 400.
"""

from fastapi.testclient import TestClient
import pytest

from security_fixtures import ORIGIN, authenticated_client

SECRET_LOOKING_SHORT_KEY = "short-synthetic-key-31-chars-xx"  # 31 characters


def start():
    """Create the PostgreSQL app and run its startup. Returns the raised error, or None."""
    from northstar_orders.main import create_app
    try:
        with TestClient(create_app(), base_url=ORIGIN):
            return None
    except Exception as error:  # noqa: BLE001 - any startup failure counts
        return error


def order():
    return {
        "customer_reference": "synthetic-customer",
        "currency": "GBP",
        "sales_channel": "online",
        "items": [{"sku": "DEMO-1", "quantity": 1, "unit_price_minor": 100}],
    }


@pytest.mark.parametrize("value", [None, "", SECRET_LOOKING_SHORT_KEY])
def test_1_startup_fails_without_a_usable_key(app_target, app_accounts, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("NORTHSTAR_CURSOR_KEY")
    else:
        monkeypatch.setenv("NORTHSTAR_CURSOR_KEY", value)
    error = start()
    assert error is not None, "the app started without a usable cursor key"
    assert "NORTHSTAR_CURSOR_KEY" in str(error)
    if value:
        assert value not in str(error)


def test_2_startup_succeeds_with_a_32_character_key(app_target, app_accounts, monkeypatch):
    monkeypatch.setenv("NORTHSTAR_CURSOR_KEY", "k" * 32)
    assert start() is None


def first_page_cursor(credentials):
    with authenticated_client(credentials) as client:
        for _ in range(3):
            assert client.post("/orders", json=order()).status_code == 201
        page = client.get("/orders", params={"limit": 1})
        assert page.status_code == 200
        cursor = page.json()["next_cursor"]
        assert cursor
        return cursor


def test_3_a_new_instance_with_the_same_key_accepts_the_cursor(app_target, app_accounts):
    operator = app_accounts[1]["operator"]
    cursor = first_page_cursor(operator)
    with authenticated_client(operator) as restarted:
        response = restarted.get("/orders", params={"limit": 1, "cursor": cursor})
    assert response.status_code == 200
    assert len(response.json()["items"]) == 1


def test_4_an_instance_with_a_different_key_rejects_the_cursor(app_target, app_accounts, monkeypatch):
    operator = app_accounts[1]["operator"]
    cursor = first_page_cursor(operator)
    monkeypatch.setenv("NORTHSTAR_CURSOR_KEY", "a-different-synthetic-cursor-key-0123456789")
    with authenticated_client(operator) as other:
        response = other.get("/orders", params={"limit": 1, "cursor": cursor})
    assert response.status_code == 400
