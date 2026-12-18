-- sql/functions/20_waivers_and_agreements.sql
-- Repeatable module:
--   1. `graphlode.is_waiver_valid_for_event(...)` — single authoritative waiver predicate
--      (replaces 4 copy-pasted predicates in 0013, fails closed on omitted `author_is_internal_staff`
--      for chatter_promise/GL004-4b/GL010, respects optional `waived_clause_ref`)
--   2. `graphlode.compute_prepaid_burndown(...)` — single authoritative STABLE prepaid burndown
--      calculator shared by GL005 5b4, GL006, ScorecardService, egm_loop, and /context/retrieve
--   3. `graphlode.compute_agreement_terms_sha256(...)` + trigger-maintained `current_terms_sha256`

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions;
SET LOCAL ROLE graphlode_owner;

-- 1. Single authoritative waiver-validity predicate (pure SQL -> inlined by planner, zero dynamic SQL)
CREATE OR REPLACE FUNCTION graphlode.is_waiver_valid_for_event(
    p_entity_type             TEXT,
    p_tx_superseded_at        TIMESTAMPTZ,
    p_valid_window            TSTZRANGE,
    p_payload                 JSONB,
    p_service_timestamp       TIMESTAMPTZ,
    p_event_id                UUID,
    p_external_event_ref      TEXT,
    p_external_source_model   TEXT,
    p_external_agreement_ref  TEXT,
    p_require_internal_author BOOLEAN DEFAULT true,
    p_clause_code             TEXT DEFAULT NULL
) RETURNS BOOLEAN
LANGUAGE sql
IMMUTABLE
SET search_path = pg_catalog
AS $$
    SELECT
        p_entity_type IN ('waiver', 'chatter_promise')
        AND p_tx_superseded_at IS NULL
        AND p_payload IS NOT NULL
        AND pg_catalog.jsonb_typeof(p_payload) = 'object'
        AND COALESCE(p_payload->'superseded', 'false'::jsonb) IS DISTINCT FROM 'true'::jsonb
        AND p_service_timestamp IS NOT NULL
        AND p_valid_window IS NOT NULL
        AND (p_service_timestamp <@ p_valid_window)
        AND (
            CASE
                WHEN p_require_internal_author OR p_entity_type = 'chatter_promise'
                    THEN (p_payload->'author_is_internal_staff') = 'true'::jsonb
                ELSE (
                    NOT pg_catalog.jsonb_exists(p_payload, 'author_is_internal_staff')
                    OR (p_payload->'author_is_internal_staff') = 'true'::jsonb
                )
            END
        )
        AND (
            p_clause_code IS NULL
            OR NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'waived_clause_ref', '')), '') IS NULL
            OR pg_catalog.lower(pg_catalog.btrim(p_payload->>'waived_clause_ref'))
               = pg_catalog.lower(pg_catalog.btrim(p_clause_code))
        )
        AND (
            NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'external_agreement_ref', '')), '') IS NULL
            OR NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'external_agreement_ref', '')), '')
               = p_external_agreement_ref
        )
        AND (
            COALESCE(p_payload->'applies_to_agreement', 'false'::jsonb) IS DISTINCT FROM 'true'::jsonb
            OR NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'external_agreement_ref', '')), '')
               = p_external_agreement_ref
        )
        AND (
            (
                COALESCE(p_payload->'applies_to_agreement', 'false'::jsonb) = 'true'::jsonb
                AND NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'external_agreement_ref', '')), '')
                    = p_external_agreement_ref
            )
            OR (
                COALESCE(p_payload->'applies_to_agreement', 'false'::jsonb) IS DISTINCT FROM 'true'::jsonb
                AND NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'event_id', '')), '') IS NULL
                AND NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'external_event_ref', '')), '') IS NULL
                AND (
                    NOT p_require_internal_author
                    OR NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'external_agreement_ref', '')), '')
                       = p_external_agreement_ref
                )
            )
            OR (
                COALESCE(p_payload->'applies_to_agreement', 'false'::jsonb) IS DISTINCT FROM 'true'::jsonb
                AND (
                    NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'event_id', '')), '') IS NOT NULL
                    OR NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'external_event_ref', '')), '') IS NOT NULL
                )
                AND (
                    NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'event_id', '')), '') IS NULL
                    OR pg_catalog.btrim(p_payload->>'event_id') = p_event_id::TEXT
                )
                AND (
                    NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'external_event_ref', '')), '') IS NULL
                    OR (
                        pg_catalog.btrim(p_payload->>'external_event_ref') = p_external_event_ref
                        AND (
                            NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'external_source_model', '')), '') IS NULL
                            OR pg_catalog.btrim(p_payload->>'external_source_model') = p_external_source_model
                        )
                    )
                )
            )
        );
$$;

REVOKE ALL ON FUNCTION graphlode.is_waiver_valid_for_event(
    TEXT, TIMESTAMPTZ, TSTZRANGE, JSONB, TIMESTAMPTZ, UUID, TEXT, TEXT, TEXT, BOOLEAN, TEXT
) FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.is_waiver_valid_for_event(
    TEXT, TIMESTAMPTZ, TSTZRANGE, JSONB, TIMESTAMPTZ, UUID, TEXT, TEXT, TEXT, BOOLEAN, TEXT
) TO graphlode_owner, graphlode_app;

-- 2. Single authoritative STABLE prepaid burndown calculator
CREATE OR REPLACE FUNCTION graphlode.compute_prepaid_burndown(
    p_tenant_id          TEXT,
    p_agreement_id       UUID,
    p_ref_ts             TIMESTAMPTZ,
    p_exclude_batch_id   UUID DEFAULT NULL,
    p_chronological_only BOOLEAN DEFAULT false
) RETURNS NUMERIC(14,2)
LANGUAGE plpgsql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_session_tid  TEXT;
    v_cadence      TEXT;
    v_tz           TEXT;
    v_period_start TIMESTAMPTZ;
    v_period_end   TIMESTAMPTZ;
    v_local_month  TIMESTAMP;
    v_sum          NUMERIC(14,2) := 0.00;
BEGIN
    v_session_tid := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_session_tid IS NULL OR p_tenant_id IS DISTINCT FROM v_session_tid THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_session_tid, NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_session_tid,
                'target_tenant_id', p_tenant_id,
                'reason', 'prepaid_burndown_tenant_context_mismatch'
            )
        );
    END IF;

    SELECT a.prepaid_reset_cadence, t.timezone_iana
      INTO v_cadence, v_tz
      FROM graphlode.agreements a
      JOIN graphlode.tenants t
        ON t.tenant_id = a.tenant_id
     WHERE a.tenant_id = p_tenant_id
       AND a.agreement_id = p_agreement_id;

    IF NOT FOUND THEN
        RETURN 0.00;
    END IF;

    IF v_cadence = 'MONTHLY' AND p_ref_ts IS NOT NULL THEN
        v_local_month  := pg_catalog.date_trunc('month', p_ref_ts AT TIME ZONE v_tz);
        v_period_start := v_local_month AT TIME ZONE v_tz;
        v_period_end   := (v_local_month + INTERVAL '1 month') AT TIME ZONE v_tz;

        SELECT COALESCE(SUM(cl.debit_hours - cl.credit_hours), 0.00)::NUMERIC(14,2)
          INTO v_sum
          FROM graphlode.conservation_ledger cl
          JOIN graphlode.work_events we
            ON we.tenant_id = cl.tenant_id
           AND we.event_id = cl.event_id
         WHERE cl.tenant_id = p_tenant_id
           AND cl.agreement_id = p_agreement_id
           AND cl.bucket = 'PREPAID_BLOCK_BURNDOWN'
           AND (p_exclude_batch_id IS NULL OR cl.tx_batch_id <> p_exclude_batch_id)
           AND we.service_timestamp >= v_period_start
           AND (
               CASE
                   WHEN p_chronological_only THEN we.service_timestamp <= p_ref_ts
                   ELSE we.service_timestamp < v_period_end
               END
           );
    ELSE
        SELECT COALESCE(SUM(cl.debit_hours - cl.credit_hours), 0.00)::NUMERIC(14,2)
          INTO v_sum
          FROM graphlode.conservation_ledger cl
          JOIN graphlode.work_events we
            ON we.tenant_id = cl.tenant_id
           AND we.event_id = cl.event_id
         WHERE cl.tenant_id = p_tenant_id
           AND cl.agreement_id = p_agreement_id
           AND cl.bucket = 'PREPAID_BLOCK_BURNDOWN'
           AND (p_exclude_batch_id IS NULL OR cl.tx_batch_id <> p_exclude_batch_id)
           AND (NOT p_chronological_only OR p_ref_ts IS NULL OR we.service_timestamp <= p_ref_ts);
    END IF;

    RETURN COALESCE(v_sum, 0.00);
END;
$$;

REVOKE ALL ON FUNCTION graphlode.compute_prepaid_burndown(TEXT, UUID, TIMESTAMPTZ, UUID, BOOLEAN)
    FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.compute_prepaid_burndown(TEXT, UUID, TIMESTAMPTZ, UUID, BOOLEAN)
    TO graphlode_owner, graphlode_app;

-- 3. Trigger-maintained `agreements.current_terms_sha256` (O(1) GL002 verification)
CREATE OR REPLACE FUNCTION graphlode.trg_sync_agreement_current_hash_on_agreement()
RETURNS TRIGGER
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_sha CHAR(64);
BEGIN
    IF pg_catalog.pg_trigger_depth() > 1 THEN
        RETURN NULL;
    END IF;
    v_sha := graphlode.compute_agreement_terms_sha256(NEW.tenant_id, NEW.agreement_id);
    IF v_sha IS DISTINCT FROM NEW.current_terms_sha256 THEN
        UPDATE graphlode.agreements
           SET current_terms_sha256 = v_sha
         WHERE tenant_id = NEW.tenant_id
           AND agreement_id = NEW.agreement_id;
    END IF;
    RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION graphlode.trg_sync_agreement_current_hash_on_clause()
RETURNS TRIGGER
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_tid TEXT;
    v_ref TEXT;
    v_agr RECORD;
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.entity_type <> 'contract_clause' THEN
            RETURN NULL;
        END IF;
        v_tid := OLD.tenant_id;
        v_ref := NULLIF(OLD.canonical_payload->>'external_agreement_ref', '');
    ELSE
        IF NEW.entity_type <> 'contract_clause'
           AND (TG_OP <> 'UPDATE' OR OLD.entity_type <> 'contract_clause')
        THEN
            RETURN NULL;
        END IF;
        v_tid := NEW.tenant_id;
        v_ref := NULLIF(NEW.canonical_payload->>'external_agreement_ref', '');
    END IF;

    IF v_ref IS NOT NULL THEN
        FOR v_agr IN
            SELECT a.agreement_id
              FROM graphlode.agreements a
             WHERE a.tenant_id = v_tid
               AND a.external_agreement_ref = v_ref
        LOOP
            UPDATE graphlode.agreements
               SET current_terms_sha256 = graphlode.compute_agreement_terms_sha256(v_tid, v_agr.agreement_id)
             WHERE tenant_id = v_tid
               AND agreement_id = v_agr.agreement_id;
        END LOOP;
    END IF;

    IF TG_OP = 'UPDATE' AND OLD.entity_type = 'contract_clause' THEN
        IF NULLIF(OLD.canonical_payload->>'external_agreement_ref', '') IS DISTINCT FROM v_ref
           AND NULLIF(OLD.canonical_payload->>'external_agreement_ref', '') IS NOT NULL
        THEN
            FOR v_agr IN
                SELECT a.agreement_id
                  FROM graphlode.agreements a
                 WHERE a.tenant_id = v_tid
                   AND a.external_agreement_ref = OLD.canonical_payload->>'external_agreement_ref'
            LOOP
                UPDATE graphlode.agreements
                   SET current_terms_sha256 = graphlode.compute_agreement_terms_sha256(v_tid, v_agr.agreement_id)
                 WHERE tenant_id = v_tid
                   AND agreement_id = v_agr.agreement_id;
            END LOOP;
        END IF;
    END IF;

    RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION graphlode.trg_sync_agreement_current_hash_on_tenant()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_agr RECORD;
BEGIN
    IF OLD.currency_code IS NOT DISTINCT FROM NEW.currency_code THEN
        RETURN NULL;
    END IF;
    FOR v_agr IN
        SELECT a.agreement_id
          FROM graphlode.agreements a
         WHERE a.tenant_id = NEW.tenant_id
    LOOP
        UPDATE graphlode.agreements
           SET current_terms_sha256 = graphlode.compute_agreement_terms_sha256(
                   NEW.tenant_id,
                   v_agr.agreement_id
               )
         WHERE tenant_id = NEW.tenant_id
           AND agreement_id = v_agr.agreement_id;
    END LOOP;
    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS trg_20_sync_current_terms_sha256 ON graphlode.agreements;
CREATE TRIGGER trg_20_sync_current_terms_sha256
    AFTER INSERT OR UPDATE OF
        external_agreement_ref, archetype, valid_window, monthly_mrr, target_ehr_floor,
        prepaid_hours_cap, rate_card_matrix, rate_schedule, realization_routing,
        prepaid_reset_cadence, b1_value_covered_delivery, b1_covered_salaried_rate,
        supersedes_agreement_id
    ON graphlode.agreements
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_sync_agreement_current_hash_on_agreement();

DROP TRIGGER IF EXISTS trg_20_sync_clause_terms_sha256 ON graphlode.domain_entities;
CREATE TRIGGER trg_20_sync_clause_terms_sha256
    AFTER INSERT OR UPDATE OR DELETE ON graphlode.domain_entities
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_sync_agreement_current_hash_on_clause();

DROP TRIGGER IF EXISTS trg_20_sync_tenant_currency_terms_sha256 ON graphlode.tenants;
CREATE TRIGGER trg_20_sync_tenant_currency_terms_sha256
    AFTER UPDATE OF currency_code ON graphlode.tenants
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_sync_agreement_current_hash_on_tenant();

RESET ROLE;
