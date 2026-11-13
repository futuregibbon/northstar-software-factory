"""SQLite connections and initial schema; initialization is not migration."""

from contextlib import contextmanager
from pathlib import Path
import sqlite3
from collections.abc import Iterator

DatabasePath = str | Path


@contextmanager
def connect(database_path: DatabasePath) -> Iterator[sqlite3.Connection]:
    """Open one connection and transaction, commit on success, always close.

    Foreign keys are enabled before BEGIN (SQLite ignores changes inside a
    transaction). Reads share a snapshot across the repository's two queries.
    """
    connection = sqlite3.connect(database_path, timeout=5.0, isolation_level=None)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN")
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_database(database_path: DatabasePath) -> None:
    """Create missing tables atomically, propagating storage failures."""
    with connect(database_path) as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id TEXT PRIMARY KEY NOT NULL,
                tenant_id TEXT NOT NULL CHECK (
                    tenant_id = trim(tenant_id) AND length(trim(tenant_id)) BETWEEN 1 AND 100
                ),
                customer_reference TEXT NOT NULL CHECK (
                    customer_reference = trim(customer_reference)
                    AND length(trim(customer_reference)) BETWEEN 1 AND 100
                ),
                currency TEXT NOT NULL CHECK (currency = 'GBP'),
                total_minor INTEGER NOT NULL CHECK (total_minor >= 0),
                created_at TEXT NOT NULL
            ) STRICT
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS order_items (
                order_id TEXT NOT NULL REFERENCES orders(id),
                line_position INTEGER NOT NULL CHECK (line_position BETWEEN 0 AND 99),
                sku TEXT NOT NULL CHECK (
                    sku = trim(sku) AND length(trim(sku)) BETWEEN 1 AND 64
                ),
                quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 10000),
                unit_price_minor INTEGER NOT NULL CHECK (unit_price_minor BETWEEN 0 AND 100000000),
                PRIMARY KEY (order_id, line_position),
                UNIQUE (order_id, sku)
            ) STRICT
        """)
        connection.execute("""
            CREATE INDEX IF NOT EXISTS orders_listing ON orders(created_at DESC, id ASC)
        """)
