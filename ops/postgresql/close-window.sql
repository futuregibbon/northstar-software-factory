-- psql variables: role = northstar_migrator or northstar_verifier.
\set ON_ERROR_STOP on
SET search_path = pg_catalog;
\if :{?role}
\else
    DO $$ BEGIN RAISE EXCEPTION 'A maintenance role must be supplied'; END $$;
\endif
SELECT session_user = 'northstar_admin' AND current_user = 'northstar_admin'
    AND :'role' IN ('northstar_migrator', 'northstar_verifier') AS allowed \gset
\if :allowed
    ALTER ROLE :"role" NOLOGIN PASSWORD NULL VALID UNTIL '1970-01-01 00:00:00+00';
    SELECT pid, pg_terminate_backend(pid, 5000) AS terminated
    FROM pg_stat_activity
    WHERE usename = :'role';
    SELECT NOT EXISTS (SELECT FROM pg_stat_activity WHERE usename = :'role') AS closed \gset
    \if :closed
    \else
        DO $$ BEGIN RAISE EXCEPTION 'Northstar role still has active sessions'; END $$;
    \endif
\else
    DO $$ BEGIN RAISE EXCEPTION 'Expected Northstar administrator and a maintenance role'; END $$;
\endif
