-- sql/functions/30_valuation_and_schedules.sql
-- Repeatable module:
--   1. `graphlode.find_superseding_agreements(...)` — single overlap lookup helper (eliminating 8x
--      copy-paste; permits archetype-changing signed renewals when `supersedes_agreement_id` is explicit)
--   2. `graphlode.calendar_tier_boundaries(...)` — generates work-calendar tier transition timestamps
--      within `[p_start, p_end]` so shifts straddling STANDARD/AFTER_HOURS/FRIDAY_PRAYER_WINDOW/WEEKEND
--      split accurately (C-M03c)
--   3. `graphlode.compute_expected_ledger_economic_value(...)` — clean modular valuation

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions;
SET LOCAL ROLE graphlode_owner;

-- Pure SQL inlinable rate-tier helper avoiding repeated `tenants` lookups on hot conservation paths
CREATE OR REPLACE FUNCTION graphlode.classify_rate_tier_from_cal(
    p_cal_code TEXT,
    p_tz       TEXT,
    p_holidays DATE[],
    p_ts       TIMESTAMPTZ
) RETURNS TEXT
LANGUAGE sql
IMMUTABLE
AS $$
    SELECT CASE
        WHEN (p_ts AT TIME ZONE p_tz)::DATE = ANY(COALESCE(p_holidays, '{}'::DATE[]))
            THEN 'WEEKEND_HOLIDAY'
        WHEN p_cal_code = 'ANZ_MON_FRI' THEN
            CASE
                WHEN extract(isodow FROM (p_ts AT TIME ZONE p_tz))::INTEGER IN (6, 7) THEN 'WEEKEND_HOLIDAY'
                WHEN (p_ts AT TIME ZONE p_tz)::TIME >= TIME '08:00:00'
                 AND (p_ts AT TIME ZONE p_tz)::TIME <  TIME '18:00:00' THEN 'STANDARD'
                ELSE 'AFTER_HOURS'
            END
        WHEN p_cal_code = 'UAE_MON_FRI_FRI_PRAYER' THEN
            CASE
                WHEN extract(isodow FROM (p_ts AT TIME ZONE p_tz))::INTEGER IN (6, 7) THEN 'WEEKEND_HOLIDAY'
                WHEN extract(isodow FROM (p_ts AT TIME ZONE p_tz))::INTEGER BETWEEN 1 AND 4 THEN
                    CASE
                        WHEN (p_ts AT TIME ZONE p_tz)::TIME >= TIME '08:00:00'
                         AND (p_ts AT TIME ZONE p_tz)::TIME <  TIME '18:00:00' THEN 'STANDARD'
                        ELSE 'AFTER_HOURS'
                    END
                ELSE
                    CASE
                        WHEN (p_ts AT TIME ZONE p_tz)::TIME >= TIME '12:00:00'
                         AND (p_ts AT TIME ZONE p_tz)::TIME <  TIME '14:30:00' THEN 'FRIDAY_PRAYER_WINDOW'
                        WHEN ((p_ts AT TIME ZONE p_tz)::TIME >= TIME '08:00:00'
                              AND (p_ts AT TIME ZONE p_tz)::TIME < TIME '12:00:00')
                          OR ((p_ts AT TIME ZONE p_tz)::TIME >= TIME '14:30:00'
                              AND (p_ts AT TIME ZONE p_tz)::TIME < TIME '18:00:00') THEN 'STANDARD'
                        ELSE 'AFTER_HOURS'
                    END
            END
        WHEN p_cal_code = 'KSA_SUN_THU' THEN
            CASE
                WHEN extract(isodow FROM (p_ts AT TIME ZONE p_tz))::INTEGER IN (5, 6) THEN 'WEEKEND_HOLIDAY'
                WHEN (p_ts AT TIME ZONE p_tz)::TIME >= TIME '08:00:00'
                 AND (p_ts AT TIME ZONE p_tz)::TIME <  TIME '17:00:00' THEN 'STANDARD'
                ELSE 'AFTER_HOURS'
            END
        ELSE 'AFTER_HOURS'
    END;
$$;

REVOKE ALL ON FUNCTION graphlode.classify_rate_tier_from_cal(TEXT, TEXT, DATE[], TIMESTAMPTZ)
    FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.classify_rate_tier_from_cal(TEXT, TEXT, DATE[], TIMESTAMPTZ)
    TO graphlode_owner, graphlode_app;

CREATE OR REPLACE FUNCTION graphlode.find_superseding_agreements(
    p_tenant_id       TEXT,
    p_agreement_id    UUID,
    p_ext_agr_ref     TEXT,
    p_archetype       TEXT,
    p_base_window     TSTZRANGE,
    p_shift_window    TSTZRANGE
) RETURNS TABLE (
    agreement_id             UUID,
    valid_window             TSTZRANGE,
    rate_card_matrix         JSONB,
    rate_schedule            JSONB,
    b1_covered_salaried_rate NUMERIC,
    signed_terms_sha256      CHAR(64),
    current_terms_sha256     CHAR(64),
    signed_off_at            TIMESTAMPTZ
)
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, graphlode
AS $$
    SELECT a2.agreement_id,
           a2.valid_window,
           a2.rate_card_matrix,
           COALESCE(a2.rate_schedule, '[]'::jsonb) AS rate_schedule,
           a2.b1_covered_salaried_rate,
           a2.signed_terms_sha256,
           a2.current_terms_sha256,
           a2.signed_off_at
      FROM graphlode.agreements a2
     WHERE a2.tenant_id = p_tenant_id
       AND a2.agreement_id <> p_agreement_id
       AND a2.ruleset_status = 'SDM_SIGNED_OFF'
       AND (
           a2.supersedes_agreement_id = p_agreement_id
           OR (
               a2.external_agreement_ref = p_ext_agr_ref
               AND a2.archetype = p_archetype
           )
       )
       AND pg_catalog.lower(a2.valid_window) > pg_catalog.lower(p_base_window)
       AND a2.valid_window && p_shift_window
     ORDER BY pg_catalog.lower(a2.valid_window) DESC,
              a2.signed_off_at DESC NULLS LAST,
              a2.agreement_id ASC;
$$;

REVOKE ALL ON FUNCTION graphlode.find_superseding_agreements(TEXT, UUID, TEXT, TEXT, TSTZRANGE, TSTZRANGE)
    FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.find_superseding_agreements(TEXT, UUID, TEXT, TEXT, TSTZRANGE, TSTZRANGE)
    TO graphlode_owner, graphlode_app;

-- Generate local work-calendar tier transition boundaries inside (p_start, p_end)
CREATE OR REPLACE FUNCTION graphlode.calendar_tier_boundaries(
    p_tenant_id TEXT,
    p_start     TIMESTAMPTZ,
    p_end       TIMESTAMPTZ
) RETURNS SETOF TIMESTAMPTZ
LANGUAGE plpgsql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_cal_code TEXT;
    v_tz       TEXT;
    v_d        DATE;
    v_d_start  DATE;
    v_d_end    DATE;
    v_t        TIME;
    v_ts       TIMESTAMPTZ;
    v_times    TIME[];
BEGIN
    IF p_start IS NULL OR p_end IS NULL OR p_end <= p_start THEN
        RETURN;
    END IF;
    -- Cap multi-day shifts at 31 days to prevent pathological loop blowup
    IF (p_end - p_start) > INTERVAL '31 days' THEN
        RETURN;
    END IF;

    SELECT t.work_calendar_code, t.timezone_iana
      INTO v_cal_code, v_tz
      FROM graphlode.tenants t
     WHERE t.tenant_id = p_tenant_id;

    IF NOT FOUND THEN
        RETURN;
    END IF;

    IF v_cal_code = 'UAE_MON_FRI_FRI_PRAYER' THEN
        v_times := ARRAY[TIME '00:00:00', TIME '08:00:00', TIME '12:00:00', TIME '14:30:00', TIME '18:00:00'];
    ELSIF v_cal_code = 'KSA_SUN_THU' THEN
        v_times := ARRAY[TIME '00:00:00', TIME '08:00:00', TIME '17:00:00'];
    ELSE
        v_times := ARRAY[TIME '00:00:00', TIME '08:00:00', TIME '18:00:00'];
    END IF;

    v_d_start := (p_start AT TIME ZONE v_tz)::DATE;
    v_d_end   := (p_end   AT TIME ZONE v_tz)::DATE;
    v_d       := v_d_start;

    WHILE v_d <= v_d_end
    LOOP
        FOREACH v_t IN ARRAY v_times
        LOOP
            v_ts := (v_d + v_t) AT TIME ZONE v_tz;
            IF v_ts > p_start AND v_ts < p_end THEN
                RETURN NEXT v_ts;
            END IF;
        END LOOP;
        v_d := v_d + 1;
    END LOOP;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.calendar_tier_boundaries(TEXT, TIMESTAMPTZ, TIMESTAMPTZ)
    FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.calendar_tier_boundaries(TEXT, TIMESTAMPTZ, TIMESTAMPTZ)
    TO graphlode_owner, graphlode_app;

-- Updated server-authoritative economic value calculator (splits across schedule, superseding agreements,
-- AND explicit shift_start_ts/shift_end_ts calendar-tier boundaries)
CREATE OR REPLACE FUNCTION graphlode.compute_expected_ledger_economic_value(
    p_tenant_id             TEXT,
    p_event_id              UUID,
    p_agreement_id          UUID,
    p_engineer_id           TEXT,
    p_bucket                TEXT,
    p_realization_class     TEXT,
    p_debit_hours           NUMERIC,
    p_credit_hours          NUMERIC,
    p_provenance_entity_uid UUID DEFAULT NULL
) RETURNS NUMERIC(14,2)
LANGUAGE plpgsql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_session_tid    TEXT;
    v_service_ts     TIMESTAMPTZ;
    v_shift_start    TIMESTAMPTZ;
    v_shift_end      TIMESTAMPTZ;
    v_has_explicit_s BOOLEAN := false;
    v_span_hours     NUMERIC;
    v_ext_agr_ref    TEXT;
    v_rc_matrix      JSONB;
    v_rate_sched     JSONB;
    v_clause_sched   JSONB := '[]'::jsonb;
    v_clause_ov      JSONB := NULL;
    v_tier           TEXT;
    v_de             RECORD;
    v_clause_de      RECORD;
    v_clause_found   BOOLEAN := false;
    v_rule_spec      JSONB;
    v_mult_txt       TEXT;
    v_mult           NUMERIC := 1.00;
    v_parent_txt     TEXT;
    v_sal_rate       NUMERIC := 0.00;
    v_sal_fallback   NUMERIC := 0.00;
    v_unit_rate      NUMERIC;
    v_has_overlap    BOOLEAN := false;
    v_cuts           TIMESTAMPTZ[];
    v_idx            INTEGER;
    v_seg_lo         TIMESTAMPTZ;
    v_seg_hi         TIMESTAMPTZ;
    v_seg_hours      NUMERIC;
    v_seg_tier       TEXT;
    v_seg_rate       NUMERIC;
    v_eff_agr        RECORD;
    v_eff_sched      JSONB;
    v_eff_rc         JSONB;
    v_eff_cl_ov      JSONB;
    v_eff_sal_fb     NUMERIC;
    v_seg_superseded BOOLEAN := false;
    v_weighted_sum   NUMERIC := 0.00;
BEGIN
    v_session_tid := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_session_tid IS NULL OR p_tenant_id IS NULL OR v_session_tid <> p_tenant_id THEN
        PERFORM graphlode.raise_gl_error(
            'GL007',
            'TenantContextError',
            v_session_tid,
            NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_session_tid,
                'target_tenant_id', p_tenant_id,
                'reason', 'mismatched_economic_value_tenant_context'
            )
        );
    END IF;

    IF p_bucket = 'ENGINEER_CAPACITY_SOURCE'
       OR p_realization_class IS NULL
       OR COALESCE(p_debit_hours, 0.00) <= 0.00
    THEN
        RETURN 0.00;
    END IF;

    SELECT we.service_timestamp,
           we.shift_start_ts,
           we.shift_end_ts,
           a.external_agreement_ref,
           a.archetype,
           a.valid_window AS agreement_valid_window,
           a.rate_card_matrix,
           a.rate_schedule,
           a.b1_value_covered_delivery,
           a.b1_covered_salaried_rate,
           CASE
               WHEN p_realization_class IN ('HARD_EXTERNAL_CASH', 'QBR_GOODWILL_MEMO')
                   THEN graphlode.classify_rate_tier_from_cal(
                       t.work_calendar_code,
                       t.timezone_iana,
                       t.holiday_dates,
                       we.service_timestamp
                   )
               ELSE 'STANDARD'
           END AS rate_tier,
           COALESCE(ca.loaded_hourly_cost, 0.00) AS sal_rate,
           de.entity_uid AS de_uid,
           de.entity_type AS de_type,
           de.canonical_payload AS de_payload,
           de.valid_window AS de_window,
           de.tx_superseded_at AS de_superseded,
           EXISTS (
               SELECT 1
                 FROM graphlode.agreements a2
                WHERE a2.tenant_id = p_tenant_id
                  AND a2.agreement_id <> p_agreement_id
                  AND a2.ruleset_status = 'SDM_SIGNED_OFF'
                  AND (
                      a2.supersedes_agreement_id = p_agreement_id
                      OR (
                          a2.external_agreement_ref = a.external_agreement_ref
                          AND a2.archetype = a.archetype
                      )
                  )
                  AND pg_catalog.lower(a2.valid_window) > pg_catalog.lower(a.valid_window)
                  AND a2.valid_window && pg_catalog.tstzrange(
                      COALESCE(we.shift_start_ts, we.service_timestamp),
                      CASE
                          WHEN we.shift_end_ts IS NOT NULL
                               AND we.shift_end_ts > COALESCE(we.shift_start_ts, we.service_timestamp)
                              THEN we.shift_end_ts
                          ELSE COALESCE(we.shift_start_ts, we.service_timestamp)
                               + (p_debit_hours * INTERVAL '1 hour')
                      END,
                      '[)'
                  )
           ) AS has_sup_overlap
      INTO v_de
      FROM graphlode.work_events we
      JOIN graphlode.tenants t
        ON t.tenant_id = we.tenant_id
      JOIN graphlode.agreements a
        ON a.tenant_id = we.tenant_id
       AND a.agreement_id = p_agreement_id
      LEFT JOIN graphlode.capacity_allocations ca
        ON ca.engineer_id = p_engineer_id
      LEFT JOIN graphlode.domain_entities de
        ON p_provenance_entity_uid IS NOT NULL
       AND de.tenant_id = p_tenant_id
       AND de.entity_uid = p_provenance_entity_uid
     WHERE we.tenant_id = p_tenant_id
       AND we.event_id = p_event_id;

    IF NOT FOUND THEN
        RETURN 0.00;
    END IF;

    IF p_bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN') THEN
        IF p_realization_class <> 'INTERCEPTED_SALARIED_HOURS'
           OR v_de.b1_value_covered_delivery IS NOT TRUE
        THEN
            RETURN 0.00;
        END IF;
    END IF;

    v_service_ts  := v_de.service_timestamp;
    v_ext_agr_ref := v_de.external_agreement_ref;
    v_rc_matrix   := v_de.rate_card_matrix;
    v_rate_sched  := COALESCE(v_de.rate_schedule, '[]'::jsonb);
    v_tier        := v_de.rate_tier;
    v_sal_rate    := v_de.sal_rate;

    IF p_provenance_entity_uid IS NOT NULL AND v_de.de_uid IS NOT NULL THEN
        IF v_de.de_type = 'rule_revision' THEN
            v_rule_spec := CASE
                WHEN pg_catalog.jsonb_typeof(v_de.de_payload->'rule_spec') = 'object'
                    THEN v_de.de_payload->'rule_spec'
                ELSE v_de.de_payload
            END;

            v_mult_txt := v_rule_spec->>'rate_multiplier';
            IF v_mult_txt IS NOT NULL AND pg_catalog.length(pg_catalog.btrim(v_mult_txt)) > 0 THEN
                IF pg_catalog.btrim(v_mult_txt) !~ '^[0-9]+(\.[0-9]+)?$' THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL005', 'EntitlementMismatchError', p_tenant_id, NULL,
                        pg_catalog.jsonb_build_object(
                            'provenance_entity_uid', p_provenance_entity_uid::TEXT,
                            'rate_multiplier', v_mult_txt,
                            'reason', 'missing_authoritative_rate'
                        )
                    );
                END IF;
                v_mult := pg_catalog.btrim(v_mult_txt)::NUMERIC;
            END IF;

            v_parent_txt := COALESCE(
                CASE
                    WHEN pg_catalog.jsonb_typeof(v_de.de_payload->'rule_spec') = 'object'
                        THEN v_de.de_payload->'rule_spec'->>'provenance_entity_uid'
                    ELSE NULL
                END,
                v_de.de_payload->>'provenance_entity_uid'
            );
            IF v_parent_txt IS NOT NULL
               AND v_parent_txt ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
            THEN
                SELECT de2.entity_uid,
                       de2.entity_type,
                       de2.canonical_payload,
                       de2.valid_window,
                       de2.tx_superseded_at
                  INTO v_clause_de
                  FROM graphlode.domain_entities de2
                 WHERE de2.tenant_id = p_tenant_id
                   AND de2.entity_uid = v_parent_txt::UUID;

                IF NOT FOUND THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL005', 'EntitlementMismatchError', p_tenant_id, NULL,
                        pg_catalog.jsonb_build_object('provenance_entity_uid', v_parent_txt, 'reason', 'missing_provenance')
                    );
                END IF;
                IF v_clause_de.tx_superseded_at IS NOT NULL THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL005', 'EntitlementMismatchError', p_tenant_id, NULL,
                        pg_catalog.jsonb_build_object('provenance_entity_uid', v_parent_txt, 'reason', 'superseded_provenance')
                    );
                END IF;
                IF NOT (v_service_ts <@ v_clause_de.valid_window) THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL005', 'EntitlementMismatchError', p_tenant_id, NULL,
                        pg_catalog.jsonb_build_object('provenance_entity_uid', v_parent_txt, 'reason', 'provenance_outside_valid_window')
                    );
                END IF;
                v_clause_found := true;
            END IF;
        ELSE
            SELECT v_de.de_uid AS entity_uid,
                   v_de.de_type AS entity_type,
                   v_de.de_payload AS canonical_payload,
                   v_de.de_window AS valid_window,
                   v_de.de_superseded AS tx_superseded_at
              INTO v_clause_de;
            v_clause_found := true;
        END IF;

        IF v_clause_found THEN
            IF NULLIF(v_clause_de.canonical_payload->>'external_agreement_ref', '') IS NOT NULL
               AND NULLIF(v_clause_de.canonical_payload->>'external_agreement_ref', '') <> v_ext_agr_ref
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL005', 'EntitlementMismatchError', p_tenant_id, NULL,
                    pg_catalog.jsonb_build_object(
                        'agreement_id', p_agreement_id::TEXT,
                        'expected_external_agreement_ref', v_ext_agr_ref,
                        'clause_external_agreement_ref', v_clause_de.canonical_payload->>'external_agreement_ref',
                        'provenance_entity_uid', v_clause_de.entity_uid::TEXT,
                        'reason', 'clause_agreement_mismatch'
                    )
                );
            END IF;
            IF v_clause_de.entity_type = 'contract_clause' THEN
                IF pg_catalog.jsonb_typeof(v_clause_de.canonical_payload->'rate_overrides') = 'object' THEN
                    v_clause_ov := v_clause_de.canonical_payload->'rate_overrides';
                END IF;
                IF pg_catalog.jsonb_typeof(v_clause_de.canonical_payload->'rate_schedule') = 'array' THEN
                    v_clause_sched := v_clause_de.canonical_payload->'rate_schedule';
                END IF;
            END IF;
        END IF;
    END IF;

    v_sal_fallback := CASE
        WHEN p_bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
            THEN COALESCE(v_de.b1_covered_salaried_rate, v_sal_rate, 0.00)
        ELSE COALESCE(v_sal_rate, 0.00)
    END;

    v_has_explicit_s := (v_de.shift_start_ts IS NOT NULL AND v_de.shift_end_ts IS NOT NULL
                         AND v_de.shift_end_ts > v_de.shift_start_ts);
    v_shift_start    := COALESCE(v_de.shift_start_ts, v_service_ts);
    v_shift_end      := COALESCE(v_de.shift_end_ts, v_shift_start + (p_debit_hours * INTERVAL '1 hour'));
    IF v_shift_end <= v_shift_start THEN
        v_shift_end := v_shift_start + (p_debit_hours * INTERVAL '1 hour');
    END IF;

    v_has_overlap := COALESCE(v_de.has_sup_overlap, false);

    -- Fast path: no schedule, no superseding overlap, no explicit shift window spanning tier transitions
    IF pg_catalog.jsonb_array_length(v_rate_sched) = 0
       AND pg_catalog.jsonb_array_length(v_clause_sched) = 0
       AND NOT v_has_overlap
       AND (NOT v_has_explicit_s OR p_realization_class = 'INTERCEPTED_SALARIED_HOURS')
    THEN
        IF p_realization_class = 'INTERCEPTED_SALARIED_HOURS' THEN
            v_unit_rate := COALESCE(v_sal_fallback, 0.00);
        ELSIF p_realization_class IN ('HARD_EXTERNAL_CASH', 'QBR_GOODWILL_MEMO') THEN
            v_mult_txt := NULL;
            IF v_clause_ov IS NOT NULL AND pg_catalog.jsonb_typeof(v_clause_ov) = 'object' THEN
                v_mult_txt := COALESCE(v_clause_ov->>v_tier, v_clause_ov->>'STANDARD');
            END IF;
            IF (v_mult_txt IS NULL OR pg_catalog.btrim(v_mult_txt) !~ '^[0-9]+(\.[0-9]+)?$')
               AND v_rc_matrix IS NOT NULL
               AND pg_catalog.jsonb_typeof(v_rc_matrix) = 'object'
            THEN
                v_mult_txt := COALESCE(v_rc_matrix->>v_tier, v_rc_matrix->>'STANDARD');
            END IF;
            IF v_mult_txt IS NOT NULL AND pg_catalog.btrim(v_mult_txt) ~ '^[0-9]+(\.[0-9]+)?$' THEN
                v_unit_rate := pg_catalog.btrim(v_mult_txt)::NUMERIC;
            ELSE
                v_unit_rate := 0.00;
            END IF;
        ELSE
            v_unit_rate := 0.00;
        END IF;
        RETURN pg_catalog.round(p_debit_hours * v_unit_rate * v_mult, 2)::NUMERIC(14,2);
    END IF;

    v_span_hours := extract(epoch FROM (v_shift_end - v_shift_start))::NUMERIC / 3600.0;
    IF v_span_hours <= 0 THEN
        v_span_hours := p_debit_hours;
    END IF;

    WITH sup AS (
        SELECT *
          FROM graphlode.find_superseding_agreements(
                   p_tenant_id,
                   p_agreement_id,
                   v_ext_agr_ref,
                   v_de.archetype,
                   v_de.agreement_valid_window,
                   pg_catalog.tstzrange(v_shift_start, v_shift_end, '[)')
               )
         WHERE v_has_overlap
    ),
    raw_cuts AS (
        SELECT v_shift_start AS ts
        UNION ALL
        SELECT v_shift_end AS ts
        UNION ALL
        SELECT graphlode.try_parse_timestamptz(e->>'effective_from')
          FROM pg_catalog.jsonb_array_elements(v_rate_sched || v_clause_sched) AS e
         WHERE pg_catalog.jsonb_typeof(e) = 'object'
           AND graphlode.try_parse_timestamptz(e->>'effective_from') IS NOT NULL
        UNION ALL
        SELECT graphlode.try_parse_timestamptz(e->>'effective_to')
          FROM pg_catalog.jsonb_array_elements(v_rate_sched || v_clause_sched) AS e
         WHERE pg_catalog.jsonb_typeof(e) = 'object'
           AND graphlode.try_parse_timestamptz(e->>'effective_to') IS NOT NULL
        UNION ALL
        SELECT pg_catalog.lower(sup.valid_window)
          FROM sup WHERE NOT pg_catalog.lower_inf(sup.valid_window)
        UNION ALL
        SELECT pg_catalog.upper(sup.valid_window)
          FROM sup WHERE NOT pg_catalog.upper_inf(sup.valid_window)
        UNION ALL
        SELECT graphlode.try_parse_timestamptz(e2->>'effective_from')
          FROM sup, LATERAL pg_catalog.jsonb_array_elements(sup.rate_schedule) AS e2
         WHERE pg_catalog.jsonb_typeof(e2) = 'object'
           AND graphlode.try_parse_timestamptz(e2->>'effective_from') IS NOT NULL
        UNION ALL
        SELECT graphlode.try_parse_timestamptz(e2->>'effective_to')
          FROM sup, LATERAL pg_catalog.jsonb_array_elements(sup.rate_schedule) AS e2
         WHERE pg_catalog.jsonb_typeof(e2) = 'object'
           AND graphlode.try_parse_timestamptz(e2->>'effective_to') IS NOT NULL
        UNION ALL
        SELECT cb_ts
          FROM graphlode.calendar_tier_boundaries(p_tenant_id, v_shift_start, v_shift_end) AS cb_ts
         WHERE v_has_explicit_s
           AND p_realization_class IN ('HARD_EXTERNAL_CASH', 'QBR_GOODWILL_MEMO')
    )
    SELECT ARRAY(
               SELECT DISTINCT ts
                 FROM raw_cuts
                WHERE ts >= v_shift_start
                  AND ts <= v_shift_end
                ORDER BY ts ASC
           )
      INTO v_cuts;

    FOR v_idx IN 1..(pg_catalog.array_length(v_cuts, 1) - 1)
    LOOP
        v_seg_lo    := v_cuts[v_idx];
        v_seg_hi    := v_cuts[v_idx + 1];
        v_seg_hours := extract(epoch FROM (v_seg_hi - v_seg_lo))::NUMERIC / 3600.0;
        IF v_seg_hours <= 0 THEN
            CONTINUE;
        END IF;

        v_eff_rc         := v_rc_matrix;
        v_eff_sched      := v_rate_sched;
        v_eff_cl_ov      := v_clause_ov;
        v_eff_sal_fb     := v_sal_fallback;
        v_seg_superseded := false;

        IF v_has_overlap THEN
            SELECT s.agreement_id,
                   s.rate_card_matrix,
                   s.rate_schedule,
                   s.b1_covered_salaried_rate
              INTO v_eff_agr
              FROM graphlode.find_superseding_agreements(
                       p_tenant_id,
                       p_agreement_id,
                       v_ext_agr_ref,
                       v_de.archetype,
                       v_de.agreement_valid_window,
                       pg_catalog.tstzrange(v_seg_lo, v_seg_hi, '[)')
                   ) AS s
             WHERE v_seg_lo <@ s.valid_window
             LIMIT 1;

            IF FOUND THEN
                v_seg_superseded := true;
                v_eff_rc         := v_eff_agr.rate_card_matrix;
                v_eff_sched      := v_eff_agr.rate_schedule;
                v_eff_cl_ov      := NULL;
                IF p_bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN') THEN
                    v_eff_sal_fb := COALESCE(v_eff_agr.b1_covered_salaried_rate, v_sal_rate, 0.00);
                END IF;
            END IF;
        END IF;

        v_seg_tier := CASE
            WHEN p_realization_class IN ('HARD_EXTERNAL_CASH', 'QBR_GOODWILL_MEMO')
                THEN graphlode.classify_rate_tier(p_tenant_id, v_seg_lo)
            ELSE 'STANDARD'
        END;

        v_seg_rate := graphlode.resolve_schedule_unit_rate(
            v_eff_sched,
            v_eff_rc,
            v_eff_cl_ov,
            v_seg_tier,
            p_realization_class,
            v_seg_lo,
            v_eff_sal_fb,
            CASE WHEN v_seg_superseded THEN '[]'::jsonb ELSE v_clause_sched END
        );
        v_weighted_sum := v_weighted_sum + (v_seg_hours * v_seg_rate);
    END LOOP;

    RETURN pg_catalog.round(
        v_weighted_sum * (p_debit_hours / v_span_hours) * v_mult,
        2
    )::NUMERIC(14,2);
END;
$$;

RESET ROLE;
