"""Repository integration tests use only synthetic data and real SQLite files."""

import sqlite3
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from northstar_orders.database import connect, initialize_database
from northstar_orders.domain import calculate_total_minor
from northstar_orders.models import OrderCreate
from northstar_orders.repository import OrderRepository


@pytest.fixture
def database_path(tmp_path):
    path = tmp_path / "synthetic-orders.sqlite3"
    initialize_database(path)
    return path


@pytest.fixture
def repository(database_path):
    return OrderRepository(database_path)


def request(tenant_id="synthetic-tenant-001"):
    return OrderCreate(
        tenant_id=tenant_id, customer_reference="synthetic-customer-001", currency="GBP", sales_channel="online",
        items=[{"sku": "DEMO-Z", "quantity": 2, "unit_price_minor": 1250},
               {"sku": "DEMO-A", "quantity": 3, "unit_price_minor": 99},
               {"sku": "DEMO-FREE", "quantity": 1, "unit_price_minor": 0}],
    )


def create(repository, tenant_id="synthetic-tenant-001"):
    order = request(tenant_id)
    return repository.create(order, calculate_total_minor(order.items))


@pytest.mark.parametrize("channel", ["online", "retail", "partner"])
def test_create_get_list_and_reopen(repository, database_path, channel):
    payload = request().model_dump()
    order_request = OrderCreate.model_validate({**payload, "sales_channel": channel})
    order = repository.create(order_request, calculate_total_minor(order_request.items))
    assert order.sales_channel == channel
    assert isinstance(order.id, UUID)
    assert order.created_at.utcoffset().total_seconds() == 0
    assert order.total_minor == 2797
    assert order.items == request().items
    assert repository.get(order.id) == order
    assert repository.list().items == [order]
    initialize_database(database_path)  # Idempotent initialization preserves data.
    reopened = OrderRepository(database_path)
    assert reopened.get(order.id) == order
    assert reopened.list().items == [order]
    with connect(database_path) as connection:
        row = connection.execute("SELECT typeof(total_minor), created_at, sales_channel FROM orders").fetchone()
        assert row[0] == "integer"
        assert row[1].endswith("+00:00")
        assert row[2] == channel
        assert connection.execute("SELECT typeof(unit_price_minor) FROM order_items").fetchone()[0] == "integer"


def test_empty_missing_and_out_of_range_page(repository):
    assert repository.get(uuid4()) is None
    assert repository.list().model_dump() == {"items": [], "limit": 20, "offset": 0, "has_more": False, "next_cursor": None}
    create(repository)
    assert repository.list(offset=10).items == []


def test_parameterized_tenant_metadata_has_no_isolation(repository):
    tenants = ["synthetic-tenant-001", "synthetic-tenant-002", "synthetic'); DROP TABLE orders; --"]
    orders = [create(repository, tenant) for tenant in tenants]
    assert {order.tenant_id for order in repository.list().items} == set(tenants)
    for order in orders:
        assert repository.get(order.id) == order


def test_deterministic_ordering_and_pagination(repository, database_path):
    orders = [create(repository) for _ in range(4)]
    with connect(database_path) as connection:
        for order, timestamp in zip(orders, ["2026-11-11T10:00:00.000000+00:00"] * 3 + ["2026-11-12T10:00:00.000000+00:00"]):
            connection.execute("UPDATE orders SET created_at = ? WHERE id = ?", (timestamp, str(order.id)))
    expected = [orders[3].id] + sorted((order.id for order in orders[:3]), key=str)
    assert [order.id for order in repository.list().items] == expected
    assert [order.id for order in repository.list().items] == expected
    page = repository.list(limit=2, offset=1)
    assert [order.id for order in page.items] == expected[1:3]
    assert (page.limit, page.offset) == (2, 1)
    assert len(repository.list(limit=1).items) == 1
    assert len(repository.list(limit=100).items) == 4


@pytest.mark.parametrize("kwargs", [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"limit": True}, {"offset": "0"}])
def test_invalid_pagination(repository, kwargs):
    with pytest.raises(ValidationError):
        repository.list(**kwargs)


def test_foreign_keys_on_every_connection_and_connections_close(database_path):
    for _ in range(2):
        with connect(database_path) as connection:
            assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO order_items VALUES (?, ?, ?, ?, ?)",
                    (str(uuid4()), 0, "SYNTHETIC-ORPHAN", 1, 10),
                )
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")


def test_later_item_failure_rolls_back_order_and_earlier_item(repository, database_path):
    existing = create(repository)
    with connect(database_path) as connection:
        connection.execute("""CREATE TRIGGER synthetic_item_failure BEFORE INSERT ON order_items
            WHEN NEW.sku = 'DEMO-A' BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic failure"):
        create(repository)
    assert repository.list().items == [existing]
    with connect(database_path) as connection:
        assert connection.execute("SELECT count(*) FROM orders").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM order_items").fetchone()[0] == 3


@pytest.mark.parametrize("field,value", [
    ("tenant_id", None), ("tenant_id", ""), ("tenant_id", "   "),
    ("tenant_id", "t" * 101), ("tenant_id", " synthetic-tenant "),
    ("customer_reference", ""), ("currency", "USD"), ("total_minor", -1),
    ("total_minor", 1.5), ("sales_channel", None), ("sales_channel", "Online"),
])
def test_order_database_constraints(repository, database_path, field, value):
    order = create(repository)
    # Field names are fixed test parameters, never user input.
    with pytest.raises(sqlite3.IntegrityError):
        with connect(database_path) as connection:
            connection.execute(f"UPDATE orders SET {field} = ? WHERE id = ?", (value, str(order.id)))
    assert repository.get(order.id) == order


@pytest.mark.parametrize("field,value", [
    ("line_position", -1), ("line_position", 100), ("sku", ""),
    ("sku", "s" * 65), ("quantity", 0), ("quantity", 10_001), ("quantity", 1.5),
    ("unit_price_minor", -1), ("unit_price_minor", 100_000_001), ("unit_price_minor", 1.5),
])
def test_item_database_constraints(repository, database_path, field, value):
    order = create(repository)
    with pytest.raises(sqlite3.IntegrityError):
        with connect(database_path) as connection:
            connection.execute(f"UPDATE order_items SET {field} = ? WHERE order_id = ? AND line_position = 0", (value, str(order.id)))
    assert repository.get(order.id) == order


@pytest.mark.parametrize("position,sku", [(0, "SYNTHETIC-NEW"), (3, "DEMO-Z")])
def test_duplicate_positions_and_skus_rejected(repository, database_path, position, sku):
    order = create(repository)
    with pytest.raises(sqlite3.IntegrityError):
        with connect(database_path) as connection:
            connection.execute("INSERT INTO order_items VALUES (?, ?, ?, ?, ?)", (str(order.id), position, sku, 1, 0))


def test_listing_uses_two_selects(repository, database_path, monkeypatch):
    from contextlib import contextmanager
    import northstar_orders.repository as module

    for _ in range(3):
        create(repository)
    statements = []

    @contextmanager
    def traced(path):
        with connect(path) as connection:
            connection.set_trace_callback(statements.append)
            yield connection

    monkeypatch.setattr(module, "connect", traced)
    assert len(repository.list().items) == 3
    assert len([sql for sql in statements if sql.startswith("SELECT")]) == 2


def test_unusable_path_fails_initialization(tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        initialize_database(tmp_path / "missing" / "synthetic.sqlite3")
