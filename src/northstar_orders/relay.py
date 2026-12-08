"""Relay worker: deliver unsent outbox events to fulfilment, at least once."""

import argparse
import time

from northstar_orders.postgresql.runtime import RuntimeDatabase, Settings

BATCH = 100


def relay_once(database: RuntimeDatabase) -> int:
    """Deliver every unsent entry; return how many were marked sent."""
    total = 0
    while True:
        with database.operation(write=True) as connection:
            rows = connection.execute("""
                SELECT ob.id, ob.order_id, o.tenant_id
                FROM northstar.outbox ob JOIN northstar.orders o ON o.id = ob.order_id
                WHERE ob.sent_at IS NULL AND ob.event_type = 'order_created'
                ORDER BY ob.created_at, ob.id LIMIT %s FOR UPDATE OF ob SKIP LOCKED
            """, (BATCH,)).fetchall()
            for row in rows:
                # Duplicates are ignored, so redelivery after a crash is harmless.
                connection.execute("""
                    INSERT INTO northstar.fulfilment (order_id, tenant_id) VALUES (%s, %s)
                    ON CONFLICT (order_id) DO NOTHING
                """, (row["order_id"], row["tenant_id"]))
            if rows:
                connection.execute(
                    "UPDATE northstar.outbox SET sent_at = clock_timestamp() WHERE id = ANY(%s::uuid[])",
                    ([row["id"] for row in rows],),
                )
        total += len(rows)
        if len(rows) < BATCH:
            return total


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="run one pass and exit")
    options = parser.parse_args()
    database = RuntimeDatabase(Settings.from_environment())
    while True:
        relay_once(database)
        if options.once:
            return
        time.sleep(1)


if __name__ == "__main__":
    main()
