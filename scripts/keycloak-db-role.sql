-- Run once as the original database owner in the keycloak database.
-- Keep the existing SCRAM verifier so the application secret need not change.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '3s';
CREATE ROLE keycloak_app LOGIN;
DO $$
DECLARE
    verifier text;
    tbl record;
BEGIN
    SELECT rolpassword INTO STRICT verifier FROM pg_authid
    WHERE rolname = 'keycloak' AND rolpassword LIKE 'SCRAM-SHA-256%';
    EXECUTE format('ALTER ROLE keycloak_app PASSWORD %L', verifier);
    FOR tbl IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tableowner = 'keycloak'
    LOOP
        EXECUTE format('ALTER TABLE public.%I OWNER TO keycloak_app', tbl.tablename);
    END LOOP;
END $$;
GRANT USAGE, CREATE ON SCHEMA public TO keycloak_app;
COMMIT;
