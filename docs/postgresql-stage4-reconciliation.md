# PostgreSQL Stage 4 reconciliation

Run the verifier only on an approved pair of databases. Keep source and
destination writers stopped so the two independent snapshots represent the same
offline migration window. Use the same authorised SQLite source as the import
and confirm the PostgreSQL endpoint against the operator record. Follow the
[Stage 2 runbook](postgresql-stage2-runbook.md#open-and-close-verification-access)
to open a bounded `northstar_verifier` login window. The verifier reads the
business tables and the approved receipt and target-marker columns. It has no
read grant on the migration ledger. Apply migration 0003 before reconciliation
without altering existing migration files or ledger entries.

Supply the approved logical source digest and target UUID from the
[Stage 3 operator record](postgresql-stage3-import.md#approve-the-destination-and-import),
and the planned import UUID confirmed by the committed import output or
durable-state inspection. Do not derive expected inputs from the verification
connection or source being checked. The verifier computes the
[canonical digest](postgresql-stage3-import.md#canonical-source-digest)
independently and checks it before prompting or connecting.

From the repository root, using the locked environment:

```sh
env -i PATH="$PATH" .venv/bin/python -m northstar_orders.postgresql.reconcile \
  --source "${NS_APPROVED_SQLITE_SOURCE:?}" \
  --expect-source-sha256 "${NS_APPROVED_SOURCE_SHA256:?}" \
  --expect-target-id "${NS_APPROVED_TARGET_ID:?}" --expect-import-id "${NS_PLANNED_IMPORT_ID:?}" \
  --host "${NS_PG_HOST:?}" --port "${NS_PG_PORT:?}" --dbname "${NS_PG_DATABASE:?}"
```

Enter the verifier password at the hidden prompt. SQLite opens with
`mode=ro` and uses one read transaction. Use a consistent SQLite image on
read-only storage if filesystem immutability is required. PostgreSQL uses
a read-only repeatable-read transaction with bounded waits and checks its
session and database identity. It validates the expected target and receipt
IDs, source schema version, digest, counts and receipt timestamp. It fails if
row-level security would filter the comparison, if the expected table types
differ, or if those tables participate in inheritance. It never repairs records.

Before and after extraction, the verifier requires `northstar_app` to have
`NOLOGIN` and no visible sessions across the cluster, using the ordinary
role and session catalog fields visible to the verifier. These observations
do not establish continuous quiescence, or detect other writer roles or
SQLite writers. Keep both databases operationally quiescent throughout
import and reconciliation.

- Exit **0** means both snapshots were read completely, every record and
  listing order matched, and both sides satisfied the checked invariants.
- Exit **1** means the complete snapshots differ. The JSON contains missing,
  extra and changed counts for orders and items, the listing-order result,
  both aggregate summaries, and provenance. The provenance includes the
  server-reported address and port, database name, target ID and receipt ID.
  The server port can differ from the Docker-published port. The JSON omits
  business identifiers, field values and credentials.
- Exit **2** means the verifier could not certify the comparison. Examples
  include extraction errors, incomplete reads, incompatible or duplicate
  records, missing or incorrect provenance, unexpected errors, and business
  invariant failures. The diagnostic omits raw
  database errors and values.

A successful comparison independently calculates item quantities, stored and
calculated totals, and channel distributions. For the eventual approved
import, pass `--approved-baseline` to require the
[approved baseline](specs/postgresql-migration.md#baseline) in addition to
record-level comparison and provenance. Preserve the result and exit status. Close the verifier window on
every exit path using the Stage 2 procedure. A mismatch or incomplete
verification blocks acceptance and requires investigation.

The verifier holds both snapshots in memory and compares PostgreSQL timestamps
as UTC instants with microsecond precision. It checks SQLite's original
listing order against PostgreSQL's listing order. Snapshot consistency is
per database. Writer quiescence is required across both databases. This run
does not authorise cutover.

## Isolated verification

Use the image and local Docker endpoint from the
[Stage 2 rehearsal](postgresql-stage2-runbook.md#isolated-rehearsal). Set
`NORTHSTAR_TEST_DOCKER_HOST="unix://$HOME/.docker/run/docker.sock"` on macOS
if needed. Run the reconciliation tests against the disposable fixture:

```sh
NORTHSTAR_STAGE2_DOCKER_TESTS=1 uv run --no-sync pytest -q \
  tests/integration/test_postgresql_reconcile.py
```
