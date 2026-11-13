"""Local synthetic orders API. Tenant metadata grants no access rights.

Run with: uv run uvicorn northstar_orders.main:app --host 127.0.0.1
"""

from contextlib import asynccontextmanager
import logging
import os
import sqlite3
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, Response
from fastapi.responses import JSONResponse

from northstar_orders.database import DatabasePath, initialize_database
from northstar_orders.domain import calculate_total_minor
from northstar_orders.models import OrderCreate, OrderListResponse, OrderResponse
from northstar_orders.repository import OrderRepository

logger = logging.getLogger(__name__)


def create_app(database_path: DatabasePath | None = None) -> FastAPI:
    path = database_path if database_path is not None else os.environ.get(
        "NORTHSTAR_DATABASE_PATH", "./synthetic-orders.sqlite3"
    )
    repository = OrderRepository(path)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        initialize_database(path)
        yield

    app = FastAPI(title="Northstar Commerce", lifespan=lifespan, debug=False)

    def get_repository() -> OrderRepository:
        return repository

    @app.exception_handler(sqlite3.Error)
    async def storage_error(request, exc: sqlite3.Error):
        # Extended SQLite result codes retain the primary code in the low byte.
        code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return JSONResponse(status_code=503, content={
                "detail": "Order storage temporarily unavailable"
            })
        logger.exception("Order storage failure")
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    @app.post("/orders", status_code=201, response_model=OrderResponse)
    def create_order(order: OrderCreate, response: Response,
                     repository: Annotated[OrderRepository, Depends(get_repository)]):
        created = repository.create(order, calculate_total_minor(order.items))
        response.headers["Location"] = f"/orders/{created.id}"
        return created

    @app.get("/orders", response_model=OrderListResponse)
    def list_orders(repository: Annotated[OrderRepository, Depends(get_repository)],
                    limit: Annotated[int, Query(ge=1, le=100)] = 20,
                    offset: Annotated[int, Query(ge=0)] = 0):
        return repository.list(limit=limit, offset=offset)

    @app.get("/orders/{order_id}", response_model=OrderResponse)
    def get_order(order_id: UUID,
                  repository: Annotated[OrderRepository, Depends(get_repository)]):
        order = repository.get(order_id)
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")
        return order

    return app


app = create_app()
