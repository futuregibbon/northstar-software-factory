"""Order validation. Tenant metadata establishes no identity or access rights."""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

def reject_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("Embedded NUL is not allowed")
    return value


Reference = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=100),
    AfterValidator(reject_nul),
]
Sku = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=64),
    AfterValidator(reject_nul),
]


class OrderItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: Sku
    quantity: Annotated[int, Field(strict=True, ge=1, le=10_000)]
    unit_price_minor: Annotated[int, Field(strict=True, ge=0, le=100_000_000)]


CreateSalesChannel = Literal["online", "retail", "partner"]
SalesChannel = Literal[CreateSalesChannel, "unknown"]


class OrderContent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_reference: Reference
    currency: Literal["GBP"]
    items: Annotated[list[OrderItem], Field(min_length=1, max_length=100)]

    @field_validator("items")
    @classmethod
    def unique_skus(cls, items: list[OrderItem]) -> list[OrderItem]:
        if len({item.sku for item in items}) != len(items):
            raise ValueError("Duplicate SKUs are not allowed")
        return items


class OrderFields(OrderContent):
    tenant_id: Reference


class AuthenticatedOrderCreate(OrderContent):
    sales_channel: CreateSalesChannel


class OrderCreate(OrderFields):
    sales_channel: CreateSalesChannel


class OrderResponse(OrderFields):
    """Server-provided fields are required; request models cannot accept them."""

    sales_channel: SalesChannel
    id: UUID
    total_minor: Annotated[int, Field(strict=True, ge=0)]
    created_at: AwareDatetime

    @field_validator("created_at")
    @classmethod
    def utc_timestamp(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class OrderListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[OrderResponse]
    limit: Annotated[int, Field(strict=True, ge=1, le=100)] = 20
    offset: Annotated[int, Field(strict=True, ge=0)] = 0
    has_more: bool = False
    next_cursor: str | None = None
