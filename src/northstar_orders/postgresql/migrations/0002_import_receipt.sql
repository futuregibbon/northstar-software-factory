CREATE TABLE northstar_migrations.import_receipt (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    import_id uuid NOT NULL UNIQUE,
    source_schema_version integer NOT NULL CHECK (source_schema_version = 1),
    source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{64}$'),
    order_count bigint NOT NULL CHECK (order_count >= 0),
    item_count bigint NOT NULL CHECK (item_count >= 0),
    imported_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
