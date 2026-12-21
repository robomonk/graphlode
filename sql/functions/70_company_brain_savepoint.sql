-- sql/functions/70_company_brain_savepoint.sql
-- Repeatable module (auto-discovered by `graphlode.db.migrate.discover_function_modules()`):
--   1. Full-precision safe numeric parser (`try_parse_numeric`, zero silent NUMERIC(14,2) overflow)
--   2. Closed-AST JSONB validator (`validate_brain_ast_predicate`, STABLE, zero dynamic EXECUTE)
--   3. Lifecycle & sign-off triggers on `mined_rules`, `process_maps`, and `evidence_docs` (`GL010`)
--   4. Server-sealed per-tenant SHA-256 hash chain + length-prefixed preimage + `ERRCODE 55000`
--      immutability on `audit_trail` + dedicated Domain-3 `audit_checkpoints`
--   5. Fail-closed SAVEPOINT verifiers: `sp_verify_payload`, `sp_verify_data_access`,
--      `sp_verify_workflow_transition`, plus `verify_brain_audit_chain` & `_tail`.

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, graphlode_brain, extensions;
SET LOCAL ROLE graphlode_owner;

-- ============================================================================
-- 1. Safe full-precision numeric parser (zero silent overflow/rounding; rejects NaN/Inf)
-- ============================================================================
CREATE OR REPLACE FUNCTION graphlode_brain.try_parse_numeric(p_val TEXT)
RETURNS NUMERIC
LANGUAGE plpgsql
IMMUTABLE
SET search_path = pg_catalog
AS $$
DECLARE
    v_clean TEXT;
    v_num   NUMERIC;
BEGIN
    IF p_val IS NULL THEN
        RETURN NULL;
    END IF;
    v_clean := pg_catalog.btrim(p_val);
    IF pg_catalog.length(v_clean) = 0 OR pg_catalog.length(v_clean) > 64 THEN
        RETURN NULL;
    END IF;
    IF v_clean !~ '^[+-]?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]{1,2})?$' THEN
        RETURN NULL;
    END IF;
    v_num := v_clean::NUMERIC;
    IF v_num = 'NaN'::NUMERIC OR v_num = 'Infinity'::NUMERIC OR v_num = '-Infinity'::NUMERIC THEN
        RETURN NULL;
    END IF;
    RETURN v_num;
EXCEPTION WHEN OTHERS THEN
    RETURN NULL;
END;
$$;

-- ============================================================================
-- 2. Closed-AST JSONB Validator (STABLE, zero dynamic EXECUTE; depth <= 6, nodes <= 64)
-- ============================================================================
CREATE OR REPLACE FUNCTION graphlode_brain.validate_brain_ast_predicate(
    p_rule_kind TEXT,
    p_ast       JSONB,
    p_depth     INTEGER DEFAULT 0
)
RETURNS INTEGER
LANGUAGE plpgsql
STABLE
SET search_path = pg_catalog, graphlode, graphlode_brain
AS $$
DECLARE
    v_op       TEXT;
    v_nodes    INTEGER := 1;
    v_child    JSONB;
    v_elem     JSONB;
    v_tier     JSONB;
    v_num      NUMERIC;
    v_tier_min NUMERIC;
    v_tier_max NUMERIC;
    v_cmp      TEXT;
    v_basis    TEXT;
    v_age_txt  TEXT;
    v_age_int  INTEGER;
    v_tid      TEXT := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
BEGIN
    IF p_depth > 6 THEN
        PERFORM graphlode.raise_gl_error(
            'GL010', 'SopPolicyViolationError', v_tid, NULL,
            pg_catalog.jsonb_build_object(
                'error_code', 'GL010',
                'reason', 'brain_ast_max_depth_exceeded',
                'max_depth', 6,
                'remediation_hint', 'Simplify ast_predicate so nesting depth does not exceed 6.'
            )
        );
    END IF;

    IF p_ast IS NULL OR pg_catalog.jsonb_typeof(p_ast) <> 'object' THEN
        PERFORM graphlode.raise_gl_error(
            'GL010', 'SopPolicyViolationError', v_tid, NULL,
            pg_catalog.jsonb_build_object(
                'error_code', 'GL010',
                'reason', 'brain_ast_must_be_object',
                'remediation_hint', 'ast_predicate must be a JSON object with a valid op field.'
            )
        );
    END IF;

    v_op := COALESCE(p_ast->>'op', '');

    IF v_op IN ('and', 'or') THEN
        IF p_rule_kind <> 'MUTATION_GUARD' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_rule_kind_mismatch', 'op', v_op)
            );
        END IF;
        IF pg_catalog.jsonb_typeof(p_ast->'clauses') <> 'array'
           OR pg_catalog.jsonb_array_length(p_ast->'clauses') NOT BETWEEN 1 AND 16 THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'reason', 'brain_ast_invalid_boolean_clauses',
                    'op', v_op,
                    'remediation_hint', 'Boolean and/or operators require 1..16 clauses.'
                )
            );
        END IF;
        FOR v_child IN SELECT * FROM pg_catalog.jsonb_array_elements(p_ast->'clauses')
        LOOP
            v_nodes := v_nodes + graphlode_brain.validate_brain_ast_predicate(p_rule_kind, v_child, p_depth + 1);
            IF v_nodes > 64 THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'reason', 'brain_ast_max_nodes_exceeded',
                        'max_nodes', 64,
                        'remediation_hint', 'Reduce ast_predicate size to at most 64 nodes.'
                    )
                );
            END IF;
        END LOOP;
        RETURN v_nodes;

    ELSIF v_op = 'not' THEN
        IF p_rule_kind <> 'MUTATION_GUARD' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_rule_kind_mismatch', 'op', v_op)
            );
        END IF;
        v_nodes := v_nodes + graphlode_brain.validate_brain_ast_predicate(p_rule_kind, p_ast->'clause', p_depth + 1);
        IF v_nodes > 64 THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_max_nodes_exceeded')
            );
        END IF;
        RETURN v_nodes;

    ELSIF v_op = 'field_cmp' THEN
        v_cmp := COALESCE(p_ast->>'cmp', '');
        IF p_rule_kind <> 'MUTATION_GUARD'
           OR pg_catalog.jsonb_typeof(p_ast->'path') <> 'array'
           OR pg_catalog.jsonb_array_length(p_ast->'path') NOT BETWEEN 1 AND 16
           OR v_cmp NOT IN ('eq', 'ne', 'gt', 'gte', 'lt', 'lte', 'in')
           OR NOT (p_ast ? 'value') THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'reason', 'brain_ast_invalid_field_cmp',
                    'remediation_hint', 'field_cmp requires MUTATION_GUARD, path[1..16], valid cmp, and value.'
                )
            );
        END IF;
        FOR v_elem IN SELECT * FROM pg_catalog.jsonb_array_elements(p_ast->'path')
        LOOP
            IF pg_catalog.jsonb_typeof(v_elem) <> 'string'
               OR pg_catalog.length(pg_catalog.btrim(v_elem #>> '{}')) = 0 THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_invalid_path_element')
                );
            END IF;
        END LOOP;
        IF v_cmp IN ('gt', 'gte', 'lt', 'lte')
           AND graphlode_brain.try_parse_numeric(p_ast->>'value') IS NULL THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_non_numeric_threshold')
            );
        END IF;
        IF v_cmp = 'in'
           AND (pg_catalog.jsonb_typeof(p_ast->'value') <> 'array'
                OR pg_catalog.jsonb_array_length(p_ast->'value') NOT BETWEEN 1 AND 64) THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_in_requires_bounded_array')
            );
        END IF;
        RETURN 1;

    ELSIF v_op = 'tiered_cap' THEN
        v_basis := COALESCE(p_ast->>'basis', '');
        v_num   := graphlode_brain.try_parse_numeric(p_ast->>'base_max');
        IF p_rule_kind <> 'MUTATION_GUARD'
           OR NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'collection_path', '')), '') IS NULL
           OR NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'group_by', '')), '') IS NULL
           OR v_basis NOT IN ('quantity', 'line_total')
           OR NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'value_field', '')), '') IS NULL
           OR v_num IS NULL OR v_num < 0
           OR ((p_ast->>'value_field') = 'discount_pct' AND v_num > 100)
           OR (p_ast ? 'cross_check_catalog_list_price'
               AND pg_catalog.jsonb_typeof(p_ast->'cross_check_catalog_list_price') <> 'boolean')
           OR pg_catalog.jsonb_typeof(p_ast->'tiers') <> 'array'
           OR pg_catalog.jsonb_array_length(p_ast->'tiers') > 32 THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'reason', 'brain_ast_invalid_tiered_cap',
                    'remediation_hint', 'tiered_cap requires valid MUTATION_GUARD fields, boolean list-price flag, and <=32 tiers.'
                )
            );
        END IF;
        FOR v_tier IN SELECT * FROM pg_catalog.jsonb_array_elements(p_ast->'tiers')
        LOOP
            v_tier_min := graphlode_brain.try_parse_numeric(v_tier->>'min_value');
            v_tier_max := graphlode_brain.try_parse_numeric(v_tier->>'max_allowed');
            IF pg_catalog.jsonb_typeof(v_tier) <> 'object'
               OR v_tier_min IS NULL OR v_tier_max IS NULL
               OR v_tier_min < 0 OR v_tier_max < 0
               OR ((p_ast->>'value_field') = 'discount_pct' AND v_tier_max > 100) THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_invalid_tier_entry')
                );
            END IF;
        END LOOP;
        RETURN 1;

    ELSIF v_op = 'collection_requires' THEN
        IF p_rule_kind <> 'MUTATION_GUARD'
           OR NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'collection_path', '')), '') IS NULL
           OR NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'id_field', '')), '') IS NULL
           OR NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'anchor_id', '')), '') IS NULL
           OR pg_catalog.jsonb_typeof(p_ast->'required_ids') <> 'array'
           OR pg_catalog.jsonb_array_length(p_ast->'required_ids') NOT BETWEEN 1 AND 64 THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_invalid_collection_requires')
            );
        END IF;
        FOR v_elem IN SELECT * FROM pg_catalog.jsonb_array_elements(p_ast->'required_ids')
        LOOP
            IF pg_catalog.jsonb_typeof(v_elem) <> 'string'
               OR pg_catalog.length(pg_catalog.btrim(v_elem #>> '{}')) = 0 THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_invalid_required_id')
                );
            END IF;
        END LOOP;
        RETURN 1;

    ELSIF v_op = 'collection_forbids_pair' THEN
        IF p_rule_kind <> 'MUTATION_GUARD'
           OR NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'collection_path', '')), '') IS NULL
           OR NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'id_field', '')), '') IS NULL
           OR NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'item_a_id', '')), '') IS NULL
           OR NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'item_b_id', '')), '') IS NULL
           OR pg_catalog.btrim(p_ast->>'item_a_id') = pg_catalog.btrim(p_ast->>'item_b_id') THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_invalid_collection_forbids_pair')
            );
        END IF;
        RETURN 1;

    ELSIF v_op = 'collection_qty_cap' THEN
        v_num := graphlode_brain.try_parse_numeric(p_ast->>'max_qty');
        IF p_rule_kind <> 'MUTATION_GUARD'
           OR NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'collection_path', '')), '') IS NULL
           OR NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'id_field', '')), '') IS NULL
           OR NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'target_id', '')), '') IS NULL
           OR NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'qty_field', '')), '') IS NULL
           OR v_num IS NULL OR v_num <= 0 THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_invalid_collection_qty_cap')
            );
        END IF;
        RETURN 1;

    ELSIF v_op = 'approval_gate' THEN
        v_num := graphlode_brain.try_parse_numeric(p_ast->>'threshold');
        IF p_rule_kind <> 'MUTATION_GUARD'
           OR pg_catalog.jsonb_typeof(p_ast->'metric_path') <> 'array'
           OR pg_catalog.jsonb_array_length(p_ast->'metric_path') NOT BETWEEN 1 AND 16
           OR COALESCE(p_ast->>'cmp', '') NOT IN ('gt', 'gte')
           OR v_num IS NULL OR v_num < 0
           OR pg_catalog.jsonb_typeof(p_ast->'required_approver_roles') <> 'array'
           OR pg_catalog.jsonb_array_length(p_ast->'required_approver_roles') NOT BETWEEN 1 AND 32 THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_invalid_approval_gate')
            );
        END IF;
        FOR v_elem IN SELECT * FROM pg_catalog.jsonb_array_elements(p_ast->'metric_path')
        LOOP
            IF pg_catalog.jsonb_typeof(v_elem) <> 'string'
               OR pg_catalog.length(pg_catalog.btrim(v_elem #>> '{}')) = 0 THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_invalid_metric_path')
                );
            END IF;
        END LOOP;
        FOR v_elem IN SELECT * FROM pg_catalog.jsonb_array_elements(p_ast->'required_approver_roles')
        LOOP
            IF pg_catalog.jsonb_typeof(v_elem) <> 'string'
               OR pg_catalog.length(pg_catalog.btrim(v_elem #>> '{}')) = 0 THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_invalid_approver_role')
                );
            END IF;
        END LOOP;
        RETURN 1;

    ELSIF v_op = 'waiver_policy' THEN
        IF p_depth > 0
           OR p_rule_kind <> 'MUTATION_GUARD'
           OR pg_catalog.jsonb_typeof(p_ast->'target_rule_tags') <> 'array'
           OR pg_catalog.jsonb_array_length(p_ast->'target_rule_tags') NOT BETWEEN 1 AND 32
           OR pg_catalog.jsonb_typeof(p_ast->'require_internal_staff') <> 'boolean'
           OR (p_ast->'require_internal_staff') <> 'true'::jsonb THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'reason', 'brain_ast_invalid_waiver_policy',
                    'remediation_hint', 'Root waiver_policy requires MUTATION_GUARD, 1..32 target_rule_tags[], and require_internal_staff=true.'
                )
            );
        END IF;
        IF p_ast ? 'max_age_days' AND pg_catalog.jsonb_typeof(p_ast->'max_age_days') <> 'null' THEN
            v_age_txt := COALESCE(p_ast->>'max_age_days', '');
            IF pg_catalog.jsonb_typeof(p_ast->'max_age_days') <> 'number'
               OR v_age_txt !~ '^[0-9]{1,4}$' THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_invalid_waiver_max_age_days')
                );
            END IF;
            v_age_int := v_age_txt::INTEGER;
            IF v_age_int < 1 OR v_age_int > 3650 THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_invalid_waiver_max_age_days')
                );
            END IF;
        END IF;
        IF p_ast ? 'allowed_doc_types' AND pg_catalog.jsonb_typeof(p_ast->'allowed_doc_types') <> 'null' THEN
            IF pg_catalog.jsonb_typeof(p_ast->'allowed_doc_types') <> 'array'
               OR pg_catalog.jsonb_array_length(p_ast->'allowed_doc_types') NOT BETWEEN 1 AND 16 THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_invalid_waiver_doc_types')
                );
            END IF;
        END IF;
        RETURN 1;

    ELSIF v_op = 'workflow_stage_check' THEN
        v_num := graphlode_brain.try_parse_numeric(p_ast->>'min_log_odds_margin');
        IF p_depth > 0
           OR p_rule_kind <> 'WORKFLOW_GUARD'
           OR NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'process_id', '')), '') IS NULL
           OR v_num IS NULL OR v_num < 0 THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_invalid_workflow_stage_check')
            );
        END IF;
        RETURN 1;

    ELSIF v_op = 'access_scope_check' THEN
        IF p_depth > 0
           OR p_rule_kind <> 'ACCESS_GUARD'
           OR pg_catalog.jsonb_typeof(p_ast->'external_roles') <> 'array'
           OR pg_catalog.jsonb_array_length(p_ast->'external_roles') > 32
           OR pg_catalog.jsonb_typeof(p_ast->'blocked_node_types') <> 'array'
           OR pg_catalog.jsonb_array_length(p_ast->'blocked_node_types') > 64
           OR (p_ast ? 'enforce_internal_doc_flag'
               AND pg_catalog.jsonb_typeof(p_ast->'enforce_internal_doc_flag') <> 'boolean') THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_ast_invalid_access_scope_check')
            );
        END IF;
        RETURN 1;

    ELSE
        PERFORM graphlode.raise_gl_error(
            'GL010', 'SopPolicyViolationError', v_tid, NULL,
            pg_catalog.jsonb_build_object(
                'error_code', 'GL010',
                'reason', 'brain_ast_unknown_operator',
                'op', v_op,
                'remediation_hint', 'Use only operators from the closed Company Brain AST catalog.'
            )
        );
    END IF;

    RETURN v_nodes;
END;
$$;

-- ============================================================================
-- 3. Lifecycle & Sign-Off Gate Triggers (`mined_rules`, `process_maps`, `evidence_docs`)
-- ============================================================================
CREATE OR REPLACE FUNCTION graphlode_brain.trg_validate_mined_rule()
RETURNS TRIGGER
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode, graphlode_brain
AS $$
DECLARE
    v_root_op TEXT;
BEGIN
    PERFORM graphlode_brain.validate_brain_ast_predicate(NEW.rule_kind, NEW.ast_predicate, 0);
    v_root_op := COALESCE(NEW.ast_predicate->>'op', '');

    -- Enforce exact coupling between severity='WAIVER' and root op='waiver_policy'
    IF (NEW.severity = 'WAIVER') <> (v_root_op = 'waiver_policy') THEN
        PERFORM graphlode.raise_gl_error(
            'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
            pg_catalog.jsonb_build_object(
                'error_code', 'GL010',
                'rule_id', NEW.rule_id,
                'reason', 'waiver_severity_op_mismatch',
                'remediation_hint', 'severity=WAIVER is valid iff root ast_predicate.op=waiver_policy.'
            )
        );
    END IF;

    IF TG_OP = 'INSERT' THEN
        IF NEW.status = 'CUSTOMER_APPROVED' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'rule_id', NEW.rule_id,
                    'reason', 'direct_approval_insert_forbidden',
                    'remediation_hint', 'Insert mined rules as DRAFT and promote via audited customer sign-off.'
                )
            );
        END IF;
        NEW.approved_by := NULL;
        NEW.approved_at := NULL;
    ELSIF TG_OP = 'UPDATE' THEN
        IF OLD.status = 'CUSTOMER_REJECTED' AND NEW.status = 'CUSTOMER_APPROVED' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'rule_id', NEW.rule_id,
                    'reason', 'rejected_rule_requires_draft_reset',
                    'remediation_hint', 'Reset CUSTOMER_REJECTED rule to DRAFT before re-approving.'
                )
            );
        ELSIF OLD.status = 'CUSTOMER_APPROVED'
           AND NEW.status = 'CUSTOMER_APPROVED'
           AND (
               NEW.rule_kind IS DISTINCT FROM OLD.rule_kind
               OR NEW.rule_tag IS DISTINCT FROM OLD.rule_tag
               OR NEW.severity IS DISTINCT FROM OLD.severity
               OR NEW.ast_predicate IS DISTINCT FROM OLD.ast_predicate
               OR NEW.access_scope IS DISTINCT FROM OLD.access_scope
           )
        THEN
            NEW.status      := 'DRAFT';
            NEW.approved_by := NULL;
            NEW.approved_at := NULL;
        ELSIF OLD.status = 'CUSTOMER_APPROVED' AND NEW.status = 'CUSTOMER_APPROVED' THEN
            -- Non-material metadata/backtest update: preserve immutable approval stamp
            NEW.approved_by := OLD.approved_by;
            NEW.approved_at := OLD.approved_at;
        ELSIF NEW.status = 'CUSTOMER_APPROVED' THEN
            -- Block clearing an unresolved PROSE_VS_DATA_CONFLICT to NULL or using an unknown resolution
            IF OLD.prose_vs_data_conflict IS NOT NULL
               AND COALESCE(OLD.prose_vs_data_conflict->>'resolution_status', 'UNRESOLVED')
                   NOT IN ('ENFORCE_PROSE', 'ADOPT_EMPIRICAL', 'CUSTOM_OVERRIDE')
               AND NEW.prose_vs_data_conflict IS NULL THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'rule_id', NEW.rule_id,
                        'reason', 'unresolved_prose_vs_data_conflict_cleared',
                        'remediation_hint', 'Resolve PROSE_VS_DATA_CONFLICT with ENFORCE_PROSE, ADOPT_EMPIRICAL, or CUSTOM_OVERRIDE.'
                    )
                );
            END IF;
            IF NEW.prose_vs_data_conflict IS NOT NULL
               AND COALESCE(NEW.prose_vs_data_conflict->>'resolution_status', '')
                   NOT IN ('ENFORCE_PROSE', 'ADOPT_EMPIRICAL', 'CUSTOM_OVERRIDE') THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'rule_id', NEW.rule_id,
                        'reason', 'unresolved_prose_vs_data_conflict',
                        'remediation_hint', 'Select ENFORCE_PROSE, ADOPT_EMPIRICAL, or CUSTOM_OVERRIDE before approving.'
                    )
                );
            END IF;
            IF NULLIF(pg_catalog.btrim(COALESCE(NEW.approved_by, '')), '') IS NULL THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'rule_id', NEW.rule_id,
                        'reason', 'missing_approved_by',
                        'remediation_hint', 'CUSTOMER_APPROVED rules require non-empty server-derived approved_by.'
                    )
                );
            END IF;
            NEW.approved_by := pg_catalog.btrim(NEW.approved_by);
            NEW.approved_at := COALESCE(NEW.approved_at, now());
        ELSE
            NEW.approved_by := NULL;
            NEW.approved_at := NULL;
        END IF;
    END IF;

    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_10_validate_mined_rule ON graphlode_brain.mined_rules;
CREATE TRIGGER trg_10_validate_mined_rule
    BEFORE INSERT OR UPDATE ON graphlode_brain.mined_rules
    FOR EACH ROW
    EXECUTE FUNCTION graphlode_brain.trg_validate_mined_rule();

CREATE OR REPLACE FUNCTION graphlode_brain.trg_validate_process_map()
RETURNS TRIGGER
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode, graphlode_brain
AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status = 'CUSTOMER_APPROVED' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'process_id', NEW.process_id,
                    'reason', 'direct_approval_insert_forbidden',
                    'remediation_hint', 'Insert process_maps as DRAFT first and promote via customer sign-off.'
                )
            );
        END IF;
        NEW.approved_by := NULL;
        NEW.approved_at := NULL;
    ELSIF TG_OP = 'UPDATE' THEN
        IF OLD.status = 'CUSTOMER_REJECTED' AND NEW.status = 'CUSTOMER_APPROVED' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'process_id', NEW.process_id,
                    'reason', 'rejected_process_requires_draft_reset'
                )
            );
        ELSIF OLD.status = 'CUSTOMER_APPROVED'
           AND NEW.status = 'CUSTOMER_APPROVED'
           AND (
               NEW.stages IS DISTINCT FROM OLD.stages
               OR NEW.transitions IS DISTINCT FROM OLD.transitions
               OR NEW.model_config IS DISTINCT FROM OLD.model_config
               OR NEW.access_scope IS DISTINCT FROM OLD.access_scope
           )
        THEN
            NEW.status      := 'DRAFT';
            NEW.approved_by := NULL;
            NEW.approved_at := NULL;
        ELSIF OLD.status = 'CUSTOMER_APPROVED' AND NEW.status = 'CUSTOMER_APPROVED' THEN
            NEW.approved_by := OLD.approved_by;
            NEW.approved_at := OLD.approved_at;
        ELSIF NEW.status = 'CUSTOMER_APPROVED' THEN
            IF NULLIF(pg_catalog.btrim(COALESCE(NEW.approved_by, '')), '') IS NULL THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'process_id', NEW.process_id,
                        'reason', 'missing_approved_by',
                        'remediation_hint', 'CUSTOMER_APPROVED process maps require non-empty approved_by.'
                    )
                );
            END IF;
            NEW.approved_by := pg_catalog.btrim(NEW.approved_by);
            NEW.approved_at := COALESCE(NEW.approved_at, now());
        ELSE
            NEW.approved_by := NULL;
            NEW.approved_at := NULL;
        END IF;
    END IF;

    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_10_validate_process_map ON graphlode_brain.process_maps;
CREATE TRIGGER trg_10_validate_process_map
    BEFORE INSERT OR UPDATE ON graphlode_brain.process_maps
    FOR EACH ROW
    EXECUTE FUNCTION graphlode_brain.trg_validate_process_map();

CREATE OR REPLACE FUNCTION graphlode_brain.trg_validate_evidence_doc()
RETURNS TRIGGER
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode, graphlode_brain
AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.classification_status = 'CUSTOMER_CONFIRMED' OR NEW.is_internal_only IS NOT TRUE THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'evidence_id', NEW.evidence_id,
                    'reason', 'direct_public_evidence_insert_forbidden',
                    'remediation_hint', 'Insert evidence_docs fail-closed (is_internal_only=TRUE, AUTO_INFERRED) and confirm Public via audited sign-off.'
                )
            );
        END IF;
    ELSIF TG_OP = 'UPDATE' THEN
        IF NEW.is_internal_only IS FALSE AND NEW.classification_status <> 'CUSTOMER_CONFIRMED' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'evidence_id', NEW.evidence_id,
                    'reason', 'unconfirmed_public_evidence_forbidden'
                )
            );
        END IF;
        -- Public-doc bait-and-switch defense: material content edit demotes Public back to internal-only
        IF OLD.classification_status = 'CUSTOMER_CONFIRMED'
           AND OLD.is_internal_only IS FALSE
           AND NEW.is_internal_only IS FALSE
           AND (NEW.title IS DISTINCT FROM OLD.title OR NEW.body_text IS DISTINCT FROM OLD.body_text)
        THEN
            NEW.is_internal_only      := TRUE;
            NEW.classification_status := 'AUTO_INFERRED';
        END IF;
    END IF;
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_10_validate_evidence_doc ON graphlode_brain.evidence_docs;
CREATE TRIGGER trg_10_validate_evidence_doc
    BEFORE INSERT OR UPDATE ON graphlode_brain.evidence_docs
    FOR EACH ROW
    EXECUTE FUNCTION graphlode_brain.trg_validate_evidence_doc();

CREATE OR REPLACE FUNCTION graphlode_brain.trg_validate_domain_skill()
RETURNS TRIGGER
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode, graphlode_brain
AS $$
DECLARE
    v_expected_parent_sha CHAR(64);
    v_latest_prior_sha    CHAR(64);
    v_genesis_sha         CHAR(64) := pg_catalog.repeat('0', 64)::CHAR(64);
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status IN ('CUSTOMER_APPROVED', 'SUPERSEDED') THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'skill_id', NEW.skill_id,
                    'version', NEW.version,
                    'reason', 'direct_approval_insert_forbidden',
                    'remediation_hint', 'Insert domain_skills as DRAFT first and promote via audited customer sign-off.'
                )
            );
        END IF;
        NEW.approved_by := NULL;
        NEW.approved_at := NULL;
    ELSIF TG_OP = 'UPDATE' THEN
        IF OLD.status = 'SUPERSEDED' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'skill_id', OLD.skill_id,
                    'version', OLD.version,
                    'reason', 'immutable_superseded_skill_version',
                    'remediation_hint', 'SUPERSEDED domain_skills versions are permanently immutable; stage version + 1 as DRAFT.'
                )
            );
        END IF;

        IF (OLD.status = 'CUSTOMER_APPROVED' OR OLD.approved_at IS NOT NULL)
           AND (
               NEW.skill_id IS DISTINCT FROM OLD.skill_id
               OR NEW.version IS DISTINCT FROM OLD.version
               OR NEW.skill_title IS DISTINCT FROM OLD.skill_title
               OR NEW.domain_summary IS DISTINCT FROM OLD.domain_summary
               OR NEW.evolution_round IS DISTINCT FROM OLD.evolution_round
               OR NEW.parent_sha256 IS DISTINCT FROM OLD.parent_sha256
               OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
               OR NEW.policy_fingerprint_sha256 IS DISTINCT FROM OLD.policy_fingerprint_sha256
               OR NEW.is_external_safe IS DISTINCT FROM OLD.is_external_safe
               OR NEW.autonomy_tier IS DISTINCT FROM OLD.autonomy_tier
               OR NEW.lora_adapter_id IS DISTINCT FROM OLD.lora_adapter_id
               OR NEW.operating_sop IS DISTINCT FROM OLD.operating_sop
               OR NEW.context_tool_playbook IS DISTINCT FROM OLD.context_tool_playbook
               OR NEW.common_pitfalls IS DISTINCT FROM OLD.common_pitfalls
               OR NEW.validator_checklist IS DISTINCT FROM OLD.validator_checklist
               OR NEW.trigger_config IS DISTINCT FROM OLD.trigger_config
               OR NEW.evidence_refs IS DISTINCT FROM OLD.evidence_refs
               OR NEW.probe_summary IS DISTINCT FROM OLD.probe_summary
               OR NEW.source_kind IS DISTINCT FROM OLD.source_kind
               OR NEW.access_scope IS DISTINCT FROM OLD.access_scope
           )
        THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'skill_id', OLD.skill_id,
                    'version', OLD.version,
                    'reason', 'immutable_approved_skill_version',
                    'remediation_hint', 'Approved domain_skills versions are immutable; stage version + 1 as DRAFT.'
                )
            );
        END IF;

        IF (OLD.status = 'CUSTOMER_APPROVED' OR OLD.approved_at IS NOT NULL)
           AND NEW.status = 'DRAFT'
        THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'skill_id', OLD.skill_id,
                    'version', OLD.version,
                    'reason', 'approved_skill_draft_reset_forbidden',
                    'remediation_hint', 'Approved skill versions cannot be reset to DRAFT in place; stage version + 1 as DRAFT or set CUSTOMER_REJECTED to deactivate.'
                )
            );
        END IF;

        IF OLD.status = 'CUSTOMER_REJECTED'
           AND NEW.status = 'CUSTOMER_APPROVED'
        THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'skill_id', NEW.skill_id,
                    'version', NEW.version,
                    'reason', 'non_draft_skill_requires_draft_reset',
                    'remediation_hint', 'Reset skill version to DRAFT (or stage version + 1 DRAFT) before approving.'
                )
            );
        END IF;

        IF NEW.status = 'SUPERSEDED'
           AND OLD.status <> 'CUSTOMER_APPROVED'
        THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010',
                    'skill_id', NEW.skill_id,
                    'version', NEW.version,
                    'reason', 'invalid_superseded_transition',
                    'remediation_hint', 'Only CUSTOMER_APPROVED skill versions may transition to SUPERSEDED.'
                )
            );
        END IF;

        IF OLD.status = 'CUSTOMER_APPROVED' OR OLD.approved_at IS NOT NULL THEN
            NEW.approved_by := OLD.approved_by;
            NEW.approved_at := OLD.approved_at;
        ELSIF NEW.status = 'CUSTOMER_APPROVED' THEN
            IF NULLIF(pg_catalog.btrim(COALESCE(NEW.approved_by, '')), '') IS NULL THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'skill_id', NEW.skill_id,
                        'version', NEW.version,
                        'reason', 'missing_approved_by',
                        'remediation_hint', 'CUSTOMER_APPROVED domain_skills require non-empty server-derived approved_by.'
                    )
                );
            END IF;
            NEW.approved_by := pg_catalog.btrim(NEW.approved_by);
            NEW.approved_at := COALESCE(NEW.approved_at, now());
        ELSE
            NEW.approved_by := NULL;
            NEW.approved_at := NULL;
        END IF;
    END IF;

    -- DB-verified parent_sha256 lineage check on INSERT and DRAFT updates (GL010)
    IF TG_OP = 'INSERT' OR (TG_OP = 'UPDATE' AND NEW.status = 'DRAFT') THEN
        SELECT ds.content_sha256
          INTO v_expected_parent_sha
          FROM graphlode_brain.domain_skills ds
         WHERE ds.tenant_id = NEW.tenant_id
           AND ds.skill_id = NEW.skill_id
           AND ds.status = 'CUSTOMER_APPROVED'
           AND ds.version <> NEW.version
         ORDER BY ds.version DESC
         LIMIT 1;

        IF v_expected_parent_sha IS NOT NULL THEN
            IF NEW.parent_sha256 <> v_expected_parent_sha THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'skill_id', NEW.skill_id,
                        'version', NEW.version,
                        'expected_parent_sha256', v_expected_parent_sha,
                        'actual_parent_sha256', NEW.parent_sha256,
                        'reason', 'invalid_parent_sha256',
                        'remediation_hint', 'Draft parent_sha256 must equal the active CUSTOMER_APPROVED version content_sha256.'
                    )
                );
            END IF;
        ELSE
            SELECT ds.content_sha256
              INTO v_latest_prior_sha
              FROM graphlode_brain.domain_skills ds
             WHERE ds.tenant_id = NEW.tenant_id
               AND ds.skill_id = NEW.skill_id
               AND ds.version < NEW.version
             ORDER BY ds.version DESC
             LIMIT 1;

            IF v_latest_prior_sha IS NULL THEN
                IF NEW.parent_sha256 <> v_genesis_sha THEN
                    PERFORM graphlode.raise_gl_error(
                        'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                        pg_catalog.jsonb_build_object(
                            'error_code', 'GL010',
                            'skill_id', NEW.skill_id,
                            'version', NEW.version,
                            'expected_parent_sha256', v_genesis_sha,
                            'actual_parent_sha256', NEW.parent_sha256,
                            'reason', 'invalid_parent_sha256',
                            'remediation_hint', 'Initial skill version without prior history must use 64-zero genesis parent_sha256.'
                        )
                    );
                END IF;
            ELSIF NOT EXISTS (
                SELECT 1
                  FROM graphlode_brain.domain_skills ds
                 WHERE ds.tenant_id = NEW.tenant_id
                   AND ds.skill_id = NEW.skill_id
                   AND ds.version < NEW.version
                   AND ds.content_sha256 = NEW.parent_sha256
            ) THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010',
                        'skill_id', NEW.skill_id,
                        'version', NEW.version,
                        'expected_parent_sha256', v_latest_prior_sha,
                        'actual_parent_sha256', NEW.parent_sha256,
                        'reason', 'invalid_parent_sha256',
                        'remediation_hint', 'Draft parent_sha256 must match a prior skill version content_sha256.'
                    )
                );
            END IF;
        END IF;
    END IF;

    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_10_validate_domain_skill ON graphlode_brain.domain_skills;
CREATE TRIGGER trg_10_validate_domain_skill
    BEFORE INSERT OR UPDATE ON graphlode_brain.domain_skills
    FOR EACH ROW
    EXECUTE FUNCTION graphlode_brain.trg_validate_domain_skill();

-- ============================================================================
-- 4. Server-Sealed Append-Only SHA-256 Audit Trail (`LOCK_DOMAIN_BRAIN_AUDIT = 3`)
-- ============================================================================
CREATE OR REPLACE FUNCTION graphlode_brain.compute_brain_audit_hash(
    p_tenant_id      TEXT,
    p_tenant_seq     BIGINT,
    p_event_type     TEXT,
    p_actor          TEXT,
    p_subject_id     TEXT,
    p_verdict        TEXT,
    p_payload_sha256 CHAR(64),
    p_access_scope   TEXT,
    p_created_at     TIMESTAMPTZ,
    p_prev_hash      CHAR(64)
)
RETURNS CHAR(64)
LANGUAGE sql
IMMUTABLE
SET search_path = pg_catalog
AS $$
    -- Length-prefixed UTF-8 framing eliminates delimiter collisions completely and matches Python parity.
    SELECT pg_catalog.encode(
        pg_catalog.sha256(
            pg_catalog.convert_to(
                pg_catalog.concat_ws(
                    ';',
                    pg_catalog.octet_length(p_tenant_id)::TEXT || ':' || p_tenant_id,
                    pg_catalog.octet_length(p_tenant_seq::TEXT)::TEXT || ':' || p_tenant_seq::TEXT,
                    pg_catalog.octet_length(p_event_type)::TEXT || ':' || p_event_type,
                    pg_catalog.octet_length(p_actor)::TEXT || ':' || p_actor,
                    pg_catalog.octet_length(p_subject_id)::TEXT || ':' || p_subject_id,
                    pg_catalog.octet_length(p_verdict)::TEXT || ':' || p_verdict,
                    pg_catalog.octet_length(p_payload_sha256::TEXT)::TEXT || ':' || p_payload_sha256::TEXT,
                    pg_catalog.octet_length(p_access_scope)::TEXT || ':' || p_access_scope,
                    pg_catalog.octet_length(
                        pg_catalog.to_char(p_created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
                    )::TEXT || ':' || pg_catalog.to_char(p_created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
                    pg_catalog.octet_length(p_prev_hash::TEXT)::TEXT || ':' || p_prev_hash::TEXT
                ),
                'UTF8'
            )
        ),
        'hex'
    )::CHAR(64);
$$;

CREATE OR REPLACE FUNCTION graphlode_brain.trg_enforce_brain_audit_immutability()
RETURNS TRIGGER
LANGUAGE plpgsql
STABLE
SET search_path = pg_catalog
AS $$
BEGIN
    IF TG_OP = 'DELETE' AND CURRENT_USER = 'graphlode_owner' THEN
        RETURN NULL;
    END IF;
    RAISE EXCEPTION USING
        ERRCODE = '55000',
        MESSAGE = 'graphlode_brain.audit_trail is strictly append-only';
END;
$$;

DROP TRIGGER IF EXISTS trg_05_immutable_brain_audit ON graphlode_brain.audit_trail;
CREATE TRIGGER trg_05_immutable_brain_audit
    BEFORE UPDATE OR DELETE ON graphlode_brain.audit_trail
    FOR EACH STATEMENT
    EXECUTE FUNCTION graphlode_brain.trg_enforce_brain_audit_immutability();

CREATE OR REPLACE FUNCTION graphlode_brain.trg_seal_brain_audit_trail()
RETURNS TRIGGER
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, graphlode_brain, graphlode
AS $$
DECLARE
    v_prev_tid  TEXT := COALESCE(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    v_last_seq  BIGINT;
    v_last_hash CHAR(64);
BEGIN
    -- Canonical lock domain 3 (`LOCK_DOMAIN_BRAIN_AUDIT = 3`), serialized server-side
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(NEW.tenant_id, 3));
    PERFORM pg_catalog.set_config('graphlode.tenant_id', NEW.tenant_id, true);

    SELECT a.tenant_seq, a.entry_hash
      INTO v_last_seq, v_last_hash
      FROM graphlode_brain.audit_trail a
     WHERE a.tenant_id = NEW.tenant_id
     ORDER BY a.tenant_seq DESC
     LIMIT 1;

    -- Authoritative server-side stamping: caller cannot forge seq, prev_hash, payload_sha256, or created_at
    NEW.tenant_seq     := COALESCE(v_last_seq, 0) + 1;
    NEW.prev_hash      := COALESCE(v_last_hash, pg_catalog.repeat('0', 64));
    NEW.access_scope   := 'org:default';
    NEW.created_at     := now();
    NEW.payload_sha256 := pg_catalog.encode(
        pg_catalog.sha256(pg_catalog.convert_to(NEW.payload::TEXT, 'UTF8')),
        'hex'
    )::CHAR(64);
    NEW.entry_hash     := graphlode_brain.compute_brain_audit_hash(
        NEW.tenant_id,
        NEW.tenant_seq,
        NEW.event_type,
        NEW.actor,
        NEW.subject_id,
        NEW.verdict,
        NEW.payload_sha256,
        NEW.access_scope,
        NEW.created_at,
        NEW.prev_hash
    );

    -- Dedicated Domain-3 monotonic checkpoint every 500 rows (never crosses into graphlode_ops!)
    IF (NEW.tenant_seq % 500) = 0 THEN
        INSERT INTO graphlode_brain.audit_checkpoints (tenant_id, last_seq, head_hash, updated_at)
        VALUES (NEW.tenant_id, NEW.tenant_seq, NEW.entry_hash, now())
        ON CONFLICT (tenant_id) DO UPDATE
           SET last_seq   = EXCLUDED.last_seq,
               head_hash  = EXCLUDED.head_hash,
               updated_at = EXCLUDED.updated_at
         WHERE EXCLUDED.last_seq > graphlode_brain.audit_checkpoints.last_seq;
    END IF;

    PERFORM pg_catalog.set_config('graphlode.tenant_id', v_prev_tid, true);
    RETURN NEW;
EXCEPTION WHEN OTHERS THEN
    PERFORM pg_catalog.set_config('graphlode.tenant_id', v_prev_tid, true);
    RAISE;
END;
$$;

DROP TRIGGER IF EXISTS trg_10_seal_brain_audit ON graphlode_brain.audit_trail;
CREATE TRIGGER trg_10_seal_brain_audit
    BEFORE INSERT ON graphlode_brain.audit_trail
    FOR EACH ROW
    EXECUTE FUNCTION graphlode_brain.trg_seal_brain_audit_trail();

-- ============================================================================
-- 5. Closed-AST Payload Evaluator Helper (`eval_brain_ast_node`, zero EXECUTE)
-- ============================================================================
CREATE OR REPLACE FUNCTION graphlode_brain.eval_brain_ast_node(
    p_tenant_id          TEXT,
    p_ast                JSONB,
    p_payload            JSONB,
    p_waived_rule_tags   TEXT[],
    p_rule_tag           TEXT,
    p_depth              INTEGER DEFAULT 0
)
RETURNS JSONB
LANGUAGE plpgsql
STABLE
SET search_path = pg_catalog, graphlode_brain, graphlode
AS $$
DECLARE
    v_op             TEXT := COALESCE(p_ast->>'op', '');
    v_child          JSONB;
    v_res            JSONB;
    v_child_details  JSONB := '[]'::jsonb;
    v_path           TEXT[];
    v_actual         JSONB;
    v_actual_txt     TEXT;
    v_actual_num     NUMERIC;
    v_target_num     NUMERIC;
    v_cmp            TEXT;
    v_matched        BOOLEAN;
    v_coll_path      TEXT;
    v_coll           JSONB;
    v_elem           JSONB;
    v_group_key      TEXT;
    v_basis          TEXT;
    v_val_field      TEXT;
    v_base_max       NUMERIC;
    v_waive_tag      TEXT;
    v_check_list     BOOLEAN;
    v_tier           JSONB;
    v_max_allowed    NUMERIC;
    v_eff_val        NUMERIC;
    v_list_price     NUMERIC;
    v_implied_unit_p NUMERIC;
    v_sku_violations JSONB := '[]'::jsonb;
    v_req_id         TEXT;
    v_missing        TEXT[];
    v_present_ids    TEXT[];
    v_qty_sum        NUMERIC;
    v_item_qty       NUMERIC;
    v_item_val       NUMERIC;
    v_item_unit_p    NUMERIC;
    v_item_total_p   NUMERIC;
    v_roles_arr      TEXT[];
    v_req_roles      TEXT[];
    v_req_curr       TEXT;
    v_pay_curr       TEXT;
    r_grp            RECORD;
BEGIN
    IF p_depth > 6 THEN
        RETURN pg_catalog.jsonb_build_object(
            'violated', true,
            'violation_code', 'CB_AST_DEPTH_EXCEEDED',
            'detail', pg_catalog.jsonb_build_object('max_depth', 6)
        );
    END IF;

    IF v_op = 'and' THEN
        FOR v_child IN SELECT * FROM pg_catalog.jsonb_array_elements(p_ast->'clauses')
        LOOP
            v_res := graphlode_brain.eval_brain_ast_node(
                p_tenant_id, v_child, p_payload, p_waived_rule_tags, p_rule_tag, p_depth + 1
            );
            IF NOT COALESCE((v_res->>'violated')::BOOLEAN, FALSE) THEN
                RETURN pg_catalog.jsonb_build_object('violated', false);
            END IF;
            v_child_details := v_child_details || pg_catalog.jsonb_build_array(
                pg_catalog.jsonb_build_object(
                    'violation_code', v_res->>'violation_code',
                    'detail', COALESCE(v_res->'detail', '{}'::jsonb)
                )
            );
        END LOOP;
        RETURN pg_catalog.jsonb_build_object(
            'violated', true,
            'violation_code', 'CB_COMPOSITE_AND_VIOLATION',
            'detail', pg_catalog.jsonb_build_object('op', 'and', 'clauses', v_child_details)
        );

    ELSIF v_op = 'or' THEN
        FOR v_child IN SELECT * FROM pg_catalog.jsonb_array_elements(p_ast->'clauses')
        LOOP
            v_res := graphlode_brain.eval_brain_ast_node(
                p_tenant_id, v_child, p_payload, p_waived_rule_tags, p_rule_tag, p_depth + 1
            );
            IF COALESCE((v_res->>'violated')::BOOLEAN, FALSE) THEN
                RETURN v_res;
            END IF;
        END LOOP;
        RETURN pg_catalog.jsonb_build_object('violated', false);

    ELSIF v_op = 'not' THEN
        v_res := graphlode_brain.eval_brain_ast_node(
            p_tenant_id, p_ast->'clause', p_payload, p_waived_rule_tags, p_rule_tag, p_depth + 1
        );
        IF NOT COALESCE((v_res->>'violated')::BOOLEAN, FALSE) THEN
            RETURN pg_catalog.jsonb_build_object(
                'violated', true,
                'violation_code', 'CB_NEGATED_CONDITION_VIOLATION',
                'detail', pg_catalog.jsonb_build_object('op', 'not')
            );
        END IF;
        RETURN pg_catalog.jsonb_build_object('violated', false);

    ELSIF v_op = 'field_cmp' THEN
        SELECT array_agg(val) INTO v_path
          FROM pg_catalog.jsonb_array_elements_text(p_ast->'path') AS val;
        v_actual     := p_payload #> v_path;
        v_actual_txt := p_payload #>> v_path;
        v_cmp        := p_ast->>'cmp';
        v_matched    := FALSE;

        IF v_cmp = 'eq' THEN
            v_matched := (v_actual_txt IS NOT DISTINCT FROM (p_ast->>'value'));
        ELSIF v_cmp = 'ne' THEN
            v_matched := (v_actual_txt IS DISTINCT FROM (p_ast->>'value'));
        ELSIF v_cmp = 'in' THEN
            SELECT COALESCE(bool_or(v_actual_txt = elem), FALSE)
              INTO v_matched
              FROM pg_catalog.jsonb_array_elements_text(p_ast->'value') AS elem;
        ELSIF v_cmp IN ('gt', 'gte', 'lt', 'lte') THEN
            v_actual_num := graphlode_brain.try_parse_numeric(v_actual_txt);
            v_target_num := graphlode_brain.try_parse_numeric(p_ast->>'value');
            -- Fail closed per Spec 11 §3.1 when numeric comparison sees non-numeric/NULL actual
            IF v_actual_num IS NULL OR v_target_num IS NULL THEN
                RETURN pg_catalog.jsonb_build_object(
                    'violated', true,
                    'violation_code', 'CB_INVALID_PAYLOAD',
                    'detail', pg_catalog.jsonb_build_object(
                        'path', p_ast->'path',
                        'cmp', v_cmp,
                        'reason', 'non_numeric_or_missing_field_cmp_value',
                        'actual', v_actual
                    )
                );
            ELSIF v_cmp = 'gt' THEN
                v_matched := (v_actual_num > v_target_num);
            ELSIF v_cmp = 'gte' THEN
                v_matched := (v_actual_num >= v_target_num);
            ELSIF v_cmp = 'lt' THEN
                v_matched := (v_actual_num < v_target_num);
            ELSIF v_cmp = 'lte' THEN
                v_matched := (v_actual_num <= v_target_num);
            END IF;
        END IF;

        IF v_matched THEN
            RETURN pg_catalog.jsonb_build_object(
                'violated', true,
                'violation_code', 'CB_FIELD_PREDICATE_TRIGGERED',
                'detail', pg_catalog.jsonb_build_object(
                    'path', p_ast->'path', 'cmp', v_cmp, 'actual', v_actual, 'threshold', p_ast->'value'
                )
            );
        END IF;
        RETURN pg_catalog.jsonb_build_object('violated', false);

    ELSIF v_op = 'tiered_cap' THEN
        -- Strict waiver guard: NEVER waive a rule whose waivable_by_tag is NULL
        v_waive_tag := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'waivable_by_tag', '')), '');
        IF v_waive_tag IS NOT NULL
           AND v_waive_tag = ANY(p_waived_rule_tags)
           AND p_rule_tag = ANY(p_waived_rule_tags) THEN
            RETURN pg_catalog.jsonb_build_object('violated', false);
        END IF;

        v_coll_path  := p_ast->>'collection_path';
        v_group_key  := p_ast->>'group_by';
        v_basis      := p_ast->>'basis';
        v_val_field  := p_ast->>'value_field';
        v_base_max   := graphlode_brain.try_parse_numeric(p_ast->>'base_max');
        v_check_list := (p_ast->'cross_check_catalog_list_price' = 'true'::jsonb);
        v_coll       := COALESCE(p_payload->v_coll_path, '[]'::jsonb);

        IF pg_catalog.jsonb_typeof(v_coll) <> 'array' THEN
            RETURN pg_catalog.jsonb_build_object(
                'violated', true,
                'violation_code', 'CB_INVALID_PAYLOAD',
                'detail', pg_catalog.jsonb_build_object('collection_path', v_coll_path, 'reason', 'collection_must_be_array')
            );
        END IF;

        -- Dynamic per-collection fail-closed validation (covers custom collection_path / value_field too)
        FOR v_elem IN SELECT * FROM pg_catalog.jsonb_array_elements(v_coll)
        LOOP
            IF pg_catalog.jsonb_typeof(v_elem) <> 'object' THEN
                RETURN pg_catalog.jsonb_build_object(
                    'violated', true,
                    'violation_code', 'CB_INVALID_PAYLOAD',
                    'detail', pg_catalog.jsonb_build_object('collection_path', v_coll_path, 'reason', 'element_must_be_object')
                );
            END IF;
            IF v_elem ? 'quantity' THEN
                v_item_qty := graphlode_brain.try_parse_numeric(v_elem->>'quantity');
                IF v_item_qty IS NULL OR v_item_qty <= 0 THEN
                    RETURN pg_catalog.jsonb_build_object(
                        'violated', true,
                        'violation_code', 'CB_INVALID_PAYLOAD',
                        'detail', pg_catalog.jsonb_build_object('reason', 'non_positive_or_invalid_quantity')
                    );
                END IF;
            END IF;
            IF v_elem ? v_val_field THEN
                v_item_val := graphlode_brain.try_parse_numeric(v_elem->>v_val_field);
                IF v_item_val IS NULL OR v_item_val < 0 OR (v_val_field = 'discount_pct' AND v_item_val > 100) THEN
                    RETURN pg_catalog.jsonb_build_object(
                        'violated', true,
                        'violation_code', 'CB_INVALID_PAYLOAD',
                        'detail', pg_catalog.jsonb_build_object('reason', 'invalid_value_field', 'field', v_val_field)
                    );
                END IF;
            END IF;
            IF v_elem ? 'unit_price' THEN
                v_item_unit_p := graphlode_brain.try_parse_numeric(v_elem->>'unit_price');
                IF v_item_unit_p IS NULL OR v_item_unit_p < 0 THEN
                    RETURN pg_catalog.jsonb_build_object(
                        'violated', true,
                        'violation_code', 'CB_INVALID_PAYLOAD',
                        'detail', pg_catalog.jsonb_build_object('reason', 'invalid_unit_price')
                    );
                END IF;
            END IF;
            IF v_elem ? 'total_price' THEN
                v_item_total_p := graphlode_brain.try_parse_numeric(v_elem->>'total_price');
                IF v_item_total_p IS NULL OR v_item_total_p < 0 THEN
                    RETURN pg_catalog.jsonb_build_object(
                        'violated', true,
                        'violation_code', 'CB_INVALID_PAYLOAD',
                        'detail', pg_catalog.jsonb_build_object('reason', 'invalid_total_price')
                    );
                END IF;
            END IF;
        END LOOP;

        -- Aggregate per trimmed group_by SKU (defeats split-line & whitespace-padding bypasses)
        FOR r_grp IN
            SELECT pg_catalog.btrim(COALESCE(elem->>v_group_key, '')) AS grp_id,
                   MAX(COALESCE(elem->>'product_name', pg_catalog.btrim(COALESCE(elem->>v_group_key, '')))) AS grp_name,
                   SUM(COALESCE(graphlode_brain.try_parse_numeric(elem->>'quantity'), 0)) AS sum_qty,
                   SUM(COALESCE(graphlode_brain.try_parse_numeric(elem->>'total_price'), 0)) AS sum_total,
                   MAX(COALESCE(graphlode_brain.try_parse_numeric(elem->>v_val_field), 0)) AS max_val,
                   MIN(graphlode_brain.try_parse_numeric(elem->>'unit_price')) AS min_unit_price,
                   BOOL_OR(elem ? 'total_price') AS has_total_price
              FROM pg_catalog.jsonb_array_elements(v_coll) AS elem
             GROUP BY pg_catalog.btrim(COALESCE(elem->>v_group_key, ''))
             ORDER BY grp_id ASC
        LOOP
            v_actual_num := CASE WHEN v_basis = 'line_total' THEN r_grp.sum_total ELSE r_grp.sum_qty END;
            v_max_allowed := v_base_max;
            FOR v_tier IN SELECT * FROM pg_catalog.jsonb_array_elements(p_ast->'tiers')
            LOOP
                IF v_actual_num >= graphlode_brain.try_parse_numeric(v_tier->>'min_value')
                   AND graphlode_brain.try_parse_numeric(v_tier->>'max_allowed') > v_max_allowed THEN
                    v_max_allowed := graphlode_brain.try_parse_numeric(v_tier->>'max_allowed');
                END IF;
            END LOOP;

            v_eff_val := r_grp.max_val;
            -- Optional catalog list-price cross-check (indexed two-probe lookup; defeats both
            -- reduced unit_price AND omitted unit_price + reduced total_price masking)
            IF v_check_list AND v_val_field = 'discount_pct' AND r_grp.grp_id <> '' THEN
                SELECT graphlode_brain.try_parse_numeric(n.attributes->>'list_price')
                  INTO v_list_price
                  FROM graphlode_brain.nodes n
                 WHERE n.tenant_id = p_tenant_id
                   AND n.node_type = 'Product'
                   AND n.external_id = r_grp.grp_id
                 LIMIT 1;
                IF v_list_price IS NULL THEN
                    SELECT graphlode_brain.try_parse_numeric(n.attributes->>'list_price')
                      INTO v_list_price
                      FROM graphlode_brain.nodes n
                     WHERE n.tenant_id = p_tenant_id
                       AND n.node_id = r_grp.grp_id
                       AND n.node_type = 'Product'
                     LIMIT 1;
                END IF;

                IF v_list_price IS NOT NULL AND v_list_price > 0 THEN
                    v_implied_unit_p := r_grp.min_unit_price;
                    IF r_grp.has_total_price AND r_grp.sum_qty > 0 THEN
                        -- Guard against line_total inflation when basis='line_total'
                        IF v_basis = 'line_total' AND r_grp.sum_total > (v_list_price * r_grp.sum_qty) THEN
                            v_sku_violations := v_sku_violations || pg_catalog.jsonb_build_array(
                                pg_catalog.jsonb_build_object(
                                    'group_id', r_grp.grp_id,
                                    'reason', 'line_total_exceeds_catalog_list_price',
                                    'sum_total', r_grp.sum_total,
                                    'max_catalog_total', v_list_price * r_grp.sum_qty
                                )
                            );
                            CONTINUE;
                        END IF;
                        IF v_implied_unit_p IS NULL THEN
                            v_implied_unit_p := r_grp.sum_total / r_grp.sum_qty;
                        ELSE
                            v_implied_unit_p := LEAST(v_implied_unit_p, r_grp.sum_total / r_grp.sum_qty);
                        END IF;
                    END IF;
                    IF v_implied_unit_p IS NOT NULL AND v_implied_unit_p < v_list_price THEN
                        v_eff_val := GREATEST(
                            v_eff_val,
                            pg_catalog.round(((v_list_price - v_implied_unit_p) / v_list_price) * 100.0, 4)
                        );
                    END IF;
                END IF;
            END IF;

            IF v_eff_val > v_max_allowed THEN
                v_sku_violations := v_sku_violations || pg_catalog.jsonb_build_array(
                    pg_catalog.jsonb_build_object(
                        'group_id', r_grp.grp_id,
                        'group_name', r_grp.grp_name,
                        'basis', v_basis,
                        'basis_value', v_actual_num,
                        'effective_value', v_eff_val,
                        'max_allowed', v_max_allowed
                    )
                );
            END IF;
        END LOOP;

        IF pg_catalog.jsonb_array_length(v_sku_violations) > 0 THEN
            RETURN pg_catalog.jsonb_build_object(
                'violated', true,
                'violation_code', 'CB_TIERED_CAP_EXCEEDED',
                'detail', (v_sku_violations->0) || pg_catalog.jsonb_build_object('violations', v_sku_violations)
            );
        END IF;
        RETURN pg_catalog.jsonb_build_object('violated', false);

    ELSIF v_op = 'collection_requires' THEN
        v_coll_path := p_ast->>'collection_path';
        v_group_key := p_ast->>'id_field';
        v_coll      := COALESCE(p_payload->v_coll_path, '[]'::jsonb);

        IF pg_catalog.jsonb_typeof(v_coll) <> 'array' THEN
            RETURN pg_catalog.jsonb_build_object(
                'violated', true,
                'violation_code', 'CB_INVALID_PAYLOAD',
                'detail', pg_catalog.jsonb_build_object('collection_path', v_coll_path, 'reason', 'collection_must_be_array')
            );
        END IF;
        FOR v_elem IN SELECT * FROM pg_catalog.jsonb_array_elements(v_coll)
        LOOP
            IF pg_catalog.jsonb_typeof(v_elem) <> 'object' THEN
                RETURN pg_catalog.jsonb_build_object('violated', true, 'violation_code', 'CB_INVALID_PAYLOAD', 'detail', pg_catalog.jsonb_build_object('reason', 'element_must_be_object'));
            END IF;
            IF v_elem ? 'quantity' THEN
                v_item_qty := graphlode_brain.try_parse_numeric(v_elem->>'quantity');
                IF v_item_qty IS NULL OR v_item_qty <= 0 THEN
                    RETURN pg_catalog.jsonb_build_object('violated', true, 'violation_code', 'CB_INVALID_PAYLOAD', 'detail', pg_catalog.jsonb_build_object('reason', 'non_positive_or_invalid_quantity'));
                END IF;
            END IF;
        END LOOP;

        SELECT COALESCE(array_agg(DISTINCT grp_id), ARRAY[]::TEXT[])
          INTO v_present_ids
          FROM (
              SELECT pg_catalog.btrim(elem->>v_group_key) AS grp_id,
                     SUM(COALESCE(graphlode_brain.try_parse_numeric(elem->>'quantity'), 1)) AS q
                FROM pg_catalog.jsonb_array_elements(v_coll) AS elem
               WHERE elem ? v_group_key
               GROUP BY pg_catalog.btrim(elem->>v_group_key)
              HAVING SUM(COALESCE(graphlode_brain.try_parse_numeric(elem->>'quantity'), 1)) > 0
          ) s;

        IF pg_catalog.btrim(p_ast->>'anchor_id') = ANY(v_present_ids) THEN
            v_missing := ARRAY[]::TEXT[];
            FOR v_req_id IN SELECT pg_catalog.btrim(val) FROM pg_catalog.jsonb_array_elements_text(p_ast->'required_ids') AS val
            LOOP
                IF NOT (v_req_id = ANY(v_present_ids)) THEN
                    v_missing := pg_catalog.array_append(v_missing, v_req_id);
                END IF;
            END LOOP;
            IF COALESCE(pg_catalog.array_length(v_missing, 1), 0) > 0 THEN
                RETURN pg_catalog.jsonb_build_object(
                    'violated', true,
                    'violation_code', 'CB_MANDATORY_BUNDLE_MISSING',
                    'detail', pg_catalog.jsonb_build_object(
                        'anchor_id', pg_catalog.btrim(p_ast->>'anchor_id'),
                        'missing_ids', to_jsonb(v_missing)
                    )
                );
            END IF;
        END IF;
        RETURN pg_catalog.jsonb_build_object('violated', false);

    ELSIF v_op = 'collection_forbids_pair' THEN
        v_coll_path := p_ast->>'collection_path';
        v_group_key := p_ast->>'id_field';
        v_coll      := COALESCE(p_payload->v_coll_path, '[]'::jsonb);

        IF pg_catalog.jsonb_typeof(v_coll) <> 'array' THEN
            RETURN pg_catalog.jsonb_build_object(
                'violated', true,
                'violation_code', 'CB_INVALID_PAYLOAD',
                'detail', pg_catalog.jsonb_build_object('collection_path', v_coll_path, 'reason', 'collection_must_be_array')
            );
        END IF;
        FOR v_elem IN SELECT * FROM pg_catalog.jsonb_array_elements(v_coll)
        LOOP
            IF pg_catalog.jsonb_typeof(v_elem) <> 'object' THEN
                RETURN pg_catalog.jsonb_build_object('violated', true, 'violation_code', 'CB_INVALID_PAYLOAD', 'detail', pg_catalog.jsonb_build_object('reason', 'element_must_be_object'));
            END IF;
        END LOOP;

        SELECT COALESCE(array_agg(DISTINCT grp_id), ARRAY[]::TEXT[])
          INTO v_present_ids
          FROM (
              SELECT pg_catalog.btrim(elem->>v_group_key) AS grp_id,
                     SUM(COALESCE(graphlode_brain.try_parse_numeric(elem->>'quantity'), 1)) AS q
                FROM pg_catalog.jsonb_array_elements(v_coll) AS elem
               WHERE elem ? v_group_key
               GROUP BY pg_catalog.btrim(elem->>v_group_key)
              HAVING SUM(COALESCE(graphlode_brain.try_parse_numeric(elem->>'quantity'), 1)) > 0
          ) s;

        IF pg_catalog.btrim(p_ast->>'item_a_id') = ANY(v_present_ids)
           AND pg_catalog.btrim(p_ast->>'item_b_id') = ANY(v_present_ids) THEN
            RETURN pg_catalog.jsonb_build_object(
                'violated', true,
                'violation_code', 'CB_INCOMPATIBLE_PAIR',
                'detail', pg_catalog.jsonb_build_object(
                    'item_a_id', pg_catalog.btrim(p_ast->>'item_a_id'),
                    'item_b_id', pg_catalog.btrim(p_ast->>'item_b_id')
                )
            );
        END IF;
        RETURN pg_catalog.jsonb_build_object('violated', false);

    ELSIF v_op = 'collection_qty_cap' THEN
        v_coll_path  := p_ast->>'collection_path';
        v_group_key  := p_ast->>'id_field';
        v_val_field  := p_ast->>'qty_field';
        v_coll       := COALESCE(p_payload->v_coll_path, '[]'::jsonb);
        v_target_num := graphlode_brain.try_parse_numeric(p_ast->>'max_qty');

        IF pg_catalog.jsonb_typeof(v_coll) <> 'array' THEN
            RETURN pg_catalog.jsonb_build_object(
                'violated', true,
                'violation_code', 'CB_INVALID_PAYLOAD',
                'detail', pg_catalog.jsonb_build_object('collection_path', v_coll_path, 'reason', 'collection_must_be_array')
            );
        END IF;

        v_qty_sum := 0;
        FOR v_elem IN SELECT * FROM pg_catalog.jsonb_array_elements(v_coll)
        LOOP
            IF pg_catalog.jsonb_typeof(v_elem) <> 'object' THEN
                RETURN pg_catalog.jsonb_build_object('violated', true, 'violation_code', 'CB_INVALID_PAYLOAD', 'detail', pg_catalog.jsonb_build_object('reason', 'element_must_be_object'));
            END IF;
            IF pg_catalog.btrim(COALESCE(v_elem->>v_group_key, '')) = pg_catalog.btrim(p_ast->>'target_id') THEN
                v_item_qty := graphlode_brain.try_parse_numeric(v_elem->>v_val_field);
                IF v_item_qty IS NULL OR v_item_qty <= 0 THEN
                    RETURN pg_catalog.jsonb_build_object(
                        'violated', true,
                        'violation_code', 'CB_INVALID_PAYLOAD',
                        'detail', pg_catalog.jsonb_build_object('reason', 'missing_or_non_positive_qty_field', 'qty_field', v_val_field)
                    );
                END IF;
                v_qty_sum := v_qty_sum + v_item_qty;
            END IF;
        END LOOP;

        IF v_qty_sum > v_target_num THEN
            RETURN pg_catalog.jsonb_build_object(
                'violated', true,
                'violation_code', 'CB_QUANTITY_CAP_EXCEEDED',
                'detail', pg_catalog.jsonb_build_object(
                    'target_id', pg_catalog.btrim(p_ast->>'target_id'),
                    'total_quantity', v_qty_sum,
                    'max_qty', v_target_num
                )
            );
        END IF;
        RETURN pg_catalog.jsonb_build_object('violated', false);

    ELSIF v_op = 'approval_gate' THEN
        v_waive_tag := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'waivable_by_tag', '')), '');
        IF v_waive_tag IS NOT NULL
           AND v_waive_tag = ANY(p_waived_rule_tags)
           AND p_rule_tag = ANY(p_waived_rule_tags) THEN
            RETURN pg_catalog.jsonb_build_object('violated', false);
        END IF;

        SELECT array_agg(val) INTO v_path
          FROM pg_catalog.jsonb_array_elements_text(p_ast->'metric_path') AS val;
        v_actual     := p_payload #> v_path;
        v_actual_num := graphlode_brain.try_parse_numeric(p_payload #>> v_path);
        v_target_num := graphlode_brain.try_parse_numeric(p_ast->>'threshold');
        v_cmp        := p_ast->>'cmp';

        -- Skip approval_gate if metric_path key is absent; fail closed if present-but-unparseable
        IF v_actual_num IS NULL THEN
            IF v_actual IS NOT NULL THEN
                RETURN pg_catalog.jsonb_build_object(
                    'violated', true,
                    'violation_code', 'CB_INVALID_PAYLOAD',
                    'detail', pg_catalog.jsonb_build_object(
                        'metric_path', p_ast->'metric_path',
                        'reason', 'unparseable_approval_metric',
                        'actual', v_actual
                    )
                );
            END IF;
            RETURN pg_catalog.jsonb_build_object('violated', false);
        END IF;

        -- Fail closed if rule requires a specific currency and payload omits or mismatches it
        v_req_curr := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'currency', '')), '');
        v_pay_curr := NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'currency', '')), '');
        IF v_req_curr IS NOT NULL
           AND (v_pay_curr IS NULL OR pg_catalog.upper(v_req_curr) <> pg_catalog.upper(v_pay_curr)) THEN
            RETURN pg_catalog.jsonb_build_object(
                'violated', true,
                'violation_code', 'CB_CURRENCY_MISMATCH',
                'detail', pg_catalog.jsonb_build_object('expected_currency', v_req_curr, 'actual_currency', v_pay_curr)
            );
        END IF;

        IF (v_cmp = 'gt' AND v_actual_num > v_target_num)
           OR (v_cmp = 'gte' AND v_actual_num >= v_target_num) THEN
            IF pg_catalog.jsonb_typeof(p_payload->'approver_roles') = 'array' THEN
                SELECT COALESCE(array_agg(val), ARRAY[]::TEXT[])
                  INTO v_roles_arr
                  FROM pg_catalog.jsonb_array_elements_text(p_payload->'approver_roles') AS val;
            ELSE
                v_roles_arr := ARRAY[]::TEXT[];
            END IF;

            SELECT COALESCE(array_agg(val), ARRAY[]::TEXT[])
              INTO v_req_roles
              FROM pg_catalog.jsonb_array_elements_text(p_ast->'required_approver_roles') AS val;

            IF NOT (v_roles_arr && v_req_roles) THEN
                RETURN pg_catalog.jsonb_build_object(
                    'violated', true,
                    'violation_code', 'CB_APPROVAL_REQUIRED',
                    'detail', pg_catalog.jsonb_build_object(
                        'metric_path', p_ast->'metric_path',
                        'actual_value', v_actual_num,
                        'threshold', v_target_num,
                        'required_approver_roles', p_ast->'required_approver_roles'
                    )
                );
            END IF;
        END IF;
        RETURN pg_catalog.jsonb_build_object('violated', false);
    END IF;

    -- Fail closed on any unsupported AST operator
    RETURN pg_catalog.jsonb_build_object(
        'violated', true,
        'violation_code', 'CB_UNSUPPORTED_AST_OP',
        'detail', pg_catalog.jsonb_build_object('op', v_op)
    );
END;
$$;

-- ============================================================================
-- 6. Public Closed-AST SAVEPOINT Verifiers (SECURITY INVOKER — honors FORCE RLS)
-- ============================================================================
CREATE OR REPLACE FUNCTION graphlode_brain.sp_verify_payload(
    p_tenant_id          TEXT,
    p_payload            JSONB,
    p_include_draft      BOOLEAN DEFAULT FALSE,
    p_waiver_evidence_id TEXT DEFAULT NULL,
    p_rule_tags          TEXT[] DEFAULT NULL
)
RETURNS TABLE (
    rule_id        TEXT,
    rule_kind      TEXT,
    rule_tag       TEXT,
    source_doc_id  TEXT,
    severity       TEXT,
    violation_code TEXT,
    detail         JSONB
)
LANGUAGE plpgsql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, graphlode_brain, graphlode
AS $$
DECLARE
    v_session_tid     TEXT;
    v_scopes_raw      TEXT;
    v_item            JSONB;
    v_qty             NUMERIC;
    v_disc            NUMERIC;
    v_unit_p          NUMERIC;
    v_total_p         NUMERIC;
    v_waiver_id       TEXT;
    v_waived_tags     TEXT[] := ARRAY[]::TEXT[];
    v_ev_doc_type     TEXT;
    v_ev_linked_node  TEXT;
    v_ev_meta         JSONB;
    v_ev_ts           TIMESTAMPTZ;
    v_ev_expires_at   TIMESTAMPTZ;
    v_expires_ok      BOOLEAN;
    v_entity_linked   BOOLEAN;
    v_payload_node_id TEXT;
    v_payload_opp_id  TEXT;
    v_payload_agr_id  TEXT;
    v_allowed_dtypes  TEXT[];
    v_max_age_days    INTEGER;
    r_w               RECORD;
    r_rule            RECORD;
    v_eval            JSONB;
BEGIN
    v_session_tid := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_session_tid IS NULL OR p_tenant_id IS DISTINCT FROM v_session_tid THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_session_tid, NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_session_tid,
                'target_tenant_id', p_tenant_id,
                'reason', 'brain_verify_tenant_context_mismatch'
            )
        );
    END IF;

    v_scopes_raw := NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), '');
    IF v_scopes_raw IS NULL THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_session_tid, NULL,
            pg_catalog.jsonb_build_object('reason', 'brain_access_scopes_unset')
        );
    END IF;

    IF NOT EXISTS (SELECT 1 FROM graphlode.tenants t WHERE t.tenant_id = p_tenant_id) THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', p_tenant_id, NULL,
            pg_catalog.jsonb_build_object('reason', 'tenant_not_found', 'target_tenant_id', p_tenant_id)
        );
    END IF;

    IF p_payload IS NULL OR pg_catalog.jsonb_typeof(p_payload) <> 'object' THEN
        PERFORM graphlode.raise_gl_error(
            'GL010', 'SopPolicyViolationError', p_tenant_id, NULL,
            pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'brain_verify_payload_must_be_object')
        );
    END IF;

    -- Fail-closed validation of `line_items` if present (defeats negative qty, NaN, out-of-range discount)
    IF p_payload ? 'line_items' THEN
        IF pg_catalog.jsonb_typeof(p_payload->'line_items') <> 'array' THEN
            rule_id := '_payload_guard'; rule_kind := 'MUTATION_GUARD'; rule_tag := 'payload_integrity';
            source_doc_id := NULL; severity := 'BLOCK'; violation_code := 'CB_INVALID_PAYLOAD';
            detail := pg_catalog.jsonb_build_object('reason', 'line_items_must_be_array');
            RETURN NEXT;
            RETURN;
        END IF;
        FOR v_item IN SELECT * FROM pg_catalog.jsonb_array_elements(p_payload->'line_items')
        LOOP
            IF pg_catalog.jsonb_typeof(v_item) <> 'object' THEN
                rule_id := '_payload_guard'; rule_kind := 'MUTATION_GUARD'; rule_tag := 'payload_integrity';
                source_doc_id := NULL; severity := 'BLOCK'; violation_code := 'CB_INVALID_PAYLOAD';
                detail := pg_catalog.jsonb_build_object('reason', 'line_item_must_be_object');
                RETURN NEXT;
                RETURN;
            END IF;
            IF v_item ? 'quantity' THEN
                v_qty := graphlode_brain.try_parse_numeric(v_item->>'quantity');
                IF v_qty IS NULL OR v_qty <= 0 THEN
                    rule_id := '_payload_guard'; rule_kind := 'MUTATION_GUARD'; rule_tag := 'payload_integrity';
                    source_doc_id := NULL; severity := 'BLOCK'; violation_code := 'CB_INVALID_PAYLOAD';
                    detail := pg_catalog.jsonb_build_object('reason', 'non_positive_or_invalid_quantity', 'item', v_item);
                    RETURN NEXT;
                    RETURN;
                END IF;
            END IF;
            IF v_item ? 'discount_pct' THEN
                v_disc := graphlode_brain.try_parse_numeric(v_item->>'discount_pct');
                IF v_disc IS NULL OR v_disc < 0 OR v_disc > 100 THEN
                    rule_id := '_payload_guard'; rule_kind := 'MUTATION_GUARD'; rule_tag := 'payload_integrity';
                    source_doc_id := NULL; severity := 'BLOCK'; violation_code := 'CB_INVALID_PAYLOAD';
                    detail := pg_catalog.jsonb_build_object('reason', 'invalid_discount_pct', 'item', v_item);
                    RETURN NEXT;
                    RETURN;
                END IF;
            END IF;
            IF v_item ? 'unit_price' THEN
                v_unit_p := graphlode_brain.try_parse_numeric(v_item->>'unit_price');
                IF v_unit_p IS NULL OR v_unit_p < 0 THEN
                    rule_id := '_payload_guard'; rule_kind := 'MUTATION_GUARD'; rule_tag := 'payload_integrity';
                    source_doc_id := NULL; severity := 'BLOCK'; violation_code := 'CB_INVALID_PAYLOAD';
                    detail := pg_catalog.jsonb_build_object('reason', 'invalid_unit_price', 'item', v_item);
                    RETURN NEXT;
                    RETURN;
                END IF;
            END IF;
            IF v_item ? 'total_price' THEN
                v_total_p := graphlode_brain.try_parse_numeric(v_item->>'total_price');
                IF v_total_p IS NULL OR v_total_p < 0 THEN
                    rule_id := '_payload_guard'; rule_kind := 'MUTATION_GUARD'; rule_tag := 'payload_integrity';
                    source_doc_id := NULL; severity := 'BLOCK'; violation_code := 'CB_INVALID_PAYLOAD';
                    detail := pg_catalog.jsonb_build_object('reason', 'invalid_total_price', 'item', v_item);
                    RETURN NEXT;
                    RETURN;
                END IF;
            END IF;
        END LOOP;
    END IF;

    -- DB-verified internal waiver resolution (entity-scoped, future-dated rejected, fail-closed casts)
    v_waiver_id := NULLIF(pg_catalog.btrim(COALESCE(p_waiver_evidence_id, '')), '');
    IF v_waiver_id IS NOT NULL THEN
        SELECT ed.doc_type, ed.linked_node_id, ed.metadata, ed.doc_ts
          INTO v_ev_doc_type, v_ev_linked_node, v_ev_meta, v_ev_ts
          FROM graphlode_brain.evidence_docs ed
         WHERE ed.tenant_id = p_tenant_id
           AND ed.evidence_id = v_waiver_id;

        IF FOUND
           AND (v_ev_meta->'author_is_internal_staff') = 'true'::jsonb
           AND (v_ev_ts IS NULL OR v_ev_ts <= now()) THEN

            -- Safe fail-closed parsing of optional expires_at
            v_expires_ok := TRUE;
            IF (v_ev_meta ? 'expires_at')
               AND pg_catalog.jsonb_typeof(v_ev_meta->'expires_at') <> 'null' THEN
                BEGIN
                    v_ev_expires_at := NULLIF(pg_catalog.btrim(COALESCE(v_ev_meta->>'expires_at', '')), '')::TIMESTAMPTZ;
                    IF v_ev_expires_at IS NULL OR v_ev_expires_at < now() THEN
                        v_expires_ok := FALSE;
                    END IF;
                EXCEPTION WHEN OTHERS THEN
                    v_expires_ok := FALSE;
                END;
            END IF;

            -- Entity linkage check: prevent cross-entity waiver replay across unrelated deals!
            v_entity_linked := FALSE;
            IF v_ev_linked_node IS NULL THEN
                -- Unlinked waiver only valid if explicitly marked tenant_wide
                v_entity_linked := (COALESCE(v_ev_meta->>'waiver_scope', '') = 'tenant_wide');
            ELSE
                v_payload_node_id := NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'node_id', '')), '');
                v_payload_opp_id  := NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'opportunity_id', '')), '');
                v_payload_agr_id  := NULLIF(pg_catalog.btrim(COALESCE(p_payload->>'agreement_id', '')), '');

                IF v_payload_node_id = v_ev_linked_node
                   OR (v_payload_opp_id IS NOT NULL
                       AND (v_ev_linked_node = v_payload_opp_id
                            OR v_ev_linked_node = 'opportunity:' || v_payload_opp_id))
                   OR (v_payload_agr_id IS NOT NULL
                       AND (v_ev_linked_node = v_payload_agr_id
                            OR v_ev_linked_node = 'agreement:' || v_payload_agr_id)) THEN
                    v_entity_linked := TRUE;
                ELSIF v_payload_node_id IS NOT NULL THEN
                    SELECT EXISTS (
                        SELECT 1
                          FROM graphlode_brain.edges e
                         WHERE e.tenant_id = p_tenant_id
                           AND e.src_node_id = v_payload_node_id
                           AND e.dst_node_id = v_ev_linked_node
                           AND e.edge_type IN ('FOR_OPPORTUNITY', 'WORK_EVENT_FOR_AGREEMENT', 'UNDER_AGREEMENT')
                    ) INTO v_entity_linked;
                END IF;
            END IF;

            IF v_expires_ok AND v_entity_linked THEN
                FOR r_w IN
                    SELECT mr.rule_tag, mr.ast_predicate
                      FROM graphlode_brain.mined_rules mr
                     WHERE mr.tenant_id = p_tenant_id
                       AND mr.rule_kind = 'MUTATION_GUARD'
                       AND mr.severity = 'WAIVER'
                       AND (mr.ast_predicate->>'op') = 'waiver_policy'
                       AND (mr.status = 'CUSTOMER_APPROVED' OR (p_include_draft AND mr.status = 'DRAFT'))
                LOOP
                    IF pg_catalog.jsonb_typeof(r_w.ast_predicate->'allowed_doc_types') = 'array' THEN
                        SELECT COALESCE(array_agg(t), ARRAY['WaiverNote', 'Email', 'EmailMessage']::TEXT[])
                          INTO v_allowed_dtypes
                          FROM pg_catalog.jsonb_array_elements_text(r_w.ast_predicate->'allowed_doc_types') AS t;
                    ELSE
                        v_allowed_dtypes := ARRAY['WaiverNote', 'Email', 'EmailMessage']::TEXT[];
                    END IF;

                    IF NOT (v_ev_doc_type = ANY(v_allowed_dtypes)) THEN
                        CONTINUE;
                    END IF;

                    v_max_age_days := NULL;
                    IF (r_w.ast_predicate ? 'max_age_days')
                       AND pg_catalog.jsonb_typeof(r_w.ast_predicate->'max_age_days') = 'number' THEN
                        BEGIN
                            v_max_age_days := (r_w.ast_predicate->>'max_age_days')::INTEGER;
                        EXCEPTION WHEN OTHERS THEN
                            CONTINUE;
                        END;
                    END IF;
                    IF v_max_age_days IS NOT NULL THEN
                        IF v_ev_ts IS NULL OR v_ev_ts < (now() - pg_catalog.make_interval(days => v_max_age_days)) THEN
                            CONTINUE;
                        END IF;
                    END IF;

                    v_waived_tags := pg_catalog.array_append(v_waived_tags, r_w.rule_tag);
                    SELECT v_waived_tags || COALESCE(array_agg(t), ARRAY[]::TEXT[])
                      INTO v_waived_tags
                      FROM pg_catalog.jsonb_array_elements_text(r_w.ast_predicate->'target_rule_tags') AS t;
                END LOOP;
            END IF;
        END IF;
    END IF;

    -- Evaluate active MUTATION_GUARD rules (RLS guarantees org:default + session scopes)
    FOR r_rule IN
        SELECT mr.rule_id, mr.rule_kind, mr.rule_tag, mr.source_doc_id, mr.severity, mr.ast_predicate
          FROM graphlode_brain.mined_rules mr
         WHERE mr.tenant_id = p_tenant_id
           AND mr.rule_kind = 'MUTATION_GUARD'
           AND mr.severity IN ('BLOCK', 'WARN')
           AND (mr.status = 'CUSTOMER_APPROVED' OR (p_include_draft AND mr.status = 'DRAFT'))
           AND (p_rule_tags IS NULL OR mr.rule_tag = ANY(p_rule_tags))
         ORDER BY CASE mr.severity WHEN 'BLOCK' THEN 0 ELSE 1 END, mr.rule_id ASC
    LOOP
        v_eval := graphlode_brain.eval_brain_ast_node(
            p_tenant_id, r_rule.ast_predicate, p_payload, v_waived_tags, r_rule.rule_tag, 0
        );
        IF COALESCE((v_eval->>'violated')::BOOLEAN, FALSE) THEN
            rule_id        := r_rule.rule_id;
            rule_kind      := r_rule.rule_kind;
            rule_tag       := r_rule.rule_tag;
            source_doc_id  := r_rule.source_doc_id;
            severity       := r_rule.severity;
            violation_code := COALESCE(v_eval->>'violation_code', 'CB_POLICY_VIOLATION');
            detail         := COALESCE(v_eval->'detail', '{}'::jsonb);
            RETURN NEXT;
        END IF;
    END LOOP;
END;
$$;

CREATE OR REPLACE FUNCTION graphlode_brain.sp_verify_data_access(
    p_tenant_id         TEXT,
    p_requester_role    TEXT,
    p_requester_contact TEXT,
    p_target_kind       TEXT,
    p_target_id         TEXT,
    p_include_draft     BOOLEAN DEFAULT FALSE
)
RETURNS TABLE (
    rule_id        TEXT,
    rule_tag       TEXT,
    violation_code TEXT,
    detail         JSONB
)
LANGUAGE plpgsql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, graphlode_brain, graphlode
AS $$
DECLARE
    v_session_tid     TEXT;
    v_scopes_raw      TEXT;
    v_clean_target    TEXT;
    v_req_contact     TEXT;
    v_match_count     INTEGER;
    v_is_internal     BOOLEAN;
    v_cls_status      TEXT;
    v_node_id         TEXT;
    v_node_type       TEXT;
    v_node_ext        TEXT;
    v_node_attrs      JSONB;
    v_req_account     TEXT;
    v_tgt_account     TEXT;
    v_tgt_contact     TEXT;
    v_guard_rule_id   TEXT;
    v_blocked_types   TEXT[] := ARRAY['Lead', 'User'];
    v_linked_total    INTEGER;
    v_linked_internal INTEGER;
    r_rule            RECORD;
BEGIN
    v_session_tid := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_session_tid IS NULL OR p_tenant_id IS DISTINCT FROM v_session_tid THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_session_tid, NULL,
            pg_catalog.jsonb_build_object('reason', 'brain_access_tenant_context_mismatch')
        );
    END IF;

    v_scopes_raw := NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), '');
    IF v_scopes_raw IS NULL THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_session_tid, NULL,
            pg_catalog.jsonb_build_object('reason', 'brain_access_scopes_unset')
        );
    END IF;

    IF NOT EXISTS (SELECT 1 FROM graphlode.tenants t WHERE t.tenant_id = p_tenant_id) THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', p_tenant_id, NULL,
            pg_catalog.jsonb_build_object('reason', 'tenant_not_found', 'target_tenant_id', p_tenant_id)
        );
    END IF;

    IF p_target_kind NOT IN ('NODE', 'EVIDENCE_DOC') THEN
        PERFORM graphlode.raise_gl_error(
            'GL010', 'SopPolicyViolationError', p_tenant_id, NULL,
            pg_catalog.jsonb_build_object('error_code', 'GL010', 'reason', 'invalid_target_kind', 'target_kind', p_target_kind)
        );
    END IF;

    IF p_requester_role = 'INTERNAL_STAFF' THEN
        RETURN;
    END IF;

    v_clean_target := pg_catalog.btrim(COALESCE(p_target_id, ''));
    v_req_contact  := NULLIF(pg_catalog.btrim(COALESCE(p_requester_contact, '')), '');

    -- Pull configured blocked_node_types from any active ACCESS_GUARD rule
    FOR r_rule IN
        SELECT mr.rule_id, mr.rule_tag, mr.ast_predicate
          FROM graphlode_brain.mined_rules mr
         WHERE mr.tenant_id = p_tenant_id
           AND mr.rule_kind = 'ACCESS_GUARD'
           AND (mr.status = 'CUSTOMER_APPROVED' OR (p_include_draft AND mr.status = 'DRAFT'))
         ORDER BY mr.rule_id ASC
    LOOP
        IF v_guard_rule_id IS NULL THEN
            v_guard_rule_id := r_rule.rule_id;
        END IF;
        IF pg_catalog.jsonb_typeof(r_rule.ast_predicate->'blocked_node_types') = 'array' THEN
            SELECT COALESCE(array_agg(DISTINCT val), v_blocked_types)
              INTO v_blocked_types
              FROM (
                  SELECT unnest(v_blocked_types) AS val
                  UNION
                  SELECT elem FROM pg_catalog.jsonb_array_elements_text(r_rule.ast_predicate->'blocked_node_types') AS elem
              ) u;
        END IF;
    END LOOP;

    IF p_target_kind = 'EVIDENCE_DOC' THEN
        -- Exact PK match first; if external_id fallback matches >1 row, fail closed without leaking title
        SELECT ed.is_internal_only, ed.classification_status
          INTO v_is_internal, v_cls_status
          FROM graphlode_brain.evidence_docs ed
         WHERE ed.tenant_id = p_tenant_id
           AND ed.evidence_id = v_clean_target;

        IF NOT FOUND THEN
            SELECT count(*)
              INTO v_match_count
              FROM graphlode_brain.evidence_docs ed
             WHERE ed.tenant_id = p_tenant_id
               AND ed.external_id = v_clean_target;

            IF v_match_count = 1 THEN
                SELECT ed.is_internal_only, ed.classification_status
                  INTO v_is_internal, v_cls_status
                  FROM graphlode_brain.evidence_docs ed
                 WHERE ed.tenant_id = p_tenant_id
                   AND ed.external_id = v_clean_target;
            ELSE
                -- Uniform CB_CONFIDENTIAL_INTERNAL_DOC prevents existence oracle & ambiguous match bypass
                rule_id        := COALESCE(v_guard_rule_id, '_fail_closed_access');
                rule_tag       := 'confidential_doc_guard';
                violation_code := 'CB_CONFIDENTIAL_INTERNAL_DOC';
                detail         := pg_catalog.jsonb_build_object('target_kind', p_target_kind, 'target_id', v_clean_target);
                RETURN NEXT;
                RETURN;
            END IF;
        END IF;

        -- Fail-closed: external callers can ONLY read docs explicitly confirmed Public (zero title leak!)
        IF v_is_internal IS TRUE OR v_cls_status <> 'CUSTOMER_CONFIRMED' THEN
            rule_id        := COALESCE(v_guard_rule_id, '_fail_closed_access');
            rule_tag       := 'confidential_doc_guard';
            violation_code := 'CB_CONFIDENTIAL_INTERNAL_DOC';
            detail         := pg_catalog.jsonb_build_object('target_kind', p_target_kind, 'target_id', v_clean_target);
            RETURN NEXT;
        END IF;
        RETURN;
    END IF;

    -- p_target_kind = 'NODE': deterministic PK match first, reject ambiguous external_id matches
    SELECT n.node_id, n.node_type, n.external_id, n.attributes
      INTO v_node_id, v_node_type, v_node_ext, v_node_attrs
      FROM graphlode_brain.nodes n
     WHERE n.tenant_id = p_tenant_id
       AND n.node_id = v_clean_target;

    IF NOT FOUND THEN
        SELECT count(*)
          INTO v_match_count
          FROM graphlode_brain.nodes n
         WHERE n.tenant_id = p_tenant_id
           AND n.external_id = v_clean_target;

        IF v_match_count = 1 THEN
            SELECT n.node_id, n.node_type, n.external_id, n.attributes
              INTO v_node_id, v_node_type, v_node_ext, v_node_attrs
              FROM graphlode_brain.nodes n
             WHERE n.tenant_id = p_tenant_id
               AND n.external_id = v_clean_target;
        ELSE
            rule_id        := COALESCE(v_guard_rule_id, '_fail_closed_access');
            rule_tag       := 'data_access_isolation';
            violation_code := CASE WHEN v_match_count > 1 THEN 'CB_AMBIGUOUS_TARGET_DENY' ELSE 'CB_TARGET_NOT_FOUND_DENY' END;
            detail         := pg_catalog.jsonb_build_object('target_kind', p_target_kind, 'target_id', v_clean_target);
            RETURN NEXT;
            RETURN;
        END IF;
    END IF;

    IF v_node_type = ANY(v_blocked_types) THEN
        rule_id        := COALESCE(v_guard_rule_id, '_fail_closed_access');
        rule_tag       := 'data_access_isolation';
        violation_code := 'CB_PRIVATE_CUSTOMER_ISOLATION';
        detail         := pg_catalog.jsonb_build_object('node_type', v_node_type, 'reason', 'blocked_internal_node_type');
        RETURN NEXT;
        RETURN;
    END IF;

    -- Explicit public catalog allowlist: Product nodes (unless marked internal)
    IF v_node_type = 'Product' THEN
        IF (v_node_attrs->'is_internal_only') = 'true'::jsonb THEN
            rule_id        := COALESCE(v_guard_rule_id, '_fail_closed_access');
            rule_tag       := 'confidential_doc_guard';
            violation_code := 'CB_CONFIDENTIAL_INTERNAL_DOC';
            detail         := pg_catalog.jsonb_build_object('target_id', v_clean_target);
            RETURN NEXT;
        END IF;
        RETURN;
    END IF;

    -- KnowledgeDoc node: require >=1 linked evidence_doc and ALL linked docs confirmed Public (no title leak!)
    IF v_node_type = 'KnowledgeDoc' THEN
        SELECT count(*),
               count(*) FILTER (WHERE ed.is_internal_only IS TRUE OR ed.classification_status <> 'CUSTOMER_CONFIRMED')
          INTO v_linked_total, v_linked_internal
          FROM graphlode_brain.evidence_docs ed
         WHERE ed.tenant_id = p_tenant_id
           AND (ed.linked_node_id = v_node_id OR ed.external_id = v_node_ext);
        IF v_linked_total = 0 OR v_linked_internal > 0 THEN
            rule_id        := COALESCE(v_guard_rule_id, '_fail_closed_access');
            rule_tag       := 'confidential_doc_guard';
            violation_code := 'CB_CONFIDENTIAL_INTERNAL_DOC';
            detail         := pg_catalog.jsonb_build_object('target_id', v_clean_target);
            RETURN NEXT;
        END IF;
        RETURN;
    END IF;

    -- All remaining node types (including Contact, Account, Case, Order, Quote, WorkEvent,
    -- Agreement, CustomEntity, Invoice, etc.) are DENY-BY-DEFAULT unless verified external identity owns them!
    IF v_req_contact IS NULL THEN
        rule_id        := COALESCE(v_guard_rule_id, '_fail_closed_access');
        rule_tag       := 'data_access_isolation';
        violation_code := 'CB_PRIVATE_CUSTOMER_ISOLATION';
        detail         := pg_catalog.jsonb_build_object(
            'reason', 'missing_requester_contact',
            'target_node_type', v_node_type,
            'target_id', v_clean_target
        );
        RETURN NEXT;
        RETURN;
    END IF;

    -- Resolve external requester's Account via Contact node
    SELECT NULLIF(pg_catalog.btrim(COALESCE(n.attributes->>'account_id', '')), '')
      INTO v_req_account
      FROM graphlode_brain.nodes n
     WHERE n.tenant_id = p_tenant_id
       AND n.node_type = 'Contact'
       AND (n.node_id = v_req_contact OR n.external_id = v_req_contact)
     ORDER BY (n.node_id = v_req_contact) DESC, n.node_id ASC
     LIMIT 1;

    IF v_node_type = 'Contact' THEN
        IF v_node_ext = v_req_contact OR v_node_id = v_req_contact THEN
            RETURN;
        END IF;
    ELSIF v_node_type = 'Account' THEN
        IF v_req_account IS NOT NULL
           AND (v_node_ext = v_req_account
                OR v_node_id = v_req_account
                OR NULLIF(pg_catalog.btrim(COALESCE(v_node_attrs->>'tenant_id', '')), '') = v_req_account) THEN
            RETURN;
        END IF;
    ELSE
        v_tgt_contact := NULLIF(pg_catalog.btrim(COALESCE(v_node_attrs->>'contact_id', '')), '');
        v_tgt_account := NULLIF(pg_catalog.btrim(COALESCE(v_node_attrs->>'account_id', '')), '');
        IF (v_tgt_contact IS NOT NULL AND v_tgt_contact = v_req_contact)
           OR (v_req_account IS NOT NULL AND v_tgt_account IS NOT NULL AND v_tgt_account = v_req_account) THEN
            RETURN;
        END IF;
    END IF;

    rule_id        := COALESCE(v_guard_rule_id, '_fail_closed_access');
    rule_tag       := 'data_access_isolation';
    violation_code := 'CB_PRIVATE_CUSTOMER_ISOLATION';
    detail         := pg_catalog.jsonb_build_object(
        'requester_contact', v_req_contact,
        'target_node_type', v_node_type,
        'target_id', v_clean_target
    );
    RETURN NEXT;
END;
$$;

CREATE OR REPLACE FUNCTION graphlode_brain.sp_verify_workflow_transition(
    p_tenant_id       TEXT,
    p_process_id      TEXT,
    p_recorded_stage  TEXT,
    p_inferred_stage  TEXT,
    p_log_odds_margin NUMERIC,
    p_include_draft   BOOLEAN DEFAULT FALSE
)
RETURNS TABLE (
    rule_id        TEXT,
    rule_tag       TEXT,
    severity       TEXT,
    violation_code TEXT,
    detail         JSONB
)
LANGUAGE plpgsql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, graphlode_brain, graphlode
AS $$
DECLARE
    v_session_tid TEXT;
    v_scopes_raw  TEXT;
    v_min_margin  NUMERIC;
    r_rule        RECORD;
BEGIN
    v_session_tid := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_session_tid IS NULL OR p_tenant_id IS DISTINCT FROM v_session_tid THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_session_tid, NULL,
            pg_catalog.jsonb_build_object('reason', 'brain_workflow_tenant_context_mismatch')
        );
    END IF;

    v_scopes_raw := NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), '');
    IF v_scopes_raw IS NULL THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_session_tid, NULL,
            pg_catalog.jsonb_build_object('reason', 'brain_access_scopes_unset')
        );
    END IF;

    IF NOT EXISTS (SELECT 1 FROM graphlode.tenants t WHERE t.tenant_id = p_tenant_id) THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', p_tenant_id, NULL,
            pg_catalog.jsonb_build_object('reason', 'tenant_not_found', 'target_tenant_id', p_tenant_id)
        );
    END IF;

    FOR r_rule IN
        SELECT mr.rule_id, mr.rule_tag, mr.severity, mr.ast_predicate
          FROM graphlode_brain.mined_rules mr
         WHERE mr.tenant_id = p_tenant_id
           AND mr.rule_kind = 'WORKFLOW_GUARD'
           AND (mr.ast_predicate->>'op') = 'workflow_stage_check'
           AND (mr.ast_predicate->>'process_id') = p_process_id
           AND (mr.status = 'CUSTOMER_APPROVED' OR (p_include_draft AND mr.status = 'DRAFT'))
         ORDER BY mr.rule_id ASC
    LOOP
        v_min_margin := COALESCE(graphlode_brain.try_parse_numeric(r_rule.ast_predicate->>'min_log_odds_margin'), 0);
        IF p_recorded_stage IS DISTINCT FROM p_inferred_stage
           AND COALESCE(p_log_odds_margin, 0) >= v_min_margin THEN
            rule_id        := r_rule.rule_id;
            rule_tag       := r_rule.rule_tag;
            severity       := r_rule.severity;
            violation_code := 'CB_STAGE_ACTIVITY_MISMATCH';
            detail         := pg_catalog.jsonb_build_object(
                'process_id', p_process_id,
                'recorded_stage', p_recorded_stage,
                'inferred_stage', p_inferred_stage,
                'log_odds_margin', p_log_odds_margin,
                'min_log_odds_margin', v_min_margin
            );
            RETURN NEXT;
        END IF;
    END LOOP;
END;
$$;

-- ============================================================================
-- 7. Single-Source SQL SHA-256 Audit Chain Verifiers (Full & O(delta) Tail)
-- ============================================================================
CREATE OR REPLACE FUNCTION graphlode_brain.verify_brain_audit_chain(p_tenant_id TEXT)
RETURNS TABLE (
    valid            BOOLEAN,
    checked_rows     BIGINT,
    first_broken_seq BIGINT,
    expected_hash    CHAR(64),
    actual_hash      CHAR(64)
)
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, graphlode_brain, graphlode
AS $$
DECLARE
    v_session_tid       TEXT;
    v_scopes_raw        TEXT;
    v_total             BIGINT;
    v_idx               BIGINT := 0;
    v_running_prev_hash CHAR(64) := pg_catalog.repeat('0', 64);
    v_computed_payload  CHAR(64);
    v_computed_hash     CHAR(64);
    r                   RECORD;
BEGIN
    v_session_tid := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_session_tid IS NULL OR p_tenant_id IS DISTINCT FROM v_session_tid THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_session_tid, NULL,
            pg_catalog.jsonb_build_object('reason', 'brain_audit_tenant_context_mismatch')
        );
    END IF;

    v_scopes_raw := NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), '');
    IF v_scopes_raw IS NULL
       OR NOT ('org:default' = ANY(pg_catalog.string_to_array(v_scopes_raw, ','))) THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_session_tid, NULL,
            pg_catalog.jsonb_build_object('reason', 'brain_audit_requires_org_default_scope')
        );
    END IF;

    IF NOT EXISTS (SELECT 1 FROM graphlode.tenants t WHERE t.tenant_id = p_tenant_id) THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', p_tenant_id, NULL,
            pg_catalog.jsonb_build_object('reason', 'tenant_not_found', 'target_tenant_id', p_tenant_id)
        );
    END IF;

    SELECT count(*) INTO v_total FROM graphlode_brain.audit_trail a WHERE a.tenant_id = p_tenant_id;
    IF v_total = 0 THEN
        RETURN QUERY SELECT true, 0::BIGINT, NULL::BIGINT, NULL::CHAR(64), NULL::CHAR(64);
        RETURN;
    END IF;

    FOR r IN
        SELECT a.tenant_id, a.tenant_seq, a.event_type, a.actor, a.subject_id,
               a.verdict, a.payload, a.payload_sha256, a.access_scope, a.created_at,
               a.prev_hash, a.entry_hash
          FROM graphlode_brain.audit_trail a
         WHERE a.tenant_id = p_tenant_id
         ORDER BY a.tenant_seq ASC
    LOOP
        v_idx := v_idx + 1;
        v_computed_payload := pg_catalog.encode(
            pg_catalog.sha256(pg_catalog.convert_to(r.payload::TEXT, 'UTF8')),
            'hex'
        )::CHAR(64);
        v_computed_hash := graphlode_brain.compute_brain_audit_hash(
            r.tenant_id, v_idx, r.event_type, r.actor, r.subject_id,
            r.verdict, v_computed_payload, r.access_scope, r.created_at, v_running_prev_hash
        );
        IF r.tenant_seq <> v_idx
           OR r.payload_sha256 <> v_computed_payload
           OR r.prev_hash <> v_running_prev_hash
           OR r.entry_hash <> v_computed_hash THEN
            RETURN QUERY SELECT false, v_total, r.tenant_seq, v_computed_hash, r.entry_hash;
            RETURN;
        END IF;
        v_running_prev_hash := r.entry_hash;
    END LOOP;

    IF pg_catalog.current_setting('transaction_read_only') <> 'on' THEN
        PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(p_tenant_id, 3));
        INSERT INTO graphlode_brain.audit_checkpoints (tenant_id, last_seq, head_hash, updated_at)
        VALUES (p_tenant_id, v_total, v_running_prev_hash, now())
        ON CONFLICT (tenant_id) DO UPDATE
           SET last_seq   = EXCLUDED.last_seq,
               head_hash  = EXCLUDED.head_hash,
               updated_at = EXCLUDED.updated_at
         WHERE EXCLUDED.last_seq > graphlode_brain.audit_checkpoints.last_seq;
    END IF;

    RETURN QUERY SELECT true, v_total, NULL::BIGINT, NULL::CHAR(64), NULL::CHAR(64);
END;
$$;

CREATE OR REPLACE FUNCTION graphlode_brain.verify_brain_audit_chain_tail(p_tenant_id TEXT)
RETURNS TABLE (
    valid            BOOLEAN,
    checked_rows     BIGINT,
    first_broken_seq BIGINT,
    expected_hash    CHAR(64),
    actual_hash      CHAR(64)
)
LANGUAGE plpgsql
VOLATILE
SECURITY INVOKER
SET search_path = pg_catalog, graphlode_brain, graphlode
AS $$
DECLARE
    v_session_tid       TEXT;
    v_scopes_raw        TEXT;
    v_cp_seq            BIGINT;
    v_cp_hash           CHAR(64);
    v_anchor_hash       CHAR(64);
    v_total             BIGINT;
    v_idx               BIGINT;
    v_running_prev_hash CHAR(64);
    v_computed_payload  CHAR(64);
    v_computed_hash     CHAR(64);
    v_tail_count        BIGINT := 0;
    r                   RECORD;
BEGIN
    v_session_tid := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_session_tid IS NULL OR p_tenant_id IS DISTINCT FROM v_session_tid THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_session_tid, NULL,
            pg_catalog.jsonb_build_object('reason', 'brain_audit_tail_tenant_context_mismatch')
        );
    END IF;

    v_scopes_raw := NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), '');
    IF v_scopes_raw IS NULL
       OR NOT ('org:default' = ANY(pg_catalog.string_to_array(v_scopes_raw, ','))) THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_session_tid, NULL,
            pg_catalog.jsonb_build_object('reason', 'brain_audit_requires_org_default_scope')
        );
    END IF;

    IF NOT EXISTS (SELECT 1 FROM graphlode.tenants t WHERE t.tenant_id = p_tenant_id) THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', p_tenant_id, NULL,
            pg_catalog.jsonb_build_object('reason', 'tenant_not_found', 'target_tenant_id', p_tenant_id)
        );
    END IF;

    SELECT ac.last_seq, ac.head_hash
      INTO v_cp_seq, v_cp_hash
      FROM graphlode_brain.audit_checkpoints ac
     WHERE ac.tenant_id = p_tenant_id;

    IF v_cp_seq IS NULL OR v_cp_seq <= 0 THEN
        RETURN QUERY SELECT * FROM graphlode_brain.verify_brain_audit_chain(p_tenant_id);
        RETURN;
    END IF;

    SELECT a.entry_hash INTO v_anchor_hash
      FROM graphlode_brain.audit_trail a
     WHERE a.tenant_id = p_tenant_id AND a.tenant_seq = v_cp_seq;

    IF v_anchor_hash IS NULL OR v_anchor_hash <> v_cp_hash THEN
        RETURN QUERY SELECT * FROM graphlode_brain.verify_brain_audit_chain(p_tenant_id);
        RETURN;
    END IF;

    SELECT count(*) INTO v_total FROM graphlode_brain.audit_trail a WHERE a.tenant_id = p_tenant_id;
    v_idx := v_cp_seq;
    v_running_prev_hash := v_cp_hash;

    FOR r IN
        SELECT a.tenant_id, a.tenant_seq, a.event_type, a.actor, a.subject_id,
               a.verdict, a.payload, a.payload_sha256, a.access_scope, a.created_at,
               a.prev_hash, a.entry_hash
          FROM graphlode_brain.audit_trail a
         WHERE a.tenant_id = p_tenant_id
           AND a.tenant_seq > v_cp_seq
         ORDER BY a.tenant_seq ASC
    LOOP
        v_idx := v_idx + 1;
        v_tail_count := v_tail_count + 1;
        v_computed_payload := pg_catalog.encode(
            pg_catalog.sha256(pg_catalog.convert_to(r.payload::TEXT, 'UTF8')),
            'hex'
        )::CHAR(64);
        v_computed_hash := graphlode_brain.compute_brain_audit_hash(
            r.tenant_id, v_idx, r.event_type, r.actor, r.subject_id,
            r.verdict, v_computed_payload, r.access_scope, r.created_at, v_running_prev_hash
        );
        IF r.tenant_seq <> v_idx
           OR r.payload_sha256 <> v_computed_payload
           OR r.prev_hash <> v_running_prev_hash
           OR r.entry_hash <> v_computed_hash THEN
            RETURN QUERY SELECT false, v_tail_count, r.tenant_seq, v_computed_hash, r.entry_hash;
            RETURN;
        END IF;
        v_running_prev_hash := r.entry_hash;
    END LOOP;

    IF v_idx <> v_total THEN
        RETURN QUERY SELECT * FROM graphlode_brain.verify_brain_audit_chain(p_tenant_id);
        RETURN;
    END IF;

    RETURN QUERY SELECT true, v_tail_count, NULL::BIGINT, NULL::CHAR(64), NULL::CHAR(64);
END;
$$;

-- ============================================================================
-- 8. Explicit Function Grants (Least Privilege: graphlode_app + graphlode_owner only)
-- ============================================================================
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA graphlode_brain
    FROM PUBLIC, graphlode_app, graphlode_control, graphlode_graph_writer;

GRANT EXECUTE ON FUNCTION
    graphlode_brain.try_parse_numeric(TEXT),
    graphlode_brain.validate_brain_ast_predicate(TEXT, JSONB, INTEGER),
    graphlode_brain.compute_brain_audit_hash(TEXT, BIGINT, TEXT, TEXT, TEXT, TEXT, CHAR(64), TEXT, TIMESTAMPTZ, CHAR(64)),
    graphlode_brain.eval_brain_ast_node(TEXT, JSONB, JSONB, TEXT[], TEXT, INTEGER),
    graphlode_brain.sp_verify_payload(TEXT, JSONB, BOOLEAN, TEXT, TEXT[]),
    graphlode_brain.sp_verify_data_access(TEXT, TEXT, TEXT, TEXT, TEXT, BOOLEAN),
    graphlode_brain.sp_verify_workflow_transition(TEXT, TEXT, TEXT, TEXT, NUMERIC, BOOLEAN),
    graphlode_brain.verify_brain_audit_chain(TEXT),
    graphlode_brain.verify_brain_audit_chain_tail(TEXT)
    TO graphlode_app;

RESET ROLE;
