# Run Northstar Commerce with Docker

Run these commands from the repository root with Docker running (Docker Desktop
on macOS). Build and run natively on Apple Silicon; no `--platform` option or
emulation is needed. Both upstream images support Linux ARM64 and AMD64.

```sh
docker build --pull -t northstar-commerce:local .
docker volume create northstar-commerce-data
docker run --detach --name northstar-commerce \
  --publish 127.0.0.1:8000:8000 \
  --mount type=volume,source=northstar-commerce-data,target=/data \
  northstar-commerce:local
```

Open <http://127.0.0.1:8000/docs>, or check the API:

```sh
curl --fail http://127.0.0.1:8000/orders
docker logs northstar-commerce
```

Uvicorn listens on `0.0.0.0:8000` inside the container; the published host port
is bound only to localhost. This existing synthetic orders API has no
authentication; keep the host binding local.

The runtime uses non-root UID/GID `10001:10001`. SQLite is configured through
the existing `NORTHSTAR_DATABASE_PATH` setting as
`/data/synthetic-orders.sqlite3`. Docker initializes a new named volume with the
image's writable `/data` ownership. The whole directory is mounted so SQLite
journal files persist alongside the database. The host's existing SQLite files
are excluded from the image and are not imported.

For the sales channel schema upgrade, stop the container and other writers
and take a consistent backup of the SQLite database on the volume. Starting
the upgraded image applies the migration before the API becomes ready. Keep
writers paused until the deployment and read smoke test are verified. The
old image cannot safely read the upgraded schema. If rollback is needed
before writes resume, restore the pre-upgrade backup and use the old image.
After writes resume, restoring that backup would discard the newer orders.
See the [sales channel specification](specs/sales-channel-tracking.md).

Stop and remove the container while keeping the database:

```sh
docker stop northstar-commerce
docker rm northstar-commerce
```

Run the same `docker run` command again to reuse the saved data. To remove all
local Docker resources created above, first stop and remove the container,
then run (the volume command permanently deletes its database):

```sh
docker volume rm northstar-commerce-data
docker image rm northstar-commerce:local
```

The build uses a pinned uv version and `uv sync --locked --no-dev` to enforce
`pyproject.toml`/`uv.lock` consistency and install only production dependencies.
It requires wheels (`--no-build`) and disables Python downloads, using the base
image's Python 3.13. Application source is copied directly and loaded through
`PYTHONPATH`; no project build or unlocked build dependencies are needed. uv and
its download cache are absent from the runtime image. Source and dependencies
remain owned by root; `/data` is writable by the runtime user for SQLite storage.

The Python base tag receives upstream patch/security updates, so builds lock
Python dependencies but are not bit-for-bit reproducible images. Rebuild with
`--pull` to pick up base updates. Building requires registry and package-index
access. Existing volumes must have permissions compatible with UID 10001;
replacing the named volume with a host bind mount requires preparing its
ownership separately.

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
  printf 'POSTGRES_PASSWORD=%s\n' "$password" > .env.postgres
)
```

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
