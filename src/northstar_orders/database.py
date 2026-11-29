"""SQLite connections and versioned order schema initialization."""

from contextlib import contextmanager
from pathlib import Path
import re
import sqlite3
from collections.abc import Iterator

DatabasePath = str | Path


@contextmanager
def connect(database_path: DatabasePath, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
    """Open one connection and transaction, commit on success, always close.

    Foreign keys are enabled before BEGIN (SQLite ignores changes inside a
    transaction). Reads share a snapshot across the repository's two queries.
    """
    connection = sqlite3.connect(database_path, timeout=5.0, isolation_level=None)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


ORDERS_V0 = """
CREATE TABLE orders (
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
"""
ORDER_ITEMS_V0 = """
CREATE TABLE order_items (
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
"""
ORDERS_LISTING_V0 = """
CREATE INDEX orders_listing ON orders(created_at DESC, id ASC)
"""

SALES_CHANNEL_COLUMN = (
    "sales_channel TEXT NOT NULL DEFAULT 'unknown' "
    "CHECK (sales_channel IN ('online', 'retail', 'partner', 'unknown'))"
)
# SQLite appends the new column before the closing parenthesis of the table definition.
ORDERS_V1 = ORDERS_V0.replace("\n) STRICT", f", {SALES_CHANNEL_COLUMN}\n) STRICT")
SCHEMA_VERSION = 1


def _normalize_ddl(sql: str) -> str:
    # ALTER TABLE preserves legacy whitespace and can place the comma on another line.
    return re.sub(r"\s*([(),])\s*", r"\1", " ".join(sql.split()))


def _schema_matches(schema: dict[str, str], orders: str) -> bool:
    expected = {"orders": orders, "order_items": ORDER_ITEMS_V0, "orders_listing": ORDERS_LISTING_V0}
    return schema == {name: _normalize_ddl(sql) for name, sql in expected.items()}


def _schema(connection: sqlite3.Connection) -> dict[str, str]:
    return {
        row["name"]: _normalize_ddl(row["sql"])
        for row in connection.execute(
            "SELECT name, sql FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*'"
        )
    }


def _set_schema_version(connection: sqlite3.Connection) -> None:
    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def initialize_database(database_path: DatabasePath) -> None:
    """Initialize fresh storage or upgrade the supported legacy schema atomically."""
    with connect(database_path, immediate=True) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, SCHEMA_VERSION):
            raise sqlite3.DatabaseError(f"Unsupported orders schema version {version}")

        schema = _schema(connection)
        if version == SCHEMA_VERSION:
            if not _schema_matches(schema, ORDERS_V1):
                raise sqlite3.DatabaseError("Orders schema does not match its version")
            return

        if not schema:
            connection.execute(ORDERS_V1)
            connection.execute(ORDER_ITEMS_V0)
            connection.execute(ORDERS_LISTING_V0)
        elif _schema_matches(schema, ORDERS_V0):
            connection.execute(f"ALTER TABLE orders ADD COLUMN {SALES_CHANNEL_COLUMN}")
        else:
            raise sqlite3.DatabaseError("Orders schema does not match the supported legacy schema")

        if not _schema_matches(_schema(connection), ORDERS_V1):
            raise sqlite3.DatabaseError("Orders schema upgrade did not produce the expected schema")
        _set_schema_version(connection)
