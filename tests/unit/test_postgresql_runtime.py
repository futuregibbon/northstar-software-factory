"""Local configuration and transaction-phase tests without a database."""

from contextlib import contextmanager
from uuid import UUID

import psycopg
import pytest

from northstar_orders.postgresql import runtime


@pytest.fixture
def settings(tmp_path, monkeypatch):
    for name in list(runtime.os.environ):
        if name.startswith("PG"):
            monkeypatch.delenv(name)
    password = tmp_path / "password"
    password.touch(mode=0o600)
    password.write_text("synthetic-password\n")
    for name, value in {
        "HOST": "127.0.0.1", "PORT": "35432", "DATABASE": "northstar_isolated",
        "TARGET_ID": "30000000-0000-4000-8000-000000000001", "PASSWORD_FILE": str(password),
    }.items():
        monkeypatch.setenv(f"NORTHSTAR_PG_{name}", value)
    return runtime.Settings.from_environment()


@pytest.mark.parametrize(("name", "value"), [
    ("PGSERVICE", "unexpected"),
    ("PGHOSTADDR", "192.0.2.1"),
    ("PGOPTIONS", "-c statement_timeout=0"),
    ("NORTHSTAR_PG_HOST", "localhost"),
    ("NORTHSTAR_PG_PORT", "-7"),
    ("NORTHSTAR_PG_DATABASE", "postgresql://secret@example.net/northstar"),
    ("NORTHSTAR_PG_TARGET_ID", "not-a-synthetic-uuid"),
    ("NORTHSTAR_PG_PASSWORD_FILE", "relative"),
])
def test_configuration_rejects_inherited_or_invalid_settings(settings, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(runtime.StartupError) as exc:
        runtime.Settings.from_environment()
    assert value not in str(exc.value)


def test_password_file_and_connection_parameters(settings, monkeypatch):
    assert settings.target_id == UUID("30000000-0000-4000-8000-000000000001")
    database = runtime.RuntimeDatabase(settings)

    def connect(**params):
        assert params["host"] == params["hostaddr"] == "127.0.0.1"
        assert params["user"] == "northstar_app"
        assert params["password"] == "synthetic-password"
        assert params["require_auth"] == "scram-sha-256"
        assert params["sslmode"] == params["gssencmode"] == "disable"
        assert "transaction_timeout=5000" in params["options"]
        return object()

    monkeypatch.setattr(runtime.psycopg, "connect", connect)
    assert database._connect() is not None
    settings.password_file.chmod(0o644)
    with pytest.raises(runtime.StartupError, match="owner-only"):
        runtime.RuntimeDatabase(settings)
    settings.password_file.chmod(0o600)
    link = settings.password_file.with_name("link")
    link.symlink_to(settings.password_file)
    with pytest.raises(runtime.StartupError, match="owner-only"):
        runtime._password(link)


@pytest.mark.parametrize(("phase", "error_type", "classification"), [
    ("connect", psycopg.OperationalError, runtime.StorageUnavailable),
    ("body", psycopg.errors.LockNotAvailable, runtime.StorageUnavailable),
    ("body", psycopg.errors.TransactionTimeout, runtime.StorageUnavailable),
    ("body", psycopg.errors.CheckViolation, runtime.StorageError),
    ("commit", psycopg.errors.SerializationFailure, runtime.StorageUnavailable),
    ("commit", psycopg.errors.QueryCanceled, runtime.CommitUncertain),
    ("commit", psycopg.errors.TransactionTimeout, runtime.CommitUncertain),
    ("commit", psycopg.OperationalError, runtime.CommitUncertain),
])
def test_operation_classifies_phase_and_releases_resources(settings, monkeypatch, phase, error_type, classification):
    database = runtime.RuntimeDatabase(settings)
    closed = []

    class Connection:
        def execute(self, statement):
            pass

        @contextmanager
        def transaction(self):
            yield
            if phase == "commit":
                raise error_type("sensitive payload")

        def close(self):
            closed.append(True)

    def connect():
        if phase == "connect":
            raise error_type("sensitive payload")
        return Connection()

    monkeypatch.setattr(database, "_connect", connect)
    monkeypatch.setattr(database, "_verify_target", lambda connection: None)
    for _ in range(runtime.CONNECTION_LIMIT + 1):
        with pytest.raises(classification) as result:
            with database.operation(write=True):
                if phase == "body":
                    raise error_type("sensitive payload")
        assert type(result.value) is classification
        assert "sensitive payload" not in str(result.value)
    assert len(closed) == (0 if phase == "connect" else runtime.CONNECTION_LIMIT + 1)
