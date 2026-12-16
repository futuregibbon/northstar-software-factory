"""Exercise real SQLite schema changes on temporary synthetic databases."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Barrier

from fastapi.testclient import TestClient
import pytest

from northstar_orders import database
from northstar_orders.main import create_app


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
LEGACY_ORDER_COLUMNS = "id, tenant_id, customer_reference, currency, total_minor, created_at"


@pytest.fixture
def legacy(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        for name in ("orders-v0.sql", "orders-v0-seed.sql"):
            connection.executescript((FIXTURES / name).read_text())
    return path


def schema_state(path):
    with closing(sqlite3.connect(path)) as connection:
        return (
            connection.execute("PRAGMA user_version").fetchone()[0],
            connection.execute("SELECT name, sql FROM sqlite_schema ORDER BY name").fetchall(),
        )


def snapshot(path):
    with closing(sqlite3.connect(path)) as connection:
        return (
            connection.execute(f"SELECT {LEGACY_ORDER_COLUMNS} FROM orders ORDER BY id").fetchall(),
            connection.execute("SELECT * FROM order_items ORDER BY order_id, line_position").fetchall(),
        )


def assert_upgraded(path, original):
    assert schema_state(path)[0] == 1
    assert snapshot(path) == original
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT sales_channel FROM orders ORDER BY id").fetchall() == [
            ("unknown",), ("unknown",),
        ]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_fresh_initialization(tmp_path):
    path = tmp_path / "fresh.sqlite3"
    with TestClient(create_app(path)) as client:
        assert client.get("/orders").json() == {"items": [], "limit": 20, "offset": 0, "has_more": False, "next_cursor": None}
        created = create_order(client)
        assert created["sales_channel"] == "partner"

    assert schema_state(path)[0] == 1
    with TestClient(create_app(path)) as client:
        assert client.get(f'/orders/{created["id"]}').json() == created


def create_order(client):
    response = client.post("/orders", json={
        "tenant_id": "synthetic-new",
        "customer_reference": "synthetic-after-migration",
        "currency": "GBP",
        "sales_channel": "partner",
        "items": [{"sku": "SYNTH-NEW", "quantity": 2, "unit_price_minor": 29}],
    })
    assert response.status_code == 201
    assert response.json()["total_minor"] == 58
    return response.json()


def test_upgrade_legacy_orders_preserves_every_field_and_is_repeatable(legacy):
    original = snapshot(legacy)
    before_schema = schema_state(legacy)
    assert before_schema[0] == 0
    assert all(sql is None or "sales_channel" not in sql for _, sql in before_schema[1])

    with TestClient(create_app(legacy)) as client:
        assert_upgraded(legacy, original)
        upgraded_schema = schema_state(legacy)
        page = client.get("/orders").json()
        assert [order["id"] for order in page["items"]] == [row[0] for row in reversed(original[0])]
        for order in page["items"]:
            assert order["sales_channel"] == "unknown"
            assert client.get(f'/orders/{order["id"]}').json() == order
        assert [item["sku"] for item in page["items"][1]["items"]] == ["SYNTH-LEGACY-Z", "SYNTH-LEGACY-A"]

    with TestClient(create_app(legacy)) as client:
        assert_upgraded(legacy, original)
        assert schema_state(legacy) == upgraded_schema
        created = create_order(client)
        assert client.get("/orders").json()["items"] == [created, *page["items"]]
        assert client.get(f'/orders/{created["id"]}').json() == created


def test_concurrent_startup_serializes_upgrade(legacy):
    original = snapshot(legacy)
    ready = Barrier(3, timeout=10)

    def start():
        ready.wait()
        with TestClient(create_app(legacy)) as client:
            return [order["sales_channel"] for order in client.get("/orders").json()["items"]]

    with ThreadPoolExecutor(max_workers=3) as pool:
        pending = [pool.submit(start) for _ in range(3)]
        assert [task.result(timeout=15) for task in pending] == [["unknown", "unknown"]] * 3
    assert_upgraded(legacy, original)


@pytest.mark.parametrize("case", ["future", "missing-column", "partial", "unexpected", "wrong-constraint"])
def test_rejects_unsupported_or_inconsistent_schema(legacy, case):
    if case in {"partial", "wrong-constraint"}:
        database.initialize_database(legacy)
    statements = {
        "future": "PRAGMA user_version = 99",
        "missing-column": "PRAGMA user_version = 1",
        "partial": "PRAGMA user_version = 0",
        "unexpected": "DROP INDEX orders_listing",
        "wrong-constraint": (
            "PRAGMA writable_schema = ON;"
            "UPDATE sqlite_schema SET sql = replace(sql, 'sales_channel IN', 'sales_channel NOT IN') "
            "WHERE name = 'orders';"
            "PRAGMA writable_schema = OFF;"
        ),
    }
    with closing(sqlite3.connect(legacy)) as connection:
        connection.executescript(statements[case])
    before = schema_state(legacy), snapshot(legacy)
    with pytest.raises(sqlite3.DatabaseError, match="schema"):
        with TestClient(create_app(legacy)):
            pytest.fail("Unsupported schema became ready")
    assert (schema_state(legacy), snapshot(legacy)) == before


def test_held_write_lock_blocks_startup_and_can_recover(legacy):
    original = snapshot(legacy)
    old_schema = schema_state(legacy)
    with closing(sqlite3.connect(legacy, isolation_level=None)) as locking:
        locking.execute("BEGIN IMMEDIATE")
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                with TestClient(create_app(legacy)):
                    pytest.fail("Startup bypassed the write lock")
            assert schema_state(legacy) == old_schema
        finally:
            locking.rollback()

    database.initialize_database(legacy)
    assert_upgraded(legacy, original)


def test_failure_after_ddl_and_version_write_rolls_back(legacy, monkeypatch):
    original = snapshot(legacy)
    old_schema = schema_state(legacy)
    set_version = database._set_schema_version

    def fail(connection):
        set_version(connection)
        assert connection.execute("SELECT sales_channel FROM orders").fetchone()[0] == "unknown"
        raise sqlite3.OperationalError("synthetic migration failure")

    with monkeypatch.context() as patch:
        patch.setattr(database, "_set_schema_version", fail)
        with pytest.raises(sqlite3.OperationalError, match="synthetic migration failure"):
            with TestClient(create_app(legacy)):
                pytest.fail("Startup succeeded after a migration failure")
    assert schema_state(legacy) == old_schema
    assert snapshot(legacy) == original
    database.initialize_database(legacy)
    assert_upgraded(legacy, original)


def test_process_exit_before_commit_recovers_on_next_startup(legacy):
    original = snapshot(legacy)
    old_schema = schema_state(legacy)
    child = subprocess.run([sys.executable, "-c", """
import os
import sys
from northstar_orders import database

set_version = database._set_schema_version

def interrupt(connection):
    set_version(connection)
    assert connection.execute("SELECT sales_channel FROM orders").fetchone()[0] == "unknown"
    os._exit(73)

database._set_schema_version = interrupt
database.initialize_database(sys.argv[1])
""", str(legacy)], check=False, capture_output=True, timeout=10)
    assert child.returncode == 73, child.stderr.decode(errors="replace")
    assert schema_state(legacy) == old_schema
    assert snapshot(legacy) == original
    database.initialize_database(legacy)
    assert_upgraded(legacy, original)


def test_backup_restore_preserves_legacy_schema_and_orders(legacy, tmp_path):
    original = snapshot(legacy)
    old_schema = schema_state(legacy)
    backup = tmp_path / "backup.sqlite3"
    restored = tmp_path / "restored.sqlite3"
    with closing(sqlite3.connect(legacy)) as source, closing(sqlite3.connect(backup)) as target:
        source.backup(target)
    database.initialize_database(legacy)
    assert_upgraded(legacy, original)

    with closing(sqlite3.connect(backup)) as source, closing(sqlite3.connect(restored)) as target:
        source.backup(target)
    assert schema_state(restored) == old_schema
    assert snapshot(restored) == original
    with closing(sqlite3.connect(restored)) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.OperationalError, match="no such column"):
            connection.execute("SELECT sales_channel FROM orders")
    database.initialize_database(restored)
    assert_upgraded(restored, original)
