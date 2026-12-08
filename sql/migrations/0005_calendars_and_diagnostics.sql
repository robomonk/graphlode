-- 0005_calendars_and_diagnostics.sql
-- STABLE regional work-calendar functions (ANZ_MON_FRI, UAE_MON_FRI_FRI_PRAYER, KSA_SUN_THU)
-- and zero-SSH SHA-256 chain integrity verification.

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, extensions;
SET LOCAL ROLE graphlode_owner;

CREATE OR REPLACE FUNCTION graphlode.classify_rate_tier(
    p_tenant_id TEXT,
    p_ts        TIMESTAMPTZ
) RETURNS TEXT
LANGUAGE plpgsql
STABLE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_session_tid TEXT;
    v_cal_code    TEXT;
    v_tz          TEXT;
    v_holidays    DATE[];
    v_local_ts    TIMESTAMP;
    v_local_date  DATE;
    v_local_time  TIME;
    v_isodow      INTEGER;
BEGIN
    v_session_tid := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_session_tid IS NULL OR p_tenant_id IS DISTINCT FROM v_session_tid THEN
        PERFORM graphlode.raise_gl_error(
            'GL007',
            'TenantContextError',
            v_session_tid,
            NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_session_tid,
                'target_tenant_id', p_tenant_id,
                'reason', 'calendar_tenant_context_mismatch'
            )
        );
    END IF;

    SELECT t.work_calendar_code, t.timezone_iana, t.holiday_dates
      INTO v_cal_code, v_tz, v_holidays
      FROM graphlode.tenants t
     WHERE t.tenant_id = p_tenant_id;

    IF NOT FOUND THEN
        PERFORM graphlode.raise_gl_error(
            'GL007',
            'TenantContextError',
            v_session_tid,
            NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_session_tid,
                'target_tenant_id', p_tenant_id,
                'reason', 'tenant_not_found'
            )
        );
    END IF;

    v_local_ts   := p_ts AT TIME ZONE v_tz;
    v_local_date := v_local_ts::DATE;
    v_local_time := v_local_ts::TIME;
    v_isodow     := extract(isodow FROM v_local_ts)::INTEGER;

    IF v_local_date = ANY(COALESCE(v_holidays, '{}'::DATE[])) THEN
        RETURN 'WEEKEND_HOLIDAY';
    END IF;

    IF v_cal_code = 'ANZ_MON_FRI' THEN
        IF v_isodow IN (6, 7) THEN
            RETURN 'WEEKEND_HOLIDAY';
        ELSIF v_local_time >= TIME '08:00:00' AND v_local_time < TIME '18:00:00' THEN
            RETURN 'STANDARD';
        ELSE
            RETURN 'AFTER_HOURS';
        END IF;

    ELSIF v_cal_code = 'UAE_MON_FRI_FRI_PRAYER' THEN
        IF v_isodow IN (6, 7) THEN
            RETURN 'WEEKEND_HOLIDAY';
        ELSIF v_isodow BETWEEN 1 AND 4 THEN
            IF v_local_time >= TIME '08:00:00' AND v_local_time < TIME '18:00:00' THEN
                RETURN 'STANDARD';
            ELSE
                RETURN 'AFTER_HOURS';
            END IF;
        ELSE
            -- Friday (non-holiday): 12:00 <= local_time < 14:30 is FRIDAY_PRAYER_WINDOW
            IF v_local_time >= TIME '12:00:00' AND v_local_time < TIME '14:30:00' THEN
                RETURN 'FRIDAY_PRAYER_WINDOW';
            ELSIF (v_local_time >= TIME '08:00:00' AND v_local_time < TIME '12:00:00')
               OR (v_local_time >= TIME '14:30:00' AND v_local_time < TIME '18:00:00') THEN
                RETURN 'STANDARD';
            ELSE
                RETURN 'AFTER_HOURS';
            END IF;
        END IF;

    ELSIF v_cal_code = 'KSA_SUN_THU' THEN
        -- Friday (5) & Saturday (6) are weekend; Sunday (7) & Monday-Thursday (1..4) are working days
        IF v_isodow IN (5, 6) THEN
            RETURN 'WEEKEND_HOLIDAY';
        ELSIF v_local_time >= TIME '08:00:00' AND v_local_time < TIME '17:00:00' THEN
            RETURN 'STANDARD';
        ELSE
            RETURN 'AFTER_HOURS';
        END IF;
    END IF;

    RETURN 'AFTER_HOURS';
END;
$$;

CREATE OR REPLACE FUNCTION graphlode.is_business_time(
    p_tenant_id TEXT,
    p_ts        TIMESTAMPTZ
) RETURNS BOOLEAN
LANGUAGE sql
STABLE
SET search_path = pg_catalog, graphlode
AS $$
    SELECT graphlode.classify_rate_tier(p_tenant_id, p_ts) = 'STANDARD';
$$;

CREATE OR REPLACE FUNCTION graphlode.verify_chain_integrity(p_tenant_id TEXT)
RETURNS TABLE (
    valid            BOOLEAN,
    checked_rows     BIGINT,
    first_broken_seq BIGINT,
    expected_hash    CHAR(64),
    actual_hash      CHAR(64)
)
LANGUAGE plpgsql
STABLE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_session_tid       TEXT;
    v_total             BIGINT;
    v_idx               BIGINT := 0;
    v_running_prev_hash CHAR(64) := pg_catalog.repeat('0', 64);
    v_payload           TEXT;
    v_computed_hash     TEXT;
    r                   RECORD;
BEGIN
    v_session_tid := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_session_tid IS NULL OR p_tenant_id IS DISTINCT FROM v_session_tid THEN
        PERFORM graphlode.raise_gl_error(
            'GL007',
            'TenantContextError',
            v_session_tid,
            NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_session_tid,
                'target_tenant_id', p_tenant_id,
                'reason', 'chain_audit_tenant_context_mismatch'
            )
        );
    END IF;

    IF NOT EXISTS (SELECT 1 FROM graphlode.tenants t WHERE t.tenant_id = p_tenant_id) THEN
        PERFORM graphlode.raise_gl_error(
            'GL007',
            'TenantContextError',
            v_session_tid,
            NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_session_tid,
                'target_tenant_id', p_tenant_id,
                'reason', 'tenant_not_found'
            )
        );
    END IF;

    SELECT count(*)
      INTO v_total
      FROM graphlode.conservation_ledger cl
     WHERE cl.tenant_id = p_tenant_id;

    IF v_total = 0 THEN
        RETURN QUERY SELECT true, 0::BIGINT, NULL::BIGINT, NULL::CHAR(64), NULL::CHAR(64);
        RETURN;
    END IF;

    FOR r IN
        SELECT cl.tenant_id,
               cl.tenant_seq,
               cl.tx_batch_id,
               cl.event_id,
               cl.agreement_id,
               cl.engineer_id,
               cl.bucket,
               cl.realization_class,
               cl.debit_hours,
               cl.credit_hours,
               cl.economic_value,
               cl.provenance_entity_uid,
               cl.recorded_at,
               cl.prev_hash,
               cl.row_hash
          FROM graphlode.conservation_ledger cl
         WHERE cl.tenant_id = p_tenant_id
         ORDER BY cl.tenant_seq ASC, cl.entry_id ASC
    LOOP
        v_idx := v_idx + 1;
        v_payload := pg_catalog.concat_ws(
            '|',
            r.tenant_id,
            v_idx::TEXT,
            r.tx_batch_id::TEXT,
            r.event_id::TEXT,
            r.agreement_id::TEXT,
            r.engineer_id,
            r.bucket,
            COALESCE(r.realization_class, ''),
            r.debit_hours::NUMERIC(10,2)::TEXT,
            r.credit_hours::NUMERIC(10,2)::TEXT,
            r.economic_value::NUMERIC(14,2)::TEXT,
            COALESCE(r.provenance_entity_uid::TEXT, ''),
            (extract(epoch FROM r.recorded_at)::NUMERIC(20,6))::TEXT,
            v_running_prev_hash
        );
        v_computed_hash := pg_catalog.encode(
            pg_catalog.sha256(pg_catalog.convert_to(v_payload, 'UTF8')),
            'hex'
        );

        IF r.tenant_seq <> v_idx
           OR r.prev_hash <> v_running_prev_hash
           OR r.row_hash <> v_computed_hash THEN
            RETURN QUERY SELECT
                false,
                v_total,
                r.tenant_seq,
                v_computed_hash::CHAR(64),
                r.row_hash;
            RETURN;
        END IF;

        v_running_prev_hash := r.row_hash;
    END LOOP;

    RETURN QUERY SELECT true, v_total, NULL::BIGINT, NULL::CHAR(64), NULL::CHAR(64);
END;
$$;

REVOKE ALL ON FUNCTION graphlode.classify_rate_tier(TEXT, TIMESTAMPTZ) FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.classify_rate_tier(TEXT, TIMESTAMPTZ) TO graphlode_app;

REVOKE ALL ON FUNCTION graphlode.is_business_time(TEXT, TIMESTAMPTZ) FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.is_business_time(TEXT, TIMESTAMPTZ) TO graphlode_app;

REVOKE ALL ON FUNCTION graphlode.verify_chain_integrity(TEXT) FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.verify_chain_integrity(TEXT) TO graphlode_app;

RESET ROLE;
