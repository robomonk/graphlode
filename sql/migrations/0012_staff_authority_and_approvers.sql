-- 0012_staff_authority_and_approvers.sql
-- v0.1.3 Enclave C Intake Hardening (DEFECT-2026-009, 0 new tables, closed GL001-GL009):
-- 1. Deterministic `graphlode.normalize_partner_ref(TEXT, TEXT)` helper (explicit least-privilege ACLs).
-- 2. Additive `staff_role` ('ENGINEER' | 'COMMERCIAL_APPROVER'), `partner_ref`, and
--    `commercial_partner_ref` columns + non-billable CHECK + normalized partner uniqueness on
--    `graphlode.capacity_allocations` (preserving 6 core tables in `graphlode` & 3 in `graphlode_ops`).
-- 3. Symmetric `external_system`-scoped `SECURITY DEFINER` customer-partner separation triggers
--    on `graphlode.capacity_allocations` and `graphlode.tenants` (raising `GL004`).
-- 4. Update `VOLATILE` `graphlode.fn_verify_conservation_batch()` so `staff_role <> 'ENGINEER'`
--    unconditionally raises `GL003` (`non_engineer_staff_role_ineligible`) in both outer and
--    inner loops even when `required_clearances = '{}'`, under both DEFERRED and IMMEDIATE modes.
-- 5. Update `graphlode_ops.probe_candidate_batches(JSONB)` to filter `ca.staff_role = 'ENGINEER'`.

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions;
SET LOCAL ROLE graphlode_owner;

-- 1. Deterministic Partner Ref Normalizer
CREATE OR REPLACE FUNCTION graphlode.normalize_partner_ref(
    p_ref       TEXT,
    p_tenant_id TEXT DEFAULT NULL
) RETURNS TEXT
LANGUAGE plpgsql
IMMUTABLE
SET search_path = pg_catalog
AS $$
DECLARE
    v_clean TEXT;
    v_pref  TEXT;
BEGIN
    v_clean := pg_catalog.btrim(COALESCE(p_ref, ''));
    IF v_clean = '' THEN
        RETURN NULL;
    END IF;

    IF p_tenant_id IS NOT NULL AND pg_catalog.length(p_tenant_id) > 0 THEN
        v_pref := p_tenant_id || ':';
        IF pg_catalog.left(v_clean, pg_catalog.length(v_pref)) = v_pref THEN
            v_clean := pg_catalog.btrim(
                pg_catalog.substr(v_clean, pg_catalog.length(v_pref) + 1)
            );
        END IF;
    END IF;

    v_clean := pg_catalog.btrim(
        pg_catalog.regexp_replace(v_clean, '^(res\.partner|partner):', '', 'i')
    );
    IF v_clean = '' THEN
        RETURN NULL;
    END IF;
    RETURN v_clean;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.normalize_partner_ref(TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION graphlode.normalize_partner_ref(TEXT, TEXT)
    TO graphlode_owner, graphlode_control, graphlode_app;

-- 2. Additive Staff-Authority Columns, CHECK Constraints & Normalized Partner Index (0 new tables)
ALTER TABLE graphlode.capacity_allocations
    ADD COLUMN IF NOT EXISTS staff_role TEXT NOT NULL DEFAULT 'ENGINEER',
    ADD COLUMN IF NOT EXISTS partner_ref TEXT,
    ADD COLUMN IF NOT EXISTS commercial_partner_ref TEXT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
          FROM pg_catalog.pg_constraint
         WHERE conname = 'chk_capacity_allocations_staff_role'
           AND conrelid = 'graphlode.capacity_allocations'::regclass
    ) THEN
        ALTER TABLE graphlode.capacity_allocations
            ADD CONSTRAINT chk_capacity_allocations_staff_role
            CHECK (staff_role IN ('ENGINEER', 'COMMERCIAL_APPROVER'));
    END IF;

    IF NOT EXISTS (
        SELECT 1
          FROM pg_catalog.pg_constraint
         WHERE conname = 'chk_commercial_approver_non_billable'
           AND conrelid = 'graphlode.capacity_allocations'::regclass
    ) THEN
        ALTER TABLE graphlode.capacity_allocations
            ADD CONSTRAINT chk_commercial_approver_non_billable
            CHECK (
                staff_role <> 'COMMERCIAL_APPROVER'
                OR (
                    shift_minutes_free = 0
                    AND held_clearances = '{}'::text[]
                    AND partner_ref IS NOT NULL
                    AND graphlode.normalize_partner_ref(partner_ref, NULL) IS NOT NULL
                    AND commercial_partner_ref IS NOT NULL
                    AND graphlode.normalize_partner_ref(commercial_partner_ref, NULL) IS NOT NULL
                )
            );
    END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_capacity_allocations_sys_partner_ref
    ON graphlode.capacity_allocations (
        external_system,
        graphlode.normalize_partner_ref(partner_ref, NULL)
    )
    WHERE partner_ref IS NOT NULL
      AND graphlode.normalize_partner_ref(partner_ref, NULL) IS NOT NULL;

-- 3. Symmetric external_system-Scoped Customer-Partner Separation Triggers (GL004)
CREATE OR REPLACE FUNCTION graphlode.trg_enforce_staff_approver_separation()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_prev_dir     TEXT := COALESCE(pg_catalog.current_setting('graphlode.directory_lookup', true), '');
    v_norm_partner TEXT;
    v_norm_comm    TEXT;
    v_hit_tid      TEXT;
    v_hit_ref      TEXT;
BEGIN
    v_norm_partner := graphlode.normalize_partner_ref(NEW.partner_ref, NULL);
    v_norm_comm    := graphlode.normalize_partner_ref(NEW.commercial_partner_ref, NULL);
    IF v_norm_partner IS NULL AND v_norm_comm IS NULL THEN
        RETURN NEW;
    END IF;

    BEGIN
        PERFORM pg_catalog.set_config('graphlode.directory_lookup', '1', true);

        SELECT t.tenant_id, t.external_tenant_ref
          INTO v_hit_tid, v_hit_ref
          FROM graphlode.tenants t
         WHERE t.external_system = NEW.external_system
           AND (
               (
                   v_norm_partner IS NOT NULL
                   AND (
                       graphlode.normalize_partner_ref(t.external_tenant_ref, t.tenant_id) = v_norm_partner
                       OR graphlode.normalize_partner_ref(t.external_tenant_ref, NULL) = v_norm_partner
                   )
               )
               OR (
                   v_norm_comm IS NOT NULL
                   AND (
                       graphlode.normalize_partner_ref(t.external_tenant_ref, t.tenant_id) = v_norm_comm
                       OR graphlode.normalize_partner_ref(t.external_tenant_ref, NULL) = v_norm_comm
                   )
               )
           )
         LIMIT 1;

        PERFORM pg_catalog.set_config('graphlode.directory_lookup', v_prev_dir, true);

        IF v_hit_tid IS NOT NULL THEN
            PERFORM graphlode.raise_gl_error(
                'GL004',
                'WaiverExpiredError',
                v_hit_tid,
                NULL,
                pg_catalog.jsonb_build_object(
                    'engineer_id', NEW.engineer_id,
                    'staff_role', NEW.staff_role,
                    'external_system', NEW.external_system,
                    'partner_ref', NEW.partner_ref,
                    'commercial_partner_ref', NEW.commercial_partner_ref,
                    'conflicting_tenant_id', v_hit_tid,
                    'conflicting_external_tenant_ref', v_hit_ref,
                    'reason', 'customer_tenant_partner_forbidden_in_staff_roster'
                )
            );
        END IF;
    EXCEPTION
        WHEN OTHERS THEN
            PERFORM pg_catalog.set_config('graphlode.directory_lookup', v_prev_dir, true);
            RAISE;
    END;

    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.trg_enforce_staff_approver_separation()
    FROM PUBLIC, graphlode_app, graphlode_control;

DROP TRIGGER IF EXISTS trg_10_staff_approver_separation ON graphlode.capacity_allocations;
CREATE TRIGGER trg_10_staff_approver_separation
    BEFORE INSERT OR UPDATE ON graphlode.capacity_allocations
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_enforce_staff_approver_separation();

CREATE OR REPLACE FUNCTION graphlode.trg_enforce_tenant_not_staff_partner()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_norm_t1   TEXT;
    v_norm_t2   TEXT;
    v_hit_eng   TEXT;
    v_hit_role  TEXT;
    v_hit_pref  TEXT;
BEGIN
    v_norm_t1 := graphlode.normalize_partner_ref(NEW.external_tenant_ref, NEW.tenant_id);
    v_norm_t2 := graphlode.normalize_partner_ref(NEW.external_tenant_ref, NULL);
    IF v_norm_t1 IS NULL AND v_norm_t2 IS NULL THEN
        RETURN NEW;
    END IF;

    SELECT ca.engineer_id, ca.staff_role, ca.partner_ref
      INTO v_hit_eng, v_hit_role, v_hit_pref
      FROM graphlode.capacity_allocations ca
     WHERE ca.external_system = NEW.external_system
       AND (
           (
               v_norm_t1 IS NOT NULL
               AND (
                   graphlode.normalize_partner_ref(ca.partner_ref, NULL) = v_norm_t1
                   OR graphlode.normalize_partner_ref(ca.commercial_partner_ref, NULL) = v_norm_t1
               )
           )
           OR (
               v_norm_t2 IS NOT NULL
               AND (
                   graphlode.normalize_partner_ref(ca.partner_ref, NULL) = v_norm_t2
                   OR graphlode.normalize_partner_ref(ca.commercial_partner_ref, NULL) = v_norm_t2
               )
           )
       )
     LIMIT 1;

    IF v_hit_eng IS NOT NULL THEN
        PERFORM graphlode.raise_gl_error(
            'GL004',
            'WaiverExpiredError',
            NEW.tenant_id,
            NULL,
            pg_catalog.jsonb_build_object(
                'tenant_id', NEW.tenant_id,
                'external_system', NEW.external_system,
                'external_tenant_ref', NEW.external_tenant_ref,
                'conflicting_engineer_id', v_hit_eng,
                'conflicting_staff_role', v_hit_role,
                'conflicting_partner_ref', v_hit_pref,
                'reason', 'customer_tenant_partner_forbidden_in_staff_roster'
            )
        );
    END IF;

    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.trg_enforce_tenant_not_staff_partner()
    FROM PUBLIC, graphlode_app, graphlode_control;

DROP TRIGGER IF EXISTS trg_10_tenant_not_staff_partner ON graphlode.tenants;
CREATE TRIGGER trg_10_tenant_not_staff_partner
    BEFORE INSERT OR UPDATE ON graphlode.tenants
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_enforce_tenant_not_staff_partner();

-- 4. Update VOLATILE Conservation & Governance Constraint Trigger (GL003 staff_role='ENGINEER' guard)
CREATE OR REPLACE FUNCTION graphlode.fn_verify_conservation_batch()
RETURNS TRIGGER
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode, extensions
AS $$
DECLARE
    v_batch_count             BIGINT;
    v_debit_sum               NUMERIC(14,2);
    v_credit_sum              NUMERIC(14,2);
    v_fail_gl003              BOOLEAN;
    v_fail_gl004              BOOLEAN;
    v_fail_gl005_5a           BOOLEAN;
    v_has_var_unsigned        BOOLEAN;
    v_has_var_signed_hash     BOOLEAN;
    v_has_monetized_debit     BOOLEAN;
    v_has_bad_nonmon_val      BOOLEAN;
    v_has_forward             BOOLEAN;
    v_has_reversal            BOOLEAN;
    v_has_both_sides          BOOLEAN;
    v_has_pos_src             BOOLEAN;
    v_has_prepaid             BOOLEAN;
    v_cache_key               TEXT;
    v_gl2_rec                 RECORD;
    v_cur_sha                 CHAR(64);
    v_req_clearances          TEXT[];
    v_held_clearances         TEXT[];
    v_staff_role              TEXT;
    v_eng_rec                 RECORD;
    v_waiver_rec              RECORD;
    v_row                     RECORD;
    v_expected_val            NUMERIC(14,2);
    v_ev_agr_rec              RECORD;
    v_src_net                 NUMERIC(14,2);
    v_sink_rec                RECORD;
    v_mset_rec                RECORD;
    v_fwd_cnt                 BIGINT;
    v_rev_cnt                 BIGINT;
    v_ev_ts_rec               RECORD;
    v_ts_count                BIGINT;
    v_ts_hours                NUMERIC(14,2);
    v_net_ev_hours            NUMERIC(14,2);
    v_prepaid_rec             RECORD;
    v_net_burndown            NUMERIC(14,2);
    v_prepaid_cap             NUMERIC(14,2);
BEGIN
    v_cache_key := NEW.tenant_id || ':' || NEW.tx_batch_id::TEXT;
    IF pg_catalog.current_setting('graphlode._verified_batch_key', true) = v_cache_key THEN
        RETURN NULL;
    END IF;

    SELECT count(*),
           COALESCE(SUM(cl.debit_hours), 0.00),
           COALESCE(SUM(cl.credit_hours), 0.00),
           COALESCE(
               bool_or(
                   ca.engineer_id IS NULL
                   OR ca.staff_role <> 'ENGINEER'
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
                           OR (
                               cl.bucket <> 'ENGINEER_CAPACITY_SOURCE'
                               AND cl.debit_hours > 0
                               AND de.entity_type = 'rule_undo_receipt'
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
                   OR (
                       cl.provenance_entity_uid IS NOT NULL
                       AND cl.bucket <> 'ENGINEER_CAPACITY_SOURCE'
                       AND cl.debit_hours > 0
                       AND de.entity_type <> 'rule_revision'
                       AND (de.canonical_payload->>'external_agreement_ref') IS NOT NULL
                       AND (de.canonical_payload->>'external_agreement_ref') <> a.external_agreement_ref
                   )
               ),
               false
           ),
           COALESCE(
               bool_or(
                   cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                   AND a.ruleset_status <> 'SDM_SIGNED_OFF'
               ),
               false
           ),
           COALESCE(
               bool_or(
                   cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                   AND a.ruleset_status = 'SDM_SIGNED_OFF'
                   AND a.signed_terms_sha256 IS NOT NULL
               ),
               false
           ),
           COALESCE(
               bool_or(
                   cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                   AND cl.debit_hours > 0
               ),
               false
           ),
           COALESCE(
               bool_or(
                   cl.bucket IN (
                       'ENGINEER_CAPACITY_SOURCE',
                       'COVERED_AYCE_DELIVERY',
                       'PREPAID_BLOCK_BURNDOWN'
                   )
                   AND cl.economic_value <> 0.00
               ),
               false
           ),
           COALESCE(
               bool_or(
                   (cl.bucket = 'ENGINEER_CAPACITY_SOURCE' AND cl.credit_hours > 0)
                   OR (cl.bucket <> 'ENGINEER_CAPACITY_SOURCE' AND cl.debit_hours > 0)
               ),
               false
           ),
           COALESCE(
               bool_or(
                   (cl.bucket = 'ENGINEER_CAPACITY_SOURCE' AND cl.debit_hours > 0)
                   OR (cl.bucket <> 'ENGINEER_CAPACITY_SOURCE' AND cl.credit_hours > 0)
               ),
               false
           ),
           COALESCE(bool_or(cl.debit_hours > 0 AND cl.credit_hours > 0), false),
           COALESCE(
               bool_or(cl.bucket = 'ENGINEER_CAPACITY_SOURCE' AND cl.credit_hours > cl.debit_hours),
               false
           ),
           COALESCE(bool_or(cl.bucket = 'PREPAID_BLOCK_BURNDOWN'), false)
      INTO v_batch_count,
           v_debit_sum,
           v_credit_sum,
           v_fail_gl003,
           v_fail_gl004,
           v_fail_gl005_5a,
           v_has_var_unsigned,
           v_has_var_signed_hash,
           v_has_monetized_debit,
           v_has_bad_nonmon_val,
           v_has_forward,
           v_has_reversal,
           v_has_both_sides,
           v_has_pos_src,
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

    -- 1. GL001: LedgerImbalanceError (fail closed if < 2 visible batch rows OR debit != credit)
    IF COALESCE(v_batch_count, 0) < 2 OR v_debit_sum <> v_credit_sum THEN
        PERFORM graphlode.raise_gl_error(
            'GL001',
            'LedgerImbalanceError',
            NEW.tenant_id,
            NEW.tx_batch_id,
            pg_catalog.jsonb_build_object(
                'visible_batch_rows', COALESCE(v_batch_count, 0),
                'debit_hours_sum', COALESCE(v_debit_sum, 0.00)::NUMERIC(10,2)::TEXT,
                'credit_hours_sum', COALESCE(v_credit_sum, 0.00)::NUMERIC(10,2)::TEXT,
                'delta_hours', pg_catalog.abs(
                    COALESCE(v_debit_sum, 0.00) - COALESCE(v_credit_sum, 0.00)
                )::NUMERIC(10,2)::TEXT
            )
        );
    END IF;

    -- 2. GL002: RulesetUnsignedError (status check + signed_terms_sha256 drift guard)
    IF v_has_var_unsigned OR v_has_var_signed_hash THEN
        FOR v_gl2_rec IN
            SELECT min(cl.entry_id) AS first_entry,
                   a.agreement_id,
                   a.ruleset_status,
                   a.signed_terms_sha256
              FROM graphlode.conservation_ledger cl
              JOIN graphlode.agreements a
                ON a.tenant_id = cl.tenant_id
               AND a.agreement_id = cl.agreement_id
             WHERE cl.tenant_id = NEW.tenant_id
               AND cl.tx_batch_id = NEW.tx_batch_id
               AND cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
             GROUP BY a.agreement_id, a.ruleset_status, a.signed_terms_sha256
             ORDER BY min(cl.entry_id) ASC
        LOOP
            IF v_gl2_rec.ruleset_status <> 'SDM_SIGNED_OFF' THEN
                PERFORM graphlode.raise_gl_error(
                    'GL002',
                    'RulesetUnsignedError',
                    NEW.tenant_id,
                    NEW.tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'agreement_id', v_gl2_rec.agreement_id::TEXT,
                        'ruleset_status', v_gl2_rec.ruleset_status
                    )
                );
            END IF;

            IF v_gl2_rec.signed_terms_sha256 IS NOT NULL THEN
                v_cur_sha := graphlode.compute_agreement_terms_sha256(
                    NEW.tenant_id,
                    v_gl2_rec.agreement_id
                );
                IF v_cur_sha IS DISTINCT FROM v_gl2_rec.signed_terms_sha256 THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL002',
                        'RulesetUnsignedError',
                        NEW.tenant_id,
                        NEW.tx_batch_id,
                        pg_catalog.jsonb_build_object(
                            'agreement_id', v_gl2_rec.agreement_id::TEXT,
                            'ruleset_status', v_gl2_rec.ruleset_status,
                            'signed_terms_sha256', v_gl2_rec.signed_terms_sha256,
                            'current_terms_sha256', v_cur_sha,
                            'reason', 'signed_terms_fingerprint_drift'
                        )
                    );
                END IF;
            END IF;
        END LOOP;
    END IF;

    -- 3. GL003: ClearanceMismatchError (including non-engineer staff_role ineligibility)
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
            SELECT ca.held_clearances, ca.staff_role
              INTO v_held_clearances, v_staff_role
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
            ELSIF v_staff_role <> 'ENGINEER' THEN
                PERFORM graphlode.raise_gl_error(
                    'GL003',
                    'ClearanceMismatchError',
                    NEW.tenant_id,
                    NEW.tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'engineer_id', v_eng_rec.engineer_id,
                        'tenant_visible', true,
                        'staff_role', v_staff_role,
                        'reason', 'non_engineer_staff_role_ineligible',
                        'required_clearances', pg_catalog.to_jsonb(v_req_clearances),
                        'held_clearances', pg_catalog.to_jsonb(COALESCE(v_held_clearances, '{}'::TEXT[]))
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
    -- 5a. Agreement window, provenance presence/type/window, & clause-agreement binding
    IF v_fail_gl005_5a THEN
        FOR v_row IN
            SELECT cl.entry_id,
                   cl.event_id,
                   cl.agreement_id,
                   cl.engineer_id,
                   cl.bucket,
                   cl.realization_class,
                   cl.debit_hours,
                   cl.credit_hours,
                   cl.economic_value,
                   cl.provenance_entity_uid,
                   a.external_agreement_ref,
                   a.valid_window AS agreement_valid_window,
                   we.service_timestamp,
                   de.entity_type,
                   de.age_element_id,
                   de.valid_window AS de_valid_window,
                   de.tx_superseded_at AS de_superseded_at,
                   de.canonical_payload AS de_payload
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
             ORDER BY cl.entry_id ASC
        LOOP
            IF NOT (v_row.service_timestamp <@ v_row.agreement_valid_window) THEN
                PERFORM graphlode.raise_gl_error(
                    'GL005',
                    'EntitlementMismatchError',
                    NEW.tenant_id,
                    NEW.tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'agreement_id', v_row.agreement_id::TEXT,
                        'agreement_valid_window', v_row.agreement_valid_window::TEXT,
                        'service_timestamp', v_row.service_timestamp,
                        'bucket', v_row.bucket,
                        'provenance_entity_uid', v_row.provenance_entity_uid::TEXT,
                        'entity_type', v_row.entity_type,
                        'age_element_id', v_row.age_element_id,
                        'reason', 'service_timestamp_outside_agreement_window'
                    )
                );
            END IF;

            IF v_row.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
               AND v_row.provenance_entity_uid IS NULL
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL005',
                    'EntitlementMismatchError',
                    NEW.tenant_id,
                    NEW.tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'agreement_id', v_row.agreement_id::TEXT,
                        'agreement_valid_window', v_row.agreement_valid_window::TEXT,
                        'service_timestamp', v_row.service_timestamp,
                        'bucket', v_row.bucket,
                        'provenance_entity_uid', NULL,
                        'entity_type', NULL,
                        'age_element_id', NULL,
                        'reason', 'missing_provenance'
                    )
                );
            END IF;

            IF v_row.provenance_entity_uid IS NOT NULL THEN
                IF v_row.entity_type IS NULL
                   OR v_row.entity_type NOT IN (
                       'contract_clause',
                       'waiver',
                       'chatter_promise',
                       'rule_revision',
                       'rule_undo_receipt'
                   )
                   OR (
                       v_row.bucket <> 'ENGINEER_CAPACITY_SOURCE'
                       AND v_row.debit_hours > 0
                       AND v_row.entity_type = 'rule_undo_receipt'
                   )
                THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL005',
                        'EntitlementMismatchError',
                        NEW.tenant_id,
                        NEW.tx_batch_id,
                        pg_catalog.jsonb_build_object(
                            'agreement_id', v_row.agreement_id::TEXT,
                            'agreement_valid_window', v_row.agreement_valid_window::TEXT,
                            'service_timestamp', v_row.service_timestamp,
                            'bucket', v_row.bucket,
                            'provenance_entity_uid', v_row.provenance_entity_uid::TEXT,
                            'entity_type', v_row.entity_type,
                            'age_element_id', v_row.age_element_id,
                            'reason', 'ineligible_provenance_entity_type'
                        )
                    );
                END IF;

                IF v_row.entity_type IN ('contract_clause', 'rule_revision', 'rule_undo_receipt')
                   AND (
                       v_row.de_superseded_at IS NOT NULL
                       OR NOT (v_row.service_timestamp <@ v_row.de_valid_window)
                   )
                THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL005',
                        'EntitlementMismatchError',
                        NEW.tenant_id,
                        NEW.tx_batch_id,
                        pg_catalog.jsonb_build_object(
                            'agreement_id', v_row.agreement_id::TEXT,
                            'agreement_valid_window', v_row.agreement_valid_window::TEXT,
                            'service_timestamp', v_row.service_timestamp,
                            'bucket', v_row.bucket,
                            'provenance_entity_uid', v_row.provenance_entity_uid::TEXT,
                            'entity_type', v_row.entity_type,
                            'age_element_id', v_row.age_element_id,
                            'reason', 'invalid_provenance_window_or_superseded'
                        )
                    );
                END IF;

                IF v_row.bucket <> 'ENGINEER_CAPACITY_SOURCE'
                   AND v_row.debit_hours > 0
                   AND v_row.entity_type <> 'rule_revision'
                   AND (v_row.de_payload->>'external_agreement_ref') IS NOT NULL
                   AND (v_row.de_payload->>'external_agreement_ref') <> v_row.external_agreement_ref
                THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL005',
                        'EntitlementMismatchError',
                        NEW.tenant_id,
                        NEW.tx_batch_id,
                        pg_catalog.jsonb_build_object(
                            'agreement_id', v_row.agreement_id::TEXT,
                            'expected_external_agreement_ref', v_row.external_agreement_ref,
                            'clause_external_agreement_ref', v_row.de_payload->>'external_agreement_ref',
                            'provenance_entity_uid', v_row.provenance_entity_uid::TEXT,
                            'reason', 'clause_agreement_mismatch'
                        )
                    );
                END IF;
            END IF;
        END LOOP;
    END IF;

    -- 5b. Homogeneous batch polarity (blocks single-batch sink-to-sink credit reclassification)
    IF v_has_both_sides OR (v_has_forward AND v_has_reversal) THEN
        PERFORM graphlode.raise_gl_error(
            'GL005',
            'EntitlementMismatchError',
            NEW.tenant_id,
            NEW.tx_batch_id,
            pg_catalog.jsonb_build_object(
                'has_forward_legs', v_has_forward,
                'has_reversal_legs', v_has_reversal,
                'reason', 'invalid_reversal_economic_value'
            )
        );
    END IF;

    -- 5c. Server-authoritative economic_value check on non-monetized rows & forward debit sinks
    IF v_has_bad_nonmon_val THEN
        SELECT cl.event_id,
               cl.agreement_id,
               cl.bucket,
               cl.realization_class,
               cl.economic_value
          INTO v_row
          FROM graphlode.conservation_ledger cl
         WHERE cl.tenant_id = NEW.tenant_id
           AND cl.tx_batch_id = NEW.tx_batch_id
           AND cl.bucket IN (
               'ENGINEER_CAPACITY_SOURCE',
               'COVERED_AYCE_DELIVERY',
               'PREPAID_BLOCK_BURNDOWN'
           )
           AND cl.economic_value <> 0.00
         ORDER BY cl.entry_id ASC
         LIMIT 1;

        IF FOUND THEN
            PERFORM graphlode.raise_gl_error(
                'GL005',
                'EntitlementMismatchError',
                NEW.tenant_id,
                NEW.tx_batch_id,
                pg_catalog.jsonb_build_object(
                    'event_id', v_row.event_id::TEXT,
                    'agreement_id', v_row.agreement_id::TEXT,
                    'bucket', v_row.bucket,
                    'realization_class', v_row.realization_class,
                    'expected_economic_value', '0.00',
                    'supplied_economic_value', v_row.economic_value::NUMERIC(14,2)::TEXT,
                    'reason', 'economic_value_rate_mismatch'
                )
            );
        END IF;
    END IF;

    IF v_has_monetized_debit THEN
        SELECT sub.event_id,
               sub.agreement_id,
               sub.bucket,
               sub.realization_class,
               sub.economic_value,
               sub.expected_val
          INTO v_row
          FROM (
              SELECT cl.entry_id,
                     cl.event_id,
                     cl.agreement_id,
                     cl.bucket,
                     cl.realization_class,
                     cl.economic_value,
                     graphlode.compute_expected_ledger_economic_value(
                         NEW.tenant_id,
                         cl.event_id,
                         cl.agreement_id,
                         cl.engineer_id,
                         cl.bucket,
                         cl.realization_class,
                         cl.debit_hours,
                         cl.credit_hours,
                         cl.provenance_entity_uid
                     ) AS expected_val
                FROM graphlode.conservation_ledger cl
               WHERE cl.tenant_id = NEW.tenant_id
                 AND cl.tx_batch_id = NEW.tx_batch_id
                 AND cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                 AND cl.debit_hours > 0
               ORDER BY cl.entry_id ASC
          ) sub
         WHERE sub.economic_value <> sub.expected_val
         ORDER BY sub.entry_id ASC
         LIMIT 1;

        IF FOUND THEN
            PERFORM graphlode.raise_gl_error(
                'GL005',
                'EntitlementMismatchError',
                NEW.tenant_id,
                NEW.tx_batch_id,
                pg_catalog.jsonb_build_object(
                    'event_id', v_row.event_id::TEXT,
                    'agreement_id', v_row.agreement_id::TEXT,
                    'bucket', v_row.bucket,
                    'realization_class', v_row.realization_class,
                    'expected_economic_value', v_row.expected_val::NUMERIC(14,2)::TEXT,
                    'supplied_economic_value', v_row.economic_value::NUMERIC(14,2)::TEXT,
                    'reason', 'economic_value_rate_mismatch'
                )
            );
        END IF;
    END IF;

    -- 5d. Reversal receipt provenance, all-5-bucket non-negativity & monetized multiset parity
    IF v_has_reversal THEN
        FOR v_row IN
            SELECT cl.entry_id,
                   cl.event_id,
                   cl.agreement_id,
                   cl.bucket,
                   cl.realization_class,
                   cl.debit_hours,
                   cl.credit_hours,
                   cl.economic_value,
                   cl.provenance_entity_uid,
                   de.entity_type,
                   de.tx_superseded_at
              FROM graphlode.conservation_ledger cl
              LEFT JOIN graphlode.domain_entities de
                ON de.tenant_id = cl.tenant_id
               AND de.entity_uid = cl.provenance_entity_uid
             WHERE cl.tenant_id = NEW.tenant_id
               AND cl.tx_batch_id = NEW.tx_batch_id
               AND (
                   (cl.bucket = 'ENGINEER_CAPACITY_SOURCE' AND cl.debit_hours > 0)
                   OR (cl.bucket <> 'ENGINEER_CAPACITY_SOURCE' AND cl.credit_hours > 0)
               )
             ORDER BY cl.entry_id ASC
        LOOP
            IF v_row.provenance_entity_uid IS NULL
               OR v_row.entity_type IS DISTINCT FROM 'rule_undo_receipt'
               OR v_row.tx_superseded_at IS NOT NULL
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL005',
                    'EntitlementMismatchError',
                    NEW.tenant_id,
                    NEW.tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'event_id', v_row.event_id::TEXT,
                        'agreement_id', v_row.agreement_id::TEXT,
                        'bucket', v_row.bucket,
                        'provenance_entity_uid', v_row.provenance_entity_uid::TEXT,
                        'entity_type', v_row.entity_type,
                        'reason', 'invalid_reversal_economic_value'
                    )
                );
            END IF;
        END LOOP;

        FOR v_ev_agr_rec IN
            SELECT cl.event_id, cl.agreement_id, min(cl.entry_id) AS first_entry
              FROM graphlode.conservation_ledger cl
             WHERE cl.tenant_id = NEW.tenant_id
               AND cl.tx_batch_id = NEW.tx_batch_id
             GROUP BY cl.event_id, cl.agreement_id
             ORDER BY min(cl.entry_id) ASC
        LOOP
            SELECT COALESCE(SUM(cl2.credit_hours - cl2.debit_hours), 0.00)
              INTO v_src_net
              FROM graphlode.conservation_ledger cl2
             WHERE cl2.tenant_id = NEW.tenant_id
               AND cl2.event_id = v_ev_agr_rec.event_id
               AND cl2.agreement_id = v_ev_agr_rec.agreement_id
               AND cl2.bucket = 'ENGINEER_CAPACITY_SOURCE';

            IF v_src_net < 0.00 THEN
                PERFORM graphlode.raise_gl_error(
                    'GL005',
                    'EntitlementMismatchError',
                    NEW.tenant_id,
                    NEW.tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'event_id', v_ev_agr_rec.event_id::TEXT,
                        'agreement_id', v_ev_agr_rec.agreement_id::TEXT,
                        'bucket', 'ENGINEER_CAPACITY_SOURCE',
                        'net_hours', v_src_net::NUMERIC(10,2)::TEXT,
                        'reason', 'invalid_reversal_economic_value'
                    )
                );
            END IF;

            FOR v_sink_rec IN
                SELECT cl2.bucket,
                       COALESCE(cl2.realization_class, '') AS rclass,
                       COALESCE(SUM(cl2.debit_hours - cl2.credit_hours), 0.00) AS net_hrs,
                       COALESCE(
                           SUM(
                               CASE
                                   WHEN cl2.debit_hours > 0 THEN cl2.economic_value
                                   WHEN cl2.credit_hours > 0 THEN -cl2.economic_value
                                   ELSE 0.00
                               END
                           ),
                           0.00
                       ) AS net_val
                  FROM graphlode.conservation_ledger cl2
                 WHERE cl2.tenant_id = NEW.tenant_id
                   AND cl2.event_id = v_ev_agr_rec.event_id
                   AND cl2.agreement_id = v_ev_agr_rec.agreement_id
                   AND cl2.bucket <> 'ENGINEER_CAPACITY_SOURCE'
                 GROUP BY cl2.bucket, COALESCE(cl2.realization_class, '')
            LOOP
                IF v_sink_rec.net_hrs < 0.00
                   OR v_sink_rec.net_val < 0.00
                   OR (v_sink_rec.net_hrs = 0.00 AND v_sink_rec.net_val <> 0.00)
                THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL005',
                        'EntitlementMismatchError',
                        NEW.tenant_id,
                        NEW.tx_batch_id,
                        pg_catalog.jsonb_build_object(
                            'event_id', v_ev_agr_rec.event_id::TEXT,
                            'agreement_id', v_ev_agr_rec.agreement_id::TEXT,
                            'bucket', v_sink_rec.bucket,
                            'realization_class', NULLIF(v_sink_rec.rclass, ''),
                            'net_hours', v_sink_rec.net_hrs::NUMERIC(10,2)::TEXT,
                            'net_economic_value', v_sink_rec.net_val::NUMERIC(14,2)::TEXT,
                            'reason', 'invalid_reversal_economic_value'
                        )
                    );
                END IF;
            END LOOP;
        END LOOP;

        FOR v_mset_rec IN
            SELECT DISTINCT
                   cl.event_id,
                   cl.agreement_id,
                   cl.bucket,
                   COALESCE(cl.realization_class, '') AS rclass,
                   cl.credit_hours,
                   cl.economic_value
              FROM graphlode.conservation_ledger cl
             WHERE cl.tenant_id = NEW.tenant_id
               AND cl.tx_batch_id = NEW.tx_batch_id
               AND cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
               AND cl.credit_hours > 0
        LOOP
            SELECT COUNT(*) FILTER (
                       WHERE cl2.debit_hours = v_mset_rec.credit_hours
                         AND cl2.credit_hours = 0.00
                         AND cl2.economic_value = v_mset_rec.economic_value
                   ),
                   COUNT(*) FILTER (
                       WHERE cl2.credit_hours = v_mset_rec.credit_hours
                         AND cl2.debit_hours = 0.00
                         AND cl2.economic_value = v_mset_rec.economic_value
                   )
              INTO v_fwd_cnt, v_rev_cnt
              FROM graphlode.conservation_ledger cl2
             WHERE cl2.tenant_id = NEW.tenant_id
               AND cl2.event_id = v_mset_rec.event_id
               AND cl2.agreement_id = v_mset_rec.agreement_id
               AND cl2.bucket = v_mset_rec.bucket
               AND COALESCE(cl2.realization_class, '') = v_mset_rec.rclass;

            IF v_rev_cnt > v_fwd_cnt THEN
                PERFORM graphlode.raise_gl_error(
                    'GL005',
                    'EntitlementMismatchError',
                    NEW.tenant_id,
                    NEW.tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'event_id', v_mset_rec.event_id::TEXT,
                        'agreement_id', v_mset_rec.agreement_id::TEXT,
                        'bucket', v_mset_rec.bucket,
                        'realization_class', NULLIF(v_mset_rec.rclass, ''),
                        'credit_hours', v_mset_rec.credit_hours::NUMERIC(10,2)::TEXT,
                        'economic_value', v_mset_rec.economic_value::NUMERIC(14,2)::TEXT,
                        'forward_leg_count', v_fwd_cnt,
                        'reversal_leg_count', v_rev_cnt,
                        'reason', 'invalid_reversal_economic_value'
                    )
                );
            END IF;
        END LOOP;
    END IF;

    -- 5e. Cumulative event timesheet_entry hours ceiling (single set-based lateral scan)
    IF v_has_pos_src THEN
        SELECT b_ev.event_id,
               ts.ts_hours,
               tot.net_ev_hours
          INTO v_ev_ts_rec
          FROM (
              SELECT cl.event_id, min(cl.entry_id) AS first_entry
                FROM graphlode.conservation_ledger cl
               WHERE cl.tenant_id = NEW.tenant_id
                 AND cl.tx_batch_id = NEW.tx_batch_id
               GROUP BY cl.event_id
              HAVING COALESCE(
                         SUM(cl.credit_hours - cl.debit_hours)
                             FILTER (WHERE cl.bucket = 'ENGINEER_CAPACITY_SOURCE'),
                         0.00
                     ) > 0.00
          ) b_ev
          CROSS JOIN LATERAL (
              SELECT COUNT(*) AS ts_count,
                     COALESCE(
                         SUM(
                             CASE
                                 WHEN pg_catalog.btrim(COALESCE(de.canonical_payload->>'hours', '')) ~ '^-?[0-9]+(\.[0-9]+)?$'
                                     THEN pg_catalog.btrim(de.canonical_payload->>'hours')::NUMERIC(14,2)
                                 ELSE 0.00
                             END
                         ),
                         0.00
                     ) AS ts_hours
                FROM graphlode.domain_entities de
               WHERE de.tenant_id = NEW.tenant_id
                 AND de.entity_type = 'timesheet_entry'
                 AND de.tx_superseded_at IS NULL
                 AND de.canonical_payload->>'event_id' = b_ev.event_id::TEXT
          ) ts
          CROSS JOIN LATERAL (
              SELECT COALESCE(SUM(cl2.credit_hours - cl2.debit_hours), 0.00) AS net_ev_hours
                FROM graphlode.conservation_ledger cl2
               WHERE cl2.tenant_id = NEW.tenant_id
                 AND cl2.event_id = b_ev.event_id
                 AND cl2.bucket = 'ENGINEER_CAPACITY_SOURCE'
          ) tot
         WHERE ts.ts_count > 0
           AND tot.net_ev_hours > ts.ts_hours
         ORDER BY b_ev.first_entry ASC
         LIMIT 1;

        IF FOUND THEN
            PERFORM graphlode.raise_gl_error(
                'GL005',
                'EntitlementMismatchError',
                NEW.tenant_id,
                NEW.tx_batch_id,
                pg_catalog.jsonb_build_object(
                    'event_id', v_ev_ts_rec.event_id::TEXT,
                    'timesheet_hours', v_ev_ts_rec.ts_hours::NUMERIC(10,2)::TEXT,
                    'net_settled_hours', v_ev_ts_rec.net_ev_hours::NUMERIC(10,2)::TEXT,
                    'reason', 'event_timesheet_hours_exceeded'
                )
            );
        END IF;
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

-- 5. Filter `probe_candidate_batches` strictly to `ca.staff_role = 'ENGINEER'`
CREATE OR REPLACE FUNCTION graphlode_ops.probe_candidate_batches(
    p_batches JSONB
) RETURNS TABLE (
    event_id           UUID,
    passed             BOOLEAN,
    gl_code            TEXT,
    error_detail       JSONB,
    cand_hard_cash     NUMERIC(14,2),
    cand_salaried_cost NUMERIC(14,2),
    cand_goodwill      NUMERIC(14,2)
)
LANGUAGE plpgsql
VOLATILE
SECURITY INVOKER
SET search_path = pg_catalog, graphlode, graphlode_ops, extensions
AS $$
DECLARE
    v_session_tid       TEXT;
    v_probe_receipt_uid UUID;
    v_seen_events       UUID[] := '{}'::UUID[];
    v_neutral_prepaid   JSONB  := '{}'::JSONB;
    v_item              JSONB;
    v_leg               JSONB;
    v_event_id          UUID;
    v_agreement_id      UUID;
    v_base_eng          TEXT;
    v_eff_eng           TEXT;
    v_neutral_batch     UUID;
    v_cand_batch        UUID;
    v_restore_batch     UUID;
    v_unrev_rec         RECORD;
    v_idx               BIGINT;
    v_neutral_src_hrs   NUMERIC(14,2);
    v_ev_prepaid_hrs    NUMERIC(14,2);
    v_leg_bucket        TEXT;
    v_leg_rclass        TEXT;
    v_leg_debit         NUMERIC(10,2);
    v_leg_credit        NUMERIC(10,2);
    v_leg_val           NUMERIC(14,2);
    v_signed_val        NUMERIC(14,2);
    v_cash_sum          NUMERIC(14,2);
    v_sal_sum           NUMERIC(14,2);
    v_gw_sum            NUMERIC(14,2);
    v_sqlstate          TEXT;
    v_detail_txt        TEXT;
    v_msg_txt           TEXT;
    v_detail_json       JSONB;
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

    SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;

    v_probe_receipt_uid := pg_catalog.gen_random_uuid();
    INSERT INTO graphlode.domain_entities (
        entity_uid, tenant_id, external_system, external_entity_ref,
        entity_type, schema_version, canonical_payload, valid_window
    ) VALUES (
        v_probe_receipt_uid,
        v_session_tid,
        'graphlode_local',
        'probe_neutralize:' || v_probe_receipt_uid::TEXT,
        'rule_undo_receipt',
        '1.0.0',
        '{"probe_ephemeral": true}'::jsonb,
        '[-infinity,infinity)'::tstzrange
    );

    SELECT ARRAY(
               SELECT DISTINCT (elem->>'event_id')::UUID
                 FROM pg_catalog.jsonb_array_elements(p_batches) AS elem
           )
      INTO v_seen_events;

    SELECT ca.engineer_id
      INTO v_eff_eng
      FROM graphlode.capacity_allocations ca
      JOIN graphlode.tenants t
        ON t.tenant_id = v_session_tid
     WHERE ca.staff_role = 'ENGINEER'
       AND COALESCE(t.required_clearances, '{}'::TEXT[])
           <@ COALESCE(ca.held_clearances, '{}'::TEXT[])
     ORDER BY ca.engineer_id ASC
     LIMIT 1;
    v_eff_eng := COALESCE(v_eff_eng, p_batches->0->>'baseline_engineer_id');

    -- Pass 1 Fast Path: Bulk single-batch unreversed multiset neutralization across all probed events
    DECLARE
        v_bulk_ok BOOLEAN := false;
    BEGIN
        BEGIN
            v_neutral_batch := pg_catalog.gen_random_uuid();

            WITH non_mon_sinks AS (
                SELECT cl.event_id,
                       cl.agreement_id,
                       cl.bucket,
                       NULL::TEXT AS realization_class,
                       SUM(cl.debit_hours - cl.credit_hours) AS credit_hrs,
                       0.00::NUMERIC(14,2) AS econ_val
                  FROM graphlode.conservation_ledger cl
                 WHERE cl.tenant_id = v_session_tid
                   AND cl.event_id = ANY(v_seen_events)
                   AND cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                 GROUP BY cl.event_id, cl.agreement_id, cl.bucket
                HAVING SUM(cl.debit_hours - cl.credit_hours) > 0.00
            ),
            mon_sinks AS (
                SELECT cl.event_id,
                       cl.agreement_id,
                       cl.bucket,
                       cl.realization_class,
                       (CASE WHEN cl.debit_hours > 0 THEN cl.debit_hours ELSE cl.credit_hours END) AS credit_hrs,
                       cl.economic_value AS econ_val,
                       COUNT(*) FILTER (WHERE cl.debit_hours > 0 AND cl.credit_hours = 0.00)
                       - COUNT(*) FILTER (WHERE cl.credit_hours > 0 AND cl.debit_hours = 0.00) AS unrev_cnt
                  FROM graphlode.conservation_ledger cl
                 WHERE cl.tenant_id = v_session_tid
                   AND cl.event_id = ANY(v_seen_events)
                   AND cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                 GROUP BY cl.event_id,
                          cl.agreement_id,
                          cl.bucket,
                          cl.realization_class,
                          (CASE WHEN cl.debit_hours > 0 THEN cl.debit_hours ELSE cl.credit_hours END),
                          cl.economic_value
                HAVING COUNT(*) FILTER (WHERE cl.debit_hours > 0 AND cl.credit_hours = 0.00)
                     - COUNT(*) FILTER (WHERE cl.credit_hours > 0 AND cl.debit_hours = 0.00) > 0
            ),
            all_rev_sinks AS (
                SELECT event_id, agreement_id, bucket, realization_class, credit_hrs, econ_val
                  FROM non_mon_sinks
                UNION ALL
                SELECT ms.event_id, ms.agreement_id, ms.bucket, ms.realization_class, ms.credit_hrs, ms.econ_val
                  FROM mon_sinks ms
                  CROSS JOIN LATERAL pg_catalog.generate_series(1, ms.unrev_cnt)
            ),
            src_offsets AS (
                SELECT event_id,
                       agreement_id,
                       SUM(credit_hrs) AS debit_hrs
                  FROM all_rev_sinks
                 GROUP BY event_id, agreement_id
            )
            INSERT INTO graphlode.conservation_ledger (
                tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                engineer_id, bucket, realization_class, debit_hours, credit_hours,
                economic_value, provenance_entity_uid, prev_hash, row_hash
            )
            SELECT v_neutral_batch,
                   v_session_tid,
                   0,
                   ars.event_id,
                   ars.agreement_id,
                   v_eff_eng,
                   ars.bucket,
                   ars.realization_class,
                   0.00,
                   ars.credit_hrs,
                   ars.econ_val,
                   v_probe_receipt_uid,
                   pg_catalog.repeat('0', 64),
                   pg_catalog.repeat('0', 64)
              FROM all_rev_sinks ars
            UNION ALL
            SELECT v_neutral_batch,
                   v_session_tid,
                   0,
                   so.event_id,
                   so.agreement_id,
                   v_eff_eng,
                   'ENGINEER_CAPACITY_SOURCE',
                   NULL,
                   so.debit_hrs,
                   0.00,
                   0.00,
                   v_probe_receipt_uid,
                   pg_catalog.repeat('0', 64),
                   pg_catalog.repeat('0', 64)
              FROM src_offsets so;

            IF FOUND THEN
                SET CONSTRAINTS ALL IMMEDIATE;
                SET CONSTRAINTS ALL DEFERRED;

                SELECT COALESCE(
                           pg_catalog.jsonb_object_agg(
                               cl.event_id::TEXT,
                               pg_catalog.jsonb_build_object(
                                   'hours', cl.credit_hours::NUMERIC(10,2)::TEXT,
                                   'engineer_id', v_eff_eng
                               )
                           ),
                           '{}'::jsonb
                       )
                  INTO v_neutral_prepaid
                  FROM graphlode.conservation_ledger cl
                 WHERE cl.tenant_id = v_session_tid
                   AND cl.tx_batch_id = v_neutral_batch
                   AND cl.bucket = 'PREPAID_BLOCK_BURNDOWN'
                   AND cl.credit_hours > 0.00;
            END IF;

            v_bulk_ok := true;
        EXCEPTION WHEN OTHERS THEN
            SET CONSTRAINTS ALL DEFERRED;
            v_bulk_ok := false;
        END;

        IF NOT v_bulk_ok THEN
            v_seen_events := '{}'::UUID[];
            FOR v_item IN SELECT value FROM pg_catalog.jsonb_array_elements(p_batches)
            LOOP
                v_event_id     := (v_item->>'event_id')::UUID;
                v_agreement_id := (v_item->>'agreement_id')::UUID;
                v_base_eng     := COALESCE(v_eff_eng, v_item->>'baseline_engineer_id');
                IF v_event_id = ANY(v_seen_events) THEN
                    CONTINUE;
                END IF;
                v_seen_events := pg_catalog.array_append(v_seen_events, v_event_id);

                BEGIN
                    v_neutral_batch   := pg_catalog.gen_random_uuid();
                    v_neutral_src_hrs := 0.00;
                    v_ev_prepaid_hrs  := 0.00;

                    FOR v_unrev_rec IN
                        SELECT cl.agreement_id,
                               cl.bucket,
                               SUM(cl.debit_hours - cl.credit_hours) AS net_hrs
                          FROM graphlode.conservation_ledger cl
                         WHERE cl.tenant_id = v_session_tid
                           AND cl.event_id = v_event_id
                           AND cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                         GROUP BY cl.agreement_id, cl.bucket
                        HAVING SUM(cl.debit_hours - cl.credit_hours) > 0.00
                    LOOP
                        INSERT INTO graphlode.conservation_ledger (
                            tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                            engineer_id, bucket, realization_class, debit_hours, credit_hours,
                            economic_value, provenance_entity_uid, prev_hash, row_hash
                        ) VALUES (
                            v_neutral_batch, v_session_tid, 0, v_event_id, v_unrev_rec.agreement_id,
                            v_base_eng, v_unrev_rec.bucket, NULL, 0.00, v_unrev_rec.net_hrs,
                            0.00, v_probe_receipt_uid, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
                        );
                        v_neutral_src_hrs := v_neutral_src_hrs + v_unrev_rec.net_hrs;
                        IF v_unrev_rec.bucket = 'PREPAID_BLOCK_BURNDOWN'
                           AND v_unrev_rec.agreement_id = v_agreement_id
                        THEN
                            v_ev_prepaid_hrs := v_ev_prepaid_hrs + v_unrev_rec.net_hrs;
                        END IF;
                    END LOOP;

                    FOR v_unrev_rec IN
                        SELECT cl.agreement_id,
                               cl.bucket,
                               cl.realization_class,
                               CASE WHEN cl.debit_hours > 0 THEN cl.debit_hours ELSE cl.credit_hours END AS hrs,
                               cl.economic_value,
                               COUNT(*) FILTER (WHERE cl.debit_hours > 0 AND cl.credit_hours = 0.00)
                               - COUNT(*) FILTER (WHERE cl.credit_hours > 0 AND cl.debit_hours = 0.00) AS unrev_cnt
                          FROM graphlode.conservation_ledger cl
                         WHERE cl.tenant_id = v_session_tid
                           AND cl.event_id = v_event_id
                           AND cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                         GROUP BY cl.agreement_id,
                                  cl.bucket,
                                  cl.realization_class,
                                  CASE WHEN cl.debit_hours > 0 THEN cl.debit_hours ELSE cl.credit_hours END,
                                  cl.economic_value
                        HAVING COUNT(*) FILTER (WHERE cl.debit_hours > 0 AND cl.credit_hours = 0.00)
                             - COUNT(*) FILTER (WHERE cl.credit_hours > 0 AND cl.debit_hours = 0.00) > 0
                    LOOP
                        FOR v_idx IN 1..v_unrev_rec.unrev_cnt
                        LOOP
                            INSERT INTO graphlode.conservation_ledger (
                                tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                                engineer_id, bucket, realization_class, debit_hours, credit_hours,
                                economic_value, provenance_entity_uid, prev_hash, row_hash
                            ) VALUES (
                                v_neutral_batch, v_session_tid, 0, v_event_id, v_unrev_rec.agreement_id,
                                v_base_eng, v_unrev_rec.bucket, v_unrev_rec.realization_class,
                                0.00, v_unrev_rec.hrs, v_unrev_rec.economic_value,
                                v_probe_receipt_uid, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
                            );
                            v_neutral_src_hrs := v_neutral_src_hrs + v_unrev_rec.hrs;
                        END LOOP;
                    END LOOP;

                    IF v_neutral_src_hrs > 0.00 THEN
                        FOR v_unrev_rec IN
                            SELECT cl.agreement_id, SUM(cl.credit_hours) AS agr_rev_hrs
                              FROM graphlode.conservation_ledger cl
                             WHERE cl.tenant_id = v_session_tid
                               AND cl.tx_batch_id = v_neutral_batch
                               AND cl.bucket <> 'ENGINEER_CAPACITY_SOURCE'
                             GROUP BY cl.agreement_id
                        LOOP
                            INSERT INTO graphlode.conservation_ledger (
                                tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                                engineer_id, bucket, realization_class, debit_hours, credit_hours,
                                economic_value, provenance_entity_uid, prev_hash, row_hash
                            ) VALUES (
                                v_neutral_batch, v_session_tid, 0, v_event_id, v_unrev_rec.agreement_id,
                                v_base_eng, 'ENGINEER_CAPACITY_SOURCE', NULL,
                                v_unrev_rec.agr_rev_hrs, 0.00, 0.00,
                                v_probe_receipt_uid, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
                            );
                        END LOOP;
                        SET CONSTRAINTS ALL IMMEDIATE;
                        SET CONSTRAINTS ALL DEFERRED;
                        IF v_ev_prepaid_hrs > 0.00 THEN
                            v_neutral_prepaid := v_neutral_prepaid || pg_catalog.jsonb_build_object(
                                v_event_id::TEXT,
                                pg_catalog.jsonb_build_object(
                                    'hours', v_ev_prepaid_hrs::NUMERIC(10,2)::TEXT,
                                    'engineer_id', v_base_eng
                                )
                            );
                        END IF;
                    END IF;
                EXCEPTION WHEN OTHERS THEN
                    SET CONSTRAINTS ALL DEFERRED;
                END;
            END LOOP;
        END IF;
    END;

    -- Pass 2 Fast Path: Single-statement bulk insert + verification when all candidate legs are forward
    DECLARE
        v_has_rev_cand BOOLEAN;
        v_p2_row       RECORD;
    BEGIN
        SELECT COALESCE(
                   bool_or(
                       ((leg->>'bucket') = 'ENGINEER_CAPACITY_SOURCE'
                        AND COALESCE((leg->>'debit_hours')::NUMERIC(10,2), 0.00) > 0.00)
                       OR ((leg->>'bucket') <> 'ENGINEER_CAPACITY_SOURCE'
                           AND COALESCE((leg->>'credit_hours')::NUMERIC(10,2), 0.00) > 0.00)
                   ),
                   false
               )
          INTO v_has_rev_cand
          FROM pg_catalog.jsonb_array_elements(p_batches) AS itm,
               pg_catalog.jsonb_array_elements(itm->'legs') AS leg;

        IF NOT v_has_rev_cand THEN
            DECLARE
                v_p2_totals JSONB;
                v_p2_elem   JSONB;
            BEGIN
                WITH numbered_items AS (
                    SELECT ord,
                           pg_catalog.gen_random_uuid() AS batch_id,
                           (itm->>'event_id')::UUID AS item_event_id,
                           itm
                      FROM pg_catalog.jsonb_array_elements(p_batches) WITH ORDINALITY AS t(itm, ord)
                ),
                expanded_legs AS (
                    SELECT ni.ord,
                           l.leg_ord,
                           ni.batch_id,
                           ni.item_event_id,
                           (l.leg->>'event_id')::UUID AS leg_ev_id,
                           (l.leg->>'agreement_id')::UUID AS leg_agr_id,
                           l.leg->>'engineer_id' AS leg_eng,
                           l.leg->>'bucket' AS leg_bucket,
                           NULLIF(l.leg->>'realization_class', '') AS leg_rclass,
                           COALESCE((l.leg->>'debit_hours')::NUMERIC(10,2), 0.00) AS leg_debit,
                           COALESCE((l.leg->>'credit_hours')::NUMERIC(10,2), 0.00) AS leg_credit,
                           (l.leg->>'economic_value')::NUMERIC(14,2) AS leg_supplied_val,
                           NULLIF(l.leg->>'provenance_entity_uid', '')::UUID AS leg_prov
                      FROM numbered_items ni,
                           LATERAL pg_catalog.jsonb_array_elements(ni.itm->'legs')
                               WITH ORDINALITY AS l(leg, leg_ord)
                     ORDER BY ni.ord ASC, l.leg_ord ASC
                ),
                inserted_rows AS (
                    INSERT INTO graphlode.conservation_ledger (
                        tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                        engineer_id, bucket, realization_class, debit_hours, credit_hours,
                        economic_value, provenance_entity_uid, prev_hash, row_hash
                    )
                    SELECT el.batch_id,
                           v_session_tid,
                           0,
                           el.leg_ev_id,
                           el.leg_agr_id,
                           el.leg_eng,
                           el.leg_bucket,
                           el.leg_rclass,
                           el.leg_debit,
                           el.leg_credit,
                           COALESCE(
                               el.leg_supplied_val,
                               graphlode.compute_expected_ledger_economic_value(
                                   v_session_tid,
                                   el.leg_ev_id,
                                   el.leg_agr_id,
                                   el.leg_eng,
                                   el.leg_bucket,
                                   el.leg_rclass,
                                   el.leg_debit,
                                   el.leg_credit,
                                   el.leg_prov
                               )
                           ),
                           el.leg_prov,
                           pg_catalog.repeat('0', 64),
                           pg_catalog.repeat('0', 64)
                      FROM expanded_legs el
                    RETURNING tx_batch_id, bucket, realization_class, debit_hours, economic_value
                ),
                per_item_totals AS (
                    SELECT ni.ord,
                           ni.item_event_id AS ev_id,
                           COALESCE(
                               SUM(CASE WHEN ir.debit_hours > 0 THEN ir.economic_value ELSE -ir.economic_value END)
                                   FILTER (WHERE ir.bucket <> 'ENGINEER_CAPACITY_SOURCE' AND ir.realization_class = 'HARD_EXTERNAL_CASH'),
                               0.00
                           ) AS cash_val,
                           COALESCE(
                               SUM(CASE WHEN ir.debit_hours > 0 THEN ir.economic_value ELSE -ir.economic_value END)
                                   FILTER (WHERE ir.bucket <> 'ENGINEER_CAPACITY_SOURCE' AND ir.realization_class = 'INTERCEPTED_SALARIED_HOURS'),
                               0.00
                           ) AS sal_val,
                           COALESCE(
                               SUM(CASE WHEN ir.debit_hours > 0 THEN ir.economic_value ELSE -ir.economic_value END)
                                   FILTER (WHERE ir.bucket <> 'ENGINEER_CAPACITY_SOURCE' AND ir.realization_class = 'QBR_GOODWILL_MEMO'),
                               0.00
                           ) AS gw_val
                      FROM numbered_items ni
                      LEFT JOIN inserted_rows ir
                        ON ir.tx_batch_id = ni.batch_id
                     GROUP BY ni.ord, ni.item_event_id
                )
                SELECT COALESCE(
                           pg_catalog.jsonb_agg(
                               pg_catalog.jsonb_build_object(
                                   'ev_id', pit.ev_id::TEXT,
                                   'cash_val', pit.cash_val::NUMERIC(14,2)::TEXT,
                                   'sal_val', pit.sal_val::NUMERIC(14,2)::TEXT,
                                   'gw_val', pit.gw_val::NUMERIC(14,2)::TEXT
                               )
                               ORDER BY pit.ord ASC
                           ),
                           '[]'::jsonb
                       )
                  INTO v_p2_totals
                  FROM per_item_totals pit;

                SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;
                SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;

                FOR v_p2_elem IN SELECT value FROM pg_catalog.jsonb_array_elements(v_p2_totals)
                LOOP
                    event_id           := (v_p2_elem->>'ev_id')::UUID;
                    passed             := true;
                    gl_code            := NULL;
                    error_detail       := NULL;
                    cand_hard_cash     := (v_p2_elem->>'cash_val')::NUMERIC(14,2);
                    cand_salaried_cost := (v_p2_elem->>'sal_val')::NUMERIC(14,2);
                    cand_goodwill      := (v_p2_elem->>'gw_val')::NUMERIC(14,2);
                    RETURN NEXT;
                END LOOP;
                RETURN;
            EXCEPTION WHEN OTHERS THEN
                SET CONSTRAINTS ALL DEFERRED;
            END;
        END IF;
    END;

    -- Pass 2 Fallback: Chronological per-ticket subtransactions retaining passing mutations for GL006
    FOR v_item IN SELECT value FROM pg_catalog.jsonb_array_elements(p_batches)
    LOOP
        v_event_id     := (v_item->>'event_id')::UUID;
        v_agreement_id := (v_item->>'agreement_id')::UUID;
        v_cand_batch   := pg_catalog.gen_random_uuid();
        v_cash_sum     := 0.00;
        v_sal_sum      := 0.00;
        v_gw_sum       := 0.00;

        BEGIN
            FOR v_leg IN SELECT value FROM pg_catalog.jsonb_array_elements(v_item->'legs')
            LOOP
                v_leg_bucket := v_leg->>'bucket';
                v_leg_rclass := NULLIF(v_leg->>'realization_class', '');
                v_leg_debit  := COALESCE((v_leg->>'debit_hours')::NUMERIC(10,2), 0.00);
                v_leg_credit := COALESCE((v_leg->>'credit_hours')::NUMERIC(10,2), 0.00);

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
                    v_leg_bucket,
                    v_leg_rclass,
                    v_leg_debit,
                    v_leg_credit,
                    COALESCE(
                        (v_leg->>'economic_value')::NUMERIC(14,2),
                        graphlode.compute_expected_ledger_economic_value(
                            v_session_tid,
                            (v_leg->>'event_id')::UUID,
                            (v_leg->>'agreement_id')::UUID,
                            v_leg->>'engineer_id',
                            v_leg_bucket,
                            v_leg_rclass,
                            v_leg_debit,
                            v_leg_credit,
                            NULLIF(v_leg->>'provenance_entity_uid', '')::UUID
                        )
                    ),
                    NULLIF(v_leg->>'provenance_entity_uid', '')::UUID,
                    pg_catalog.repeat('0', 64),
                    pg_catalog.repeat('0', 64)
                )
                RETURNING economic_value INTO v_leg_val;

                IF v_leg_bucket <> 'ENGINEER_CAPACITY_SOURCE' THEN
                    v_signed_val := CASE WHEN v_leg_debit > 0 THEN v_leg_val ELSE -v_leg_val END;
                    IF v_leg_rclass = 'HARD_EXTERNAL_CASH' THEN
                        v_cash_sum := v_cash_sum + v_signed_val;
                    ELSIF v_leg_rclass = 'INTERCEPTED_SALARIED_HOURS' THEN
                        v_sal_sum := v_sal_sum + v_signed_val;
                    ELSIF v_leg_rclass = 'QBR_GOODWILL_MEMO' THEN
                        v_gw_sum := v_gw_sum + v_signed_val;
                    END IF;
                END IF;
            END LOOP;

            SET CONSTRAINTS ALL IMMEDIATE;
            SET CONSTRAINTS ALL DEFERRED;

            event_id           := v_event_id;
            passed             := true;
            gl_code            := NULL;
            error_detail       := NULL;
            cand_hard_cash     := v_cash_sum;
            cand_salaried_cost := v_sal_sum;
            cand_goodwill      := v_gw_sum;
            RETURN NEXT;
        EXCEPTION WHEN OTHERS THEN
            GET STACKED DIAGNOSTICS
                v_sqlstate   = RETURNED_SQLSTATE,
                v_detail_txt = PG_EXCEPTION_DETAIL,
                v_msg_txt    = MESSAGE_TEXT;

            SET CONSTRAINTS ALL DEFERRED;

            IF pg_catalog.jsonb_exists(v_neutral_prepaid, v_event_id::TEXT) THEN
                BEGIN
                    v_ev_prepaid_hrs := (
                        v_neutral_prepaid->(v_event_id::TEXT)->>'hours'
                    )::NUMERIC(10,2);
                    v_eff_eng := v_neutral_prepaid->(v_event_id::TEXT)->>'engineer_id';
                    IF v_ev_prepaid_hrs > 0.00 THEN
                        v_restore_batch := pg_catalog.gen_random_uuid();
                        INSERT INTO graphlode.conservation_ledger (
                            tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                            engineer_id, bucket, realization_class, debit_hours, credit_hours,
                            economic_value, provenance_entity_uid, prev_hash, row_hash
                        ) VALUES
                            (
                                v_restore_batch, v_session_tid, 0, v_event_id, v_agreement_id,
                                v_eff_eng, 'ENGINEER_CAPACITY_SOURCE', NULL, 0.00, v_ev_prepaid_hrs,
                                0.00, NULL, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
                            ),
                            (
                                v_restore_batch, v_session_tid, 0, v_event_id, v_agreement_id,
                                v_eff_eng, 'PREPAID_BLOCK_BURNDOWN', NULL, v_ev_prepaid_hrs, 0.00,
                                0.00, NULL, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
                            );

                        SET CONSTRAINTS ALL IMMEDIATE;
                        SET CONSTRAINTS ALL DEFERRED;
                    END IF;
                EXCEPTION WHEN OTHERS THEN
                    SET CONSTRAINTS ALL DEFERRED;
                END;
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

            event_id           := v_event_id;
            passed             := false;
            gl_code            := v_sqlstate;
            error_detail       := v_detail_json;
            cand_hard_cash     := 0.00;
            cand_salaried_cost := 0.00;
            cand_goodwill      := 0.00;
            RETURN NEXT;
        END;
    END LOOP;
END;
$$;

REVOKE ALL ON FUNCTION graphlode_ops.probe_candidate_batches(JSONB)
    FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode_ops.probe_candidate_batches(JSONB) TO graphlode_app;

RESET ROLE;
