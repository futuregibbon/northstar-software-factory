"""Configuration and bounded connection ownership for the Orders API."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat
from threading import BoundedSemaphore
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

APP_ROLE = "northstar_app"
SCHEMA_REVISION = 2
CONNECTION_LIMIT = 4
ADMISSION_TIMEOUT = 0.25
CONNECT_TIMEOUT = 3
LOCK_TIMEOUT_MS = 500
STATEMENT_TIMEOUT_MS = 2000
TRANSACTION_TIMEOUT_MS = 5000

TRANSIENT_ABORTS = {"25P04", "40001", "40P01", "55P03", "57014"}
UNAVAILABLE = {"53300", "57P01", "57P02", "57P03", "57P05"}


class StartupError(RuntimeError):
    """A sanitised failure to start Orders storage."""


class StorageError(RuntimeError):
    def __init__(self, category: str, sqlstate: str | None = None):
        super().__init__(category)
        self.category = category
        self.sqlstate = sqlstate


class StorageUnavailable(StorageError):
    pass


class CommitUncertain(StorageError):
    order_id: UUID | None = None


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    database: str
    target_id: UUID
    password_file: Path

    @classmethod
    def from_environment(cls):
        if any(name.startswith("PG") for name in os.environ):
            raise StartupError("Inherited libpq environment variables must be unset")
        try:
            host = os.environ["NORTHSTAR_PG_HOST"]
            port = int(os.environ["NORTHSTAR_PG_PORT"])
            database = os.environ["NORTHSTAR_PG_DATABASE"]
            target_id = UUID(os.environ["NORTHSTAR_PG_TARGET_ID"])
            password_file = Path(os.environ["NORTHSTAR_PG_PASSWORD_FILE"])
        except (KeyError, ValueError):
            raise StartupError("Missing or invalid Orders PostgreSQL configuration") from None
        if (
            host not in ("127.0.0.1", "::1") or not 1 <= port <= 65535
            or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", database) or not password_file.is_absolute()
        ):
            raise StartupError("Invalid Orders PostgreSQL endpoint or password file configuration")
        return cls(host, port, database, target_id, password_file)


def _password(path: Path) -> str:
    try:
        checkout = Path(__file__).resolve().parents[3]
        if (checkout / "pyproject.toml").is_file() and path.resolve().is_relative_to(checkout):
            raise ValueError
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise ValueError
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError
        password = raw.decode("utf-8").removesuffix("\n")
        if not password or any(c in password for c in "\x00\r\n"):
            raise ValueError
        return password
    except (OSError, ValueError, RuntimeError):
        raise StartupError("Orders requires a private, owner-only PostgreSQL password file") from None


class RuntimeDatabase:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._password = _password(settings.password_file)
        self._slots = BoundedSemaphore(CONNECTION_LIMIT)

    def _connect(self):
        return psycopg.connect(
            host=self.settings.host, hostaddr=self.settings.host, port=self.settings.port,
            dbname=self.settings.database, user=APP_ROLE, password=self._password,
            passfile=os.devnull, require_auth="scram-sha-256", connect_timeout=CONNECT_TIMEOUT,
            sslmode="disable", gssencmode="disable", channel_binding="disable",
            client_encoding="UTF8", autocommit=True, row_factory=dict_row,
            options="-c search_path=pg_catalog -c row_security=off -c synchronous_commit=on -c timezone=UTC "
                    f"-c lock_timeout={LOCK_TIMEOUT_MS} -c statement_timeout={STATEMENT_TIMEOUT_MS} "
                    f"-c transaction_timeout={TRANSACTION_TIMEOUT_MS}",
        )

    def _verify_target(self, connection):
        identity = connection.execute("""
            SELECT session_user::text AS login, current_user::text AS role,
                   current_database()::text AS database, target_id, schema_revision
            FROM northstar.runtime_contract
        """).fetchall()
        if identity != [{
            "login": APP_ROLE, "role": APP_ROLE, "database": self.settings.database,
            "target_id": self.settings.target_id, "schema_revision": SCHEMA_REVISION,
        }]:
            raise StorageError("target_or_revision_mismatch")

    @contextmanager
    def operation(self, *, write=False):
        if not self._slots.acquire(timeout=ADMISSION_TIMEOUT):
            raise StorageUnavailable("admission_timeout")
        phase = "connect"
        try:
            with closing(self._connect()) as connection, connection.transaction():
                phase = "operation"
                if not write:
                    connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                else:
                    connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ WRITE")
                self._verify_target(connection)
                yield connection
                phase = "commit" if write else "operation"
        except StorageError:
            raise
        except psycopg.Error as error:
            code = error.sqlstate
            code = code if re.fullmatch(r"[0-9A-Z]{5}", code or "") else None
            if phase == "commit" and code not in {"40001", "40P01"} and not (code and code.startswith("23")):
                raise CommitUncertain("commit_unacknowledged", code) from None
            if code in TRANSIENT_ABORTS:
                raise StorageUnavailable("transaction_aborted", code) from None
            if (code in UNAVAILABLE or (code and code.startswith("08"))
                    or (code is None and isinstance(error, psycopg.OperationalError))):
                raise StorageUnavailable("connection_unavailable", code) from None
            raise StorageError("database_failure", code) from None
        except Exception:
            if phase == "commit":
                raise CommitUncertain("commit_unacknowledged") from None
            raise StorageError("storage_operation_failed") from None
        finally:
            self._slots.release()
