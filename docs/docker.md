# Northstar Commerce Docker build and database foundation

The initial Orders API deployment runs Uvicorn on the host and connects to
PostgreSQL over IPv4 loopback. Follow the
[Week 3 HTTPS serving procedure](week-3-security-rollout.md#serving-the-built-application)
for startup. A separate
API container has its own loopback network, so the host-run connection
settings do not provide container-to-host database access.

The Dockerfile remains available as a wheel-only build artifact:

```sh
docker build --pull -t northstar-commerce:local .
```

The image installs locked production wheels, excludes development tools and
runs as UID/GID `10001:10001`. It has no SQLite volume or database defaults.
A containerised API deployment requires separate network and credential
approval. Retain existing SQLite volumes and backups for the approved
migration and recovery procedures. Building requires registry and
package-index access. The PostgreSQL foundation below is unchanged.

## Local PostgreSQL foundation

Run these commands from the repository root after runtime approval. The target
environment is macOS ARM64 with Docker Engine 29.9.3, Docker Compose v5.7.0 and
host `psql` 19.0. Use synthetic data and keep TCP port 5432 on loopback.
`northstar_admin` bootstraps the database and must never serve as the application
identity. The future application will use a separate least-privilege role.

### Credentials and quiet configuration validation

Run this once to create credentials. The subshell uses a restrictive umask and
noclobber to protect existing files. The generated password travels through a
shell variable and file redirection, with no terminal output. Keep shell tracing
disabled for credential handling.

```sh
(
  set +x
  set -C
  umask 077
  password=$(openssl rand -hex 32) || exit 1
  test -n "$password" || exit 1
  cursor_key=$(openssl rand -hex 32) || exit 1
  test -n "$cursor_key" || exit 1
  printf 'POSTGRES_PASSWORD=%s\nNORTHSTAR_CURSOR_KEY=%s\n' "$password" "$cursor_key" > .env.postgres
)
```

`NORTHSTAR_CURSOR_KEY` signs the pagination cursors returned by `GET /orders`.
The PostgreSQL-mode app refuses to start unless it is set to at least 32
characters, and every instance (restart or replica) must share the same value.
Export it to the app (for example `set -a; . ./.env.postgres; set +a`) before
starting it. If `.env.postgres` already exists, append a line
`NORTHSTAR_CURSOR_KEY=$(openssl rand -hex 32)` without printing it.

If the file already exists, retain its credentials. Verify the file and Git
exclusion without printing its contents. The mode should be `600`, the ignore
match should be `/.env.postgres`, and the final command should succeed.

```sh
chmod 600 .env.postgres
stat -f '%Sp %OLp' .env.postgres
git check-ignore -v -- .env.postgres
test -z "$(git ls-files -- .env.postgres)"
```

Use a POSIX-compatible shell for these checks. Define the helper in the same
shell you will use for the remaining Docker commands. Unsetting the inherited
password in a subshell ensures Compose uses the explicit credential file.

```sh
pgcompose() (
  unset POSTGRES_PASSWORD
  docker compose --env-file .env.postgres "$@"
)

(
  unset POSTGRES_PASSWORD
  missing_dir=$(mktemp -d) || exit 1
  trap 'rm -f "$missing_dir/empty.env"; rmdir "$missing_dir"' EXIT
  if docker compose --env-file "$missing_dir/.env.postgres" config --quiet; then
    printf '%s\n' 'FAIL: missing credential file accepted' >&2
    exit 1
  fi
  printf 'POSTGRES_PASSWORD=\n' > "$missing_dir/empty.env" || exit 1
  if docker compose --env-file "$missing_dir/empty.env" config --quiet; then
    printf '%s\n' 'FAIL: empty password accepted' >&2
    exit 1
  fi
)
pgcompose config --quiet
```

Expect an env-file error for the first negative case and a required-password
error for the second. Expect a zero exit status and no output for the valid
configuration. Use quiet validation because the rendered configuration includes
the password.

### Startup, health and port binding

```sh
pgcompose up --detach --wait --wait-timeout 90 postgres
pgcompose ps postgres
docker inspect --format '{{.State.Health.Status}}' "$(pgcompose ps -q postgres)"
pgcompose port postgres 5432
```

Expect `healthy` and exactly `127.0.0.1:5432`. The TCP `pg_isready` check
reports whether PostgreSQL accepts connections. Authentication and SQL execution
have separate checks below.

### Authentication and SQL

Define a host-side helper that clears libpq environment defaults and reads the
password from an interactive prompt. Obtain the password from the local
credential file privately. Avoid putting it on the command line.

```sh
pgsql() {
  env -i PATH="$PATH" PGCONNECT_TIMEOUT=5 psql -X -W -v ON_ERROR_STOP=1 \
    -h 127.0.0.1 -p 5432 -U northstar_admin -d northstar "$@"
}
pgsql -c 'SELECT current_database(), current_user, 1 AS query_ok;'
pgsql -c 'SELECT 1;'
```

At the first prompt enter the configured password and expect `northstar`,
`northstar_admin` and `1`. At the second prompt enter a deliberately incorrect
password and expect a nonzero exit and `password authentication failed`.
A connection failure or timeout fails the authentication check.

### Persistence across container replacement

Run this block in the shell with both helpers defined. Enter the configured
password at each of its three prompts. The insert, read and cleanup use the
same UUID to identify this run. A failed check stops the
block and leaves the probe available for diagnosis.

```sh
(
  set -e
  probe_id=$(uuidgen)
  printf 'Persistence probe ID %s\n' "$probe_id"
  before=$(pgcompose ps -q postgres)
  test -n "$before"
  pgsql -v probe_id="$probe_id" <<'SQL'
CREATE TABLE IF NOT EXISTS public.northstar_foundation_probe (id uuid PRIMARY KEY);
INSERT INTO public.northstar_foundation_probe (id) VALUES (:'probe_id');
SQL
  pgcompose up --detach --force-recreate --wait --wait-timeout 90 postgres
  after=$(pgcompose ps -q postgres)
  test -n "$after"
  test "$before" != "$after"
  printf 'Container replaced\n%s\n%s\n' "$before" "$after"
  found=$(pgsql -At -v probe_id="$probe_id" <<'SQL'
SELECT id FROM public.northstar_foundation_probe WHERE id = :'probe_id';
SQL
  )
  test "$found" = "$(printf '%s' "$probe_id" | tr '[:upper:]' '[:lower:]')"
  printf 'Probe survived container replacement\n'
  pgsql -v probe_id="$probe_id" <<'SQL'
DELETE FROM public.northstar_foundation_probe WHERE id = :'probe_id';
SQL
)
```

### Retained historical probe cleanup

The earlier learner probe used `public.northstar_persistence_probe(marker uuid)`.
On the approved retained target, read-only inspection found one row with marker
`30656669-64f7-4fee-8ec1-8f83467f2c24`. Obtain separate execution approval
for the retained delete. Use the Stage 2 administrator helper and confirm
the retained container, volume and target UUID. In a transaction, delete
only the row with that exact marker and require exactly one returned marker
before committing. Verify its absence in a fresh read-only transaction.
Keep the table and avoid rerunning the container replacement procedure.

### Shutdown and troubleshooting

Remove the Compose containers and network while retaining the database. Confirm
Docker still has the named volume.

```sh
pgcompose down
remaining=$(pgcompose ps --all --quiet postgres) && test -z "$remaining"
docker volume inspect --format '{{.Name}}' northstar-postgres_postgres-data
```

- For a port conflict, run `lsof -nP -iTCP:5432 -sTCP:LISTEN` and resolve the
  conflict before retrying with the approved loopback mapping.
- For startup or health failures, run `pgcompose ps --all postgres` and
  `pgcompose logs --tail 100 postgres`. Review logs locally.
- For an authentication failure with the expected password, verify the
  credential file matches the volume's original bootstrap credentials.
  The image applies the bootstrap settings when initialising an empty data
  directory. Changing the file later does not rotate the role password.
- For a rollback, use the [foundation specification](specs/postgresql-foundation.md#rollback).
