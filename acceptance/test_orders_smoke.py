"""Acceptance: the Orders API basics a customer relies on.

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


def test_a_created_order_can_be_fetched_back(client):
    created = client.post("/orders", json=new_order())
    assert created.status_code == 201

    fetched = client.get(created.headers["Location"])
    assert fetched.status_code == 200
    assert fetched.json()["id"] == created.json()["id"]


def test_created_orders_appear_in_the_list(client):
    for sku in ("DEMO-A", "DEMO-B", "DEMO-C"):
        assert client.post("/orders", json=new_order(sku)).status_code == 201

    listed = client.get("/orders")
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 3
