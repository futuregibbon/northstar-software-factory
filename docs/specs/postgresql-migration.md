# PostgreSQL migration

## Engineering intent

Migrate Northstar Commerce from SQLite to PostgreSQL while preserving existing business data, domain behaviour and API contracts.

Establish a repeatable, secure and independently verifiable migration process that supports future schema evolution and AI-assisted software delivery.

Build on the existing [PostgreSQL foundation](postgresql-foundation.md).

## Architecture and constraints

| Decision | Rationale |
| --- | --- |
| Offline migration | Avoid unnecessary replication and distributed consistency complexity. |
| Existing PostgreSQL 17 foundation | Preserve the approved Compose configuration, network boundary and persistent volume. |
| Psycopg 3 with direct parameterised SQL | Preserve the existing persistence architecture without introducing an ORM. |
| Versioned PostgreSQL schema migrations | Make database evolution reproducible and auditable. |
| Separate administrative, migration and application identities | Enforce least privilege and separation of responsibilities. |
| Integer minor units for monetary values | Preserve exact financial arithmetic without floating-point rounding. |
| Existing API contracts retained | Avoid unnecessary changes to API consumers and the frontend. |
| Explicit approval gates | Separate implementation, verification, migration and cutover authority. |

## Source data protection

- Keep application writers stopped throughout the offline migration.
- Open the original SQLite database in read-only mode during migration.
- Retain the verified SQLite backup and unchanged source database.
- Never overwrite or delete the original database.
- Use isolated databases and synthetic fixtures for implementation testing.
- Do not expose protected backup locations or administrative credentials to implementation agents.
- Do not remove or reinitialise the existing PostgreSQL volume.

## Database identity model

### northstar_admin

Responsible for bootstrap, role provisioning and privileged database administration.

Must not be used by the running application.

### northstar_migrator

Responsible for application schema ownership, versioned migrations and authorised data imports.

Must not have superuser, role-creation or database-creation privileges.

Disable login between authorised migration activities and ensure existing migration sessions are closed.

### northstar_app

Responsible for normal application persistence operations.

Grant only the database, schema, table and sequence permissions required for existing create and retrieve functionality.

Must not own application tables or have unnecessary update, delete, truncate, schema modification or administrative privileges.

Verify effective permissions through positive and negative runtime tests.

Database role separation does not establish tenant isolation.

## Schema and data requirements

- Preserve every order and order item.
- Preserve identifiers, relationships and all existing business field values.
- Preserve historical sales-channel values, including `unknown`.
- Maintain primary keys, foreign keys and appropriate database constraints.
- Select PostgreSQL data types that support the existing application validation boundaries.
- Preserve exact monetary arithmetic and server-authoritative order totals.
- Ensure newly generated identifiers cannot conflict with imported identifiers.
- Preserve atomic creation of an order and its associated items.

## Migration behaviour

- Perform the data import transactionally.
- Validate the expected source schema version.
- Reject incompatible source data and unexpected destination state.
- Fail safely without leaving partially imported business records.
- Define deterministic rerun behaviour that prevents duplication or silent overwrites.
- Report meaningful migration failures without exposing credentials.
- Do not automatically migrate business data during application startup.

## Baseline

The verified SQLite source baseline is:

| Measure | Expected value |
| --- | --- |
| SQLite schema version | 1 |
| Orders | 6 |
| Order items | 7 |
| Total units | 16 |
| Total order value in minor units | 20874 |
| Historical unknown-channel orders | 5 |
| Retail-channel orders | 1 |
| Foreign-key violations | 0 |
| Orders with inconsistent calculated totals | 0 |

These values supplement exact record-level reconciliation and must not replace it.

## Acceptance criteria

### Schema and security

1. PostgreSQL schema creation is versioned and reproducible.
2. Required relational constraints are enforced.
3. Restricted application credentials permit required operations and reject prohibited operations.
4. Credentials remain outside Git and are not exposed in logs or test output.

### Migration correctness

5. Every source order and order item matches its destination counterpart by identifier and field value.
6. All relationships and business invariants are preserved.
7. Aggregate counts, quantities, monetary totals and sales-channel distributions match the source.
8. An injected import failure demonstrates transactional rollback.
9. Repeated migration execution cannot silently duplicate, overwrite or lose records.
10. Data extraction and reconciliation failures cause verification to fail explicitly.

### Application behaviour

11. Existing API contracts and domain behaviour remain compatible.
12. Application regression tests pass.
13. PostgreSQL integration tests run against isolated data and verify persistence, transaction atomicity and failure handling.
14. Connections and transactions are managed safely, including cleanup on failure.
15. PostgreSQL integration checks execute deterministically in CI.

### Operational readiness

16. Migration and rollback procedures are reproducible and documented.
17. PostgreSQL backup and isolated recovery are demonstrated.
18. The original SQLite database remains unchanged.
19. Actual migration and cutover require separate explicit human approval.

## Implementation sequence

1. Inspect the existing architecture and propose an implementation plan.
2. Implement PostgreSQL schema migrations and database identity controls.
3. Implement transactional SQLite-to-PostgreSQL migration tooling.
4. Establish independent reconciliation and failure tests.
5. Adapt the application persistence layer.
6. Verify isolated PostgreSQL application behaviour and CI.
7. Perform the approved migration and reconcile actual data.
8. Approve application cutover separately.

Implementation agents must stop at the authorised stage boundary.

## Cutover and rollback

Before PostgreSQL accepts new business writes, the unchanged SQLite database remains a potential rollback destination.

After PostgreSQL accepts new business writes, SQLite is no longer necessarily current.

Prefer fixing forward or reverting to a compatible application version while retaining PostgreSQL data.

If database rollback is necessary after cutover:

- Stop application writes.
- Protect the current PostgreSQL state.
- Identify all changes since cutover.
- Perform a controlled reverse migration or recovery procedure.
- Reconcile records, relationships and business invariants.
- Obtain explicit approval before resuming writes.

Never silently discard successfully committed business transactions.

## Agent execution boundaries

- Use scoped repository execution permissions and isolated test data.
- Do not access employer systems, cloud resources or external production services.
- Do not expose administrative or migration credentials to the running application.
- Do not modify the protected SQLite source or backup.
- Do not weaken independent acceptance criteria to make implementation checks pass.
- Do not perform actual business-data migration, application cutover, destructive operations, commits or pushes without explicit authorisation.
- Report material assumptions, risks, implementation decisions and unresolved findings.

## Out of scope

- Authentication and tenant authorisation.
- Change data capture and dual-write replication.
- Cloud database provisioning.
- ORM adoption.
- Unrelated frontend or API feature changes.

## Architecture review decisions — 1 December 2026

Following read-only agent architecture review:

- Reject embedded U+0000 characters in affected API input fields with HTTP 422. This is an intentional contract refinement. Verify previous behaviour using isolated fixtures. Reject incompatible historical source records during migration preflight; never silently transform them.
- Use standard PostgreSQL text fields with deterministic equality and compatible validation semantics.
- Use native UUID identifiers and TIMESTAMPTZ(6), preserving identifier values, timestamp precision, ordering and API-visible behaviour. Reject incompatible historical representations.
- Use numbered transactional SQL migrations, an applied-version ledger, checksums and an advisory lock to serialize migration runners.
- Retain application-generated UUIDv4 identifiers. Database uniqueness constraints must prevent collisions from overwriting existing records.
- Initially use one bounded connection per repository operation. Defer connection pooling until justified by measured demand.
- Use read-only REPEATABLE READ transactions for multi-query order retrieval.
- Retain the host-run FastAPI application and existing containerised PostgreSQL foundation for initial cutover.
- Add a separate northstar_verifier identity with only the permissions required for independent read-only verification. Disable login outside approved verification activities and close existing sessions.
- Enforce row-level relational constraints in PostgreSQL. Enforce cross-row business invariants through supported transactional writers and independent verification. Direct SQL writers remain capable of bypassing cross-row invariants; database triggers are deferred.
- Record an import receipt in the same transaction as imported business records.
- Resolve uncertain import commits through inspection of durable destination state, never blind retries.
- Reject unexpected destination state and preserve the existing PostgreSQL volume.
- Keep implementation stages separately authorised. No actual business-data migration or cutover without explicit operator approval.

Authentication, tenant isolation and adversarial security verification remain subsequent Week 3 engineering increments.