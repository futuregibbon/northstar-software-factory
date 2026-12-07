"""Parameterized order persistence. Tenant IDs are untrusted metadata only."""

from __future__ import annotations

from datetime import UTC, datetime
import sqlite3
from uuid import UUID, uuid4

from northstar_orders.database import DatabasePath, connect
from northstar_orders.models import OrderCreate, OrderListResponse, OrderResponse


class OrderRepository:
    def __init__(self, database_path: DatabasePath):
        self.database_path = database_path

    def create(self, order: OrderCreate, total_minor: int) -> OrderResponse:
        """Persist a validated request and its caller-calculated total atomically."""
        result = OrderResponse(
            **order.model_dump(), id=uuid4(), total_minor=total_minor,
            created_at=datetime.now(UTC),
        )
        with connect(self.database_path) as connection:
            connection.execute(
                """INSERT INTO orders
                   (id, tenant_id, customer_reference, currency, total_minor, created_at, sales_channel)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (str(result.id), result.tenant_id, result.customer_reference,
                 result.currency, result.total_minor,
                 result.created_at.isoformat(timespec="microseconds"), result.sales_channel),
            )
            connection.executemany(
                """INSERT INTO order_items
                   (order_id, line_position, sku, quantity, unit_price_minor)
                   VALUES (?, ?, ?, ?, ?)""",
                [(str(result.id), position, item.sku, item.quantity, item.unit_price_minor)
                 for position, item in enumerate(result.items)],
            )
        return result

    def get(self, order_id: UUID) -> OrderResponse | None:
        with connect(self.database_path) as connection:
            row = connection.execute(
                "SELECT * FROM orders WHERE id = ?", (str(order_id),)
            ).fetchone()
            if row is None:
                return None
            return self._load_orders(connection, [row])[0]

    def list(self, limit: int = 20, offset: int = 0,
             sales_channel: str | None = None,
             customer_reference: str | None = None) -> OrderListResponse:
        # Reuse the public bounds, including strict integer validation.
        page = OrderListResponse(items=[], limit=limit, offset=offset)
        with connect(self.database_path) as connection:
            rows = connection.execute(
                """SELECT * FROM orders WHERE (? IS NULL OR sales_channel = ?)
                   AND (? IS NULL OR customer_reference = ?)
                   ORDER BY created_at DESC, id ASC LIMIT ? OFFSET ?""",
                (sales_channel, sales_channel, customer_reference, customer_reference,
                 page.limit + 1, page.offset),
            ).fetchall()
            page.has_more = len(rows) > page.limit
            page.items = self._load_orders(connection, rows[: page.limit])
        return page

    @staticmethod
    def _load_orders(
        connection: sqlite3.Connection, rows: list[sqlite3.Row]
    ) -> list[OrderResponse]:
        if not rows:
            return []
        # Only placeholder count is constructed; every value remains bound.
        placeholders = ",".join("?" for _ in rows)
        items = connection.execute(
            f"""SELECT order_id, sku, quantity, unit_price_minor FROM order_items
                WHERE order_id IN ({placeholders}) ORDER BY order_id, line_position""",
            [row["id"] for row in rows],
        ).fetchall()
        grouped = {row["id"]: [] for row in rows}
        for item in items:
            values = dict(item)
            grouped[values.pop("order_id")].append(values)
        return [OrderResponse(**dict(row), items=grouped[row["id"]]) for row in rows]
