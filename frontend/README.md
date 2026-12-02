# Northstar Commerce frontend

The Northstar Orders dashboard lists orders from the API with retry and page
navigation. The API supplies the monetary totals shown in the list.

Use Node.js 26.x and run these commands from `frontend/`. The test suite runs
with `node --test` and uses Node's native TypeScript stripping for the API client.

| Command | Purpose |
| --- | --- |
| `npm ci` | Install dependencies from the lockfile. |
| `npm run dev` | Start the loopback HTTPS Vite server with the certificate settings below. |
| `npm run typecheck` | Check TypeScript in strict mode without emitting files. |
| `npm run lint` | Lint the frontend source, tests, and Vite configuration with Oxlint. |
| `npm test` | Run isolated Orders API client and dashboard behavior tests. |
| `npm run build` | Build production assets into `dist/`. |

## Local HTTPS development

Use a [disposable PostgreSQL target](../docs/postgresql-stage2-runbook.md#isolated-rehearsal)
with migrations through version 4, an
isolated app role password file, and an independently confirmed target UUID.
Use a trusted loopback development certificate. Obtain approval before
`mkcert -install` adds local CA trust. With `mkcert` installed, run from the
repository root in an isolated development environment:

```sh
umask 077
auth_dir=$(mktemp -d "${TMPDIR:-/tmp}/northstar-auth.XXXXXXXX")
export CAROOT="$auth_dir/ca"
mkcert -install
mkcert -cert-file "$auth_dir/https.pem" -key-file "$auth_dir/https-key.pem" 127.0.0.1
.venv/bin/python -m northstar_orders.provision_account \
  --file "$auth_dir/accounts.json" --user-id operator-a --login operator-a \
  --tenant-id synthetic-a --role operator
.venv/bin/python -m northstar_orders.provision_account \
  --file "$auth_dir/accounts.json" --user-id viewer-b --login viewer-b \
  --tenant-id synthetic-b --role viewer
```

Provisioning prompts for passwords and writes only hashes. Reprovision an
existing user ID to rotate its password or change its role. Pass `--disabled`
to disable the user. Only a worker restart loads the updated manifest, and
that restart invalidates all existing sessions. Serialise manifest edits.

Set the following four `NS_DEV_PG_*` settings to your disposable target.
From the same shell, launch the API in the background and Vite in the foreground:

```sh
env -i PATH="$PATH" \
  NORTHSTAR_PG_HOST=127.0.0.1 NORTHSTAR_PG_PORT="${NS_DEV_PG_PORT:?}" \
  NORTHSTAR_PG_DATABASE="${NS_DEV_PG_DATABASE:?}" NORTHSTAR_PG_TARGET_ID="${NS_DEV_PG_TARGET_ID:?}" \
  NORTHSTAR_PG_PASSWORD_FILE="${NS_DEV_PG_PASSWORD_FILE:?}" \
  NORTHSTAR_AUTH_ORIGIN=https://127.0.0.1:5173 NORTHSTAR_AUTH_ACCOUNTS_FILE="$auth_dir/accounts.json" \
  .venv/bin/python -m uvicorn northstar_orders.main:app \
    --host 127.0.0.1 --port 18000 --workers 1 --lifespan on --no-access-log &
api_pid=$!
NORTHSTAR_DEV_CERT="$auth_dir/https.pem" NORTHSTAR_DEV_KEY="$auth_dir/https-key.pem" \
  NORTHSTAR_DEV_API_PORT=18000 npm --prefix frontend run dev -- --port 5173
kill "$api_pid"
```

Open `https://127.0.0.1:5173` and sign in. Vite strips `/api` and proxies to
the loopback API. The browser uses HTTPS and Secure cookies throughout.
Remove the temporary development CA from your trust store with
`mkcert -uninstall` under the same `CAROOT` when finished. Use a different
browser profile from any existing Northstar session.

`listOrders({ limit, offset, signal })` accepts an optional `AbortSignal`.
The default 10-second deadline covers waiting for the response and reading its
body. Caller cancellation raises `OrdersCancelledError`. An expired deadline
raises `OrdersTimeoutError`. Each call makes at most one HTTP request.

When provided, `limit` must be an integer from 1 through 100 and `offset` must
be a non-negative safe integer. Invalid pagination raises `RangeError` before
any HTTP request.

## Orders HTTP integration tests

Use Node.js 26.x, uv, and Python 3.13 on macOS or Linux. From the repository
root, prepare the locked Python environment with `uv sync --locked --group dev`.
The PostgreSQL CI job runs the production HTTP client against fresh and
historical disposable PostgreSQL databases. It also exercises the built React
app over HTTPS in an isolated profile. Install frontend packages with
`npm ci` and set `NORTHSTAR_TEST_BROWSER` to an installed Chrome or Chromium
executable. Use the [consolidated learner command and built serving guide](../docs/week-3-security-rollout.md).
The frontend job also keeps the explicit SQLite
regression:

```sh
uv run --no-sync python frontend/integration/run_orders.py
```

The runner starts FastAPI in Uvicorn on an OS-assigned loopback port. The
historical case starts with the pre-channel schema and synthetic orders.
The PostgreSQL case imports those orders into its disposable target before
starting the API. Startup, verification, and shutdown have deadlines.
Failures include recent Uvicorn logs.

The Node suite uses the production `createOrder()` and `listOrders()` clients
with synthetic fixtures. Its fetch adapter maps the relative `/api/orders`
requests to the temporary server's `/orders` route and rejects redirects. It
verifies an empty database, persisted orders, server totals against fixed
expected values, pagination, and that FastAPI HTTP 422 responses leave the list
unchanged. All three known channels round-trip through the production client,
and the legacy run verifies Unknown orders via that same client. A separate
browser test covers the built same-origin app, cookie attributes and an identity switch
with a delayed Orders response. The existing
`npm test` command continues to run the fast, isolated frontend tests separately.

## Browser verification

Run Vite and the loopback FastAPI server against an approved synthetic
PostgreSQL target.
Create orders through the API using synthetic data. Verify loading, the empty
state, populated table cells, and the page controls. With exactly 20 orders,
confirm that Next can reach an empty page and Previous returns to the orders.
Use a controlled connection failure or network throttling to check the error
message and retry. Check keyboard navigation and focus, screen reader status
announcements, and table scrolling in a narrow viewport. In development, wrap
the dashboard in React Strict Mode to verify setup and cleanup in the browser.

Create an order from the dashboard using the keyboard. Add and remove line
items, check the labels and focus, and submit a valid GBP price with pennies.
Verify field errors and live announcements, then confirm the displayed total
and page-one refresh from both page one and a later page. With a slow POST,
verify that repeated clicks or Enter presses produce a single request. Use
controlled failures to verify that a 422 and a lost response preserve the
draft, and that the lost response gives a warning and a GET-only refresh
action. Let a POST succeed and fail the next GET to verify that the creation
confirmation remains visible and list Retry only performs a GET.

Verify the required sales channel select starts blank, offers only Retail,
Partner, and Online, and announces a field error if submitted without a
selection. Submit each known channel and check the label in the confirmation
and table. Use a disposable pre-migration database seeded with
`tests/fixtures/orders-v0.sql` and `tests/fixtures/orders-v0-seed.sql` to
check the Unknown label. Verify the selected channel survives failed or
ambiguous submission and resets after confirmed creation.
