# Week 3 security verification and rollout

## Learner verification

Run from the repository root with Python 3.13, uv, Node 26, OpenSSL, an installed
Chrome or Chromium executable, and the local Docker fixture prerequisites from
the [Stage 2 rehearsal](postgresql-stage2-runbook.md#isolated-rehearsal). The
browser test runs the installed executable in a fresh headless profile. The
certificate exception is pinned to the disposable test certificate's public
key. System trust settings stay unchanged.

```sh
(
  set -eu
  export NORTHSTAR_TEST_BROWSER="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
  export NORTHSTAR_TEST_DOCKER_HOST="unix://$HOME/.docker/run/docker.sock"
  export NORTHSTAR_STAGE2_DOCKER_TESTS=1
  test -x "$NORTHSTAR_TEST_BROWSER"
  uv sync --locked --group dev
  npm --prefix frontend ci
  npm --prefix frontend run typecheck
  npm --prefix frontend run lint
  npm --prefix frontend run build
  npm --prefix frontend test
  uv run --no-sync python frontend/integration/run_orders.py
  uv run --no-sync pytest -q
)
```

On Linux, point `NORTHSTAR_TEST_BROWSER` at the installed browser and select
the local Docker socket, usually `unix:///var/run/docker.sock`. Require zero
failures and zero skips. The full run covers frozen migration expectations,
fresh and historical API clients, the independent probes, and the built React
app over real HTTPS with disposable PostgreSQL. It uses synthetic accounts and
fixture-owned databases throughout.

The frontend ownership tests deliberately settle an old tenant's promise after
the new tenant's page is ready, even though the old signal was aborted. With
ownership invalidation disabled in a temporary source copy, the late success
published tenant A's page and the late `401` invoked A's expiry callback. Both
tests failed. Both passed after restoring the guard. The HTTPS browser case
also verifies the actual sign-in, sign-out, tenant transition and order flow.

## Serving the built application

Build with `npm --prefix frontend ci` and `npm --prefix frontend run build`.
One Uvicorn worker terminates TLS on loopback. FastAPI serves the built
dashboard at `/` and mounts the existing authenticated API at `/api`. The
mounted API runs its normal startup checks and uses the existing PostgreSQL
connection, target validation and restricted application role. Choose an
operator-approved loopback HTTPS origin and a trusted certificate with a
matching subject alternative name. Keep the TLS private key, account manifest
and PostgreSQL password file owner-only and outside the checkout and static
directory. For an isolated local certificate, use the trusted-certificate setup
in the [frontend guide](../frontend/README.md#local-https-development).

### Retained macOS certificate trust

The retained service uses `https://127.0.0.1:8443/` under launchd. After the
initial self-signed certificate failed Chrome validation, the approved
recovery installed a dedicated local CA for SSL in the operator's login
keychain. The trust policy applies to SSL for that user. The leaf certificate
identifies the loopback IP. Chrome verified the CA-issued leaf and its
`127.0.0.1` IP SAN on a
temporary loopback listener before database login was reopened, then again on
the live service after removal of the superseded leaf trust entry.

Keep the leaf private key owner-only in the private service directory outside
the checkout and static root. The recovery CA signing key was generated for
issuance and removed afterward. Trust changes require operator approval.
For renewal, check the new chain and IP SAN in Chrome with normal validation
before activating the worker. Identify any superseded trust entry by
fingerprint and ownership before removing it.

Use the command below first against an isolated target. After separate
retained rollout approval, use the same command under the approved host
service manager. Set `NS_WEB_PORT` to the selected HTTPS listener port,
`NS_WEB_DIST` to the absolute path of the approved build, and the remaining
variables to the approved target and protected file paths.

```sh
env -i PATH="$PATH" \
  NORTHSTAR_WEB_DIST="${NS_WEB_DIST:?}" \
  NORTHSTAR_AUTH_ORIGIN="https://127.0.0.1:${NS_WEB_PORT:?}" \
  NORTHSTAR_AUTH_ACCOUNTS_FILE="${NS_AUTH_ACCOUNTS_FILE:?}" \
  NORTHSTAR_PG_HOST=127.0.0.1 NORTHSTAR_PG_PORT="${NS_PG_PORT:?}" \
  NORTHSTAR_PG_DATABASE="${NS_PG_DATABASE:?}" NORTHSTAR_PG_TARGET_ID="${NS_PG_TARGET_ID:?}" \
  NORTHSTAR_PG_PASSWORD_FILE="${NS_APP_PASSWORD_FILE:?}" \
  .venv/bin/python -m uvicorn northstar_orders.web:create_web_app --factory \
    --host 127.0.0.1 --port "$NS_WEB_PORT" --workers 1 --lifespan on \
    --no-proxy-headers --no-access-log \
    --ssl-certfile "${NS_WEB_CERT:?}" --ssl-keyfile "${NS_WEB_KEY:?}"
```

## Retained rollout and rollback

1. Obtain rollout approval for the secured release, listener, TLS certificate
   and account-to-tenant mapping. Verify the target, accepted receipt and
   current read-only data baseline through the
   [existing cutover controls](postgresql-stage5-application.md#retained-migration-and-rollback).
   Provision users offline against exact existing tenant IDs after confirming
   ownership. Unmapped orders remain stored and hidden.
2. Disconnect callers, stop the old worker, and start the secured worker under
   the service manager. Require successful PostgreSQL identity and privilege
   checks and normal browser TLS validation. Confirm anonymous Orders returns
   `401`, then sign in with a mapped viewer and verify tenant-only listing,
   pagination, a known detail and the accepted totals. Verify a foreign or
   missing detail returns the same `404` wherever a second mapped tenant is
   available. Use GET only for order checks on the retained system.
3. Confirm the worker stays available independently, the receipt and data
   baseline still match, and migrator and verifier access remain closed. Admit
   application callers only after the operator accepts the read-only checks.
4. On failure, keep callers disconnected and stop the secured worker. Stopping
   it invalidates its in-memory sessions. If taking PostgreSQL application
   access out of service, follow the existing cutover closure procedure and
   independently verify `NOLOGIN`, cleared password and zero sessions.
   Restore a verified authenticated release against the same PostgreSQL data
   or keep the service offline. The earlier unauthenticated release is outside
   this rollback path. After any new business writes, preserve PostgreSQL and
   use the existing forward-fix or controlled recovery policy. Preserve both
   SQLite files and the import receipt through either outcome.

## Non-blocking technical debt

`ops/postgresql/close-window.sql` accepts only the migrator and verifier roles.
For an application rollback, use the Stage 5 administrator procedure to disable
`northstar_app` login, clear its password, and terminate and verify its sessions.

The loopback API's schema documentation remains available without sign-in at
`/api/docs`, `/api/redoc` and `/api/openapi.json`. The pages expose route
and schema metadata. Independent regression probes check for order data
disclosure. Decide whether to restrict or disable the docs before broader
exposure.
