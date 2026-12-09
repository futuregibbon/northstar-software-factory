"""Acceptance for issue #26: bump the schema revision for the outbox migrations.

The app must refuse to start against a database that is missing the outbox
migrations, instead of starting and then failing every order. And a fully
migrated database must still start and take orders.
"""

from pathlib import Path
import secrets
import shutil

from fastapi.testclient import TestClient
import pytest

from security_fixtures import authenticated_client

ORDER = {
    "customer_reference": "synthetic-customer-revision",
    "currency": "GBP",
    "sales_channel": "online",
    "items": [{"sku": "DEMO-REV", "quantity": 1, "unit_price_minor": 500}],
}


def migrate_up_to(isolated_pg, last, tmp_path, monkeypatch):
    """Migrate a fresh database through migration `last` only, and point the app at it."""
    from northstar_orders.postgresql import migrate

    partial = tmp_path / "migrations"
    partial.mkdir()
    for path in sorted(migrate.MIGRATIONS.glob("*.sql"))[:last]:
        shutil.copy(path, partial / path.name)

    connect, _close, admin = isolated_pg
    with connect("northstar_migrator") as setup:
        migrate.apply_migrations(setup, partial)
        target = setup.execute("SELECT target_id FROM northstar_migrations.verification_target").fetchone()[0]
        port, dbname = setup.info.port, setup.info.dbname
    password_file = tmp_path / "app-password"
    password_file.touch(mode=0o600)
    password_file.write_text(secrets.token_hex(32))
    admin("SET password_encryption = 'scram-sha-256'; SET log_statement = 'none'; "
          "SET log_min_error_statement = 'panic'; "
          f"ALTER ROLE northstar_app PASSWORD '{password_file.read_text()}';")
    for key, value in {
        "NORTHSTAR_PG_HOST": "127.0.0.1",
        "NORTHSTAR_PG_PORT": str(port),
        "NORTHSTAR_PG_DATABASE": dbname,
        "NORTHSTAR_PG_TARGET_ID": str(target),
        "NORTHSTAR_PG_PASSWORD_FILE": str(password_file),
    }.items():
        monkeypatch.setenv(key, value)


@pytest.mark.parametrize("last", [4, 6], ids=["before-outbox", "before-revision-bump"])
def test_app_refuses_to_start_on_a_database_missing_newer_migrations(
    last, isolated_pg, app_accounts, tmp_path, monkeypatch
):
    from northstar_orders.main import create_app
    from northstar_orders.postgresql.runtime import StartupError

    migrate_up_to(isolated_pg, last, tmp_path, monkeypatch)
    with pytest.raises(StartupError, match="startup refused"):
        with TestClient(create_app()):
            pytest.fail(f"App started on a database migrated only to {last:04d}")


def test_fully_migrated_database_reports_the_code_revision_and_takes_orders(app_target, app_accounts):
    from northstar_orders.postgresql.runtime import SCHEMA_REVISION

    assert SCHEMA_REVISION >= 2, "The outbox migrations changed the schema, so the revision must move past 1"
    _settings, _connect, _close, admin = app_target
    assert admin("SELECT schema_revision FROM northstar.runtime_contract;", "-tA").strip() == str(SCHEMA_REVISION)
    with authenticated_client(app_accounts[1]["operator"]) as client:
        assert client.post("/orders", json=ORDER).status_code == 201
