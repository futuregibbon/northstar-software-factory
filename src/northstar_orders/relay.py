"""Relay worker: deliver unsent outbox events to fulfilment, at least once."""

import argparse
import logging
import time

from northstar_orders.postgresql.runtime import RuntimeDatabase, Settings

BATCH = 100
MAX_ATTEMPTS = 5

logger = logging.getLogger("northstar_orders.relay")


def deliver_to_fulfilment(connection, event) -> None:
    # Duplicates are ignored, so redelivery after a crash is harmless.
    connection.execute("""
        INSERT INTO northstar.fulfilment (order_id, tenant_id) VALUES (%s, %s)
        ON CONFLICT (order_id) DO NOTHING
    """, (event["order_id"], event["tenant_id"]))


def _record_failure(connection, event, error: Exception) -> None:
    row = connection.execute("""
        UPDATE northstar.outbox SET attempts = attempts + 1, last_error = %s,
            next_attempt_at = clock_timestamp() + make_interval(secs => power(2, attempts + 1)::float8)
        WHERE id = %s RETURNING attempts
    """, (f"{type(error).__name__}: {error}", event["id"])).fetchone()
    attempts = row["attempts"]
    if attempts >= MAX_ATTEMPTS:
        connection.execute(
            "UPDATE northstar.outbox SET dead_lettered_at = clock_timestamp() WHERE id = %s", (event["id"],))
        logger.error("relay event %s dead-lettered after %d attempts: %s", event["id"], attempts, error)
    else:
        logger.warning("relay event %s failed (attempt %d): %s", event["id"], attempts, error)


def relay_once(database: RuntimeDatabase, deliver=deliver_to_fulfilment) -> int:
    """Deliver every due unsent entry, each on its own; return how many were marked sent."""
    total = 0
    while True:
        sent = 0
        with database.operation(write=True) as connection:
            rows = connection.execute("""
                SELECT ob.id, ob.order_id, o.tenant_id
                FROM northstar.outbox ob JOIN northstar.orders o ON o.id = ob.order_id
                WHERE ob.sent_at IS NULL AND ob.event_type = 'order_created'
                  AND ob.dead_lettered_at IS NULL
                  AND (ob.next_attempt_at IS NULL OR ob.next_attempt_at <= clock_timestamp())
                ORDER BY ob.created_at, ob.id LIMIT %s FOR UPDATE OF ob SKIP LOCKED
            """, (BATCH,)).fetchall()
            for row in rows:
                try:
                    with connection.transaction():  # savepoint: undo a half-done delivery
                        deliver(connection, row)
                        connection.execute(
                            "UPDATE northstar.outbox SET sent_at = clock_timestamp() WHERE id = %s",
                            (row["id"],))
                    sent += 1
                except Exception as error:
                    _record_failure(connection, row, error)
        total += sent
        if len(rows) < BATCH:
            return total


def run_continuously(database: RuntimeDatabase, *, interval: float = 1.0, max_passes: int | None = None) -> None:
    passes = 0
    while max_passes is None or passes < max_passes:
        passes += 1
        try:
            relay_once(database)
        except Exception:
            logger.exception("relay pass failed")
        time.sleep(interval)


def list_dead_letters(database: RuntimeDatabase) -> None:
    with database.operation() as connection:
        rows = connection.execute("""
            SELECT id, order_id, attempts, last_error FROM northstar.outbox
            WHERE dead_lettered_at IS NOT NULL ORDER BY dead_lettered_at, id
        """).fetchall()
    for row in rows:
        error = " ".join(str(row["last_error"]).split())
        print(f"{row['id']} order={row['order_id']} attempts={row['attempts']} error={error}")


def redrive(database: RuntimeDatabase, event_id: str) -> None:
    with database.operation(write=True) as connection:
        connection.execute("""
            UPDATE northstar.outbox SET attempts = 0, last_error = NULL,
                next_attempt_at = NULL, dead_lettered_at = NULL
            WHERE id = %s
        """, (event_id,))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="run one pass and exit")
    parser.add_argument("--dead-letters", action="store_true", help="list dead-lettered events and exit")
    parser.add_argument("--redrive", metavar="EVENT_ID", help="reset a dead-lettered event and exit")
    options = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    database = RuntimeDatabase(Settings.from_environment())
    if options.dead_letters:
        list_dead_letters(database)
    elif options.redrive:
        redrive(database, options.redrive)
    elif options.once:
        relay_once(database)
    else:
        run_continuously(database)


if __name__ == "__main__":
    main()
