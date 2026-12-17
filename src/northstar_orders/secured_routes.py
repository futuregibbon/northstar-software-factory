"""HTTP boundary for authenticated Orders requests."""

from asyncio import timeout
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from northstar_orders.auth import (
    COOKIE, LOGIN_BODY_BYTES, SESSION_SECONDS, Credentials, LoginLimited, Principal, Session, csrf_matches,
)
from northstar_orders.cursors import InvalidCursor
from northstar_orders.domain import calculate_total_minor
from northstar_orders.models import AuthenticatedOrderCreate, OrderListResponse, OrderResponse, Reference, SalesChannel
from northstar_orders.postgresql.orders import PostgreSQLOrderRepository

router = APIRouter()


class Page(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)
    sales_channel: SalesChannel | None = None
    customer_reference: Reference | None = None
    cursor: str | None = None


def check_origin(request: Request) -> None:
    if request.headers.getlist("origin") != [request.app.state.authentication.origin]:
        raise HTTPException(403, "Request origin refused")


def current_session(request: Request) -> tuple[Principal, Session]:
    cached = getattr(request.state, "order_identity", None)
    if cached is not None:
        return cached
    identity = request.app.state.authentication.resolve(request.cookies.get(COOKIE))
    if identity is None:
        raise HTTPException(401, "Authentication required")
    # Bind browser reads to their mounted session even if another tab rotates the cookie.
    tokens = request.headers.getlist("x-csrf-token")
    path = request.url.path.removeprefix(request.scope.get("root_path", ""))
    orders_read = request.method == "GET" and path.startswith("/orders")
    if orders_read and tokens and (len(tokens) != 1 or not csrf_matches(identity[1].csrf_token, tokens[0])):
        raise HTTPException(401, "Authentication required")
    return identity


Identity = Annotated[tuple[Principal, Session], Depends(current_session)]


def check_mutation(request: Request, session: Session) -> None:
    check_origin(request)
    tokens = request.headers.getlist("x-csrf-token")
    if len(tokens) != 1 or not csrf_matches(session.csrf_token, tokens[0]):
        raise HTTPException(403, "CSRF verification failed")


def order_operator(request: Request, identity: Identity) -> Principal:
    principal, session = identity
    check_mutation(request, session)
    if principal.role != "operator":
        raise HTTPException(403, "Order creation forbidden")
    return principal


def repository(request: Request) -> PostgreSQLOrderRepository:
    return request.app.state.repository


Orders = Annotated[PostgreSQLOrderRepository, Depends(repository)]


@router.post("/auth/login", status_code=204)
async def login(request: Request, response: Response):
    check_origin(request)
    if request.headers.getlist("x-northstar-login") != ["1"]:
        raise HTTPException(403, "Login request refused")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Expected JSON credentials")

    auth = request.app.state.authentication
    try:
        auth.admit_login()
        body = bytearray()
        async with timeout(5):
            async for chunk in request.stream():
                if len(body) + len(chunk) > LOGIN_BODY_BYTES:
                    raise HTTPException(413, "Login request too large")
                body.extend(chunk)
        try:
            credentials = Credentials.model_validate_json(body)
        except ValidationError:
            raise HTTPException(401, "Invalid credentials") from None
        token = await run_in_threadpool(auth.login, credentials, request.cookies.get(COOKIE))
    except TimeoutError:
        raise HTTPException(408, "Login request timed out") from None
    except LoginLimited:
        raise HTTPException(429, "Login temporarily unavailable") from None

    if token is None:
        raise HTTPException(401, "Invalid credentials")
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, secure=True,
                        httponly=True, samesite="strict", path="/")


@router.get("/auth/session")
def session(identity: Identity):
    principal, current = identity
    return {"user_id": principal.user_id, "tenant_id": principal.tenant_id,
            "role": principal.role, "csrf_token": current.csrf_token}


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response, identity: Identity):
    check_mutation(request, identity[1])
    request.app.state.authentication.revoke(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict", path="/")


@router.post("/orders", status_code=201, response_model=OrderResponse)
def create_order(order: AuthenticatedOrderCreate, request: Request, response: Response, orders: Orders,
                 principal: Annotated[Principal, Depends(order_operator)]):
    created = orders.create(order, calculate_total_minor(order.items), tenant_id=principal.tenant_id)
    root = request.scope.get("root_path", "")
    response.headers["Location"] = f"{root}/orders/{created.id}"
    return created


@router.get("/orders", response_model=OrderListResponse)
def list_orders(identity: Identity, orders: Orders, page: Annotated[Page, Query()]):
    if page.cursor is not None and page.offset:
        raise HTTPException(400, "cursor cannot be combined with offset")
    try:
        return orders.list(page.limit, page.offset, tenant_id=identity[0].tenant_id,
                           sales_channel=page.sales_channel, customer_reference=page.customer_reference,
                           cursor=page.cursor)
    except InvalidCursor:
        raise HTTPException(400, "Invalid cursor") from None


@router.get("/orders/{order_id}", response_model=OrderResponse)
def get_order(order_id: UUID, identity: Identity, orders: Orders):
    order = orders.get(order_id, tenant_id=identity[0].tenant_id)
    if order is None:
        raise HTTPException(404, "Order not found")
    return order
