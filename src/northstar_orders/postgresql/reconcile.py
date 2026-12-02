"""Independently reconcile a SQLite v1 snapshot with PostgreSQL orders."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from getpass import GetPassWarning, getpass
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from uuid import UUID
import warnings

import psycopg
from psycopg.pq import TransactionStatus

CHANNELS = ("online", "partner", "retail", "unknown")
SQLITE_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


class VerificationError(RuntimeError):
    """Extraction or verification failed without exposing record values."""


@dataclass(frozen=True)
class Order:
    id: UUID
    tenant_id: str
    customer_reference: str
    currency: str
    sales_channel: str
    total_minor: int
    created_at: datetime


@dataclass(frozen=True)
class Item:
    order_id: UUID
    line_position: int
    sku: str
    quantity: int
    unit_price_minor: int


@dataclass(frozen=True)
class Summary:
    orders: int
    items: int
    units: int
    stored_total_minor: int
    calculated_total_minor: int
    channels: dict[str, int]


@dataclass(frozen=True)
class Snapshot:
    orders: dict[UUID, Order]
    items: dict[tuple[UUID, int], Item]
    source_sha256: str | None = None


@dataclass(frozen=True)
class Receipt:
    import_id: UUID
    source_version: int
    source_sha256: str
    orders: int
    items: int
    imported_at: datetime


@dataclass(frozen=True)
class Destination:
    snapshot: Snapshot
    target_id: UUID
    server_address: str
    server_port: int
    database: str
    receipt: Receipt


@dataclass(frozen=True)
class Differences:
    missing: int
    extra: int
    changed: int


def _uuid(value) -> UUID:
    if isinstance(value, UUID):
        return value
    if type(value) is str and str(parsed := UUID(value)) == value:
        return parsed
    raise ValueError


def _timestamp(value) -> datetime:
    if type(value) is str and SQLITE_TIMESTAMP.fullmatch(value):
        value = datetime.fromisoformat(value)
    if type(value) is not datetime or value.utcoffset() is None:
        raise ValueError
    return value.astimezone(UTC)


def _text(value, limit: int) -> bool:
    return type(value) is str and 1 <= len(value) <= limit and value == value.strip() and "\0" not in value


def _integer(value, lower: int, upper: int) -> bool:
    return type(value) is int and lower <= value <= upper


def _decode(order_rows, item_rows, engine: str) -> Snapshot:
    orders = {}
    for index, row in enumerate(order_rows, 1):
        try:
            identifier, tenant, reference, currency, channel, total, created = row
            key = _uuid(identifier)
            timestamp = _timestamp(created)
            if not (_text(tenant, 100) and _text(reference, 100) and currency == "GBP"
                    and channel in CHANNELS and _integer(total, 0, 100_000_000_000_000)):
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            raise VerificationError(f"{engine} order row {index} is malformed") from None
        if key in orders:
            raise VerificationError(f"{engine} order row {index} has a duplicate identifier")
        orders[key] = Order(key, tenant, reference, currency, channel, total, timestamp)

    items = {}
    for index, row in enumerate(item_rows, 1):
        try:
            identifier, position, sku, quantity, price = row
            key = (_uuid(identifier), position)
            if not (_integer(position, 0, 99) and _text(sku, 64) and _integer(quantity, 1, 10_000)
                    and _integer(price, 0, 100_000_000)):
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            raise VerificationError(f"{engine} item row {index} is malformed") from None
        if key in items:
            raise VerificationError(f"{engine} item row {index} has a duplicate identifier")
        items[key] = Item(key[0], position, sku, quantity, price)
    return Snapshot(orders, items)


def extract_sqlite(source: Path) -> Snapshot:
    """Read a complete, versioned SQLite snapshot without opening it for writes."""
    try:
        path = source.resolve(strict=True)
        if not path.is_file():
            raise VerificationError("SQLite source must be an existing regular file")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            db.execute("PRAGMA trusted_schema = OFF")
            db.execute("PRAGMA query_only = ON")
            db.execute("BEGIN")
            if db.execute("PRAGMA user_version").fetchone() != (1,):
                raise VerificationError("SQLite source must have schema version 1")
            tables = db.execute("""
                SELECT name, type, strict FROM pragma_table_list
                WHERE schema = 'main' AND name IN ('orders', 'order_items') ORDER BY name
            """).fetchall()
            if tables != [("order_items", "table", 1), ("orders", "table", 1)]:
                raise VerificationError("SQLite source does not have the expected order tables")
            orders = db.execute("""
                SELECT id, tenant_id, customer_reference, currency, sales_channel, total_minor, created_at
                FROM main.orders ORDER BY created_at DESC, id ASC
            """).fetchall()
            items = db.execute("""
                SELECT order_id, line_position, sku, quantity, unit_price_minor
                FROM main.order_items ORDER BY order_id, line_position
            """).fetchall()
            counts = db.execute("""
                SELECT (SELECT count(*) FROM main.orders), (SELECT count(*) FROM main.order_items)
            """).fetchone()
    except (OSError, sqlite3.Error, UnicodeError):
        raise VerificationError("SQLite extraction failed") from None
    if counts != (len(orders), len(items)):
        raise VerificationError("SQLite extraction was incomplete")
    snapshot = _decode(orders, items, "SQLite")
    # The extraction above uses listing order and our comparison field order.
    # The provenance format uses raw SQLite values and primary-key order.
    digest = sha256(b"northstar-sqlite-v1\norders\n")
    for row in sorted(orders, key=lambda row: row[0]):
        identifier, tenant, reference, currency, channel, total, created = row
        canonical = [identifier, tenant, reference, currency, total, created, channel]
        digest.update(json.dumps(canonical, separators=(",", ":"), ensure_ascii=True).encode("ascii") + b"\n")
    digest.update(b"order_items\n")
    for row in sorted(items, key=lambda row: (row[0], row[1])):
        digest.update(json.dumps(list(row), separators=(",", ":"), ensure_ascii=True).encode("ascii") + b"\n")
    return Snapshot(snapshot.orders, snapshot.items, digest.hexdigest())


def _require_app_quiescent(connection: psycopg.Connection) -> None:
    with connection.transaction():
        connection.execute("SET TRANSACTION READ ONLY")
        connection.execute("SET LOCAL statement_timeout = '5s'")
        state = connection.execute("""
            SELECT r.rolcanlogin, EXISTS (SELECT FROM pg_catalog.pg_stat_activity a WHERE a.usesysid = r.oid)
            FROM pg_catalog.pg_roles r WHERE r.rolname = 'northstar_app'
        """).fetchone()
        if state != (False, False):
            raise VerificationError("Expected northstar_app with NOLOGIN and no visible sessions")


def _require_postgresql_layout(connection: psycopg.Connection) -> None:
    rows = connection.execute("""
        SELECT n.nspname::text || '.' || c.relname::text, a.attname::text, format_type(a.atttypid, a.atttypmod)
        FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid
        JOIN pg_attribute a ON a.attrelid = c.oid
        WHERE ((n.nspname = 'northstar' AND c.relname IN ('orders', 'order_items'))
            OR (n.nspname = 'northstar_migrations' AND c.relname IN ('verification_target', 'import_receipt')))
          AND c.relkind = 'r' AND c.relpersistence = 'p'
          AND a.attnum > 0 AND NOT a.attisdropped
          AND NOT EXISTS (SELECT FROM pg_inherits WHERE c.oid IN (inhrelid, inhparent))
    """).fetchall()
    expected = {
        "northstar.orders": {
            "id": "uuid", "tenant_id": "text", "customer_reference": "text", "currency": "text",
            "sales_channel": "text", "total_minor": "bigint", "created_at": "timestamp(6) with time zone",
        },
        "northstar.order_items": {
            "order_id": "uuid", "line_position": "smallint", "sku": "text",
            "quantity": "integer", "unit_price_minor": "bigint",
        },
        "northstar_migrations.verification_target": {"singleton": "boolean", "target_id": "uuid"},
        "northstar_migrations.import_receipt": {
            "singleton": "boolean", "import_id": "uuid", "source_schema_version": "integer",
            "source_sha256": "text", "order_count": "bigint", "item_count": "bigint",
            "imported_at": "timestamp with time zone",
        },
    }
    if set(rows) != {(table, name, kind) for table, columns in expected.items() for name, kind in columns.items()}:
        raise VerificationError("PostgreSQL destination has incompatible or inherited tables")


def extract_postgresql(
    connection: psycopg.Connection, database: str, *, target_id: UUID, import_id: UUID,
) -> Destination:
    """Read a complete PostgreSQL snapshot through the verifier login."""
    if not connection.autocommit or connection.info.transaction_status != TransactionStatus.IDLE:
        raise VerificationError("PostgreSQL verification requires an idle autocommit connection")
    # Observe current role/session state outside the repeatable-read snapshot.
    try:
        _require_app_quiescent(connection)
        with connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            connection.execute("SET LOCAL search_path = pg_catalog")
            connection.execute("SET LOCAL statement_timeout = '30s'")
            connection.execute("SET LOCAL lock_timeout = '5s'")
            # Fail if a policy would hide rows from both the extraction and its counts.
            connection.execute("SET LOCAL row_security = off")
            identity = connection.execute("""
                SELECT session_user::text, current_user::text, current_database()::text,
                       host(inet_server_addr()), inet_server_port()
            """).fetchone()
            if identity[:3] != ("northstar_verifier", "northstar_verifier", database) or not all(identity[3:]):
                raise VerificationError("Expected the verifier login and selected PostgreSQL database")
            _require_postgresql_layout(connection)
            if connection.execute(
                "SELECT target_id FROM ONLY northstar_migrations.verification_target"
            ).fetchall() != [(target_id,)]:
                raise VerificationError("PostgreSQL target ID differs from the approved target")
            receipts = connection.execute("""
                SELECT import_id, source_schema_version, source_sha256, order_count, item_count, imported_at
                FROM ONLY northstar_migrations.import_receipt
            """).fetchall()
            if len(receipts) != 1 or receipts[0][0] != import_id:
                raise VerificationError("Expected exactly one receipt with the approved import ID")
            receipt = Receipt(*receipts[0])
            if (receipt.source_version != 1 or not re.fullmatch(r"[0-9a-f]{64}", receipt.source_sha256)
                    or not all(_integer(n, 0, 2**63 - 1) for n in (receipt.orders, receipt.items))):
                raise VerificationError("PostgreSQL import receipt metadata is invalid")
            _timestamp(receipt.imported_at)
            orders = connection.execute("""
                SELECT id, tenant_id, customer_reference, currency, sales_channel, total_minor, created_at
                FROM ONLY northstar.orders ORDER BY created_at DESC, id ASC
            """).fetchall()
            items = connection.execute("""
                SELECT order_id, line_position, sku, quantity, unit_price_minor
                FROM ONLY northstar.order_items ORDER BY order_id, line_position
            """).fetchall()
            counts = connection.execute("""
                SELECT (SELECT count(*) FROM ONLY northstar.orders),
                       (SELECT count(*) FROM ONLY northstar.order_items)
            """).fetchone()
        _require_app_quiescent(connection)
    except (psycopg.Error, UnicodeError, ValueError, OverflowError, TypeError):
        raise VerificationError("PostgreSQL extraction failed") from None
    if counts != (len(orders), len(items)):
        raise VerificationError("PostgreSQL extraction was incomplete")
    return Destination(_decode(orders, items, "PostgreSQL"), target_id, identity[3], identity[4],
                       database, receipt)


def summarize(snapshot: Snapshot, engine: str) -> Summary:
    grouped = defaultdict(list)
    units = 0
    calculated = 0
    for item in snapshot.items.values():
        if item.order_id not in snapshot.orders:
            raise VerificationError(f"{engine} contains an item without a matching order")
        grouped[item.order_id].append(item)
        units += item.quantity
        calculated += item.quantity * item.unit_price_minor

    channels = Counter()
    stored = 0
    for order in snapshot.orders.values():
        items = grouped[order.id]
        positions = sorted(item.line_position for item in items)
        if not 1 <= len(items) <= 100 or positions != list(range(len(items))):
            raise VerificationError(f"{engine} contains an order with invalid item count or positions")
        if len({item.sku for item in items}) != len(items):
            raise VerificationError(f"{engine} contains an order with duplicate SKUs")
        if order.total_minor != sum(item.quantity * item.unit_price_minor for item in items):
            raise VerificationError(f"{engine} contains an order with an inconsistent total")
        channels[order.sales_channel] += 1
        stored += order.total_minor
    return Summary(len(snapshot.orders), len(snapshot.items), units, stored, calculated,
                   {channel: channels[channel] for channel in CHANNELS})


def _differences(source: dict, destination: dict) -> Differences:
    return Differences(
        len(source.keys() - destination.keys()),
        len(destination.keys() - source.keys()),
        sum(source[key] != destination[key] for key in source.keys() & destination.keys()),
    )


@dataclass(frozen=True)
class Report:
    source: Summary
    destination: Summary
    orders: Differences
    items: Differences
    listing_order_differs: bool

    @property
    def matches(self) -> bool:
        return (
            self.source == self.destination
            and self.orders == Differences(0, 0, 0)
            and self.items == Differences(0, 0, 0)
            and not self.listing_order_differs
        )


def compare(source: Snapshot, destination: Snapshot) -> Report:
    return Report(
        summarize(source, "SQLite"),
        summarize(destination, "PostgreSQL"),
        _differences(source.orders, destination.orders),
        _differences(source.items, destination.items),
        source.orders.keys() == destination.orders.keys() and tuple(source.orders) != tuple(destination.orders),
    )


def require_source_provenance(source: Snapshot, expected_sha256: str, approved_baseline: bool) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise VerificationError("Expected source SHA-256 must be 64 lowercase hexadecimal characters")
    if source.source_sha256 != expected_sha256:
        raise VerificationError("SQLite source digest differs from the approved digest")
    if approved_baseline and summarize(source, "SQLite") != Summary(
        6, 7, 16, 20874, 20874, {"online": 0, "partner": 0, "retail": 1, "unknown": 5},
    ):
        raise VerificationError("SQLite source differs from the approved baseline")


def verify_receipt(source: Snapshot, destination: Destination) -> Report:
    receipt = destination.receipt
    if receipt.source_sha256 != source.source_sha256:
        raise VerificationError("Import receipt digest differs from the independently verified source")
    if (receipt.orders, receipt.items) != (len(source.orders), len(source.items)):
        raise VerificationError("Import receipt counts differ from the independently verified source")
    return compare(source, destination.snapshot)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--dbname", required=True)
    parser.add_argument("--expect-source-sha256", required=True)
    parser.add_argument("--expect-target-id", type=UUID, required=True)
    parser.add_argument("--expect-import-id", type=UUID, required=True)
    parser.add_argument("--approved-baseline", action="store_true")
    args = parser.parse_args()
    if args.host not in ("127.0.0.1", "::1"):
        parser.error("--host must be a numeric loopback address")
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    try:
        source = extract_sqlite(args.source)
        require_source_provenance(source, args.expect_source_sha256, args.approved_baseline)
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            password = getpass("Verification password: ")
        with psycopg.connect(
            host=args.host, hostaddr=args.host, port=args.port, dbname=args.dbname, user="northstar_verifier",
            password=password, passfile="/dev/null", require_auth="scram-sha-256",
            autocommit=True, connect_timeout=5,
            options="-c statement_timeout=30s -c lock_timeout=5s",
        ) as connection:
            destination = extract_postgresql(
                connection, args.dbname, target_id=args.expect_target_id, import_id=args.expect_import_id,
            )
        report = verify_receipt(source, destination)
        print(json.dumps({
            "matches": report.matches, **asdict(report), "source_sha256": source.source_sha256,
            "postgresql": {
                "server_address": destination.server_address, "server_port": destination.server_port,
                "database": destination.database, "target_id": str(destination.target_id),
                "import_id": str(destination.receipt.import_id),
                "imported_at": destination.receipt.imported_at.isoformat(),
            },
        }, sort_keys=True))
    except VerificationError as error:
        parser.exit(2, f"Verification incomplete. {error}\n")
    except (KeyboardInterrupt, Exception):
        parser.exit(2, "Verification incomplete. Connection or verification was interrupted or failed.\n")
    if not report.matches:
        parser.exit(1)


if __name__ == "__main__":
    main()
