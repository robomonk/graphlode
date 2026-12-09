-- 0007_sync_cursors.sql
-- Operational schema `graphlode_ops.sync_cursors` (preserving the strict 6-table invariant in schema `graphlode`),
-- FORCE ROW LEVEL SECURITY, GL007 tenant context trigger, least-privilege ACLs,
-- and updated `graphlode.deprovision_tenant_graph` purging `graphlode_ops.sync_cursors` first.

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions;
SET LOCAL ROLE graphlode_owner;

CREATE TABLE graphlode_ops.sync_cursors (
    tenant_id        TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    external_system  TEXT NOT NULL CHECK (external_system ~ '^[a-z][a-z0-9_]{1,31}$'),
    source_model     TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(source_model)) > 0),
    last_write_date  TIMESTAMPTZ NOT NULL,
    last_external_id TEXT NOT NULL,
    synced_count     BIGINT NOT NULL DEFAULT 0 CHECK (synced_count >= 0),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, external_system, source_model)
);

ALTER TABLE graphlode_ops.sync_cursors ENABLE ROW LEVEL SECURITY;
ALTER TABLE graphlode_ops.sync_cursors FORCE ROW LEVEL SECURITY;

CREATE POLICY sync_cursors_tenant_sel ON graphlode_ops.sync_cursors
    FOR SELECT
    USING (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''));

CREATE POLICY sync_cursors_tenant_ins ON graphlode_ops.sync_cursors
    FOR INSERT
    WITH CHECK (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''));

CREATE POLICY sync_cursors_tenant_upd ON graphlode_ops.sync_cursors
    FOR UPDATE
    USING (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''))
    WITH CHECK (true);

CREATE POLICY sync_cursors_owner_del ON graphlode_ops.sync_cursors
    FOR DELETE
    USING (
        CURRENT_USER = 'graphlode_owner'
        AND tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
    );

CREATE TRIGGER trg_00_tenant_context
    BEFORE INSERT OR UPDATE ON graphlode_ops.sync_cursors
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_enforce_tenant_context();

REVOKE ALL ON graphlode_ops.sync_cursors FROM PUBLIC, graphlode_app, graphlode_control;
GRANT SELECT, INSERT, UPDATE ON graphlode_ops.sync_cursors TO graphlode_app;

-- Update single-tenant offboarding to purge graphlode_ops.sync_cursors before outbox_queue and core tables
CREATE OR REPLACE FUNCTION graphlode.deprovision_tenant_graph(p_tenant_id TEXT)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions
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

    UPDATE graphlode.capacity_allocations
       SET allowed_tenant_ids = pg_catalog.array_remove(allowed_tenant_ids, p_tenant_id)
     WHERE allowed_tenant_ids IS NOT NULL
       AND allowed_tenant_ids @> ARRAY[p_tenant_id];

    DELETE FROM graphlode_ops.sync_cursors    WHERE tenant_id = p_tenant_id;
    DELETE FROM graphlode_ops.outbox_queue    WHERE tenant_id = p_tenant_id;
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

REVOKE ALL ON FUNCTION graphlode.deprovision_tenant_graph(TEXT) FROM PUBLIC, graphlode_app;
GRANT EXECUTE ON FUNCTION graphlode.deprovision_tenant_graph(TEXT) TO graphlode_control;

RESET ROLE;
