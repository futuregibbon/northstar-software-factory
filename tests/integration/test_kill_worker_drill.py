"""Kill-the-worker drill: SIGKILL the relay mid-batch; no order is lost or shipped twice.

Automatic by default. For the manual drill, set NORTHSTAR_DRILL_PIDFILE: the test
writes the worker's PID there and waits for a person to `kill -9` it.
"""

import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from test_postgresql_application import app_accounts, app_target, client  # noqa: F401
from test_postgresql_stage2 import isolated_pg  # noqa: F401

WORKER = Path(__file__).with_name("drill_worker.py")
MANUAL_PIDFILE = os.environ.get("NORTHSTAR_DRILL_PIDFILE")
ORDERS = int(os.environ.get("NORTHSTAR_DRILL_ORDERS", "300"))
ORDER = {
    "customer_reference": "synthetic-customer-drill",
    "currency": "GBP",
    "sales_channel": "online",
    "items": [{"sku": "DEMO-DRILL", "quantity": 1, "unit_price_minor": 500}],
}


def count(admin, query):
    return int(admin(query, "-tA").strip())


def wait_for(condition, timeout, message):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError(message)


def start_worker():
    return subprocess.Popen([sys.executable, str(WORKER)], env=os.environ.copy(),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def test_killing_the_worker_mid_batch_loses_and_duplicates_nothing(app_target, client):  # noqa: F811
    _settings, _connect, _close, admin = app_target
    admin("""
        CREATE SCHEMA drill;
        CREATE TABLE drill.received (order_id uuid NOT NULL, at timestamptz DEFAULT clock_timestamp());
        CREATE TABLE drill.shipped (order_id uuid PRIMARY KEY);
        GRANT USAGE ON SCHEMA drill TO northstar_app;
        GRANT SELECT, INSERT ON drill.received, drill.shipped TO northstar_app;
    """)
    for _ in range(ORDERS):
        assert client.post("/orders", json=ORDER).status_code == 201

    received = lambda: count(admin, "SELECT count(*) FROM drill.received;")  # noqa: E731
    unsent = lambda: count(admin, "SELECT count(*) FROM northstar.outbox WHERE sent_at IS NULL;")  # noqa: E731

    worker = start_worker()
    try:
        if MANUAL_PIDFILE:
            Path(MANUAL_PIDFILE).write_text(f"{worker.pid}\n")
            print(f"\nDRILL: worker PID {worker.pid} is delivering {ORDERS} orders. Kill it: kill -9 {worker.pid}",
                  file=sys.__stderr__, flush=True)
            wait_for(lambda: worker.poll() is not None, 300, "nobody killed the worker within 5 minutes")
        else:
            # Kill once the second batch of 100 is half delivered.
            wait_for(lambda: received() >= 150, 60, "worker never reached the kill point")
            worker.send_signal(signal.SIGKILL)
            worker.wait(10)
        assert worker.returncode == -signal.SIGKILL, f"worker exited {worker.returncode}, not by SIGKILL"
        assert unsent() > 0, "the worker finished before the kill; kill it sooner"
        at_kill = {"received": received(), "unsent": unsent()}

        worker = start_worker()
        wait_for(lambda: unsent() == 0, 300, "restarted worker did not drain the outbox")
    finally:
        worker.kill()
        worker.wait(10)

    orders = count(admin, "SELECT count(*) FROM northstar.orders;")
    total_received = received()
    shipped = count(admin, "SELECT count(*) FROM drill.shipped;")
    lost = count(admin, "SELECT count(*) FROM northstar.orders o "
                        "WHERE NOT EXISTS (SELECT 1 FROM drill.shipped s WHERE s.order_id = o.id);")
    print(f"\nDRILL RESULT: orders={orders} at_kill={at_kill} received={total_received} "
          f"redelivered={total_received - orders} shipped={shipped} lost={lost}", file=sys.__stderr__)

    assert orders == ORDERS
    assert lost == 0, "an order was never shipped"
    assert shipped == orders, "an order was shipped more than once"
    assert total_received > orders, "no redelivery happened, so the kill missed the at-least-once gap"
