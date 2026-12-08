-- 0001_roles_and_extensions.sql
-- Bootstrap extensions (`age` in ag_catalog; `vector` and `btree_gist` in `extensions`),
-- four-role privilege model (`graphlode_migrator`, `graphlode_owner`, `graphlode_control`, `graphlode_app`),
-- and `ag_catalog` non-superuser hardening. Zero `pgcrypto` surface.

CREATE SCHEMA IF NOT EXISTS extensions;
GRANT USAGE ON SCHEMA extensions TO PUBLIC;

CREATE EXTENSION IF NOT EXISTS age;
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions;
CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA extensions;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'graphlode_owner') THEN
        CREATE ROLE graphlode_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'graphlode_control') THEN
        CREATE ROLE graphlode_control LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'graphlode_app') THEN
        CREATE ROLE graphlode_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END $$;

-- Allow migrator to assume graphlode_owner via SET LOCAL ROLE during 0002-0005 DDL
DO $$
BEGIN
    EXECUTE format('GRANT graphlode_owner TO %I', CURRENT_USER);
    EXECUTE format('REVOKE CREATE ON DATABASE %I FROM PUBLIC', current_database());
    EXECUTE format('GRANT CREATE ON DATABASE %I TO graphlode_owner', current_database());
    EXECUTE format(
        'ALTER DATABASE %I SET search_path = pg_catalog, ag_catalog, graphlode, extensions',
        current_database()
    );
END $$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;

CREATE SCHEMA IF NOT EXISTS graphlode;
ALTER SCHEMA graphlode OWNER TO graphlode_owner;

GRANT USAGE ON SCHEMA graphlode TO graphlode_owner, graphlode_control, graphlode_app;
GRANT USAGE ON SCHEMA extensions TO graphlode_owner, graphlode_control, graphlode_app;

-- Harden ag_catalog: graphlode_owner manages graphs/labels/Cypher via SECURITY DEFINER;
-- graphlode_app holds schema USAGE strictly to reference ag_catalog.agtype, with zero
-- table, sequence, or graph/label/cypher function privileges.
REVOKE ALL ON SCHEMA ag_catalog FROM PUBLIC, graphlode_control;
GRANT USAGE ON SCHEMA ag_catalog TO graphlode_owner, graphlode_app;

REVOKE ALL ON ALL TABLES IN SCHEMA ag_catalog FROM PUBLIC, graphlode_app, graphlode_control;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA ag_catalog FROM PUBLIC, graphlode_app, graphlode_control;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA ag_catalog TO graphlode_owner;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA ag_catalog TO graphlode_owner;

DO $$
DECLARE
    fn RECORD;
BEGIN
    FOR fn IN
        SELECT p.oid::regprocedure AS sig
        FROM pg_catalog.pg_proc p
        JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'ag_catalog'
          AND p.oid NOT IN (
              SELECT typinput FROM pg_catalog.pg_type WHERE typnamespace = n.oid
              UNION SELECT typoutput FROM pg_catalog.pg_type WHERE typnamespace = n.oid
              UNION SELECT typreceive FROM pg_catalog.pg_type WHERE typnamespace = n.oid
              UNION SELECT typsend FROM pg_catalog.pg_type WHERE typnamespace = n.oid
              UNION SELECT castfunc FROM pg_catalog.pg_cast WHERE castfunc <> 0
          )
    LOOP
        EXECUTE format(
            'REVOKE ALL ON FUNCTION %s FROM PUBLIC, graphlode_app, graphlode_control',
            fn.sig
        );
        EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO graphlode_owner', fn.sig);
    END LOOP;
END $$;
