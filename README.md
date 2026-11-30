# Northstar Commerce — Week 1

A local learning project implementing an Orders API with Python 3.13, FastAPI,
Pydantic, and SQLite. Create, list, and retrieve synthetic orders through a small
HTTP-to-database application.

**Use synthetic data exclusively and keep the API accessible only on localhost.**
There is no authentication, authorisation, or tenant isolation.

## Developer quickstart

Prerequisites: Git, Docker running (for example, Docker Desktop on macOS), curl,
and a POSIX-compatible shell. The repository is currently private and requires
authorised GitHub access. Building also requires registry and package-index access.

```sh
git clone https://github.com/futuregibbon/northstar-software-factory.git
cd northstar-software-factory

docker build --pull -t northstar-commerce:local .
docker volume create northstar-commerce-data
docker run --detach --name northstar-commerce \
  --publish 127.0.0.1:8000:8000 \
  --mount type=volume,source=northstar-commerce-data,target=/data \
  northstar-commerce:local
```

These commands assume port 8000 is available and no container already uses the
name `northstar-commerce`. Check startup:

```sh
docker logs northstar-commerce
curl --fail --show-error http://127.0.0.1:8000/orders
```

If curl runs before startup completes, review the logs and retry it. A fresh
database returns `{"items":[],"limit":20,"offset":0}`.

Open [FastAPI interactive API documentation](http://127.0.0.1:8000/docs) to
inspect request schemas and try endpoints.

## Local PostgreSQL foundation

The standalone PostgreSQL service supports local database verification. The
Orders API continues to use SQLite. See the [PostgreSQL Docker runbook](docs/docker.md#local-postgresql-foundation)
for credentials, startup, verification and shutdown, and the
[foundation specification](docs/specs/postgresql-foundation.md) for engineering
decisions and acceptance criteria.

## Try the Orders API

Create an order with all required fields:

```sh
curl --fail --show-error --include \
  --request POST http://127.0.0.1:8000/orders \
  --header 'Content-Type: application/json' \
  --data '{
    "tenant_id": "synthetic-tenant-001",
    "customer_reference": "synthetic-customer-001",
    "currency": "GBP",
    "sales_channel": "online",
    "items": [
      {
        "sku": "DEMO-WIDGET",
        "quantity": 2,
        "unit_price_minor": 1250
      }
    ]
  }'
```

The response is `201 Created` with a `Location: /orders/{id}` header, a generated
UUID and UTC timestamp, the stored sales channel, and `total_minor: 2500` (£25.00). Repeating POST creates
another order; idempotency is not implemented.

List orders:

```sh
curl --fail --show-error \
  'http://127.0.0.1:8000/orders?limit=20&offset=0'
```

Retrieve the order by pasting the UUID returned by POST:

```sh
printf 'Paste the order UUID returned by POST: '
read -r ORDER_ID
curl --fail --show-error \
  "http://127.0.0.1:8000/orders/$ORDER_ID"
```

## API contract

| Endpoint | Behaviour |
| --- | --- |
| `POST /orders` | Create an order; return `201` and its location |
| `GET /orders` | Return an `items` array with `limit` and `offset` |
| `GET /orders/{order_id}` | Retrieve an order by UUID; return `404` if absent |

Requests require `tenant_id`, `customer_reference`, `currency: "GBP"`, a
`sales_channel` of `online`, `retail`, or `partner`, and
1–100 items containing `sku`, `quantity`, and `unit_price_minor`. Strings are
trimmed; quantities and prices must be integers; duplicate SKUs and unknown
fields are rejected. IDs, timestamps, and totals are server supplied. Order
responses always include `sales_channel`. Legacy orders return `unknown`. A
missing channel or a create request with `unknown` returns HTTP 422.

Money uses integer minor units: `1250` means £12.50. The server calculates
`total_minor` as the sum of quantity multiplied by unit price.

Listing defaults to `limit=20&offset=0`, accepts limits of 1–100 and nonnegative
offsets, and sorts by creation time descending, then ID ascending. Invalid
requests return `422`; SQLite busy/locked errors return `503`; other SQLite
errors return a generic `500`. See [/docs](http://127.0.0.1:8000/docs) for full
schemas and validation details.

## Architecture

The application uses one FastAPI process and Python's built-in `sqlite3` module,
with direct parameterized SQL and no ORM or external database service.

| File | Responsibility |
| --- | --- |
| [main.py](src/northstar_orders/main.py) | App factory, routes, startup, HTTP error mapping |
| [models.py](src/northstar_orders/models.py) | Pydantic request and response validation |
| [domain.py](src/northstar_orders/domain.py) | Pure integer total calculation |
| [repository.py](src/northstar_orders/repository.py) | SQL and persistence mappings |
| [database.py](src/northstar_orders/database.py) | Connections, schema initialization, and versioned migration |

Orders and line items occupy two tables. Creation is atomic; connections enable
foreign keys and use a five-second lock timeout. Startup creates a fresh
schema or upgrades the supported unversioned schema in a write transaction.
The migration adds the sales channel with a storage default of `unknown` for
historical orders and leaves order and line-item data in place.

Stop legacy services and other SQLite writers before upgrading and take a
consistent backup. The storage default also applies to any legacy SQL insert
that omits the field, so an old writer could create new `unknown` orders.
Upgrade the API and its clients together. Verify startup and reads before
resuming writes. Restore the verified pre-upgrade backup with the old
application if cutover fails before writes resume. Once new writes exist,
prefer a forward fix and preserve a fresh backup before any recovery action.
The old binary cannot safely read the upgraded schema. See the
[sales channel specification](docs/specs/sales-channel-tracking.md) for the
upgrade, compatibility, and rollback details.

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

Tests cover validation, totals, persistence, pagination, transactions, database
constraints, storage failures, and the absence of tenant isolation. Integration
tests use temporary SQLite files and FastAPI's test client; no running API or
Docker container is required. The production image excludes tests and development
dependencies.

[GitHub Actions CI](.github/workflows/ci.yml) runs locked dependency installation
and Python tests on pushes and pull requests. It does not build Docker images.

## Persistence and container lifecycle

Docker stores the database at `/data/synthetic-orders.sqlite3` in the named volume
`northstar-commerce-data`. The image runs as non-root UID/GID `10001:10001`.
Existing host SQLite files are excluded from the image and are not imported.

Stop and restart the existing container:

```sh
docker stop northstar-commerce
docker start northstar-commerce
```

To replace the container while retaining its database:

```sh
docker stop northstar-commerce
docker rm northstar-commerce
```

Repeat the quickstart's `docker run` command with the same named volume. Do not
remove the volume if you want to retain its data. See [Docker documentation](docs/docker.md)
for cleanup, volume permissions, and build details.

Outside Docker, `NORTHSTAR_DATABASE_PATH` configures the database path and defaults
to `./synthetic-orders.sqlite3`. The parent directory must already exist and be
writable. Python dependencies are locked, but mutable upstream image tags mean
Docker builds are not bit-for-bit reproducible.

## Security limitations and scope

- **`tenant_id` is untrusted metadata, not authentication, authorisation, or tenant
  isolation.** Callers can supply any valid tenant string. Both GET endpoints can
  expose orders regardless of tenant metadata; an order UUID is not an access control.
- This API is not production-ready and must not be exposed to untrusted networks.
- Keep the host binding at `127.0.0.1`. Uvicorn listens on `0.0.0.0` inside the
  container, but the quickstart publishes it only on host loopback.
- Use synthetic data exclusively. Validation cannot prove that text is fictional.
  Prices are supplied by clients and are not checked against a trusted catalog.
- Updates, deletion, payments, tax, discounts, shipping, inventory reservations,
  and idempotency are outside the current implementation. SQLite serializes
  writes, and concurrent inserts can shift offset-based pages.

## Verification history and documentation status

Historical learner verification reports a successful local Docker build and API
operation, named-volume persistence across container replacement, and successful
GitHub Actions CI for commit `efd54e6` (reported duration: 19 seconds). These are
learner-reported historical results, not results independently reproduced during
this README update or a guarantee about the current checkout.

[Orders API design](docs/orders-api-design.md) records architectural rationale,
but still says implementation awaits approval and includes a planned Docker CI
build check. Application code already exists, and the current workflow runs
Python tests only. That historical document has not been rewritten; use the
implementation and current workflow as the source of truth.
