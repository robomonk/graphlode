-- 0013_tenant_sop_predicates.sql
-- Graphlode v0.2.0 — DEFECT-2026-016, DEFECT-2026-017 & Declarative SOP-SAVEPOINT Engine (GL010):
-- 1. Additive agreement columns: rate_schedule, realization_routing, prepaid_reset_cadence,
--    b1_value_covered_delivery (default FALSE), b1_covered_salaried_rate.
-- 2. Additive work_events columns (custom_fields, shift_start_ts, shift_end_ts) and
--    domain_entities.clause_role (COVERED_SCOPE | BILLABLE_VARIATION | PREPAID_POOL | GOODWILL_WAIVER | ANY).
-- 3. Update conservation_ledger CHECK constraint so COVERED_AYCE_DELIVERY & PREPAID_BLOCK_BURNDOWN
--    accept realization_class = 'INTERCEPTED_SALARIED_HOURS' strictly when b1_value_covered_delivery = TRUE.
-- 4. Create graphlode.tenant_sop_predicates under FORCE ROW LEVEL SECURITY with GL002-style
--    DRAFT -> SDM_SIGNED_OFF hash-bound lifecycle and closed deterministic PL/pgSQL JSONB AST
--    validator & interpreter (ZERO dynamic EXECUTE).
-- 5. Upgrade compute_agreement_terms_sha256, compute_expected_ledger_economic_value (temporal
--    rate_schedule + boundary shift splitting + overlapping signed agreement precedence + opt-in B1),
--    fn_verify_conservation_batch (GL004 active waiver precedence, GL005 engagement routing /
--    clause_role / chronological monthly prepaid pool exhaustion / opt-in B1 guard, GL006 period-scoped
--    cap, GL010 SOP-SAVEPOINT enforcement), verify_chain_integrity, probe_candidate_batches, and
--    deprovision_tenant_graph.

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions;
SET LOCAL ROLE graphlode_owner;

-- ============================================================================
-- 1. Additive Commercial, Shift, Custom-Field & Clause-Role Columns
-- ============================================================================

ALTER TABLE graphlode.agreements
    ADD COLUMN IF NOT EXISTS rate_schedule             JSONB   NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS realization_routing       JSONB   NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS prepaid_reset_cadence     TEXT    NOT NULL DEFAULT 'MONTHLY',
    ADD COLUMN IF NOT EXISTS b1_value_covered_delivery BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS b1_covered_salaried_rate  NUMERIC(12,2),
    ADD COLUMN IF NOT EXISTS supersedes_agreement_id   UUID;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
         WHERE conname = 'chk_agreements_supersedes_not_self'
           AND conrelid = 'graphlode.agreements'::regclass
    ) THEN
        ALTER TABLE graphlode.agreements
            ADD CONSTRAINT chk_agreements_supersedes_not_self
            CHECK (supersedes_agreement_id IS NULL OR supersedes_agreement_id <> agreement_id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
         WHERE conname = 'fk_agreements_supersedes_same_tenant'
           AND conrelid = 'graphlode.agreements'::regclass
    ) THEN
        ALTER TABLE graphlode.agreements
            ADD CONSTRAINT fk_agreements_supersedes_same_tenant
            FOREIGN KEY (tenant_id, supersedes_agreement_id)
            REFERENCES graphlode.agreements(tenant_id, agreement_id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
         WHERE conname = 'chk_agreements_rate_schedule_array'
           AND conrelid = 'graphlode.agreements'::regclass
    ) THEN
        ALTER TABLE graphlode.agreements
            ADD CONSTRAINT chk_agreements_rate_schedule_array
            CHECK (pg_catalog.jsonb_typeof(rate_schedule) = 'array');
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
         WHERE conname = 'chk_agreements_realization_routing_object'
           AND conrelid = 'graphlode.agreements'::regclass
    ) THEN
        ALTER TABLE graphlode.agreements
            ADD CONSTRAINT chk_agreements_realization_routing_object
            CHECK (pg_catalog.jsonb_typeof(realization_routing) = 'object');
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
         WHERE conname = 'chk_agreements_prepaid_reset_cadence'
           AND conrelid = 'graphlode.agreements'::regclass
    ) THEN
        ALTER TABLE graphlode.agreements
            ADD CONSTRAINT chk_agreements_prepaid_reset_cadence
            CHECK (prepaid_reset_cadence IN ('MONTHLY', 'AGREEMENT_TERM'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
         WHERE conname = 'chk_agreements_b1_covered_salaried_rate_pos'
           AND conrelid = 'graphlode.agreements'::regclass
    ) THEN
        ALTER TABLE graphlode.agreements
            ADD CONSTRAINT chk_agreements_b1_covered_salaried_rate_pos
            CHECK (b1_covered_salaried_rate IS NULL OR b1_covered_salaried_rate > 0);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_agreements_supersedes
    ON graphlode.agreements (tenant_id, supersedes_agreement_id)
    WHERE supersedes_agreement_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_domain_entities_active_waivers
    ON graphlode.domain_entities (tenant_id)
    WHERE entity_type IN ('waiver', 'chatter_promise')
      AND tx_superseded_at IS NULL;

ALTER TABLE graphlode.work_events
    ADD COLUMN IF NOT EXISTS custom_fields  JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS shift_start_ts TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS shift_end_ts   TIMESTAMPTZ;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
         WHERE conname = 'chk_work_events_custom_fields_object'
           AND conrelid = 'graphlode.work_events'::regclass
    ) THEN
        ALTER TABLE graphlode.work_events
            ADD CONSTRAINT chk_work_events_custom_fields_object
            CHECK (pg_catalog.jsonb_typeof(custom_fields) = 'object');
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
         WHERE conname = 'chk_work_events_shift_order'
           AND conrelid = 'graphlode.work_events'::regclass
    ) THEN
        ALTER TABLE graphlode.work_events
            ADD CONSTRAINT chk_work_events_shift_order
            CHECK (
                shift_start_ts IS NULL
                OR shift_end_ts IS NULL
                OR shift_end_ts > shift_start_ts
            );
    END IF;
END $$;

ALTER TABLE graphlode.domain_entities
    ADD COLUMN IF NOT EXISTS clause_role TEXT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
         WHERE conname = 'chk_domain_entities_clause_role'
           AND conrelid = 'graphlode.domain_entities'::regclass
    ) THEN
        ALTER TABLE graphlode.domain_entities
            ADD CONSTRAINT chk_domain_entities_clause_role
            CHECK (
                clause_role IS NULL
                OR clause_role IN (
                    'COVERED_SCOPE',
                    'BILLABLE_VARIATION',
                    'PREPAID_POOL',
                    'GOODWILL_WAIVER',
                    'ANY'
                )
            );
    END IF;
END $$;

-- Update conservation_ledger bucket/realization CHECK to allow opt-in INTERCEPTED_SALARIED_HOURS
-- on COVERED_AYCE_DELIVERY & PREPAID_BLOCK_BURNDOWN (enforced against b1_value_covered_delivery in GL005)
DO $$
DECLARE
    v_conname TEXT;
BEGIN
    FOR v_conname IN
        SELECT c.conname
          FROM pg_catalog.pg_constraint c
         WHERE c.conrelid = 'graphlode.conservation_ledger'::regclass
           AND c.contype = 'c'
           AND pg_catalog.pg_get_constraintdef(c.oid) LIKE '%realization_class%'
           AND pg_catalog.pg_get_constraintdef(c.oid) LIKE '%COVERED_AYCE_DELIVERY%'
    LOOP
        EXECUTE pg_catalog.format(
            'ALTER TABLE graphlode.conservation_ledger DROP CONSTRAINT %I',
            v_conname
        );
    END LOOP;

    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
         WHERE conname = 'chk_conservation_ledger_bucket_realization'
           AND conrelid = 'graphlode.conservation_ledger'::regclass
    ) THEN
        ALTER TABLE graphlode.conservation_ledger
            ADD CONSTRAINT chk_conservation_ledger_bucket_realization
            CHECK (
                (bucket = 'QBR_GOODWILL_LEDGER' AND realization_class = 'QBR_GOODWILL_MEMO')
                OR (
                    bucket = 'VARIATION_DRAFT_OR_APPROVED'
                    AND realization_class IN ('HARD_EXTERNAL_CASH', 'INTERCEPTED_SALARIED_HOURS')
                )
                OR (bucket = 'ENGINEER_CAPACITY_SOURCE' AND realization_class IS NULL)
                OR (
                    bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                    AND (realization_class IS NULL OR realization_class = 'INTERCEPTED_SALARIED_HOURS')
                )
            );
    END IF;
END $$;

-- ============================================================================
-- 2. Declarative SOP-SAVEPOINT Table (`graphlode.tenant_sop_predicates`) & FORCE RLS
-- ============================================================================

CREATE TABLE IF NOT EXISTS graphlode.tenant_sop_predicates (
    predicate_id       UUID PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    tenant_id          TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    agreement_id       UUID NULL,
    sop_rule_code      TEXT NOT NULL CHECK (sop_rule_code ~ '^[A-Za-z0-9_.:-]{3,96}$'),
    status             TEXT NOT NULL DEFAULT 'DRAFT'
                       CHECK (status IN ('DRAFT', 'SDM_SIGNED_OFF', 'REVOKED')),
    source_doc_sha256  CHAR(64) NOT NULL CHECK (source_doc_sha256 ~ '^[0-9a-f]{64}$'),
    signed_doc_sha256  CHAR(64) NULL CHECK (signed_doc_sha256 IS NULL OR signed_doc_sha256 ~ '^[0-9a-f]{64}$'),
    signed_off_by      TEXT NULL,
    signed_off_at      TIMESTAMPTZ NULL,
    applies_to_buckets TEXT[] NOT NULL CHECK (
                           pg_catalog.cardinality(applies_to_buckets) >= 1
                           AND applies_to_buckets <@ ARRAY[
                               'COVERED_AYCE_DELIVERY',
                               'PREPAID_BLOCK_BURNDOWN',
                               'VARIATION_DRAFT_OR_APPROVED',
                               'QBR_GOODWILL_LEDGER'
                           ]::TEXT[]
                       ),
    condition_ast      JSONB NOT NULL,
    effect             TEXT NOT NULL CHECK (
                           effect IN (
                               'FORBID_BUCKET',
                               'REQUIRE_BUCKET',
                               'REQUIRE_WAIVER_ENTITY',
                               'REQUIRE_REALIZATION_CLASS',
                               'CAP_DEBIT_HOURS'
                           )
                       ),
    effect_params      JSONB NOT NULL DEFAULT '{}'::jsonb
                       CHECK (pg_catalog.jsonb_typeof(effect_params) = 'object'),
    remediation_hint   TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(remediation_hint)) > 0),
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, sop_rule_code),
    FOREIGN KEY (tenant_id, agreement_id)
        REFERENCES graphlode.agreements(tenant_id, agreement_id)
);

CREATE INDEX IF NOT EXISTS idx_sop_predicates_active_tenant
    ON graphlode.tenant_sop_predicates (tenant_id, agreement_id, sop_rule_code)
    WHERE status = 'SDM_SIGNED_OFF';

ALTER TABLE graphlode.tenant_sop_predicates ENABLE ROW LEVEL SECURITY;
ALTER TABLE graphlode.tenant_sop_predicates FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS tenant_sop_predicates_tenant_sel ON graphlode.tenant_sop_predicates;
CREATE POLICY tenant_sop_predicates_tenant_sel ON graphlode.tenant_sop_predicates
    FOR SELECT
    USING (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''));

DROP POLICY IF EXISTS tenant_sop_predicates_tenant_ins ON graphlode.tenant_sop_predicates;
CREATE POLICY tenant_sop_predicates_tenant_ins ON graphlode.tenant_sop_predicates
    FOR INSERT
    WITH CHECK (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''));

DROP POLICY IF EXISTS tenant_sop_predicates_tenant_upd ON graphlode.tenant_sop_predicates;
CREATE POLICY tenant_sop_predicates_tenant_upd ON graphlode.tenant_sop_predicates
    FOR UPDATE
    USING (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''))
    WITH CHECK (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''));

DROP POLICY IF EXISTS tenant_sop_predicates_owner_del ON graphlode.tenant_sop_predicates;
CREATE POLICY tenant_sop_predicates_owner_del ON graphlode.tenant_sop_predicates
    FOR DELETE
    USING (
        CURRENT_USER = 'graphlode_owner'
        AND tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
    );

DROP TRIGGER IF EXISTS trg_00_tenant_context ON graphlode.tenant_sop_predicates;
CREATE TRIGGER trg_00_tenant_context
    BEFORE INSERT OR UPDATE ON graphlode.tenant_sop_predicates
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_enforce_tenant_context();

REVOKE ALL ON graphlode.tenant_sop_predicates FROM PUBLIC, graphlode_app, graphlode_control;
GRANT SELECT, INSERT, UPDATE ON graphlode.tenant_sop_predicates TO graphlode_app;

-- ============================================================================
-- 3. Closed Deterministic JSONB `condition_ast` Validator & Interpreter (ZERO EXECUTE)
-- ============================================================================

CREATE OR REPLACE FUNCTION graphlode.validate_sop_condition_ast(
    p_ast   JSONB,
    p_depth INTEGER DEFAULT 0
) RETURNS INTEGER
LANGUAGE plpgsql
STABLE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_op       TEXT;
    v_source   TEXT;
    v_key      TEXT;
    v_elem     JSONB;
    v_args     JSONB;
    v_val      JSONB;
    v_cnt      INTEGER := 1;
    v_sub      INTEGER;
    v_hrs_txt  TEXT;
    v_dir_txt  TEXT;
    v_tag_txt  TEXT;
    v_tid      TEXT := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
BEGIN
    IF p_depth > 16 THEN
        PERFORM graphlode.raise_gl_error(
            'GL010',
            'SopPolicyViolationError',
            v_tid,
            NULL,
            pg_catalog.jsonb_build_object(
                'error_code', 'GL010',
                'reason', 'condition_ast_depth_exceeded',
                'max_depth', 16,
                'remediation_hint', 'Flatten nested condition_ast boolean expressions to depth <= 16.'
            )
        );
    END IF;

    IF p_ast IS NULL OR pg_catalog.jsonb_typeof(p_ast) <> 'object' THEN
        PERFORM graphlode.raise_gl_error(
            'GL010',
            'SopPolicyViolationError',
            v_tid,
            NULL,
            pg_catalog.jsonb_build_object(
                'error_code', 'GL010',
                'reason', 'invalid_condition_ast',
                'remediation_hint', 'condition_ast must be a JSON object with a supported op field.'
            )
        );
    END IF;

    v_op := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'op', '')), '');
    IF v_op IS NULL THEN
        PERFORM graphlode.raise_gl_error(
            'GL010',
            'SopPolicyViolationError',
            v_tid,
            NULL,
            pg_catalog.jsonb_build_object(
                'error_code', 'GL010',
                'reason', 'invalid_condition_ast',
                'remediation_hint', 'Missing required op field in condition_ast node.'
            )
        );
    END IF;

    -- Boolean composition
    IF v_op IN ('and', 'or') THEN
        v_args := p_ast->'args';
        IF v_args IS NULL
           OR pg_catalog.jsonb_typeof(v_args) <> 'array'
           OR pg_catalog.jsonb_array_length(v_args) < 1
           OR pg_catalog.jsonb_array_length(v_args) > 64
        THEN
            PERFORM graphlode.raise_gl_error(
                'GL010',
                'SopPolicyViolationError',
                v_tid,
                NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'op', v_op,
                    'reason', 'invalid_condition_ast',
                    'remediation_hint', 'Boolean and/or nodes require args array with 1..64 child nodes.'
                )
            );
        END IF;

        FOR v_elem IN SELECT value FROM pg_catalog.jsonb_array_elements(v_args)
        LOOP
            v_sub := graphlode.validate_sop_condition_ast(v_elem, p_depth + 1);
            v_cnt := v_cnt + v_sub;
            IF v_cnt > 128 THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010',
                    'SopPolicyViolationError',
                    v_tid,
                    NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'reason', 'condition_ast_too_large',
                        'max_nodes', 128,
                        'remediation_hint', 'Reduce condition_ast size to <= 128 total AST nodes.'
                    )
                );
            END IF;
        END LOOP;
        RETURN v_cnt;

    ELSIF v_op = 'not' THEN
        IF pg_catalog.jsonb_exists(p_ast, 'arg') THEN
            v_sub := graphlode.validate_sop_condition_ast(p_ast->'arg', p_depth + 1);
        ELSIF pg_catalog.jsonb_exists(p_ast, 'args')
          AND pg_catalog.jsonb_typeof(p_ast->'args') = 'array'
          AND pg_catalog.jsonb_array_length(p_ast->'args') = 1
        THEN
            v_sub := graphlode.validate_sop_condition_ast(p_ast->'args'->0, p_depth + 1);
        ELSE
            PERFORM graphlode.raise_gl_error(
                'GL010',
                'SopPolicyViolationError',
                v_tid,
                NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'op', 'not',
                    'reason', 'invalid_condition_ast',
                    'remediation_hint', 'Boolean not node requires arg object or single-element args array.'
                )
            );
        END IF;
        v_cnt := v_cnt + v_sub;
        IF v_cnt > 128 THEN
            PERFORM graphlode.raise_gl_error(
                'GL010',
                'SopPolicyViolationError',
                v_tid,
                NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'reason', 'condition_ast_too_large',
                    'max_nodes', 128,
                    'remediation_hint', 'Reduce condition_ast size to <= 128 total AST nodes.'
                )
            );
        END IF;
        RETURN v_cnt;

    ELSIF v_op IN (
        'field_eq',
        'field_ne',
        'field_in',
        'num_gt',
        'num_gte',
        'num_lt',
        'num_lte',
        'field_missing_or_empty',
        'field_truthy'
    ) THEN
        v_key := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'key', '')), '');
        IF v_key IS NULL OR v_key !~ '^[A-Za-z0-9_.-]{1,64}$' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010',
                'SopPolicyViolationError',
                v_tid,
                NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'op', v_op,
                    'key', v_key,
                    'reason', 'invalid_condition_ast',
                    'remediation_hint', 'Leaf field predicate requires key matching ^[A-Za-z0-9_.-]{1,64}$.'
                )
            );
        END IF;

        v_source := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'source', '')), '');
        IF v_source IS NOT NULL THEN
            IF v_source NOT IN (
                'custom_fields',
                'work_event',
                'work_events',
                'agreement',
                'agreements',
                'engineer',
                'engineers',
                'ledger',
                'entry'
            ) THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010',
                    'SopPolicyViolationError',
                    v_tid,
                    NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'op', v_op,
                        'source', v_source,
                        'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Unsupported condition_ast source; allowed: custom_fields, work_event, agreement, engineer, ledger.'
                    )
                );
            END IF;

            IF v_source IN ('work_event', 'work_events')
               AND v_key NOT IN (
                   'priority_level',
                   'urgency_tier',
                   'escalation_tier',
                   'urgency_protocol',
                   'external_source_model',
                   'net_hours',
                   'debit_hours',
                   'service_timestamp',
                   'rate_tier',
                   'ci_asset_refs'
               )
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010',
                    'SopPolicyViolationError',
                    v_tid,
                    NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'op', v_op,
                        'source', v_source,
                        'key', v_key,
                        'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Unsupported work_event key in condition_ast.'
                    )
                );
            ELSIF v_source IN ('agreement', 'agreements')
              AND v_key NOT IN (
                  'commercial_archetype',
                  'archetype',
                  'external_agreement_ref',
                  'prepaid_hours_cap',
                  'prepaid_reset_cadence',
                  'ruleset_status'
              )
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010',
                    'SopPolicyViolationError',
                    v_tid,
                    NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'op', v_op,
                        'source', v_source,
                        'key', v_key,
                        'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Unsupported agreement key in condition_ast.'
                    )
                );
            ELSIF v_source IN ('engineer', 'engineers')
              AND v_key NOT IN ('engineer_id', 'skill_tags', 'held_clearances', 'loaded_hourly_cost')
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010',
                    'SopPolicyViolationError',
                    v_tid,
                    NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'op', v_op,
                        'source', v_source,
                        'key', v_key,
                        'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Unsupported engineer key in condition_ast.'
                    )
                );
            ELSIF v_source IN ('ledger', 'entry')
              AND v_key NOT IN ('bucket', 'realization_class', 'debit_hours')
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010',
                    'SopPolicyViolationError',
                    v_tid,
                    NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'op', v_op,
                        'source', v_source,
                        'key', v_key,
                        'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Unsupported ledger key in condition_ast.'
                    )
                );
            END IF;
        END IF;

        IF v_op IN ('field_eq', 'field_ne') THEN
            IF NOT pg_catalog.jsonb_exists(p_ast, 'value')
               OR pg_catalog.jsonb_typeof(p_ast->'value') IN ('object', 'array')
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010',
                    'SopPolicyViolationError',
                    v_tid,
                    NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'op', v_op,
                        'reason', 'invalid_condition_ast',
                        'remediation_hint', 'field_eq/field_ne requires scalar or null value.'
                    )
                );
            END IF;
        ELSIF v_op = 'field_in' THEN
            v_val := CASE
                WHEN pg_catalog.jsonb_exists(p_ast, 'values') THEN p_ast->'values'
                ELSE p_ast->'value'
            END;
            IF v_val IS NULL
               OR pg_catalog.jsonb_typeof(v_val) <> 'array'
               OR pg_catalog.jsonb_array_length(v_val) < 1
               OR pg_catalog.jsonb_array_length(v_val) > 64
               OR EXISTS (
                   SELECT 1
                     FROM pg_catalog.jsonb_array_elements(v_val) AS iv
                    WHERE pg_catalog.jsonb_typeof(iv) IN ('object', 'array')
               )
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010',
                    'SopPolicyViolationError',
                    v_tid,
                    NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'op', 'field_in',
                        'reason', 'invalid_condition_ast',
                        'remediation_hint', 'field_in requires scalar values array of 1..64 elements.'
                    )
                );
            END IF;
        ELSIF v_op IN ('num_gt', 'num_gte', 'num_lt', 'num_lte') THEN
            IF NOT pg_catalog.jsonb_exists(p_ast, 'value')
               OR pg_catalog.jsonb_typeof(p_ast->'value') IN ('boolean', 'object', 'array', 'null')
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010',
                    'SopPolicyViolationError',
                    v_tid,
                    NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'op', v_op,
                        'value', p_ast->'value',
                        'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Numeric comparison requires finite numeric threshold value.'
                    )
                );
            END IF;
            v_hrs_txt := pg_catalog.btrim(COALESCE(p_ast->>'value', ''));
            IF v_hrs_txt !~ '^-?[0-9]{1,18}(\.[0-9]{1,6})?$' THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010',
                    'SopPolicyViolationError',
                    v_tid,
                    NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'op', v_op,
                        'value', p_ast->'value',
                        'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Numeric comparison requires finite numeric threshold value.'
                    )
                );
            END IF;
        END IF;

        RETURN 1;

    ELSIF v_op = 'engineer_has_tag' THEN
        v_tag_txt := pg_catalog.btrim(
            COALESCE(
                CASE WHEN pg_catalog.jsonb_exists(p_ast, 'tag') AND p_ast->'tag' <> 'null'::jsonb
                    THEN p_ast->>'tag'
                    ELSE p_ast->>'value'
                END,
                ''
            )
        );
        IF v_tag_txt !~ '^[A-Za-z0-9_.:-]{1,64}$' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010',
                'SopPolicyViolationError',
                v_tid,
                NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'op', 'engineer_has_tag',
                    'reason', 'invalid_condition_ast',
                    'remediation_hint', 'engineer_has_tag requires tag matching ^[A-Za-z0-9_.:-]{1,64}$.'
                )
            );
        END IF;
        RETURN 1;

    ELSIF v_op = 'within_maintenance_window_hours' THEN
        v_val := CASE
            WHEN pg_catalog.jsonb_exists(p_ast, 'hours') AND p_ast->'hours' <> 'null'::jsonb
                THEN p_ast->'hours'
            WHEN pg_catalog.jsonb_exists(p_ast, 'window_hours') AND p_ast->'window_hours' <> 'null'::jsonb
                THEN p_ast->'window_hours'
            ELSE p_ast->'value'
        END;
        IF v_val IS NULL OR pg_catalog.jsonb_typeof(v_val) IN ('boolean', 'object', 'array', 'null') THEN
            PERFORM graphlode.raise_gl_error(
                'GL010',
                'SopPolicyViolationError',
                v_tid,
                NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'op', 'within_maintenance_window_hours',
                    'reason', 'invalid_condition_ast',
                    'remediation_hint', 'within_maintenance_window_hours requires positive numeric hours.'
                )
            );
        END IF;
        v_hrs_txt := pg_catalog.btrim(COALESCE(v_val #>> '{}', ''));
        IF v_hrs_txt !~ '^[0-9]{1,6}(\.[0-9]{1,4})?$' OR v_hrs_txt::NUMERIC <= 0 THEN
            PERFORM graphlode.raise_gl_error(
                'GL010',
                'SopPolicyViolationError',
                v_tid,
                NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'op', 'within_maintenance_window_hours',
                    'reason', 'invalid_condition_ast',
                    'remediation_hint', 'within_maintenance_window_hours requires positive numeric hours.'
                )
            );
        END IF;
        IF pg_catalog.jsonb_exists(p_ast, 'key') AND p_ast->'key' <> 'null'::jsonb THEN
            v_key := pg_catalog.btrim(COALESCE(p_ast->>'key', ''));
            IF v_key <> '' AND v_key !~ '^[A-Za-z0-9_.-]{1,64}$' THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010',
                    'SopPolicyViolationError',
                    v_tid,
                    NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'op', 'within_maintenance_window_hours',
                        'key', v_key,
                        'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Optional key must match ^[A-Za-z0-9_.-]{1,64}$.'
                    )
                );
            END IF;
        END IF;
        IF pg_catalog.jsonb_exists(p_ast, 'direction') AND p_ast->'direction' <> 'null'::jsonb THEN
            v_dir_txt := pg_catalog.btrim(COALESCE(p_ast->>'direction', ''));
            IF v_dir_txt NOT IN ('after', 'around') THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010',
                    'SopPolicyViolationError',
                    v_tid,
                    NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'op', 'within_maintenance_window_hours',
                        'direction', v_dir_txt,
                        'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Optional direction must be after or around.'
                    )
                );
            END IF;
        END IF;
        RETURN 1;

    ELSE
        PERFORM graphlode.raise_gl_error(
            'GL010',
            'SopPolicyViolationError',
            v_tid,
            NULL,
            pg_catalog.jsonb_build_object(
                'error_code', 'GL010',
                'op', v_op,
                'reason', 'unknown_condition_ast_operator',
                'remediation_hint', 'Unsupported condition_ast operator; use closed allowlist only.'
            )
        );
    END IF;

    RETURN 0;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.validate_sop_condition_ast(JSONB, INTEGER) FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.validate_sop_condition_ast(JSONB, INTEGER)
    TO graphlode_owner, graphlode_app;

-- Helper: resolve typed JSONB value for a closed AST leaf source + key (ZERO dynamic SQL)
CREATE OR REPLACE FUNCTION graphlode.resolve_sop_ast_field(
    p_source        TEXT,
    p_key           TEXT,
    p_custom_fields JSONB,
    p_we_ctx        JSONB,
    p_agr_ctx       JSONB,
    p_eng_ctx       JSONB,
    p_leg_ctx       JSONB
) RETURNS JSONB
LANGUAGE plpgsql
IMMUTABLE
SET search_path = pg_catalog
AS $$
DECLARE
    v_src TEXT := NULLIF(pg_catalog.btrim(COALESCE(p_source, '')), '');
    v_k   TEXT := pg_catalog.btrim(COALESCE(p_key, ''));
BEGIN
    IF v_src IS NULL THEN
        IF pg_catalog.left(v_k, 14) = 'custom_fields.' THEN
            v_src := 'custom_fields';
            v_k   := pg_catalog.substr(v_k, 15);
        ELSIF v_k IN (
            'priority_level',
            'urgency_tier',
            'escalation_tier',
            'urgency_protocol',
            'external_source_model',
            'net_hours',
            'service_timestamp',
            'rate_tier',
            'ci_asset_refs'
        ) THEN
            -- Check custom_fields override first for urgency_tier, else work_event column
            IF v_k = 'urgency_tier'
               AND pg_catalog.jsonb_typeof(p_custom_fields) = 'object'
               AND pg_catalog.jsonb_exists(p_custom_fields, 'urgency_tier')
            THEN
                RETURN p_custom_fields->'urgency_tier';
            END IF;
            RETURN p_we_ctx->v_k;
        ELSIF v_k IN (
            'commercial_archetype',
            'archetype',
            'external_agreement_ref',
            'prepaid_hours_cap',
            'prepaid_reset_cadence',
            'ruleset_status'
        ) THEN
            RETURN p_agr_ctx->v_k;
        ELSIF v_k IN ('bucket', 'realization_class', 'debit_hours') THEN
            RETURN p_leg_ctx->v_k;
        ELSE
            v_src := 'custom_fields';
        END IF;
    END IF;

    IF v_src = 'custom_fields' THEN
        IF pg_catalog.jsonb_typeof(p_custom_fields) = 'object'
           AND pg_catalog.jsonb_exists(p_custom_fields, v_k)
        THEN
            RETURN p_custom_fields->v_k;
        END IF;
        RETURN NULL;
    ELSIF v_src IN ('work_event', 'work_events') THEN
        IF v_k = 'urgency_tier'
           AND pg_catalog.jsonb_typeof(p_custom_fields) = 'object'
           AND pg_catalog.jsonb_exists(p_custom_fields, 'urgency_tier')
        THEN
            RETURN p_custom_fields->'urgency_tier';
        END IF;
        RETURN p_we_ctx->v_k;
    ELSIF v_src IN ('agreement', 'agreements') THEN
        RETURN p_agr_ctx->v_k;
    ELSIF v_src IN ('engineer', 'engineers') THEN
        RETURN p_eng_ctx->v_k;
    ELSIF v_src IN ('ledger', 'entry') THEN
        RETURN p_leg_ctx->v_k;
    END IF;

    RETURN NULL;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.resolve_sop_ast_field(TEXT, TEXT, JSONB, JSONB, JSONB, JSONB, JSONB)
    FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.resolve_sop_ast_field(TEXT, TEXT, JSONB, JSONB, JSONB, JSONB, JSONB)
    TO graphlode_owner, graphlode_app;

-- Helper: JSONB scalar equality normalizing numbers/strings/bools cleanly
CREATE OR REPLACE FUNCTION graphlode.sop_jsonb_scalar_eq(
    p_left  JSONB,
    p_right JSONB
) RETURNS BOOLEAN
LANGUAGE plpgsql
IMMUTABLE
SET search_path = pg_catalog
AS $$
DECLARE
    v_lt TEXT;
    v_rt TEXT;
    v_ls TEXT;
    v_rs TEXT;
BEGIN
    IF p_left IS NULL OR p_left = 'null'::jsonb THEN
        RETURN (p_right IS NULL OR p_right = 'null'::jsonb);
    END IF;
    IF p_right IS NULL OR p_right = 'null'::jsonb THEN
        RETURN false;
    END IF;

    IF p_left = p_right THEN
        RETURN true;
    END IF;

    v_lt := pg_catalog.jsonb_typeof(p_left);
    v_rt := pg_catalog.jsonb_typeof(p_right);
    v_ls := pg_catalog.btrim(p_left #>> '{}');
    v_rs := pg_catalog.btrim(p_right #>> '{}');

    -- Numeric comparison when both represent finite numbers
    IF v_lt IN ('number', 'string') AND v_rt IN ('number', 'string')
       AND v_ls ~ '^-?[0-9]{1,18}(\.[0-9]{1,6})?$'
       AND v_rs ~ '^-?[0-9]{1,18}(\.[0-9]{1,6})?$'
    THEN
        RETURN v_ls::NUMERIC = v_rs::NUMERIC;
    END IF;

    IF v_lt = 'boolean' AND v_rt = 'string' THEN
        RETURN pg_catalog.lower(v_ls) = pg_catalog.lower(v_rs);
    END IF;
    IF v_lt = 'string' AND v_rt = 'boolean' THEN
        RETURN pg_catalog.lower(v_ls) = pg_catalog.lower(v_rs);
    END IF;

    RETURN false;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.sop_jsonb_scalar_eq(JSONB, JSONB) FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.sop_jsonb_scalar_eq(JSONB, JSONB)
    TO graphlode_owner, graphlode_app;

-- Closed deterministic PL/pgSQL JSONB condition_ast evaluator (ZERO EXECUTE)
CREATE OR REPLACE FUNCTION graphlode.eval_sop_condition_ast(
    p_ast           JSONB,
    p_custom_fields JSONB,
    p_we_ctx        JSONB,
    p_agr_ctx       JSONB,
    p_eng_ctx       JSONB,
    p_leg_ctx       JSONB,
    p_skill_tags    TEXT[],
    p_service_ts    TIMESTAMPTZ,
    p_depth         INTEGER DEFAULT 0
) RETURNS BOOLEAN
LANGUAGE plpgsql
STABLE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_op       TEXT;
    v_elem     JSONB;
    v_fval     JSONB;
    v_target   JSONB;
    v_arr      JSONB;
    v_fstr     TEXT;
    v_tstr     TEXT;
    v_fnum     NUMERIC;
    v_tnum     NUMERIC;
    v_tag      TEXT;
    v_mkey     TEXT;
    v_mts_txt  TEXT;
    v_mts      TIMESTAMPTZ;
    v_start_ts TIMESTAMPTZ;
    v_mhrs     NUMERIC;
    v_dir      TEXT;
    v_tid      TEXT := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
BEGIN
    IF p_depth > 16 OR p_ast IS NULL OR pg_catalog.jsonb_typeof(p_ast) <> 'object' THEN
        PERFORM graphlode.raise_gl_error(
            'GL010',
            'SopPolicyViolationError',
            v_tid,
            NULL,
            pg_catalog.jsonb_build_object(
                'error_code', 'GL010',
                'reason', 'invalid_condition_ast',
                'remediation_hint', 'SOP predicate condition_ast is invalid or exceeds depth limit.'
            )
        );
    END IF;

    v_op := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'op', '')), '');

    IF v_op = 'and' THEN
        IF pg_catalog.jsonb_typeof(p_ast->'args') <> 'array'
           OR pg_catalog.jsonb_array_length(p_ast->'args') < 1
        THEN
            RETURN false;
        END IF;
        FOR v_elem IN SELECT value FROM pg_catalog.jsonb_array_elements(p_ast->'args')
        LOOP
            IF NOT graphlode.eval_sop_condition_ast(
                v_elem, p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx,
                p_leg_ctx, p_skill_tags, p_service_ts, p_depth + 1
            ) THEN
                RETURN false;
            END IF;
        END LOOP;
        RETURN true;

    ELSIF v_op = 'or' THEN
        IF pg_catalog.jsonb_typeof(p_ast->'args') <> 'array'
           OR pg_catalog.jsonb_array_length(p_ast->'args') < 1
        THEN
            RETURN false;
        END IF;
        FOR v_elem IN SELECT value FROM pg_catalog.jsonb_array_elements(p_ast->'args')
        LOOP
            IF graphlode.eval_sop_condition_ast(
                v_elem, p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx,
                p_leg_ctx, p_skill_tags, p_service_ts, p_depth + 1
            ) THEN
                RETURN true;
            END IF;
        END LOOP;
        RETURN false;

    ELSIF v_op = 'not' THEN
        v_elem := CASE
            WHEN pg_catalog.jsonb_exists(p_ast, 'arg') THEN p_ast->'arg'
            WHEN pg_catalog.jsonb_typeof(p_ast->'args') = 'array'
             AND pg_catalog.jsonb_array_length(p_ast->'args') = 1 THEN p_ast->'args'->0
            ELSE NULL
        END;
        RETURN NOT graphlode.eval_sop_condition_ast(
            v_elem, p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx,
            p_leg_ctx, p_skill_tags, p_service_ts, p_depth + 1
        );

    ELSIF v_op = 'field_eq' THEN
        v_fval := graphlode.resolve_sop_ast_field(
            p_ast->>'source', p_ast->>'key', p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx
        );
        RETURN graphlode.sop_jsonb_scalar_eq(v_fval, p_ast->'value');

    ELSIF v_op = 'field_ne' THEN
        v_fval := graphlode.resolve_sop_ast_field(
            p_ast->>'source', p_ast->>'key', p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx
        );
        RETURN NOT graphlode.sop_jsonb_scalar_eq(v_fval, p_ast->'value');

    ELSIF v_op = 'field_in' THEN
        v_fval := graphlode.resolve_sop_ast_field(
            p_ast->>'source', p_ast->>'key', p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx
        );
        v_arr := COALESCE(p_ast->'values', p_ast->'value');
        IF v_arr IS NULL OR pg_catalog.jsonb_typeof(v_arr) <> 'array' THEN
            RETURN false;
        END IF;
        FOR v_target IN SELECT value FROM pg_catalog.jsonb_array_elements(v_arr)
        LOOP
            IF graphlode.sop_jsonb_scalar_eq(v_fval, v_target) THEN
                RETURN true;
            END IF;
        END LOOP;
        RETURN false;

    ELSIF v_op IN ('num_gt', 'num_gte', 'num_lt', 'num_lte') THEN
        v_fval := graphlode.resolve_sop_ast_field(
            p_ast->>'source', p_ast->>'key', p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx
        );
        IF v_fval IS NULL OR v_fval = 'null'::jsonb THEN
            RETURN false;
        END IF;
        IF pg_catalog.jsonb_typeof(v_fval) NOT IN ('number', 'string') THEN
            RETURN false;
        END IF;
        v_fstr := pg_catalog.btrim(v_fval #>> '{}');
        v_tstr := pg_catalog.btrim(COALESCE(p_ast->>'value', ''));
        IF v_fstr !~ '^-?[0-9]{1,18}(\.[0-9]{1,6})?$' OR v_tstr !~ '^-?[0-9]{1,18}(\.[0-9]{1,6})?$' THEN
            RETURN false;
        END IF;
        v_fnum := v_fstr::NUMERIC;
        v_tnum := v_tstr::NUMERIC;
        IF v_op = 'num_gt' THEN
            RETURN v_fnum > v_tnum;
        ELSIF v_op = 'num_gte' THEN
            RETURN v_fnum >= v_tnum;
        ELSIF v_op = 'num_lt' THEN
            RETURN v_fnum < v_tnum;
        ELSE
            RETURN v_fnum <= v_tnum;
        END IF;

    ELSIF v_op = 'field_missing_or_empty' THEN
        v_fval := graphlode.resolve_sop_ast_field(
            p_ast->>'source', p_ast->>'key', p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx
        );
        IF v_fval IS NULL OR v_fval = 'null'::jsonb THEN
            RETURN true;
        END IF;
        IF pg_catalog.jsonb_typeof(v_fval) = 'string' THEN
            RETURN pg_catalog.length(pg_catalog.btrim(v_fval #>> '{}')) = 0;
        ELSIF pg_catalog.jsonb_typeof(v_fval) = 'array' THEN
            RETURN pg_catalog.jsonb_array_length(v_fval) = 0;
        ELSIF pg_catalog.jsonb_typeof(v_fval) = 'object' THEN
            RETURN v_fval = '{}'::jsonb;
        END IF;
        RETURN false;

    ELSIF v_op = 'field_truthy' THEN
        v_fval := graphlode.resolve_sop_ast_field(
            p_ast->>'source', p_ast->>'key', p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx
        );
        IF v_fval IS NULL OR v_fval = 'null'::jsonb THEN
            RETURN false;
        END IF;
        IF pg_catalog.jsonb_typeof(v_fval) = 'boolean' THEN
            RETURN (v_fval = 'true'::jsonb);
        ELSIF pg_catalog.jsonb_typeof(v_fval) = 'number' THEN
            v_fstr := pg_catalog.btrim(v_fval #>> '{}');
            IF v_fstr ~ '^-?[0-9]{1,18}(\.[0-9]{1,6})?$' THEN
                RETURN v_fstr::NUMERIC <> 0;
            END IF;
            RETURN false;
        ELSIF pg_catalog.jsonb_typeof(v_fval) = 'string' THEN
            v_fstr := pg_catalog.lower(pg_catalog.btrim(v_fval #>> '{}'));
            RETURN v_fstr IN ('true', '1', 'yes', 'y', 'on');
        END IF;
        RETURN false;

    ELSIF v_op = 'engineer_has_tag' THEN
        v_tag := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'tag', p_ast->>'value', '')), '');
        IF v_tag IS NULL THEN
            RETURN false;
        END IF;
        RETURN v_tag = ANY(COALESCE(p_skill_tags, '{}'::TEXT[]));

    ELSIF v_op = 'within_maintenance_window_hours' THEN
        v_tstr := pg_catalog.btrim(
            COALESCE(p_ast->>'hours', p_ast->>'window_hours', p_ast->>'value', '')
        );
        IF v_tstr !~ '^[0-9]{1,6}(\.[0-9]{1,4})?$' THEN
            RETURN false;
        END IF;
        v_mhrs := v_tstr::NUMERIC;
        IF v_mhrs <= 0 OR p_service_ts IS NULL OR pg_catalog.jsonb_typeof(p_custom_fields) <> 'object' THEN
            RETURN false;
        END IF;
        v_mkey := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'key', '')), '');
        IF v_mkey IS NOT NULL THEN
            v_mts_txt := NULLIF(pg_catalog.btrim(COALESCE(p_custom_fields->>v_mkey, '')), '');
        ELSE
            IF NULLIF(pg_catalog.btrim(COALESCE(p_custom_fields->>'maintenance_window_ts', '')), '') IS NOT NULL THEN
                v_mkey := 'maintenance_window_ts';
            ELSIF NULLIF(pg_catalog.btrim(COALESCE(p_custom_fields->>'maintenance_window_end_ts', '')), '') IS NOT NULL THEN
                v_mkey := 'maintenance_window_end_ts';
            ELSIF NULLIF(pg_catalog.btrim(COALESCE(p_custom_fields->>'maintenance_window_start_ts', '')), '') IS NOT NULL THEN
                v_mkey := 'maintenance_window_start_ts';
            END IF;
            v_mts_txt := CASE
                WHEN v_mkey IS NOT NULL THEN NULLIF(pg_catalog.btrim(COALESCE(p_custom_fields->>v_mkey, '')), '')
                ELSE NULL
            END;
        END IF;
        IF v_mts_txt IS NULL THEN
            RETURN false;
        END IF;
        BEGIN
            v_mts := v_mts_txt::TIMESTAMPTZ;
        EXCEPTION WHEN OTHERS THEN
            RETURN false;
        END;
        IF NOT pg_catalog.isfinite(v_mts) OR NOT pg_catalog.isfinite(p_service_ts) THEN
            RETURN false;
        END IF;

        v_dir := COALESCE(NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'direction', '')), ''), 'after');
        IF v_dir = 'around' THEN
            BEGIN
                RETURN pg_catalog.abs(extract(epoch FROM (p_service_ts - v_mts))) <= (v_mhrs * 3600.0);
            EXCEPTION WHEN OTHERS THEN
                RETURN false;
            END;
        END IF;

        -- Default 'after': [maint_start, maint_ts + v_mhrs hours] (strictly finite bounds)
        v_start_ts := v_mts;
        IF v_mkey = 'maintenance_window_end_ts'
           AND NULLIF(pg_catalog.btrim(COALESCE(p_custom_fields->>'maintenance_window_start_ts', '')), '') IS NOT NULL
        THEN
            BEGIN
                v_start_ts := (p_custom_fields->>'maintenance_window_start_ts')::TIMESTAMPTZ;
                IF NOT pg_catalog.isfinite(v_start_ts) THEN
                    v_start_ts := v_mts;
                ELSE
                    v_start_ts := LEAST(v_mts, v_start_ts);
                END IF;
            EXCEPTION WHEN OTHERS THEN
                v_start_ts := v_mts;
            END;
        END IF;
        BEGIN
            RETURN p_service_ts >= v_start_ts
               AND p_service_ts <= (v_mts + (v_mhrs * INTERVAL '1 hour'));
        EXCEPTION WHEN OTHERS THEN
            RETURN false;
        END;

    ELSE
        PERFORM graphlode.raise_gl_error(
            'GL010',
            'SopPolicyViolationError',
            v_tid,
            NULL,
            pg_catalog.jsonb_build_object(
                'error_code', 'GL010',
                'op', v_op,
                'reason', 'unknown_condition_ast_operator',
                'remediation_hint', 'SOP predicate contains an unsupported AST operator.'
            )
        );
    END IF;

    RETURN false;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.eval_sop_condition_ast(
    JSONB, JSONB, JSONB, JSONB, JSONB, JSONB, TEXT[], TIMESTAMPTZ, INTEGER
) FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.eval_sop_condition_ast(
    JSONB, JSONB, JSONB, JSONB, JSONB, JSONB, TEXT[], TIMESTAMPTZ, INTEGER
) TO graphlode_owner, graphlode_app;

-- Lifecycle & AST/effect_params validation trigger on tenant_sop_predicates
CREATE OR REPLACE FUNCTION graphlode.trg_sop_predicate_lifecycle()
RETURNS TRIGGER
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_req_bkt TEXT;
    v_req_rc  TEXT;
    v_cap_txt TEXT;
BEGIN
    -- 1. Validate condition_ast fail-closed on every INSERT or UPDATE
    PERFORM graphlode.validate_sop_condition_ast(NEW.condition_ast, 0);

    -- 2. Validate effect_params fail-closed per effect
    IF NEW.effect = 'REQUIRE_BUCKET' THEN
        v_req_bkt := NULLIF(
            pg_catalog.btrim(COALESCE(NEW.effect_params->>'required_bucket', NEW.effect_params->>'bucket', '')),
            ''
        );
        IF v_req_bkt IS NULL OR v_req_bkt NOT IN (
            'COVERED_AYCE_DELIVERY',
            'PREPAID_BLOCK_BURNDOWN',
            'VARIATION_DRAFT_OR_APPROVED',
            'QBR_GOODWILL_LEDGER'
        ) THEN
            PERFORM graphlode.raise_gl_error(
                'GL010',
                'SopPolicyViolationError',
                NEW.tenant_id,
                NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'sop_rule_code', NEW.sop_rule_code,
                    'effect', NEW.effect,
                    'reason', 'invalid_effect_params',
                    'remediation_hint', 'REQUIRE_BUCKET requires valid effect_params.required_bucket.'
                )
            );
        END IF;
    ELSIF NEW.effect = 'REQUIRE_REALIZATION_CLASS' THEN
        v_req_rc := NULLIF(
            pg_catalog.btrim(
                COALESCE(NEW.effect_params->>'required_realization_class', NEW.effect_params->>'realization_class', '')
            ),
            ''
        );
        IF v_req_rc IS NULL OR v_req_rc NOT IN (
            'HARD_EXTERNAL_CASH',
            'INTERCEPTED_SALARIED_HOURS',
            'QBR_GOODWILL_MEMO'
        ) THEN
            PERFORM graphlode.raise_gl_error(
                'GL010',
                'SopPolicyViolationError',
                NEW.tenant_id,
                NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'sop_rule_code', NEW.sop_rule_code,
                    'effect', NEW.effect,
                    'reason', 'invalid_effect_params',
                    'remediation_hint', 'REQUIRE_REALIZATION_CLASS requires valid effect_params.required_realization_class.'
                )
            );
        END IF;
    ELSIF NEW.effect = 'CAP_DEBIT_HOURS' THEN
        v_cap_txt := pg_catalog.btrim(
            COALESCE(NEW.effect_params->>'max_debit_hours', NEW.effect_params->>'max_hours', '')
        );
        IF v_cap_txt !~ '^[0-9]{1,8}(\.[0-9]{1,2})?$' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010',
                'SopPolicyViolationError',
                NEW.tenant_id,
                NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'sop_rule_code', NEW.sop_rule_code,
                    'effect', NEW.effect,
                    'reason', 'invalid_effect_params',
                    'remediation_hint', 'CAP_DEBIT_HOURS requires non-negative numeric effect_params.max_debit_hours.'
                )
            );
        END IF;
    END IF;

    -- 3. GL002-style DRAFT -> SDM_SIGNED_OFF hash-bound auto-demotion lifecycle (fail-closed)
    IF TG_OP = 'INSERT' THEN
        IF NEW.status = 'SDM_SIGNED_OFF' THEN
            IF NULLIF(pg_catalog.btrim(COALESCE(NEW.signed_off_by, '')), '') IS NULL THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010',
                    'SopPolicyViolationError',
                    NEW.tenant_id,
                    NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'sop_rule_code', NEW.sop_rule_code,
                        'reason', 'missing_signed_off_by',
                        'remediation_hint', 'SDM_SIGNED_OFF SOP predicates require non-empty signed_off_by actor.'
                    )
                );
            END IF;
            IF NEW.signed_doc_sha256 IS NOT NULL
               AND NEW.signed_doc_sha256 <> NEW.source_doc_sha256
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010',
                    'SopPolicyViolationError',
                    NEW.tenant_id,
                    NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'sop_rule_code', NEW.sop_rule_code,
                        'reason', 'signed_doc_sha256_mismatch',
                        'remediation_hint', 'signed_doc_sha256 must match source_doc_sha256 when SDM_SIGNED_OFF.'
                    )
                );
            END IF;
            NEW.signed_doc_sha256 := NEW.source_doc_sha256;
            NEW.signed_off_by     := pg_catalog.btrim(NEW.signed_off_by);
            NEW.signed_off_at     := COALESCE(NEW.signed_off_at, now());
        ELSE
            NEW.signed_doc_sha256 := NULL;
            NEW.signed_off_by     := NULL;
            NEW.signed_off_at     := NULL;
        END IF;
    ELSIF TG_OP = 'UPDATE' THEN
        IF OLD.status = 'REVOKED' AND NEW.status = 'SDM_SIGNED_OFF' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010',
                'SopPolicyViolationError',
                NEW.tenant_id,
                NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'sop_rule_code', NEW.sop_rule_code,
                    'reason', 'revoked_predicate_requires_draft_reset',
                    'remediation_hint', 'Transition a REVOKED SOP predicate back to DRAFT before SDM sign-off.'
                )
            );
        ELSIF OLD.status = 'SDM_SIGNED_OFF'
           AND NEW.status = 'SDM_SIGNED_OFF'
           AND (
               NEW.source_doc_sha256 IS DISTINCT FROM OLD.source_doc_sha256
               OR NEW.sop_rule_code IS DISTINCT FROM OLD.sop_rule_code
               OR NEW.condition_ast IS DISTINCT FROM OLD.condition_ast
               OR NEW.effect IS DISTINCT FROM OLD.effect
               OR NEW.effect_params IS DISTINCT FROM OLD.effect_params
               OR NEW.applies_to_buckets IS DISTINCT FROM OLD.applies_to_buckets
               OR NEW.agreement_id IS DISTINCT FROM OLD.agreement_id
               OR NEW.remediation_hint IS DISTINCT FROM OLD.remediation_hint
           )
        THEN
            NEW.status            := 'DRAFT';
            NEW.signed_doc_sha256 := NULL;
            NEW.signed_off_by     := NULL;
            NEW.signed_off_at     := NULL;
        ELSIF NEW.status = 'SDM_SIGNED_OFF' THEN
            IF NULLIF(pg_catalog.btrim(COALESCE(NEW.signed_off_by, '')), '') IS NULL THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010',
                    'SopPolicyViolationError',
                    NEW.tenant_id,
                    NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'sop_rule_code', NEW.sop_rule_code,
                        'reason', 'missing_signed_off_by',
                        'remediation_hint', 'SDM_SIGNED_OFF SOP predicates require non-empty signed_off_by actor.'
                    )
                );
            END IF;
            IF NEW.signed_doc_sha256 IS NOT NULL
               AND NEW.signed_doc_sha256 <> NEW.source_doc_sha256
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010',
                    'SopPolicyViolationError',
                    NEW.tenant_id,
                    NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'sop_rule_code', NEW.sop_rule_code,
                        'reason', 'signed_doc_sha256_mismatch',
                        'remediation_hint', 'signed_doc_sha256 must match source_doc_sha256 when SDM_SIGNED_OFF.'
                    )
                );
            END IF;
            NEW.signed_doc_sha256 := NEW.source_doc_sha256;
            NEW.signed_off_by     := pg_catalog.btrim(NEW.signed_off_by);
            NEW.signed_off_at     := COALESCE(NEW.signed_off_at, now());
        ELSE
            NEW.signed_doc_sha256 := NULL;
            NEW.signed_off_by     := NULL;
            NEW.signed_off_at     := NULL;
        END IF;
    END IF;

    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.trg_sop_predicate_lifecycle() FROM PUBLIC, graphlode_app, graphlode_control;

DROP TRIGGER IF EXISTS trg_10_sop_predicate_lifecycle ON graphlode.tenant_sop_predicates;
CREATE TRIGGER trg_10_sop_predicate_lifecycle
    BEFORE INSERT OR UPDATE ON graphlode.tenant_sop_predicates
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_sop_predicate_lifecycle();

-- ============================================================================
-- 4. Updated Canonical Agreement Terms Fingerprint (including v0.2.0 commercial columns)
-- ============================================================================

CREATE OR REPLACE FUNCTION graphlode.compute_agreement_terms_sha256(
    p_tenant_id    TEXT,
    p_agreement_id UUID
) RETURNS CHAR(64)
LANGUAGE plpgsql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_session_tid TEXT;
    v_agr         RECORD;
    v_rc_arr      JSONB;
    v_clauses_arr JSONB;
    v_payload     JSONB;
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
                'reason', 'mismatched_agreement_fingerprint_tenant_context'
            )
        );
    END IF;

    SELECT t.currency_code,
           a.external_agreement_ref,
           a.archetype,
           graphlode.format_tstzrange_utc(a.valid_window) AS valid_window_utc,
           a.monthly_mrr::NUMERIC(14,2)::TEXT AS monthly_mrr_txt,
           a.target_ehr_floor::NUMERIC(10,2)::TEXT AS target_ehr_floor_txt,
           a.prepaid_hours_cap::NUMERIC(10,2)::TEXT AS prepaid_hours_cap_txt,
           a.rate_card_matrix,
           a.rate_schedule,
           a.realization_routing,
           a.prepaid_reset_cadence,
           a.b1_value_covered_delivery,
           a.b1_covered_salaried_rate,
           a.supersedes_agreement_id
      INTO v_agr
      FROM graphlode.agreements a
      JOIN graphlode.tenants t
        ON t.tenant_id = a.tenant_id
     WHERE a.tenant_id = p_tenant_id
       AND a.agreement_id = p_agreement_id;

    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    SELECT COALESCE(
               pg_catalog.jsonb_agg(
                   pg_catalog.jsonb_build_array(
                       kv.key,
                       CASE
                           WHEN pg_catalog.btrim(COALESCE(kv.value #>> '{}', '')) ~ '^-?[0-9]+(\.[0-9]+)?$'
                               THEN (pg_catalog.btrim(kv.value #>> '{}')::NUMERIC(14,2))::TEXT
                           ELSE COALESCE(kv.value #>> '{}', '')
                       END
                   )
                   ORDER BY kv.key ASC
               ),
               '[]'::jsonb
           )
      INTO v_rc_arr
      FROM pg_catalog.jsonb_each(
               CASE
                   WHEN pg_catalog.jsonb_typeof(v_agr.rate_card_matrix) = 'object'
                       THEN v_agr.rate_card_matrix
                   ELSE '{}'::jsonb
               END
           ) AS kv;

    SELECT COALESCE(
               pg_catalog.jsonb_agg(
                   pg_catalog.jsonb_build_object(
                       'clause_category', COALESCE(de.canonical_payload->>'clause_category', ''),
                       'clause_code', COALESCE(de.canonical_payload->>'clause_code', ''),
                       'clause_role', COALESCE(de.clause_role, de.canonical_payload->>'clause_role', ''),
                       'external_entity_ref', COALESCE(de.external_entity_ref, ''),
                       'language', COALESCE(de.canonical_payload->>'language', ''),
                       'rate_overrides', (
                           SELECT COALESCE(
                                      pg_catalog.jsonb_agg(
                                          pg_catalog.jsonb_build_array(
                                              okv.key,
                                              CASE
                                                  WHEN pg_catalog.btrim(COALESCE(okv.value #>> '{}', '')) ~ '^-?[0-9]+(\.[0-9]+)?$'
                                                      THEN (pg_catalog.btrim(okv.value #>> '{}')::NUMERIC(14,2))::TEXT
                                                  ELSE COALESCE(okv.value #>> '{}', '')
                                              END
                                          )
                                          ORDER BY okv.key ASC
                                      ),
                                      '[]'::jsonb
                                  )
                             FROM pg_catalog.jsonb_each(
                                      CASE
                                          WHEN pg_catalog.jsonb_typeof(de.canonical_payload->'rate_overrides') = 'object'
                                              THEN de.canonical_payload->'rate_overrides'
                                          ELSE '{}'::jsonb
                                      END
                                  ) AS okv
                       ),
                       'rate_schedule', COALESCE(de.canonical_payload->'rate_schedule', '[]'::jsonb),
                       'sanitized_text', COALESCE(de.canonical_payload->>'sanitized_text', ''),
                       'valid_window', graphlode.format_tstzrange_utc(de.valid_window)
                   )
                   ORDER BY COALESCE(de.external_entity_ref, '') ASC, de.entity_uid ASC
               ),
               '[]'::jsonb
           )
      INTO v_clauses_arr
      FROM graphlode.domain_entities de
     WHERE de.tenant_id = p_tenant_id
       AND de.entity_type = 'contract_clause'
       AND de.tx_superseded_at IS NULL
       AND de.canonical_payload->>'external_agreement_ref' = v_agr.external_agreement_ref;

    v_payload := pg_catalog.jsonb_build_object(
        'archetype', v_agr.archetype,
        'b1_covered_salaried_rate',
            CASE
                WHEN v_agr.b1_covered_salaried_rate IS NULL THEN NULL
                ELSE v_agr.b1_covered_salaried_rate::NUMERIC(12,2)::TEXT
            END,
        'b1_value_covered_delivery', v_agr.b1_value_covered_delivery,
        'clauses', v_clauses_arr,
        'currency_code', v_agr.currency_code,
        'external_agreement_ref', v_agr.external_agreement_ref,
        'monthly_mrr', v_agr.monthly_mrr_txt,
        'prepaid_hours_cap', v_agr.prepaid_hours_cap_txt,
        'prepaid_reset_cadence', v_agr.prepaid_reset_cadence,
        'rate_card_matrix', v_rc_arr,
        'rate_schedule', COALESCE(v_agr.rate_schedule, '[]'::jsonb),
        'realization_routing', COALESCE(v_agr.realization_routing, '{}'::jsonb),
        'supersedes_agreement_id', v_agr.supersedes_agreement_id::TEXT,
        'target_ehr_floor', v_agr.target_ehr_floor_txt,
        'valid_window', v_agr.valid_window_utc
    );

    RETURN pg_catalog.encode(
        pg_catalog.sha256(pg_catalog.convert_to(v_payload::TEXT, 'UTF8')),
        'hex'
    );
END;
$$;

-- Re-sync signed_terms_sha256 for any existing SDM_SIGNED_OFF agreements during migration upgrade
DO $$
DECLARE
    v_prev_tid TEXT := COALESCE(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    v_prev_dir TEXT := COALESCE(pg_catalog.current_setting('graphlode.directory_lookup', true), '');
    v_tid      TEXT;
BEGIN
    PERFORM pg_catalog.set_config('graphlode.directory_lookup', '1', true);
    FOR v_tid IN
        SELECT t.tenant_id FROM graphlode.tenants t ORDER BY t.tenant_id ASC
    LOOP
        PERFORM pg_catalog.set_config('graphlode.tenant_id', v_tid, true);
        UPDATE graphlode.agreements a
           SET signed_terms_sha256 = graphlode.compute_agreement_terms_sha256(v_tid, a.agreement_id)
         WHERE a.tenant_id = v_tid
           AND a.ruleset_status = 'SDM_SIGNED_OFF'
           AND a.signed_terms_sha256 IS NOT NULL;
    END LOOP;
    PERFORM pg_catalog.set_config('graphlode.directory_lookup', v_prev_dir, true);
    PERFORM pg_catalog.set_config('graphlode.tenant_id', v_prev_tid, true);
EXCEPTION
    WHEN OTHERS THEN
        PERFORM pg_catalog.set_config('graphlode.directory_lookup', v_prev_dir, true);
        PERFORM pg_catalog.set_config('graphlode.tenant_id', v_prev_tid, true);
        RAISE;
END;
$$;

-- ============================================================================
-- 5. Temporal Rate-Schedule & Boundary-Split Server-Authoritative Valuation (DEFECT-2026-016 / 017)
-- ============================================================================

CREATE OR REPLACE FUNCTION graphlode.try_parse_timestamptz(p_txt TEXT)
RETURNS TIMESTAMPTZ
LANGUAGE plpgsql
STABLE
SET search_path = pg_catalog
AS $$
DECLARE
    v_clean TEXT := NULLIF(pg_catalog.btrim(COALESCE(p_txt, '')), '');
BEGIN
    IF v_clean IS NULL THEN
        RETURN NULL;
    END IF;
    RETURN v_clean::TIMESTAMPTZ;
EXCEPTION WHEN OTHERS THEN
    RETURN NULL;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.try_parse_timestamptz(TEXT) FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.try_parse_timestamptz(TEXT) TO graphlode_owner, graphlode_app;

CREATE OR REPLACE FUNCTION graphlode.resolve_schedule_unit_rate(
    p_schedule          JSONB,
    p_base_rc           JSONB,
    p_clause_overrides  JSONB,
    p_tier              TEXT,
    p_realization_class TEXT,
    p_ts                TIMESTAMPTZ,
    p_salaried_fallback NUMERIC,
    p_clause_schedule   JSONB DEFAULT '[]'::jsonb
) RETURNS NUMERIC
LANGUAGE plpgsql
STABLE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_clause_entry JSONB := NULL;
    v_agr_entry    JSONB := NULL;
    v_txt          TEXT;
    v_mat          JSONB;
BEGIN
    -- Clause-level rate_schedule ALWAYS takes precedence over agreement-level rate_schedule;
    -- if a matching clause entry omits the requested tier/salaried rate, fall through to agreement schedule.
    IF p_clause_schedule IS NOT NULL
       AND pg_catalog.jsonb_typeof(p_clause_schedule) = 'array'
       AND pg_catalog.jsonb_array_length(p_clause_schedule) > 0
    THEN
        SELECT elem
          INTO v_clause_entry
          FROM pg_catalog.jsonb_array_elements(p_clause_schedule) WITH ORDINALITY AS s(elem, ord)
         WHERE pg_catalog.jsonb_typeof(elem) = 'object'
           AND (
               NULLIF(pg_catalog.btrim(COALESCE(elem->>'effective_from', '')), '') IS NULL
               OR (
                   graphlode.try_parse_timestamptz(elem->>'effective_from') IS NOT NULL
                   AND p_ts >= graphlode.try_parse_timestamptz(elem->>'effective_from')
               )
           )
           AND (
               NULLIF(pg_catalog.btrim(COALESCE(elem->>'effective_to', '')), '') IS NULL
               OR (
                   graphlode.try_parse_timestamptz(elem->>'effective_to') IS NOT NULL
                   AND p_ts < graphlode.try_parse_timestamptz(elem->>'effective_to')
               )
           )
         ORDER BY COALESCE(
                      graphlode.try_parse_timestamptz(elem->>'effective_from'),
                      '-infinity'::TIMESTAMPTZ
                  ) DESC,
                  ord DESC
         LIMIT 1;
    END IF;

    IF p_schedule IS NOT NULL
       AND pg_catalog.jsonb_typeof(p_schedule) = 'array'
       AND pg_catalog.jsonb_array_length(p_schedule) > 0
    THEN
        SELECT elem
          INTO v_agr_entry
          FROM pg_catalog.jsonb_array_elements(p_schedule) WITH ORDINALITY AS s(elem, ord)
         WHERE pg_catalog.jsonb_typeof(elem) = 'object'
           AND (
               NULLIF(pg_catalog.btrim(COALESCE(elem->>'effective_from', '')), '') IS NULL
               OR (
                   graphlode.try_parse_timestamptz(elem->>'effective_from') IS NOT NULL
                   AND p_ts >= graphlode.try_parse_timestamptz(elem->>'effective_from')
               )
           )
           AND (
               NULLIF(pg_catalog.btrim(COALESCE(elem->>'effective_to', '')), '') IS NULL
               OR (
                   graphlode.try_parse_timestamptz(elem->>'effective_to') IS NOT NULL
                   AND p_ts < graphlode.try_parse_timestamptz(elem->>'effective_to')
               )
           )
         ORDER BY COALESCE(
                      graphlode.try_parse_timestamptz(elem->>'effective_from'),
                      '-infinity'::TIMESTAMPTZ
                  ) DESC,
                  ord DESC
         LIMIT 1;
    END IF;

    IF p_realization_class IN ('HARD_EXTERNAL_CASH', 'QBR_GOODWILL_MEMO') THEN
        IF v_clause_entry IS NOT NULL THEN
            v_mat := v_clause_entry->'rate_card_matrix';
            IF v_mat IS NOT NULL AND pg_catalog.jsonb_typeof(v_mat) = 'object' THEN
                v_txt := COALESCE(v_mat->>p_tier, v_mat->>'STANDARD');
                IF v_txt IS NOT NULL AND pg_catalog.btrim(v_txt) ~ '^[0-9]+(\.[0-9]+)?$' THEN
                    RETURN pg_catalog.btrim(v_txt)::NUMERIC;
                END IF;
            END IF;
            v_txt := v_clause_entry->>'rate';
            IF v_txt IS NOT NULL AND pg_catalog.btrim(v_txt) ~ '^[0-9]+(\.[0-9]+)?$' THEN
                RETURN pg_catalog.btrim(v_txt)::NUMERIC;
            END IF;
        END IF;

        IF v_agr_entry IS NOT NULL THEN
            v_mat := v_agr_entry->'rate_card_matrix';
            IF v_mat IS NOT NULL AND pg_catalog.jsonb_typeof(v_mat) = 'object' THEN
                v_txt := COALESCE(v_mat->>p_tier, v_mat->>'STANDARD');
                IF v_txt IS NOT NULL AND pg_catalog.btrim(v_txt) ~ '^[0-9]+(\.[0-9]+)?$' THEN
                    RETURN pg_catalog.btrim(v_txt)::NUMERIC;
                END IF;
            END IF;
            v_txt := v_agr_entry->>'rate';
            IF v_txt IS NOT NULL AND pg_catalog.btrim(v_txt) ~ '^[0-9]+(\.[0-9]+)?$' THEN
                RETURN pg_catalog.btrim(v_txt)::NUMERIC;
            END IF;
        END IF;

        IF p_clause_overrides IS NOT NULL AND pg_catalog.jsonb_typeof(p_clause_overrides) = 'object' THEN
            v_txt := COALESCE(p_clause_overrides->>p_tier, p_clause_overrides->>'STANDARD');
            IF v_txt IS NOT NULL AND pg_catalog.btrim(v_txt) ~ '^[0-9]+(\.[0-9]+)?$' THEN
                RETURN pg_catalog.btrim(v_txt)::NUMERIC;
            END IF;
        END IF;

        IF p_base_rc IS NOT NULL AND pg_catalog.jsonb_typeof(p_base_rc) = 'object' THEN
            v_txt := COALESCE(p_base_rc->>p_tier, p_base_rc->>'STANDARD');
            IF v_txt IS NOT NULL AND pg_catalog.btrim(v_txt) ~ '^[0-9]+(\.[0-9]+)?$' THEN
                RETURN pg_catalog.btrim(v_txt)::NUMERIC;
            END IF;
        END IF;

        RETURN 0.00;

    ELSIF p_realization_class = 'INTERCEPTED_SALARIED_HOURS' THEN
        IF v_clause_entry IS NOT NULL THEN
            v_txt := COALESCE(
                v_clause_entry->>'salaried_hourly_rate',
                v_clause_entry->>'salaried_rate'
            );
            IF v_txt IS NOT NULL AND pg_catalog.btrim(v_txt) ~ '^[0-9]+(\.[0-9]+)?$' THEN
                RETURN pg_catalog.btrim(v_txt)::NUMERIC;
            END IF;
        END IF;
        IF v_agr_entry IS NOT NULL THEN
            v_txt := COALESCE(
                v_agr_entry->>'salaried_hourly_rate',
                v_agr_entry->>'salaried_rate'
            );
            IF v_txt IS NOT NULL AND pg_catalog.btrim(v_txt) ~ '^[0-9]+(\.[0-9]+)?$' THEN
                RETURN pg_catalog.btrim(v_txt)::NUMERIC;
            END IF;
        END IF;
        RETURN COALESCE(p_salaried_fallback, 0.00);
    END IF;

    RETURN 0.00;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.resolve_schedule_unit_rate(
    JSONB, JSONB, JSONB, TEXT, TEXT, TIMESTAMPTZ, NUMERIC, JSONB
) FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.resolve_schedule_unit_rate(
    JSONB, JSONB, JSONB, TEXT, TEXT, TIMESTAMPTZ, NUMERIC, JSONB
) TO graphlode_owner, graphlode_app;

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
                   THEN graphlode.classify_rate_tier(p_tenant_id, we.service_timestamp)
               ELSE 'STANDARD'
           END AS rate_tier,
           COALESCE(ca.loaded_hourly_cost, 0.00) AS sal_rate,
           de.entity_uid AS de_uid,
           de.entity_type AS de_type,
           de.canonical_payload AS de_payload,
           de.valid_window AS de_window,
           de.tx_superseded_at AS de_superseded,
           p_ref.parent_txt AS parent_txt,
           de2.entity_uid AS p_uid,
           de2.entity_type AS p_type,
           de2.canonical_payload AS p_payload,
           de2.valid_window AS p_window,
           de2.tx_superseded_at AS p_superseded,
           EXISTS (
               SELECT 1
                 FROM graphlode.agreements a2
                WHERE a2.tenant_id = p_tenant_id
                  AND a2.agreement_id <> p_agreement_id
                  AND a2.archetype = a.archetype
                  AND a2.ruleset_status = 'SDM_SIGNED_OFF'
                  AND (
                      a2.supersedes_agreement_id = p_agreement_id
                      OR a2.external_agreement_ref = a.external_agreement_ref
                  )
                  AND pg_catalog.lower(a2.valid_window) > pg_catalog.lower(a.valid_window)
           ) AS has_sup_candidate
      INTO v_de
      FROM graphlode.work_events we
      JOIN graphlode.agreements a
        ON a.tenant_id = we.tenant_id
       AND a.agreement_id = p_agreement_id
      LEFT JOIN graphlode.capacity_allocations ca
        ON ca.engineer_id = p_engineer_id
      LEFT JOIN graphlode.domain_entities de
        ON p_provenance_entity_uid IS NOT NULL
       AND de.tenant_id = p_tenant_id
       AND de.entity_uid = p_provenance_entity_uid
      LEFT JOIN LATERAL (
          SELECT COALESCE(
                     CASE
                         WHEN pg_catalog.jsonb_typeof(de.canonical_payload->'rule_spec') = 'object'
                             THEN de.canonical_payload->'rule_spec'->>'provenance_entity_uid'
                         ELSE NULL
                     END,
                     de.canonical_payload->>'provenance_entity_uid'
                 ) AS parent_txt
           WHERE de.entity_type = 'rule_revision'
      ) p_ref ON true
      LEFT JOIN graphlode.domain_entities de2
        ON de2.tenant_id = p_tenant_id
       AND de2.entity_uid = CASE
               WHEN p_ref.parent_txt ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                   THEN p_ref.parent_txt::UUID
               ELSE NULL
           END
     WHERE we.tenant_id = p_tenant_id
       AND we.event_id = p_event_id;

    IF NOT FOUND THEN
        RETURN 0.00;
    END IF;

    -- Default FALSE backward compatibility for COVERED_AYCE_DELIVERY / PREPAID_BLOCK_BURNDOWN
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
                        'GL005',
                        'EntitlementMismatchError',
                        p_tenant_id,
                        NULL,
                        pg_catalog.jsonb_build_object(
                            'provenance_entity_uid', p_provenance_entity_uid::TEXT,
                            'rate_multiplier', v_mult_txt,
                            'reason', 'missing_authoritative_rate'
                        )
                    );
                END IF;
                v_mult := pg_catalog.btrim(v_mult_txt)::NUMERIC;
            END IF;

            v_parent_txt := v_de.parent_txt;
            IF v_parent_txt IS NOT NULL
               AND v_parent_txt ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
            THEN
                IF v_de.p_uid IS NULL THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL005',
                        'EntitlementMismatchError',
                        p_tenant_id,
                        NULL,
                        pg_catalog.jsonb_build_object(
                            'provenance_entity_uid', v_parent_txt,
                            'reason', 'missing_provenance'
                        )
                    );
                END IF;
                IF v_de.p_superseded IS NOT NULL THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL005',
                        'EntitlementMismatchError',
                        p_tenant_id,
                        NULL,
                        pg_catalog.jsonb_build_object(
                            'provenance_entity_uid', v_parent_txt,
                            'reason', 'superseded_provenance'
                        )
                    );
                END IF;
                IF NOT (v_service_ts <@ v_de.p_window) THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL005',
                        'EntitlementMismatchError',
                        p_tenant_id,
                        NULL,
                        pg_catalog.jsonb_build_object(
                            'provenance_entity_uid', v_parent_txt,
                            'reason', 'provenance_outside_valid_window'
                        )
                    );
                END IF;
                SELECT v_de.p_uid AS entity_uid,
                       v_de.p_type AS entity_type,
                       v_de.p_payload AS canonical_payload,
                       v_de.p_window AS valid_window,
                       v_de.p_superseded AS tx_superseded_at
                  INTO v_clause_de;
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
                    'GL005',
                    'EntitlementMismatchError',
                    p_tenant_id,
                    NULL,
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

    v_shift_start := COALESCE(v_de.shift_start_ts, v_service_ts);
    v_shift_end   := COALESCE(v_de.shift_end_ts, v_shift_start + (p_debit_hours * INTERVAL '1 hour'));
    IF v_shift_end <= v_shift_start THEN
        v_shift_end := v_shift_start + (p_debit_hours * INTERVAL '1 hour');
    END IF;

    -- Check for explicitly linked superseding signed agreement in [v_shift_start, v_shift_end)
    IF v_de.has_sup_candidate THEN
        SELECT EXISTS (
                   SELECT 1
                     FROM graphlode.agreements a2
                    WHERE a2.tenant_id = p_tenant_id
                      AND a2.agreement_id <> p_agreement_id
                      AND a2.archetype = v_de.archetype
                      AND a2.ruleset_status = 'SDM_SIGNED_OFF'
                      AND (
                          a2.supersedes_agreement_id = p_agreement_id
                          OR a2.external_agreement_ref = v_de.external_agreement_ref
                      )
                      AND pg_catalog.lower(a2.valid_window) > pg_catalog.lower(v_de.agreement_valid_window)
                      AND a2.valid_window && pg_catalog.tstzrange(v_shift_start, v_shift_end, '[)')
               )
          INTO v_has_overlap;
    ELSE
        v_has_overlap := false;
    END IF;

    -- Fast path: empty rate_schedule + zero superseding overlap -> inline scalar lookup (zero nested PL/pgSQL call)
    IF pg_catalog.jsonb_array_length(v_rate_sched) = 0
       AND pg_catalog.jsonb_array_length(v_clause_sched) = 0
       AND NOT v_has_overlap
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

    -- Temporal window split path across rate_schedule and explicitly linked superseding agreements
    v_span_hours := extract(epoch FROM (v_shift_end - v_shift_start))::NUMERIC / 3600.0;
    IF v_span_hours <= 0 THEN
        v_span_hours := p_debit_hours;
    END IF;

    WITH raw_cuts AS (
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
        SELECT pg_catalog.lower(a2.valid_window)
          FROM graphlode.agreements a2
         WHERE v_has_overlap
           AND a2.tenant_id = p_tenant_id
           AND a2.agreement_id <> p_agreement_id
           AND a2.archetype = v_de.archetype
           AND a2.ruleset_status = 'SDM_SIGNED_OFF'
           AND (
               a2.supersedes_agreement_id = p_agreement_id
               OR a2.external_agreement_ref = v_de.external_agreement_ref
           )
           AND pg_catalog.lower(a2.valid_window) > pg_catalog.lower(v_de.agreement_valid_window)
           AND a2.valid_window && pg_catalog.tstzrange(v_shift_start, v_shift_end, '[)')
           AND NOT pg_catalog.lower_inf(a2.valid_window)
        UNION ALL
        SELECT pg_catalog.upper(a2.valid_window)
          FROM graphlode.agreements a2
         WHERE v_has_overlap
           AND a2.tenant_id = p_tenant_id
           AND a2.agreement_id <> p_agreement_id
           AND a2.archetype = v_de.archetype
           AND a2.ruleset_status = 'SDM_SIGNED_OFF'
           AND (
               a2.supersedes_agreement_id = p_agreement_id
               OR a2.external_agreement_ref = v_de.external_agreement_ref
           )
           AND pg_catalog.lower(a2.valid_window) > pg_catalog.lower(v_de.agreement_valid_window)
           AND a2.valid_window && pg_catalog.tstzrange(v_shift_start, v_shift_end, '[)')
           AND NOT pg_catalog.upper_inf(a2.valid_window)
        UNION ALL
        SELECT graphlode.try_parse_timestamptz(e2->>'effective_from')
          FROM graphlode.agreements a2,
               LATERAL pg_catalog.jsonb_array_elements(COALESCE(a2.rate_schedule, '[]'::jsonb)) AS e2
         WHERE v_has_overlap
           AND a2.tenant_id = p_tenant_id
           AND a2.agreement_id <> p_agreement_id
           AND a2.archetype = v_de.archetype
           AND a2.ruleset_status = 'SDM_SIGNED_OFF'
           AND (
               a2.supersedes_agreement_id = p_agreement_id
               OR a2.external_agreement_ref = v_de.external_agreement_ref
           )
           AND pg_catalog.lower(a2.valid_window) > pg_catalog.lower(v_de.agreement_valid_window)
           AND a2.valid_window && pg_catalog.tstzrange(v_shift_start, v_shift_end, '[)')
           AND pg_catalog.jsonb_typeof(e2) = 'object'
           AND graphlode.try_parse_timestamptz(e2->>'effective_from') IS NOT NULL
        UNION ALL
        SELECT graphlode.try_parse_timestamptz(e2->>'effective_to')
          FROM graphlode.agreements a2,
               LATERAL pg_catalog.jsonb_array_elements(COALESCE(a2.rate_schedule, '[]'::jsonb)) AS e2
         WHERE v_has_overlap
           AND a2.tenant_id = p_tenant_id
           AND a2.agreement_id <> p_agreement_id
           AND a2.archetype = v_de.archetype
           AND a2.ruleset_status = 'SDM_SIGNED_OFF'
           AND (
               a2.supersedes_agreement_id = p_agreement_id
               OR a2.external_agreement_ref = v_de.external_agreement_ref
           )
           AND pg_catalog.lower(a2.valid_window) > pg_catalog.lower(v_de.agreement_valid_window)
           AND a2.valid_window && pg_catalog.tstzrange(v_shift_start, v_shift_end, '[)')
           AND pg_catalog.jsonb_typeof(e2) = 'object'
           AND graphlode.try_parse_timestamptz(e2->>'effective_to') IS NOT NULL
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
            SELECT a2.agreement_id,
                   a2.rate_card_matrix,
                   COALESCE(a2.rate_schedule, '[]'::jsonb) AS rate_schedule,
                   a2.b1_covered_salaried_rate
              INTO v_eff_agr
              FROM graphlode.agreements a2
             WHERE a2.tenant_id = p_tenant_id
               AND a2.agreement_id <> p_agreement_id
               AND a2.archetype = v_de.archetype
               AND a2.ruleset_status = 'SDM_SIGNED_OFF'
               AND (
                   a2.supersedes_agreement_id = p_agreement_id
                   OR a2.external_agreement_ref = v_de.external_agreement_ref
               )
               AND pg_catalog.lower(a2.valid_window) > pg_catalog.lower(v_de.agreement_valid_window)
               AND v_seg_lo <@ a2.valid_window
             ORDER BY pg_catalog.lower(a2.valid_window) DESC,
                      a2.signed_off_at DESC NULLS LAST,
                      a2.agreement_id ASC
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

-- ============================================================================
-- 6. Hardened VOLATILE Conservation & Governance Trigger (GL001..GL006 + GL010)
-- ============================================================================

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
    v_has_var_debit           BOOLEAN;
    v_has_monetized_debit     BOOLEAN;
    v_has_bad_nonmon_val      BOOLEAN;
    v_has_bad_cov_optin       BOOLEAN;
    v_has_forward             BOOLEAN;
    v_has_reversal            BOOLEAN;
    v_has_both_sides          BOOLEAN;
    v_has_pos_src             BOOLEAN;
    v_has_prepaid             BOOLEAN;
    v_has_prepaid_var         BOOLEAN;
    v_check_eng_routing       BOOLEAN;
    v_cache_key               TEXT;
    v_gl2_rec                 RECORD;
    v_cur_sha                 CHAR(64);
    v_req_clearances          TEXT[];
    v_held_clearances         TEXT[];
    v_staff_role              TEXT;
    v_eng_rec                 RECORD;
    v_waiver_rec              RECORD;
    v_active_waiver           RECORD;
    v_row                     RECORD;
    v_ev_agr_rec              RECORD;
    v_src_net                 NUMERIC(14,2);
    v_sink_rec                RECORD;
    v_mset_rec                RECORD;
    v_fwd_cnt                 BIGINT;
    v_rev_cnt                 BIGINT;
    v_ev_ts_rec               RECORD;
    v_prepaid_rec             RECORD;
    v_net_burndown            NUMERIC(14,2);
    v_prepaid_cap             NUMERIC(14,2);
    v_period_start            TIMESTAMPTZ;
    v_period_end              TIMESTAMPTZ;
    v_prior_prepaid           NUMERIC(14,2);
    v_batch_prepaid           NUMERIC(14,2);
    v_rem_pool                NUMERIC(14,2);
    v_ev_tot_hrs              NUMERIC(14,2);
    v_matched_tag             TEXT;
    v_expected_rc             TEXT;
    v_eff_clause_role         TEXT;
    v_billable_uids           JSONB;
    v_sop_leg                 RECORD;
    v_pred                    RECORD;
    v_we_ctx                  JSONB;
    v_agr_ctx                 JSONB;
    v_eng_ctx                 JSONB;
    v_leg_ctx                 JSONB;
    v_sop_matched             BOOLEAN;
    v_sop_violated            BOOLEAN;
    v_req_bkt                 TEXT;
    v_req_rc                  TEXT;
    v_cap_max                 NUMERIC(10,2);
    v_bucket_net_hrs          NUMERIC(14,2);
    v_leg_is_valid_waiver     BOOLEAN;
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
                       OR COALESCE(de.canonical_payload->'superseded', 'false'::jsonb) = 'true'::jsonb
                       OR NOT (we.service_timestamp <@ de.valid_window)
                       OR (
                           pg_catalog.jsonb_exists(de.canonical_payload, 'author_is_internal_staff')
                           AND (de.canonical_payload->'author_is_internal_staff') IS DISTINCT FROM 'true'::jsonb
                       )
                       OR (
                           NULLIF(de.canonical_payload->>'external_agreement_ref', '') IS NOT NULL
                           AND de.canonical_payload->>'external_agreement_ref' <> a.external_agreement_ref
                       )
                       OR (
                           COALESCE(de.canonical_payload->'applies_to_agreement', 'false'::jsonb) = 'true'::jsonb
                           AND COALESCE(NULLIF(de.canonical_payload->>'external_agreement_ref', ''), '')
                               <> a.external_agreement_ref
                       )
                       OR (
                           NOT (
                               COALESCE(de.canonical_payload->'applies_to_agreement', 'false'::jsonb) = 'true'::jsonb
                               AND de.canonical_payload->>'external_agreement_ref' = a.external_agreement_ref
                           )
                           AND (
                               (
                                   NULLIF(de.canonical_payload->>'event_id', '') IS NOT NULL
                                   AND de.canonical_payload->>'event_id' <> cl.event_id::TEXT
                               )
                               OR (
                                   NULLIF(de.canonical_payload->>'external_event_ref', '') IS NOT NULL
                                   AND (
                                       de.canonical_payload->>'external_event_ref' <> we.external_event_ref
                                       OR (
                                           NULLIF(de.canonical_payload->>'external_source_model', '') IS NOT NULL
                                           AND de.canonical_payload->>'external_source_model' <> we.external_source_model
                                       )
                                   )
                               )
                           )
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
                       AND NULLIF(de.canonical_payload->>'external_agreement_ref', '') IS NOT NULL
                       AND NULLIF(de.canonical_payload->>'external_agreement_ref', '') <> a.external_agreement_ref
                   )
                   OR (
                       cl.provenance_entity_uid IS NOT NULL
                       AND cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                       AND cl.debit_hours > 0
                       AND (
                           (
                               de.entity_type = 'contract_clause'
                               AND COALESCE(de.clause_role, NULLIF(de.canonical_payload->>'clause_role', '')) IS NOT NULL
                               AND COALESCE(de.clause_role, NULLIF(de.canonical_payload->>'clause_role', '')) <> 'ANY'
                               AND (
                                   (
                                       cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                                       AND COALESCE(de.clause_role, NULLIF(de.canonical_payload->>'clause_role', ''))
                                           <> 'BILLABLE_VARIATION'
                                   )
                                   OR (
                                       cl.bucket = 'QBR_GOODWILL_LEDGER'
                                       AND COALESCE(de.clause_role, NULLIF(de.canonical_payload->>'clause_role', ''))
                                           <> 'GOODWILL_WAIVER'
                                   )
                               )
                           )
                           OR (
                               de.entity_type = 'rule_revision'
                               AND NULLIF(
                                   pg_catalog.btrim(
                                       COALESCE(
                                           CASE
                                               WHEN pg_catalog.jsonb_typeof(de.canonical_payload->'rule_spec') = 'object'
                                                   THEN de.canonical_payload->'rule_spec'->>'provenance_entity_uid'
                                               ELSE NULL
                                           END,
                                           de.canonical_payload->>'provenance_entity_uid',
                                           ''
                                       )
                                   ),
                                   ''
                               ) IS NOT NULL
                           )
                       )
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
                   cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                   AND cl.debit_hours > 0
               ),
               false
           ),
           COALESCE(
               bool_or(
                   cl.debit_hours > 0
                   AND (
                       cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                       OR (
                           cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                           AND cl.realization_class = 'INTERCEPTED_SALARIED_HOURS'
                       )
                   )
               ),
               false
           ),
           COALESCE(
               bool_or(
                   (
                       cl.bucket = 'ENGINEER_CAPACITY_SOURCE'
                       OR (
                           cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                           AND cl.realization_class IS NULL
                       )
                   )
                   AND cl.economic_value <> 0.00
               ),
               false
           ),
           COALESCE(
               bool_or(
                   cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                   AND cl.debit_hours > 0
                   AND cl.realization_class IS NOT NULL
                   AND a.b1_value_covered_delivery IS NOT TRUE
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
           COALESCE(bool_or(cl.bucket = 'PREPAID_BLOCK_BURNDOWN'), false),
           COALESCE(
               bool_or(
                   cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                   AND cl.debit_hours > 0
                   AND a.archetype = 'PREPAID_BLOCK'
                   AND a.prepaid_hours_cap > 0.00
               ),
               false
           ),
           COALESCE(
               bool_or(
                   cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                   AND cl.debit_hours > 0
                   AND (
                       COALESCE(a.realization_routing, '{}'::jsonb) <> '{}'::jsonb
                       OR (
                           a.archetype = 'TM'
                           AND (
                               'engagement:salaried' = ANY(COALESCE(ca.skill_tags, '{}'::TEXT[]))
                               OR 'engagement:subcontractor' = ANY(COALESCE(ca.skill_tags, '{}'::TEXT[]))
                           )
                       )
                   )
               ),
               false
           )
      INTO v_batch_count,
           v_debit_sum,
           v_credit_sum,
           v_fail_gl003,
           v_fail_gl004,
           v_fail_gl005_5a,
           v_has_var_unsigned,
           v_has_var_signed_hash,
           v_has_var_debit,
           v_has_monetized_debit,
           v_has_bad_nonmon_val,
           v_has_bad_cov_optin,
           v_has_forward,
           v_has_reversal,
           v_has_both_sides,
           v_has_pos_src,
           v_has_prepaid,
           v_has_prepaid_var,
           v_check_eng_routing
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

    -- 1. GL001: LedgerImbalanceError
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

    -- 2. GL002: RulesetUnsignedError
    IF v_has_var_unsigned
       OR v_has_var_signed_hash
       OR (
           v_has_var_debit
           AND EXISTS (
               SELECT 1
                 FROM graphlode.agreements a_sup0
                WHERE a_sup0.tenant_id = NEW.tenant_id
                  AND a_sup0.ruleset_status = 'SDM_SIGNED_OFF'
                  AND a_sup0.signed_terms_sha256 IS NOT NULL
                  AND (
                      a_sup0.supersedes_agreement_id IS NOT NULL
                      OR EXISTS (
                          SELECT 1
                            FROM graphlode.agreements a_base0
                           WHERE a_base0.tenant_id = NEW.tenant_id
                             AND a_base0.agreement_id <> a_sup0.agreement_id
                             AND a_base0.external_agreement_ref = a_sup0.external_agreement_ref
                      )
                  )
           )
       )
    THEN
        FOR v_gl2_rec IN
            SELECT min(cl.entry_id) AS first_entry,
                   a.agreement_id,
                   a.external_agreement_ref,
                   a.ruleset_status,
                   a.signed_terms_sha256
              FROM graphlode.conservation_ledger cl
              JOIN graphlode.agreements a
                ON a.tenant_id = cl.tenant_id
               AND a.agreement_id = cl.agreement_id
             WHERE cl.tenant_id = NEW.tenant_id
               AND cl.tx_batch_id = NEW.tx_batch_id
               AND cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
             GROUP BY a.agreement_id, a.external_agreement_ref, a.ruleset_status, a.signed_terms_sha256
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

            -- Also verify signed_terms_sha256 on any explicitly superseding signed agreement
            -- that could govern shift segments for this batch (SQL audit H3).
            IF EXISTS (
                SELECT 1
                  FROM graphlode.agreements a_sup
                 WHERE a_sup.tenant_id = NEW.tenant_id
                   AND a_sup.agreement_id <> v_gl2_rec.agreement_id
                   AND a_sup.ruleset_status = 'SDM_SIGNED_OFF'
                   AND a_sup.signed_terms_sha256 IS NOT NULL
                   AND (
                       a_sup.supersedes_agreement_id = v_gl2_rec.agreement_id
                       OR a_sup.external_agreement_ref = v_gl2_rec.external_agreement_ref
                   )
            ) THEN
            FOR v_row IN
                SELECT DISTINCT a2.agreement_id, a2.signed_terms_sha256
                  FROM graphlode.conservation_ledger cl_s
                  JOIN graphlode.work_events we_s
                    ON we_s.tenant_id = cl_s.tenant_id
                   AND we_s.event_id = cl_s.event_id
                  JOIN graphlode.agreements a1
                    ON a1.tenant_id = cl_s.tenant_id
                   AND a1.agreement_id = cl_s.agreement_id
                  JOIN graphlode.agreements a2
                    ON a2.tenant_id = a1.tenant_id
                   AND a2.agreement_id <> a1.agreement_id
                   AND a2.archetype = a1.archetype
                   AND a2.ruleset_status = 'SDM_SIGNED_OFF'
                   AND a2.signed_terms_sha256 IS NOT NULL
                   AND (
                       a2.supersedes_agreement_id = a1.agreement_id
                       OR a2.external_agreement_ref = a1.external_agreement_ref
                   )
                   AND pg_catalog.lower(a2.valid_window) > pg_catalog.lower(a1.valid_window)
                   AND a2.valid_window && pg_catalog.tstzrange(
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
                 WHERE cl_s.tenant_id = NEW.tenant_id
                   AND cl_s.tx_batch_id = NEW.tx_batch_id
                   AND cl_s.agreement_id = v_gl2_rec.agreement_id
                   AND cl_s.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                   AND cl_s.debit_hours > 0
            LOOP
                v_cur_sha := graphlode.compute_agreement_terms_sha256(
                    NEW.tenant_id,
                    v_row.agreement_id
                );
                IF v_cur_sha IS DISTINCT FROM v_row.signed_terms_sha256 THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL002',
                        'RulesetUnsignedError',
                        NEW.tenant_id,
                        NEW.tx_batch_id,
                        pg_catalog.jsonb_build_object(
                            'agreement_id', v_row.agreement_id::TEXT,
                            'ruleset_status', 'SDM_SIGNED_OFF',
                            'signed_terms_sha256', v_row.signed_terms_sha256,
                            'current_terms_sha256', v_cur_sha,
                            'reason', 'signed_terms_fingerprint_drift'
                        )
                    );
                END IF;
            END LOOP;
            END IF;
        END LOOP;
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

    -- 4a. GL004: WaiverExpiredError (cited waiver/chatter_promise invalid)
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
          JOIN graphlode.agreements a
            ON a.tenant_id = cl.tenant_id
           AND a.agreement_id = cl.agreement_id
          JOIN graphlode.domain_entities de
            ON de.tenant_id = cl.tenant_id
           AND de.entity_uid = cl.provenance_entity_uid
         WHERE cl.tenant_id = NEW.tenant_id
           AND cl.tx_batch_id = NEW.tx_batch_id
           AND de.entity_type IN ('waiver', 'chatter_promise')
           AND (
               de.tx_superseded_at IS NOT NULL
               OR COALESCE(de.canonical_payload->'superseded', 'false'::jsonb) = 'true'::jsonb
               OR NOT (we.service_timestamp <@ de.valid_window)
               OR (
                   pg_catalog.jsonb_exists(de.canonical_payload, 'author_is_internal_staff')
                   AND (de.canonical_payload->'author_is_internal_staff') IS DISTINCT FROM 'true'::jsonb
               )
               OR (
                   NULLIF(de.canonical_payload->>'external_agreement_ref', '') IS NOT NULL
                   AND de.canonical_payload->>'external_agreement_ref' <> a.external_agreement_ref
               )
               OR (
                   COALESCE(de.canonical_payload->'applies_to_agreement', 'false'::jsonb) = 'true'::jsonb
                   AND COALESCE(NULLIF(de.canonical_payload->>'external_agreement_ref', ''), '')
                       <> a.external_agreement_ref
               )
               OR (
                   NOT (
                       COALESCE(de.canonical_payload->'applies_to_agreement', 'false'::jsonb) = 'true'::jsonb
                       AND de.canonical_payload->>'external_agreement_ref' = a.external_agreement_ref
                   )
                   AND (
                       (
                           NULLIF(de.canonical_payload->>'event_id', '') IS NOT NULL
                           AND de.canonical_payload->>'event_id' <> cl.event_id::TEXT
                       )
                       OR (
                           NULLIF(de.canonical_payload->>'external_event_ref', '') IS NOT NULL
                           AND (
                               de.canonical_payload->>'external_event_ref' <> we.external_event_ref
                               OR (
                                   NULLIF(de.canonical_payload->>'external_source_model', '') IS NOT NULL
                                   AND de.canonical_payload->>'external_source_model' <> we.external_source_model
                               )
                           )
                       )
                   )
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

    -- 4b. GL004 (DEFECT-2026-017): Active verified internal-staff waiver supersedes VARIATION_DRAFT_OR_APPROVED
    IF v_has_var_debit AND EXISTS (
        SELECT 1
          FROM graphlode.domain_entities w0
         WHERE w0.tenant_id = NEW.tenant_id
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
            ON we.tenant_id = cl.tenant_id
           AND we.event_id = cl.event_id
          JOIN graphlode.agreements a
            ON a.tenant_id = cl.tenant_id
           AND a.agreement_id = cl.agreement_id
          JOIN graphlode.domain_entities w
            ON w.tenant_id = cl.tenant_id
           AND w.entity_type IN ('waiver', 'chatter_promise')
           AND w.tx_superseded_at IS NULL
           AND we.service_timestamp <@ w.valid_window
           AND (w.canonical_payload->'author_is_internal_staff') = 'true'::jsonb
           AND COALESCE(w.canonical_payload->'superseded', 'false'::jsonb) IS DISTINCT FROM 'true'::jsonb
           AND (
               NULLIF(w.canonical_payload->>'external_agreement_ref', '') IS NULL
               OR NULLIF(w.canonical_payload->>'external_agreement_ref', '') = a.external_agreement_ref
           )
           AND (
               COALESCE(w.canonical_payload->'applies_to_agreement', 'false'::jsonb) IS DISTINCT FROM 'true'::jsonb
               OR NULLIF(w.canonical_payload->>'external_agreement_ref', '') = a.external_agreement_ref
           )
           AND (
               (
                   (
                       COALESCE(w.canonical_payload->'applies_to_agreement', 'false'::jsonb) = 'true'::jsonb
                       OR (
                           NULLIF(w.canonical_payload->>'event_id', '') IS NULL
                           AND NULLIF(w.canonical_payload->>'external_event_ref', '') IS NULL
                       )
                   )
                   AND w.canonical_payload->>'external_agreement_ref' = a.external_agreement_ref
               )
               OR (
                   (
                       NULLIF(w.canonical_payload->>'event_id', '') IS NOT NULL
                       OR NULLIF(w.canonical_payload->>'external_event_ref', '') IS NOT NULL
                   )
                   AND (
                       NULLIF(w.canonical_payload->>'event_id', '') IS NULL
                       OR w.canonical_payload->>'event_id' = cl.event_id::TEXT
                   )
                   AND (
                       NULLIF(w.canonical_payload->>'external_event_ref', '') IS NULL
                       OR (
                           w.canonical_payload->>'external_event_ref' = we.external_event_ref
                           AND (
                               NULLIF(w.canonical_payload->>'external_source_model', '') IS NULL
                               OR w.canonical_payload->>'external_source_model' = we.external_source_model
                           )
                       )
                   )
               )
           )
         WHERE cl.tenant_id = NEW.tenant_id
           AND cl.tx_batch_id = NEW.tx_batch_id
           AND cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
           AND cl.debit_hours > 0
         ORDER BY cl.entry_id ASC, w.tx_recorded_at DESC
         LIMIT 1;

        IF FOUND THEN
            PERFORM graphlode.raise_gl_error(
                'GL004',
                'ActiveWaiverSupersedesBilling',
                NEW.tenant_id,
                NEW.tx_batch_id,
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

    -- 5. GL005: EntitlementMismatchError
    -- 5a. Agreement window, provenance presence/type/window, clause-agreement binding & clause_role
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
                   de.canonical_payload AS de_payload,
                   COALESCE(de.clause_role, NULLIF(de.canonical_payload->>'clause_role', '')) AS eff_clause_role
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
                   AND NULLIF(v_row.de_payload->>'external_agreement_ref', '') IS NOT NULL
                   AND NULLIF(v_row.de_payload->>'external_agreement_ref', '') <> v_row.external_agreement_ref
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

                -- DEFECT-2026-016: Optional clause_role validation on contract_clause or rule_revision parent clause
                v_eff_clause_role := NULL;
                IF v_row.debit_hours > 0 THEN
                    IF v_row.entity_type = 'contract_clause' THEN
                        v_eff_clause_role := v_row.eff_clause_role;
                    ELSIF v_row.entity_type = 'rule_revision' THEN
                        SELECT COALESCE(p_de.clause_role, NULLIF(p_de.canonical_payload->>'clause_role', ''))
                          INTO v_eff_clause_role
                          FROM (
                              SELECT COALESCE(
                                         CASE
                                             WHEN pg_catalog.jsonb_typeof(v_row.de_payload->'rule_spec') = 'object'
                                                 THEN v_row.de_payload->'rule_spec'->>'provenance_entity_uid'
                                             ELSE NULL
                                         END,
                                         v_row.de_payload->>'provenance_entity_uid'
                                     ) AS p_uid_txt
                          ) p_ref
                          JOIN graphlode.domain_entities p_de
                            ON p_de.tenant_id = NEW.tenant_id
                           AND p_de.entity_uid = CASE
                                   WHEN p_ref.p_uid_txt ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                                       THEN p_ref.p_uid_txt::UUID
                                   ELSE NULL
                               END
                           AND p_de.entity_type = 'contract_clause';
                    END IF;
                END IF;

                IF v_eff_clause_role IS NOT NULL
                   AND v_eff_clause_role <> 'ANY'
                THEN
                    IF v_row.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                       AND v_eff_clause_role <> 'BILLABLE_VARIATION'
                    THEN
                        SELECT COALESCE(
                                   pg_catalog.jsonb_agg(c2.entity_uid::TEXT ORDER BY c2.external_entity_ref ASC, c2.entity_uid ASC),
                                   '[]'::jsonb
                               )
                          INTO v_billable_uids
                          FROM graphlode.domain_entities c2
                         WHERE c2.tenant_id = NEW.tenant_id
                           AND c2.entity_type = 'contract_clause'
                           AND c2.tx_superseded_at IS NULL
                           AND v_row.service_timestamp <@ c2.valid_window
                           AND c2.canonical_payload->>'external_agreement_ref' = v_row.external_agreement_ref
                           AND COALESCE(c2.clause_role, NULLIF(c2.canonical_payload->>'clause_role', '')) = 'BILLABLE_VARIATION';

                        PERFORM graphlode.raise_gl_error(
                            'GL005',
                            'EntitlementMismatchError',
                            NEW.tenant_id,
                            NEW.tx_batch_id,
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
                                    v_eff_clause_role,
                                    v_billable_uids::TEXT
                                )
                            )
                        );
                    ELSIF v_row.bucket = 'QBR_GOODWILL_LEDGER'
                      AND v_eff_clause_role <> 'GOODWILL_WAIVER'
                    THEN
                        PERFORM graphlode.raise_gl_error(
                            'GL005',
                            'EntitlementMismatchError',
                            NEW.tenant_id,
                            NEW.tx_batch_id,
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

    -- 5b. Homogeneous batch polarity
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

    -- 5b2. DEFECT-2026-017: Reject INTERCEPTED_SALARIED_HOURS on covered/prepaid unless opt-in is TRUE
    IF v_has_bad_cov_optin THEN
        SELECT cl.event_id,
               cl.agreement_id,
               cl.bucket,
               cl.realization_class
          INTO v_row
          FROM graphlode.conservation_ledger cl
          JOIN graphlode.agreements a
            ON a.tenant_id = cl.tenant_id
           AND a.agreement_id = cl.agreement_id
         WHERE cl.tenant_id = NEW.tenant_id
           AND cl.tx_batch_id = NEW.tx_batch_id
           AND cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
           AND cl.debit_hours > 0
           AND cl.realization_class IS NOT NULL
           AND a.b1_value_covered_delivery IS NOT TRUE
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
                    'b1_value_covered_delivery', false,
                    'reason', 'covered_delivery_salaried_opt_in_required',
                    'remediation_hint', 'Set realization_class=NULL (economic_value=0.00) or enable agreements.b1_value_covered_delivery=TRUE via Screen B.'
                )
            );
        END IF;
    END IF;

    -- 5b3. DEFECT-2026-016: Engineer engagement-type realization routing on VARIATION_DRAFT_OR_APPROVED
    IF v_check_eng_routing THEN
        FOR v_row IN
            SELECT cl.entry_id,
                   cl.event_id,
                   cl.agreement_id,
                   cl.engineer_id,
                   cl.bucket,
                   cl.realization_class,
                   a.archetype,
                   COALESCE(a.realization_routing, '{}'::jsonb) AS realization_routing,
                   COALESCE(ca.skill_tags, '{}'::TEXT[]) AS skill_tags
              FROM graphlode.conservation_ledger cl
              JOIN graphlode.agreements a
                ON a.tenant_id = cl.tenant_id
               AND a.agreement_id = cl.agreement_id
              JOIN graphlode.capacity_allocations ca
                ON ca.engineer_id = cl.engineer_id
             WHERE cl.tenant_id = NEW.tenant_id
               AND cl.tx_batch_id = NEW.tx_batch_id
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
                    'GL005',
                    'EntitlementMismatchError',
                    NEW.tenant_id,
                    NEW.tx_batch_id,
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
                            v_row.engineer_id,
                            v_matched_tag,
                            v_expected_rc,
                            CASE
                                WHEN v_expected_rc = 'INTERCEPTED_SALARIED_HOURS' THEN 'loaded_hourly_cost'
                                ELSE 'external_rate_card'
                            END,
                            COALESCE(v_row.realization_class, 'NULL')
                        )
                    )
                );
            END IF;
        END LOOP;
    END IF;

    -- 5b4. DEFECT-2026-017: Chronological PREPAID_BLOCK pool exhaustion before VARIATION overrun
    IF v_has_prepaid_var THEN
        FOR v_row IN
            SELECT cl.agreement_id,
                   cl.event_id,
                   we.service_timestamp,
                   t.timezone_iana,
                   a.prepaid_hours_cap,
                   a.prepaid_reset_cadence,
                   COALESCE(
                       SUM(cl.debit_hours) FILTER (WHERE cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'),
                       0.00
                   ) AS ev_var_hours,
                   COALESCE(
                       SUM(cl.debit_hours) FILTER (WHERE cl.bucket = 'PREPAID_BLOCK_BURNDOWN'),
                       0.00
                   ) AS ev_prepaid_hours,
                   min(cl.entry_id) AS first_entry
              FROM graphlode.conservation_ledger cl
              JOIN graphlode.work_events we
                ON we.tenant_id = cl.tenant_id
               AND we.event_id = cl.event_id
              JOIN graphlode.agreements a
                ON a.tenant_id = cl.tenant_id
               AND a.agreement_id = cl.agreement_id
              JOIN graphlode.tenants t
                ON t.tenant_id = cl.tenant_id
             WHERE cl.tenant_id = NEW.tenant_id
               AND cl.tx_batch_id = NEW.tx_batch_id
               AND a.archetype = 'PREPAID_BLOCK'
               AND a.prepaid_hours_cap > 0.00
               AND cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'PREPAID_BLOCK_BURNDOWN')
               AND cl.debit_hours > 0
             GROUP BY cl.agreement_id,
                      cl.event_id,
                      we.service_timestamp,
                      t.timezone_iana,
                      a.prepaid_hours_cap,
                      a.prepaid_reset_cadence
            HAVING COALESCE(
                       SUM(cl.debit_hours) FILTER (WHERE cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'),
                       0.00
                   ) > 0.00
             ORDER BY we.service_timestamp ASC, min(cl.entry_id) ASC
        LOOP
            IF v_row.prepaid_reset_cadence = 'MONTHLY' THEN
                v_period_start := pg_catalog.date_trunc(
                    'month',
                    v_row.service_timestamp AT TIME ZONE v_row.timezone_iana
                ) AT TIME ZONE v_row.timezone_iana;
                v_period_end := (
                    pg_catalog.date_trunc(
                        'month',
                        v_row.service_timestamp AT TIME ZONE v_row.timezone_iana
                    ) + INTERVAL '1 month'
                ) AT TIME ZONE v_row.timezone_iana;
                SELECT COALESCE(SUM(cl2.debit_hours - cl2.credit_hours), 0.00)
                  INTO v_prior_prepaid
                  FROM graphlode.conservation_ledger cl2
                  JOIN graphlode.work_events we2
                    ON we2.tenant_id = cl2.tenant_id
                   AND we2.event_id = cl2.event_id
                 WHERE cl2.tenant_id = NEW.tenant_id
                   AND cl2.agreement_id = v_row.agreement_id
                   AND cl2.bucket = 'PREPAID_BLOCK_BURNDOWN'
                   AND cl2.tx_batch_id <> NEW.tx_batch_id
                   AND we2.service_timestamp >= v_period_start
                   AND we2.service_timestamp < v_period_end;

                SELECT COALESCE(SUM(cl3.debit_hours), 0.00)
                  INTO v_batch_prepaid
                  FROM graphlode.conservation_ledger cl3
                  JOIN graphlode.work_events we3
                    ON we3.tenant_id = cl3.tenant_id
                   AND we3.event_id = cl3.event_id
                 WHERE cl3.tenant_id = NEW.tenant_id
                   AND cl3.tx_batch_id = NEW.tx_batch_id
                   AND cl3.agreement_id = v_row.agreement_id
                   AND cl3.bucket = 'PREPAID_BLOCK_BURNDOWN'
                   AND cl3.debit_hours > 0
                   AND we3.service_timestamp >= v_period_start
                   AND we3.service_timestamp < v_period_end;
            ELSE
                SELECT COALESCE(SUM(cl2.debit_hours - cl2.credit_hours), 0.00)
                  INTO v_prior_prepaid
                  FROM graphlode.conservation_ledger cl2
                 WHERE cl2.tenant_id = NEW.tenant_id
                   AND cl2.agreement_id = v_row.agreement_id
                   AND cl2.bucket = 'PREPAID_BLOCK_BURNDOWN'
                   AND cl2.tx_batch_id <> NEW.tx_batch_id;

                SELECT COALESCE(SUM(cl3.debit_hours), 0.00)
                  INTO v_batch_prepaid
                  FROM graphlode.conservation_ledger cl3
                 WHERE cl3.tenant_id = NEW.tenant_id
                   AND cl3.tx_batch_id = NEW.tx_batch_id
                   AND cl3.agreement_id = v_row.agreement_id
                   AND cl3.bucket = 'PREPAID_BLOCK_BURNDOWN'
                   AND cl3.debit_hours > 0;
            END IF;

            v_rem_pool := GREATEST(0.00, v_row.prepaid_hours_cap - GREATEST(0.00, v_prior_prepaid));
            IF v_rem_pool > 0.00 AND v_batch_prepaid < v_rem_pool THEN
                v_ev_tot_hrs := v_row.ev_prepaid_hours + v_row.ev_var_hours;
                PERFORM graphlode.raise_gl_error(
                    'GL005',
                    'EntitlementMismatchError',
                    NEW.tenant_id,
                    NEW.tx_batch_id,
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

    -- 5c. Server-authoritative economic_value check on non-monetized rows & monetized forward debits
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
           AND (
               cl.bucket = 'ENGINEER_CAPACITY_SOURCE'
               OR (
                   cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                   AND cl.realization_class IS NULL
               )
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
               AND cl.credit_hours > 0
               AND (
                   cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                   OR (
                       cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                       AND cl.realization_class IS NOT NULL
                   )
               )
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

    -- 5e. Cumulative event timesheet_entry hours ceiling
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

    -- 6. GL006: BlockHoursExhaustedError (period-scoped by prepaid_reset_cadence)
    IF v_has_prepaid THEN
        FOR v_prepaid_rec IN
            SELECT cl.agreement_id,
                   a.prepaid_hours_cap,
                   a.prepaid_reset_cadence,
                   t.timezone_iana,
                   CASE
                       WHEN a.prepaid_reset_cadence = 'MONTHLY'
                           THEN pg_catalog.date_trunc('month', we.service_timestamp AT TIME ZONE t.timezone_iana)
                       ELSE TIMESTAMP '1970-01-01 00:00:00'
                   END AS period_local_start,
                   min(cl.entry_id) AS first_entry
              FROM graphlode.conservation_ledger cl
              JOIN graphlode.work_events we
                ON we.tenant_id = cl.tenant_id
               AND we.event_id = cl.event_id
              JOIN graphlode.agreements a
                ON a.tenant_id = cl.tenant_id
               AND a.agreement_id = cl.agreement_id
              JOIN graphlode.tenants t
                ON t.tenant_id = cl.tenant_id
             WHERE cl.tenant_id = NEW.tenant_id
               AND cl.tx_batch_id = NEW.tx_batch_id
               AND cl.bucket = 'PREPAID_BLOCK_BURNDOWN'
             GROUP BY cl.agreement_id,
                      a.prepaid_hours_cap,
                      a.prepaid_reset_cadence,
                      t.timezone_iana,
                      CASE
                          WHEN a.prepaid_reset_cadence = 'MONTHLY'
                              THEN pg_catalog.date_trunc('month', we.service_timestamp AT TIME ZONE t.timezone_iana)
                          ELSE TIMESTAMP '1970-01-01 00:00:00'
                      END
             ORDER BY min(cl.entry_id) ASC
        LOOP
            v_prepaid_cap := v_prepaid_rec.prepaid_hours_cap;
            IF v_prepaid_rec.prepaid_reset_cadence = 'MONTHLY' THEN
                v_period_start := v_prepaid_rec.period_local_start AT TIME ZONE v_prepaid_rec.timezone_iana;
                v_period_end   := (v_prepaid_rec.period_local_start + INTERVAL '1 month') AT TIME ZONE v_prepaid_rec.timezone_iana;
                SELECT COALESCE(SUM(cl2.debit_hours - cl2.credit_hours), 0.00)
                  INTO v_net_burndown
                  FROM graphlode.conservation_ledger cl2
                  JOIN graphlode.work_events we2
                    ON we2.tenant_id = cl2.tenant_id
                   AND we2.event_id = cl2.event_id
                 WHERE cl2.tenant_id = NEW.tenant_id
                   AND cl2.agreement_id = v_prepaid_rec.agreement_id
                   AND cl2.bucket = 'PREPAID_BLOCK_BURNDOWN'
                   AND we2.service_timestamp >= v_period_start
                   AND we2.service_timestamp < v_period_end;
            ELSE
                SELECT COALESCE(SUM(cl2.debit_hours - cl2.credit_hours), 0.00)
                  INTO v_net_burndown
                  FROM graphlode.conservation_ledger cl2
                 WHERE cl2.tenant_id = NEW.tenant_id
                   AND cl2.agreement_id = v_prepaid_rec.agreement_id
                   AND cl2.bucket = 'PREPAID_BLOCK_BURNDOWN';
            END IF;

            IF v_net_burndown > v_prepaid_cap THEN
                PERFORM graphlode.raise_gl_error(
                    'GL006',
                    'BlockHoursExhaustedError',
                    NEW.tenant_id,
                    NEW.tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'agreement_id', v_prepaid_rec.agreement_id::TEXT,
                        'prepaid_reset_cadence', v_prepaid_rec.prepaid_reset_cadence,
                        'net_burndown_hours', v_net_burndown::NUMERIC(10,2)::TEXT,
                        'prepaid_hours_cap', v_prepaid_cap::NUMERIC(10,2)::TEXT,
                        'overrun_hours', (v_net_burndown - v_prepaid_cap)::NUMERIC(10,2)::TEXT
                    )
                );
            END IF;
        END LOOP;
    END IF;

    -- 7. GL010: Declarative SOP-SAVEPOINT Predicates (zero-overhead skip when tenant has 0 active predicates)
    IF v_has_forward AND EXISTS (
        SELECT 1
          FROM graphlode.tenant_sop_predicates sp0
         WHERE sp0.tenant_id = NEW.tenant_id
           AND sp0.status = 'SDM_SIGNED_OFF'
           AND sp0.signed_doc_sha256 IS NOT NULL
           AND sp0.signed_doc_sha256 = sp0.source_doc_sha256
    ) THEN
        FOR v_sop_leg IN
            SELECT cl.entry_id,
                   cl.event_id,
                   cl.agreement_id,
                   cl.engineer_id,
                   cl.bucket,
                   cl.realization_class,
                   cl.debit_hours,
                   cl.provenance_entity_uid,
                   we.external_event_ref,
                   we.priority_level,
                   we.escalation_tier,
                   we.urgency_protocol,
                   we.external_source_model,
                   we.service_timestamp,
                   we.ci_asset_refs,
                   COALESCE(we.custom_fields, '{}'::jsonb) AS custom_fields,
                   a.archetype,
                   a.external_agreement_ref,
                   a.prepaid_hours_cap,
                   a.prepaid_reset_cadence,
                   a.ruleset_status,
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
              JOIN graphlode.work_events we
                ON we.tenant_id = cl.tenant_id
               AND we.event_id = cl.event_id
              JOIN graphlode.agreements a
                ON a.tenant_id = cl.tenant_id
               AND a.agreement_id = cl.agreement_id
              JOIN graphlode.capacity_allocations ca
                ON ca.engineer_id = cl.engineer_id
             WHERE cl.tenant_id = NEW.tenant_id
               AND cl.tx_batch_id = NEW.tx_batch_id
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
                'service_timestamp', pg_catalog.to_char(
                    v_sop_leg.service_timestamp AT TIME ZONE 'UTC',
                    'YYYY-MM-DD"T"HH24:MI:SS"Z"'
                ),
                'rate_tier', graphlode.classify_rate_tier(NEW.tenant_id, v_sop_leg.service_timestamp),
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
                SELECT sp.predicate_id,
                       sp.agreement_id,
                       sp.sop_rule_code,
                       sp.condition_ast,
                       sp.effect,
                       sp.effect_params,
                       sp.remediation_hint
                  FROM graphlode.tenant_sop_predicates sp
                 WHERE sp.tenant_id = NEW.tenant_id
                   AND sp.status = 'SDM_SIGNED_OFF'
                   AND sp.signed_doc_sha256 IS NOT NULL
                   AND sp.signed_doc_sha256 = sp.source_doc_sha256
                   AND (sp.agreement_id IS NULL OR sp.agreement_id = v_sop_leg.agreement_id)
                   AND v_sop_leg.bucket = ANY(sp.applies_to_buckets)
                 ORDER BY sp.agreement_id NULLS LAST, sp.sop_rule_code ASC
            LOOP
                v_sop_matched := graphlode.eval_sop_condition_ast(
                    v_pred.condition_ast,
                    v_sop_leg.custom_fields,
                    v_we_ctx,
                    v_agr_ctx,
                    v_eng_ctx,
                    v_leg_ctx,
                    v_sop_leg.skill_tags,
                    v_sop_leg.service_timestamp,
                    0
                );
                IF NOT v_sop_matched THEN
                    CONTINUE;
                END IF;

                v_sop_violated := false;
                IF v_pred.effect = 'FORBID_BUCKET' THEN
                    v_sop_violated := true;

                ELSIF v_pred.effect = 'REQUIRE_BUCKET' THEN
                    v_req_bkt := NULLIF(
                        pg_catalog.btrim(
                            COALESCE(
                                v_pred.effect_params->>'required_bucket',
                                v_pred.effect_params->>'bucket',
                                ''
                            )
                        ),
                        ''
                    );
                    IF v_sop_leg.bucket IS DISTINCT FROM v_req_bkt THEN
                        v_sop_violated := true;
                    END IF;

                ELSIF v_pred.effect = 'REQUIRE_REALIZATION_CLASS' THEN
                    v_req_rc := NULLIF(
                        pg_catalog.btrim(
                            COALESCE(
                                v_pred.effect_params->>'required_realization_class',
                                v_pred.effect_params->>'realization_class',
                                ''
                            )
                        ),
                        ''
                    );
                    IF v_sop_leg.realization_class IS DISTINCT FROM v_req_rc THEN
                        v_sop_violated := true;
                    END IF;

                ELSIF v_pred.effect = 'REQUIRE_WAIVER_ENTITY' THEN
                    v_leg_is_valid_waiver := false;
                    IF v_sop_leg.provenance_entity_uid IS NOT NULL THEN
                        SELECT EXISTS (
                                   SELECT 1
                                     FROM graphlode.domain_entities dw
                                    WHERE dw.tenant_id = NEW.tenant_id
                                      AND dw.entity_uid = v_sop_leg.provenance_entity_uid
                                      AND dw.entity_type IN ('waiver', 'chatter_promise')
                                      AND dw.tx_superseded_at IS NULL
                                      AND COALESCE(dw.canonical_payload->'superseded', 'false'::jsonb) IS DISTINCT FROM 'true'::jsonb
                                      AND v_sop_leg.service_timestamp <@ dw.valid_window
                                      AND (dw.canonical_payload->'author_is_internal_staff') = 'true'::jsonb
                                      AND (
                                          NULLIF(dw.canonical_payload->>'external_agreement_ref', '') IS NULL
                                          OR NULLIF(dw.canonical_payload->>'external_agreement_ref', '') = v_sop_leg.external_agreement_ref
                                      )
                                      AND (
                                          COALESCE(dw.canonical_payload->'applies_to_agreement', 'false'::jsonb) IS DISTINCT FROM 'true'::jsonb
                                          OR NULLIF(dw.canonical_payload->>'external_agreement_ref', '') = v_sop_leg.external_agreement_ref
                                      )
                                      AND (
                                          (
                                              (
                                                  COALESCE(dw.canonical_payload->'applies_to_agreement', 'false'::jsonb) = 'true'::jsonb
                                                  OR (
                                                      NULLIF(dw.canonical_payload->>'event_id', '') IS NULL
                                                      AND NULLIF(dw.canonical_payload->>'external_event_ref', '') IS NULL
                                                  )
                                              )
                                              AND dw.canonical_payload->>'external_agreement_ref' = v_sop_leg.external_agreement_ref
                                          )
                                          OR (
                                              (
                                                  NULLIF(dw.canonical_payload->>'event_id', '') IS NOT NULL
                                                  OR NULLIF(dw.canonical_payload->>'external_event_ref', '') IS NOT NULL
                                              )
                                              AND (
                                                  NULLIF(dw.canonical_payload->>'event_id', '') IS NULL
                                                  OR dw.canonical_payload->>'event_id' = v_sop_leg.event_id::TEXT
                                              )
                                              AND (
                                                  NULLIF(dw.canonical_payload->>'external_event_ref', '') IS NULL
                                                  OR (
                                                      dw.canonical_payload->>'external_event_ref' = v_sop_leg.external_event_ref
                                                      AND (
                                                          NULLIF(dw.canonical_payload->>'external_source_model', '') IS NULL
                                                          OR dw.canonical_payload->>'external_source_model' = v_sop_leg.external_source_model
                                                      )
                                                  )
                                              )
                                          )
                                      )
                               )
                          INTO v_leg_is_valid_waiver;
                    END IF;
                    IF NOT v_leg_is_valid_waiver THEN
                        v_sop_violated := true;
                    END IF;

                ELSIF v_pred.effect = 'CAP_DEBIT_HOURS' THEN
                    v_cap_max := pg_catalog.btrim(
                        COALESCE(
                            v_pred.effect_params->>'max_debit_hours',
                            v_pred.effect_params->>'max_hours',
                            '0'
                        )
                    )::NUMERIC(10,2);
                    SELECT COALESCE(SUM(cl_c.debit_hours - cl_c.credit_hours), 0.00)
                      INTO v_bucket_net_hrs
                      FROM graphlode.conservation_ledger cl_c
                     WHERE cl_c.tenant_id = NEW.tenant_id
                       AND cl_c.event_id = v_sop_leg.event_id
                       AND cl_c.agreement_id = v_sop_leg.agreement_id
                       AND cl_c.bucket = v_sop_leg.bucket;
                    IF v_bucket_net_hrs > v_cap_max THEN
                        v_sop_violated := true;
                    END IF;
                END IF;

                IF v_sop_violated THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL010',
                        'SopPolicyViolationError',
                        NEW.tenant_id,
                        NEW.tx_batch_id,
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
    END IF;

    PERFORM pg_catalog.set_config('graphlode._verified_batch_key', v_cache_key, true);
    RETURN NULL;
END;
$$;

-- ============================================================================
-- 7. Update verify_chain_integrity (preserve 0.00 audit for NULL realization_class & source)
-- ============================================================================

CREATE OR REPLACE FUNCTION graphlode.verify_chain_integrity(p_tenant_id TEXT)
RETURNS TABLE (
    valid            BOOLEAN,
    checked_rows     BIGINT,
    first_broken_seq BIGINT,
    expected_hash    CHAR(64),
    actual_hash      CHAR(64)
)
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_session_tid       TEXT;
    v_total             BIGINT;
    v_idx               BIGINT := 0;
    v_running_prev_hash CHAR(64) := pg_catalog.repeat('0', 64);
    v_payload           TEXT;
    v_computed_hash     TEXT;
    v_bad_seq           BIGINT;
    v_bad_hash          CHAR(64);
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

    SELECT bad.first_seq, cl_row.row_hash
      INTO v_bad_seq, v_bad_hash
      FROM (
          SELECT cl.tx_batch_id,
                 min(cl.tenant_seq) AS first_seq
            FROM graphlode.conservation_ledger cl
           WHERE cl.tenant_id = p_tenant_id
           GROUP BY cl.tx_batch_id
          HAVING count(*) < 2
              OR COALESCE(SUM(cl.debit_hours), 0.00) <> COALESCE(SUM(cl.credit_hours), 0.00)
              OR COALESCE(
                     bool_or(
                         (
                             cl.bucket = 'ENGINEER_CAPACITY_SOURCE'
                             OR (
                                 cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                                 AND cl.realization_class IS NULL
                             )
                         )
                         AND cl.economic_value <> 0.00
                     ),
                     false
                 )
           ORDER BY min(cl.tenant_seq) ASC
           LIMIT 1
      ) bad
      JOIN graphlode.conservation_ledger cl_row
        ON cl_row.tenant_id = p_tenant_id
       AND cl_row.tenant_seq = bad.first_seq
     LIMIT 1;

    IF FOUND THEN
        RETURN QUERY SELECT
            false,
            v_total,
            v_bad_seq,
            NULL::CHAR(64),
            v_bad_hash;
        RETURN;
    END IF;

    RETURN QUERY SELECT true, v_total, NULL::BIGINT, NULL::CHAR(64), NULL::CHAR(64);
END;
$$;

REVOKE ALL ON FUNCTION graphlode.verify_chain_integrity(TEXT) FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.verify_chain_integrity(TEXT) TO graphlode_app;

-- ============================================================================
-- 8. Update probe_candidate_batches (handle monetized B1 covered/prepaid neutralization cleanly)
-- ============================================================================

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
                   AND cl.realization_class IS NULL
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
                   AND (
                       cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                       OR (
                           cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                           AND cl.realization_class IS NOT NULL
                       )
                   )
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
                               sub.event_id::TEXT,
                               pg_catalog.jsonb_build_object(
                                   'hours', sub.tot_hrs::NUMERIC(10,2)::TEXT,
                                   'engineer_id', v_eff_eng,
                                   'realization_class', sub.rc
                               )
                           ),
                           '{}'::jsonb
                       )
                  INTO v_neutral_prepaid
                  FROM (
                      SELECT cl.event_id,
                             SUM(cl.credit_hours) AS tot_hrs,
                             MAX(cl.realization_class) AS rc
                        FROM graphlode.conservation_ledger cl
                       WHERE cl.tenant_id = v_session_tid
                         AND cl.tx_batch_id = v_neutral_batch
                         AND cl.bucket = 'PREPAID_BLOCK_BURNDOWN'
                         AND cl.credit_hours > 0.00
                       GROUP BY cl.event_id
                  ) sub;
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
                    v_leg_rclass      := NULL;

                    FOR v_unrev_rec IN
                        SELECT cl.agreement_id,
                               cl.bucket,
                               SUM(cl.debit_hours - cl.credit_hours) AS net_hrs
                          FROM graphlode.conservation_ledger cl
                         WHERE cl.tenant_id = v_session_tid
                           AND cl.event_id = v_event_id
                           AND cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                           AND cl.realization_class IS NULL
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
                           AND (
                               cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                               OR (
                                   cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                                   AND cl.realization_class IS NOT NULL
                               )
                           )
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
                            IF v_unrev_rec.bucket = 'PREPAID_BLOCK_BURNDOWN'
                               AND v_unrev_rec.agreement_id = v_agreement_id
                            THEN
                                v_ev_prepaid_hrs := v_ev_prepaid_hrs + v_unrev_rec.hrs;
                                IF v_unrev_rec.realization_class IS NOT NULL THEN
                                    v_leg_rclass := v_unrev_rec.realization_class;
                                END IF;
                            END IF;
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
                                    'engineer_id', v_base_eng,
                                    'realization_class', v_leg_rclass
                                )
                            );
                        END IF;
                        v_leg_rclass := NULL;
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
                    v_leg_rclass := NULLIF(
                        COALESCE(v_neutral_prepaid->(v_event_id::TEXT)->>'realization_class', ''),
                        ''
                    );
                    IF v_leg_rclass IS NOT NULL AND NOT EXISTS (
                        SELECT 1
                          FROM graphlode.agreements a_rest
                         WHERE a_rest.tenant_id = v_session_tid
                           AND a_rest.agreement_id = v_agreement_id
                           AND a_rest.b1_value_covered_delivery IS TRUE
                    ) THEN
                        v_leg_rclass := NULL;
                    END IF;
                    IF v_ev_prepaid_hrs > 0.00 THEN
                        v_restore_batch := pg_catalog.gen_random_uuid();
                        v_leg_val := CASE
                            WHEN v_leg_rclass IS NOT NULL THEN
                                graphlode.compute_expected_ledger_economic_value(
                                    v_session_tid,
                                    v_event_id,
                                    v_agreement_id,
                                    v_eff_eng,
                                    'PREPAID_BLOCK_BURNDOWN',
                                    v_leg_rclass,
                                    v_ev_prepaid_hrs,
                                    0.00,
                                    NULL
                                )
                            ELSE 0.00
                        END;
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
                                v_eff_eng, 'PREPAID_BLOCK_BURNDOWN', v_leg_rclass, v_ev_prepaid_hrs, 0.00,
                                v_leg_val, NULL, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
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

-- ============================================================================
-- 9. Update deprovision_tenant_graph to purge tenant_sop_predicates cleanly
-- ============================================================================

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

    DELETE FROM graphlode_ops.triage_queue        WHERE tenant_id = p_tenant_id;
    DELETE FROM graphlode_ops.sync_cursors        WHERE tenant_id = p_tenant_id;
    DELETE FROM graphlode_ops.outbox_queue        WHERE tenant_id = p_tenant_id;
    DELETE FROM graphlode.tenant_sop_predicates   WHERE tenant_id = p_tenant_id;
    DELETE FROM graphlode.conservation_ledger     WHERE tenant_id = p_tenant_id;
    DELETE FROM graphlode.work_events             WHERE tenant_id = p_tenant_id;
    DELETE FROM graphlode.domain_entities         WHERE tenant_id = p_tenant_id;
    UPDATE graphlode.agreements SET supersedes_agreement_id = NULL WHERE tenant_id = p_tenant_id;
    DELETE FROM graphlode.agreements              WHERE tenant_id = p_tenant_id;
    DELETE FROM graphlode.tenants                 WHERE tenant_id = p_tenant_id;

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
