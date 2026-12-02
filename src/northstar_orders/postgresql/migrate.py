"""Apply checked-in PostgreSQL migrations as the migration login."""

import argparse
from contextlib import contextmanager
from hashlib import sha256
from getpass import GetPassWarning, getpass
from pathlib import Path
import re
import warnings

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus

MIGRATIONS = Path(__file__).with_name("migrations")
LOCK_KEY = 0x4E4F525448535441

ACCESS_OK = """
WITH restricted AS (
    SELECT * FROM pg_roles
    WHERE rolname IN ('northstar_migrator', 'northstar_app', 'northstar_verifier')
), target AS (
    SELECT * FROM pg_database WHERE datname = current_database()
), namespaces AS (
    SELECT * FROM pg_namespace WHERE nspname IN ('northstar', 'northstar_migrations')
), actual AS (
    SELECT datname::text AS object, a.* FROM target
    CROSS JOIN LATERAL aclexplode(coalesce(datacl, acldefault('d', datdba))) a
    UNION ALL
    SELECT nspname::text, a.* FROM namespaces
    CROSS JOIN LATERAL aclexplode(coalesce(nspacl, acldefault('n', nspowner))) a
), expected AS (
    SELECT datname::text AS object, datdba, datdba, p, false FROM target
    CROSS JOIN unnest(ARRAY['CONNECT', 'CREATE', 'TEMPORARY']) p
    UNION ALL
    SELECT datname::text, datdba, r.oid, 'CONNECT', false FROM target CROSS JOIN restricted r
    UNION ALL
    SELECT nspname::text, nspowner, nspowner, p, false FROM namespaces
    CROSS JOIN unnest(ARRAY['CREATE', 'USAGE']) p
    UNION ALL
    SELECT nspname::text, nspowner, r.oid, 'USAGE', false FROM namespaces CROSS JOIN restricted r
    WHERE (nspname = 'northstar' AND rolname IN ('northstar_app', 'northstar_verifier'))
       OR (nspname = 'northstar_migrations' AND rolname = 'northstar_verifier'
           AND to_regclass('northstar_migrations.verification_target') IS NOT NULL)
)
SELECT (SELECT count(*) FROM namespaces) = 2
  AND (SELECT count(*) FROM restricted) = 3
  AND (SELECT pg_get_userbyid(datdba) FROM target) = 'northstar_admin'
  AND NOT EXISTS (SELECT FROM namespaces WHERE pg_get_userbyid(nspowner) <> 'northstar_migrator')
  AND NOT EXISTS (
      SELECT FROM restricted WHERE rolsuper OR rolcreatedb OR rolcreaterole
         OR rolreplication OR rolbypassrls OR rolinherit
  )
  AND NOT EXISTS (
      SELECT FROM pg_auth_members JOIN restricted ON restricted.oid IN (roleid, member)
  )
  AND NOT EXISTS (
      SELECT FROM restricted r CROSS JOIN pg_database d
      WHERE (has_database_privilege(r.oid, d.oid, 'CONNECT') <> (d.datname = current_database()))
         OR (d.datname = current_database()
             AND (has_database_privilege(r.oid, d.oid, 'CREATE, TEMPORARY')
                  OR has_schema_privilege(r.oid, 'public', 'USAGE, CREATE')))
  )
  AND NOT EXISTS (SELECT * FROM actual EXCEPT SELECT * FROM expected)
  AND NOT EXISTS (SELECT * FROM expected EXCEPT SELECT * FROM actual)
"""

DEFAULT_ACLS = """
SELECT defaclnamespace, defaclobjtype, defaclacl
FROM pg_default_acl
WHERE defaclrole = 'northstar_migrator'::regrole
  AND (defaclnamespace = 0 OR defaclnamespace IN (
      SELECT oid FROM pg_namespace WHERE nspname IN ('northstar', 'northstar_migrations')
  ))
"""

# Catalog definitions are rendered with a fixed search path. Record structural
# state and access controls without incorporating table contents or statistics.
CATALOG = """
WITH namespaces AS (
    SELECT oid, nspname FROM pg_namespace WHERE nspname IN ('northstar', 'northstar_migrations')
), relations AS (
    SELECT c.* FROM pg_class c JOIN namespaces n ON c.relnamespace = n.oid
), entries AS (
    SELECT jsonb_build_array('schema', nspname, pg_get_userbyid(nspowner), nspacl) AS entry
    FROM pg_namespace JOIN namespaces USING (oid, nspname)
    UNION ALL
    SELECT jsonb_build_array('relation', oid::regclass::text, relkind, pg_get_userbyid(relowner),
                             relacl, relrowsecurity, relforcerowsecurity, relpersistence)
    FROM relations
    UNION ALL
    SELECT jsonb_build_array('column', attrelid::regclass::text, attnum, attname,
        format_type(atttypid, atttypmod), attnotnull, attcollation, attidentity,
        attgenerated, attacl, pg_get_expr(adbin, adrelid))
    FROM pg_attribute JOIN relations ON attrelid = relations.oid
    LEFT JOIN pg_attrdef ON adrelid = attrelid AND adnum = attnum
    WHERE attnum > 0 AND NOT attisdropped
    UNION ALL
    SELECT jsonb_build_array('constraint', conrelid::regclass::text, conname,
                             pg_get_constraintdef(c.oid), convalidated)
    FROM pg_constraint c JOIN namespaces n ON connamespace = n.oid
    UNION ALL
    SELECT jsonb_build_array('index', pg_get_indexdef(indexrelid), indisvalid, indisready)
    FROM pg_index JOIN relations ON indexrelid = relations.oid
    UNION ALL
    SELECT jsonb_build_array('trigger', tgrelid::regclass::text, pg_get_triggerdef(t.oid), tgenabled)
    FROM pg_trigger t JOIN relations ON tgrelid = relations.oid
    WHERE NOT tgisinternal
    UNION ALL
    SELECT jsonb_build_array('policy', polrelid::regclass::text, polname, polcmd,
                             polpermissive, polroles, pg_get_expr(polqual, polrelid),
                             pg_get_expr(polwithcheck, polrelid))
    FROM pg_policy JOIN relations ON polrelid = relations.oid
    UNION ALL
    SELECT jsonb_build_array('rewrite rule', pg_get_ruledef(r.oid), ev_enabled)
    FROM pg_rewrite r JOIN relations ON ev_class = relations.oid
    UNION ALL
    SELECT jsonb_build_array('schema object', pg_describe_object(classid, objid, objsubid))
    FROM pg_depend JOIN namespaces ON refobjid = namespaces.oid
    WHERE refclassid = 'pg_namespace'::regclass AND classid <> 'pg_default_acl'::regclass
    UNION ALL
    SELECT jsonb_build_array('default ACL', defaclnamespace, defaclobjtype, defaclacl)
    FROM ({default_acls}) defaults
)
SELECT coalesce(jsonb_agg(entry ORDER BY entry::text COLLATE "C"), '[]'::jsonb)::text,
       count(*) FILTER (WHERE entry ->> 0 NOT IN ('schema', 'default ACL')),
       count(*) FILTER (WHERE entry ->> 0 = 'default ACL')
FROM entries
""".format(default_acls=DEFAULT_ACLS)


class MigrationError(RuntimeError):
    """Migration input or destination failed a precondition."""


def _read_migrations(directory: Path) -> list[tuple[int, str, str, str]]:
    migrations = []
    for version, path in enumerate(sorted(directory.glob("*.sql")), start=1):
        match = re.fullmatch(r"(\d{4})_[a-z][a-z0-9_]*\.sql", path.name)
        if not match or int(match[1]) != version:
            raise MigrationError(f"Expected one migration numbered {version:04d}")
        content = path.read_bytes()
        migrations.append((version, path.name, sha256(content).hexdigest(), content.decode("utf-8")))
    if not migrations:
        raise MigrationError("No packaged SQL migrations found")
    return migrations


def _catalog_state(connection: psycopg.Connection) -> tuple[str, int, int]:
    catalog, object_count, default_count = connection.execute(CATALOG).fetchone()
    return sha256(catalog.encode("utf-8")).hexdigest(), object_count, default_count


@contextmanager
def locked_migration_transaction(connection: psycopg.Connection):
    """Open one transaction under the migration identity and advisory lock."""
    if not connection.autocommit or connection.info.transaction_status != TransactionStatus.IDLE:
        raise MigrationError("Expected an idle autocommit connection")

    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ WRITE")
        connection.execute("SET LOCAL search_path = pg_catalog")
        connection.execute("SET LOCAL lock_timeout = '10s'")
        connection.execute("SET LOCAL statement_timeout = '60s'")
        if not connection.execute(
            "SELECT session_user = 'northstar_migrator' AND current_user = session_user"
        ).fetchone()[0]:
            raise MigrationError("Expected the Northstar migration login")

        # Take the lock in a separate statement so history reads get a fresh snapshot.
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        yield


def _verified_history(connection, migrations):
    if not connection.execute(ACCESS_OK).fetchone()[0]:
        raise MigrationError("Unexpected Northstar ownership, role attributes, memberships or grants")
    catalog_checksum, object_count, default_count = _catalog_state(connection)
    if object_count == 0:
        if default_count:
            raise MigrationError("Unexpected migrator default privileges")
        return []
    if connection.execute(
        "SELECT to_regclass('northstar_migrations.schema_migrations')"
    ).fetchone()[0] is None:
        raise MigrationError("Unexpected schema objects without migration history")

    history = connection.execute("""
        SELECT version, filename, checksum, catalog_checksum
        FROM northstar_migrations.schema_migrations ORDER BY version
    """).fetchall()
    if not history or history[-1][3] != catalog_checksum:
        raise MigrationError("Destination schema does not match recorded migration state")
    if [row[:3] for row in history] != [migration[:3] for migration in migrations[:len(history)]]:
        raise MigrationError("Applied migration versions, filenames or checksums differ")
    return history


def require_current_schema(connection: psycopg.Connection) -> None:
    """Verify the complete packaged schema inside a locked migration transaction."""
    migrations = _read_migrations(MIGRATIONS)
    if len(_verified_history(connection, migrations)) != len(migrations):
        raise MigrationError("Destination requires all packaged PostgreSQL migrations")


def apply_migrations(connection: psycopg.Connection, directory: Path = MIGRATIONS) -> list[int]:
    """Apply all pending files atomically on an idle, dedicated connection."""
    migrations = _read_migrations(directory)
    applied = []
    with locked_migration_transaction(connection):
        history = _verified_history(connection, migrations)
        if not history:
            connection.execute("""
                CREATE TABLE northstar_migrations.schema_migrations (
                    version integer PRIMARY KEY CHECK (version > 0),
                    filename text NOT NULL UNIQUE,
                    checksum text NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'),
                    catalog_checksum text NOT NULL CHECK (catalog_checksum ~ '^[0-9a-f]{64}$'),
                    applied_at timestamptz NOT NULL DEFAULT clock_timestamp()
                )
            """)

        for version, filename, checksum, migration_sql in migrations[len(history):]:
            # SPI executes the entire SQL file and rejects transaction control.
            # Quote both layers so PostgreSQL, not a text splitter, parses the file.
            body = sql.SQL("BEGIN EXECUTE {}; END;").format(sql.Literal(migration_sql))
            connection.execute(
                sql.SQL("DO {} LANGUAGE plpgsql").format(sql.Literal(body.as_string(connection)))
            )
            catalog_checksum, _, default_count = _catalog_state(connection)
            if default_count or not connection.execute(ACCESS_OK).fetchone()[0]:
                raise MigrationError("Migration changed protected access settings")
            connection.execute("""
                INSERT INTO northstar_migrations.schema_migrations
                    (version, filename, checksum, catalog_checksum)
                VALUES (%s, %s, %s, %s)
            """, (version, filename, checksum, catalog_checksum))
            applied.append(version)
    return applied


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--dbname", required=True)
    options = parser.parse_args()
    if options.host not in ("127.0.0.1", "::1") or not 1 <= options.port <= 65535:
        parser.error("Expected a numeric loopback --host and a valid --port")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            password = getpass("Migration password: ")
        with psycopg.connect(
            **vars(options), hostaddr=options.host, user="northstar_migrator", password=password,
            autocommit=True, connect_timeout=5, passfile="/dev/null", require_auth="scram-sha-256",
        ) as connection:
            versions = apply_migrations(connection)
    except MigrationError as error:
        parser.exit(1, f"Migration refused: {error}\n")
    except (GetPassWarning, EOFError, KeyboardInterrupt):
        parser.exit(1, "Migration cancelled or a hidden password prompt is unavailable.\n")
    except psycopg.Error as error:
        state = error.sqlstate if re.fullmatch(r"[0-9A-Z]{5}", error.sqlstate or "") else "unavailable"
        parser.exit(1, f"Migration failed (SQLSTATE {state}).\n")
    except (OSError, UnicodeError):
        parser.exit(1, "Migration failed while reading SQL files.\n")
    print(f"Applied versions: {', '.join(map(str, versions)) if versions else 'none'}")


if __name__ == "__main__":
    main()
