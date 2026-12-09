"""Stage 3 source preflight and isolated PostgreSQL import checks."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
import shutil
import sqlite3
import sys
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest

from northstar_orders.database import initialize_database
from northstar_orders.postgresql import import_orders, migrate
from test_postgresql_stage2 import isolated_pg  # Reuse the opt-in Stage 2 fixture.

FIRST = "10000000-0000-4000-8000-000000000001"
SECOND = "10000000-0000-4000-8000-000000000002"
RECEIPT = "northstar_migrations.import_receipt"


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "source?#.sqlite3"
    initialize_database(path)
    with sqlite3.connect(path) as db:
        db.executemany("""
            INSERT INTO orders
                (id, tenant_id, customer_reference, currency, total_minor, created_at, sales_channel)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, [
            (FIRST, "tenant-α", "reference-1", "GBP", 275, "2026-11-11T10:00:00.123456+00:00", "unknown"),
            (SECOND, "tenant-β", "reference-2", "GBP", 0, "2026-11-12T10:00:00.000000Z", "retail"),
        ])
        db.executemany("""
            INSERT INTO order_items (order_id, line_position, sku, quantity, unit_price_minor)
            VALUES (?, ?, ?, ?, ?)
        """, [
            (FIRST, 1, "SKU-Z", 1, 25), (FIRST, 0, "SKU-A", 2, 125), (SECOND, 0, "SKU-FREE", 1, 0),
        ])
    return path


def test_preflight_is_read_only_and_digest_is_deterministic(source):
    before = sha256(source.read_bytes()).hexdigest()
    snapshot = import_orders.preflight(source)
    assert snapshot == import_orders.preflight(source)
    assert snapshot.orders[0] == (
        UUID(FIRST), "tenant-α", "reference-1", "GBP", 275,
        datetime(2026, 11, 11, 10, 0, 0, 123456, tzinfo=UTC), "unknown",
    )
    assert snapshot.items[0] == (UUID(FIRST), 0, "SKU-A", 2, 125)
    assert sha256(source.read_bytes()).hexdigest() == before

    with sqlite3.connect(source) as db:
        db.execute("UPDATE orders SET customer_reference = 'changed' WHERE id = ?", (FIRST,))
    assert import_orders.preflight(source).sha256 != snapshot.sha256


@pytest.mark.parametrize(("sql", "params", "error"), [
    ("PRAGMA user_version = 2", (), "schema version 1"),
    ("DROP INDEX orders_listing", (), "schema does not match"),
    ("UPDATE orders SET tenant_id = ?", ("a\x00b",), "embedded NUL"),
    ("UPDATE orders SET customer_reference = ?", ("a\x00b",), "embedded NUL"),
    ("UPDATE order_items SET sku = ? WHERE sku = 'SKU-A'", ("a\x00b",), "embedded NUL"),
    ("UPDATE orders SET id = ? WHERE id = ?", ("broken", FIRST), "invalid UUID"),
    ("UPDATE orders SET id = ? WHERE id = ?", ("10000000000040008000000000000001", FIRST), "noncanonical UUID"),
    ("UPDATE orders SET created_at = ? WHERE id = ?", ("2026-11-11T10:00:00.1234567Z", FIRST), "precision"),
    ("UPDATE orders SET created_at = ? WHERE id = ?", ("2026-02-30T10:00:00Z", FIRST), "invalid timestamp"),
    ("UPDATE orders SET created_at = ? WHERE id = ?", ("2026-11-12T11:00:00+03:00", FIRST), "listing order"),
    ("UPDATE order_items SET order_id = ? WHERE order_id = ?", ("orphan", SECOND), "missing order"),
    ("UPDATE order_items SET line_position = 5 WHERE order_id = ?", (SECOND,), "noncontiguous"),
    ("DELETE FROM order_items WHERE order_id = ?", (SECOND,), "order or item validation"),
    ("UPDATE orders SET total_minor = 1 WHERE id = ?", (FIRST,), "total does not match"),
    ("UPDATE orders SET tenant_id = ?", ("\tlegacy",), "text normalization"),
    ("UPDATE order_items SET quantity = 0", (), "order or item validation"),
])
def test_preflight_rejects_incompatible_history(source, sql, params, error):
    with sqlite3.connect(source) as db:
        db.execute("PRAGMA ignore_check_constraints = ON")
        db.execute(sql, params)
    with pytest.raises(migrate.MigrationError, match=error):
        import_orders.preflight(source)


def test_preflight_refuses_missing_file_without_creating_it(tmp_path):
    source = tmp_path / "missing.sqlite3"
    with pytest.raises(migrate.MigrationError, match="Could not read"):
        import_orders.preflight(source)
    assert not source.exists()


def test_preflight_accepts_genuinely_upgraded_version_one(tmp_path):
    fixtures = Path(__file__).resolve().parents[1] / "fixtures"
    source = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(source) as db:
        db.executescript((fixtures / "orders-v0.sql").read_text())
        db.executescript((fixtures / "orders-v0-seed.sql").read_text())
    initialize_database(source)
    snapshot = import_orders.preflight(source)
    assert [order[-1] for order in snapshot.orders] == ["unknown", "unknown"]
    assert [(item[1], item[2]) for item in snapshot.items] == [
        (0, "SYNTH-LEGACY-Z"), (1, "SYNTH-LEGACY-A"), (0, "SYNTH-LEGACY-FREE"),
    ]


@pytest.mark.parametrize(("argument", "diagnostic"), [
    ([], "64 lowercase hexadecimal characters"),
    (["--expect-source-sha256", "malformed"], "64 lowercase hexadecimal characters"),
    (["--expect-source-sha256", "0" * 64], "differs from the approved preflight digest"),
])
def test_cli_refuses_unapproved_digest_before_prompt_or_connection(source, monkeypatch, capsys, argument, diagnostic):
    monkeypatch.setattr(sys, "argv", [
        "import_orders", "--source", str(source), *argument, "--expect-target-id", FIRST,
        "--host", "127.0.0.1", "--port", "5432", "--dbname", "unused",
    ])

    def unexpected(*args, **kwargs):
        pytest.fail("Must refuse the source before prompting or opening PostgreSQL")

    monkeypatch.setattr(import_orders, "getpass", unexpected)
    monkeypatch.setattr(import_orders.psycopg, "connect", unexpected)
    with pytest.raises(SystemExit) as error:
        import_orders.main()
    assert error.value.code == 1
    assert diagnostic in capsys.readouterr().err


def _target(db):
    return db.execute("SELECT target_id FROM northstar_migrations.verification_target").fetchone()[0]


def _import(db, snapshot, *, database, target_id=None, **options):
    return import_orders.import_snapshot(
        db, snapshot, database=database, expected_sha256=snapshot.sha256, target_id=target_id, **options,
    )


def _counts(db):
    return db.execute(f"""
        SELECT (SELECT count(*) FROM northstar.orders),
               (SELECT count(*) FROM northstar.order_items),
               (SELECT count(*) FROM {RECEIPT})
    """).fetchone()


def test_import_preserves_all_values_and_refuses_repeat(isolated_pg, source):
    connect, _, _ = isolated_pg
    snapshot = import_orders.preflight(source)
    with connect("northstar_migrator") as db:
        database = db.info.dbname
        migrate.apply_migrations(db)
        target_id = _target(db)
        receipt = _import(db, snapshot, database=database, target_id=target_id)
    with connect("northstar_migrator") as db:
        assert db.execute("""
            SELECT id, tenant_id, customer_reference, currency, total_minor, created_at, sales_channel
            FROM northstar.orders ORDER BY id
        """).fetchall() == [
            (UUID(FIRST), "tenant-α", "reference-1", "GBP", 275,
             datetime(2026, 11, 11, 10, 0, 0, 123456, tzinfo=UTC), "unknown"),
            (UUID(SECOND), "tenant-β", "reference-2", "GBP", 0,
             datetime(2026, 11, 12, 10, 0, 0, tzinfo=UTC), "retail"),
        ]
        assert db.execute("""
            SELECT order_id, line_position, sku, quantity, unit_price_minor
            FROM northstar.order_items ORDER BY order_id, line_position
        """).fetchall() == [
            (UUID(FIRST), 0, "SKU-A", 2, 125), (UUID(FIRST), 1, "SKU-Z", 1, 25),
            (UUID(SECOND), 0, "SKU-FREE", 1, 0),
        ]
        expected_receipt = [(receipt, 1, snapshot.sha256, 2, 3)]
        query = f"SELECT import_id, source_schema_version, source_sha256, order_count, item_count FROM {RECEIPT}"
        assert db.execute(query).fetchall() == expected_receipt
        with pytest.raises(migrate.MigrationError, match="receipt already exists"):
            _import(db, snapshot, database=database, target_id=target_id)
        assert _counts(db) == (2, 3, 1)
        assert db.execute(query).fetchall() == expected_receipt


def test_incompatible_source_leaves_postgresql_empty(isolated_pg, source):
    connect, _, _ = isolated_pg
    with sqlite3.connect(source) as sqlite:
        sqlite.execute("UPDATE orders SET customer_reference = ?", ("a\x00b",))
    with connect("northstar_migrator") as db:
        migrate.apply_migrations(db)
        with pytest.raises(migrate.MigrationError, match="embedded NUL"):
            _import(db, import_orders.preflight(source), database=db.info.dbname)
        assert _counts(db) == (0, 0, 0)


def test_import_refuses_unexpected_destination(isolated_pg, source, tmp_path):
    connect, _, _ = isolated_pg
    snapshot = import_orders.preflight(source)
    target_id = uuid4()
    with connect("northstar_app") as db:
        with pytest.raises(migrate.MigrationError, match="migration login"):
            _import(db, snapshot, database=db.info.dbname)
    with connect("northstar_migrator") as db:
        database = db.info.dbname
        with pytest.raises(migrate.MigrationError, match="selected UTF-8"):
            _import(db, snapshot, database="wrong_database")
        with pytest.raises(migrate.MigrationError, match="requires all"):
            _import(db, snapshot, database=database, target_id=target_id)

        stage2 = tmp_path / "stage2"
        stage2.mkdir()
        shutil.copy(migrate.MIGRATIONS / "0001_orders.sql", stage2)
        assert migrate.apply_migrations(db, stage2) == [1]
        with pytest.raises(migrate.MigrationError, match="requires all"):
            _import(db, snapshot, database=database, target_id=target_id)
        assert migrate.apply_migrations(db) == [2, 3, 4, 5, 6, 7]
        with pytest.raises(migrate.MigrationError, match="target ID differs"):
            _import(db, snapshot, database=database, target_id=target_id)
        target_id = _target(db)

        db.execute("ALTER TABLE northstar.orders ADD COLUMN unexpected text")
        with pytest.raises(migrate.MigrationError, match="recorded migration state"):
            _import(db, snapshot, database=database, target_id=target_id)
        db.execute("ALTER TABLE northstar.orders DROP COLUMN unexpected")
        db.execute("""
            INSERT INTO northstar.orders
                (id, tenant_id, customer_reference, currency, total_minor, created_at, sales_channel)
            VALUES (%s, 'tenant', 'existing', 'GBP', 0, now(), 'retail')
        """, (UUID(FIRST),))
        with pytest.raises(migrate.MigrationError, match="must be empty"):
            _import(db, snapshot, database=database, target_id=target_id)
        assert _counts(db) == (1, 0, 0)


def test_import_rolls_back_partial_writes_and_receipt_failure(isolated_pg, source, monkeypatch):
    from psycopg import errors

    connect, _, _ = isolated_pg
    snapshot = import_orders.preflight(source)
    item = snapshot.items[-1]
    corrupted = replace(snapshot, items=(*snapshot.items[:-1], (*item[:3], 0, item[4])))
    with connect("northstar_migrator") as db:
        migrate.apply_migrations(db)
        target_id = _target(db)
        with pytest.raises(errors.CheckViolation):
            _import(db, corrupted, database=db.info.dbname, target_id=target_id)
        assert _counts(db) == (0, 0, 0)
        with monkeypatch.context() as patch:
            patch.setattr(import_orders, "uuid4", lambda: None)
            with pytest.raises(errors.NotNullViolation):
                _import(db, snapshot, database=db.info.dbname, target_id=target_id)
        assert _counts(db) == (0, 0, 0)
        _import(db, snapshot, database=db.info.dbname, target_id=target_id)
        assert _counts(db) == (2, 3, 1)


def test_empty_preflight_stays_available_and_import_requires_override(tmp_path, monkeypatch, capsys):
    path = tmp_path / "empty.sqlite3"
    initialize_database(path)
    monkeypatch.setattr(sys, "argv", ["import_orders", "--source", str(path), "--preflight-only"])
    import_orders.main()
    assert "0 orders, 0 items" in capsys.readouterr().out

    snapshot = import_orders.preflight(path)
    with pytest.raises(migrate.MigrationError, match="source is empty"):
        import_orders.validate_source_intent(snapshot, snapshot.sha256, allow_empty=False)
    import_orders.validate_source_intent(snapshot, snapshot.sha256, allow_empty=True)


def test_explicitly_approved_empty_import_commits_receipt(isolated_pg, tmp_path):
    path = tmp_path / "empty.sqlite3"
    initialize_database(path)
    snapshot = import_orders.preflight(path)
    connect, _, _ = isolated_pg
    with connect("northstar_migrator") as db:
        migrate.apply_migrations(db)
        target_id = _target(db)
        with pytest.raises(migrate.MigrationError, match="source is empty"):
            _import(db, snapshot, database=db.info.dbname, target_id=target_id)
        assert _counts(db) == (0, 0, 0)
        _import(db, snapshot, database=db.info.dbname, target_id=target_id, allow_empty=True)
        assert _counts(db) == (0, 0, 1)


def test_concurrent_imports_wait_then_only_one_commits(isolated_pg, source):
    connect, _, _ = isolated_pg
    snapshot = import_orders.preflight(source)

    def run_import():
        with connect("northstar_migrator") as db:
            return _import(db, snapshot, database=db.info.dbname, target_id=target_id)

    with ThreadPoolExecutor(max_workers=2) as pool, connect("northstar_migrator") as holder:
        migrate.apply_migrations(holder)
        target_id = _target(holder)
        with holder.transaction():
            holder.execute("SELECT pg_advisory_xact_lock(%s)", (migrate.LOCK_KEY,))
            contenders = [pool.submit(run_import) for _ in range(2)]
            deadline = monotonic() + 7
            waiting = 0
            while monotonic() < deadline:
                waiting = holder.execute("""
                    SELECT count(*) FROM pg_locks w JOIN pg_locks h USING (database, classid, objid, objsubid)
                    WHERE h.pid = pg_backend_pid() AND h.locktype = 'advisory' AND h.granted
                      AND w.locktype = 'advisory' AND NOT w.granted
                """).fetchone()[0]
                if waiting == 2:
                    break
                sleep(0.05)
            assert waiting == 2 and _counts(holder) == (0, 0, 0)
        results = [future.exception(timeout=15) for future in contenders]
        assert results.count(None) == 1
        error = next(error for error in results if error is not None)
        assert isinstance(error, migrate.MigrationError)
        assert "receipt already exists" in str(error)
        assert _counts(holder) == (2, 3, 1)


def test_uncertain_commit_can_be_resolved_from_durable_receipt(isolated_pg, source):
    from psycopg import OperationalError

    class LostCommitResponse:
        def __init__(self, db):
            self.db = db

        def __getattr__(self, name):
            return getattr(self.db, name)

        @contextmanager
        def transaction(self):
            with self.db.transaction():
                yield
            raise OperationalError("simulated lost commit acknowledgement")

    connect, _, _ = isolated_pg
    snapshot = import_orders.preflight(source)
    attempt = uuid4()
    with connect("northstar_migrator") as db:
        migrate.apply_migrations(db)
        target_id = _target(db)
        with pytest.raises(OperationalError, match="simulated"):
            _import(LostCommitResponse(db), snapshot, database=db.info.dbname,
                    target_id=target_id, import_id=attempt)
    with connect("northstar_migrator") as observer, observer.transaction():
        observer.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY")
        observer.execute("SELECT pg_advisory_xact_lock(%s)", (migrate.LOCK_KEY,))
        assert _target(observer) == target_id
        assert observer.execute(f"""
            SELECT import_id, source_schema_version, source_sha256, order_count, item_count FROM {RECEIPT}
        """).fetchall() == [(attempt, 1, snapshot.sha256, 2, 3)]
        assert _counts(observer) == (2, 3, 1)
