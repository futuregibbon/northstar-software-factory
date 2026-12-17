from copy import deepcopy
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import pytest
from pydantic import ValidationError

from northstar_orders.models import OrderCreate, OrderItem, OrderListResponse, OrderResponse


@pytest.fixture
def payload():
    return {
        "tenant_id": "synthetic-tenant-001",
        "customer_reference": "synthetic-customer-001",
        "currency": "GBP",
        "sales_channel": "online",
        "items": [{"sku": "DEMO-WIDGET", "quantity": 2, "unit_price_minor": 1250}],
    }


@pytest.mark.parametrize("field", ["tenant_id", "customer_reference", "currency", "items", "sales_channel"])
def test_missing_order_fields(payload, field):
    del payload[field]
    with pytest.raises(ValidationError):
        OrderCreate.model_validate(payload)


@pytest.mark.parametrize("field", ["tenant_id", "customer_reference"])
@pytest.mark.parametrize("value", ["", "   ", "x" * 101, None, 123, True])
def test_invalid_references(payload, field, value):
    payload[field] = value
    with pytest.raises(ValidationError):
        OrderCreate.model_validate(payload)


def test_trim_strings_without_mutating_payload(payload):
    payload["tenant_id"] = " synthetic-tenant-001 "
    payload["customer_reference"] = " synthetic-customer-001 "
    payload["items"][0]["sku"] = " DEMO-WIDGET "
    original = deepcopy(payload)
    order = OrderCreate.model_validate(payload)
    assert order.tenant_id == "synthetic-tenant-001"
    assert order.customer_reference == "synthetic-customer-001"
    assert order.items[0].sku == "DEMO-WIDGET"
    assert payload == original


@pytest.mark.parametrize("value", ["USD", "gbp", None, 123])
def test_invalid_currency(payload, value):
    payload["currency"] = value
    with pytest.raises(ValidationError):
        OrderCreate.model_validate(payload)


@pytest.mark.parametrize("value", [[], None, [{"sku": str(i), "quantity": 1, "unit_price_minor": 0} for i in range(101)]])
def test_invalid_items(payload, value):
    payload["items"] = value
    with pytest.raises(ValidationError):
        OrderCreate.model_validate(payload)


@pytest.mark.parametrize("field,values", [
    ("sku", ["", " ", "x" * 65, None, 12]),
    ("quantity", [0, -1, 10_001, True, False, 1.0, 1.5, "2", None]),
    ("unit_price_minor", [-1, 100_000_001, True, False, 1.0, 1.5, "1250", None]),
])
def test_invalid_item_fields(payload, field, values):
    for value in values:
        item = {**payload["items"][0], field: value}
        with pytest.raises(ValidationError):
            OrderItem.model_validate(item)


@pytest.mark.parametrize("field", ["sku", "quantity", "unit_price_minor"])
def test_missing_item_fields(payload, field):
    del payload["items"][0][field]
    with pytest.raises(ValidationError):
        OrderCreate.model_validate(payload)


@pytest.mark.parametrize("field", ["id", "created_at", "total_minor", "unexpected"])
def test_reject_unknown_request_fields(payload, field):
    payload[field] = "client supplied"
    with pytest.raises(ValidationError):
        OrderCreate.model_validate(payload)


def test_reject_unknown_item_field(payload):
    payload["items"][0]["unexpected"] = 1
    with pytest.raises(ValidationError):
        OrderCreate.model_validate(payload)


@pytest.mark.parametrize("sku", ["DEMO-WIDGET", " DEMO-WIDGET "])
def test_duplicate_skus(payload, sku):
    payload["items"].append({"sku": sku, "quantity": 1, "unit_price_minor": 0})
    with pytest.raises(ValidationError, match="Duplicate SKUs"):
        OrderCreate.model_validate(payload)


def test_valid_boundaries(payload):
    payload.update(tenant_id="t" * 100, customer_reference="c" * 100)
    payload["items"] = [{"sku": str(i).zfill(64), "quantity": 10_000,
                         "unit_price_minor": 100_000_000} for i in range(100)]
    assert len(OrderCreate.model_validate(payload).items) == 100
    assert OrderItem(sku="x", quantity=1, unit_price_minor=0).unit_price_minor == 0


@pytest.fixture
def response_payload(payload):
    return {**payload, "id": "bc55690e-a8ea-4539-8cc1-84f3ae91f9cc",
            "total_minor": 2500, "created_at": "2026-11-11T10:00:00Z"}


def test_response_and_list(response_payload):
    order = OrderResponse.model_validate(response_payload)
    assert isinstance(order.id, UUID)
    assert order.created_at.tzinfo == UTC
    assert order.total_minor == 2500
    assert OrderResponse.model_validate_json(order.model_dump_json()) == order
    assert OrderListResponse(items=[order]).items == [order]
    assert OrderListResponse(items=[]).model_dump() == {"items": [], "limit": 20, "offset": 0, "has_more": False, "next_cursor": None}


@pytest.mark.parametrize("field", ["id", "total_minor", "created_at", "sales_channel"])
def test_response_requires_server_fields(response_payload, field):
    del response_payload[field]
    with pytest.raises(ValidationError):
        OrderResponse.model_validate(response_payload)


@pytest.mark.parametrize("field,value", [("id", "invalid"), ("total_minor", -1),
    ("total_minor", True), ("total_minor", 2.5), ("created_at", datetime(2026, 11, 11))])
def test_invalid_response_fields(response_payload, field, value):
    response_payload[field] = value
    with pytest.raises(ValidationError):
        OrderResponse.model_validate(response_payload)


def test_response_normalizes_timestamp_to_utc(response_payload):
    response_payload["created_at"] = datetime(2026, 11, 11, 12, tzinfo=timezone(timedelta(hours=2)))
    assert OrderResponse.model_validate(response_payload).created_at == datetime(2026, 11, 11, 10, tzinfo=UTC)


@pytest.mark.parametrize("field,value", [("limit", 0), ("limit", 101), ("limit", True), ("offset", -1), ("offset", 1.5)])
def test_invalid_list_bounds(field, value):
    with pytest.raises(ValidationError):
        OrderListResponse.model_validate({"items": [], field: value})


@pytest.mark.parametrize("channel", ["online", "retail", "partner"])
def test_known_sales_channels(payload, channel):
    payload["sales_channel"] = channel
    assert OrderCreate.model_validate(payload).sales_channel == channel


@pytest.mark.parametrize("value", [None, "", "unknown", "Unknown", "Online", " online ", "other", 1, True])
def test_create_rejects_invalid_sales_channels(payload, value):
    payload["sales_channel"] = value
    with pytest.raises(ValidationError) as error:
        OrderCreate.model_validate(payload)
    assert error.value.errors()[0]["loc"] == ("sales_channel",)


@pytest.mark.parametrize("channel", ["online", "retail", "partner", "unknown"])
def test_response_preserves_sales_channels(response_payload, channel):
    response_payload["sales_channel"] = channel
    assert OrderResponse.model_validate(response_payload).model_dump()["sales_channel"] == channel


@pytest.mark.parametrize("channel", ["Unknown", "other", None])
def test_response_rejects_invalid_sales_channels(response_payload, channel):
    response_payload["sales_channel"] = channel
    with pytest.raises(ValidationError) as error:
        OrderResponse.model_validate(response_payload)
    assert error.value.errors()[0]["loc"] == ("sales_channel",)
