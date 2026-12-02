# PostgreSQL Stage 2 operator runbook

Stage 2 provisions database identities and applies schema migrations. Run the
isolated rehearsal after separate runtime authorisation. Use the operator
procedure on the retained foundation only after that target has been explicitly
approved for provisioning and schema changes. Stage 2 does not import orders
or switch the API away from SQLite.

## Isolated rehearsal

Run from the repository root with Python 3.13, uv and a local Docker Engine.
The fixture defaults to `unix:///var/run/docker.sock` on Linux. Set
`NORTHSTAR_TEST_DOCKER_HOST` when the engine uses a different socket. The value
must be a `unix:///absolute/path` endpoint pointing to an existing Unix socket.
The fixture rejects TCP and SSH endpoints and ignores Docker context and
`DOCKER_HOST` settings. The test fixture uses a new container
and temporary database storage for each test, generates its own credentials,
and connects only to the container's Docker-assigned IPv4 loopback port. Keep
the opt-in flag local to the test command.

### Linux with the default socket

```sh
uv sync --locked --group dev
docker --host unix:///var/run/docker.sock pull postgres:17.12-bookworm
env -u NORTHSTAR_TEST_DOCKER_HOST NORTHSTAR_STAGE2_DOCKER_TESTS=1 \
  uv run --no-sync pytest -q tests/integration/test_postgresql_stage2.py
```

### macOS with Docker Desktop's per-user socket

```sh
uv sync --locked --group dev
docker --host "unix://$HOME/.docker/run/docker.sock" pull postgres:17.12-bookworm
NORTHSTAR_TEST_DOCKER_HOST="unix://$HOME/.docker/run/docker.sock" \
  NORTHSTAR_STAGE2_DOCKER_TESTS=1 \
  uv run --no-sync pytest -q tests/integration/test_postgresql_stage2.py
```

The fixture uses no Compose project, retained volume, or developer database
credentials. Test sessions use a 15-second statement timeout and a 5-second
lock timeout. The migration runner sets its own 60-second statement and
10-second lock limits inside the transaction, allowing concurrent runners
time to serialize on the advisory lock.

Teardown checks the fixture ownership label, removes the container by its full
ID, and verifies that the ID is absent. A cleanup error appears separately
from any setup or test failure. A normal pytest run skips the container-backed
cases. Record the isolated results before approving use against a retained
target.

For an orphan after interruption, use the same approved local Docker endpoint
and the name from the failing run. Query only the ID, name, status, and fixture
label. An unrestricted Docker inspection can display the fixture password.

```sh
docker --host "${NORTHSTAR_TEST_DOCKER_HOST-unix:///var/run/docker.sock}" ps --all --no-trunc \
  --filter 'label=northstar.stage2.fixture' \
  --format '{{.ID}} {{.Names}} {{.Status}} {{.Label "northstar.stage2.fixture"}}'
```

Match the exact name and its random suffix to the reported run and confirm the
fixture label matches that suffix. Coordinate with any operator still running
tests. After approval for that orphan, remove only its full ID and confirm it
is absent with `docker ps --all --filter "id=$container_id"` on the same
endpoint. If ownership cannot be established, stop the investigation before
removing anything.

## Rehearse a protected backup

From the repository root, use Python 3.13, put PostgreSQL 19.0 `pg_restore`
on `PATH`, and make the `postgres:17.12-bookworm` image available locally.
Use the local Docker socket configuration above. Substitute the exact approved
backup directory name in this command.

```sh
python3 ops/postgresql/rehearse_restore.py "$HOME/.northstar/backups/EXACT_BACKUP_DIRECTORY"
```

The command stages and checks the four artifacts in a private temporary
directory. The manifest must name the four artifacts by basename, optionally
prefixed with `./`. The 19.0 client reads the custom archive and renders SQL offline.
PostgreSQL 17.12 replays that SQL over a Unix socket inside a network-isolated
container. Replay stops on the first error, including incompatible SQL. The
archive and its checksums stay intact. The fresh cluster supplies its built-in
roles, tablespaces and template databases. Its bootstrap role uses the source
name so built-in ownership matches. Replay skips that one duplicate role
creation, applies the archived role attributes and grants, and clears the
generated bootstrap password.

A pass confirms the captured Northstar inventory, including ownership and
effective privileges, and compares table rows and sequence state with the
archive. Row comparisons are against the archive because the inventory contains
no independent source data baseline. The rehearsal covers one logical database
and the captured globals. It cannot establish recovery of other database
contents, real role credentials, server configuration, WAL or point-in-time
recovery, application cutover, or recovery time at production scale. It expects
the Stage 2 inventory format and COPY-based table data and rejects large objects
and materialized-view data. Uncaptured changes to built-in databases can cause
an inventory mismatch and require separate recovery work.

A success line appears only after cleanup. If cleanup fails, use the orphan
procedure above with the reported container name and the
`northstar.stage2.restore` ownership label.

## Select and verify the operator target

The [foundation runbook](docker.md#local-postgresql-foundation) covers the existing
PostgreSQL 17 bootstrap. Its initialisation creates `northstar_admin` as the
cluster bootstrap superuser and owner of the `northstar` database. Reuse the
existing administrator and volume for a separately approved retained-target
operation.

Set `NS_PG_HOST`, `NS_PG_PORT`, and `NS_PG_DATABASE` from the approved target.
Use the IPv4 loopback host and the actual published port. For the retained
foundation these values are `127.0.0.1`, `5432`, and `northstar`. In the
commands below, enter passwords only at prompts. Keep them in the approved
credential store and keep shell tracing disabled.

```sh
ns_admin() {
  env -i PATH="$PATH" PGPASSFILE=/dev/null PGREQUIREAUTH=scram-sha-256 \
    psql -X -W -v ON_ERROR_STOP=1 \
      -h "${NS_PG_HOST:?}" -p "${NS_PG_PORT:?}" -d "${NS_PG_DATABASE:?}" -U northstar_admin "$@"
}
ns_admin -c 'SELECT current_database(), session_user, inet_server_port(), version();'
ns_admin -c "SELECT rolname FROM pg_roles WHERE rolname IN
  ('northstar_migrator', 'northstar_app', 'northstar_verifier');"
ns_admin -c "SELECT nspname FROM pg_namespace WHERE nspname IN ('northstar', 'northstar_migrations');"
```

Confirm the endpoint against the approved target. For first provisioning both
inventory queries should return zero rows. The roles are cluster-wide, while
the schema and database grants are local to the selected database. If you find
any unexpected role or schema, stop and investigate ownership and prior
provisioning before applying changes.

### Rotate the retained administrator credential

Confirm the retained database identity and keep the HTTPS worker on its
restricted application credential. In an authorised administrator session,
set `password_encryption` to `scram-sha-256` and use
`\password northstar_admin` with hidden input. Update the owner-only, ignored
`.env.postgres` with the replacement through the approved credential workflow.
Verify the replacement over a fresh IPv4 loopback TCP connection using the
helper above. When rotating after exposure, verify the previous password is
rejected and check for other administrator client sessions.

Compose supplies `POSTGRES_PASSWORD` at bootstrap. Editing the file alone
does not rotate a role on an existing volume. An already running container
still carries its original bootstrap environment, so avoid unrestricted
inspection output. The live password change takes effect without restarting
PostgreSQL or recreating the container. Confirm application health, retained
data and receipt, and restricted role state after rotation.

## Provision once and apply the schema

### Capture evidence and a recovery point

Before any ACL or schema changes, record the approved endpoint, server version,
backup path and the database owners affected by the proposed changes. Use an
approved protected directory outside the checkout. The following commands
create a private subdirectory and produce the pre-change evidence. Use matching
PostgreSQL client tools and enter passwords at prompts.

```sh
umask 077
NS_BACKUP=$(mktemp -d "${NS_APPROVED_BACKUP_PARENT:?}/northstar-stage2.XXXXXXXX") || exit 1
ns_admin -f ops/postgresql/inventory.sql > "$NS_BACKUP/before-inventory.txt" || exit 1
env -i PATH="$PATH" PGPASSFILE=/dev/null PGREQUIREAUTH=scram-sha-256 \
  pg_dumpall -W --globals-only --no-role-passwords \
    -h "${NS_PG_HOST:?}" -p "${NS_PG_PORT:?}" -l "${NS_PG_DATABASE:?}" -U northstar_admin \
    -f "$NS_BACKUP/globals-no-passwords.sql" || exit 1
env -i PATH="$PATH" PGPASSFILE=/dev/null PGREQUIREAUTH=scram-sha-256 \
  pg_dump -W --format=custom \
    -h "${NS_PG_HOST:?}" -p "${NS_PG_PORT:?}" -d "${NS_PG_DATABASE:?}" -U northstar_admin \
    -f "$NS_BACKUP/target.dump" || exit 1
pg_restore --list "$NS_BACKUP/target.dump" > "$NS_BACKUP/target-archive-list.txt" || exit 1
```

Protect all artifacts under the backup policy. The inventory preserves database
ACLs and owners cluster-wide, including whether each raw ACL was the built-in
default. The target dump also preserves object ownership and ACLs. Review the
archive listing and arrange an approved isolated restore rehearsal before
proceeding on the retained target. A readable listing alone does not establish
recoverability. Keep credential recovery in the credential store.

### Provision and restrict access

Run provisioning as the administrator. It creates the three restricted roles
with login disabled, removes the database and public-schema grants to
`PUBLIC`, and creates both schemas under the migration role.

```sh
ns_admin -v target_db="${NS_PG_DATABASE:?}" -f ops/postgresql/provision.sql
```

**Separate cluster-wide approval is required** before running the next script
on the retained cluster. PostgreSQL grants database `CONNECT` to `PUBLIC` by
default and has no per-role deny to override that grant. This script revokes
`CONNECT` from `PUBLIC` and from the three restricted identities on every
other database, including templates and `postgres`. Other explicit grants
and owners are preserved. Review the inventory with affected database owners
and arrange any separately approved named grants for legitimate clients that
currently rely on `PUBLIC`. The script requires all three Northstar roles to
have login disabled and no active sessions.

```sh
ns_admin -v target_db="${NS_PG_DATABASE:?}" -v approve_cluster_acl=yes \
  -f ops/postgresql/restrict-connect.sql
ns_admin -f ops/postgresql/inventory.sql > "$NS_BACKUP/provisioned-inventory.txt"
```

New databases receive their own default ACLs. Keep database creation under
the same cluster access policy and quiesce restricted logins until new
database ACLs are reviewed. A migration runner checks effective database
access at execution time. Schedule an inventory check after any database,
role membership or ACL change even when migrations are idle.

### Review effective access and apply the migration

The inventory should show unprivileged restricted roles with no memberships,
the administrator as database owner and the migrator as owner of both
Northstar schemas and their objects. All three restricted roles should show
`CONNECT` only on the Northstar database, with no database `CREATE`,
`TEMPORARY`, or `CONNECT` grant option. Only the migrator should have
`CREATE` on the Northstar schemas. From migration 0003, the verifier also
has migration-schema `USAGE` and column-level `SELECT` on the target marker
and receipt metadata. The migration ledger remains private to the migrator
and authorised administrators. Check both table ACLs and the column ACL
section of the inventory.
The app and verifier should have `USAGE` on the business schema, no access to
`public`, and no table permissions or grant options beyond the app's
`SELECT` and `INSERT` and the verifier's `SELECT` after the first migration.
Investigate deviations before opening a login window.

Open a migration window interactively in `ns_admin`. Use a fresh password
for the migrator and give it only to the authorised migration operator.
Set password expiry before enabling login.

```sql
\set ON_ERROR_STOP on
SET password_encryption = 'scram-sha-256';
\password northstar_migrator
SELECT format('ALTER ROLE northstar_migrator LOGIN VALID UNTIL %L',
              clock_timestamp() + interval '15 minutes') \gexec
\q
```

Run the migration module from the repository root using the authorised,
locked environment prepared during rehearsal. The module prompts for the
migration password. An empty applied-version list means the schema and its
recorded migrations matched and there was no pending work.
The runner, importer and verifier require SCRAM-SHA-256 over an explicit
numeric loopback address. Remote database access would require a separately
approved TLS and endpoint-identity policy.

```sh
env -i PATH="$PATH" PGREQUIREAUTH=scram-sha-256 .venv/bin/python \
  -m northstar_orders.postgresql.migrate \
  --host "${NS_PG_HOST:?}" --port "${NS_PG_PORT:?}" --dbname "${NS_PG_DATABASE:?}"
```

Close the migration window after success, failure, or interruption. The script
sets `NOLOGIN`, clears the password, terminates sessions for that identity,
and fails if any are still visible. Treat a failed close as an open
maintenance incident until an administrator confirms the role and session state.

```sh
ns_admin -v role=northstar_migrator -f ops/postgresql/close-window.sql
ns_admin -c 'SELECT version, filename, checksum, applied_at
  FROM northstar_migrations.schema_migrations ORDER BY version;'
ns_admin -f ops/postgresql/inventory.sql > "$NS_BACKUP/after-migration-inventory.txt"
```

## Open and close verification access

For an approved read-only verification window, repeat the migration-window
password and 15-minute expiry procedure as administrator with
`northstar_verifier` as the role in both commands.
Use a fresh verifier password and connect separately as that identity. It can
read both order tables, and the administrator retains access to the migration
ledger. Close the window on every exit path.

```sh
ns_admin -v role=northstar_verifier -f ops/postgresql/close-window.sql
ns_admin -c "SELECT rolname, rolcanlogin, rolpassword IS NULL AS password_cleared
  FROM pg_authid WHERE rolname IN ('northstar_migrator', 'northstar_verifier');"
```

Both rows should show login disabled and password cleared when both windows
are closed. Expiry limits new password authentication. Always close the role
window explicitly to terminate existing sessions. Keep `northstar_app`
disabled until separately approved for use.
For that later activation, the administrator sets its own SCRAM password
with `\password northstar_app` and then issues `ALTER ROLE northstar_app LOGIN;`.
Only this restricted application credential belongs in the future API runtime.
Migration 0004 gives the app read-only access to the runtime marker and schema
revision through the business-schema view. See the
[application runbook](postgresql-stage5-application.md) before activating the API.

## Handle a failed or interrupted migration

A failed batch rolls back its pending DDL and ledger entries together. If the
client loses the connection around commit, inspect the ledger and target before
retrying with the same migration files. The runner checks the applied file
checksums and the recorded catalog state before writing anything. For schema
drift, unexpected objects, or a checksum mismatch, stop and review the release
and database state. Keep applied files immutable. Any corrective DDL requires
review and a new versioned migration. The catalog fingerprint uses rendered
PostgreSQL definitions and catalog identifiers. PostgreSQL upgrades can
change those inputs even if the schema is logically equivalent. Rehearse
against the exact target server version and review any post-upgrade mismatch
before running migrations. Automatic re-baselining is outside Stage 2.

If provisioning or the cluster ACL transaction fails, confirm rollback by
comparing a fresh inventory with the pre-change evidence. The two scripts
commit separately. If either change committed and needs reversal, close
maintenance windows and keep the app login disabled. Compare pre-change and
current inventories, identify the exact ACL differences and owners, and have
the relevant database owners approve an inverse transaction. Restore only
grants, grant options and ownership recorded in the pre-change evidence.
For example, restore `PUBLIC CONNECT` only for databases where the baseline
shows it existed. Retain unrelated grants. Capture another inventory and
verify the resulting **effective** access before restoring service.

If schema migrations committed, preserve their ledger and prefer a reviewed
forward correction. Validate any proposed restore using the protected archive
on a disposable target first. Do not replay the globals dump over the retained
cluster, drop schemas or roles, restore over the retained database, or remove
or reinitialise the volume without explicit recovery approval.

Stage 2 uses PostgreSQL `text` with deterministic equality. The approved later
API change rejects embedded NUL with HTTP 422. The later migration preflight
must reject incompatible historical records, including embedded NUL, without
transforming them. See the [architecture review decisions](specs/postgresql-migration.md#architecture-review-decisions--1-december-2026).
