# Orders API architecture proposal

**Status: Revised draft awaiting human approval. ADR-001 is recorded below; implementation is not yet approved.**

Implementation must wait for architecture approval.

The proposed Week 1 architecture is a single FastAPI application using Python 3.13, Pydantic validation, and Python’s built-in `sqlite3` module. Keep business rules separate from SQL, with no ORM, background workers, or additional service framework.

## Architecture decision ADR-001

Use Python’s built-in `sqlite3` library and direct, parameterized SQL. Do not introduce an ORM. The rationale and ownership trade-offs are documented in section 4.

## 1. Minimal order data model

An order contains one or more line items. All examples, fixtures, and manually entered data must be synthetic.

| Order field | Python type | Rules |
|---|---|---|
| `id` | `UUID` | Server generated |
| `tenant_id` | `str` | Required synthetic identifier; trimmed, 1–100 characters; untrusted client input |
| `customer_reference` | `str` | Trimmed, 1–100 characters |
| `currency` | `Literal["GBP"]` | Required; GBP only initially |
| `sales_channel` | Request and response `Literal` types | Required. Create accepts `online`, `retail`, or `partner`. Responses also accept legacy `unknown`. |
| `items` | `list[OrderItem]` | 1–100 items |
| `total_minor` | `int` | Server calculated |
| `created_at` | timezone-aware `datetime` | Server generated, UTC |

| Item field | Python type | Rules |
|---|---|---|
| `sku` | `str` | Trimmed, 1–64 characters |
| `quantity` | `int` | Strict integer, 1–10,000 |
| `unit_price_minor` | `int` | Strict integer, 0–100,000,000 |

Money uses integer minor units: `1250` means £12.50. This avoids floating-point rounding errors. The total is:

```text
sum(quantity × unit_price_minor)
```

Separate request and response models prevent clients from setting IDs, timestamps, or totals. Reject unknown request fields and duplicate SKUs within an order to avoid ambiguous line items.

`tenant_id` is metadata only for Week 1. It is untrusted client input and establishes no identity or access rights. Do not implement authentication, authorization, tenant filtering, or tenant isolation. Both GET endpoints can return orders regardless of tenant metadata. The service must remain local-only, bound to loopback, and use synthetic data only.

An order status is unnecessary until there is a workflow that changes it.

## 2. Endpoints and HTTP behavior

### POST /orders

Request:

```json
{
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
}
```

Response: **201 Created**, with `Location: /orders/{id}`.

```json
{
  "id": "bc55690e-a8ea-4539-8cc1-84f3ae91f9cc",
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
  ],
  "total_minor": 2500,
  "created_at": "2026-11-11T10:00:00Z"
}
```

### GET /orders?limit=20&offset=0

Response: **200 OK**.

```json
{
  "items": [
    {
      "id": "bc55690e-a8ea-4539-8cc1-84f3ae91f9cc",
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
      ],
      "total_minor": 2500,
      "created_at": "2026-11-11T10:00:00Z"
    }
  ],
  "limit": 20,
  "offset": 0
}
```

The default limit is 20, with an allowed range of 1–100. Offset must be nonnegative. Sort by `created_at` descending, then `id` for deterministic ordering. An empty database returns an empty `items` array.

### GET /orders/{order_id}

Returns **200 OK** with the same order representation as creation. Both GET
endpoints return `sales_channel: "unknown"` for legacy orders. Missing or
unsupported create values, including `unknown`, produce 422 with a validation
entry at `["body", "sales_channel"]`. Older writers must upgrade their payloads.

### Error responses

| Error condition | Status | Response |
|---|---|---|
| Invalid body, UUID, or pagination | `422` | FastAPI validation details identifying the field |
| Valid UUID with no matching order | `404` | `{"detail": "Order not found"}` |
| Database remains locked after its timeout | `503` | `{"detail": "Order storage temporarily unavailable"}` |
| Unexpected application or storage failure | `500` | Generic message; internal details logged |

Use FastAPI’s existing validation error format instead of inventing a separate error framework.

## 3. Project structure and dependency management

```text
pyproject.toml
uv.lock
.python-version
README.md
src/
  northstar_orders/
    __init__.py
    main.py          # App factory, routes, HTTP error mapping
    models.py        # Pydantic request/response models and validation
    domain.py        # Pure Python order total calculation
    database.py      # Connections and schema initialization
    repository.py    # SQL for creating and retrieving orders
tests/
  unit/
    test_models.py
    test_domain.py
  integration/
    test_orders_api.py
    test_repository.py
```

Declare Python 3.13 in project metadata and `.python-version`.

Use `uv`, `pyproject.toml`, and a committed lockfile for repeatable local, Docker, and CI environments.

- Runtime dependencies: `fastapi`, `uvicorn`.
- Development dependencies: `pytest`, `httpx`.
- SQLite is included with Python.

A small pure Python function, `calculate_total_minor`, in `domain.py` sums quantity multiplied by unit price for validated items. It has no HTTP, database, or Pydantic dependency and performs no I/O or mutation. Request validation remains in Pydantic models; SQL and persistence mappings remain in `repository.py`. The create route calls the domain function before passing the calculated total to the repository.

An application factory accepts the database path for isolated tests. FastAPI dependencies provide repository access. Add a service layer only when business logic warrants it.

## 4. SQLite persistence

Use two tables:

- `orders`: ID, `tenant_id TEXT NOT NULL` (trimmed length 1–100 enforced with a CHECK constraint), customer reference, currency, total, creation timestamp, and sales channel. The tenant identifier is stored as metadata with no tenant foreign key or access-control semantics.
- `order_items`: order ID, line position, SKU, quantity, unit price.

Store UUIDs and UTC timestamps as text, and money as integers. Apply foreign keys and database constraints for essential invariants.

Persistence rules:

- Open and close a connection for each repository operation.
- Enable foreign keys on every connection.
- Use parameterized SQL.
- Insert an order and its items in one transaction.
- Set a short busy timeout, such as five seconds.
- Initialize the schema at startup and fail startup if storage is unusable.
- Configure the database path through an environment variable.

Listing uses two bounded queries: one for the selected orders and one for their items, avoiding one query per order.

Under ADR-001, direct `sqlite3` avoids an extra runtime dependency and ORM configuration while keeping SQL, constraints, and transaction boundaries visible to a learner. The small number of queries makes this a manageable choice for Week 1. Two tables make relational integrity explicit without introducing ORM concepts.

The trade-off is that we own SQL statements, row-to-model mappings, type conversion, query efficiency, and schema evolution ourselves. Changes to fields such as `tenant_id` must be reflected consistently in inserts, selects, mappings, and tests. Parameterized values prevent client input from being interpreted as SQL; they do not provide authentication or tenant isolation. Repository integration tests protect these mappings and transaction behavior.

Start with a single application process and SQLite’s default journal mode. WAL and additional concurrency tuning can wait for evidence that they are needed.

Startup selects the schema path under `BEGIN IMMEDIATE`. A fresh database
gets version 1, and the supported unversioned schema is upgraded with
`ALTER TABLE … ADD COLUMN`. The schema and version marker commit together.
Startup rejects mismatched or unsupported schemas. Stop old writers before
upgrade because omitted SQL values receive the storage default of `unknown`.
See the [sales channel specification](specs/sales-channel-tracking.md) for
compatibility, backup, and rollback.

## 5. Testing strategy

### Unit tests

Cover validation and calculations without HTTP or persistence:

- Missing fields, blank strings, and unknown fields, including missing, blank, non-string, or oversized `tenant_id` values and trimming valid synthetic tenant identifiers.
- Empty or oversized item lists.
- Invalid quantities, prices, and duplicate SKUs.
- Booleans and fractional values rejected for integer fields.
- Test `calculate_total_minor` directly in `test_domain.py` with plain Python inputs: exact totals, including zero-priced and multiple items, and no input mutation. Keep Pydantic validation tests in `test_models.py`.

### Integration tests

Use real SQLite files in pytest temporary directories and FastAPI’s test client:

- Create, list, and retrieve an order.
- Verify status codes, `Location`, generated fields, and totals.
- Verify synthetic `tenant_id` values survive create, list, retrieve, and database reopening; omitted or invalid tenant metadata returns `422`.
- Verify orders with different synthetic tenant identifiers appear in the same list and can be retrieved by ID, documenting that Week 1 has no tenant isolation.
- Verify the database rejects a null or blank tenant identifier and parameterized SQL round-trips SQL-like tenant text as literal data.
- Empty lists, deterministic ordering, and pagination boundaries.
- Missing orders return `404`; invalid requests return `422`.
- Orders persist when a second app instance opens the same database.
- Failed item insertion rolls back the entire order.
- A controlled database lock produces `503`.

Each test receives an isolated database. Real files avoid the connection-lifetime surprises of SQLite in-memory databases. No external services or real customer data are required.

## 6. Trade-offs, assumptions, and failure modes

- **Local-only learning scope:** authentication, authorization, and tenant isolation are deferred. `tenant_id` is untrusted metadata that clients can spoof; it must never be treated as proof of tenant membership. List and retrieve endpoints expose all stored orders to local callers. The service must remain bound to loopback; public or multi-customer use requires a separate approved design.
- **Manual SQL and mappings:** direct `sqlite3` means field additions can be omitted from SQL or response mappings. Keep persistence logic in the repository and verify complete round-trips with integration tests.
- **Client-supplied prices:** acceptable for this experiment; production pricing would normally come from a trusted catalog or pricing service.
- **Synthetic data:** enforced through working practices and fixtures; validation cannot prove arbitrary text is fictional.
- **Write concurrency:** SQLite serializes writes, so sustained contention may require a different database or deployment model.
- **Duplicate submissions:** retrying a successful POST can create another order; idempotency is deferred.
- **Pagination:** concurrent inserts can shift offset-based pages.
- **Storage failures:** permissions, full disks, and corruption must produce clear failures without exposing SQL, filesystem details, or other internal information.
- **Docker persistence and exposure:** the database needs a writable mounted volume to survive container replacement. Publish any container port only on host loopback (for example, `127.0.0.1`); the application may bind within the container as needed, but the service must remain local-only.
- **Deferred features:** tax, discounts, shipping, inventory reservations, updates, and deletion.

## 7. Staged implementation plan

| Stage | Deliverable | Verifiable acceptance criteria |
|---|---|---|
| 1. Foundation and models | Python 3.13 project, locked dependencies, validation models | Locked environment installs; model validation tests (including required synthetic tenant metadata) and pure domain calculation tests pass |
| 2. Persistence | Schema, connections, and transactional repository | SQLite round-trip (including tenant metadata), rollback, constraint, parameterized SQL, and persistence tests pass; no ORM is introduced |
| 3. HTTP API | Three endpoints, pagination, error handling | API integration tests pass, including tenant metadata validation and absence of tenant isolation; generated OpenAPI describes the contract |
| 4. Documentation | Setup instructions and synthetic examples | A learner can follow the README to create, list, and retrieve orders using synthetic tenant metadata; documentation explains untrusted tenant input and local-only operation |
| 5. Docker | Python 3.13 image and persistent volume instructions | API runs in a container exposed only on host loopback; data survives container replacement using the same volume |
| 6. GitHub Actions | Locked installation and pytest on Python 3.13, plus an image build check | Workflow passes on pushes and pull requests |

Each stage should leave a small, understandable change with passing relevant tests. Docker and CI follow working application behavior within this increment.

## Why this is appropriate for Week 1

This architecture covers the complete HTTP-to-database flow with few dependencies and explicit, readable code. It exercises HTTP, validation, persistence, and testing while keeping the entire request flow easy for a learner to follow. Each stage produces a small, verifiable change.

Implementation remains pending architecture approval.
