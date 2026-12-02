"""Stage 4 reconciliation against independent synthetic fixtures."""

from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
import json
import sqlite3
import sys
from uuid import UUID, uuid4

import pytest

from northstar_orders.database import initialize_database
from northstar_orders.postgresql import import_orders, migrate, reconcile
from test_postgresql_stage2 import isolated_pg

FIRST = UUID("10000000-0000-4000-8000-000000000001")
SECOND = UUID("10000000-0000-4000-8000-000000000002")


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "reconcile?#.sqlite3"
    initialize_database(path)
    with sqlite3.connect(path) as db:
        db.executescript(f"""
            INSERT INTO orders
                (id, tenant_id, customer_reference, currency, sales_channel, total_minor, created_at)
            VALUES ('{FIRST}', 'tenant-α', 'ref-a', 'GBP', 'unknown', 150, '2026-11-11T10:00:00.123456Z'),
                   ('{SECOND}', 'tenant-β', 'ref-b', 'GBP', 'retail', 0, '2026-11-12T10:00:00+00:00');
            INSERT INTO order_items (order_id, line_position, sku, quantity, unit_price_minor)
            VALUES ('{FIRST}', 0, 'SKU-A', 2, 50), ('{FIRST}', 1, 'SKU-B', 1, 50),
                   ('{SECOND}', 0, 'SKU-FREE', 1, 0);
        """)
    return path


def test_sqlite_extracts_complete_snapshot_and_calculates_summary(source):
    before = sha256(source.read_bytes()).digest()
    snapshot = reconcile.extract_sqlite(source)
    assert list(snapshot.orders) == [SECOND, FIRST]
    assert snapshot.orders[FIRST] == reconcile.Order(
        FIRST, "tenant-α", "ref-a", "GBP", "unknown", 150,
        datetime(2026, 11, 11, 10, 0, 0, 123456, tzinfo=UTC),
    )
    assert snapshot.items[FIRST, 0] == reconcile.Item(FIRST, 0, "SKU-A", 2, 50)
    assert reconcile.summarize(snapshot, "SQLite") == reconcile.Summary(
        2, 3, 4, 150, 150, {"online": 0, "partner": 0, "retail": 1, "unknown": 1},
    )
    assert sha256(source.read_bytes()).digest() == before


@pytest.mark.parametrize(("mutation", "message"), [
    ("PRAGMA user_version = 0", "schema version 1"),
    ("ALTER TABLE orders RENAME COLUMN customer_reference TO other_name", "extraction failed"),
    ("DROP TABLE order_items", "expected order tables"),
    ("UPDATE orders SET tenant_id = char(97, 0, 98)", "malformed"),
    ("UPDATE orders SET id = 'bad-uuid' WHERE total_minor = 0", "malformed"),
    ("UPDATE orders SET created_at = '2026-11-11T10:00:00.1234567Z'", "malformed"),
    ("UPDATE order_items SET quantity = 0", "malformed"),
])
def test_sqlite_extraction_fails_for_bad_source(source, mutation, message):
    with sqlite3.connect(source) as db:
        db.execute("PRAGMA ignore_check_constraints = ON")
        db.execute(mutation)
    with pytest.raises(reconcile.VerificationError, match=message):
        reconcile.extract_sqlite(source)


def test_sqlite_extraction_error_does_not_create_missing_file(tmp_path):
    path = tmp_path / "missing.sqlite3"
    with pytest.raises(reconcile.VerificationError, match="SQLite extraction failed"):
        reconcile.extract_sqlite(path)
    assert not path.exists()


@pytest.mark.parametrize("duplicate", ["order", "item"])
def test_decoder_refuses_duplicate_keys(duplicate):
    order = (str(FIRST), "tenant", "ref", "GBP", "online", 0, "2026-11-11T10:00:00Z")
    item = (str(FIRST), 0, "SKU", 1, 0)
    orders = [order, order] if duplicate == "order" else [order]
    items = [item, item] if duplicate == "item" else [item]
    with pytest.raises(reconcile.VerificationError, match=f"{duplicate} row 2 has a duplicate identifier"):
        reconcile._decode(orders, items, "Synthetic")


@pytest.mark.parametrize(("mutation", "message"), [
    ("UPDATE orders SET total_minor = 1 WHERE total_minor = 0", "inconsistent total"),
    ("UPDATE order_items SET line_position = 2 WHERE line_position = 1", "invalid item count or positions"),
    ("DELETE FROM orders WHERE total_minor = 0", "without a matching order"),
    ("DELETE FROM order_items WHERE unit_price_minor = 0", "invalid item count or positions"),
])
def test_calculation_refuses_broken_business_invariants(source, mutation, message):
    with sqlite3.connect(source) as db:
        db.execute(mutation)
    snapshot = reconcile.extract_sqlite(source)
    with pytest.raises(reconcile.VerificationError, match=message):
        reconcile.compare(snapshot, snapshot)


def test_comparison_finds_missing_extra_and_listing_order(source):
    snapshot = reconcile.extract_sqlite(source)
    orders = dict(snapshot.orders)
    items = dict(snapshot.items)
    extra_id = UUID("10000000-0000-4000-8000-000000000003")
    orders[extra_id] = replace(orders.pop(SECOND), id=extra_id)
    items[extra_id, 0] = replace(items.pop((SECOND, 0)), order_id=extra_id)
    report = reconcile.compare(snapshot, reconcile.Snapshot(orders, items))
    assert report.orders == report.items == reconcile.Differences(1, 1, 0)
    assert report.source == report.destination
    assert not report.matches

    reordered = replace(snapshot, orders=dict(reversed(snapshot.orders.items())))
    report = reconcile.compare(snapshot, reordered)
    assert report.listing_order_differs
    assert not report.matches


def test_comparison_detects_record_changes_with_identical_aggregates(source):
    baseline = reconcile.extract_sqlite(source)
    with sqlite3.connect(source) as db:
        db.execute("UPDATE orders SET customer_reference = 'changed' WHERE total_minor > 0")
        db.execute("UPDATE order_items SET quantity = 3 - quantity WHERE unit_price_minor = 50")
    report = reconcile.compare(baseline, reconcile.extract_sqlite(source))
    assert report.source == report.destination
    assert report.orders == reconcile.Differences(0, 0, 1)
    assert report.items == reconcile.Differences(0, 0, 2)
    assert not report.matches


def test_cli_uses_verifier_and_sanitizes_output(source, monkeypatch, capsys):
    snapshot = reconcile.extract_sqlite(source)
    target_id, import_id = uuid4(), uuid4()
    monkeypatch.setattr(sys, "argv", [
        "reconcile", "--source", str(source), "--host", "127.0.0.1",
        "--port", "5432", "--dbname", "synthetic", "--expect-source-sha256", snapshot.source_sha256,
        "--expect-target-id", str(target_id), "--expect-import-id", str(import_id),
    ])
    monkeypatch.setattr(reconcile, "getpass", lambda _: "synthetic-secret")
    changed = replace(snapshot, orders={
        **snapshot.orders, FIRST: replace(snapshot.orders[FIRST], customer_reference="changed-sensitive-value"),
    })

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def connect(**options):
        assert options["user"] == "northstar_verifier"
        return Connection()

    monkeypatch.setattr(reconcile.psycopg, "connect", connect)
    receipt = reconcile.Receipt(import_id, 1, snapshot.source_sha256, 2, 3, datetime.now(UTC))
    destination = reconcile.Destination(changed, target_id, "127.0.0.1", 5432, "synthetic", receipt)
    monkeypatch.setattr(reconcile, "extract_postgresql", lambda *args, **kwargs: destination)
    with pytest.raises(SystemExit) as result:
        reconcile.main()
    assert result.value.code == 1
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert data["postgresql"]["import_id"] == str(import_id)
    assert data["postgresql"]["server_port"] == 5432
    assert data["orders"] == {"missing": 0, "extra": 0, "changed": 1}
    assert all(value not in captured.out + captured.err for value in
               (str(FIRST), "synthetic-secret", "changed-sensitive-value", "ref-a"))

    destination = replace(destination, snapshot=snapshot)
    reconcile.main()
    assert json.loads(capsys.readouterr().out)["matches"]

    def fail(*args, **options):
        raise RuntimeError("synthetic-secret")

    monkeypatch.setattr(reconcile.psycopg, "connect", fail)
    with pytest.raises(SystemExit) as result:
        reconcile.main()
    assert result.value.code == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert "Verification incomplete" in captured.err and "synthetic-secret" not in captured.err

    monkeypatch.setattr(reconcile.psycopg, "connect", connect)
    monkeypatch.setattr(reconcile, "verify_receipt", fail)
    with pytest.raises(SystemExit) as result:
        reconcile.main()
    assert result.value.code == 2
    captured = capsys.readouterr()
    assert not captured.out and "synthetic-secret" not in captured.err


def test_postgresql_reconciles_and_detects_equal_aggregate_changes(isolated_pg, source):
    connect, _, admin = isolated_pg
    admin("ALTER ROLE northstar_app NOLOGIN;")
    sqlite_snapshot = reconcile.extract_sqlite(source)
    with connect("northstar_migrator") as writer, connect("northstar_verifier") as reader:
        migrate.apply_migrations(writer)
        keys = _keys(writer)
        _seed_receipt(writer, keys["import_id"], sqlite_snapshot.source_sha256, 2, 3)
        with writer.transaction():
            writer.execute("""
                INSERT INTO northstar.orders
                    (id, tenant_id, customer_reference, currency, sales_channel, total_minor, created_at)
                VALUES (%s, 'tenant-α', 'ref-a', 'GBP', 'unknown', 150, '2026-11-11T10:00:00.123456+00'),
                       (%s, 'tenant-β', 'ref-b', 'GBP', 'retail', 0, '2026-11-12T10:00:00+00')
            """, (FIRST, SECOND))
            writer.execute("""
                INSERT INTO northstar.order_items (order_id, line_position, sku, quantity, unit_price_minor)
                VALUES (%s, 1, 'SKU-B', 1, 50), (%s, 0, 'SKU-A', 2, 50), (%s, 0, 'SKU-FREE', 1, 0)
            """, (FIRST, FIRST, SECOND))
        assert reconcile.verify_receipt(
            sqlite_snapshot, reconcile.extract_postgresql(reader, reader.info.dbname, **keys),
        ).matches

        with writer.transaction():
            writer.execute("UPDATE northstar.orders SET customer_reference = 'changed' WHERE id = %s", (FIRST,))
            writer.execute("UPDATE northstar.order_items SET quantity = 3 - quantity WHERE order_id = %s", (FIRST,))
        changed = reconcile.extract_postgresql(reader, reader.info.dbname, **keys)
        report = reconcile.verify_receipt(sqlite_snapshot, changed)
        assert report.source == report.destination
        assert report.orders == reconcile.Differences(0, 0, 1)
        assert report.items == reconcile.Differences(0, 0, 2)
        assert not report.matches


def test_postgresql_refuses_wrong_identity_and_incomplete_extraction(isolated_pg, source):
    connect, _, admin = isolated_pg
    admin("ALTER ROLE northstar_app NOLOGIN;")
    with connect("northstar_migrator") as writer, connect("northstar_verifier") as reader:
        migrate.apply_migrations(writer)
        keys = _keys(writer)
        with pytest.raises(reconcile.VerificationError, match="Expected the verifier login"):
            reconcile.extract_postgresql(writer, writer.info.dbname, **keys)
        with pytest.raises(reconcile.VerificationError, match="selected PostgreSQL database"):
            reconcile.extract_postgresql(reader, "wrong_database", **keys)

        _seed_receipt(writer, keys["import_id"], reconcile.extract_sqlite(source).source_sha256, 2, 3)
        writer.execute("ALTER TABLE northstar.orders ENABLE ROW LEVEL SECURITY")
        with pytest.raises(reconcile.VerificationError, match="PostgreSQL extraction failed"):
            reconcile.extract_postgresql(reader, reader.info.dbname, **keys)
        writer.execute("ALTER TABLE northstar.orders DISABLE ROW LEVEL SECURITY")
        writer.execute("REVOKE SELECT ON northstar.order_items FROM northstar_verifier")
        with pytest.raises(reconcile.VerificationError, match="PostgreSQL extraction failed"):
            reconcile.extract_postgresql(reader, reader.info.dbname, **keys)


def _keys(connection):
    target = connection.execute("SELECT target_id FROM northstar_migrations.verification_target").fetchone()[0]
    return {"target_id": target, "import_id": uuid4()}


def _seed_receipt(connection, import_id, digest, orders, items):
    connection.execute("""
        INSERT INTO northstar_migrations.import_receipt
            (import_id, source_schema_version, source_sha256, order_count, item_count)
        VALUES (%s, 1, %s, %s, %s)
    """, (import_id, digest, orders, items))


# Independently specified source rows and a pinned digest of the documented v1 byte stream.
BASELINE_DIGEST = "7f8982f5f318d4a8ee65a7f9e8a744e8068ae60a4f136c075c201736564fcc75"


@pytest.fixture
def baseline_source(tmp_path):
    path = tmp_path / "approved-synthetic.sqlite3"
    initialize_database(path)
    ids = [str(UUID(int=i)) for i in range(1, 7)]
    timestamps = [
        "2026-11-11T10:00:00.123456+02:00", "2026-11-12T10:00:00.123456-03:00",
        "2026-11-12T10:00:00.123456-03:00", "2026-11-13T10:00:00Z",
        "2026-11-14T10:00:00.001+00:00", "2026-11-15T10:00:00+05:30",
    ]
    totals = [3000, 3000, 4000, 2000, 2000, 6874]
    with sqlite3.connect(path) as db:
        db.executemany("""
            INSERT INTO orders
                (id, tenant_id, customer_reference, currency, sales_channel, total_minor, created_at)
            VALUES (?, 'tenant-δ', ?, 'GBP', ?, ?, ?)
        """, [(key, f"REF-{i}", "unknown" if i < 5 else "retail", totals[i], timestamps[i])
              for i, key in reversed(list(enumerate(ids)))])
        db.executemany("""
            INSERT INTO order_items (order_id, line_position, sku, quantity, unit_price_minor)
            VALUES (?, ?, ?, ?, ?)
        """, [(ids[0], 1, "SKU-Z", 2, 1000), (ids[0], 0, "SKU-A", 1, 1000),
              (ids[1], 0, "SKU-A", 3, 1000), (ids[2], 0, "SKU-A", 4, 1000),
              (ids[3], 0, "SKU-A", 2, 1000), (ids[4], 0, "SKU-A", 2, 1000),
              (ids[5], 0, "SKU-A", 2, 3437)])
    return path


def test_independent_digests_match_pinned_baseline(baseline_source):
    source = reconcile.extract_sqlite(baseline_source)
    assert source.source_sha256 == import_orders.preflight(baseline_source).sha256 == BASELINE_DIGEST
    reconcile.require_source_provenance(source, BASELINE_DIGEST, approved_baseline=True)
    assert [key.int for key in source.orders] == [6, 5, 4, 2, 3, 1]


@pytest.mark.parametrize("expected", [None, "malformed", "0" * 64])
def test_cli_refuses_wrong_provenance_before_prompt_or_connection(source, monkeypatch, capsys, expected):
    snapshot = reconcile.extract_sqlite(source)
    assert reconcile.compare(snapshot, snapshot).matches
    monkeypatch.setattr(sys, "argv", [
        "reconcile", "--source", str(source), "--host", "127.0.0.1", "--port", "5432",
        "--dbname", "synthetic", *([] if expected is None else ["--expect-source-sha256", expected]),
        "--expect-target-id", str(FIRST), "--expect-import-id", str(SECOND),
    ])

    def forbidden(*args, **kwargs):
        pytest.fail("Provenance failure must occur before a prompt or connection")

    monkeypatch.setattr(reconcile, "getpass", forbidden)
    monkeypatch.setattr(reconcile.psycopg, "connect", forbidden)
    with pytest.raises(SystemExit) as result:
        reconcile.main()
    assert result.value.code == 2
    output = capsys.readouterr().err
    assert any(text in output for text in ("Expected source SHA-256", "approved digest", "--expect-source-sha256"))


def test_import_then_reconcile_baseline_and_detect_microsecond_change(isolated_pg, baseline_source):
    connect, _, admin = isolated_pg
    admin("ALTER ROLE northstar_app NOLOGIN;")
    source = reconcile.extract_sqlite(baseline_source)
    reconcile.require_source_provenance(source, BASELINE_DIGEST, approved_baseline=True)
    with connect("northstar_migrator") as writer:
        migrate.apply_migrations(writer)
        keys = _keys(writer)
        import_orders.import_snapshot(
            writer, import_orders.preflight(baseline_source), database=writer.info.dbname,
            expected_sha256=BASELINE_DIGEST, **keys,
        )
    with connect("northstar_verifier") as reader:
        destination = reconcile.extract_postgresql(reader, reader.info.dbname, **keys)
        assert reconcile.verify_receipt(source, destination).matches
        assert list(destination.snapshot.orders) == list(source.orders)
    with connect("northstar_migrator") as writer:
        writer.execute("""
            UPDATE northstar.orders SET created_at = created_at + interval '1 microsecond' WHERE id = %s
        """, (UUID(int=3),))
    with connect("northstar_verifier") as reader:
        report = reconcile.verify_receipt(source, reconcile.extract_postgresql(reader, reader.info.dbname, **keys))
        assert report.source == report.destination
        assert report.orders.changed == 1 and report.listing_order_differs and not report.matches


def test_verifier_refuses_receipt_and_target_discrepancies(isolated_pg, source):
    connect, _, admin = isolated_pg
    admin("ALTER ROLE northstar_app NOLOGIN;")
    snapshot = reconcile.extract_sqlite(source)
    with connect("northstar_migrator") as writer, connect("northstar_verifier") as reader:
        migrate.apply_migrations(writer)
        keys = _keys(writer)
        with pytest.raises(reconcile.VerificationError, match="exactly one receipt"):
            reconcile.extract_postgresql(reader, reader.info.dbname, **keys)
        import_orders.import_snapshot(
            writer, import_orders.preflight(source), database=writer.info.dbname,
            expected_sha256=snapshot.source_sha256, **keys,
        )
        with pytest.raises(reconcile.VerificationError, match="target ID differs"):
            reconcile.extract_postgresql(reader, reader.info.dbname, **(keys | {"target_id": uuid4()}))
        with pytest.raises(reconcile.VerificationError, match="approved import ID"):
            reconcile.extract_postgresql(reader, reader.info.dbname, **(keys | {"import_id": uuid4()}))

        writer.execute("UPDATE northstar_migrations.import_receipt SET source_sha256 = %s", ("0" * 64,))
        with pytest.raises(reconcile.VerificationError, match="receipt digest differs"):
            reconcile.verify_receipt(snapshot, reconcile.extract_postgresql(reader, reader.info.dbname, **keys))
        writer.execute("UPDATE northstar_migrations.import_receipt SET source_sha256 = %s, order_count = 99",
                       (snapshot.source_sha256,))
        with pytest.raises(reconcile.VerificationError, match="receipt counts differ"):
            reconcile.verify_receipt(snapshot, reconcile.extract_postgresql(reader, reader.info.dbname, **keys))


def test_verifier_refuses_unsafe_role_state_and_layout(isolated_pg, source):
    connect, _, admin = isolated_pg
    with connect("northstar_migrator") as writer, connect("northstar_verifier") as reader:
        migrate.apply_migrations(writer)
        keys = _keys(writer)
        snapshot = reconcile.extract_sqlite(source)
        _seed_receipt(writer, keys["import_id"], snapshot.source_sha256, 2, 3)
        with pytest.raises(reconcile.VerificationError, match="NOLOGIN"):
            reconcile.extract_postgresql(reader, reader.info.dbname, **keys)
        with connect("northstar_app"):
            admin("ALTER ROLE northstar_app NOLOGIN;")
            with pytest.raises(reconcile.VerificationError, match="no visible sessions"):
                reconcile.extract_postgresql(reader, reader.info.dbname, **keys)
        # Session teardown may be asynchronous on the server.
        admin("""
            SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE usename = 'northstar_app';
        """)

        writer.execute("CREATE TABLE northstar.inherited_items () INHERITS (northstar.order_items)")
        with pytest.raises(reconcile.VerificationError, match="incompatible or inherited"):
            reconcile.extract_postgresql(reader, reader.info.dbname, **keys)
        writer.execute("DROP TABLE northstar.inherited_items")
        writer.execute("ALTER TABLE northstar.order_items ALTER COLUMN unit_price_minor TYPE integer")
        with pytest.raises(reconcile.VerificationError, match="incompatible or inherited"):
            reconcile.extract_postgresql(reader, reader.info.dbname, **keys)
