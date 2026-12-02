-- Run once as the bootstrap administrator on the dedicated orders database.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path = pg_catalog;
SELECT current_database() = :'target_db'
    AND current_database() NOT IN ('postgres', 'template0', 'template1') AS target_matches \gset
\if :target_matches
\else
    DO $$ BEGIN RAISE EXCEPTION 'Expected the explicitly selected Northstar database'; END $$;
\endif

DO $$
BEGIN
    IF session_user <> 'northstar_admin' OR current_user <> 'northstar_admin'
       OR NOT EXISTS (
           SELECT FROM pg_database
           WHERE datname = current_database() AND datdba = 'northstar_admin'::regrole
       ) THEN
        RAISE EXCEPTION 'Expected the Northstar database owner';
    END IF;
END
$$;

CREATE ROLE northstar_migrator NOLOGIN VALID UNTIL '1970-01-01 00:00:00+00' NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE northstar_app NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE northstar_verifier NOLOGIN VALID UNTIL '1970-01-01 00:00:00+00' NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database()) \gexec
SELECT format(
    'GRANT CONNECT ON DATABASE %I TO northstar_migrator, northstar_app, northstar_verifier',
    current_database()
) \gexec

REVOKE ALL ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA northstar AUTHORIZATION northstar_migrator;
CREATE SCHEMA northstar_migrations AUTHORIZATION northstar_migrator;
GRANT USAGE ON SCHEMA northstar TO northstar_app, northstar_verifier;
COMMIT;
