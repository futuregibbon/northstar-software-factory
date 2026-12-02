# PostgreSQL Orders API runbook

The normal application process requires a separately approved PostgreSQL 17
target with migration 0004 applied. The supported initial deployment is one
host-run Uvicorn worker with the API and database on loopback. The Dockerfile
provides a build artifact. The PostgreSQL Compose service owns the database
volume. A remote or containerised API deployment needs a separate network,
TLS, endpoint identity and credential policy.

## Configure and start on an approved synthetic target

Use the [database identity procedure](postgresql-stage2-runbook.md) for
provisioning and schema migrations. Apply migrations through 0004 as the
migrator, then close its login window. Record the target UUID from the
administrator's independently confirmed target. Give the API only a
`northstar_app` SCRAM password. Keep it in a private regular file outside the
checkout, owned by the API process user, with mode `0600` or `0400`. Use
one line of UTF-8, with an optional final newline. Do not use a symlink, a
DSN containing credentials, or a password on the command line. Restart the
worker after rotating the password.

Set the variables in the [Week 3 HTTPS serving procedure](week-3-security-rollout.md#serving-the-built-application)
to the approved settings. Database names use lowercase
letters, digits and underscores and begin with a letter. Use a numeric
loopback address and the actual published port. There are no defaults. The
app rejects inherited `PG*` variables, and the example passes only the
settings needed by the worker.

Startup works off the async event-loop thread. It performs a read-only
identity, schema, and privilege check, and fails before serving if the
database is unavailable or incompatible. It never performs DDL or uses
SQLite. Confirm lifespan startup and use authenticated `GET /api/orders` on
the HTTPS origin to check database-backed readiness. A further identity
check on every new connection rejects an unexpected target UUID or runtime
revision.

Migration 0004 creates a view owned by `northstar_migrator` in the business
schema. It uses ordinary view-owner permissions to read the private marker
and projects only its UUID and a constant runtime schema revision. The app
gets `SELECT` on the view. It has no underlying marker, receipt, ledger or
migration-schema access and no write or grant option on the view. The marker
can be copied by a clone. Confirm the instance and port separately as
described in the [import runbook](postgresql-stage3-import.md#approve-the-destination-and-import).

## Request lifecycle and failures

The worker admits four concurrent repository operations and waits at most
250 ms for a slot. A slot covers opening one connection, its transaction,
and closing the connection. The app releases it on successful and
exceptional paths. The connection uses SCRAM-SHA-256 over numeric loopback,
with a three-second libpq connect timeout. PostgreSQL enforces a 500 ms lock
timeout, two-second per-statement timeout and five-second transaction
timeout. A statement timeout alone does not bound a multi-statement
transaction. The settings do not form an end-to-end HTTP deadline and do
not bound request queueing, client-side processing, scheduling or every
network stall. There is no pool or automatic retry.

POST commits the order and all items together. GET uses a read-only
repeatable-read snapshot. A confirmed transient failure returns the existing
`503` response. Unexpected failures return a generic `500`. An unacknowledged
commit returns a generic `500` without `Location` and may already have
persisted the order. The server warning includes the attempted order UUID.
Keep the draft and use that UUID to inspect durable orders before any
resubmission. The API performs no compensating write.

## Learner acceptance

Use the [Week 3 verification procedure](week-3-security-rollout.md#learner-verification)
for the complete disposable run, including Chrome and the built HTTPS app.

Expect zero failures and zero skips. The full run includes the production
frontend client against fresh and historical disposable PostgreSQL databases.
The existing SQLite frontend regression can also run separately through its
explicit test-only entry point.

```sh
uv run --no-sync python frontend/integration/run_orders.py
```

The PostgreSQL CI job checks for Docker, runs the full opt-in suite, and
rejects skipped or missing acceptance cases. Fixture finalizers verify
container removal and fail the job on cleanup errors. Merge requirements are
managed separately through branch protection.

## Retained migration and rollback

The [Week 3 fail-closed procedure](week-3-security-rollout.md#retained-rollout-and-rollback)
governs the secured release. The migration procedure below records the
original PostgreSQL cutover controls.

After import and reconciliation are accepted, obtain explicit cutover approval
before starting this procedure. Keep the old SQLite writer stopped and keep
write-capable callers disconnected throughout read-only acceptance.

1. Verify `psql --version` with the same sanitised `PATH` used by [the administrator
   helper](postgresql-stage2-runbook.md#select-and-verify-the-operator-target).
   Confirm the retained container, volume and loopback endpoint. At that
   endpoint confirm the accepted database, target UUID, import receipt,
   migration version 4 and runtime revision 1. Confirm all restricted roles
   have login disabled, cleared passwords and zero sessions.
2. Prepare a fresh application password through the approved credential store
   and place it in the private file described above. Using the Stage 2
   administrator procedure, set the matching SCRAM password with
   `\password northstar_app` and enable only `northstar_app`. Keep the
   migrator and verifier closed. The worker receives the password file path
   and the approved target UUID.
3. Start one loopback Uvicorn worker with the command above. Require successful
   lifespan startup. Its read-only check validates the authenticated application
   role, database, target UUID, runtime revision, schema and privileges.
4. Use the Week 3 HTTPS sign-in procedure and only GET requests for order
   checks. Require HTTP 200 for `GET /api/orders?limit=20&offset=0`, with
   six distinct orders, seven items,
   16 units and 20,874 minor units. Check that paginated GETs preserve the
   returned order and that `GET /api/orders/{id}` matches its list entry for each
   returned UUID. Confirm the worker and maintenance role state before
   reconnecting callers. Release writes only after acceptance.
5. On a failed startup or smoke test, stop the worker, set `northstar_app`
   to `NOLOGIN PASSWORD NULL` as administrator, terminate its remaining
   sessions and independently verify closure. Before any PostgreSQL business
   write has committed, an approved rollback can use the unchanged SQLite
   database and a compatible prior release. After PostgreSQL accepts writes,
   stop writes and preserve PostgreSQL state. Prefer a forward fix or a
   PostgreSQL-compatible release. A return to SQLite requires separate
   approval and a controlled recovery that accounts for committed writes.
