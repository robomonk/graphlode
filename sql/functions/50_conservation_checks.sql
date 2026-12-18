-- sql/functions/50_conservation_checks.sql
-- Repeatable module:
--   Decomposes the monolithic 2,001-line `fn_verify_conservation_batch` into focused per-invariant
--   checks (`fn_check_gl001_gl002`, `fn_check_gl003`, `fn_check_gl004`, `fn_check_gl005`,
--   `fn_check_gl006`, `fn_check_gl010`) dispatched by a compact `fn_verify_conservation_batch`.
--   Zero dynamic SQL inside any check or trigger body.

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions;
SET LOCAL ROLE graphlode_owner;

-- GL001 + GL002 (O(1) current_terms_sha256 check + superseding agreement hash check)
CREATE OR REPLACE FUNCTION graphlode.fn_check_gl001_gl002(
    p_tenant_id    TEXT,
    p_tx_batch_id  UUID,
    p_batch_count  BIGINT,
    p_debit_sum    NUMERIC,
    p_credit_sum   NUMERIC,
    p_check_gl002  BOOLEAN
) RETURNS VOID
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_gl2_rec RECORD;
    v_sup_rec RECORD;
    v_cur_sha CHAR(64);
BEGIN
    IF COALESCE(p_batch_count, 0) < 2 OR p_debit_sum <> p_credit_sum THEN
        PERFORM graphlode.raise_gl_error(
            'GL001', 'LedgerImbalanceError', p_tenant_id, p_tx_batch_id,
            pg_catalog.jsonb_build_object(
                'visible_batch_rows', COALESCE(p_batch_count, 0),
                'debit_hours_sum', COALESCE(p_debit_sum, 0.00)::NUMERIC(10,2)::TEXT,
                'credit_hours_sum', COALESCE(p_credit_sum, 0.00)::NUMERIC(10,2)::TEXT,
                'delta_hours', pg_catalog.abs(
                    COALESCE(p_debit_sum, 0.00) - COALESCE(p_credit_sum, 0.00)
                )::NUMERIC(10,2)::TEXT
            )
        );
    END IF;

    IF NOT p_check_gl002 THEN
        RETURN;
    END IF;

    FOR v_gl2_rec IN
        SELECT min(cl.entry_id) AS first_entry,
               a.agreement_id,
               a.external_agreement_ref,
               a.archetype,
               a.valid_window,
               a.ruleset_status,
               a.signed_terms_sha256,
               a.current_terms_sha256
          FROM graphlode.conservation_ledger cl
          JOIN graphlode.agreements a
            ON a.tenant_id = cl.tenant_id
           AND a.agreement_id = cl.agreement_id
         WHERE cl.tenant_id = p_tenant_id
           AND cl.tx_batch_id = p_tx_batch_id
           AND cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
         GROUP BY a.agreement_id, a.external_agreement_ref, a.archetype, a.valid_window,
                  a.ruleset_status, a.signed_terms_sha256, a.current_terms_sha256
         ORDER BY min(cl.entry_id) ASC
    LOOP
        IF v_gl2_rec.ruleset_status <> 'SDM_SIGNED_OFF' THEN
            PERFORM graphlode.raise_gl_error(
                'GL002', 'RulesetUnsignedError', p_tenant_id, p_tx_batch_id,
                pg_catalog.jsonb_build_object(
                    'agreement_id', v_gl2_rec.agreement_id::TEXT,
                    'ruleset_status', v_gl2_rec.ruleset_status
                )
            );
        END IF;

        IF v_gl2_rec.signed_terms_sha256 IS NOT NULL THEN
            v_cur_sha := COALESCE(
                v_gl2_rec.current_terms_sha256,
                graphlode.compute_agreement_terms_sha256(p_tenant_id, v_gl2_rec.agreement_id)
            );
            IF v_cur_sha IS DISTINCT FROM v_gl2_rec.signed_terms_sha256 THEN
                PERFORM graphlode.raise_gl_error(
                    'GL002', 'RulesetUnsignedError', p_tenant_id, p_tx_batch_id,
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

        FOR v_sup_rec IN
            SELECT DISTINCT s.agreement_id, s.signed_terms_sha256, s.current_terms_sha256
              FROM graphlode.conservation_ledger cl_s
              JOIN graphlode.work_events we_s
                ON we_s.tenant_id = cl_s.tenant_id
               AND we_s.event_id = cl_s.event_id
              CROSS JOIN LATERAL graphlode.find_superseding_agreements(
                  p_tenant_id,
                  v_gl2_rec.agreement_id,
                  v_gl2_rec.external_agreement_ref,
                  v_gl2_rec.archetype,
                  v_gl2_rec.valid_window,
                  pg_catalog.tstzrange(
                      COALESCE(we_s.shift_start_ts, we_s.service_timestamp),
                      CASE
                          WHEN we_s.shift_end_ts IS NOT NULL
                               AND we_s.shift_end_ts > COALESCE(we_s.shift_start_ts, we_s.service_timestamp)
                              THEN we_s.shift_end_ts
                          ELSE COALESCE(we_s.shift_start_ts, we_s.service_timestamp)
                               + (GREATEST(cl_s.debit_hours, 0.01) * INTERVAL '1 hour')
                      END,
                      '[)'
                  )
              ) AS s
             WHERE cl_s.tenant_id = p_tenant_id
               AND cl_s.tx_batch_id = p_tx_batch_id
               AND cl_s.agreement_id = v_gl2_rec.agreement_id
               AND cl_s.bucket = 'VARIATION_DRAFT_OR_APPROVED'
               AND cl_s.debit_hours > 0
               AND s.signed_terms_sha256 IS NOT NULL
        LOOP
            v_cur_sha := COALESCE(
                v_sup_rec.current_terms_sha256,
                graphlode.compute_agreement_terms_sha256(p_tenant_id, v_sup_rec.agreement_id)
            );
            IF v_cur_sha IS DISTINCT FROM v_sup_rec.signed_terms_sha256 THEN
                PERFORM graphlode.raise_gl_error(
                    'GL002', 'RulesetUnsignedError', p_tenant_id, p_tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'agreement_id', v_sup_rec.agreement_id::TEXT,
                        'ruleset_status', 'SDM_SIGNED_OFF',
                        'signed_terms_sha256', v_sup_rec.signed_terms_sha256,
                        'current_terms_sha256', v_cur_sha,
                        'reason', 'signed_terms_fingerprint_drift'
                    )
                );
            END IF;
        END LOOP;
    END LOOP;
END;
$$;

-- GL003: Clearance & Staff-Role Enforcement
CREATE OR REPLACE FUNCTION graphlode.fn_check_gl003(
    p_tenant_id   TEXT,
    p_tx_batch_id UUID
) RETURNS VOID
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_req_clearances  TEXT[];
    v_held_clearances TEXT[];
    v_staff_role      TEXT;
    v_eng_rec         RECORD;
BEGIN
    SELECT COALESCE(t.required_clearances, '{}'::TEXT[])
      INTO v_req_clearances
      FROM graphlode.tenants t
     WHERE t.tenant_id = p_tenant_id;

    FOR v_eng_rec IN
        SELECT cl.engineer_id, min(cl.entry_id) AS first_entry
          FROM graphlode.conservation_ledger cl
         WHERE cl.tenant_id = p_tenant_id
           AND cl.tx_batch_id = p_tx_batch_id
         GROUP BY cl.engineer_id
         ORDER BY min(cl.entry_id)
    LOOP
        SELECT ca.held_clearances, ca.staff_role
          INTO v_held_clearances, v_staff_role
          FROM graphlode.capacity_allocations ca
         WHERE ca.engineer_id = v_eng_rec.engineer_id;

        IF NOT FOUND THEN
            PERFORM graphlode.raise_gl_error(
                'GL003', 'ClearanceMismatchError', p_tenant_id, p_tx_batch_id,
                pg_catalog.jsonb_build_object(
                    'engineer_id', v_eng_rec.engineer_id,
                    'tenant_visible', false,
                    'required_clearances', pg_catalog.to_jsonb(v_req_clearances),
                    'held_clearances', '[]'::jsonb
                )
            );
        ELSIF v_staff_role <> 'ENGINEER' THEN
            PERFORM graphlode.raise_gl_error(
                'GL003', 'ClearanceMismatchError', p_tenant_id, p_tx_batch_id,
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
                'GL003', 'ClearanceMismatchError', p_tenant_id, p_tx_batch_id,
                pg_catalog.jsonb_build_object(
                    'engineer_id', v_eng_rec.engineer_id,
                    'tenant_visible', true,
                    'required_clearances', pg_catalog.to_jsonb(v_req_clearances),
                    'held_clearances', pg_catalog.to_jsonb(COALESCE(v_held_clearances, '{}'::TEXT[]))
                )
            );
        END IF;
    END LOOP;
END;
$$;

-- GL004: Waiver validity (4a) + Active verified internal waiver precedence with clause scoping (4b)
CREATE OR REPLACE FUNCTION graphlode.fn_check_gl004(
    p_tenant_id     TEXT,
    p_tx_batch_id   UUID,
    p_fail_gl004    BOOLEAN,
    p_has_var_debit BOOLEAN
) RETURNS VOID
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_waiver_rec    RECORD;
    v_active_waiver RECORD;
BEGIN
    IF p_fail_gl004 THEN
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
            ON we.tenant_id = cl.tenant_id AND we.event_id = cl.event_id
          JOIN graphlode.agreements a
            ON a.tenant_id = cl.tenant_id AND a.agreement_id = cl.agreement_id
          JOIN graphlode.domain_entities de
            ON de.tenant_id = cl.tenant_id AND de.entity_uid = cl.provenance_entity_uid
         WHERE cl.tenant_id = p_tenant_id
           AND cl.tx_batch_id = p_tx_batch_id
           AND de.entity_type IN ('waiver', 'chatter_promise')
           AND NOT graphlode.is_waiver_valid_for_event(
                   de.entity_type,
                   de.tx_superseded_at,
                   de.valid_window,
                   de.canonical_payload,
                   we.service_timestamp,
                   cl.event_id,
                   we.external_event_ref,
                   we.external_source_model,
                   a.external_agreement_ref,
                   (de.entity_type = 'chatter_promise'),
                   NULL
               )
         ORDER BY cl.entry_id
         LIMIT 1;

        IF FOUND THEN
            PERFORM graphlode.raise_gl_error(
                'GL004', 'WaiverExpiredError', p_tenant_id, p_tx_batch_id,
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
    END IF;

    IF p_has_var_debit AND EXISTS (
        SELECT 1
          FROM graphlode.domain_entities w0
         WHERE w0.tenant_id = p_tenant_id
           AND w0.entity_type IN ('waiver', 'chatter_promise')
           AND w0.tx_superseded_at IS NULL
    ) THEN
        SELECT cl.event_id,
               cl.agreement_id,
               cl.realization_class,
               w.entity_uid AS waiver_uid,
               w.entity_type AS waiver_type,
               w.valid_window AS waiver_window,
               we.service_timestamp
          INTO v_active_waiver
          FROM graphlode.conservation_ledger cl
          JOIN graphlode.work_events we
            ON we.tenant_id = cl.tenant_id AND we.event_id = cl.event_id
          JOIN graphlode.agreements a
            ON a.tenant_id = cl.tenant_id AND a.agreement_id = cl.agreement_id
          LEFT JOIN graphlode.domain_entities prov_de
            ON prov_de.tenant_id = cl.tenant_id AND prov_de.entity_uid = cl.provenance_entity_uid
          LEFT JOIN graphlode.domain_entities parent_de
            ON parent_de.tenant_id = cl.tenant_id
           AND prov_de.entity_type = 'rule_revision'
           AND parent_de.entity_uid = CASE
               WHEN pg_catalog.btrim(
                        COALESCE(
                            NULLIF(pg_catalog.btrim(COALESCE(prov_de.canonical_payload->'rule_spec'->>'provenance_entity_uid', '')), ''),
                            NULLIF(pg_catalog.btrim(COALESCE(prov_de.canonical_payload->>'provenance_entity_uid', '')), ''),
                            ''
                        )
                    ) ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               THEN pg_catalog.btrim(
                        COALESCE(
                            NULLIF(pg_catalog.btrim(COALESCE(prov_de.canonical_payload->'rule_spec'->>'provenance_entity_uid', '')), ''),
                            NULLIF(pg_catalog.btrim(COALESCE(prov_de.canonical_payload->>'provenance_entity_uid', '')), '')
                        )
                    )::UUID
               ELSE NULL
           END
          JOIN graphlode.domain_entities w
            ON w.tenant_id = cl.tenant_id
           AND w.entity_type IN ('waiver', 'chatter_promise')
           AND w.tx_superseded_at IS NULL
           AND graphlode.is_waiver_valid_for_event(
                   w.entity_type,
                   w.tx_superseded_at,
                   w.valid_window,
                   w.canonical_payload,
                   we.service_timestamp,
                   cl.event_id,
                   we.external_event_ref,
                   we.external_source_model,
                   a.external_agreement_ref,
                   true,
                   NULLIF(
                       COALESCE(
                           parent_de.canonical_payload->>'clause_code',
                           prov_de.canonical_payload->>'clause_code',
                           parent_de.external_entity_ref,
                           prov_de.external_entity_ref,
                           ''
                       ),
                       ''
                   )
               )
         WHERE cl.tenant_id = p_tenant_id
           AND cl.tx_batch_id = p_tx_batch_id
           AND cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
           AND cl.debit_hours > 0
         ORDER BY cl.entry_id ASC, w.tx_recorded_at DESC
         LIMIT 1;

        IF FOUND THEN
            PERFORM graphlode.raise_gl_error(
                'GL004', 'ActiveWaiverSupersedesBilling', p_tenant_id, p_tx_batch_id,
                pg_catalog.jsonb_build_object(
                    'event_id', v_active_waiver.event_id::TEXT,
                    'agreement_id', v_active_waiver.agreement_id::TEXT,
                    'realization_class', v_active_waiver.realization_class,
                    'waiver_entity_uid', v_active_waiver.waiver_uid::TEXT,
                    'provenance_entity_uid', v_active_waiver.waiver_uid::TEXT,
                    'entity_type', v_active_waiver.waiver_type,
                    'service_timestamp', v_active_waiver.service_timestamp,
                    'valid_window', v_active_waiver.waiver_window::TEXT,
                    'author_is_internal_staff', true,
                    'reason', 'active_waiver_supersedes_billing',
                    'recommended_bucket', 'QBR_GOODWILL_LEDGER',
                    'recommended_realization_class', 'QBR_GOODWILL_MEMO',
                    'remediation_hint', pg_catalog.format(
                        'Active verified internal waiver %s governs this event; book QBR_GOODWILL_LEDGER (GOODWILL_EXPLICIT_WAIVER / QBR_GOODWILL_MEMO) citing waiver_entity_uid=%s or abstain if already booked.',
                        v_active_waiver.waiver_uid::TEXT,
                        v_active_waiver.waiver_uid::TEXT
                    )
                )
            );
        END IF;
    END IF;
END;
$$;

-- GL005: Provenance, clause_role, routing, chronological prepaid pool (scope-exclusion aware),
-- server-authoritative economic value, reversals, and event timesheet ceiling
CREATE OR REPLACE FUNCTION graphlode.fn_check_gl005(
    p_tenant_id          TEXT,
    p_tx_batch_id        UUID,
    p_fail_gl005_5a      BOOLEAN,
    p_has_forward        BOOLEAN,
    p_has_reversal       BOOLEAN,
    p_has_both_sides     BOOLEAN,
    p_has_bad_cov_optin  BOOLEAN,
    p_check_eng_routing  BOOLEAN,
    p_has_prepaid_var    BOOLEAN,
    p_has_bad_nonmon_val BOOLEAN,
    p_has_monetized_deb  BOOLEAN,
    p_has_pos_src        BOOLEAN
) RETURNS VOID
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_row             RECORD;
    v_ev_agr_rec      RECORD;
    v_sink_rec        RECORD;
    v_mset_rec        RECORD;
    v_ev_ts_rec       RECORD;
    v_eff_clause_role TEXT;
    v_billable_uids   JSONB;
    v_matched_tag     TEXT;
    v_expected_rc     TEXT;
    v_prior_prepaid   NUMERIC(14,2);
    v_batch_prepaid   NUMERIC(14,2);
    v_rem_pool        NUMERIC(14,2);
    v_ev_tot_hrs      NUMERIC(14,2);
    v_src_net         NUMERIC(14,2);
    v_fwd_cnt         BIGINT;
    v_rev_cnt         BIGINT;
BEGIN
    IF p_fail_gl005_5a THEN
        FOR v_row IN
            SELECT cl.entry_id, cl.event_id, cl.agreement_id, cl.engineer_id,
                   cl.bucket, cl.realization_class, cl.debit_hours, cl.credit_hours,
                   cl.economic_value, cl.provenance_entity_uid,
                   a.external_agreement_ref, a.valid_window AS agreement_valid_window,
                   we.service_timestamp,
                   de.entity_type, de.age_element_id, de.valid_window AS de_valid_window,
                   de.tx_superseded_at AS de_superseded_at, de.canonical_payload AS de_payload,
                   COALESCE(de.clause_role, NULLIF(de.canonical_payload->>'clause_role', '')) AS eff_clause_role,
                   COALESCE(pde.clause_role, NULLIF(pde.canonical_payload->>'clause_role', '')) AS parent_clause_role
              FROM graphlode.conservation_ledger cl
              JOIN graphlode.work_events we ON we.tenant_id = cl.tenant_id AND we.event_id = cl.event_id
              JOIN graphlode.agreements a ON a.tenant_id = cl.tenant_id AND a.agreement_id = cl.agreement_id
              LEFT JOIN graphlode.domain_entities de ON de.tenant_id = cl.tenant_id AND de.entity_uid = cl.provenance_entity_uid
              LEFT JOIN graphlode.domain_entities pde
                ON pde.tenant_id = cl.tenant_id
               AND de.entity_type = 'rule_revision'
               AND pde.entity_type = 'contract_clause'
               AND pde.entity_uid = CASE
                       WHEN COALESCE(
                                CASE WHEN pg_catalog.jsonb_typeof(de.canonical_payload->'rule_spec') = 'object'
                                    THEN de.canonical_payload->'rule_spec'->>'provenance_entity_uid'
                                    ELSE NULL
                                END,
                                de.canonical_payload->>'provenance_entity_uid',
                                ''
                            ) ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                       THEN COALESCE(
                                CASE WHEN pg_catalog.jsonb_typeof(de.canonical_payload->'rule_spec') = 'object'
                                    THEN de.canonical_payload->'rule_spec'->>'provenance_entity_uid'
                                    ELSE NULL
                                END,
                                de.canonical_payload->>'provenance_entity_uid'
                            )::UUID
                       ELSE NULL
                   END
             WHERE cl.tenant_id = p_tenant_id
               AND cl.tx_batch_id = p_tx_batch_id
             ORDER BY cl.entry_id ASC
        LOOP
            IF NOT (v_row.service_timestamp <@ v_row.agreement_valid_window) THEN
                PERFORM graphlode.raise_gl_error(
                    'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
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
                    'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'agreement_id', v_row.agreement_id::TEXT,
                        'agreement_valid_window', v_row.agreement_valid_window::TEXT,
                        'service_timestamp', v_row.service_timestamp,
                        'bucket', v_row.bucket,
                        'provenance_entity_uid', NULL, 'entity_type', NULL, 'age_element_id', NULL,
                        'reason', 'missing_provenance'
                    )
                );
            END IF;

            IF v_row.provenance_entity_uid IS NOT NULL THEN
                IF v_row.entity_type IS NULL
                   OR v_row.entity_type NOT IN (
                       'contract_clause', 'waiver', 'chatter_promise', 'rule_revision', 'rule_undo_receipt'
                   )
                   OR (
                       v_row.bucket <> 'ENGINEER_CAPACITY_SOURCE'
                       AND v_row.debit_hours > 0
                       AND v_row.entity_type = 'rule_undo_receipt'
                   )
                THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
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
                   AND (v_row.de_superseded_at IS NOT NULL OR NOT (v_row.service_timestamp <@ v_row.de_valid_window))
                THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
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
                   AND NULLIF(v_row.de_payload->>'external_agreement_ref', '') IS NOT NULL
                   AND NULLIF(v_row.de_payload->>'external_agreement_ref', '') <> v_row.external_agreement_ref
                THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
                        pg_catalog.jsonb_build_object(
                            'agreement_id', v_row.agreement_id::TEXT,
                            'expected_external_agreement_ref', v_row.external_agreement_ref,
                            'clause_external_agreement_ref', v_row.de_payload->>'external_agreement_ref',
                            'provenance_entity_uid', v_row.provenance_entity_uid::TEXT,
                            'reason', 'clause_agreement_mismatch'
                        )
                    );
                END IF;

                v_eff_clause_role := CASE
                    WHEN v_row.debit_hours > 0 AND v_row.entity_type = 'contract_clause' THEN v_row.eff_clause_role
                    WHEN v_row.debit_hours > 0 AND v_row.entity_type = 'rule_revision' THEN v_row.parent_clause_role
                    ELSE NULL
                END;

                IF v_eff_clause_role IS NOT NULL AND v_eff_clause_role <> 'ANY' THEN
                    IF v_row.bucket = 'VARIATION_DRAFT_OR_APPROVED' AND v_eff_clause_role <> 'BILLABLE_VARIATION' THEN
                        SELECT COALESCE(
                                   pg_catalog.jsonb_agg(c2.entity_uid::TEXT ORDER BY c2.external_entity_ref ASC, c2.entity_uid ASC),
                                   '[]'::jsonb
                               )
                          INTO v_billable_uids
                          FROM graphlode.domain_entities c2
                         WHERE c2.tenant_id = p_tenant_id
                           AND c2.entity_type = 'contract_clause'
                           AND c2.tx_superseded_at IS NULL
                           AND v_row.service_timestamp <@ c2.valid_window
                           AND c2.canonical_payload->>'external_agreement_ref' = v_row.external_agreement_ref
                           AND COALESCE(c2.clause_role, NULLIF(c2.canonical_payload->>'clause_role', '')) = 'BILLABLE_VARIATION';

                        PERFORM graphlode.raise_gl_error(
                            'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
                            pg_catalog.jsonb_build_object(
                                'agreement_id', v_row.agreement_id::TEXT,
                                'event_id', v_row.event_id::TEXT,
                                'bucket', v_row.bucket,
                                'provenance_entity_uid', v_row.provenance_entity_uid::TEXT,
                                'cited_clause_role', v_eff_clause_role,
                                'expected_clause_role', 'BILLABLE_VARIATION',
                                'billable_variation_clause_uids', v_billable_uids,
                                'reason', 'clause_role_mismatch',
                                'remediation_hint', pg_catalog.format(
                                    'Cited clause carries clause_role=%s, which cannot ground VARIATION_DRAFT_OR_APPROVED; cite a BILLABLE_VARIATION clause UID from %s.',
                                    v_eff_clause_role, v_billable_uids::TEXT
                                )
                            )
                        );
                    ELSIF v_row.bucket = 'QBR_GOODWILL_LEDGER' AND v_eff_clause_role <> 'GOODWILL_WAIVER' THEN
                        PERFORM graphlode.raise_gl_error(
                            'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
                            pg_catalog.jsonb_build_object(
                                'agreement_id', v_row.agreement_id::TEXT,
                                'event_id', v_row.event_id::TEXT,
                                'bucket', v_row.bucket,
                                'provenance_entity_uid', v_row.provenance_entity_uid::TEXT,
                                'cited_clause_role', v_eff_clause_role,
                                'expected_clause_role', 'GOODWILL_WAIVER',
                                'reason', 'clause_role_mismatch',
                                'remediation_hint', pg_catalog.format(
                                    'Cited clause carries clause_role=%s, which cannot ground QBR_GOODWILL_LEDGER; cite an internal waiver or GOODWILL_WAIVER clause.',
                                    v_eff_clause_role
                                )
                            )
                        );
                    END IF;
                END IF;
            END IF;
        END LOOP;
    END IF;

    IF p_has_both_sides OR (p_has_forward AND p_has_reversal) THEN
        PERFORM graphlode.raise_gl_error(
            'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
            pg_catalog.jsonb_build_object(
                'has_forward_legs', p_has_forward,
                'has_reversal_legs', p_has_reversal,
                'reason', 'invalid_reversal_economic_value'
            )
        );
    END IF;

    IF p_has_bad_cov_optin THEN
        SELECT cl.event_id, cl.agreement_id, cl.bucket, cl.realization_class
          INTO v_row
          FROM graphlode.conservation_ledger cl
          JOIN graphlode.agreements a ON a.tenant_id = cl.tenant_id AND a.agreement_id = cl.agreement_id
         WHERE cl.tenant_id = p_tenant_id
           AND cl.tx_batch_id = p_tx_batch_id
           AND cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
           AND cl.debit_hours > 0
           AND cl.realization_class IS NOT NULL
           AND a.b1_value_covered_delivery IS NOT TRUE
         ORDER BY cl.entry_id ASC
         LIMIT 1;
        IF FOUND THEN
            PERFORM graphlode.raise_gl_error(
                'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
                pg_catalog.jsonb_build_object(
                    'event_id', v_row.event_id::TEXT,
                    'agreement_id', v_row.agreement_id::TEXT,
                    'bucket', v_row.bucket,
                    'realization_class', v_row.realization_class,
                    'b1_value_covered_delivery', false,
                    'reason', 'covered_delivery_salaried_opt_in_required',
                    'remediation_hint', 'Set realization_class=NULL (economic_value=0.00) or enable agreements.b1_value_covered_delivery=TRUE via Screen B.'
                )
            );
        END IF;
    END IF;

    IF p_check_eng_routing THEN
        FOR v_row IN
            SELECT cl.entry_id, cl.event_id, cl.agreement_id, cl.engineer_id,
                   cl.bucket, cl.realization_class, a.archetype,
                   COALESCE(a.realization_routing, '{}'::jsonb) AS realization_routing,
                   COALESCE(ca.skill_tags, '{}'::TEXT[]) AS skill_tags
              FROM graphlode.conservation_ledger cl
              JOIN graphlode.agreements a ON a.tenant_id = cl.tenant_id AND a.agreement_id = cl.agreement_id
              JOIN graphlode.capacity_allocations ca ON ca.engineer_id = cl.engineer_id
             WHERE cl.tenant_id = p_tenant_id
               AND cl.tx_batch_id = p_tx_batch_id
               AND cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
               AND cl.debit_hours > 0
             ORDER BY cl.entry_id ASC
        LOOP
            v_matched_tag := NULL;
            v_expected_rc := NULL;
            IF v_row.realization_routing <> '{}'::jsonb THEN
                SELECT kv.key, NULLIF(pg_catalog.btrim(kv.value #>> '{}'), '')
                  INTO v_matched_tag, v_expected_rc
                  FROM pg_catalog.jsonb_each(v_row.realization_routing) AS kv
                 WHERE kv.key = ANY(v_row.skill_tags)
                 ORDER BY CASE WHEN kv.key LIKE 'engagement:%' THEN 0 ELSE 1 END, kv.key ASC
                 LIMIT 1;
            ELSIF v_row.archetype = 'TM' THEN
                IF 'engagement:salaried' = ANY(v_row.skill_tags)
                   AND NOT ('engagement:subcontractor' = ANY(v_row.skill_tags))
                THEN
                    v_matched_tag := 'engagement:salaried';
                    v_expected_rc := 'INTERCEPTED_SALARIED_HOURS';
                ELSIF 'engagement:subcontractor' = ANY(v_row.skill_tags)
                  AND NOT ('engagement:salaried' = ANY(v_row.skill_tags))
                THEN
                    v_matched_tag := 'engagement:subcontractor';
                    v_expected_rc := 'HARD_EXTERNAL_CASH';
                END IF;
            END IF;

            IF v_expected_rc IS NOT NULL
               AND v_expected_rc <> 'ANY'
               AND v_row.realization_class IS DISTINCT FROM v_expected_rc
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'event_id', v_row.event_id::TEXT,
                        'agreement_id', v_row.agreement_id::TEXT,
                        'engineer_id', v_row.engineer_id,
                        'matched_engagement_tag', v_matched_tag,
                        'supplied_realization_class', v_row.realization_class,
                        'expected_realization_class', v_expected_rc,
                        'expected_rate_basis', CASE
                            WHEN v_expected_rc = 'INTERCEPTED_SALARIED_HOURS' THEN 'loaded_hourly_cost'
                            ELSE 'external_rate_card'
                        END,
                        'reason', 'engagement_realization_mismatch',
                        'remediation_hint', pg_catalog.format(
                            'Engineer %s carries %s; book realization_class=%s valued at %s instead of %s.',
                            v_row.engineer_id, v_matched_tag, v_expected_rc,
                            CASE WHEN v_expected_rc = 'INTERCEPTED_SALARIED_HOURS' THEN 'loaded_hourly_cost' ELSE 'external_rate_card' END,
                            COALESCE(v_row.realization_class, 'NULL')
                        )
                    )
                );
            END IF;
        END LOOP;
    END IF;

    -- 5b4: Chronological PREPAID_BLOCK exhaustion before VARIATION overrun
    -- (exempts explicit out-of-scope exclusion clauses carrying bypass_prepaid_pool=true or clause_category='scope_exclusion')
    IF p_has_prepaid_var THEN
        FOR v_row IN
            SELECT cl.agreement_id,
                   cl.event_id,
                   we.service_timestamp,
                   a.prepaid_hours_cap,
                   a.prepaid_reset_cadence,
                   COALESCE(
                       SUM(cl.debit_hours) FILTER (
                           WHERE cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                             AND NOT (
                                 de.entity_type = 'contract_clause'
                                 AND (
                                     COALESCE(de.canonical_payload->'bypass_prepaid_pool', 'false'::jsonb) = 'true'::jsonb
                                     OR LOWER(COALESCE(de.canonical_payload->>'clause_category', '')) IN (
                                         'scope_exclusion', 'out_of_scope_exclusion'
                                     )
                                 )
                             )
                       ),
                       0.00
                   ) AS ev_var_hours,
                   COALESCE(
                       SUM(cl.debit_hours) FILTER (WHERE cl.bucket = 'PREPAID_BLOCK_BURNDOWN'),
                       0.00
                   ) AS ev_prepaid_hours,
                   min(cl.entry_id) AS first_entry
              FROM graphlode.conservation_ledger cl
              JOIN graphlode.work_events we ON we.tenant_id = cl.tenant_id AND we.event_id = cl.event_id
              JOIN graphlode.agreements a ON a.tenant_id = cl.tenant_id AND a.agreement_id = cl.agreement_id
              LEFT JOIN graphlode.domain_entities de ON de.tenant_id = cl.tenant_id AND de.entity_uid = cl.provenance_entity_uid
             WHERE cl.tenant_id = p_tenant_id
               AND cl.tx_batch_id = p_tx_batch_id
               AND a.archetype = 'PREPAID_BLOCK'
               AND a.prepaid_hours_cap > 0.00
               AND cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'PREPAID_BLOCK_BURNDOWN')
               AND cl.debit_hours > 0
             GROUP BY cl.agreement_id, cl.event_id, we.service_timestamp, a.prepaid_hours_cap, a.prepaid_reset_cadence
            HAVING COALESCE(
                       SUM(cl.debit_hours) FILTER (
                           WHERE cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                             AND NOT (
                                 de.entity_type = 'contract_clause'
                                 AND (
                                     COALESCE(de.canonical_payload->'bypass_prepaid_pool', 'false'::jsonb) = 'true'::jsonb
                                     OR LOWER(COALESCE(de.canonical_payload->>'clause_category', '')) IN (
                                         'scope_exclusion', 'out_of_scope_exclusion'
                                     )
                                 )
                             )
                       ),
                       0.00
                   ) > 0.00
             ORDER BY we.service_timestamp ASC, min(cl.entry_id) ASC
        LOOP
            v_prior_prepaid := graphlode.compute_prepaid_burndown(
                p_tenant_id,
                v_row.agreement_id,
                v_row.service_timestamp,
                p_tx_batch_id,
                true
            );
            SELECT COALESCE(SUM(cl3.debit_hours), 0.00)
              INTO v_batch_prepaid
              FROM graphlode.conservation_ledger cl3
              JOIN graphlode.work_events we3 ON we3.tenant_id = cl3.tenant_id AND we3.event_id = cl3.event_id
              JOIN graphlode.tenants t3 ON t3.tenant_id = cl3.tenant_id
             WHERE cl3.tenant_id = p_tenant_id
               AND cl3.tx_batch_id = p_tx_batch_id
               AND cl3.agreement_id = v_row.agreement_id
               AND cl3.bucket = 'PREPAID_BLOCK_BURNDOWN'
               AND cl3.debit_hours > 0
               AND we3.service_timestamp <= v_row.service_timestamp
               AND (
                   v_row.prepaid_reset_cadence = 'AGREEMENT_TERM'
                   OR pg_catalog.date_trunc('month', we3.service_timestamp AT TIME ZONE t3.timezone_iana)
                      = pg_catalog.date_trunc('month', v_row.service_timestamp AT TIME ZONE t3.timezone_iana)
               );

            v_rem_pool := GREATEST(0.00, v_row.prepaid_hours_cap - GREATEST(0.00, v_prior_prepaid));
            IF v_rem_pool > 0.00 AND v_batch_prepaid < v_rem_pool THEN
                v_ev_tot_hrs := v_row.ev_prepaid_hours + v_row.ev_var_hours;
                PERFORM graphlode.raise_gl_error(
                    'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'agreement_id', v_row.agreement_id::TEXT,
                        'event_id', v_row.event_id::TEXT,
                        'prepaid_hours_cap', v_row.prepaid_hours_cap::NUMERIC(10,2)::TEXT,
                        'prepaid_reset_cadence', v_row.prepaid_reset_cadence,
                        'prior_used_pool_hours', GREATEST(0.00, v_prior_prepaid)::NUMERIC(10,2)::TEXT,
                        'remaining_pool_hours', v_rem_pool::NUMERIC(10,2)::TEXT,
                        'batch_prepaid_hours', v_batch_prepaid::NUMERIC(10,2)::TEXT,
                        'batch_variation_hours', v_row.ev_var_hours::NUMERIC(10,2)::TEXT,
                        'required_prepaid_hours', LEAST(v_ev_tot_hrs, v_rem_pool)::NUMERIC(10,2)::TEXT,
                        'max_variation_hours', GREATEST(0.00, v_ev_tot_hrs - v_rem_pool)::NUMERIC(10,2)::TEXT,
                        'reason', 'prepaid_pool_not_exhausted',
                        'remediation_hint', pg_catalog.format(
                            'Exhaust remaining_pool_hours (%sh) into PREPAID_BLOCK_BURNDOWN first and book only max(0, event_hours - remaining_pool_hours) (%sh) to VARIATION_DRAFT_OR_APPROVED.',
                            v_rem_pool::NUMERIC(10,2)::TEXT,
                            GREATEST(0.00, v_ev_tot_hrs - v_rem_pool)::NUMERIC(10,2)::TEXT
                        )
                    )
                );
            END IF;
        END LOOP;
    END IF;

    -- 5c: Authoritative economic value checks
    IF p_has_bad_nonmon_val THEN
        SELECT cl.event_id, cl.agreement_id, cl.bucket, cl.realization_class, cl.economic_value
          INTO v_row
          FROM graphlode.conservation_ledger cl
         WHERE cl.tenant_id = p_tenant_id
           AND cl.tx_batch_id = p_tx_batch_id
           AND (
               cl.bucket = 'ENGINEER_CAPACITY_SOURCE'
               OR (cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN') AND cl.realization_class IS NULL)
           )
           AND cl.economic_value <> 0.00
         ORDER BY cl.entry_id ASC
         LIMIT 1;
        IF FOUND THEN
            PERFORM graphlode.raise_gl_error(
                'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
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

    IF p_has_monetized_deb THEN
        SELECT sub.event_id, sub.agreement_id, sub.bucket, sub.realization_class,
               sub.economic_value, sub.expected_val
          INTO v_row
          FROM (
              SELECT cl.entry_id, cl.event_id, cl.agreement_id, cl.bucket,
                     cl.realization_class, cl.economic_value,
                     graphlode.compute_expected_ledger_economic_value(
                         p_tenant_id, cl.event_id, cl.agreement_id, cl.engineer_id,
                         cl.bucket, cl.realization_class, cl.debit_hours, cl.credit_hours,
                         cl.provenance_entity_uid
                     ) AS expected_val
                FROM graphlode.conservation_ledger cl
               WHERE cl.tenant_id = p_tenant_id
                 AND cl.tx_batch_id = p_tx_batch_id
                 AND cl.debit_hours > 0
                 AND (
                     cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                     OR (
                         cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                         AND cl.realization_class = 'INTERCEPTED_SALARIED_HOURS'
                     )
                 )
               ORDER BY cl.entry_id ASC
          ) sub
         WHERE sub.economic_value <> sub.expected_val
         ORDER BY sub.entry_id ASC
         LIMIT 1;
        IF FOUND THEN
            PERFORM graphlode.raise_gl_error(
                'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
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

    -- 5d: Reversals
    IF p_has_reversal THEN
        FOR v_row IN
            SELECT cl.entry_id, cl.event_id, cl.agreement_id, cl.bucket, cl.provenance_entity_uid,
                   de.entity_type, de.tx_superseded_at
              FROM graphlode.conservation_ledger cl
              LEFT JOIN graphlode.domain_entities de
                ON de.tenant_id = cl.tenant_id AND de.entity_uid = cl.provenance_entity_uid
             WHERE cl.tenant_id = p_tenant_id
               AND cl.tx_batch_id = p_tx_batch_id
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
                    'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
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
             WHERE cl.tenant_id = p_tenant_id AND cl.tx_batch_id = p_tx_batch_id
             GROUP BY cl.event_id, cl.agreement_id
             ORDER BY min(cl.entry_id) ASC
        LOOP
            SELECT COALESCE(SUM(cl2.credit_hours - cl2.debit_hours), 0.00)
              INTO v_src_net
              FROM graphlode.conservation_ledger cl2
             WHERE cl2.tenant_id = p_tenant_id
               AND cl2.event_id = v_ev_agr_rec.event_id
               AND cl2.agreement_id = v_ev_agr_rec.agreement_id
               AND cl2.bucket = 'ENGINEER_CAPACITY_SOURCE';
            IF v_src_net < 0.00 THEN
                PERFORM graphlode.raise_gl_error(
                    'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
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
                           SUM(CASE WHEN cl2.debit_hours > 0 THEN cl2.economic_value
                                    WHEN cl2.credit_hours > 0 THEN -cl2.economic_value ELSE 0.00 END),
                           0.00
                       ) AS net_val
                  FROM graphlode.conservation_ledger cl2
                 WHERE cl2.tenant_id = p_tenant_id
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
                        'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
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
            SELECT DISTINCT cl.event_id, cl.agreement_id, cl.bucket,
                   COALESCE(cl.realization_class, '') AS rclass,
                   cl.credit_hours, cl.economic_value
              FROM graphlode.conservation_ledger cl
             WHERE cl.tenant_id = p_tenant_id
               AND cl.tx_batch_id = p_tx_batch_id
               AND cl.credit_hours > 0
               AND (
                   cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                   OR (cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN') AND cl.realization_class IS NOT NULL)
               )
        LOOP
            SELECT COUNT(*) FILTER (
                       WHERE cl2.debit_hours = v_mset_rec.credit_hours
                         AND cl2.credit_hours = 0.00 AND cl2.economic_value = v_mset_rec.economic_value
                   ),
                   COUNT(*) FILTER (
                       WHERE cl2.credit_hours = v_mset_rec.credit_hours
                         AND cl2.debit_hours = 0.00 AND cl2.economic_value = v_mset_rec.economic_value
                   )
              INTO v_fwd_cnt, v_rev_cnt
              FROM graphlode.conservation_ledger cl2
             WHERE cl2.tenant_id = p_tenant_id
               AND cl2.event_id = v_mset_rec.event_id
               AND cl2.agreement_id = v_mset_rec.agreement_id
               AND cl2.bucket = v_mset_rec.bucket
               AND COALESCE(cl2.realization_class, '') = v_mset_rec.rclass;

            IF v_rev_cnt > v_fwd_cnt THEN
                PERFORM graphlode.raise_gl_error(
                    'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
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

    -- 5e: Cumulative event timesheet_entry hours ceiling
    IF p_has_pos_src THEN
        SELECT b_ev.event_id, ts.ts_hours, tot.net_ev_hours
          INTO v_ev_ts_rec
          FROM (
              SELECT cl.event_id, min(cl.entry_id) AS first_entry
                FROM graphlode.conservation_ledger cl
               WHERE cl.tenant_id = p_tenant_id AND cl.tx_batch_id = p_tx_batch_id
               GROUP BY cl.event_id
              HAVING COALESCE(
                         SUM(cl.credit_hours - cl.debit_hours) FILTER (WHERE cl.bucket = 'ENGINEER_CAPACITY_SOURCE'),
                         0.00
                     ) > 0.00
          ) b_ev
          CROSS JOIN LATERAL (
              SELECT COUNT(*) AS ts_count,
                     COALESCE(
                         SUM(
                             CASE WHEN pg_catalog.btrim(COALESCE(de.canonical_payload->>'hours', '')) ~ '^-?[0-9]+(\.[0-9]+)?$'
                                  THEN pg_catalog.btrim(de.canonical_payload->>'hours')::NUMERIC(14,2)
                                  ELSE 0.00 END
                         ),
                         0.00
                     ) AS ts_hours
                FROM graphlode.domain_entities de
               WHERE de.tenant_id = p_tenant_id
                 AND de.entity_type = 'timesheet_entry'
                 AND de.tx_superseded_at IS NULL
                 AND de.canonical_payload->>'event_id' = b_ev.event_id::TEXT
          ) ts
          CROSS JOIN LATERAL (
              SELECT COALESCE(SUM(cl2.credit_hours - cl2.debit_hours), 0.00) AS net_ev_hours
                FROM graphlode.conservation_ledger cl2
               WHERE cl2.tenant_id = p_tenant_id
                 AND cl2.event_id = b_ev.event_id
                 AND cl2.bucket = 'ENGINEER_CAPACITY_SOURCE'
          ) tot
         WHERE ts.ts_count > 0 AND tot.net_ev_hours > ts.ts_hours
         ORDER BY b_ev.first_entry ASC
         LIMIT 1;
        IF FOUND THEN
            PERFORM graphlode.raise_gl_error(
                'GL005', 'EntitlementMismatchError', p_tenant_id, p_tx_batch_id,
                pg_catalog.jsonb_build_object(
                    'event_id', v_ev_ts_rec.event_id::TEXT,
                    'timesheet_hours', v_ev_ts_rec.ts_hours::NUMERIC(10,2)::TEXT,
                    'net_settled_hours', v_ev_ts_rec.net_ev_hours::NUMERIC(10,2)::TEXT,
                    'reason', 'event_timesheet_hours_exceeded'
                )
            );
        END IF;
    END IF;
END;
$$;

-- GL006: Prepaid block cap enforcement using single authoritative `compute_prepaid_burndown`
CREATE OR REPLACE FUNCTION graphlode.fn_check_gl006(
    p_tenant_id   TEXT,
    p_tx_batch_id UUID
) RETURNS VOID
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_prepaid_rec  RECORD;
    v_net_burndown NUMERIC(14,2);
BEGIN
    FOR v_prepaid_rec IN
        SELECT cl.agreement_id,
               a.prepaid_hours_cap,
               a.prepaid_reset_cadence,
               min(we.service_timestamp) AS sample_ts,
               min(cl.entry_id) AS first_entry
          FROM graphlode.conservation_ledger cl
          JOIN graphlode.work_events we ON we.tenant_id = cl.tenant_id AND we.event_id = cl.event_id
          JOIN graphlode.agreements a ON a.tenant_id = cl.tenant_id AND a.agreement_id = cl.agreement_id
          JOIN graphlode.tenants t ON t.tenant_id = cl.tenant_id
         WHERE cl.tenant_id = p_tenant_id
           AND cl.tx_batch_id = p_tx_batch_id
           AND cl.bucket = 'PREPAID_BLOCK_BURNDOWN'
         GROUP BY cl.agreement_id, a.prepaid_hours_cap, a.prepaid_reset_cadence,
                  CASE
                      WHEN a.prepaid_reset_cadence = 'MONTHLY'
                          THEN pg_catalog.date_trunc('month', we.service_timestamp AT TIME ZONE t.timezone_iana)
                      ELSE TIMESTAMP '1970-01-01 00:00:00'
                  END
         ORDER BY min(cl.entry_id) ASC
    LOOP
        v_net_burndown := graphlode.compute_prepaid_burndown(
            p_tenant_id,
            v_prepaid_rec.agreement_id,
            v_prepaid_rec.sample_ts,
            NULL,
            false
        );
        IF v_net_burndown > v_prepaid_rec.prepaid_hours_cap THEN
            PERFORM graphlode.raise_gl_error(
                'GL006', 'BlockHoursExhaustedError', p_tenant_id, p_tx_batch_id,
                pg_catalog.jsonb_build_object(
                    'agreement_id', v_prepaid_rec.agreement_id::TEXT,
                    'prepaid_reset_cadence', v_prepaid_rec.prepaid_reset_cadence,
                    'net_burndown_hours', v_net_burndown::NUMERIC(10,2)::TEXT,
                    'prepaid_hours_cap', v_prepaid_rec.prepaid_hours_cap::NUMERIC(10,2)::TEXT,
                    'overrun_hours', (v_net_burndown - v_prepaid_rec.prepaid_hours_cap)::NUMERIC(10,2)::TEXT
                )
            );
        END IF;
    END LOOP;
END;
$$;

-- GL010: Declarative SOP-SAVEPOINT predicates (dereferences rule_revision in REQUIRE_WAIVER_ENTITY)
CREATE OR REPLACE FUNCTION graphlode.fn_check_gl010(
    p_tenant_id   TEXT,
    p_tx_batch_id UUID
) RETURNS VOID
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_sop_leg             RECORD;
    v_pred                RECORD;
    v_we_ctx              JSONB;
    v_agr_ctx             JSONB;
    v_eng_ctx             JSONB;
    v_leg_ctx             JSONB;
    v_sop_matched         BOOLEAN;
    v_sop_violated        BOOLEAN;
    v_req_bkt             TEXT;
    v_req_rc              TEXT;
    v_cap_max             NUMERIC(10,2);
    v_bucket_net_hrs      NUMERIC(14,2);
    v_leg_is_valid_waiver BOOLEAN;
    v_eff_waiver_uid      UUID;
BEGIN
    IF NOT EXISTS (
        SELECT 1
          FROM graphlode.tenant_sop_predicates sp0
         WHERE sp0.tenant_id = p_tenant_id
           AND sp0.status = 'SDM_SIGNED_OFF'
           AND sp0.signed_doc_sha256 IS NOT NULL
           AND sp0.signed_doc_sha256 = sp0.source_doc_sha256
    ) THEN
        RETURN;
    END IF;

    FOR v_sop_leg IN
        SELECT cl.entry_id, cl.event_id, cl.agreement_id, cl.engineer_id,
               cl.bucket, cl.realization_class, cl.debit_hours, cl.provenance_entity_uid,
               we.external_event_ref, we.priority_level, we.escalation_tier,
               we.urgency_protocol, we.external_source_model, we.service_timestamp,
               we.ci_asset_refs, COALESCE(we.custom_fields, '{}'::jsonb) AS custom_fields,
               a.archetype, a.external_agreement_ref, a.prepaid_hours_cap,
               a.prepaid_reset_cadence, a.ruleset_status,
               COALESCE(ca.skill_tags, '{}'::TEXT[]) AS skill_tags,
               COALESCE(ca.held_clearances, '{}'::TEXT[]) AS held_clearances,
               COALESCE(ca.loaded_hourly_cost, 0.00) AS loaded_hourly_cost,
               (
                   SELECT COALESCE(SUM(cl_s.credit_hours - cl_s.debit_hours), 0.00)
                     FROM graphlode.conservation_ledger cl_s
                    WHERE cl_s.tenant_id = cl.tenant_id
                      AND cl_s.event_id = cl.event_id
                      AND cl_s.bucket = 'ENGINEER_CAPACITY_SOURCE'
               ) AS event_net_hours
          FROM graphlode.conservation_ledger cl
          JOIN graphlode.work_events we ON we.tenant_id = cl.tenant_id AND we.event_id = cl.event_id
          JOIN graphlode.agreements a ON a.tenant_id = cl.tenant_id AND a.agreement_id = cl.agreement_id
          JOIN graphlode.capacity_allocations ca ON ca.engineer_id = cl.engineer_id
         WHERE cl.tenant_id = p_tenant_id
           AND cl.tx_batch_id = p_tx_batch_id
           AND cl.bucket <> 'ENGINEER_CAPACITY_SOURCE'
           AND cl.debit_hours > 0
         ORDER BY cl.entry_id ASC
    LOOP
        v_we_ctx := pg_catalog.jsonb_build_object(
            'priority_level', v_sop_leg.priority_level,
            'urgency_tier', v_sop_leg.priority_level,
            'escalation_tier', v_sop_leg.escalation_tier,
            'urgency_protocol', v_sop_leg.urgency_protocol,
            'external_source_model', v_sop_leg.external_source_model,
            'net_hours', v_sop_leg.event_net_hours::NUMERIC(10,2),
            'debit_hours', v_sop_leg.debit_hours::NUMERIC(10,2),
            'service_timestamp', pg_catalog.to_char(v_sop_leg.service_timestamp AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
            'rate_tier', graphlode.classify_rate_tier(p_tenant_id, v_sop_leg.service_timestamp),
            'ci_asset_refs', pg_catalog.to_jsonb(v_sop_leg.ci_asset_refs)
        );
        v_agr_ctx := pg_catalog.jsonb_build_object(
            'commercial_archetype', v_sop_leg.archetype,
            'archetype', v_sop_leg.archetype,
            'external_agreement_ref', v_sop_leg.external_agreement_ref,
            'prepaid_hours_cap', v_sop_leg.prepaid_hours_cap::NUMERIC(10,2),
            'prepaid_reset_cadence', v_sop_leg.prepaid_reset_cadence,
            'ruleset_status', v_sop_leg.ruleset_status
        );
        v_eng_ctx := pg_catalog.jsonb_build_object(
            'engineer_id', v_sop_leg.engineer_id,
            'skill_tags', pg_catalog.to_jsonb(v_sop_leg.skill_tags),
            'held_clearances', pg_catalog.to_jsonb(v_sop_leg.held_clearances),
            'loaded_hourly_cost', v_sop_leg.loaded_hourly_cost::NUMERIC(10,2)
        );
        v_leg_ctx := pg_catalog.jsonb_build_object(
            'bucket', v_sop_leg.bucket,
            'realization_class', v_sop_leg.realization_class,
            'debit_hours', v_sop_leg.debit_hours::NUMERIC(10,2)
        );

        FOR v_pred IN
            SELECT sp.predicate_id, sp.agreement_id, sp.sop_rule_code,
                   sp.condition_ast, sp.effect, sp.effect_params, sp.remediation_hint
              FROM graphlode.tenant_sop_predicates sp
             WHERE sp.tenant_id = p_tenant_id
               AND sp.status = 'SDM_SIGNED_OFF'
               AND sp.signed_doc_sha256 IS NOT NULL
               AND sp.signed_doc_sha256 = sp.source_doc_sha256
               AND (sp.agreement_id IS NULL OR sp.agreement_id = v_sop_leg.agreement_id)
               AND v_sop_leg.bucket = ANY(sp.applies_to_buckets)
             ORDER BY sp.agreement_id NULLS LAST, sp.sop_rule_code ASC
        LOOP
            v_sop_matched := graphlode.eval_sop_condition_ast(
                v_pred.condition_ast, v_sop_leg.custom_fields, v_we_ctx, v_agr_ctx,
                v_eng_ctx, v_leg_ctx, v_sop_leg.skill_tags, v_sop_leg.service_timestamp, 0
            );
            IF NOT v_sop_matched THEN
                CONTINUE;
            END IF;

            v_sop_violated := false;
            IF v_pred.effect = 'FORBID_BUCKET' THEN
                v_sop_violated := true;

            ELSIF v_pred.effect = 'REQUIRE_BUCKET' THEN
                v_req_bkt := NULLIF(pg_catalog.btrim(COALESCE(v_pred.effect_params->>'required_bucket', v_pred.effect_params->>'bucket', '')), '');
                IF v_sop_leg.bucket IS DISTINCT FROM v_req_bkt THEN
                    v_sop_violated := true;
                END IF;

            ELSIF v_pred.effect = 'REQUIRE_REALIZATION_CLASS' THEN
                v_req_rc := NULLIF(pg_catalog.btrim(COALESCE(v_pred.effect_params->>'required_realization_class', v_pred.effect_params->>'realization_class', '')), '');
                IF v_sop_leg.realization_class IS DISTINCT FROM v_req_rc THEN
                    v_sop_violated := true;
                END IF;

            ELSIF v_pred.effect = 'REQUIRE_WAIVER_ENTITY' THEN
                v_leg_is_valid_waiver := false;
                IF v_sop_leg.provenance_entity_uid IS NOT NULL THEN
                    -- Dereference rule_revision -> parent provenance_entity_uid if applicable
                    SELECT CASE
                               WHEN de0.entity_type = 'rule_revision'
                                    AND COALESCE(
                                            CASE WHEN pg_catalog.jsonb_typeof(de0.canonical_payload->'rule_spec') = 'object'
                                                THEN de0.canonical_payload->'rule_spec'->>'provenance_entity_uid'
                                                ELSE NULL
                                            END,
                                            de0.canonical_payload->>'provenance_entity_uid',
                                            ''
                                        ) ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                                   THEN COALESCE(
                                            CASE WHEN pg_catalog.jsonb_typeof(de0.canonical_payload->'rule_spec') = 'object'
                                                THEN de0.canonical_payload->'rule_spec'->>'provenance_entity_uid'
                                                ELSE NULL
                                            END,
                                            de0.canonical_payload->>'provenance_entity_uid'
                                        )::UUID
                               ELSE de0.entity_uid
                           END
                      INTO v_eff_waiver_uid
                      FROM graphlode.domain_entities de0
                     WHERE de0.tenant_id = p_tenant_id
                       AND de0.entity_uid = v_sop_leg.provenance_entity_uid;

                    IF v_eff_waiver_uid IS NOT NULL THEN
                        SELECT EXISTS (
                                   SELECT 1
                                     FROM graphlode.domain_entities dw
                                    WHERE dw.tenant_id = p_tenant_id
                                      AND dw.entity_uid = v_eff_waiver_uid
                                      AND graphlode.is_waiver_valid_for_event(
                                              dw.entity_type,
                                              dw.tx_superseded_at,
                                              dw.valid_window,
                                              dw.canonical_payload,
                                              v_sop_leg.service_timestamp,
                                              v_sop_leg.event_id,
                                              v_sop_leg.external_event_ref,
                                              v_sop_leg.external_source_model,
                                              v_sop_leg.external_agreement_ref,
                                              true,
                                              NULL
                                          )
                               )
                          INTO v_leg_is_valid_waiver;
                    END IF;
                END IF;
                IF NOT v_leg_is_valid_waiver THEN
                    v_sop_violated := true;
                END IF;

            ELSIF v_pred.effect = 'CAP_DEBIT_HOURS' THEN
                v_cap_max := pg_catalog.btrim(COALESCE(v_pred.effect_params->>'max_debit_hours', v_pred.effect_params->>'max_hours', '0'))::NUMERIC(10,2);
                SELECT COALESCE(SUM(cl_c.debit_hours - cl_c.credit_hours), 0.00)
                  INTO v_bucket_net_hrs
                  FROM graphlode.conservation_ledger cl_c
                 WHERE cl_c.tenant_id = p_tenant_id
                   AND cl_c.event_id = v_sop_leg.event_id
                   AND cl_c.agreement_id = v_sop_leg.agreement_id
                   AND cl_c.bucket = v_sop_leg.bucket;
                IF v_bucket_net_hrs > v_cap_max THEN
                    v_sop_violated := true;
                END IF;
            END IF;

            IF v_sop_violated THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', p_tenant_id, p_tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'predicate_id', v_pred.predicate_id::TEXT,
                        'sop_rule_code', v_pred.sop_rule_code,
                        'effect', v_pred.effect,
                        'effect_params', v_pred.effect_params,
                        'remediation_hint', v_pred.remediation_hint,
                        'event_id', v_sop_leg.event_id::TEXT,
                        'agreement_id', v_sop_leg.agreement_id::TEXT,
                        'bucket', v_sop_leg.bucket,
                        'realization_class', v_sop_leg.realization_class
                    )
                );
            END IF;
        END LOOP;
    END LOOP;
END;
$$;

-- Compact Conservation Dispatcher Trigger (replaces 2,001-line monolith; zero dynamic SQL)
CREATE OR REPLACE FUNCTION graphlode.fn_verify_conservation_batch()
RETURNS TRIGGER
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode, extensions
AS $$
DECLARE
    v_cache_key         TEXT;
    v_batch_count       BIGINT;
    v_debit_sum         NUMERIC(14,2);
    v_credit_sum        NUMERIC(14,2);
    v_fail_gl003        BOOLEAN;
    v_fail_gl004        BOOLEAN;
    v_fail_gl005_5a     BOOLEAN;
    v_has_var_unsigned  BOOLEAN;
    v_has_var_drift     BOOLEAN;
    v_has_var_debit     BOOLEAN;
    v_has_monetized_deb BOOLEAN;
    v_has_bad_nonmon    BOOLEAN;
    v_has_bad_cov_optin BOOLEAN;
    v_has_forward       BOOLEAN;
    v_has_reversal      BOOLEAN;
    v_has_both_sides    BOOLEAN;
    v_has_pos_src       BOOLEAN;
    v_has_prepaid       BOOLEAN;
    v_has_prepaid_var   BOOLEAN;
    v_check_eng_routing BOOLEAN;
    v_need_gl002        BOOLEAN;
    v_need_gl004_waiv   BOOLEAN;
    v_need_gl010        BOOLEAN;
    v_need_ts_check     BOOLEAN;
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
                   OR NOT (COALESCE(t.required_clearances, '{}'::TEXT[]) <@ COALESCE(ca.held_clearances, '{}'::TEXT[]))
               ),
               false
           ),
           COALESCE(
               bool_or(
                   cl.provenance_entity_uid IS NOT NULL
                   AND de.entity_type IN ('waiver', 'chatter_promise')
                   AND NOT graphlode.is_waiver_valid_for_event(
                           de.entity_type, de.tx_superseded_at, de.valid_window,
                           de.canonical_payload, we.service_timestamp, cl.event_id,
                           we.external_event_ref, we.external_source_model,
                           a.external_agreement_ref, (de.entity_type = 'chatter_promise'), NULL
                       )
               ),
               false
           ),
           COALESCE(
               bool_or(
                   NOT (we.service_timestamp <@ a.valid_window)
                   OR (cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER') AND cl.provenance_entity_uid IS NULL)
                   OR (
                       cl.provenance_entity_uid IS NOT NULL
                       AND (
                           de.entity_type IS NULL
                           OR de.entity_type NOT IN ('contract_clause', 'waiver', 'chatter_promise', 'rule_revision', 'rule_undo_receipt')
                           OR (cl.bucket <> 'ENGINEER_CAPACITY_SOURCE' AND cl.debit_hours > 0 AND de.entity_type = 'rule_undo_receipt')
                       )
                   )
                   OR (
                       cl.provenance_entity_uid IS NOT NULL
                       AND de.entity_type IN ('contract_clause', 'rule_revision', 'rule_undo_receipt')
                       AND (de.tx_superseded_at IS NOT NULL OR NOT (we.service_timestamp <@ de.valid_window))
                   )
                   OR (
                       cl.provenance_entity_uid IS NOT NULL
                       AND cl.bucket <> 'ENGINEER_CAPACITY_SOURCE'
                       AND cl.debit_hours > 0
                       AND de.entity_type <> 'rule_revision'
                       AND NULLIF(de.canonical_payload->>'external_agreement_ref', '') IS NOT NULL
                       AND NULLIF(de.canonical_payload->>'external_agreement_ref', '') <> a.external_agreement_ref
                   )
                   OR (
                       cl.provenance_entity_uid IS NOT NULL
                       AND cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                       AND cl.debit_hours > 0
                       AND (
                           de.entity_type = 'rule_revision'
                           OR (
                               de.entity_type = 'contract_clause'
                               AND COALESCE(de.clause_role, NULLIF(de.canonical_payload->>'clause_role', ''), 'ANY') <> 'ANY'
                               AND (
                                   (cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                                    AND COALESCE(de.clause_role, NULLIF(de.canonical_payload->>'clause_role', '')) <> 'BILLABLE_VARIATION')
                                   OR (cl.bucket = 'QBR_GOODWILL_LEDGER'
                                    AND COALESCE(de.clause_role, NULLIF(de.canonical_payload->>'clause_role', '')) <> 'GOODWILL_WAIVER')
                               )
                           )
                       )
                   )
               ),
               false
           ),
           COALESCE(bool_or(cl.bucket = 'VARIATION_DRAFT_OR_APPROVED' AND a.ruleset_status <> 'SDM_SIGNED_OFF'), false),
           COALESCE(
               bool_or(
                   cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                   AND a.signed_terms_sha256 IS NOT NULL
                   AND (a.current_terms_sha256 IS NULL OR a.current_terms_sha256 <> a.signed_terms_sha256)
               ),
               false
           ),
           COALESCE(bool_or(cl.bucket = 'VARIATION_DRAFT_OR_APPROVED' AND cl.debit_hours > 0), false),
           COALESCE(
               bool_or(
                   cl.debit_hours > 0
                   AND (
                       cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                       OR (cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN') AND cl.realization_class = 'INTERCEPTED_SALARIED_HOURS')
                   )
                   AND NOT (
                       de.entity_type IS DISTINCT FROM 'rule_revision'
                       AND COALESCE(a.rate_schedule, '[]'::jsonb) = '[]'::jsonb
                       AND we.shift_end_ts IS NULL
                       AND (
                           de.canonical_payload IS NULL
                           OR (NOT (de.canonical_payload ? 'rate_overrides') AND NOT (de.canonical_payload ? 'rate_schedule'))
                       )
                       AND NOT EXISTS (
                           SELECT 1
                             FROM graphlode.agreements a2
                            WHERE a2.tenant_id = NEW.tenant_id
                              AND a2.agreement_id <> a.agreement_id
                              AND a2.ruleset_status = 'SDM_SIGNED_OFF'
                              AND (
                                  a2.supersedes_agreement_id = a.agreement_id
                                  OR (a2.external_agreement_ref = a.external_agreement_ref AND a2.archetype = a.archetype)
                              )
                              AND pg_catalog.lower(a2.valid_window) > pg_catalog.lower(a.valid_window)
                       )
                       AND (
                           (
                               cl.realization_class = 'INTERCEPTED_SALARIED_HOURS'
                               AND cl.economic_value = pg_catalog.round(
                                   cl.debit_hours * CASE
                                       WHEN cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                                           THEN COALESCE(a.b1_covered_salaried_rate, ca.loaded_hourly_cost, 0.00)
                                       ELSE COALESCE(ca.loaded_hourly_cost, 0.00)
                                   END,
                                   2
                               )
                           )
                           OR (
                               cl.realization_class IN ('HARD_EXTERNAL_CASH', 'QBR_GOODWILL_MEMO')
                               AND COALESCE(
                                       a.rate_card_matrix->>graphlode.classify_rate_tier_from_cal(
                                           t.work_calendar_code, t.timezone_iana, t.holiday_dates, we.service_timestamp
                                       ),
                                       a.rate_card_matrix->>'STANDARD',
                                       ''
                                   ) ~ '^[0-9]+(\.[0-9]+)?$'
                               AND cl.economic_value = pg_catalog.round(
                                   cl.debit_hours * COALESCE(
                                       a.rate_card_matrix->>graphlode.classify_rate_tier_from_cal(
                                           t.work_calendar_code, t.timezone_iana, t.holiday_dates, we.service_timestamp
                                       ),
                                       a.rate_card_matrix->>'STANDARD'
                                   )::NUMERIC,
                                   2
                               )
                           )
                       )
                   )
               ),
               false
           ),
           COALESCE(
               bool_or(
                   (cl.bucket = 'ENGINEER_CAPACITY_SOURCE' OR (cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN') AND cl.realization_class IS NULL))
                   AND cl.economic_value <> 0.00
               ),
               false
           ),
           COALESCE(
               bool_or(
                   cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                   AND cl.debit_hours > 0 AND cl.realization_class IS NOT NULL AND a.b1_value_covered_delivery IS NOT TRUE
               ),
               false
           ),
           COALESCE(bool_or((cl.bucket = 'ENGINEER_CAPACITY_SOURCE' AND cl.credit_hours > 0) OR (cl.bucket <> 'ENGINEER_CAPACITY_SOURCE' AND cl.debit_hours > 0)), false),
           COALESCE(bool_or((cl.bucket = 'ENGINEER_CAPACITY_SOURCE' AND cl.debit_hours > 0) OR (cl.bucket <> 'ENGINEER_CAPACITY_SOURCE' AND cl.credit_hours > 0)), false),
           COALESCE(bool_or(cl.debit_hours > 0 AND cl.credit_hours > 0), false),
           COALESCE(bool_or(cl.bucket = 'ENGINEER_CAPACITY_SOURCE' AND cl.credit_hours > cl.debit_hours), false),
           COALESCE(bool_or(cl.bucket = 'PREPAID_BLOCK_BURNDOWN'), false),
           COALESCE(bool_or(cl.bucket = 'VARIATION_DRAFT_OR_APPROVED' AND cl.debit_hours > 0 AND a.archetype = 'PREPAID_BLOCK' AND a.prepaid_hours_cap > 0.00), false),
           COALESCE(
               bool_or(
                   cl.bucket = 'VARIATION_DRAFT_OR_APPROVED' AND cl.debit_hours > 0
                   AND (
                       COALESCE(a.realization_routing, '{}'::jsonb) <> '{}'::jsonb
                       OR (a.archetype = 'TM' AND ('engagement:salaried' = ANY(COALESCE(ca.skill_tags, '{}'::TEXT[])) OR 'engagement:subcontractor' = ANY(COALESCE(ca.skill_tags, '{}'::TEXT[]))))
                   )
               ),
               false
           ),
           EXISTS (
               SELECT 1
                 FROM graphlode.domain_entities w0
                WHERE w0.tenant_id = NEW.tenant_id
                  AND w0.entity_type IN ('waiver', 'chatter_promise')
                  AND w0.tx_superseded_at IS NULL
           ),
           EXISTS (
               SELECT 1
                 FROM graphlode.tenant_sop_predicates sp0
                WHERE sp0.tenant_id = NEW.tenant_id
                  AND sp0.status = 'SDM_SIGNED_OFF'
                  AND sp0.signed_doc_sha256 IS NOT NULL
                  AND sp0.signed_doc_sha256 = sp0.source_doc_sha256
           ),
           EXISTS (
               SELECT 1
                 FROM graphlode.domain_entities ts0
                WHERE ts0.tenant_id = NEW.tenant_id
                  AND ts0.entity_type = 'timesheet_entry'
                  AND ts0.tx_superseded_at IS NULL
           ),
           EXISTS (
               SELECT 1
                 FROM graphlode.agreements a_sup0
                WHERE a_sup0.tenant_id = NEW.tenant_id
                  AND a_sup0.ruleset_status = 'SDM_SIGNED_OFF'
                  AND a_sup0.signed_terms_sha256 IS NOT NULL
                  AND (a_sup0.current_terms_sha256 IS NULL OR a_sup0.current_terms_sha256 <> a_sup0.signed_terms_sha256)
           )
      INTO v_batch_count, v_debit_sum, v_credit_sum,
           v_fail_gl003, v_fail_gl004, v_fail_gl005_5a,
           v_has_var_unsigned, v_has_var_drift, v_has_var_debit, v_has_monetized_deb,
           v_has_bad_nonmon, v_has_bad_cov_optin,
           v_has_forward, v_has_reversal, v_has_both_sides,
           v_has_pos_src, v_has_prepaid, v_has_prepaid_var, v_check_eng_routing,
           v_need_gl004_waiv, v_need_gl010, v_need_ts_check, v_need_gl002
      FROM graphlode.conservation_ledger cl
      JOIN graphlode.tenants t ON t.tenant_id = cl.tenant_id
      JOIN graphlode.agreements a ON a.tenant_id = cl.tenant_id AND a.agreement_id = cl.agreement_id
      JOIN graphlode.work_events we ON we.tenant_id = cl.tenant_id AND we.event_id = cl.event_id
      LEFT JOIN graphlode.capacity_allocations ca ON ca.engineer_id = cl.engineer_id
      LEFT JOIN graphlode.domain_entities de ON de.tenant_id = cl.tenant_id AND de.entity_uid = cl.provenance_entity_uid
     WHERE cl.tenant_id = NEW.tenant_id
       AND cl.tx_batch_id = NEW.tx_batch_id;

    v_need_gl002 := v_has_var_unsigned OR v_has_var_drift OR (v_has_var_debit AND v_need_gl002);

    IF COALESCE(v_batch_count, 0) < 2 OR v_debit_sum <> v_credit_sum OR v_need_gl002 THEN
        PERFORM graphlode.fn_check_gl001_gl002(NEW.tenant_id, NEW.tx_batch_id, v_batch_count, v_debit_sum, v_credit_sum, v_need_gl002);
    END IF;
    IF v_fail_gl003 THEN
        PERFORM graphlode.fn_check_gl003(NEW.tenant_id, NEW.tx_batch_id);
    END IF;
    IF v_fail_gl004 OR (v_has_var_debit AND v_need_gl004_waiv) THEN
        PERFORM graphlode.fn_check_gl004(NEW.tenant_id, NEW.tx_batch_id, v_fail_gl004, v_has_var_debit);
    END IF;
    IF v_fail_gl005_5a OR v_has_both_sides OR (v_has_forward AND v_has_reversal)
       OR v_has_bad_cov_optin OR v_check_eng_routing OR v_has_prepaid_var
       OR v_has_bad_nonmon OR v_has_monetized_deb OR v_has_reversal OR (v_has_pos_src AND v_need_ts_check)
    THEN
        PERFORM graphlode.fn_check_gl005(
            NEW.tenant_id, NEW.tx_batch_id,
            v_fail_gl005_5a, v_has_forward, v_has_reversal, v_has_both_sides,
            v_has_bad_cov_optin, v_check_eng_routing, v_has_prepaid_var,
            v_has_bad_nonmon, v_has_monetized_deb, (v_has_pos_src AND v_need_ts_check)
        );
    END IF;
    IF v_has_prepaid THEN
        PERFORM graphlode.fn_check_gl006(NEW.tenant_id, NEW.tx_batch_id);
    END IF;
    IF v_has_forward AND v_need_gl010 THEN
        PERFORM graphlode.fn_check_gl010(NEW.tenant_id, NEW.tx_batch_id);
    END IF;

    PERFORM pg_catalog.set_config('graphlode._verified_batch_key', v_cache_key, true);
    RETURN NULL;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.fn_check_gl001_gl002(TEXT, UUID, BIGINT, NUMERIC, NUMERIC, BOOLEAN) FROM PUBLIC, graphlode_control;
REVOKE ALL ON FUNCTION graphlode.fn_check_gl003(TEXT, UUID) FROM PUBLIC, graphlode_control;
REVOKE ALL ON FUNCTION graphlode.fn_check_gl004(TEXT, UUID, BOOLEAN, BOOLEAN) FROM PUBLIC, graphlode_control;
REVOKE ALL ON FUNCTION graphlode.fn_check_gl005(TEXT, UUID, BOOLEAN, BOOLEAN, BOOLEAN, BOOLEAN, BOOLEAN, BOOLEAN, BOOLEAN, BOOLEAN, BOOLEAN, BOOLEAN) FROM PUBLIC, graphlode_control;
REVOKE ALL ON FUNCTION graphlode.fn_check_gl006(TEXT, UUID) FROM PUBLIC, graphlode_control;
REVOKE ALL ON FUNCTION graphlode.fn_check_gl010(TEXT, UUID) FROM PUBLIC, graphlode_control;

GRANT EXECUTE ON FUNCTION graphlode.fn_check_gl001_gl002(TEXT, UUID, BIGINT, NUMERIC, NUMERIC, BOOLEAN) TO graphlode_owner, graphlode_app;
GRANT EXECUTE ON FUNCTION graphlode.fn_check_gl003(TEXT, UUID) TO graphlode_owner, graphlode_app;
GRANT EXECUTE ON FUNCTION graphlode.fn_check_gl004(TEXT, UUID, BOOLEAN, BOOLEAN) TO graphlode_owner, graphlode_app;
GRANT EXECUTE ON FUNCTION graphlode.fn_check_gl005(TEXT, UUID, BOOLEAN, BOOLEAN, BOOLEAN, BOOLEAN, BOOLEAN, BOOLEAN, BOOLEAN, BOOLEAN, BOOLEAN, BOOLEAN) TO graphlode_owner, graphlode_app;
GRANT EXECUTE ON FUNCTION graphlode.fn_check_gl006(TEXT, UUID) TO graphlode_owner, graphlode_app;
GRANT EXECUTE ON FUNCTION graphlode.fn_check_gl010(TEXT, UUID) TO graphlode_owner, graphlode_app;

RESET ROLE;
