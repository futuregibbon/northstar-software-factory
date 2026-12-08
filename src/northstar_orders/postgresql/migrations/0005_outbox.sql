-- One event row per order-created fact, written in the order's own transaction.
CREATE TABLE northstar.outbox (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id uuid NOT NULL REFERENCES northstar.orders (id),
    event_type text COLLATE "C" NOT NULL CHECK (event_type = 'order_created'),
    created_at timestamptz(6) NOT NULL DEFAULT clock_timestamp(),
    sent_at timestamptz(6),
    UNIQUE (order_id, event_type)
);

CREATE INDEX outbox_unsent ON northstar.outbox (created_at, id) WHERE sent_at IS NULL;

-- Delivery target; at most one row per order makes redelivery harmless.
CREATE TABLE northstar.fulfilment (
    order_id uuid PRIMARY KEY REFERENCES northstar.orders (id),
    tenant_id text COLLATE "C" NOT NULL
);

GRANT SELECT, INSERT ON northstar.outbox TO northstar_app;
GRANT UPDATE (sent_at) ON northstar.outbox TO northstar_app;
GRANT SELECT, INSERT ON northstar.fulfilment TO northstar_app;
