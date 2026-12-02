-- The owner resolves the private marker; callers receive only the projected columns.
CREATE VIEW northstar.runtime_contract WITH (security_barrier = true) AS
SELECT target_id, 1::integer AS schema_revision
FROM ONLY northstar_migrations.verification_target;

GRANT SELECT ON northstar.runtime_contract TO northstar_app;
