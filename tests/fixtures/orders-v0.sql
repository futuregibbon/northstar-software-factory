-- Frozen schema from the pre-channel SQLite initializer.
CREATE TABLE orders (
    id TEXT PRIMARY KEY NOT NULL,
    tenant_id TEXT NOT NULL CHECK (
        tenant_id = trim(tenant_id) AND length(trim(tenant_id)) BETWEEN 1 AND 100
    ),
    customer_reference TEXT NOT NULL CHECK (
        customer_reference = trim(customer_reference)
        AND length(trim(customer_reference)) BETWEEN 1 AND 100
    ),
    currency TEXT NOT NULL CHECK (currency = 'GBP'),
    total_minor INTEGER NOT NULL CHECK (total_minor >= 0),
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE order_items (
    order_id TEXT NOT NULL REFERENCES orders(id),
    line_position INTEGER NOT NULL CHECK (line_position BETWEEN 0 AND 99),
    sku TEXT NOT NULL CHECK (
        sku = trim(sku) AND length(trim(sku)) BETWEEN 1 AND 64
    ),
    quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 10000),
    unit_price_minor INTEGER NOT NULL CHECK (unit_price_minor BETWEEN 0 AND 100000000),
    PRIMARY KEY (order_id, line_position),
    UNIQUE (order_id, sku)
) STRICT;

CREATE INDEX orders_listing ON orders(created_at DESC, id ASC);
