"""Orders API acceptance against disposable PostgreSQL with the runtime login."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import runpy
import secrets
from threading import Barrier, Event
from time import monotonic, sleep
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import psycopg
import pytest

from northstar_orders.database import initialize_database
from northstar_orders.main import create_app
from northstar_orders.postgresql import import_orders, migrate
from northstar_orders.postgresql.runtime import CONNECTION_LIMIT, StartupError, StorageUnavailable
from test_postgresql_stage2 import isolated_pg
from security_fixtures import ORIGIN, TENANT_A, authenticated_client, prepare_accounts

ID1 = UUID("20000000-0000-4000-8000-000000000001")
ID2 = UUID("20000000-0000-4000-8000-000000000002")
TEMPORARY = {"detail": "Order storage temporarily unavailable"}
INTERNAL = {"detail": "Internal server error"}


@pytest.fixture
def app_accounts(tmp_path, monkeypatch):
    path, credentials = prepare_accounts(tmp_path, [
        ("operator", TENANT_A, "operator", True),
        ("http", "synthetic-http-tenant", "operator", True),
        ("legacy", "synthetic-legacy-tenant", "viewer", True),
    ])
    monkeypatch.setenv("NORTHSTAR_AUTH_ACCOUNTS_FILE", str(path))
    monkeypatch.setenv("NORTHSTAR_AUTH_ORIGIN", ORIGIN)
    return path, credentials


@pytest.fixture
def app_target(isolated_pg, app_accounts, tmp_path, monkeypatch):
    connect, close, admin = isolated_pg
    with connect("northstar_migrator") as setup:
        migrate.apply_migrations(setup)
        target = setup.execute("SELECT target_id FROM northstar_migrations.verification_target").fetchone()[0]
        settings = {
            "NORTHSTAR_PG_HOST": "127.0.0.1",
            "NORTHSTAR_PG_PORT": str(setup.info.port),
            "NORTHSTAR_PG_DATABASE": setup.info.dbname,
            "NORTHSTAR_PG_TARGET_ID": str(target),
            "NORTHSTAR_PG_PASSWORD_FILE": str(tmp_path / "app-password"),
        }
    password_file = Path(settings["NORTHSTAR_PG_PASSWORD_FILE"])
    password_file.touch(mode=0o600)
    # Keep the synthetic password out of test arguments, returned data and diagnostics.
    password_file.write_text(secrets.token_hex(32))
    admin("SET password_encryption = 'scram-sha-256'; SET log_statement = 'none'; "
          "SET log_min_error_statement = 'panic'; "
          f"ALTER ROLE northstar_app PASSWORD '{password_file.read_text()}';")
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    return settings, connect, close, admin


@pytest.fixture
def client(app_target, app_accounts):
    with authenticated_client(app_accounts[1]["operator"]) as client:
        yield client


def payload(channel="online", reference="synthetic-reference"):
    return {
        "customer_reference": reference,
        "currency": "GBP", "sales_channel": channel,
        "items": [{"sku": "SKU-Z", "quantity": 2, "unit_price_minor": 125},
                  {"sku": "SKU-A", "quantity": 1, "unit_price_minor": 25}],
    }


def test_postgresql_orders_contract_and_pagination(client, app_target, app_accounts):
    _, connect, _, _ = app_target
    assert client.get("/orders").json() == {"items": [], "limit": 20, "offset": 0, "has_more": False, "next_cursor": None}
    missing = client.get(f"/orders/{uuid4()}")
    assert missing.status_code == 404 and missing.json() == {"detail": "Order not found"}
    for channel in ("online", "retail", "partner"):
        response = client.post("/orders", json=payload(channel))
        assert response.status_code == 201
        order = response.json()
        assert UUID(order["id"]).version == 4 and order["created_at"].endswith("Z")
        assert order["tenant_id"] == "synthetic-tenant"
        assert order["items"] == payload()["items"]
        assert order["total_minor"] == 275 and order["sales_channel"] == channel
        assert response.headers["location"] == f"/orders/{order['id']}"
        assert client.get(response.headers["location"]).json() == order

    with connect("northstar_migrator") as db, db.transaction():
        db.execute("""
            INSERT INTO northstar.orders
                (id, tenant_id, customer_reference, currency, sales_channel, total_minor, created_at)
            VALUES (%s, 'synthetic-tenant', 'tie-2', 'GBP', 'unknown', 0, '2030-01-01T00:00:00.123456Z'),
                   (%s, 'synthetic-tenant', 'tie-1', 'GBP', 'retail', 0, '2030-01-01T00:00:00.123456Z')
        """, (ID2, ID1))
        db.execute("""
            INSERT INTO northstar.order_items (order_id, line_position, sku, quantity, unit_price_minor)
            VALUES (%s, 0, 'FREE', 1, 0), (%s, 0, 'FREE', 1, 0)
        """, (ID2, ID1))

    with authenticated_client(app_accounts[1]["operator"]) as reopened:
        first, second = reopened.get("/orders?limit=2").json()["items"]
        assert [first["id"], second["id"]] == [str(ID1), str(ID2)]
        assert second["sales_channel"] == "unknown" and second["created_at"].endswith(".123456Z")
        assert reopened.get("/orders?limit=1&offset=1").json()["items"] == [second]
        assert reopened.get("/orders?offset=9223372036854775808").json()["items"] == []
        assert reopened.get("/orders?limit=0").status_code == 422
        assert reopened.get("/orders/not-a-uuid").status_code == 422
        for field in ("customer_reference", "sku"):
            invalid = payload()
            target = invalid["items"][0] if field == "sku" else invalid
            target[field] = "x\x00y"
            assert reopened.post("/orders", json=invalid).status_code == 422
        assert reopened.post("/orders", json=payload("unknown")).status_code == 422
        assert len(reopened.get("/orders").json()["items"]) == 5
        maximum = payload()
        maximum["items"] = [
            {"sku": f"MAX-{index}", "quantity": 10000, "unit_price_minor": 100000000}
            for index in range(100)
        ]
        created = reopened.post("/orders", json=maximum)
        assert created.status_code == 201 and created.json()["total_minor"] == 100_000_000_000_000
        assert reopened.get(created.headers["location"]).json() == created.json()


def test_wrong_target_startup_and_replacement_connection(client, app_target, monkeypatch):
    _, connect, _, _ = app_target
    monkeypatch.setenv("NORTHSTAR_PG_TARGET_ID", str(uuid4()))
    with pytest.raises(StartupError, match="target_or_revision_mismatch"):
        with TestClient(create_app()):
            pytest.fail("Wrong target started")
    with connect("northstar_migrator") as db:
        db.execute("UPDATE northstar_migrations.verification_target SET target_id = %s", (uuid4(),))
    refused = client.post("/orders", json=payload())
    assert refused.status_code == 500 and refused.json() == INTERNAL
    with connect("northstar_migrator") as db:
        assert db.execute("SELECT count(*) FROM northstar.orders").fetchone() == (0,)


def test_startup_refuses_schema_and_incompatible_privileges(app_target):
    _, connect, _, admin = app_target
    with connect("northstar_migrator") as db:
        db.execute("ALTER TABLE northstar.orders ADD COLUMN unwanted text NOT NULL DEFAULT ''")
        with pytest.raises(StartupError, match="runtime_schema_incompatible"):
            with TestClient(create_app()):
                pytest.fail("Incompatible schema started")
        db.execute("ALTER TABLE northstar.orders DROP COLUMN unwanted")
        db.execute("GRANT UPDATE ON northstar.orders TO northstar_app")
        with pytest.raises(StartupError, match="runtime_privileges_incompatible"):
            with TestClient(create_app()):
                pytest.fail("Unexpected application grant was accepted")
        db.execute("REVOKE UPDATE ON northstar.orders FROM northstar_app")
    admin("ALTER ROLE northstar_app NOLOGIN;")
    with pytest.raises(StartupError, match="startup refused"):
        with TestClient(create_app()):
            pytest.fail("Disabled login started")


def test_runtime_least_privilege(client):
    database = client.app.state.repository.database
    with database.operation() as db:
        assert db.execute("SELECT schema_revision FROM northstar.runtime_contract").fetchone() == {
            "schema_revision": 2,
        }
    with database._connect() as db:
        for statement in (
            "SELECT * FROM northstar_migrations.schema_migrations",
            "SELECT * FROM northstar_migrations.import_receipt",
            "SELECT * FROM northstar_migrations.verification_target",
            "UPDATE northstar.runtime_contract SET target_id = NULL",
            "UPDATE northstar.orders SET total_minor = 0",
            "DELETE FROM northstar.orders",
            "TRUNCATE northstar.order_items",
            "CREATE TABLE northstar.forbidden (id integer)",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute(statement)


def test_failed_later_item_rolls_back_and_releases_connection(client, app_target, caplog):
    _, connect, _, _ = app_target
    with connect("northstar_migrator") as writer:
        writer.execute("""
            ALTER TABLE northstar.order_items ADD CONSTRAINT injected_failure CHECK (sku <> 'SKU-A')
        """)
        for _ in range(5):
            response = client.post("/orders", json=payload())
            assert response.status_code == 500 and response.json() == INTERNAL
            assert "location" not in response.headers
        assert writer.execute("""
            SELECT (SELECT count(*) FROM northstar.orders), (SELECT count(*) FROM northstar.order_items)
        """).fetchone() == (0, 0)
        deadline = monotonic() + 2
        while writer.execute("""
            SELECT count(*) FROM pg_stat_activity WHERE usename = 'northstar_app'
        """).fetchone() != (0,):
            assert monotonic() < deadline, "Application connection remained open"
            sleep(0.02)
        writer.execute("ALTER TABLE northstar.order_items DROP CONSTRAINT injected_failure")
    assert "injected_failure" not in caplog.text and "synthetic-reference" not in caplog.text
    assert client.post("/orders", json=payload()).status_code == 201


def test_retrieval_uses_one_repeatable_read_snapshot(client, app_target, monkeypatch):
    _, connect, _, _ = app_target
    created = client.post("/orders", json=payload()).json()
    repository = client.app.state.repository
    load = repository._load_orders

    def update_between_queries(reader, rows, tenant_id):
        with connect("northstar_migrator") as writer:
            writer.execute("UPDATE northstar.order_items SET sku = 'AFTER' WHERE line_position = 0")
        return load(reader, rows, tenant_id)

    with monkeypatch.context() as patch:
        patch.setattr(repository, "_load_orders", update_between_queries)
        assert client.get(f"/orders/{created['id']}").json()["items"][0]["sku"] == "SKU-Z"
    assert client.get("/orders").json()["items"][0]["items"][0]["sku"] == "AFTER"


def test_lock_timeout_and_outage_recovery(client, app_target):
    _, connect, _, admin = app_target
    with connect("northstar_migrator") as locker, locker.transaction():
        locker.execute("LOCK TABLE northstar.orders IN ACCESS EXCLUSIVE MODE")
        response = client.post("/orders", json=payload())
        assert response.status_code == 503 and response.json() == TEMPORARY
    assert client.get("/orders").json()["items"] == []
    admin("ALTER ROLE northstar_app NOLOGIN;")
    response = client.get("/orders")
    assert response.status_code == 503 and response.json() == TEMPORARY
    admin("ALTER ROLE northstar_app LOGIN;")
    assert client.get("/orders").status_code == 200
    database = client.app.state.repository.database
    with pytest.raises(StorageUnavailable, match="transaction_aborted"):
        with database.operation() as db:
            db.execute("SELECT pg_sleep(3)")
    with pytest.raises(StorageUnavailable, match="transaction_aborted") as timed_out:
        with database.operation(write=True) as db:
            assert db.execute("SHOW transaction_timeout").fetchone() == {"transaction_timeout": "5s"}
            db.execute("""
                INSERT INTO northstar.orders
                    (id, tenant_id, customer_reference, currency, sales_channel, total_minor, created_at)
                VALUES (%s, 'synthetic', 'timeout', 'GBP', 'online', 0, now())
            """, (ID1,))
            # Individual statements stay below 2s while the transaction exceeds 5s.
            for _ in range(6):
                db.execute("SELECT pg_sleep(1)")
    assert timed_out.value.sqlstate == "25P04"
    assert db.closed
    acquired = 0
    try:
        for _ in range(CONNECTION_LIMIT):
            assert database._slots.acquire(blocking=False), "Timed-out operation leaked an admission slot"
            acquired += 1
    finally:
        for _ in range(acquired):
            database._slots.release()
    recovered = client.get("/orders")
    assert recovered.status_code == 200 and recovered.json()["items"] == []


def test_admission_exhaustion_releases_slots(client):
    database = client.app.state.repository.database
    ready, release = Barrier(5, timeout=4), Event()

    def occupy():
        with database.operation():
            ready.wait()
            assert release.wait(4)

    with ThreadPoolExecutor(max_workers=4) as pool:
        operations = [pool.submit(occupy) for _ in range(4)]
        try:
            ready.wait()
            response = client.get("/orders")
            assert response.status_code == 503 and response.json() == TEMPORARY
        finally:
            release.set()
        for operation in operations:
            operation.result(timeout=5)
    assert client.get("/orders").status_code == 200


def test_commit_ack_loss_does_not_replay(client, monkeypatch, caplog):
    database = client.app.state.repository.database
    connect = database._connect

    class LostAck:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        @contextmanager
        def transaction(self):
            with self.connection.transaction():
                yield
            raise psycopg.OperationalError("simulated sensitive acknowledgement error")

    with monkeypatch.context() as patch:
        patch.setattr(database, "_connect", lambda: LostAck(connect()))
        response = client.post("/orders", json=payload())
    assert response.status_code == 500 and response.json() == INTERNAL
    assert "location" not in response.headers
    assert "commit_unacknowledged" in caplog.text and "simulated sensitive" not in caplog.text
    orders = client.get("/orders").json()["items"]
    assert len(orders) == 1
    assert f"order UUID {orders[0]['id']}" in caplog.text


@pytest.mark.parametrize("legacy", [False, True], ids=["fresh", "historical"])
def test_live_frontend_postgresql(app_target, app_accounts, tmp_path, legacy):
    settings, connect, close, _ = app_target
    root = Path(__file__).resolve().parents[2]
    runner = runpy.run_path(root / "frontend/integration/run_orders.py")
    if legacy:
        path = tmp_path / "legacy-http.sqlite3"
        runner["seed_legacy_database"](path)
        initialize_database(path)
        snapshot = import_orders.preflight(path)
        with connect("northstar_migrator") as db:
            import_orders.import_snapshot(
                db, snapshot, database=settings["NORTHSTAR_PG_DATABASE"],
                expected_sha256=snapshot.sha256, target_id=UUID(settings["NORTHSTAR_PG_TARGET_ID"]),
            )
    close("northstar_migrator")
    path, accounts = app_accounts
    runner["run_suite"](tmp_path, lambda: None, legacy=legacy, pg_environment=settings,
                        account_file=path, credentials=accounts["legacy" if legacy else "http"])


def test_postgresql_sales_channel_filter(client, app_accounts):
    for channel in ("partner", "online", "partner", "retail", "partner"):
        assert client.post("/orders", json=payload(channel)).status_code == 201
    with authenticated_client(app_accounts[1]["http"]) as other:
        assert other.post("/orders", json=payload("partner")).status_code == 201
        assert other.post("/orders", json=payload("retail")).status_code == 201
        other_ids = {item["id"] for item in other.get("/orders").json()["items"]}
    everything = client.get("/orders").json()
    assert len(everything["items"]) == 5
    page = client.get("/orders?sales_channel=partner&limit=2").json()
    assert len(page["items"]) == 2 and page["has_more"] is True
    assert {item["sales_channel"] for item in page["items"]} == {"partner"}
    last = client.get("/orders?sales_channel=partner&limit=2&offset=2").json()
    assert len(last["items"]) == 1 and last["has_more"] is False
    assert client.get("/orders?sales_channel=unknown").json()["items"] == []
    for channel in ("online", "retail", "partner"):
        ids = {item["id"] for item in client.get(f"/orders?sales_channel={channel}").json()["items"]}
        assert ids and not ids & other_ids
    assert client.get("/orders?sales_channel=bogus").status_code == 422


def test_postgresql_customer_reference_filter(client, app_accounts):
    for reference, channel in (("ACME-001", "partner"), ("ACME-001", "online"),
                               ("acme-001", "partner"), ("ACME-001", "partner"), ("BETA-002", "partner")):
        assert client.post("/orders", json=payload(channel, reference)).status_code == 201
    with authenticated_client(app_accounts[1]["http"]) as other:
        assert other.post("/orders", json=payload("partner", "ACME-001")).status_code == 201
        other_ids = {item["id"] for item in other.get("/orders").json()["items"]}
    acme = client.get("/orders?customer_reference=ACME-001").json()["items"]
    assert len(acme) == 3 and {o["customer_reference"] for o in acme} == {"ACME-001"}
    assert not {o["id"] for o in acme} & other_ids  # same reference, other tenant: never returned
    both = client.get("/orders?customer_reference=ACME-001&sales_channel=partner").json()["items"]
    assert len(both) == 2
    page = client.get("/orders?customer_reference=ACME-001&limit=2").json()
    assert len(page["items"]) == 2 and page["has_more"] is True
    lower = client.get("/orders?customer_reference=acme-001").json()["items"]
    assert [o["customer_reference"] for o in lower] == ["acme-001"]  # case-sensitive
    assert client.get("/orders", params={"customer_reference": "x" * 101}).status_code == 422
