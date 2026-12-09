-- The outbox migrations (0005, 0006) changed the schema the code depends on,
-- so raise the revision the application checks at startup.
CREATE OR REPLACE VIEW northstar.runtime_contract WITH (security_barrier = true) AS
SELECT target_id, 2::integer AS schema_revision
FROM ONLY northstar_migrations.verification_target;
