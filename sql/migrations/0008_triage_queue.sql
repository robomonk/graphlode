-- 0008_triage_queue.sql
-- Operational schema `graphlode_ops.triage_queue` (preserving the strict 6-table invariant in schema `graphlode`),
-- FORCE ROW LEVEL SECURITY, GL007 tenant context trigger, least-privilege ACLs,
-- targeted event-lookup B-tree indexes for `<1 ms` unsettled-hours reconciliation,
-- tightened GL004/GL005 SQL provenance allowlist in `graphlode.fn_verify_conservation_batch`,
-- and reverse-FK `graphlode.deprovision_tenant_graph` purging `graphlode_ops.triage_queue` first.

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions;
SET LOCAL ROLE graphlode_owner;

-- 1. TRIAGE_QUEUE (Operational post-incident settlement, EGM check-required, and Harness2 queue)
CREATE TABLE graphlode_ops.triage_queue (
    triage_id                UUID PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    tenant_id                TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    queue_kind               TEXT NOT NULL CHECK (queue_kind IN (
                                 'P1_P2_DEFERRED_SETTLEMENT',
                                 'EGM_CHECK_REQUIRED',
                                 'HARNESS2_RULE_PROPOSAL'
                             )),
    status                   TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN (
                                 'OPEN',
                                 'AUTO_COMMITTED',
                                 'APPROVED',
                                 'REJECTED',
                                 'SUPERSEDED'
                             )),
    idempotency_key          TEXT NOT NULL
                             CHECK (pg_catalog.length(pg_catalog.btrim(idempotency_key)) > 0),
    event_id                 UUID,
    agreement_id             UUID,
    rule_slug                TEXT CHECK (rule_slug IS NULL OR rule_slug ~ '^[a-z0-9_]{3,64}$'),
    episode_id               TEXT,
    proposed_payload         JSONB NOT NULL,
    resolution_actor         TEXT,
    resolution_notes         TEXT,
    resolved_tx_batch_id     UUID,
    resolved_rule_entity_uid UUID,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at              TIMESTAMPTZ,
    UNIQUE (tenant_id, triage_id),
    UNIQUE (tenant_id, idempotency_key),
    CHECK (
        (queue_kind IN ('P1_P2_DEFERRED_SETTLEMENT', 'EGM_CHECK_REQUIRED')
            AND event_id IS NOT NULL AND agreement_id IS NOT NULL AND rule_slug IS NULL)
        OR (queue_kind = 'HARNESS2_RULE_PROPOSAL'
            AND rule_slug IS NOT NULL AND event_id IS NULL AND agreement_id IS NULL)
    ),
    FOREIGN KEY (tenant_id, event_id, agreement_id)
        REFERENCES graphlode.work_events(tenant_id, event_id, agreement_id),
    FOREIGN KEY (tenant_id, resolved_rule_entity_uid)
        REFERENCES graphlode.domain_entities(tenant_id, entity_uid)
);

CREATE INDEX idx_triage_open_tenant
    ON graphlode_ops.triage_queue (tenant_id, queue_kind, created_at)
    WHERE status = 'OPEN';

CREATE INDEX idx_triage_event_status
    ON graphlode_ops.triage_queue (tenant_id, event_id, status)
    WHERE event_id IS NOT NULL;

CREATE INDEX idx_ledger_tenant_event
    ON graphlode.conservation_ledger (tenant_id, event_id);

CREATE INDEX idx_domain_entities_timesheet_event
    ON graphlode.domain_entities (tenant_id, (canonical_payload->>'event_id'))
    WHERE entity_type = 'timesheet_entry' AND tx_superseded_at IS NULL;

ALTER TABLE graphlode_ops.triage_queue ENABLE ROW LEVEL SECURITY;
ALTER TABLE graphlode_ops.triage_queue FORCE ROW LEVEL SECURITY;

CREATE POLICY triage_queue_tenant_sel ON graphlode_ops.triage_queue
    FOR SELECT
    USING (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''));

CREATE POLICY triage_queue_tenant_ins ON graphlode_ops.triage_queue
    FOR INSERT
    WITH CHECK (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''));

CREATE POLICY triage_queue_tenant_upd ON graphlode_ops.triage_queue
    FOR UPDATE
    USING (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''))
    WITH CHECK (true);

CREATE POLICY triage_queue_owner_del ON graphlode_ops.triage_queue
    FOR DELETE
    USING (
        CURRENT_USER = 'graphlode_owner'
        AND tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
    );

CREATE TRIGGER trg_00_tenant_context
    BEFORE INSERT OR UPDATE ON graphlode_ops.triage_queue
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_enforce_tenant_context();

REVOKE ALL ON graphlode_ops.triage_queue FROM PUBLIC, graphlode_app, graphlode_control;
GRANT SELECT, INSERT, UPDATE ON graphlode_ops.triage_queue TO graphlode_app;

-- 2. Tighten GL004 (internal-staff waiver author check) & GL005 (5-type provenance allowlist)
CREATE OR REPLACE FUNCTION graphlode.fn_verify_conservation_batch()
RETURNS TRIGGER
LANGUAGE plpgsql
STABLE
SET search_path = pg_catalog, graphlode, extensions
AS $$
DECLARE
    v_batch_count     BIGINT;
    v_debit_sum       NUMERIC(14,2);
    v_credit_sum      NUMERIC(14,2);
    v_fail_gl002      BOOLEAN;
    v_fail_gl003      BOOLEAN;
    v_fail_gl004      BOOLEAN;
    v_fail_gl005      BOOLEAN;
    v_has_prepaid     BOOLEAN;
    v_cache_key       TEXT;
    v_unsigned_rec    RECORD;
    v_req_clearances  TEXT[];
    v_held_clearances TEXT[];
    v_eng_rec         RECORD;
    v_waiver_rec      RECORD;
    v_ent_rec         RECORD;
    v_prepaid_rec     RECORD;
    v_net_burndown    NUMERIC(14,2);
    v_prepaid_cap     NUMERIC(14,2);
BEGIN
    v_cache_key := NEW.tenant_id || ':' || NEW.tx_batch_id::TEXT;
    IF pg_catalog.current_setting('graphlode._verified_batch_key', true) = v_cache_key THEN
        RETURN NULL;
    END IF;

    -- Single-pass indexed scan evaluating GL001-GL005 invariants simultaneously
    SELECT count(*),
           COALESCE(SUM(cl.debit_hours), 0.00),
           COALESCE(SUM(cl.credit_hours), 0.00),
           COALESCE(
               bool_or(
                   cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                   AND a.ruleset_status <> 'SDM_SIGNED_OFF'
               ),
               false
           ),
           COALESCE(
               bool_or(
                   ca.engineer_id IS NULL
                   OR NOT (
                       COALESCE(t.required_clearances, '{}'::TEXT[])
                       <@ COALESCE(ca.held_clearances, '{}'::TEXT[])
                   )
               ),
               false
           ),
           COALESCE(
               bool_or(
                   cl.provenance_entity_uid IS NOT NULL
                   AND de.entity_type IN ('waiver', 'chatter_promise')
                   AND (
                       de.tx_superseded_at IS NOT NULL
                       OR NOT (we.service_timestamp <@ de.valid_window)
                       OR (
                           pg_catalog.jsonb_exists(de.canonical_payload, 'author_is_internal_staff')
                           AND (de.canonical_payload->'author_is_internal_staff') IS DISTINCT FROM 'true'::jsonb
                       )
                   )
               ),
               false
           ),
           COALESCE(
               bool_or(
                   NOT (we.service_timestamp <@ a.valid_window)
                   OR (
                       cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                       AND cl.provenance_entity_uid IS NULL
                   )
                   OR (
                       cl.provenance_entity_uid IS NOT NULL
                       AND (
                           de.entity_type IS NULL
                           OR de.entity_type NOT IN (
                               'contract_clause',
                               'waiver',
                               'chatter_promise',
                               'rule_revision',
                               'rule_undo_receipt'
                           )
                       )
                   )
                   OR (
                       cl.provenance_entity_uid IS NOT NULL
                       AND de.entity_type IN ('contract_clause', 'rule_revision', 'rule_undo_receipt')
                       AND (
                           de.tx_superseded_at IS NOT NULL
                           OR NOT (we.service_timestamp <@ de.valid_window)
                       )
                   )
               ),
               false
           ),
           COALESCE(bool_or(cl.bucket = 'PREPAID_BLOCK_BURNDOWN'), false)
      INTO v_batch_count,
           v_debit_sum,
           v_credit_sum,
           v_fail_gl002,
           v_fail_gl003,
           v_fail_gl004,
           v_fail_gl005,
           v_has_prepaid
      FROM graphlode.conservation_ledger cl
      JOIN graphlode.tenants t
        ON t.tenant_id = cl.tenant_id
      JOIN graphlode.agreements a
        ON a.tenant_id = cl.tenant_id
       AND a.agreement_id = cl.agreement_id
      JOIN graphlode.work_events we
        ON we.tenant_id = cl.tenant_id
       AND we.event_id = cl.event_id
      LEFT JOIN graphlode.capacity_allocations ca
        ON ca.engineer_id = cl.engineer_id
      LEFT JOIN graphlode.domain_entities de
        ON de.tenant_id = cl.tenant_id
       AND de.entity_uid = cl.provenance_entity_uid
     WHERE cl.tenant_id = NEW.tenant_id
       AND cl.tx_batch_id = NEW.tx_batch_id;

    IF v_batch_count = 0 THEN
        RETURN NULL;
    END IF;

    -- 1. GL001: LedgerImbalanceError
    IF v_debit_sum <> v_credit_sum THEN
        PERFORM graphlode.raise_gl_error(
            'GL001',
            'LedgerImbalanceError',
            NEW.tenant_id,
            NEW.tx_batch_id,
            pg_catalog.jsonb_build_object(
                'debit_hours_sum', v_debit_sum::NUMERIC(10,2)::TEXT,
                'credit_hours_sum', v_credit_sum::NUMERIC(10,2)::TEXT,
                'delta_hours', pg_catalog.abs(v_debit_sum - v_credit_sum)::NUMERIC(10,2)::TEXT
            )
        );
    END IF;

    -- 2. GL002: RulesetUnsignedError
    IF v_fail_gl002 THEN
        SELECT a.agreement_id, a.ruleset_status
          INTO v_unsigned_rec
          FROM graphlode.conservation_ledger cl
          JOIN graphlode.agreements a
            ON a.tenant_id = cl.tenant_id
           AND a.agreement_id = cl.agreement_id
         WHERE cl.tenant_id = NEW.tenant_id
           AND cl.tx_batch_id = NEW.tx_batch_id
           AND cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
           AND a.ruleset_status <> 'SDM_SIGNED_OFF'
         ORDER BY cl.entry_id
         LIMIT 1;

        PERFORM graphlode.raise_gl_error(
            'GL002',
            'RulesetUnsignedError',
            NEW.tenant_id,
            NEW.tx_batch_id,
            pg_catalog.jsonb_build_object(
                'agreement_id', v_unsigned_rec.agreement_id::TEXT,
                'ruleset_status', v_unsigned_rec.ruleset_status
            )
        );
    END IF;

    -- 3. GL003: ClearanceMismatchError
    IF v_fail_gl003 THEN
        SELECT t.required_clearances
          INTO v_req_clearances
          FROM graphlode.tenants t
         WHERE t.tenant_id = NEW.tenant_id;

        v_req_clearances := COALESCE(v_req_clearances, '{}'::TEXT[]);

        FOR v_eng_rec IN
            SELECT cl.engineer_id, min(cl.entry_id) AS first_entry
              FROM graphlode.conservation_ledger cl
             WHERE cl.tenant_id = NEW.tenant_id
               AND cl.tx_batch_id = NEW.tx_batch_id
             GROUP BY cl.engineer_id
             ORDER BY min(cl.entry_id)
        LOOP
            SELECT ca.held_clearances
              INTO v_held_clearances
              FROM graphlode.capacity_allocations ca
             WHERE ca.engineer_id = v_eng_rec.engineer_id;

            IF NOT FOUND THEN
                PERFORM graphlode.raise_gl_error(
                    'GL003',
                    'ClearanceMismatchError',
                    NEW.tenant_id,
                    NEW.tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'engineer_id', v_eng_rec.engineer_id,
                        'tenant_visible', false,
                        'required_clearances', pg_catalog.to_jsonb(v_req_clearances),
                        'held_clearances', '[]'::jsonb
                    )
                );
            ELSIF NOT (v_req_clearances <@ COALESCE(v_held_clearances, '{}'::TEXT[])) THEN
                PERFORM graphlode.raise_gl_error(
                    'GL003',
                    'ClearanceMismatchError',
                    NEW.tenant_id,
                    NEW.tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'engineer_id', v_eng_rec.engineer_id,
                        'tenant_visible', true,
                        'required_clearances', pg_catalog.to_jsonb(v_req_clearances),
                        'held_clearances', pg_catalog.to_jsonb(COALESCE(v_held_clearances, '{}'::TEXT[]))
                    )
                );
            END IF;
        END LOOP;
    END IF;

    -- 4. GL004: WaiverExpiredError (entity_type IN ('waiver', 'chatter_promise'))
    IF v_fail_gl004 THEN
        SELECT cl.provenance_entity_uid,
               de.entity_type,
               de.age_element_id,
               we.service_timestamp,
               de.valid_window,
               de.tx_superseded_at,
               de.canonical_payload->'author_is_internal_staff' AS author_internal_flag
          INTO v_waiver_rec
          FROM graphlode.conservation_ledger cl
          JOIN graphlode.work_events we
            ON we.tenant_id = cl.tenant_id
           AND we.event_id = cl.event_id
          JOIN graphlode.domain_entities de
            ON de.tenant_id = cl.tenant_id
           AND de.entity_uid = cl.provenance_entity_uid
         WHERE cl.tenant_id = NEW.tenant_id
           AND cl.tx_batch_id = NEW.tx_batch_id
           AND de.entity_type IN ('waiver', 'chatter_promise')
           AND (
               de.tx_superseded_at IS NOT NULL
               OR NOT (we.service_timestamp <@ de.valid_window)
               OR (
                   pg_catalog.jsonb_exists(de.canonical_payload, 'author_is_internal_staff')
                   AND (de.canonical_payload->'author_is_internal_staff') IS DISTINCT FROM 'true'::jsonb
               )
           )
         ORDER BY cl.entry_id
         LIMIT 1;

        PERFORM graphlode.raise_gl_error(
            'GL004',
            'WaiverExpiredError',
            NEW.tenant_id,
            NEW.tx_batch_id,
            pg_catalog.jsonb_build_object(
                'provenance_entity_uid', v_waiver_rec.provenance_entity_uid::TEXT,
                'entity_type', v_waiver_rec.entity_type,
                'age_element_id', v_waiver_rec.age_element_id,
                'service_timestamp', v_waiver_rec.service_timestamp,
                'valid_window', v_waiver_rec.valid_window::TEXT,
                'tx_superseded_at', v_waiver_rec.tx_superseded_at,
                'author_is_internal_staff', v_waiver_rec.author_internal_flag
            )
        );
    END IF;

    -- 5. GL005: EntitlementMismatchError
    IF v_fail_gl005 THEN
        SELECT cl.agreement_id,
               a.valid_window AS agreement_valid_window,
               we.service_timestamp,
               cl.bucket,
               cl.provenance_entity_uid,
               de.entity_type,
               de.age_element_id,
               CASE
                   WHEN NOT (we.service_timestamp <@ a.valid_window)
                       THEN 'service_timestamp_outside_agreement_window'
                   WHEN cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                        AND cl.provenance_entity_uid IS NULL
                       THEN 'missing_provenance'
                   WHEN cl.provenance_entity_uid IS NOT NULL
                        AND (
                            de.entity_type IS NULL
                            OR de.entity_type NOT IN (
                                'contract_clause',
                                'waiver',
                                'chatter_promise',
                                'rule_revision',
                                'rule_undo_receipt'
                            )
                        )
                       THEN 'ineligible_provenance_entity_type'
                   ELSE 'invalid_provenance_window_or_superseded'
               END AS reason
          INTO v_ent_rec
          FROM graphlode.conservation_ledger cl
          JOIN graphlode.work_events we
            ON we.tenant_id = cl.tenant_id
           AND we.event_id = cl.event_id
          JOIN graphlode.agreements a
            ON a.tenant_id = cl.tenant_id
           AND a.agreement_id = cl.agreement_id
          LEFT JOIN graphlode.domain_entities de
            ON de.tenant_id = cl.tenant_id
           AND de.entity_uid = cl.provenance_entity_uid
         WHERE cl.tenant_id = NEW.tenant_id
           AND cl.tx_batch_id = NEW.tx_batch_id
           AND (
               NOT (we.service_timestamp <@ a.valid_window)
               OR (
                   cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                   AND cl.provenance_entity_uid IS NULL
               )
               OR (
                   cl.provenance_entity_uid IS NOT NULL
                   AND (
                       de.entity_type IS NULL
                       OR de.entity_type NOT IN (
                           'contract_clause',
                           'waiver',
                           'chatter_promise',
                           'rule_revision',
                           'rule_undo_receipt'
                       )
                   )
               )
               OR (
                   cl.provenance_entity_uid IS NOT NULL
                   AND de.entity_type IN ('contract_clause', 'rule_revision', 'rule_undo_receipt')
                   AND (
                       de.tx_superseded_at IS NOT NULL
                       OR NOT (we.service_timestamp <@ de.valid_window)
                   )
               )
           )
         ORDER BY cl.entry_id
         LIMIT 1;

        PERFORM graphlode.raise_gl_error(
            'GL005',
            'EntitlementMismatchError',
            NEW.tenant_id,
            NEW.tx_batch_id,
            pg_catalog.jsonb_build_object(
                'agreement_id', v_ent_rec.agreement_id::TEXT,
                'agreement_valid_window', v_ent_rec.agreement_valid_window::TEXT,
                'service_timestamp', v_ent_rec.service_timestamp,
                'bucket', v_ent_rec.bucket,
                'provenance_entity_uid', v_ent_rec.provenance_entity_uid::TEXT,
                'entity_type', v_ent_rec.entity_type,
                'age_element_id', v_ent_rec.age_element_id,
                'reason', v_ent_rec.reason
            )
        );
    END IF;

    -- 6. GL006: BlockHoursExhaustedError
    IF v_has_prepaid THEN
        FOR v_prepaid_rec IN
            SELECT cl.agreement_id, min(cl.entry_id) AS first_entry
              FROM graphlode.conservation_ledger cl
             WHERE cl.tenant_id = NEW.tenant_id
               AND cl.tx_batch_id = NEW.tx_batch_id
               AND cl.bucket = 'PREPAID_BLOCK_BURNDOWN'
             GROUP BY cl.agreement_id
             ORDER BY min(cl.entry_id)
        LOOP
            SELECT COALESCE(SUM(cl2.debit_hours - cl2.credit_hours), 0.00),
                   a.prepaid_hours_cap
              INTO v_net_burndown, v_prepaid_cap
              FROM graphlode.agreements a
              LEFT JOIN graphlode.conservation_ledger cl2
                ON cl2.tenant_id = a.tenant_id
               AND cl2.agreement_id = a.agreement_id
               AND cl2.bucket = 'PREPAID_BLOCK_BURNDOWN'
             WHERE a.tenant_id = NEW.tenant_id
               AND a.agreement_id = v_prepaid_rec.agreement_id
             GROUP BY a.prepaid_hours_cap;

            IF v_net_burndown > v_prepaid_cap THEN
                PERFORM graphlode.raise_gl_error(
                    'GL006',
                    'BlockHoursExhaustedError',
                    NEW.tenant_id,
                    NEW.tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'agreement_id', v_prepaid_rec.agreement_id::TEXT,
                        'net_burndown_hours', v_net_burndown::NUMERIC(10,2)::TEXT,
                        'prepaid_hours_cap', v_prepaid_cap::NUMERIC(10,2)::TEXT,
                        'overrun_hours', (v_net_burndown - v_prepaid_cap)::NUMERIC(10,2)::TEXT
                    )
                );
            END IF;
        END LOOP;
    END IF;

    PERFORM pg_catalog.set_config('graphlode._verified_batch_key', v_cache_key, true);
    RETURN NULL;
END;
$$;

-- 3. Update single-tenant offboarding to purge graphlode_ops.triage_queue first in reverse-FK order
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

    DELETE FROM graphlode_ops.triage_queue    WHERE tenant_id = p_tenant_id;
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
