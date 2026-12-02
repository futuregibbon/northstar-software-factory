CREATE TABLE northstar_migrations.verification_target (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    target_id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid()
);

INSERT INTO northstar_migrations.verification_target (singleton) VALUES (true);

GRANT USAGE ON SCHEMA northstar_migrations TO northstar_verifier;
GRANT SELECT (target_id) ON northstar_migrations.verification_target TO northstar_verifier;
GRANT SELECT (import_id, source_schema_version, source_sha256, order_count, item_count, imported_at)
    ON northstar_migrations.import_receipt TO northstar_verifier;
