"""Acceptance for issue #27: relay retries with backoff and a dead-letter queue.

Each test is numbered after the issue's acceptance point it checks. Delivery
failures are injected through relay_once's `deliver` parameter (point 9).
"""

import logging
import os
import subprocess
import sys

ORDER = {
    "customer_reference": "synthetic-customer-dlq",
    "currency": "GBP",
    "sales_channel": "online",
    "items": [{"sku": "DEMO-DLQ", "quantity": 1, "unit_price_minor": 700}],
}
FAILURE = "synthetic delivery failure"


def sql(pg_admin, query):
    return pg_admin(query, "-tA").strip()


def create_order(pg_client):
    response = pg_client.post("/orders", json=ORDER)
    assert response.status_code == 201
    return response.json()["id"]


def database():
    from northstar_orders.postgresql.runtime import RuntimeDatabase, Settings
    return RuntimeDatabase(Settings.from_environment())


def failing_for(*order_ids):
    """Deliver normally, then fail for the chosen orders, so a half-done delivery must be undone."""
    from northstar_orders import relay

    def deliver(connection, event):
        relay.deliver_to_fulfilment(connection, event)
        if str(event["order_id"]) in order_ids:
            raise RuntimeError(FAILURE)
    return deliver


def outbox(pg_admin, order_id, columns):
    return sql(pg_admin, f"SELECT {columns} FROM northstar.outbox WHERE order_id = '{order_id}';")


def make_everything_due(pg_admin):
    pg_admin("UPDATE northstar.outbox SET next_attempt_at = clock_timestamp() - interval '1 second';")


def dead_letter(pg_admin, order_id):
    from northstar_orders import relay
    db = database()
    for _ in range(5):
        relay.relay_once(db, deliver=failing_for(order_id))
        make_everything_due(pg_admin)
    assert outbox(pg_admin, order_id, "dead_lettered_at IS NOT NULL") == "t"


def run_relay(*arguments):
    result = subprocess.run(
        [sys.executable, "-m", "northstar_orders.relay", *arguments],
        env=os.environ.copy(), capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, f"relay {arguments} exited {result.returncode}"
    return result.stdout


def test_1_one_failing_event_does_not_block_the_others(pg_client, pg_admin):
    from northstar_orders import relay
    first, bad, last = (create_order(pg_client) for _ in range(3))

    relay.relay_once(database(), deliver=failing_for(bad))

    delivered = sql(pg_admin, "SELECT order_id FROM northstar.fulfilment ORDER BY order_id;")
    assert delivered.splitlines() == sorted([first, last])
    assert sql(pg_admin, "SELECT order_id FROM northstar.outbox WHERE sent_at IS NULL;") == bad


def test_2_a_failed_event_leaves_no_fulfilment_and_records_the_attempt(pg_client, pg_admin):
    from northstar_orders import relay
    order_id = create_order(pg_client)

    relay.relay_once(database(), deliver=failing_for(order_id))

    assert sql(pg_admin, f"SELECT count(*) FROM northstar.fulfilment WHERE order_id = '{order_id}';") == "0"
    assert outbox(pg_admin, order_id, "attempts, sent_at IS NULL") == "1|t"
    assert FAILURE in outbox(pg_admin, order_id, "last_error")


def test_3_retries_wait_2_4_8_16_seconds(pg_client, pg_admin):
    from northstar_orders import relay
    order_id = create_order(pg_client)
    db, deliver = database(), failing_for(order_id)

    for attempt in range(1, 5):
        relay.relay_once(db, deliver=deliver)
        wait = float(outbox(pg_admin, order_id,
                            "extract(epoch FROM next_attempt_at - clock_timestamp())"))
        assert 2 ** attempt - 2 < wait <= 2 ** attempt, f"after attempt {attempt}: {wait}s"

        relay.relay_once(db, deliver=deliver)  # not due yet: must not be tried
        assert outbox(pg_admin, order_id, "attempts") == str(attempt)
        make_everything_due(pg_admin)


def test_4_the_fifth_failure_dead_letters_the_event_for_good(pg_client, pg_admin):
    from northstar_orders import relay
    order_id = create_order(pg_client)

    dead_letter(pg_admin, order_id)
    relay.relay_once(database())  # delivery would now succeed, but it must not be tried

    assert outbox(pg_admin, order_id, "attempts, sent_at IS NULL") == "5|t"
    assert sql(pg_admin, "SELECT count(*) FROM northstar.fulfilment;") == "0"


def test_5_an_operator_can_list_dead_lettered_events(pg_client, pg_admin):
    order_id, healthy = create_order(pg_client), create_order(pg_client)
    dead_letter(pg_admin, order_id)
    event_id = outbox(pg_admin, order_id, "id")

    listing = run_relay("--dead-letters")

    lines = [line for line in listing.splitlines() if event_id in line]
    assert len(lines) == 1, listing
    assert order_id in lines[0] and "5" in lines[0] and FAILURE in lines[0]
    assert healthy not in listing


def test_6_an_operator_can_redrive_a_dead_lettered_event(pg_client, pg_admin):
    order_id = create_order(pg_client)
    dead_letter(pg_admin, order_id)

    run_relay("--redrive", outbox(pg_admin, order_id, "id"))
    assert outbox(pg_admin, order_id, "attempts, dead_lettered_at IS NULL") == "0|t"

    run_relay("--once")
    assert sql(pg_admin, f"SELECT count(*) FROM northstar.fulfilment WHERE order_id = '{order_id}';") == "1"
    assert outbox(pg_admin, order_id, "sent_at IS NOT NULL") == "t"


def test_7_failures_and_dead_letters_are_logged_with_the_event_id(pg_client, pg_admin, caplog):
    caplog.set_level(logging.WARNING, logger="northstar_orders.relay")
    order_id = create_order(pg_client)

    dead_letter(pg_admin, order_id)

    event_id = outbox(pg_admin, order_id, "id")
    mine = [r for r in caplog.records if r.name == "northstar_orders.relay" and event_id in r.getMessage()]
    assert sum(r.levelno == logging.WARNING for r in mine) >= 4
    assert sum(r.levelno == logging.ERROR for r in mine) >= 1


def test_8_an_error_in_one_pass_does_not_stop_the_worker(pg_client, monkeypatch, caplog):
    from northstar_orders import relay
    caplog.set_level(logging.ERROR, logger="northstar_orders.relay")
    passes = []

    def flaky_pass(database, *args, **kwargs):
        passes.append(1)
        if len(passes) == 1:
            raise RuntimeError("synthetic pass failure")
        return 0
    monkeypatch.setattr(relay, "relay_once", flaky_pass)

    relay.run_continuously(database(), interval=0, max_passes=3)

    assert len(passes) == 3
    assert any(r.levelno == logging.ERROR for r in caplog.records)
