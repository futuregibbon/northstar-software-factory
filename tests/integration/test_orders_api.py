"""HTTP integration tests with synthetic data and isolated SQLite files."""

from datetime import datetime
import importlib
import sqlite3
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest

from northstar_orders.database import connect
from northstar_orders.main import create_app
from northstar_orders.postgresql.runtime import StartupError


@pytest.fixture
def database_path(tmp_path):
    return tmp_path / "synthetic-orders.sqlite3"


@pytest.fixture
def client(database_path):
    with TestClient(create_app(database_path), raise_server_exceptions=False) as client:
        yield client


@pytest.fixture
def payload():
    return {
        "tenant_id": " synthetic-tenant-001 ",
        "customer_reference": "synthetic-customer-001",
        "currency": "GBP",
        "sales_channel": "online",
        "items": [
            {"sku": "DEMO-Z", "quantity": 2, "unit_price_minor": 1250},
            {"sku": "DEMO-A", "quantity": 3, "unit_price_minor": 99},
            {"sku": "DEMO-FREE", "quantity": 1, "unit_price_minor": 0},
        ],
    }


def test_list_orders_openapi_contract():
    schema = create_app().openapi()
    operation = schema["paths"]["/orders"]["get"]
    parameters = {
        parameter["name"]: {
            key: value for key, value in parameter["schema"].items() if key != "title"
        }
        for parameter in operation["parameters"]
        if parameter["in"] == "query" and not parameter["required"]
    }
    limit = {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}
    offset = {"type": "integer", "minimum": 0, "default": 0}
    reference = parameters.pop("customer_reference")
    assert {option.get("type") for option in reference["anyOf"]} == {"string", "null"}
    assert reference["anyOf"][0]["maxLength"] == 100
    channel = parameters.pop("sales_channel")
    assert {option.get("type") for option in channel["anyOf"]} == {"string", "null"}
    assert channel["anyOf"][0]["enum"] == ["online", "retail", "partner", "unknown"]
    cursor = parameters.pop("cursor", None)  # keyset paging exists on the PostgreSQL path only
    assert cursor is None or {option.get("type") for option in cursor["anyOf"]} == {"string", "null"}
    assert parameters == {"limit": limit, "offset": offset}
    assert "422" in operation["responses"]
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/OrderListResponse"
    }

    schemas = schema["components"]["schemas"]
    reference = {"type": "string", "minLength": 1, "maxLength": 100}
    expected_fields = {
        "OrderListResponse": {
            "items": {"type": "array", "items": {"$ref": "#/components/schemas/OrderResponse"}},
            "limit": limit,
            "offset": offset,
        },
        "OrderResponse": {
            "id": {"type": "string", "format": "uuid"},
            "tenant_id": reference,
            "customer_reference": reference,
            "currency": {"type": "string", "const": "GBP"},
            "sales_channel": {"type": "string", "enum": ["online", "retail", "partner", "unknown"]},
            "items": {
                "type": "array",
                "items": {"$ref": "#/components/schemas/OrderItem"},
                "minItems": 1,
                "maxItems": 100,
            },
            "total_minor": {"type": "integer", "minimum": 0},
            "created_at": {"type": "string", "format": "date-time"},
        },
        "OrderItem": {
            "sku": {"type": "string", "minLength": 1, "maxLength": 64},
            "quantity": {"type": "integer", "minimum": 1, "maximum": 10_000},
            "unit_price_minor": {"type": "integer", "minimum": 0, "maximum": 100_000_000},
        },
    }
    for name, fields in expected_fields.items():
        model = schemas[name]
        # Pagination fields have schema defaults and are covered by HTTP tests below.
        required = {"items"} if name == "OrderListResponse" else fields.keys()
        assert set(required) <= set(model["required"])
        for field, expected in fields.items():
            actual = model["properties"][field]
            assert {key: value for key, value in actual.items() if key != "title"} == expected


@pytest.mark.parametrize("channel", ["online", "retail", "partner"])
def test_round_trip_and_persistence(client, payload, database_path, channel):
    payload["sales_channel"] = channel
    response = client.post("/orders", json=payload)
    assert response.status_code == 201
    order = response.json()
    assert str(UUID(order["id"])) == order["id"]
    assert datetime.fromisoformat(order["created_at"]).utcoffset().total_seconds() == 0
    assert order["total_minor"] == 2797
    assert order["tenant_id"] == "synthetic-tenant-001"
    assert order["sales_channel"] == channel
    assert order["items"] == payload["items"]
    assert response.headers["location"] == f'/orders/{order["id"]}'
    assert client.get(response.headers["location"]).json() == order
    assert client.get("/orders").json() == {"items": [order], "limit": 20, "offset": 0, "has_more": False, "next_cursor": None}
    with TestClient(create_app(database_path)) as reopened:
        assert reopened.get(response.headers["location"]).json() == order


def test_empty_and_missing(client):
    assert client.get("/orders").json() == {"items": [], "limit": 20, "offset": 0, "has_more": False, "next_cursor": None}
    response = client.get(f"/orders/{uuid4()}")
    assert response.status_code == 404
    assert response.json() == {"detail": "Order not found"}
    assert client.get("/orders/not-a-uuid").status_code == 422


def test_pagination_and_untrusted_tenants(client, payload, database_path):
    orders = []
    for tenant in ["synthetic-001", "synthetic-002", "synthetic'); DROP TABLE orders; --"]:
        orders.append(client.post("/orders", json={**payload, "tenant_id": tenant}).json())
    with connect(database_path) as connection:
        connection.execute("UPDATE orders SET created_at = ?", ("2026-11-11T10:00:00+00:00",))
        connection.execute("UPDATE orders SET created_at = ? WHERE id = ?",
                           ("2026-11-12T10:00:00+00:00", orders[0]["id"]))
    expected = [orders[0]["id"]] + sorted(order["id"] for order in orders[1:])
    assert [order["id"] for order in client.get("/orders").json()["items"]] == expected
    page = client.get("/orders?limit=1&offset=1").json()
    assert (page["limit"], page["offset"]) == (1, 1)
    assert [order["id"] for order in page["items"]] == expected[1:2]
    assert len(client.get("/orders?limit=100").json()["items"]) == 3
    assert client.get("/orders?offset=100").json()["items"] == []
    for order in orders:
        assert client.get(f'/orders/{order["id"]}').json()["tenant_id"] == order["tenant_id"]


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "offset=-1", "limit=true",
                                       "offset=1.5", "limit=abc"])
def test_invalid_pagination(client, query):
    assert client.get(f"/orders?{query}").status_code == 422


@pytest.mark.parametrize("change", [
    {"tenant_id": None}, {"tenant_id": " "}, {"tenant_id": 123},
    {"currency": "USD"}, {"items": []}, {"total_minor": 0},
    {"id": str(uuid4())}, {"created_at": "2026-11-11T10:00:00Z"},
])
def test_invalid_order(client, payload, change):
    assert client.post("/orders", json={**payload, **change}).status_code == 422
    assert client.get("/orders").json()["items"] == []


@pytest.mark.parametrize("field,value", [("quantity", True), ("quantity", "2"),
    ("quantity", 0), ("unit_price_minor", -1), ("unit_price_minor", 1.5),
    ("unexpected", 1)])
def test_invalid_item(client, payload, field, value):
    payload["items"][0][field] = value
    assert client.post("/orders", json=payload).status_code == 422
    assert client.get("/orders").json()["items"] == []


def test_missing_fields_duplicates_and_malformed_json(client, payload):
    for field in payload:
        assert client.post("/orders", json={k: v for k, v in payload.items() if k != field}).status_code == 422
    payload["items"].append({**payload["items"][0], "sku": " DEMO-Z "})
    assert client.post("/orders", json=payload).status_code == 422
    assert client.post("/orders", content="{", headers={"Content-Type": "application/json"}).status_code == 422
    assert client.get("/orders").json()["items"] == []


@pytest.mark.parametrize(("field", "location"), [
    ("tenant_id", ["body", "tenant_id"]),
    ("customer_reference", ["body", "customer_reference"]),
    ("sku", ["body", "items", 0, "sku"]),
])
def test_embedded_nul_returns_validation_error_without_writing(client, payload, field, location):
    target = payload["items"][0] if field == "sku" else payload
    target[field] = "synthetic\x00text"
    response = client.post("/orders", json=payload)
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == location
    assert client.get("/orders").json()["items"] == []


def test_failed_insert_rolls_back_and_hides_details(client, payload, database_path):
    existing = client.post("/orders", json=payload).json()
    with connect(database_path) as connection:
        connection.execute("""CREATE TRIGGER synthetic_failure BEFORE INSERT ON order_items
            WHEN NEW.sku = 'DEMO-A' BEGIN SELECT RAISE(ABORT, 'private SQL failure'); END""")
    response = client.post("/orders", json=payload)
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert client.get("/orders").json()["items"] == [existing]
    with connect(database_path) as connection:
        assert connection.execute("SELECT count(*) FROM order_items").fetchone()[0] == 3


def test_real_database_lock_returns_503(client, payload, database_path):
    with sqlite3.connect(database_path, isolation_level=None) as locking:
        locking.execute("BEGIN IMMEDIATE")
        try:
            response = client.post("/orders", json=payload)
        finally:
            locking.rollback()
    assert response.status_code == 503
    assert response.json() == {"detail": "Order storage temporarily unavailable"}
    assert client.get("/orders").json()["items"] == []


def test_extended_locked_code_returns_503(client, monkeypatch):
    from northstar_orders.repository import OrderRepository

    def locked(self, limit=20, offset=0, sales_channel=None, customer_reference=None):
        error = sqlite3.OperationalError("private path and SQL")
        error.sqlite_errorcode = sqlite3.SQLITE_LOCKED | (1 << 8)
        raise error

    monkeypatch.setattr(OrderRepository, "list", locked)
    response = client.get("/orders")
    assert response.status_code == 503
    assert response.json() == {"detail": "Order storage temporarily unavailable"}


def test_configuration_and_startup_only_initialization(tmp_path, monkeypatch):
    module = importlib.import_module("northstar_orders.main")
    monkeypatch.chdir(tmp_path)
    for key in ("HOST", "PORT", "DATABASE", "TARGET_ID", "PASSWORD_FILE"):
        monkeypatch.delenv(f"NORTHSTAR_PG_{key}", raising=False)
    env_path = tmp_path / "env.sqlite3"
    monkeypatch.setenv("NORTHSTAR_DATABASE_PATH", str(env_path))
    importlib.reload(module)
    default_path = tmp_path / "synthetic-orders.sqlite3"
    assert not default_path.exists()
    with pytest.raises(StartupError):
        with TestClient(module.app):
            pytest.fail("Normal startup must require PostgreSQL configuration")
    assert not default_path.exists() and not env_path.exists()
    explicit_path = tmp_path / "explicit.sqlite3"
    app = module.create_app(explicit_path)
    assert not explicit_path.exists()
    with TestClient(app):
        assert explicit_path.exists()


def test_unusable_path_fails_startup(tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        with TestClient(create_app(tmp_path / "missing" / "orders.sqlite3")):
            pytest.fail("Startup should fail")


def test_create_order_openapi_sales_channel_contract():
    schema = create_app().openapi()
    operation = schema["paths"]["/orders"]["post"]
    assert operation["requestBody"]["required"] is True
    assert operation["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/AuthenticatedOrderCreate"
    }
    assert operation["responses"]["201"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/OrderResponse"
    }
    assert "422" in operation["responses"]

    model = schema["components"]["schemas"]["AuthenticatedOrderCreate"]
    assert "tenant_id" not in model["properties"]
    assert "sales_channel" in model["required"]
    channel = model["properties"]["sales_channel"]
    assert channel["type"] == "string"
    assert channel["enum"] == ["online", "retail", "partner"]
    assert "default" not in channel


@pytest.mark.parametrize("change", [
    {}, {"sales_channel": None}, {"sales_channel": ""}, {"sales_channel": "unknown"},
    {"sales_channel": "Unknown"}, {"sales_channel": "Online"}, {"sales_channel": " online "},
    {"sales_channel": "other"}, {"sales_channel": 1},
])
def test_invalid_sales_channel_returns_fastapi_detail_without_writing(client, payload, database_path, change):
    payload.pop("sales_channel")
    response = client.post("/orders", json={**payload, **change})
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert len(detail) == 1
    assert detail[0]["loc"] == ["body", "sales_channel"]
    assert detail[0]["type"] == ("literal_error" if change else "missing")
    assert client.get("/orders").json()["items"] == []
    with connect(database_path) as connection:
        assert connection.execute("SELECT count(*) FROM order_items").fetchone()[0] == 0


def test_customer_reference_filter(client, payload):
    """Exact, case-sensitive match; ANDs with sales_channel; filters before paging."""
    orders = [("ACME-001", "partner"), ("ACME-001", "online"), ("acme-001", "partner"),
              ("ACME-001", "partner"), ("BETA-002", "partner"), ("ACME-001", "retail")]
    for reference, channel in orders:
        assert client.post("/orders", json={**payload, "customer_reference": reference,
                                             "sales_channel": channel}).status_code == 201

    def listed(**params):
        response = client.get("/orders", params=params)
        assert response.status_code == 200
        return response.json()

    acme = listed(customer_reference="ACME-001")["items"]
    assert len(acme) == 4 and {o["customer_reference"] for o in acme} == {"ACME-001"}
    assert len(listed(customer_reference="  ACME-001 ")["items"]) == 4  # trimmed like on create
    assert len(listed(customer_reference="acme-001")["items"]) == 1  # case-sensitive
    assert listed(customer_reference="NOBODY")["items"] == []

    both = listed(customer_reference="ACME-001", sales_channel="partner")["items"]
    assert len(both) == 2
    assert {(o["customer_reference"], o["sales_channel"]) for o in both} == {("ACME-001", "partner")}

    first = listed(customer_reference="ACME-001", limit=3)
    assert len(first["items"]) == 3 and first["has_more"] is True
    last = listed(customer_reference="ACME-001", limit=3, offset=3)
    assert len(last["items"]) == 1 and last["has_more"] is False


@pytest.mark.parametrize("reference", ["", "   ", "x" * 101, "bad\x00ref"])
def test_invalid_customer_reference_filter(client, reference):
    assert client.get("/orders", params={"customer_reference": reference}).status_code == 422
