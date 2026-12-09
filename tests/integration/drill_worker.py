"""Relay worker for the kill-the-worker drill, delivering to a stand-in warehouse.

The warehouse is a separate system: each delivery commits on its own connection,
so killing the relay cannot roll it back. That opens the real at-least-once gap
between "warehouse has it" and "outbox marked sent".
"""

import os
import time

from northstar_orders import relay
from northstar_orders.postgresql.runtime import RuntimeDatabase, Settings

DELAY = float(os.environ.get("NORTHSTAR_DRILL_DELAY_MS", "10")) / 1000


def main() -> None:
    database = RuntimeDatabase(Settings.from_environment())
    warehouse = database._connect()  # autocommit: every statement commits at once

    def deliver_to_warehouse(_connection, event) -> None:
        time.sleep(DELAY)  # a slow remote call widens the window for the kill
        warehouse.execute("INSERT INTO drill.received (order_id) VALUES (%s)", (event["order_id"],))
        # Idempotent receiver: the order ID is the key, so a repeat ships nothing.
        warehouse.execute("INSERT INTO drill.shipped (order_id) VALUES (%s) ON CONFLICT DO NOTHING",
                          (event["order_id"],))

    while True:
        relay.relay_once(database, deliver=deliver_to_warehouse)
        time.sleep(0.2)


if __name__ == "__main__":
    main()
