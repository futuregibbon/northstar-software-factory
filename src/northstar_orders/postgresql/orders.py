"""Parameterized PostgreSQL persistence for the Orders API."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from northstar_orders.cursors import decode_cursor, encode_cursor
from northstar_orders.models import AuthenticatedOrderCreate, OrderListResponse, OrderResponse
from northstar_orders.postgresql.runtime import CommitUncertain, RuntimeDatabase, StorageError

ORDER_COLUMNS = "id, tenant_id, customer_reference, currency, sales_channel, total_minor, created_at"
COLUMN_TYPES = {
    "orders": {
        "id": "uuid", "tenant_id": "text", "customer_reference": "text", "currency": "text",
        "sales_channel": "text", "total_minor": "bigint", "created_at": "timestamp(6) with time zone",
    },
    "order_items": {
        "order_id": "uuid", "line_position": "smallint", "sku": "text",
        "quantity": "integer", "unit_price_minor": "bigint",
    },
}


class PostgreSQLOrderRepository:
    def __init__(self, database: RuntimeDatabase, cursor_key: bytes):
        self.database = database
        self.cursor_key = cursor_key

    def check_startup(self) -> None:
        with self.database.operation() as connection:
            rows = connection.execute("""
                SELECT c.relname::text AS name, a.attname::text AS column_name,
                       format_type(a.atttypid, a.atttypmod) AS column_type, a.attnotnull AS required
                FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid
                JOIN pg_attribute a ON a.attrelid = c.oid
                WHERE n.nspname = 'northstar' AND c.relname IN ('orders', 'order_items')
                  AND c.relkind = 'r' AND c.relpersistence = 'p' AND NOT c.relrowsecurity
                  AND pg_get_userbyid(c.relowner) = 'northstar_migrator'
                  AND NOT EXISTS (SELECT FROM pg_inherits WHERE c.oid IN (inhrelid, inhparent))
                  AND a.attnum > 0 AND NOT a.attisdropped
            """).fetchall()
            expected = {(table, name, kind, True) for table, columns in COLUMN_TYPES.items()
                        for name, kind in columns.items()}
            actual = {(row["name"], row["column_name"], row["column_type"], row["required"]) for row in rows}
            if actual != expected:
                raise StorageError("runtime_schema_incompatible")
            access = connection.execute("""
                SELECT has_schema_privilege('northstar', 'USAGE')
                    AND NOT has_schema_privilege('northstar', 'CREATE')
                    AND NOT has_database_privilege(current_database(), 'CREATE, TEMPORARY, CONNECT WITH GRANT OPTION')
                    AND NOT has_schema_privilege('public', 'USAGE, CREATE')
                    AND NOT has_schema_privilege('northstar_migrations', 'USAGE, CREATE')
                    AND NOT EXISTS (
                        SELECT FROM pg_roles r WHERE rolname = current_user
                          AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls
                               OR EXISTS (SELECT FROM pg_auth_members WHERE member = r.oid))
                    )
                    AND NOT EXISTS (
                        SELECT FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid
                        WHERE n.nspname = 'northstar' AND c.relname IN ('orders', 'order_items')
                          AND (NOT has_table_privilege(c.oid, 'SELECT')
                               OR NOT has_table_privilege(c.oid, 'INSERT')
                               OR has_table_privilege(c.oid, 'UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER, MAINTAIN')
                               OR has_any_column_privilege(c.oid, 'UPDATE, REFERENCES, SELECT WITH GRANT OPTION, INSERT WITH GRANT OPTION'))
                    )
                    AND EXISTS (
                        SELECT FROM pg_class c JOIN pg_namespace n ON c.relnamespace = n.oid
                        WHERE n.nspname = 'northstar' AND c.relname = 'runtime_contract' AND c.relkind = 'v'
                          AND pg_get_userbyid(c.relowner) = 'northstar_migrator'
                          AND has_table_privilege(c.oid, 'SELECT')
                          AND NOT has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE')
                          AND NOT has_any_column_privilege(c.oid, 'INSERT, UPDATE, SELECT WITH GRANT OPTION')
                    ) AS allowed
            """).fetchone()
            if not access["allowed"]:
                raise StorageError("runtime_privileges_incompatible")

    def create(self, order: AuthenticatedOrderCreate, total_minor: int, *, tenant_id: str) -> OrderResponse:
        result = OrderResponse(
            **order.model_dump(), tenant_id=tenant_id, id=uuid4(), total_minor=total_minor, created_at=datetime.now(UTC),
        )
        try:
            with self.database.operation(write=True) as connection:
                connection.execute(f"""
                    INSERT INTO northstar.orders ({ORDER_COLUMNS})
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                """, (result.id, result.tenant_id, result.customer_reference, result.currency,
                      result.sales_channel, result.total_minor, result.created_at))
                with connection.cursor() as cursor:
                    cursor.executemany("""
                        INSERT INTO northstar.order_items
                            (order_id, line_position, sku, quantity, unit_price_minor)
                        VALUES (%s, %s, %s, %s, %s)
                    """, [(result.id, position, item.sku, item.quantity, item.unit_price_minor)
                          for position, item in enumerate(result.items)])
                connection.execute(
                    "INSERT INTO northstar.outbox (order_id, event_type) VALUES (%s, 'order_created')",
                    (result.id,),
                )
        except CommitUncertain as error:
            error.order_id = result.id
            raise
        return result

    def get(self, order_id: UUID, *, tenant_id: str) -> OrderResponse | None:
        with self.database.operation() as connection:
            rows = connection.execute(
                f"SELECT {ORDER_COLUMNS} FROM northstar.orders WHERE tenant_id = %s AND id = %s",
                (tenant_id, order_id),
            ).fetchall()
            orders = self._load_orders(connection, rows, tenant_id)
            return orders[0] if orders else None

    def list(self, limit: int = 20, offset: int = 0, *, tenant_id: str,
             sales_channel: str | None = None,
             customer_reference: str | None = None, cursor: str | None = None) -> OrderListResponse:
        after = decode_cursor(self.cursor_key, tenant_id, cursor) if cursor is not None else None
        page = OrderListResponse(items=[], limit=limit, offset=offset)
        with self.database.operation() as connection:
            if offset <= 2**63 - 1:
                rows = connection.execute(f"""
                    SELECT {ORDER_COLUMNS} FROM northstar.orders
                    WHERE tenant_id = %s AND (%s::text IS NULL OR sales_channel = %s::text)
                    AND (%s::text IS NULL OR customer_reference = %s::text)
                    AND (%s::timestamptz IS NULL OR created_at < %s::timestamptz
                         OR (created_at = %s::timestamptz AND id > %s::uuid))
                    ORDER BY created_at DESC, id ASC LIMIT %s OFFSET %s
                """, (tenant_id, sales_channel, sales_channel, customer_reference, customer_reference,
                      after and after[0], after and after[0], after and after[0], after and after[1],
                      page.limit + 1, page.offset)).fetchall()
                page.has_more = len(rows) > page.limit
                page.items = self._load_orders(connection, rows[: page.limit], tenant_id)
                if page.has_more:
                    last = page.items[-1]
                    page.next_cursor = encode_cursor(self.cursor_key, tenant_id, last.created_at, last.id)
        return page

    @staticmethod
    def _load_orders(connection, rows, tenant_id: str) -> list[OrderResponse]:
        if not rows:
            return []
        items = connection.execute("""
            SELECT i.order_id, i.sku, i.quantity, i.unit_price_minor
            FROM northstar.order_items i JOIN northstar.orders o ON o.id = i.order_id
            WHERE o.tenant_id = %s AND i.order_id = ANY(%s::uuid[])
            ORDER BY i.order_id, i.line_position
        """, (tenant_id, [row["id"] for row in rows])).fetchall()
        grouped = {row["id"]: [] for row in rows}
        for item in items:
            grouped[item.pop("order_id")].append(item)
        return [OrderResponse(**row, items=grouped[row["id"]]) for row in rows]
