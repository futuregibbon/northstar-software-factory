CREATE TABLE northstar.orders (
    id uuid PRIMARY KEY,
    tenant_id text COLLATE "C" NOT NULL CHECK (
        tenant_id = btrim(tenant_id) AND char_length(tenant_id) BETWEEN 1 AND 100
    ),
    customer_reference text COLLATE "C" NOT NULL CHECK (
        customer_reference = btrim(customer_reference)
        AND char_length(customer_reference) BETWEEN 1 AND 100
    ),
    currency text COLLATE "C" NOT NULL CHECK (currency = 'GBP'),
    sales_channel text COLLATE "C" NOT NULL
        CHECK (sales_channel IN ('online', 'retail', 'partner', 'unknown')),
    total_minor bigint NOT NULL CHECK (total_minor >= 0),
    created_at timestamptz(6) NOT NULL CHECK (isfinite(created_at))
);

CREATE TABLE northstar.order_items (
    order_id uuid NOT NULL REFERENCES northstar.orders (id),
    line_position smallint NOT NULL CHECK (line_position BETWEEN 0 AND 99),
    sku text COLLATE "C" NOT NULL CHECK (sku = btrim(sku) AND char_length(sku) BETWEEN 1 AND 64),
    quantity integer NOT NULL CHECK (quantity BETWEEN 1 AND 10000),
    unit_price_minor bigint NOT NULL CHECK (unit_price_minor BETWEEN 0 AND 100000000),
    PRIMARY KEY (order_id, line_position),
    UNIQUE (order_id, sku)
);

CREATE INDEX orders_listing ON northstar.orders (created_at DESC, id ASC);

GRANT SELECT, INSERT ON northstar.orders, northstar.order_items TO northstar_app;
GRANT SELECT ON northstar.orders, northstar.order_items TO northstar_verifier;
