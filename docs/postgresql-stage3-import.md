# PostgreSQL Stage 3 import

The importer is an explicit operator command. It never runs during application
startup. Rehearse against synthetic databases before requesting approval for an
actual import. Keep the SQLite application writers stopped throughout an approved
offline import, retain the verified backup, and keep PostgreSQL application
login disabled. Follow the
[Stage 2 runbook](postgresql-stage2-runbook.md) for target selection, migration
identity windows and backup protection. Apply all packaged PostgreSQL migrations,
including version 4, before running the importer.

## Preflight and import

Run from the repository root in the locked environment. Set
`NS_APPROVED_SQLITE_SOURCE` to the authorised, consistent SQLite source. Use a
verified, self-contained image on read-only storage if filesystem immutability
is required. SQLite opens the database with `mode=ro` and takes a read
transaction. Do not copy a WAL-mode main file by itself or discard a journal or
WAL file to make preflight succeed.

```sh
.venv/bin/python -m northstar_orders.postgresql.import_orders \
  --source "${NS_APPROVED_SQLITE_SOURCE:?}" --preflight-only
```

Preflight checks the version 1 schema, canonical UUIDs, valid timezone-bearing
timestamps with at most six fractional digits, and whether conversion to
PostgreSQL timestamps would preserve order listing order. It also checks
embedded NUL, item positions, order/item relationships, application field
bounds and totals. It aborts on incompatible data. It reports a digest of the
logical SQLite snapshot and order and item counts without printing business
values. The importer holds the validated snapshot in memory.

### Canonical source digest

The digest is SHA-256 of an ASCII logical row stream, independent of SQLite
file pages, WAL layout and insertion order. The stream begins with
`northstar-sqlite-v1\norders\n`. Order rows are sorted by canonical UUID
text and emitted as JSON arrays in this field order:
`id, tenant_id, customer_reference, currency, total_minor, created_at, sales_channel`.
Next comes the line `order_items\n`. Item rows are sorted by order ID and
numeric line position and emitted as arrays in this field order:
`order_id, line_position, sku, quantity, unit_price_minor`. Each array uses
compact Python JSON (`ensure_ascii=True, separators=(",", ":")`) and is
followed by one LF. The stream retains the original SQLite timestamp strings
and text values. The verifier independently reproduces these bytes.

Run standalone preflight and review its output as a separate approval step.
Record the approved digest, expected counts, target ID and a planned import
UUID in protected evidence. Do not calculate the expected digest from the
source in the command that imports or verifies it. Standalone preflight can
report an empty source. Import rejects it by default. Use `--allow-empty`
only when an empty import was explicitly approved.

### Approve the destination and import

Migration 0003 assigns a random target UUID to each database where the migration
is applied. Before approving a retained target, an administrator should compare
the intended Docker instance and published loopback port against the operator
inventory and record the following from that confirmed connection:

```sh
ns_admin -c 'SELECT system_identifier FROM pg_control_system();'
ns_admin -c 'SELECT host(inet_server_addr()), inet_server_port(), current_database(), target_id
  FROM northstar_migrations.verification_target;'
```

The administrator-only system identifier helps identify the provisioned
cluster without expanding verifier privileges. The target UUID binds the
commands to the approved database marker. A copy or restore can preserve
either marker and a privileged owner can change database metadata. Addresses,
ports and database names are also reusable. These checks do not establish
global identity or authorise a clone, restore or remote endpoint. The
operator must approve the retained instance, its volume and endpoint
separately before migration. A remote connection would require an approved
TLS and endpoint-identity policy.

After approval, open the migrator window and run the following command. The
password is entered at a hidden prompt. Use the recorded digest, target UUID
and planned import UUID, and retain the output as protected evidence.

```sh
env -i PATH="$PATH" .venv/bin/python -m northstar_orders.postgresql.import_orders \
  --source "${NS_APPROVED_SQLITE_SOURCE:?}" \
  --expect-source-sha256 "${NS_APPROVED_SOURCE_SHA256:?}" \
  --expect-target-id "${NS_APPROVED_TARGET_ID:?}" --import-id "${NS_PLANNED_IMPORT_ID:?}" \
  --host "${NS_PG_HOST:?}" --port "${NS_PG_PORT:?}" --dbname "${NS_PG_DATABASE:?}"
```

The command repeats source preflight and compares the approved digest before
prompting or connecting. It then requires the approved target marker, the
selected UTF-8 database, the migration login, all known schema migrations and an empty
destination with no prior receipt. It inserts business rows and a singleton
receipt in one transaction and prints the receipt ID after commit. The receipt
records the import ID, logical source digest, source schema version, row counts,
and recorded import time. A repeat invocation refuses a committed import even
when the same source is supplied.

## Resolve an uncertain import result

If the process was interrupted, the connection dropped, or the committed
receipt ID was never printed, **inspect durable state before any retry**.
Keep writers stopped.
Use the Stage 2 runbook's `ns_admin` helper against the confirmed target. This
read-only check waits on the same advisory lock as the importer so it cannot
mistake an in-flight import for an empty destination.

```sh
ns_admin <<'SQL'
BEGIN ISOLATION LEVEL READ COMMITTED READ ONLY;
SET LOCAL lock_timeout = '10s';
SET LOCAL statement_timeout = '15s';
SELECT pg_advisory_xact_lock(5642819380062671937);
SELECT host(inet_server_addr()), inet_server_port(), current_database(), target_id
  FROM ONLY northstar_migrations.verification_target;
SELECT import_id, source_schema_version, source_sha256, order_count, item_count,
       imported_at FROM northstar_migrations.import_receipt;
SELECT (SELECT count(*) FROM northstar.orders) AS orders,
       (SELECT count(*) FROM northstar.order_items) AS items;
COMMIT;
SQL
```

- On the approved target, a receipt matching the planned import ID, approved
  digest, source version and expected counts, with matching table counts,
  indicates the transaction committed. Preserve the receipt and database for
  independent reconciliation.
- If there is no receipt and both tables are empty, no import is visible.
  Investigate the failure and obtain operator approval before retrying.
- If inspection times out or the state differs from either case, stop and
  investigate. Preserve the source, destination, and evidence. Do not delete a
  receipt, truncate tables, or restore over the destination to make a retry
  succeed.

Close the migrator window after every attempt using the Stage 2 procedure.
This inspection establishes transaction outcome. Independent reconciliation and
cutover require their own stages and approvals.

## Isolated verification

Use the local Docker endpoint and image preparation in the
[Stage 2 rehearsal](postgresql-stage2-runbook.md#isolated-rehearsal). On macOS,
set `NORTHSTAR_TEST_DOCKER_HOST="unix://$HOME/.docker/run/docker.sock"` for the
test process if needed. Run both suites against the fixture-owned containers.

```sh
NORTHSTAR_STAGE2_DOCKER_TESTS=1 uv run --no-sync pytest -q \
  tests/integration/test_postgresql_stage2.py tests/integration/test_postgresql_import.py
```
