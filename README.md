# Northstar Commerce

A local learning project implementing an Orders API with Python 3.13, FastAPI,
Pydantic, and PostgreSQL. Create, list, and retrieve synthetic orders through a small
HTTP-to-database application.

**Use synthetic data and accounts exclusively. Bind the application and database
to IPv4 loopback.**

## Developer quickstart

Use the [local HTTPS development guide](frontend/README.md#local-https-development)
to configure an isolated PostgreSQL 17 target, provision synthetic accounts and
start the authenticated API and React UI on loopback. Sign in as a synthetic
operator to create an order. A viewer can list and read orders for their tenant.
Use the [Week 3 rollout runbook](docs/week-3-security-rollout.md) for built
same-origin HTTPS serving, read-only acceptance and fail-closed rollback.

## API contract

The built app serves React at `/` and mounts the API at `/api`. The paths
below are relative to that API prefix.

| Endpoint | Behaviour |
| --- | --- |
| `POST /auth/login` | Authenticate and set a new session cookie |
| `GET /auth/session` | Return the current user, tenant, role and CSRF token |
| `POST /auth/logout` | Revoke the session and clear the cookie |
| `POST /orders` | Create for the operator’s tenant and return `201` and its location |
| `GET /orders` | Return an `items` array with `limit` and `offset` |
| `GET /orders/{order_id}` | Retrieve a tenant-owned order by UUID and return `404` for a missing or foreign order |

Creation takes `customer_reference`, `currency: "GBP"`, a
`sales_channel` of `online`, `retail`, or `partner`, and
1–100 items containing `sku`, `quantity`, and `unit_price_minor`. Strings are
trimmed; quantities and prices must be integers; duplicate SKUs and unknown
fields are rejected, including client-supplied `tenant_id`. The server assigns
tenants, IDs, timestamps and totals. Order
responses always include `sales_channel`. Legacy orders return `unknown`. A
missing channel or a create request with `unknown` returns HTTP 422.

Money uses integer minor units: `1250` means £12.50. The server calculates
`total_minor` as the sum of quantity multiplied by unit price.

Listing defaults to `limit=20&offset=0`, accepts limits of 1–100 and nonnegative
offsets, and sorts the authenticated tenant’s rows by creation time descending,
then ID ascending. Unauthenticated Orders requests return `401`. Invalid
requests, including embedded NUL in order text fields, return `422`. Transient
storage failures return `503` and unexpected storage failures return a generic
`500`. An unacknowledged POST commit can have succeeded. Inspect stored orders
before resubmitting. See `/api/docs` on the configured HTTPS origin for the
schema and validation details.

## Architecture

One host-run Uvicorn worker terminates TLS and serves the built React app and
FastAPI on the same origin. FastAPI uses synchronous Psycopg 3 and parameterised
SQL. Each repository operation owns its connection and transaction. Writes are
atomic and multi-query reads use a read-only repeatable-read snapshot. Startup
checks the approved database marker, schema revision, and app privileges.

| File | Responsibility |
| --- | --- |
| [main.py](src/northstar_orders/main.py) | App factory, routes, startup, HTTP error mapping |
| [web.py](src/northstar_orders/web.py) | Built React assets and mounted API |
| [auth.py](src/northstar_orders/auth.py) and [secured_routes.py](src/northstar_orders/secured_routes.py) | Account loading, sessions, CSRF and Orders authorisation |
| [models.py](src/northstar_orders/models.py) | Request and response validation |
| [domain.py](src/northstar_orders/domain.py) | Integer total calculation |
| [orders.py](src/northstar_orders/postgresql/orders.py) | PostgreSQL repository |
| [runtime.py](src/northstar_orders/postgresql/runtime.py) | Admission control and connection ownership |

SQLite initialization and the legacy repository remain available for explicit
legacy tests and migration or recovery tooling. Normal application startup
requires PostgreSQL and a valid synthetic account manifest. See the
[Week 3 security specification](docs/specs/week-3-authentication-and-tenant-isolation.md)
for session lifecycle, threat model and rollout boundaries.

The factory workflow is governed by
[ADR-002: Software Factory Trust Boundaries and Separation of Duties](docs/adr-002-software-factory-trust-boundaries-and-separation-of-duties.md).
Every agent step keeps its transcript as an artifact for 7 days.
`scripts/run-cost.py --issue N --pr M` totals turns, tokens and cost (API
list-price equivalent) across the implementer, reviews and fix rounds.

## Automated tests

For tests on the host, install Python 3.13 and uv; CI currently pins uv to
`0.13.7`. From the repository root:

```sh
uv sync --locked --group dev
uv run --no-sync pytest
```

Optional targeted runs:

```sh
uv run --no-sync pytest tests/unit
uv run --no-sync pytest tests/integration
```

The default command runs non-Docker tests and reports the disposable PostgreSQL
cases as skipped. The [Week 3 verification procedure](docs/week-3-security-rollout.md#learner-verification)
runs the complete suite. [GitHub Actions CI](.github/workflows/ci.yml) checks the
backend, frontend typecheck, lint, tests and build, and the Orders HTTP client.
Its PostgreSQL job also runs migration, import and reconciliation checks,
security regressions, and the built HTTPS browser flow. The job requires
disposable Docker fixtures and zero skips.

The database volume belongs to the PostgreSQL foundation. Keep the legacy
SQLite source and backup for approved migration and recovery. See the
[Docker build and lifecycle notes](docs/docker.md).

## Security limitations and scope

- Each synthetic account belongs to one tenant. The API derives tenant and role
  from its session and applies tenant predicates to every Orders operation.
  PostgreSQL uses a shared restricted application role. A compromised API or
  stolen application database credential can reach all tenants' rows.
- Session state is process-local. A worker restart revokes all sessions and
  loads account changes. Keep one worker. Sessions use a Secure, HttpOnly,
  SameSite=Strict cookie, and mutations require origin and CSRF checks.
- API documentation and schema metadata are anonymously accessible on the
  loopback HTTPS origin. The deployment is scoped to synthetic single-host use.
- Use synthetic data exclusively. Validation cannot prove that text is fictional.
  Prices are supplied by clients and are not checked against a trusted catalog.
- Updates, deletion, payments, tax, discounts, shipping, inventory reservations,
  and idempotency are outside the current implementation. Concurrent inserts
  can shift offset-based pages between requests.

## Verification evidence

Week 3 acceptance recorded 301 backend and integration tests passed with zero
skips and one known deprecation warning, 163 frontend tests passed, and all 46
independent probes passed. Targeted mutation tests verified rejection of stale
responses across identity changes. The retained rollout verified normal Chrome
TLS, synthetic account permissions, and preservation of the import receipt and
order baseline. See the [rollout runbook](docs/week-3-security-rollout.md).

[Orders API design](docs/orders-api-design.md) records architectural rationale,
but still says implementation awaits approval and includes a planned Docker CI
build check. Use the current implementation and workflow for PostgreSQL application and
CI behaviour.
