"""Acceptance: the real product path (login + PostgreSQL) works end to end.

This proves the exam reaches PostgreSQL, so later acceptance tests (outbox,
worker, retries) can rely on `pg_client` and `pg_admin`.
"""


def new_order():
    return {
        "customer_reference": "synthetic-customer-pg",
        "currency": "GBP",
        "sales_channel": "online",
        "items": [{"sku": "DEMO-PG", "quantity": 2, "unit_price_minor": 1250}],
    }


def test_an_order_created_through_the_api_is_stored_in_postgresql(pg_client, pg_admin):
    created = pg_client.post("/orders", json=new_order())
    assert created.status_code == 201
    order_id = created.json()["id"]

    fetched = pg_client.get(f"/orders/{order_id}")
    assert fetched.status_code == 200
    assert fetched.json()["total_minor"] == 2500

    listed = pg_client.get("/orders")
    assert [order["id"] for order in listed.json()["items"]] == [order_id]

    # Check the database directly, not only what the API says.
    stored = pg_admin(f"SELECT total_minor FROM northstar.orders WHERE id = '{order_id}';", "-tA")
    assert stored.strip() == "2500"
