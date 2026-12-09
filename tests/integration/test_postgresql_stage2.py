"""Opt-in integration tests with a fresh, fixture-owned PostgreSQL 17 container."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4

import pytest

OPS = Path(__file__).resolve().parents[2] / "ops" / "postgresql"
IMAGE = "postgres:17.12-bookworm"
DEFAULT_DOCKER_HOST = "unix:///var/run/docker.sock"
OWNER_LABEL = "northstar.stage2.fixture"
PG_TIMEOUT_OPTIONS = "-c statement_timeout=15s -c lock_timeout=5s"
MAINTENANCE_ROLES = ("northstar_migrator", "northstar_verifier")
ROLES = (*MAINTENANCE_ROLES, "northstar_app")
UNRELATED = "stage2_unrelated"
ORDERS = "northstar.orders"
ITEMS = "northstar.order_items"
HISTORY = "northstar_migrations.schema_migrations"
INSERT_ORDER = f"""
INSERT INTO {ORDERS} VALUES (%s, 'tenant-a', 'ref-a', 'GBP', %s, 100000000000000,
                            '2026-01-01T12:00:00.123456Z')
"""
INSERT_ITEM = f"INSERT INTO {ITEMS} VALUES (%s, %s, %s, %s, %s)"


class _SecretMapping(dict):
    def __repr__(self):
        return "<fixture credentials redacted>"


def _docker_host():
    endpoint = os.environ.get("NORTHSTAR_TEST_DOCKER_HOST", DEFAULT_DOCKER_HOST)
    scheme, _, socket_path = endpoint.partition("://")
    if (
        scheme != "unix"
        or not socket_path.startswith("/")
        or socket_path.startswith("//")
        or endpoint != endpoint.strip()
        or any(character in socket_path for character in "\x00?#%")
    ):
        raise ValueError("NORTHSTAR_TEST_DOCKER_HOST must use unix:///absolute/path")
    try:
        is_socket = Path(socket_path).is_socket()
    except OSError:
        is_socket = False
    if not is_socket:
        raise ValueError("NORTHSTAR_TEST_DOCKER_HOST must point to an existing local Unix socket")
    return endpoint


@pytest.fixture
def isolated_pg(tmp_path, monkeypatch, request):
    if os.environ.get("NORTHSTAR_STAGE2_DOCKER_TESTS") != "1":
        pytest.skip("requires explicitly enabled isolated PostgreSQL Docker tests")
    try:
        docker_host = _docker_host()
    except ValueError as error:
        pytest.fail(str(error), pytrace=False)

    import psycopg

    # Use only the fixture's endpoint and generated identities. libpq and Docker
    # configuration from the developer's environment must not select a target.
    for key in os.environ:
        if key.startswith("PG"):
            monkeypatch.delenv(key)
    token = secrets.token_hex(16)
    name = f"northstar-stage2-{token}"
    database = f"northstar_stage2_{token}"
    passwords = _SecretMapping(
        (role, secrets.token_hex(32)) for role in ("northstar_admin", *ROLES)
    )
    env = _SecretMapping(PATH=os.environ["PATH"], POSTGRES_PASSWORD=passwords["northstar_admin"])
    docker = ["docker", "--config", str(tmp_path), "--host", docker_host]

    def run(*args, stdin=None, check=True):
        try:
            result = subprocess.run(
                [*docker, *args], env=env, input=stdin, capture_output=True, text=True, timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            pytest.fail(f"Isolated Docker command {args[0]} did not complete", pytrace=False)
        if check and result.returncode:
            pytest.fail(f"Isolated Docker command {args[0]} failed (exit {result.returncode})", pytrace=False)
        return result

    def admin(script, *args, user="northstar_admin", dbname=database, expected_error=None):
        result = run("exec", "-i", "--env", f"PGOPTIONS={PG_TIMEOUT_OPTIONS}", name,
                     "psql", "-X", "-v", "ON_ERROR_STOP=1", "-U", user,
                     "-d", dbname, *args, stdin=script, check=expected_error is None)
        if expected_error is not None and (not result.returncode or expected_error not in result.stderr):
            pytest.fail("Expected administrative refusal was not observed", pytrace=False)
        return result.stdout

    def close(role):
        admin((OPS / "close-window.sql").read_text(), "-v", f"role={role}")

    @contextmanager
    def connect(role, dbname=database):
        try:
            connection = psycopg.connect(
                host="127.0.0.1", hostaddr="127.0.0.1", port=port, dbname=dbname, user=role,
                password=passwords[role], passfile=os.devnull, sslmode="disable",
                gssencmode="disable", require_auth="scram-sha-256", connect_timeout=3,
                autocommit=True, options=PG_TIMEOUT_OPTIONS,
            )
        except psycopg.OperationalError:
            raise psycopg.OperationalError("Isolated PostgreSQL login failed") from None
        with connection:
            yield connection

    def cleanup():
        # List stopped containers too, including ones left by a failed start.
        listing = run(
            "ps", "--all", "--no-trunc", "--filter", f"name=^/{name}$",
            "--format", '{{.ID}} {{.Label "' + OWNER_LABEL + '"}}',
        ).stdout.strip()
        if not listing:
            return
        match = re.fullmatch(r"([a-f0-9]{64}) " + token, listing)
        if match is None:
            pytest.fail(f"Cannot establish ownership of isolated container {name}")
        container_id = match[1]
        removed = run("rm", "-f", "-v", container_id, check=False)
        remaining = run(
            "ps", "--all", "--no-trunc", "--filter", f"id={container_id}", "--format", "{{.ID}}",
        ).stdout.strip()
        if removed.returncode or remaining:
            pytest.fail(
                f"Cleanup of isolated container {name} failed "
                f"(docker rm exit {removed.returncode}, container still listed: {bool(remaining)})"
            )

    # Pytest reports finalizer errors separately from setup and test failures.
    request.addfinalizer(cleanup)
    run("run", "--detach", "--pull=never", "--name", name, "--label", f"{OWNER_LABEL}={token}",
        "--publish", "127.0.0.1::5432", "--tmpfs", "/var/lib/postgresql/data:rw",
        "--env", "POSTGRES_PASSWORD", "--env", "POSTGRES_HOST_AUTH_METHOD=scram-sha-256",
        "--env", "POSTGRES_USER=northstar_admin", "--env", f"POSTGRES_DB={database}", IMAGE)
    deadline = monotonic() + 45
    while run("exec", name, "pg_isready", "-h", "127.0.0.1", "-t", "1", check=False).returncode:
        if monotonic() >= deadline:
            pytest.fail("Isolated PostgreSQL did not become ready")
        sleep(0.25)
    binding = run("port", name, "5432/tcp").stdout.strip()
    host, _, port_text = binding.rpartition(":")
    assert host == "127.0.0.1" and port_text.isdecimal()
    port = int(port_text)
    admin(f"CREATE DATABASE {UNRELATED};")
    admin((OPS / "provision.sql").read_text(), "-v", f"target_db={database}")
    admin((OPS / "restrict-connect.sql").read_text(), "-v", f"target_db={database}",
          "-v", "approve_cluster_acl=yes")
    admin(
        "SET password_encryption = 'scram-sha-256'; SET log_statement = 'none'; "
        "SET log_min_error_statement = 'panic';\n"
        + "\n".join(f"ALTER ROLE {role} LOGIN PASSWORD '{passwords[role]}';" for role in ROLES)
        + "\nSELECT format('ALTER ROLE %I VALID UNTIL %L', rolname, now() + interval '15 minutes') "
        "FROM pg_roles WHERE rolname IN ('northstar_migrator', 'northstar_verifier') \\gexec\n"
    )
    return connect, close, admin


def test_docker_host_uses_linux_default_without_inheriting_docker_host(monkeypatch):
    monkeypatch.delenv("NORTHSTAR_TEST_DOCKER_HOST", raising=False)
    monkeypatch.setenv("DOCKER_HOST", "tcp://remote.example:2375")
    monkeypatch.setattr(Path, "is_socket", lambda path: path == Path("/var/run/docker.sock"))
    assert _docker_host() == "unix:///var/run/docker.sock"


def test_docker_host_accepts_explicit_unix_socket(monkeypatch, tmp_path):
    path = tmp_path / "docker.sock"
    endpoint = f"unix://{path}"
    monkeypatch.setenv("NORTHSTAR_TEST_DOCKER_HOST", endpoint)
    original_stat = Path.stat

    def stat_with_socket(candidate, **kwargs):
        if candidate == path:
            return SimpleNamespace(st_mode=stat.S_IFSOCK)
        return original_stat(candidate, **kwargs)

    monkeypatch.setattr(Path, "stat", stat_with_socket)
    assert _docker_host() == endpoint


@pytest.mark.parametrize("endpoint", [
    "", "tcp://127.0.0.1:2375", "ssh://remote.example",
    "unix://remote.example/docker.sock", "unix://relative.sock",
])
def test_docker_host_rejects_nonlocal_or_malformed_endpoints(monkeypatch, endpoint):
    monkeypatch.setenv("NORTHSTAR_TEST_DOCKER_HOST", endpoint)
    with pytest.raises(ValueError, match="must use unix:///absolute/path"):
        _docker_host()


@pytest.mark.parametrize("create_file", [False, True], ids=["missing", "regular-file"])
def test_docker_host_rejects_missing_path_and_regular_file(monkeypatch, tmp_path, create_file):
    path = tmp_path / "docker.sock"
    if create_file:
        path.touch()
    monkeypatch.setenv("NORTHSTAR_TEST_DOCKER_HOST", f"unix://{path}")
    with pytest.raises(ValueError, match="existing local Unix socket"):
        _docker_host()


@pytest.fixture
def migration_module():
    from northstar_orders.postgresql import migrate
    return migrate


def test_schema_repeatability_and_constraints(isolated_pg, migration_module):
    from psycopg import errors

    connect, _, _ = isolated_pg
    with connect("northstar_migrator") as db:
        assert migration_module.apply_migrations(db) == [1, 2, 3, 4, 5, 6, 7]
        before = db.execute(f"SELECT * FROM {HISTORY}").fetchall()
        assert len(before) == 7
        assert migration_module.apply_migrations(db) == []
        assert db.execute(f"SELECT * FROM {HISTORY}").fetchall() == before
        order_id = uuid4()
        db.execute(INSERT_ORDER, (order_id, "unknown"))
        db.execute(INSERT_ITEM, (order_id, 0, "sku-a", 10000, 100000000))
        row = db.execute(f"SELECT id, sales_channel, total_minor, created_at FROM {ORDERS}").fetchone()
        assert row[:3] == (order_id, "unknown", 100000000000000)
        assert row[3].isoformat() == "2026-01-01T12:00:00.123456+00:00"
        with pytest.raises(errors.UniqueViolation):
            db.execute(INSERT_ORDER, (order_id, "retail"))
        with pytest.raises(errors.CheckViolation):
            db.execute(INSERT_ORDER, (uuid4(), "unsupported"))
        for values, error in [
            ((uuid4(), 0, "sku-a", 1, 0), errors.ForeignKeyViolation),
            ((order_id, 0, "sku-b", 1, 0), errors.UniqueViolation),
            ((order_id, 1, "sku-a", 1, 0), errors.UniqueViolation),
            ((order_id, 100, "sku-b", 1, 0), errors.CheckViolation),
            ((order_id, 1, "sku-b", 10001, 0), errors.CheckViolation),
            ((order_id, 1, "sku-b", 1, 100000001), errors.CheckViolation),
        ]:
            with pytest.raises(error):
                db.execute(INSERT_ITEM, values)
        db.execute(INSERT_ITEM, (order_id, 1, "SKU-A", 1, 0))
        db.execute(INSERT_ITEM, (order_id, 99, "z" * 64, 1, 0))
        assert db.execute(
            f"SELECT quantity * unit_price_minor FROM {ITEMS} WHERE line_position = 0"
        ).fetchone() == (1_000_000_000_000,)
        for position, sku, quantity, price in [
            (-1, "sku-b", 1, 0), (2, "", 1, 0), (2, " sku-b", 1, 0),
            (2, "z" * 65, 1, 0), (2, "sku-b", 0, 0), (2, "sku-b", 1, -1),
        ]:
            with pytest.raises(errors.CheckViolation):
                db.execute(INSERT_ITEM, (order_id, position, sku, quantity, price))
        for column, value in [
            ("tenant_id", ""), ("tenant_id", "z" * 101), ("customer_reference", " reference"),
            ("customer_reference", "z" * 101), ("currency", "USD"), ("total_minor", -1),
            ("created_at", "infinity"),
        ]:
            with pytest.raises(errors.CheckViolation):
                db.execute(f"UPDATE {ORDERS} SET {column} = %s", (value,))
        with pytest.raises(errors.NotNullViolation):
            db.execute(f"UPDATE {ORDERS} SET sales_channel = NULL")
        db.execute(f"UPDATE {ORDERS} SET tenant_id = %s, customer_reference = %s, total_minor = 0",
                   ("x" * 100, "y" * 100))
        index = db.execute(
            "SELECT indexdef FROM pg_indexes WHERE schemaname = 'northstar' AND indexname = 'orders_listing'"
        ).fetchone()[0]
        assert "(created_at DESC, id)" in index


def test_concurrent_migrations(isolated_pg, migration_module):
    connect, _, _ = isolated_pg

    def migrate():
        with connect("northstar_migrator") as db:
            return migration_module.apply_migrations(db)

    with ThreadPoolExecutor(max_workers=2) as pool, connect("northstar_migrator") as holder:
        with holder.transaction():
            holder.execute("SELECT pg_advisory_xact_lock(%s)", (migration_module.LOCK_KEY,))
            runners = [pool.submit(migrate) for _ in range(2)]
            deadline = monotonic() + 7
            while monotonic() < deadline:
                waiting = holder.execute("""
                    SELECT count(*) FROM pg_locks AS waiter JOIN pg_locks AS holder
                      USING (database, classid, objid, objsubid)
                    WHERE holder.pid = pg_backend_pid() AND holder.locktype = 'advisory'
                      AND holder.granted AND waiter.locktype = 'advisory' AND NOT waiter.granted
                """).fetchone()[0]
                if waiting == 2:
                    break
                sleep(0.05)
            assert waiting == 2
            assert holder.execute("SELECT to_regclass(%s)", (HISTORY,)).fetchone() == (None,)
        assert sorted(runner.result(timeout=15) for runner in runners) == [[], [1, 2, 3, 4, 5, 6, 7]]


def test_migration_lock_timeout_leaves_schema_unchanged(isolated_pg, migration_module):
    from psycopg import errors

    connect, _, _ = isolated_pg
    with connect("northstar_migrator") as holder, connect("northstar_migrator") as runner:
        with holder.transaction():
            holder.execute("SELECT pg_advisory_xact_lock(%s)", (migration_module.LOCK_KEY,))
            before = holder.execute(migration_module.CATALOG).fetchone()
            with pytest.raises(errors.LockNotAvailable):
                migration_module.apply_migrations(runner)
            assert runner.execute(migration_module.CATALOG).fetchone() == before
            assert runner.execute("SELECT to_regclass(%s)", (HISTORY,)).fetchone() == (None,)
        assert migration_module.apply_migrations(runner) == [1, 2, 3, 4, 5, 6, 7]


def test_failed_batch_rolls_back_and_can_retry(isolated_pg, migration_module, tmp_path):
    from psycopg import errors

    connect, _, _ = isolated_pg
    directory = tmp_path / "migrations"
    shutil.copytree(migration_module.MIGRATIONS, directory)
    bad = directory / "0008_failure.sql"
    with connect("northstar_migrator") as db:
        for failure, error in [
            ("SELECT 1 / 0;", errors.DivisionByZero),
            ("COMMIT;", errors.FeatureNotSupported),
        ]:
            bad.write_text(f"CREATE TABLE northstar.partial (id integer);\n{failure}\n")
            with pytest.raises(error):
                migration_module.apply_migrations(db, directory)
            assert db.execute(
                "SELECT to_regclass(%s), to_regclass(%s), to_regclass('northstar.partial')",
                (ORDERS, HISTORY),
            ).fetchone() == (None, None, None)
        assert migration_module.apply_migrations(db) == [1, 2, 3, 4, 5, 6, 7]


def test_rejects_unexpected_and_modified_state(isolated_pg, migration_module, tmp_path):
    connect, _, _ = isolated_pg
    with connect("northstar_migrator") as db:
        db.execute("CREATE TABLE northstar.unexpected (id integer)")
        with pytest.raises(migration_module.MigrationError, match="without migration history"):
            migration_module.apply_migrations(db)
        assert db.execute("SELECT to_regclass(%s)", (HISTORY,)).fetchone() == (None,)
        db.execute("DROP TABLE northstar.unexpected")
        assert migration_module.apply_migrations(db) == [1, 2, 3, 4, 5, 6, 7]

        directory = tmp_path / "changed"
        shutil.copytree(migration_module.MIGRATIONS, directory)
        changed = directory / "0001_orders.sql"
        changed.write_bytes(changed.read_bytes() + b"\n-- modified\n")
        with pytest.raises(migration_module.MigrationError, match="checksums differ"):
            migration_module.apply_migrations(db, directory)

        db.execute(f"ALTER TABLE {ORDERS} DROP COLUMN sales_channel")
        with pytest.raises(migration_module.MigrationError, match="recorded migration state"):
            migration_module.apply_migrations(db)


def test_rejects_access_drift_before_and_after_baseline(isolated_pg, migration_module):
    connect, _, admin = isolated_pg
    changes = [
        ("GRANT USAGE ON SCHEMA northstar_migrations TO PUBLIC",
         "REVOKE USAGE ON SCHEMA northstar_migrations FROM PUBLIC", "ownership.*grants"),
        ("ALTER SCHEMA northstar OWNER TO northstar_admin",
         "ALTER SCHEMA northstar OWNER TO northstar_migrator", "ownership.*grants"),
        ("GRANT pg_read_all_data TO northstar_app",
         "REVOKE pg_read_all_data FROM northstar_app", "memberships"),
        ("ALTER DEFAULT PRIVILEGES FOR ROLE northstar_migrator GRANT SELECT ON TABLES TO PUBLIC",
         "ALTER DEFAULT PRIVILEGES FOR ROLE northstar_migrator REVOKE SELECT ON TABLES FROM PUBLIC",
         "default privileges"),
        ("ALTER DEFAULT PRIVILEGES FOR ROLE northstar_migrator IN SCHEMA northstar "
         "GRANT INSERT ON TABLES TO northstar_verifier",
         "ALTER DEFAULT PRIVILEGES FOR ROLE northstar_migrator IN SCHEMA northstar "
         "REVOKE INSERT ON TABLES FROM northstar_verifier", "default privileges"),
    ]
    with connect("northstar_migrator") as db:
        for change, reverse, message in changes:
            admin(change + ";")
            with pytest.raises(migration_module.MigrationError, match=message):
                migration_module.apply_migrations(db)
            admin(reverse + ";")
            assert db.execute(
                "SELECT to_regclass(%s), to_regclass(%s)", (ORDERS, HISTORY),
            ).fetchone() == (None, None)
        assert migration_module.apply_migrations(db) == [1, 2, 3, 4, 5, 6, 7]
        before = db.execute(f"SELECT * FROM {HISTORY}").fetchall()
        change, reverse, _ = changes[-1]
        admin(change + ";")
        with pytest.raises(migration_module.MigrationError, match="recorded migration state"):
            migration_module.apply_migrations(db)
        admin(reverse + ";")
        assert db.execute(f"SELECT * FROM {HISTORY}").fetchall() == before
        assert migration_module.apply_migrations(db) == []


def test_administrative_refusals(isolated_pg, migration_module):
    connect, _, admin = isolated_pg
    provision = (OPS / "provision.sql").read_text()
    restrict = (OPS / "restrict-connect.sql").read_text()
    close = (OPS / "close-window.sql").read_text()
    admin(provision, "-v", "target_db=postgres", dbname="postgres",
          expected_error="Expected the explicitly selected Northstar database")
    admin(restrict, expected_error="Separate cluster ACL approval must be recorded")
    admin(restrict, "-v", f"target_db={UNRELATED}", "-v", "approve_cluster_acl=yes", dbname=UNRELATED,
          expected_error="Expected the approved Northstar database and disabled roles")
    admin(close, "-v", "role=northstar_app", expected_error="Expected Northstar administrator")
    admin(close, expected_error="A maintenance role must be supplied")
    admin(close, "-v", "role=northstar_migrator", user="northstar_app",
          expected_error="Expected Northstar administrator")
    with connect("northstar_app") as db:
        with pytest.raises(migration_module.MigrationError, match="Expected the Northstar migration login"):
            migration_module.apply_migrations(db)
    with connect("northstar_migrator") as db:
        assert migration_module.apply_migrations(db) == [1, 2, 3, 4, 5, 6, 7]


def test_permissions_and_maintenance_lifecycle(isolated_pg, migration_module):
    from psycopg import OperationalError, errors

    connect, close, admin = isolated_pg
    for role in ROLES:
        with connect(role) as db:
            assert db.execute("SELECT current_user").fetchone() == (role,)
        for unrelated in ("postgres", "template1", UNRELATED):
            with pytest.raises(OperationalError), connect(role, dbname=unrelated):
                pytest.fail("Restricted role connected to an unrelated database")

    assert admin("""
        SELECT count(*) FROM pg_roles
        WHERE rolname IN ('northstar_migrator', 'northstar_verifier')
          AND rolvaliduntil > now() AND rolvaliduntil <= now() + interval '15 minutes';
    """, "-At").strip() == "2"
    with connect("northstar_migrator") as migrator:
        assert migration_module.apply_migrations(migrator) == [1, 2, 3, 4, 5, 6, 7]
        inventory = admin((OPS / "inventory.sql").read_text(), "-At")
        assert f"northstar_app|{UNRELATED}|CONNECT|f" in inventory.splitlines()
        assert "northstar_app|northstar|orders|INSERT|t" in inventory.splitlines()
        assert "northstar_verifier|northstar|orders|INSERT|f" in inventory.splitlines()
        assert "northstar_verifier|northstar_migrations|schema_migrations|SELECT|f" in inventory.splitlines()
        assert "northstar|orders|r|northstar_migrator|" in inventory
        with pytest.raises(errors.InsufficientPrivilege):
            migrator.execute("CREATE ROLE stage2_denied")
        with pytest.raises(errors.InsufficientPrivilege):
            migrator.execute("CREATE DATABASE stage2_denied")
        close("northstar_migrator")
        with pytest.raises(OperationalError):
            migrator.execute("SELECT 1")

    order_id = uuid4()
    with connect("northstar_app") as app:
        with app.transaction():
            app.execute(INSERT_ORDER, (order_id, "online"))
            app.execute(INSERT_ITEM, (order_id, 0, "sku-a", 2, 25))
        assert app.execute(f"SELECT id FROM {ORDERS} WHERE id = %s", (order_id,)).fetchone() == (order_id,)
        assert app.execute(f"SELECT sku FROM {ITEMS} WHERE order_id = %s", (order_id,)).fetchone() == ("sku-a",)

        rejected = uuid4()
        with pytest.raises(errors.CheckViolation), app.transaction():
            app.execute(INSERT_ORDER, (rejected, "retail"))
            app.execute(INSERT_ITEM, (rejected, 0, "sku-b", 0, 25))
        assert app.execute(f"SELECT id FROM {ORDERS} WHERE id = %s", (rejected,)).fetchone() is None

        for statement in [
            f"UPDATE {ORDERS} SET currency = 'GBP'",
            f"DELETE FROM {ITEMS}",
            f"TRUNCATE {ITEMS}",
            f"ALTER TABLE {ORDERS} ADD COLUMN denied integer",
            "CREATE TABLE northstar.denied (id integer)",
            "CREATE TABLE public.denied (id integer)",
            "CREATE SCHEMA denied",
            "CREATE TEMP TABLE denied (id integer)",
            f"SELECT * FROM {HISTORY}",
            "SET ROLE northstar_migrator",
            "CREATE ROLE stage2_denied",
        ]:
            with pytest.raises(errors.InsufficientPrivilege):
                app.execute(statement)

    with connect("northstar_verifier") as verifier:
        assert verifier.execute(f"SELECT id FROM {ORDERS}").fetchone() == (order_id,)
        assert verifier.execute(f"SELECT quantity FROM {ITEMS}").fetchone() == (2,)
        with pytest.raises(errors.InsufficientPrivilege):
            verifier.execute(INSERT_ORDER, (uuid4(), "partner"))
        for statement in [
            f"UPDATE {ITEMS} SET quantity = 1",
            f"DELETE FROM {ORDERS}",
            f"TRUNCATE {ITEMS}",
            f"SELECT * FROM {HISTORY}",
            "SELECT singleton FROM northstar_migrations.import_receipt",
            "SELECT singleton FROM northstar_migrations.verification_target",
            "DELETE FROM northstar_migrations.import_receipt",
            "CREATE TABLE northstar.denied (id integer)",
            "CREATE TEMP TABLE denied (id integer)",
            "SET ROLE northstar_admin",
        ]:
            with pytest.raises(errors.InsufficientPrivilege):
                verifier.execute(statement)
        close("northstar_verifier")
        with pytest.raises(OperationalError):
            verifier.execute("SELECT 1")

    for role in MAINTENANCE_ROLES:
        state = admin(
            "SELECT rolcanlogin, rolpassword IS NULL, rolvaliduntil < now() FROM pg_catalog.pg_authid "
            "WHERE rolname = :'role';",
            "-At", "-v", f"role={role}",
        )
        assert state.strip() == "f|t|t", f"{role} must have NOLOGIN and a cleared, expired password"
        with pytest.raises(OperationalError), connect(role):
            pytest.fail("Closed maintenance role accepted a new connection")
