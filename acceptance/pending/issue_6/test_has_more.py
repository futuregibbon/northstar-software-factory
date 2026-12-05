"""Acceptance for issue #6: the orders list says whether more orders exist.

Written as plain behaviour, so a reader can check it against the spec.
Uses a throwaway SQLite file with synthetic data.
"""

from fastapi.testclient import TestClient
import pytest

from northstar_orders.main import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "acceptance.sqlite3")) as client:
        yield client


def new_order(sku="DEMO-A"):
    return {
        "tenant_id": "synthetic-tenant-001",
        "customer_reference": "synthetic-customer-001",
        "currency": "GBP",
        "sales_channel": "online",
        "items": [{"sku": sku, "quantity": 2, "unit_price_minor": 1250}],
    }


def create_orders(client, count):
    for number in range(count):
        assert client.post("/orders", json=new_order(f"DEMO-{number}")).status_code == 201


def list_orders(client, **params):
    response = client.get("/orders", params=params)
    assert response.status_code == 200
    return response.json()


def test_the_orders_list_includes_a_has_more_field(client):
    create_orders(client, 1)
    assert isinstance(list_orders(client)["has_more"], bool)


def test_has_more_is_true_on_the_first_page_when_more_orders_follow(client):
    create_orders(client, 5)
    assert list_orders(client, limit=2)["has_more"] is True


def test_has_more_is_true_on_a_middle_page_when_more_orders_follow(client):
    create_orders(client, 5)
    assert list_orders(client, limit=2, offset=2)["has_more"] is True


def test_has_more_is_false_on_the_last_page(client):
    create_orders(client, 5)
    assert list_orders(client, limit=2, offset=4)["has_more"] is False


def test_has_more_is_false_when_the_page_exactly_fills_the_limit_with_nothing_after(client):
    create_orders(client, 3)
    assert list_orders(client, limit=3)["has_more"] is False


def test_has_more_is_false_for_an_empty_list(client):
    assert list_orders(client)["has_more"] is False


def test_existing_fields_items_limit_and_offset_are_unchanged(client):
    create_orders(client, 3)
    body = list_orders(client, limit=2, offset=1)
    assert len(body["items"]) == 2
    assert body["limit"] == 2
    assert body["offset"] == 1
