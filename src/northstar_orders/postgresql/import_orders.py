"""Preflight and import an offline SQLite orders snapshot into PostgreSQL."""

import argparse
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from getpass import GetPassWarning, getpass
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from uuid import UUID, uuid4
import warnings

import psycopg
from pydantic import ValidationError

from northstar_orders.database import ORDERS_V1, _schema, _schema_matches
from northstar_orders.domain import calculate_total_minor
from northstar_orders.models import OrderResponse
from northstar_orders.postgresql.migrate import (
    MigrationError, locked_migration_transaction, require_current_schema,
)

SOURCE_VERSION = 1
TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


@dataclass(frozen=True)
class Snapshot:
    orders: tuple[tuple[UUID, str, str, str, int, datetime, str], ...]
    items: tuple[tuple[UUID, int, str, int, int], ...]
    sha256: str


def _parse_id(value: str, label: str) -> UUID:
    try:
        identifier = UUID(value)
    except ValueError:
        raise MigrationError(f"{label} has an invalid UUID") from None
    if str(identifier) != value:
        raise MigrationError(f"{label} has a noncanonical UUID")
    return identifier


def _parse_timestamp(value: str, label: str) -> datetime:
    if not TIMESTAMP.fullmatch(value):
        raise MigrationError(f"{label} has an unsupported timestamp or precision")
    try:
        return datetime.fromisoformat(value).astimezone(UTC)
    except (ValueError, OverflowError):
        raise MigrationError(f"{label} has an invalid timestamp") from None


def preflight(source: Path) -> Snapshot:
    """Read and validate one SQLite snapshot without opening it for writes."""
    try:
        source = source.resolve(strict=True)
        if not source.is_file():
            raise MigrationError("SQLite source must be an existing regular file")
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema = OFF")
            db.execute("PRAGMA query_only = ON")
            db.execute("BEGIN")
            if db.execute("PRAGMA user_version").fetchone()[0] != SOURCE_VERSION:
                raise MigrationError("Expected SQLite source schema version 1")
            if not _schema_matches(_schema(db), ORDERS_V1):
                raise MigrationError("SQLite source schema does not match version 1")
            orders = db.execute("""
                SELECT id, tenant_id, customer_reference, currency, total_minor, created_at, sales_channel
                FROM orders ORDER BY id
            """).fetchall()
            items = db.execute("""
                SELECT order_id, line_position, sku, quantity, unit_price_minor
                FROM order_items ORDER BY order_id, line_position
            """).fetchall()
    except (OSError, sqlite3.Error, UnicodeError):
        raise MigrationError("Could not read the SQLite source snapshot") from None

    identifiers = {}
    for index, row in enumerate(orders, start=1):
        if row["id"] in identifiers:
            raise MigrationError(f"Source order row {index} repeats an identifier")
        identifiers[row["id"]] = _parse_id(row["id"], f"Source order row {index}")
    grouped = defaultdict(list)
    imported_items = []
    for index, row in enumerate(items, start=1):
        order_id, position, sku, quantity, price = row
        if order_id not in identifiers:
            raise MigrationError(f"Source item row {index} refers to a missing order")
        if "\x00" in sku:
            raise MigrationError(f"Source item row {index} contains an embedded NUL")
        if position != len(grouped[order_id]):
            raise MigrationError(f"Source item row {index} has a noncontiguous line position")
        grouped[order_id].append({"sku": sku, "quantity": quantity, "unit_price_minor": price})
        imported_items.append((identifiers[order_id], position, sku, quantity, price))

    imported_orders = []
    for index, row in enumerate(orders, start=1):
        order_id, tenant, reference, currency, total, created, channel = row
        label = f"Source order row {index}"
        if any("\x00" in field for field in (tenant, reference, currency, channel)):
            raise MigrationError(f"{label} contains an embedded NUL")
        timestamp = _parse_timestamp(created, label)
        raw_items = grouped[order_id]
        try:
            order = OrderResponse(
                id=identifiers[order_id], tenant_id=tenant, customer_reference=reference,
                currency=currency, total_minor=total, created_at=timestamp, sales_channel=channel,
                items=raw_items,
            )
        except ValidationError:
            raise MigrationError(f"{label} violates order or item validation") from None
        if (order.tenant_id, order.customer_reference) != (tenant, reference) or any(
            item.sku != raw["sku"] for item, raw in zip(order.items, raw_items, strict=True)
        ):
            raise MigrationError(f"{label} would require text normalization")
        if calculate_total_minor(order.items) != total:
            raise MigrationError(f"{label} total does not match its items")
        imported_orders.append((order.id, tenant, reference, currency, total, timestamp, channel))

    # Both inputs start in canonical UUID order; stable sorts preserve the ID tie-breaker.
    source_listing = [r["id"] for r in sorted(orders, key=lambda r: r["created_at"], reverse=True)]
    target_listing = [str(r[0]) for r in sorted(imported_orders, key=lambda r: r[5], reverse=True)]
    if source_listing != target_listing:
        raise MigrationError("Source timestamp representations would change order listing order")

    # Hash the typed SQLite values in deterministic key order, including raw timestamps.
    digest = sha256(b"northstar-sqlite-v1\n")
    for kind, rows in (("orders", orders), ("order_items", items)):
        digest.update(kind.encode("ascii") + b"\n")
        for row in rows:
            digest.update(json.dumps(tuple(row), ensure_ascii=True, separators=(",", ":")).encode("ascii"))
            digest.update(b"\n")
    return Snapshot(tuple(imported_orders), tuple(imported_items), digest.hexdigest())


def validate_source_intent(snapshot: Snapshot, expected_sha256: str | None, allow_empty: bool) -> None:
    if expected_sha256 is None or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise MigrationError("Expected source SHA-256 must be 64 lowercase hexadecimal characters")
    if snapshot.sha256 != expected_sha256:
        raise MigrationError("SQLite source digest differs from the approved preflight digest")
    if not snapshot.orders and not allow_empty:
        raise MigrationError("SQLite source is empty. An explicitly approved empty import is required")


def import_snapshot(
    connection: psycopg.Connection, snapshot: Snapshot, *, database: str, expected_sha256: str,
    target_id: UUID, allow_empty: bool = False, import_id: UUID | None = None,
) -> UUID:
    """Import into a verified empty destination and return the committed receipt ID."""
    validate_source_intent(snapshot, expected_sha256, allow_empty)
    if import_id is None:
        import_id = uuid4()
    with locked_migration_transaction(connection):
        if connection.execute(
            "SELECT current_database()::text, current_setting('server_encoding')"
        ).fetchone() != (database, "UTF8"):
            raise MigrationError("Expected the selected UTF-8 Northstar destination database")
        connection.execute("SET LOCAL synchronous_commit = on")
        require_current_schema(connection)
        # Block ordinary DML and DDL from the empty-state check through commit.
        connection.execute("""
            LOCK TABLE northstar.orders, northstar.order_items,
                       northstar_migrations.import_receipt, northstar_migrations.schema_migrations,
                       northstar_migrations.verification_target
                IN SHARE ROW EXCLUSIVE MODE
        """)
        require_current_schema(connection)
        if connection.execute(
            "SELECT target_id FROM ONLY northstar_migrations.verification_target"
        ).fetchall() != [(target_id,)]:
            raise MigrationError("Destination target ID differs from the approved target")
        receipt, orders, items = connection.execute("""
            SELECT EXISTS (SELECT FROM northstar_migrations.import_receipt),
                   EXISTS (SELECT FROM northstar.orders),
                   EXISTS (SELECT FROM northstar.order_items)
        """).fetchone()
        if receipt:
            raise MigrationError("An import receipt already exists. Inspect durable destination state")
        if orders or items:
            raise MigrationError("Destination business tables must be empty")

        with connection.cursor() as cursor:
            cursor.executemany("""
                INSERT INTO northstar.orders
                    (id, tenant_id, customer_reference, currency, total_minor, created_at, sales_channel)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, snapshot.orders)
            cursor.executemany("""
                INSERT INTO northstar.order_items (order_id, line_position, sku, quantity, unit_price_minor)
                VALUES (%s, %s, %s, %s, %s)
            """, snapshot.items)
        connection.execute("""
            INSERT INTO northstar_migrations.import_receipt
                (import_id, source_schema_version, source_sha256, order_count, item_count)
            VALUES (%s, %s, %s, %s, %s)
        """, (import_id, SOURCE_VERSION, snapshot.sha256, len(snapshot.orders), len(snapshot.items)))
    return import_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    destination = parser.add_mutually_exclusive_group(required=True)
    destination.add_argument("--preflight-only", action="store_true")
    destination.add_argument("--dbname")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--expect-source-sha256", help="approved digest from source preflight")
    parser.add_argument("--expect-target-id", type=UUID)
    parser.add_argument("--import-id", type=UUID, help="pre-recorded ID for this attempt")
    parser.add_argument("--allow-empty", action="store_true", help="permit an explicitly approved empty import")
    options = parser.parse_args()
    if not options.preflight_only:
        if options.host not in ("127.0.0.1", "::1") or not options.port or not 1 <= options.port <= 65535:
            parser.error("An import requires a numeric loopback --host and an explicit --port")
        if options.expect_target_id is None:
            parser.error("An import requires --expect-target-id from the approved destination inventory")

    try:
        snapshot = preflight(options.source)
        if not options.preflight_only or options.expect_source_sha256 is not None:
            validate_source_intent(snapshot, options.expect_source_sha256,
                                   options.allow_empty or options.preflight_only)
        print(f"Source SHA-256 {snapshot.sha256}, {len(snapshot.orders)} orders, {len(snapshot.items)} items",
              flush=True)
        if options.preflight_only:
            return
        attempt_id = options.import_id or uuid4()
        print(f"Planned import ID {attempt_id}", flush=True)
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            password = getpass("Migration password: ")
        with psycopg.connect(
            host=options.host, hostaddr=options.host, port=options.port,
            dbname=options.dbname, user="northstar_migrator",
            password=password, passfile="/dev/null", require_auth="scram-sha-256",
            autocommit=True, connect_timeout=5,
        ) as connection:
            import_id = import_snapshot(
                connection, snapshot, database=options.dbname, expected_sha256=options.expect_source_sha256,
                target_id=options.expect_target_id, allow_empty=options.allow_empty, import_id=attempt_id,
            )
    except MigrationError as error:
        parser.exit(1, f"Import refused. {error}\n")
    except (GetPassWarning, EOFError):
        parser.exit(1, "Import cancelled. A hidden password prompt is unavailable.\n")
    except (KeyboardInterrupt, psycopg.Error, OSError, UnicodeError):
        parser.exit(1, "Import interrupted or failed. Inspect durable destination state before retrying.\n")
    print(f"Committed import receipt {import_id}")


if __name__ == "__main__":
    main()
