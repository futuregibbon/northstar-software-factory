# PostgreSQL foundation

## Engineering intent

Provide a standalone local PostgreSQL instance for learning and verifying
database lifecycle behaviour before any application integration. The increment
covers Compose configuration and documentation. Application code, dependencies,
CI and existing SQLite data are outside its scope.

## Architecture and constraints

| Decision | Rationale |
| --- | --- |
| Official `postgres:17.12-bookworm` image | Selects PostgreSQL 17.12 and the Debian Bookworm variant by tag. |
| Compose project `northstar-postgres` and service `postgres` | Gives the standalone service stable Compose resource names. |
| Database `northstar` and bootstrap role `northstar_admin` | Makes database and administrative ownership explicit. A future application must use a separate least-privilege role. |
| Publish `127.0.0.1:5432:5432` | Limits the published port to IPv4 host loopback and supports the host PostgreSQL client. |
| Named volume `postgres-data` mounted at `/var/lib/postgresql/data` | Persists the PostgreSQL 17 data directory independently of the container. Compose names the volume `northstar-postgres_postgres-data`. |
| Explicit `.env.postgres` and required password interpolation | Keeps the password out of Git and causes configuration to fail for a missing credential file or empty password when using the runbook. |
| SCRAM-SHA-256 host authentication on initialisation | Requires password authentication for the published TCP connection. Existing volumes preserve their initialised authentication settings. |
| TCP `pg_isready` against `127.0.0.1:5432` inside the container | Tests server readiness over TCP. The probe allows 3 seconds for a response, with a 4-second Docker timeout, 5-second interval, 10-second start period and 10 retries. |

The target environment is macOS ARM64, Docker Engine 29.9.3, Docker Compose
v5.7.0 and host `psql` 19.0. Use synthetic data and keep the credential file at
mode `0600`. Docker users with access to container inspection can read the
container environment, which includes the password.

## Acceptance criteria

Use the [PostgreSQL Docker runbook](../docker.md#local-postgresql-foundation)
from the repository root after separate runtime approval.

1. Secure credential generation preserves an existing file. Git ignores the
   root credential file, it is untracked, and its permissions are `0600`.
2. Quiet Compose validation rejects a missing credential file and an empty
   password. It succeeds with a populated file without displaying the password.
3. The PostgreSQL container reaches `healthy` within the bounded startup check
   and publishes port 5432 on `127.0.0.1`.
4. Host-side `psql` authenticates and returns database `northstar`, user
   `northstar_admin` and query result `1`. A deliberately incorrect password
   fails with a password authentication error.
5. A unique probe record is inserted, the container is force-recreated, and
   different nonempty container IDs confirm replacement. An authenticated
   read finds that exact record in the replacement container.
6. Compose shutdown removes the container and leaves the named volume present.

Container readiness, host authentication and SQL correctness each require their
own evidence. Static validation alone leaves runtime acceptance pending.

## Rollback

Before reverting the source changes, use the runbook's `pgcompose down` and
volume inspection commands while the Compose file is available. Retain the
named volume and its credentials together for recovery. If the source has
already been reverted, recover the increment's Compose file to perform the
same shutdown under the same project name.

Revert the changes to the five foundation files through the normal source
control workflow after shutdown. Store the retained credential file securely
outside the checkout before reverting its Git ignore rule. To recover later,
restore the configuration and credential file, then start the same Compose
project against the retained volume. Volume removal permanently destroys the
PostgreSQL data and requires a separate explicit decision.
