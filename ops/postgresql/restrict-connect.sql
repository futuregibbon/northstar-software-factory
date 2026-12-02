-- Separate cluster-wide approval is required. Run as northstar_admin after provision.sql.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path = pg_catalog;
\if :{?approve_cluster_acl}
\else
    DO $$ BEGIN RAISE EXCEPTION 'Separate cluster ACL approval must be recorded'; END $$;
\endif
SELECT session_user = 'northstar_admin' AND current_user = 'northstar_admin'
    AND :'approve_cluster_acl' = 'yes'
    AND current_database() = :'target_db'
    AND current_database() NOT IN ('postgres', 'template0', 'template1')
    AND EXISTS (
        SELECT FROM pg_database WHERE datname = current_database()
          AND pg_get_userbyid(datdba) = 'northstar_admin'
    )
    AND (SELECT count(*) FROM pg_roles WHERE rolname IN
         ('northstar_migrator', 'northstar_app', 'northstar_verifier') AND NOT rolcanlogin) = 3
    AND NOT EXISTS (
        SELECT FROM pg_stat_activity
        WHERE usename IN ('northstar_migrator', 'northstar_app', 'northstar_verifier')
    )
    AS approved_target \gset
\if :approved_target
    SELECT format(
        'REVOKE CONNECT ON DATABASE %I FROM PUBLIC, northstar_migrator, northstar_app, northstar_verifier',
        datname
    )
    FROM pg_database WHERE datname <> current_database()
    ORDER BY datname \gexec
    DO $$
    BEGIN
        IF EXISTS (
            SELECT FROM pg_database CROSS JOIN pg_roles
            WHERE datname <> current_database()
              AND rolname IN ('northstar_migrator', 'northstar_app', 'northstar_verifier')
              AND has_database_privilege(pg_roles.oid, pg_database.oid, 'CONNECT')
        ) THEN
            RAISE EXCEPTION 'Restricted identity retains unrelated database CONNECT';
        END IF;
    END
    $$;
\else
    DO $$ BEGIN RAISE EXCEPTION 'Expected the approved Northstar database and disabled roles'; END $$;
\endif
COMMIT;
