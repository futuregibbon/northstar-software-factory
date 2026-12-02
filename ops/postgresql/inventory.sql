-- Read-only evidence. No password verifiers or connection parameters are selected.
\set ON_ERROR_STOP on
BEGIN READ ONLY;
SET LOCAL search_path = pg_catalog;
SELECT current_database(), session_user, current_setting('server_version');

SELECT rolname, rolcanlogin, rolvaliduntil, rolsuper, rolinherit,
       rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
FROM pg_roles
WHERE rolname IN ('northstar_admin', 'northstar_migrator', 'northstar_app', 'northstar_verifier')
ORDER BY rolname;

SELECT pg_get_userbyid(roleid) AS granted_role, pg_get_userbyid(member) AS member,
       pg_get_userbyid(grantor) AS grantor, admin_option, inherit_option, set_option
FROM pg_auth_members
WHERE EXISTS (
    SELECT FROM pg_roles WHERE oid IN (roleid, member)
      AND rolname IN ('northstar_admin', 'northstar_migrator', 'northstar_app', 'northstar_verifier')
)
ORDER BY 1, 2, 3;

SELECT datname, pg_get_userbyid(datdba) AS owner, datallowconn, datacl
FROM pg_database ORDER BY datname;

SELECT nspname, pg_get_userbyid(nspowner) AS owner, nspacl
FROM pg_namespace WHERE nspname IN ('public', 'northstar', 'northstar_migrations')
ORDER BY nspname;

SELECT nspname, relname, relkind, pg_get_userbyid(relowner) AS owner, relacl
FROM pg_class JOIN pg_namespace ON relnamespace = pg_namespace.oid
WHERE nspname IN ('northstar', 'northstar_migrations') ORDER BY nspname, relname;

SELECT nspname, relname, attname, attacl
FROM pg_attribute JOIN pg_class ON attrelid = pg_class.oid
JOIN pg_namespace ON relnamespace = pg_namespace.oid
WHERE nspname IN ('northstar', 'northstar_migrations') AND attacl IS NOT NULL
ORDER BY nspname, relname, attname;

SELECT pg_get_userbyid(defaclrole) AS owner, nspname, defaclobjtype, defaclacl
FROM pg_default_acl LEFT JOIN pg_namespace ON defaclnamespace = pg_namespace.oid
WHERE pg_get_userbyid(defaclrole) = 'northstar_migrator' ORDER BY nspname, defaclobjtype;

SELECT rolname, datname, privilege,
       has_database_privilege(r.oid, d.oid, privilege) AS effective
FROM pg_roles r CROSS JOIN pg_database d
CROSS JOIN unnest(ARRAY['CONNECT', 'CREATE', 'TEMPORARY', 'CONNECT WITH GRANT OPTION']) AS p(privilege)
WHERE rolname IN ('northstar_migrator', 'northstar_app', 'northstar_verifier')
ORDER BY rolname, datname, privilege;

SELECT rolname, nspname, privilege, has_schema_privilege(r.oid, n.oid, privilege) AS effective
FROM pg_roles r CROSS JOIN pg_namespace n
CROSS JOIN unnest(ARRAY['USAGE', 'CREATE', 'USAGE WITH GRANT OPTION']) AS p(privilege)
WHERE rolname IN ('northstar_migrator', 'northstar_app', 'northstar_verifier')
  AND nspname IN ('public', 'northstar', 'northstar_migrations')
ORDER BY rolname, nspname, privilege;

SELECT rolname, nspname, relname, privilege,
       has_table_privilege(r.oid, c.oid, privilege) AS effective
FROM pg_roles r CROSS JOIN pg_class c JOIN pg_namespace n ON relnamespace = n.oid
CROSS JOIN unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES',
                       'TRIGGER', 'MAINTAIN', 'SELECT WITH GRANT OPTION',
                       'INSERT WITH GRANT OPTION']) AS p(privilege)
WHERE rolname IN ('northstar_migrator', 'northstar_app', 'northstar_verifier')
  AND nspname IN ('northstar', 'northstar_migrations') AND relkind = 'r'
ORDER BY rolname, nspname, relname, privilege;
COMMIT;
