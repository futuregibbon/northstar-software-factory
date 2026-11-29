# Northstar Commerce frontend

The Northstar Orders dashboard lists orders from the API with retry and page
navigation. The API supplies the monetary totals shown in the list.

Use Node.js 26.x and run these commands from `frontend/`. The test suite runs
with `node --test` and uses Node's native TypeScript stripping for the API client.

| Command | Purpose |
| --- | --- |
| `npm ci` | Install dependencies from the lockfile. |
| `npm run dev` | Start Vite on localhost and open the URL printed in the terminal. |
| `npm run typecheck` | Check TypeScript in strict mode without emitting files. |
| `npm run lint` | Lint the frontend source, tests, and Vite configuration with Oxlint. |
| `npm test` | Run isolated Orders API client and dashboard behavior tests. |
| `npm run build` | Build production assets into `dist/`. |

The Orders API client requests `/api/orders`. Vite forwards this path to
`http://127.0.0.1:8000/orders` in development. Production hosting needs
its own same-origin `/api` route to the backend.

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
Then run the same command used by frontend CI:

```sh
uv run --no-sync python frontend/integration/run_orders.py
```

The runner starts the real FastAPI app in Uvicorn on an OS-assigned loopback
port for each of two disposable databases. One starts fresh and the other is
created from the pre-channel schema with synthetic legacy orders before FastAPI
starts. The runner waits for HTTP readiness, runs the Node suite, and cleans up
both processes and databases. Startup, verification, and shutdown have
deadlines. Failures include recent Uvicorn logs.

The Node suite uses the production `createOrder()` and `listOrders()` clients
with synthetic fixtures. Its fetch adapter maps the relative `/api/orders`
requests to the temporary server's `/orders` route and rejects redirects. It
verifies an empty database, persisted orders, server totals against fixed
expected values, pagination, and that FastAPI HTTP 422 responses leave the list
unchanged. All three known channels round-trip through the production client,
and the legacy run verifies Unknown orders via that same client. Vite routing and browser behavior are outside the suite's coverage. The existing
`npm test` command continues to run the fast, isolated frontend tests separately.

## Browser verification

Run Vite and the loopback FastAPI server with a temporary SQLite database.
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
