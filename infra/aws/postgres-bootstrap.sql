\set ON_ERROR_STOP on
BEGIN;

DO $$
BEGIN
    IF current_database() <> 'herbie' OR session_user <> 'herbie_bootstrap'
       OR current_user <> session_user OR current_setting('server_version_num')::integer / 10000 <> 15
       OR current_setting('rds.force_ssl', true)::boolean IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'Bootstrap requires the dedicated TLS-enforced RDS PostgreSQL 15 database';
    END IF;
END;
$$;

CREATE ROLE herbie_migrator LOGIN NOINHERIT;
CREATE ROLE herbie_api LOGIN NOINHERIT;
SET LOCAL password_encryption = 'scram-sha-256';
\password herbie_migrator
\password herbie_api

REVOKE CREATE, TEMPORARY, CONNECT ON DATABASE herbie FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT, CREATE ON DATABASE herbie TO herbie_migrator;
GRANT CONNECT ON DATABASE herbie TO herbie_api;

COMMIT;
