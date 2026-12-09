-- 0009_workbench_directory.sql
-- Owner-scoped tenant directory policy (`tenants_owner_directory_sel` strictly TO graphlode_owner)
-- and single-round-trip VOLATILE PL/pgSQL `graphlode_ops.list_tenant_directory()` returning
-- non-sensitive tenant directory metadata plus four FORCE-RLS-enforced operational badge counts
-- (preserving 6 core tables in schema `graphlode` and 3 operational tables in `graphlode_ops`).

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions;
SET LOCAL ROLE graphlode_owner;

DROP POLICY IF EXISTS tenants_owner_directory_sel ON graphlode.tenants;
CREATE POLICY tenants_owner_directory_sel ON graphlode.tenants
    FOR SELECT
    TO graphlode_owner
    USING (pg_catalog.current_setting('graphlode.directory_lookup', true) = '1');

CREATE OR REPLACE FUNCTION graphlode_ops.list_tenant_directory()
RETURNS TABLE (
    tenant_id                 TEXT,
    external_system           TEXT,
    external_tenant_ref       TEXT,
    currency_code             CHAR(3),
    work_calendar_code        TEXT,
    timezone_iana             TEXT,
    created_at                TIMESTAMPTZ,
    unsigned_agreements_count INTEGER,
    open_triage_count         INTEGER,
    pending_outbox_count      INTEGER,
    active_diagnostics_count  INTEGER
)
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, graphlode, graphlode_ops
AS $$
DECLARE
    v_prev_tid  TEXT := COALESCE(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    v_prev_dir  TEXT := COALESCE(pg_catalog.current_setting('graphlode.directory_lookup', true), '');
    r           RECORD;
    v_unsigned  INTEGER;
    v_open_tr   INTEGER;
    v_pend_obx  INTEGER;
    v_act_diag  INTEGER;
BEGIN
    BEGIN
        PERFORM pg_catalog.set_config('graphlode.directory_lookup', '1', true);

        FOR r IN
            SELECT t.tenant_id,
                   t.external_system,
                   t.external_tenant_ref,
                   t.currency_code,
                   t.work_calendar_code,
                   t.timezone_iana,
                   t.created_at
              FROM graphlode.tenants t
             ORDER BY t.tenant_id ASC
        LOOP
            PERFORM pg_catalog.set_config('graphlode.tenant_id', r.tenant_id, true);

            SELECT COUNT(*)::INTEGER
              INTO v_unsigned
              FROM graphlode.agreements a
             WHERE a.tenant_id = r.tenant_id
               AND a.ruleset_status = 'DRAFT_UNVERIFIED';

            SELECT COUNT(*)::INTEGER
              INTO v_open_tr
              FROM graphlode_ops.triage_queue tq
             WHERE tq.tenant_id = r.tenant_id
               AND tq.status = 'OPEN';

            SELECT COUNT(*)::INTEGER
              INTO v_pend_obx
              FROM graphlode_ops.outbox_queue oq
             WHERE oq.tenant_id = r.tenant_id
               AND oq.status = 'PENDING';

            SELECT COALESCE(
                       SUM(
                           CASE
                               WHEN pg_catalog.jsonb_typeof(de.canonical_payload->'diagnostics') = 'array'
                               THEN pg_catalog.jsonb_array_length(de.canonical_payload->'diagnostics')
                               ELSE 0
                           END
                       ),
                       0
                   )::INTEGER
              INTO v_act_diag
              FROM graphlode.domain_entities de
             WHERE de.tenant_id = r.tenant_id
               AND de.entity_type = 'ingestion_diagnostic_report'
               AND de.tx_superseded_at IS NULL;

            tenant_id := r.tenant_id;
            external_system := r.external_system;
            external_tenant_ref := r.external_tenant_ref;
            currency_code := r.currency_code;
            work_calendar_code := r.work_calendar_code;
            timezone_iana := r.timezone_iana;
            created_at := r.created_at;
            unsigned_agreements_count := COALESCE(v_unsigned, 0);
            open_triage_count := COALESCE(v_open_tr, 0);
            pending_outbox_count := COALESCE(v_pend_obx, 0);
            active_diagnostics_count := COALESCE(v_act_diag, 0);
            RETURN NEXT;
        END LOOP;

        PERFORM pg_catalog.set_config('graphlode.directory_lookup', v_prev_dir, true);
        PERFORM pg_catalog.set_config('graphlode.tenant_id', v_prev_tid, true);
    EXCEPTION
        WHEN OTHERS THEN
            PERFORM pg_catalog.set_config('graphlode.directory_lookup', v_prev_dir, true);
            PERFORM pg_catalog.set_config('graphlode.tenant_id', v_prev_tid, true);
            RAISE;
    END;
END;
$$;

REVOKE ALL ON FUNCTION graphlode_ops.list_tenant_directory() FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode_ops.list_tenant_directory() TO graphlode_app;

RESET ROLE;
