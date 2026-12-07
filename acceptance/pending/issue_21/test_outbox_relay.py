"""Acceptance for issue #21: transactional outbox and relay worker.

Each test is numbered after the issue's acceptance point it checks.
"""

import os
import subprocess
import sys

ORDER = {
    "customer_reference": "synthetic-customer-outbox",
    "currency": "GBP",
    "sales_channel": "online",
    "items": [{"sku": "DEMO-OUT", "quantity": 1, "unit_price_minor": 500}],
}


def sql(pg_admin, query):
    """One value or row from the database, as text."""
    return pg_admin(query, "-tA").strip()


def create_order(pg_client):
    response = pg_client.post("/orders", json=ORDER)
    assert response.status_code == 201
    return response.json()["id"]


def run_relay_once():
    result = subprocess.run(
        [sys.executable, "-m", "northstar_orders.relay", "--once"],
        env=os.environ.copy(), capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, f"relay exited {result.returncode}"


def test_1_creating_an_order_records_one_unsent_outbox_entry(pg_client, pg_admin):
    order_id = create_order(pg_client)

    assert sql(pg_admin, f"""
        SELECT event_type, sent_at IS NULL FROM northstar.outbox WHERE order_id = '{order_id}';
    """) == "order_created|t"


def test_2_a_failed_order_save_adds_no_outbox_entry(pg_client, pg_admin):
    # Make the order's item insert fail partway through the transaction.
    pg_admin("ALTER TABLE northstar.order_items "
             "ADD CONSTRAINT injected_failure CHECK (sku <> 'DEMO-OUT');")

    assert pg_client.post("/orders", json=ORDER).status_code == 500

    assert sql(pg_admin, "SELECT count(*) FROM northstar.orders;") == "0"
    assert sql(pg_admin, "SELECT count(*) FROM northstar.outbox;") == "0"


def test_3_one_relay_pass_delivers_every_unsent_entry_and_marks_it_sent(pg_client, pg_admin):
    order_ids = sorted(create_order(pg_client) for _ in range(3))

    run_relay_once()

    delivered = sql(pg_admin, "SELECT order_id, tenant_id FROM northstar.fulfilment ORDER BY order_id;")
    tenant = pg_client.get("/auth/session").json()["tenant_id"]
    assert delivered.splitlines() == [f"{order_id}|{tenant}" for order_id in order_ids]
    assert sql(pg_admin, "SELECT count(*) FROM northstar.outbox WHERE sent_at IS NULL;") == "0"


def test_4_a_relay_pass_with_nothing_unsent_changes_nothing(pg_client, pg_admin):
    create_order(pg_client)
    run_relay_once()
    snapshot = "SELECT (SELECT count(*) FROM northstar.fulfilment), " \
               "(SELECT string_agg(sent_at::text, ',' ORDER BY order_id) FROM northstar.outbox);"
    before = sql(pg_admin, snapshot)

    run_relay_once()

    assert sql(pg_admin, snapshot) == before


def test_5_a_redelivered_event_is_recorded_once(pg_client, pg_admin):
    order_id = create_order(pg_client)
    run_relay_once()

    # Simulate a worker that delivered but crashed before marking the entry sent.
    pg_admin(f"UPDATE northstar.outbox SET sent_at = NULL WHERE order_id = '{order_id}';")
    run_relay_once()

    assert sql(pg_admin, f"SELECT count(*) FROM northstar.fulfilment WHERE order_id = '{order_id}';") == "1"
    assert sql(pg_admin, "SELECT count(*) FROM northstar.outbox WHERE sent_at IS NULL;") == "0"
