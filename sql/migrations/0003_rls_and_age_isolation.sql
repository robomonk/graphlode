-- 0003_rls_and_age_isolation.sql
-- FORCE ROW LEVEL SECURITY across all 6 tables, GL007 context & timezone validation triggers,
-- per-tenant Apache AGE graph provisioning/offboarding, and UUID-nonce-quoted exec_cypher gateway.

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, extensions;
SET LOCAL ROLE graphlode_owner;

-- Central structured GL001-GL008 JSON DETAIL exception helper
CREATE OR REPLACE FUNCTION graphlode.raise_gl_error(
    p_code        TEXT,
    p_error       TEXT,
    p_tenant_id   TEXT,
    p_tx_batch_id UUID,
    p_context     JSONB
) RETURNS VOID
LANGUAGE plpgsql
STABLE
SET search_path = pg_catalog, graphlode
AS $$
BEGIN
    RAISE EXCEPTION USING
        ERRCODE = p_code,
        MESSAGE = pg_catalog.format('[%s] %s', p_code, p_error),
        DETAIL  = pg_catalog.jsonb_build_object(
            'code', p_code,
            'error', p_error,
            'tenant_id', p_tenant_id,
            'tx_batch_id', p_tx_batch_id,
            'context', COALESCE(p_context, '{}'::jsonb)
        )::text;
END;
$$;

-- GL007 BEFORE INSERT OR UPDATE guard for all 5 tenant-scoped tables
CREATE OR REPLACE FUNCTION graphlode.trg_enforce_tenant_context()
RETURNS TRIGGER
LANGUAGE plpgsql
STABLE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_session_tid TEXT;
BEGIN
    v_session_tid := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');

    IF v_session_tid IS NULL OR v_session_tid !~ '^[a-z0-9_]{3,48}$' THEN
        PERFORM graphlode.raise_gl_error(
            'GL007',
            'TenantContextError',
            v_session_tid,
            NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_session_tid,
                'target_tenant_id', NEW.tenant_id,
                'reason', 'missing_or_mismatched_tenant_context'
            )
        );
    END IF;

    IF TG_OP = 'UPDATE' AND OLD.tenant_id IS DISTINCT FROM NEW.tenant_id THEN
        PERFORM graphlode.raise_gl_error(
            'GL007',
            'TenantContextError',
            v_session_tid,
            NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_session_tid,
                'target_tenant_id', NEW.tenant_id,
                'reason', 'immutable_tenant_id_mutation'
            )
        );
    END IF;

    IF NEW.tenant_id IS DISTINCT FROM v_session_tid THEN
        PERFORM graphlode.raise_gl_error(
            'GL007',
            'TenantContextError',
            v_session_tid,
            NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_session_tid,
                'target_tenant_id', NEW.tenant_id,
                'reason', 'missing_or_mismatched_tenant_context'
            )
        );
    END IF;

    IF TG_TABLE_NAME = 'tenants' THEN
        IF NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_timezone_names WHERE name = NEW.timezone_iana
        ) THEN
            PERFORM graphlode.raise_gl_error(
                'GL007',
                'TenantContextError',
                v_session_tid,
                NULL,
                pg_catalog.jsonb_build_object(
                    'session_tenant_id', v_session_tid,
                    'target_tenant_id', NEW.tenant_id,
                    'timezone_iana', NEW.timezone_iana,
                    'reason', 'invalid_timezone_iana'
                )
            );
        END IF;
    END IF;

    RETURN NEW;
END;
$$;

DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'tenants',
        'agreements',
        'work_events',
        'domain_entities',
        'conservation_ledger'
    ]
    LOOP
        EXECUTE pg_catalog.format('ALTER TABLE graphlode.%I ENABLE ROW LEVEL SECURITY', tbl);
        EXECUTE pg_catalog.format('ALTER TABLE graphlode.%I FORCE ROW LEVEL SECURITY', tbl);

        EXECUTE pg_catalog.format(
            'CREATE POLICY %I ON graphlode.%I FOR SELECT USING (tenant_id = NULLIF(pg_catalog.current_setting(''graphlode.tenant_id'', true), ''''))',
            tbl || '_tenant_sel', tbl
        );
        EXECUTE pg_catalog.format(
            'CREATE POLICY %I ON graphlode.%I FOR INSERT WITH CHECK (tenant_id = NULLIF(pg_catalog.current_setting(''graphlode.tenant_id'', true), ''''))',
            tbl || '_tenant_ins', tbl
        );
        IF tbl <> 'conservation_ledger' THEN
            EXECUTE pg_catalog.format(
                'CREATE POLICY %I ON graphlode.%I FOR UPDATE USING (tenant_id = NULLIF(pg_catalog.current_setting(''graphlode.tenant_id'', true), '''')) WITH CHECK (true)',
                tbl || '_tenant_upd', tbl
            );
        END IF;
        EXECUTE pg_catalog.format(
            'CREATE POLICY %I ON graphlode.%I FOR DELETE USING (CURRENT_USER = ''graphlode_owner'' AND tenant_id = NULLIF(pg_catalog.current_setting(''graphlode.tenant_id'', true), ''''))',
            tbl || '_owner_del', tbl
        );

        EXECUTE pg_catalog.format(
            'CREATE TRIGGER trg_00_tenant_context BEFORE INSERT OR UPDATE ON graphlode.%I FOR EACH ROW EXECUTE FUNCTION graphlode.trg_enforce_tenant_context()',
            tbl
        );
    END LOOP;
END $$;

-- CAPACITY_ALLOCATIONS RLS (4-role model: zero user-settable privilege GUCs)
ALTER TABLE graphlode.capacity_allocations ENABLE ROW LEVEL SECURITY;
ALTER TABLE graphlode.capacity_allocations FORCE ROW LEVEL SECURITY;

CREATE POLICY capacity_allocations_sel ON graphlode.capacity_allocations
    FOR SELECT
    USING (
        CURRENT_USER IN ('graphlode_control', 'graphlode_owner')
        OR (
            NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '') IS NOT NULL
            AND (
                allowed_tenant_ids IS NULL
                OR pg_catalog.current_setting('graphlode.tenant_id', true) = ANY(allowed_tenant_ids)
            )
        )
    );

CREATE POLICY capacity_allocations_ins ON graphlode.capacity_allocations
    FOR INSERT
    WITH CHECK (CURRENT_USER IN ('graphlode_control', 'graphlode_owner'));

CREATE POLICY capacity_allocations_upd ON graphlode.capacity_allocations
    FOR UPDATE
    USING (CURRENT_USER IN ('graphlode_control', 'graphlode_owner'))
    WITH CHECK (CURRENT_USER IN ('graphlode_control', 'graphlode_owner'));

-- Automatic per-tenant Apache AGE graph & label provisioning
CREATE OR REPLACE FUNCTION graphlode.trg_provision_tenant_graph()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, ag_catalog, graphlode, extensions
AS $$
DECLARE
    v_session_tid TEXT;
    v_graph       TEXT;
    v_vlabel      TEXT;
    v_elabel      TEXT;
BEGIN
    v_session_tid := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF NEW.tenant_id !~ '^[a-z0-9_]{3,48}$' OR NEW.tenant_id IS DISTINCT FROM v_session_tid THEN
        PERFORM graphlode.raise_gl_error(
            'GL007',
            'TenantContextError',
            v_session_tid,
            NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_session_tid,
                'target_tenant_id', NEW.tenant_id,
                'reason', 'invalid_graph_provision_context'
            )
        );
    END IF;

    v_graph := 'ag_' || NEW.tenant_id;
    IF NOT EXISTS (SELECT 1 FROM ag_catalog.ag_graph WHERE name = v_graph::name) THEN
        PERFORM ag_catalog.create_graph(v_graph::name);
    END IF;

    FOREACH v_vlabel IN ARRAY ARRAY[
        'WorkEvent',
        'Agreement',
        'ContractClause',
        'Waiver',
        'ChatterPromise',
        'Runbook',
        'CIAsset',
        'DomainEntity'
    ]
    LOOP
        EXECUTE pg_catalog.format(
            'SELECT ag_catalog.create_vlabel(%L, %L)',
            v_graph,
            v_vlabel
        );
    END LOOP;

    FOREACH v_elabel IN ARRAY ARRAY[
        'GOVERNS',
        'WAIVES',
        'SUPERSEDES',
        'CITES_PROVENANCE',
        'AFFECTS_CI',
        'RESOLVED_BY'
    ]
    LOOP
        EXECUTE pg_catalog.format(
            'SELECT ag_catalog.create_elabel(%L, %L)',
            v_graph,
            v_elabel
        );
    END LOOP;

    -- Ensure runtime roles hold zero direct schema access to ag_<tenant_id>
    EXECUTE pg_catalog.format(
        'REVOKE ALL ON SCHEMA %I FROM PUBLIC, graphlode_app, graphlode_control',
        v_graph
    );

    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_10_provision_tenant_graph
    AFTER INSERT ON graphlode.tenants
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_provision_tenant_graph();

-- Zero-SSH single-tenant offboarding (callable strictly by graphlode_control and graphlode_migrator)
CREATE OR REPLACE FUNCTION graphlode.deprovision_tenant_graph(p_tenant_id TEXT)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, ag_catalog, graphlode, extensions
AS $$
DECLARE
    v_prev_tid TEXT;
    v_graph    TEXT;
BEGIN
    IF p_tenant_id IS NULL OR p_tenant_id !~ '^[a-z0-9_]{3,48}$' THEN
        PERFORM graphlode.raise_gl_error(
            'GL007',
            'TenantContextError',
            NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''),
            NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''),
                'target_tenant_id', p_tenant_id,
                'reason', 'invalid_offboard_tenant_id'
            )
        );
    END IF;

    v_prev_tid := COALESCE(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    PERFORM pg_catalog.set_config('graphlode.tenant_id', p_tenant_id, true);

    -- Scrub tenant from practice-wide engineer allowlists under owner RLS
    UPDATE graphlode.capacity_allocations
       SET allowed_tenant_ids = pg_catalog.array_remove(allowed_tenant_ids, p_tenant_id)
     WHERE allowed_tenant_ids IS NOT NULL
       AND allowed_tenant_ids @> ARRAY[p_tenant_id];

    -- Purge relational rows in exact reverse-FK order under CURRENT_USER = 'graphlode_owner'
    DELETE FROM graphlode.conservation_ledger WHERE tenant_id = p_tenant_id;
    DELETE FROM graphlode.work_events         WHERE tenant_id = p_tenant_id;
    DELETE FROM graphlode.domain_entities     WHERE tenant_id = p_tenant_id;
    DELETE FROM graphlode.agreements          WHERE tenant_id = p_tenant_id;
    DELETE FROM graphlode.tenants             WHERE tenant_id = p_tenant_id;

    v_graph := 'ag_' || p_tenant_id;
    IF EXISTS (SELECT 1 FROM ag_catalog.ag_graph WHERE name = v_graph::name) THEN
        PERFORM ag_catalog.drop_graph(v_graph::name, true);
    END IF;

    PERFORM pg_catalog.set_config('graphlode.tenant_id', v_prev_tid, true);
END;
$$;

-- Session-bound OpenCypher gateway using 128-bit gen_random_uuid() nonce dollar-quoting
CREATE OR REPLACE FUNCTION graphlode.exec_cypher(
    p_cypher TEXT,
    p_params ag_catalog.agtype DEFAULT '{}'::ag_catalog.agtype
) RETURNS SETOF ag_catalog.agtype
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, ag_catalog, graphlode, extensions
AS $$
DECLARE
    v_tenant TEXT;
    v_graph  TEXT;
    v_tag    TEXT;
    v_sql    TEXT;
BEGIN
    v_tenant := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_tenant IS NULL OR v_tenant !~ '^[a-z0-9_]{3,48}$' THEN
        PERFORM graphlode.raise_gl_error(
            'GL007',
            'TenantContextError',
            v_tenant,
            NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_tenant,
                'target_tenant_id', v_tenant,
                'reason', 'missing_or_invalid_cypher_tenant_context'
            )
        );
    END IF;

    v_graph := 'ag_' || v_tenant;
    IF NOT EXISTS (SELECT 1 FROM ag_catalog.ag_graph WHERE name = v_graph::name) THEN
        PERFORM graphlode.raise_gl_error(
            'GL007',
            'TenantContextError',
            v_tenant,
            NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_tenant,
                'target_tenant_id', v_tenant,
                'reason', 'tenant_graph_not_provisioned'
            )
        );
    END IF;

    v_tag := '$gl_' || pg_catalog.replace(pg_catalog.gen_random_uuid()::text, '-', '') || '$';
    IF p_cypher IS NULL OR pg_catalog.strpos(p_cypher, v_tag) > 0 THEN
        PERFORM graphlode.raise_gl_error(
            'GL008',
            'CypherInjectionError',
            v_tenant,
            NULL,
            pg_catalog.jsonb_build_object('reason', 'delimiter_collision')
        );
    END IF;

    v_sql := pg_catalog.format(
        'SELECT r FROM ag_catalog.cypher(%L, %s%s%s, $1) AS (r ag_catalog.agtype)',
        v_graph,
        v_tag,
        p_cypher,
        v_tag
    );

    RETURN QUERY EXECUTE v_sql USING COALESCE(p_params, '{}'::ag_catalog.agtype);
END;
$$;

-- Least-privilege table and function grants
REVOKE ALL ON
    graphlode.tenants,
    graphlode.agreements,
    graphlode.work_events,
    graphlode.capacity_allocations,
    graphlode.domain_entities,
    graphlode.conservation_ledger
FROM PUBLIC, graphlode_app, graphlode_control;

GRANT SELECT, INSERT, UPDATE ON
    graphlode.tenants,
    graphlode.agreements,
    graphlode.work_events,
    graphlode.domain_entities
TO graphlode_app;

GRANT SELECT ON graphlode.capacity_allocations TO graphlode_app;
GRANT SELECT, INSERT ON graphlode.conservation_ledger TO graphlode_app;

GRANT SELECT, INSERT, UPDATE ON graphlode.capacity_allocations TO graphlode_control;

REVOKE ALL ON FUNCTION graphlode.raise_gl_error(TEXT, TEXT, TEXT, UUID, JSONB) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION graphlode.raise_gl_error(TEXT, TEXT, TEXT, UUID, JSONB)
    TO graphlode_owner, graphlode_app, graphlode_control;

REVOKE ALL ON FUNCTION graphlode.deprovision_tenant_graph(TEXT) FROM PUBLIC, graphlode_app;
GRANT EXECUTE ON FUNCTION graphlode.deprovision_tenant_graph(TEXT) TO graphlode_control;

REVOKE ALL ON FUNCTION graphlode.exec_cypher(TEXT, ag_catalog.agtype) FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.exec_cypher(TEXT, ag_catalog.agtype) TO graphlode_app;

RESET ROLE;
