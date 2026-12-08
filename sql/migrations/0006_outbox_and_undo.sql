-- 0006_outbox_and_undo.sql
-- Operational schema `graphlode_ops` (preserving the strict 6-table invariant in schema `graphlode`),
-- `mail.mt_note`-locked `outbox_queue` with FORCE ROW LEVEL SECURITY and GL009 trigger,
-- cumulative server-side 50-ticket probe `probe_candidate_batches(JSONB)`,
-- and updated `graphlode.deprovision_tenant_graph` purging `graphlode_ops.outbox_queue` first.

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, extensions;
SET LOCAL ROLE graphlode_owner;

CREATE SCHEMA IF NOT EXISTS graphlode_ops AUTHORIZATION graphlode_owner;
REVOKE ALL ON SCHEMA graphlode_ops FROM PUBLIC;
GRANT USAGE ON SCHEMA graphlode_ops TO graphlode_owner, graphlode_control, graphlode_app;

-- 1. OUTBOX_QUEUE (Operational post-commit chatter transport queue; FORCE ROW LEVEL SECURITY)
CREATE TABLE graphlode_ops.outbox_queue (
    outbox_id             UUID PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    tenant_id             TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    event_id              UUID NOT NULL,
    agreement_id          UUID NOT NULL,
    tx_batch_id           UUID,
    rule_entity_uid       UUID,
    supersedes_outbox_id  UUID,
    idempotency_key       TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(idempotency_key)) > 0),
    target_system         TEXT NOT NULL CHECK (target_system ~ '^[a-z][a-z0-9_]{1,31}$'),
    target_model          TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(target_model)) > 0),
    target_record_ref     TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(target_record_ref)) > 0),
    subtype_xmlid         TEXT NOT NULL DEFAULT 'mail.mt_note' CHECK (subtype_xmlid = 'mail.mt_note'),
    is_internal           BOOLEAN NOT NULL DEFAULT true CHECK (is_internal IS TRUE),
    recipient_partner_ids BIGINT[] NOT NULL DEFAULT '{}' CHECK (pg_catalog.cardinality(recipient_partner_ids) = 0),
    email_to              TEXT CHECK (email_to IS NULL),
    note_body_md          TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(note_body_md)) > 0),
    status                TEXT NOT NULL DEFAULT 'PENDING'
                          CHECK (status IN ('PENDING', 'DISPATCHED', 'CANCELLED_BY_UNDO', 'DEAD_LETTER')),
    deliver_after         TIMESTAMPTZ NOT NULL DEFAULT now(),
    attempt_count         INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    max_attempts          INTEGER NOT NULL DEFAULT 5 CHECK (max_attempts BETWEEN 1 AND 20),
    external_receipt_ref  TEXT,
    last_error            TEXT,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    dispatched_at         TIMESTAMPTZ,
    cancelled_at          TIMESTAMPTZ,
    UNIQUE (tenant_id, outbox_id),
    UNIQUE (tenant_id, idempotency_key),
    FOREIGN KEY (tenant_id, event_id, agreement_id)
        REFERENCES graphlode.work_events(tenant_id, event_id, agreement_id),
    FOREIGN KEY (tenant_id, rule_entity_uid)
        REFERENCES graphlode.domain_entities(tenant_id, entity_uid),
    FOREIGN KEY (tenant_id, supersedes_outbox_id)
        REFERENCES graphlode_ops.outbox_queue(tenant_id, outbox_id)
);

CREATE INDEX idx_outbox_pending_due
    ON graphlode_ops.outbox_queue (tenant_id, deliver_after)
    WHERE status = 'PENDING';

CREATE INDEX idx_outbox_batch
    ON graphlode_ops.outbox_queue (tenant_id, tx_batch_id)
    WHERE tx_batch_id IS NOT NULL;

CREATE INDEX idx_outbox_rule
    ON graphlode_ops.outbox_queue (tenant_id, rule_entity_uid)
    WHERE rule_entity_uid IS NOT NULL;

ALTER TABLE graphlode_ops.outbox_queue ENABLE ROW LEVEL SECURITY;
ALTER TABLE graphlode_ops.outbox_queue FORCE ROW LEVEL SECURITY;

CREATE POLICY outbox_queue_tenant_sel ON graphlode_ops.outbox_queue
    FOR SELECT
    USING (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''));

CREATE POLICY outbox_queue_tenant_ins ON graphlode_ops.outbox_queue
    FOR INSERT
    WITH CHECK (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''));

CREATE POLICY outbox_queue_tenant_upd ON graphlode_ops.outbox_queue
    FOR UPDATE
    USING (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''))
    WITH CHECK (true);

CREATE POLICY outbox_queue_owner_del ON graphlode_ops.outbox_queue
    FOR DELETE
    USING (
        CURRENT_USER = 'graphlode_owner'
        AND tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
    );

-- GL009 BEFORE INSERT OR UPDATE guard (fires before table CHECK constraints)
CREATE OR REPLACE FUNCTION graphlode_ops.trg_enforce_internal_note_only()
RETURNS TRIGGER
LANGUAGE plpgsql
STABLE
SET search_path = pg_catalog, graphlode, graphlode_ops
AS $$
BEGIN
    IF NEW.subtype_xmlid IS DISTINCT FROM 'mail.mt_note'
       OR NEW.is_internal IS DISTINCT FROM true
       OR NEW.recipient_partner_ids IS NULL
       OR pg_catalog.cardinality(NEW.recipient_partner_ids) > 0
       OR NEW.email_to IS NOT NULL
    THEN
        PERFORM graphlode.raise_gl_error(
            'GL009',
            'PublicChatterLeakError',
            NEW.tenant_id,
            NEW.tx_batch_id,
            pg_catalog.jsonb_build_object(
                'subtype_xmlid', NEW.subtype_xmlid,
                'is_internal', NEW.is_internal,
                'recipient_count', COALESCE(pg_catalog.cardinality(NEW.recipient_partner_ids), -1),
                'has_email_to', NEW.email_to IS NOT NULL
            )
        );
    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_00_tenant_context
    BEFORE INSERT OR UPDATE ON graphlode_ops.outbox_queue
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_enforce_tenant_context();

CREATE TRIGGER trg_05_enforce_internal_note_only
    BEFORE INSERT OR UPDATE ON graphlode_ops.outbox_queue
    FOR EACH ROW
    EXECUTE FUNCTION graphlode_ops.trg_enforce_internal_note_only();

REVOKE ALL ON graphlode_ops.outbox_queue FROM PUBLIC, graphlode_app, graphlode_control;
GRANT SELECT, INSERT, UPDATE ON graphlode_ops.outbox_queue TO graphlode_app;

REVOKE ALL ON FUNCTION graphlode_ops.trg_enforce_internal_note_only() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION graphlode_ops.trg_enforce_internal_note_only()
    TO graphlode_owner, graphlode_app;

-- 2. Server-side cumulative 50-ticket behavioral-contrast evaluator (`SECURITY INVOKER`)
CREATE OR REPLACE FUNCTION graphlode_ops.probe_candidate_batches(
    p_batches JSONB
) RETURNS TABLE (
    event_id     UUID,
    passed       BOOLEAN,
    gl_code      TEXT,
    error_detail JSONB
)
LANGUAGE plpgsql
VOLATILE
SECURITY INVOKER
SET search_path = pg_catalog, graphlode, graphlode_ops, extensions
AS $$
DECLARE
    v_session_tid   TEXT;
    v_item          JSONB;
    v_leg           JSONB;
    v_event_id      UUID;
    v_agreement_id  UUID;
    v_base_eng      TEXT;
    v_base_prepaid  NUMERIC(10,2);
    v_neutral_batch UUID;
    v_cand_batch    UUID;
    v_restore_batch UUID;
    v_sqlstate      TEXT;
    v_detail_txt    TEXT;
    v_msg_txt       TEXT;
    v_detail_json   JSONB;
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
                'reason', 'missing_or_invalid_probe_tenant_context'
            )
        );
    END IF;

    IF p_batches IS NULL
       OR pg_catalog.jsonb_typeof(p_batches) <> 'array'
       OR pg_catalog.jsonb_array_length(p_batches) = 0
    THEN
        RETURN;
    END IF;

    -- Pass 1: Upfront matched-cohort prepaid burndown neutralization anchored on each
    -- matched ticket's own (event_id, agreement_id, baseline_engineer_id)
    FOR v_item IN SELECT value FROM pg_catalog.jsonb_array_elements(p_batches)
    LOOP
        v_base_prepaid := COALESCE((v_item->>'baseline_prepaid_net_hours')::NUMERIC(10,2), 0.00);
        IF v_base_prepaid > 0 THEN
            v_neutral_batch := pg_catalog.gen_random_uuid();
            v_event_id      := (v_item->>'event_id')::UUID;
            v_agreement_id  := (v_item->>'agreement_id')::UUID;
            v_base_eng      := v_item->>'baseline_engineer_id';

            INSERT INTO graphlode.conservation_ledger (
                tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                engineer_id, bucket, realization_class, debit_hours, credit_hours,
                economic_value, provenance_entity_uid, prev_hash, row_hash
            ) VALUES
                (
                    v_neutral_batch, v_session_tid, 0, v_event_id, v_agreement_id,
                    v_base_eng, 'ENGINEER_CAPACITY_SOURCE', NULL, v_base_prepaid, 0.00,
                    0.00, NULL, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
                ),
                (
                    v_neutral_batch, v_session_tid, 0, v_event_id, v_agreement_id,
                    v_base_eng, 'PREPAID_BLOCK_BURNDOWN', NULL, 0.00, v_base_prepaid,
                    0.00, NULL, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
                );

            SET CONSTRAINTS ALL IMMEDIATE;
            SET CONSTRAINTS ALL DEFERRED;
        END IF;
    END LOOP;

    -- Pass 2: Chronological per-ticket subtransactions retaining passing mutations so
    -- cumulative GL006 cap exhaustion is detected across the 50-ticket cohort
    FOR v_item IN SELECT value FROM pg_catalog.jsonb_array_elements(p_batches)
    LOOP
        v_event_id     := (v_item->>'event_id')::UUID;
        v_agreement_id := (v_item->>'agreement_id')::UUID;
        v_base_eng     := v_item->>'baseline_engineer_id';
        v_base_prepaid := COALESCE((v_item->>'baseline_prepaid_net_hours')::NUMERIC(10,2), 0.00);
        v_cand_batch   := pg_catalog.gen_random_uuid();

        BEGIN
            FOR v_leg IN SELECT value FROM pg_catalog.jsonb_array_elements(v_item->'legs')
            LOOP
                INSERT INTO graphlode.conservation_ledger (
                    tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                    engineer_id, bucket, realization_class, debit_hours, credit_hours,
                    economic_value, provenance_entity_uid, prev_hash, row_hash
                ) VALUES (
                    v_cand_batch,
                    v_session_tid,
                    0,
                    (v_leg->>'event_id')::UUID,
                    (v_leg->>'agreement_id')::UUID,
                    v_leg->>'engineer_id',
                    v_leg->>'bucket',
                    NULLIF(v_leg->>'realization_class', ''),
                    COALESCE((v_leg->>'debit_hours')::NUMERIC(10,2), 0.00),
                    COALESCE((v_leg->>'credit_hours')::NUMERIC(10,2), 0.00),
                    COALESCE((v_leg->>'economic_value')::NUMERIC(14,2), 0.00),
                    NULLIF(v_leg->>'provenance_entity_uid', '')::UUID,
                    pg_catalog.repeat('0', 64),
                    pg_catalog.repeat('0', 64)
                );
            END LOOP;

            SET CONSTRAINTS ALL IMMEDIATE;
            SET CONSTRAINTS ALL DEFERRED;

            event_id     := v_event_id;
            passed       := true;
            gl_code      := NULL;
            error_detail := NULL;
            RETURN NEXT;
        EXCEPTION WHEN OTHERS THEN
            GET STACKED DIAGNOSTICS
                v_sqlstate   = RETURNED_SQLSTATE,
                v_detail_txt = PG_EXCEPTION_DETAIL,
                v_msg_txt    = MESSAGE_TEXT;

            SET CONSTRAINTS ALL DEFERRED;

            IF v_base_prepaid > 0 THEN
                v_restore_batch := pg_catalog.gen_random_uuid();
                INSERT INTO graphlode.conservation_ledger (
                    tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                    engineer_id, bucket, realization_class, debit_hours, credit_hours,
                    economic_value, provenance_entity_uid, prev_hash, row_hash
                ) VALUES
                    (
                        v_restore_batch, v_session_tid, 0, v_event_id, v_agreement_id,
                        v_base_eng, 'ENGINEER_CAPACITY_SOURCE', NULL, 0.00, v_base_prepaid,
                        0.00, NULL, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
                    ),
                    (
                        v_restore_batch, v_session_tid, 0, v_event_id, v_agreement_id,
                        v_base_eng, 'PREPAID_BLOCK_BURNDOWN', NULL, v_base_prepaid, 0.00,
                        0.00, NULL, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
                    );

                SET CONSTRAINTS ALL IMMEDIATE;
                SET CONSTRAINTS ALL DEFERRED;
            END IF;

            BEGIN
                IF v_detail_txt IS NOT NULL AND pg_catalog.length(v_detail_txt) > 0 THEN
                    v_detail_json := v_detail_txt::jsonb;
                ELSE
                    v_detail_json := pg_catalog.jsonb_build_object('message', v_msg_txt);
                END IF;
            EXCEPTION WHEN OTHERS THEN
                v_detail_json := pg_catalog.jsonb_build_object(
                    'message', v_msg_txt,
                    'raw_detail', v_detail_txt
                );
            END;

            event_id     := v_event_id;
            passed       := false;
            gl_code      := v_sqlstate;
            error_detail := v_detail_json;
            RETURN NEXT;
        END;
    END LOOP;
END;
$$;

REVOKE ALL ON FUNCTION graphlode_ops.probe_candidate_batches(JSONB) FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode_ops.probe_candidate_batches(JSONB) TO graphlode_app;

-- 3. Update single-tenant offboarding to purge graphlode_ops.outbox_queue first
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
