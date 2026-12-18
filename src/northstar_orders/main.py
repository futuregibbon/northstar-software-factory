"""Local synthetic orders API with authenticated PostgreSQL runtime."""

from contextlib import asynccontextmanager
import logging
import re
import sqlite3
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders

from northstar_orders.auth import Authentication
from northstar_orders.cursors import key_fingerprint, load_cursor_key
from northstar_orders.database import DatabasePath, initialize_database
from northstar_orders.domain import calculate_total_minor
from northstar_orders.models import OrderCreate, OrderListResponse, OrderResponse, Reference, SalesChannel
from northstar_orders.postgresql.orders import PostgreSQLOrderRepository
from northstar_orders.postgresql.runtime import (
    CommitUncertain, RuntimeDatabase, Settings, StartupError, StorageError, StorageUnavailable,
)
from northstar_orders.repository import OrderRepository
from northstar_orders.secured_routes import current_session, router as secured_routes

Repository = OrderRepository | PostgreSQLOrderRepository

logger = logging.getLogger(__name__)

REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}")


class RequestIdMiddleware:
    """Echo a valid X-Request-ID, else generate a UUID4, on every response."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        supplied = next((value.decode("latin-1") for name, value in scope["headers"]
                         if name == b"x-request-id"), "")
        request_id = supplied if REQUEST_ID_PATTERN.fullmatch(supplied) else str(uuid4())
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_id(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        await self.app(scope, receive, send_with_id)


def create_app(database_path: DatabasePath | None = None) -> FastAPI:
    def start_repository() -> Repository:
        if database_path is not None:
            initialize_database(database_path)
            return OrderRepository(database_path)
        try:
            cursor_key = load_cursor_key()
        except ValueError as error:
            raise StartupError(str(error)) from None
        logger.info("Cursor key fingerprint: %s", key_fingerprint(cursor_key))
        repository = PostgreSQLOrderRepository(RuntimeDatabase(Settings.from_environment()), cursor_key)
        try:
            repository.check_startup()
        except StorageError as error:
            raise StartupError(f"Orders PostgreSQL startup refused ({error.category})") from None
        return repository

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if database_path is None:
            app.state.authentication = await run_in_threadpool(Authentication.from_environment)
        app.state.repository = await run_in_threadpool(start_repository)
        yield

    app = FastAPI(title="Northstar Commerce", lifespan=lifespan, debug=False)

    def get_repository(request: Request) -> Repository:
        return request.app.state.repository

    @app.exception_handler(StorageError)
    async def postgres_error(request, exc: StorageError):
        sqlstate = exc.sqlstate or "unavailable"
        if isinstance(exc, CommitUncertain) and exc.order_id is not None:
            logger.warning("Order storage failure (%s, SQLSTATE %s, order UUID %s)",
                           exc.category, sqlstate, exc.order_id)
        else:
            logger.warning("Order storage failure (%s, SQLSTATE %s)", exc.category, sqlstate)
        if isinstance(exc, StorageUnavailable):
            return JSONResponse(status_code=503, content={"detail": "Order storage temporarily unavailable"})
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    @app.exception_handler(sqlite3.Error)
    async def storage_error(request, exc: sqlite3.Error):
        # Extended SQLite result codes retain the primary code in the low byte.
        code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return JSONResponse(status_code=503, content={
                "detail": "Order storage temporarily unavailable"
            })
        logger.warning("Legacy order storage failure (SQLite code %s)", code)
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    @app.get("/healthz", include_in_schema=False)
    def liveness():
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    def readiness(request: Request):
        database = getattr(getattr(request.app.state, "repository", None), "database", None)
        if database is None:
            if database_path is None:
                return JSONResponse(status_code=503, content={"status": "unavailable"})
            return {"status": "ready"}
        try:
            with database.operation() as connection:
                connection.execute("SELECT 1")
        except Exception:
            logger.warning("Readiness check failed")
            return JSONResponse(status_code=503, content={"status": "unavailable"})
        return {"status": "ready"}

    if database_path is None:
        @app.exception_handler(Exception)
        async def unexpected_error(request: Request, _exc: Exception):
            # Runs outside the middleware stack, so set the header here.
            return JSONResponse(status_code=500, content={"detail": "Internal server error"},
                                headers={"X-Request-ID": getattr(request.state, "request_id", None)
                                         or str(uuid4())})

        @app.middleware("http")
        async def secure_orders(request: Request, call_next):
            path = request.url.path.removeprefix(request.scope.get("root_path", ""))
            try:
                if path == "/orders" or path.startswith("/orders/"):
                    # Authenticate before FastAPI parses a submitted order body.
                    request.state.order_identity = current_session(request)
            except HTTPException as error:
                response = JSONResponse(status_code=error.status_code, content={"detail": error.detail})
            else:
                response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        # Added last so it is outermost and wraps secure_orders' own responses.
        app.add_middleware(RequestIdMiddleware)

        @app.exception_handler(RequestValidationError)
        async def redact_validation(_request: Request, exc: RequestValidationError):
            detail = [{key: error[key] for key in ("type", "loc")} for error in exc.errors()]
            return JSONResponse(status_code=422, content={"detail": detail})

        app.include_router(secured_routes)
        return app

    @app.post("/orders", status_code=201, response_model=OrderResponse)
    def create_order(order: OrderCreate, response: Response,
                     repository: Annotated[Repository, Depends(get_repository)]):
        created = repository.create(order, calculate_total_minor(order.items))
        response.headers["Location"] = f"/orders/{created.id}"
        return created

    @app.get("/orders", response_model=OrderListResponse)
    def list_orders(repository: Annotated[Repository, Depends(get_repository)],
                    limit: Annotated[int, Query(ge=1, le=100)] = 20,
                    offset: Annotated[int, Query(ge=0)] = 0,
                    sales_channel: SalesChannel | None = None,
                    customer_reference: Reference | None = None):
        return repository.list(limit=limit, offset=offset, sales_channel=sales_channel,
                               customer_reference=customer_reference)

    @app.get("/orders/{order_id}", response_model=OrderResponse)
    def get_order(order_id: UUID,
                  repository: Annotated[Repository, Depends(get_repository)]):
        order = repository.get(order_id)
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")
        return order

    return app


app = create_app()
