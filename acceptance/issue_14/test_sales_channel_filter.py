"""Acceptance for issue #14: the orders list can be filtered by sales channel.

Written as plain behaviour, so a reader can check it against the spec.
Uses the demo API with a throwaway SQLite file and synthetic data.
"""

from fastapi.testclient import TestClient
import pytest

from northstar_orders.main import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "acceptance.sqlite3")) as client:
        yield client


def create_order(client, channel, number):
    order = {
        "tenant_id": "synthetic-tenant-001",
        "customer_reference": f"synthetic-customer-{number:03}",
        "currency": "GBP",
        "sales_channel": channel,
        "items": [{"sku": f"DEMO-{number}", "quantity": 1, "unit_price_minor": 1000}],
    }
    assert client.post("/orders", json=order).status_code == 201


def create_mixed_orders(client):
    """10 orders: 3 partner, 4 online, 3 retail, interleaved."""
    channels = ["online", "partner", "retail", "online", "partner",
                "retail", "online", "partner", "retail", "online"]
    for number, channel in enumerate(channels):
        create_order(client, channel, number)


def list_orders(client, **params):
    response = client.get("/orders", params=params)
    assert response.status_code == 200
    return response.json()


def test_filter_returns_only_orders_from_that_channel(client):
    create_mixed_orders(client)
    body = list_orders(client, sales_channel="partner")
    assert len(body["items"]) == 3
    assert {order["sales_channel"] for order in body["items"]} == {"partner"}


def test_unknown_is_a_valid_channel_to_filter_by(client):
    create_mixed_orders(client)
    assert list_orders(client, sales_channel="unknown")["items"] == []


def test_without_the_filter_all_channels_are_returned(client):
    create_mixed_orders(client)
    assert len(list_orders(client, limit=100)["items"]) == 10


def test_an_invalid_channel_is_rejected_with_422(client):
    create_mixed_orders(client)
    assert client.get("/orders", params={"sales_channel": "fax"}).status_code == 422


def test_filtering_happens_before_paging(client):
    create_mixed_orders(client)
    first = list_orders(client, sales_channel="partner", limit=2)
    assert len(first["items"]) == 2
    assert first["has_more"] is True
    last = list_orders(client, sales_channel="partner", limit=2, offset=2)
    assert len(last["items"]) == 1
    assert last["has_more"] is False
