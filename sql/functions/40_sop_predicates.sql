-- sql/functions/40_sop_predicates.sql
-- Repeatable module:
--   1. Closed deterministic JSONB `condition_ast` validator & evaluator (ZERO dynamic EXECUTE)
--      supporting all v0.2.0 operators PLUS TRIZ-03 generic composable primitives
--      (`ts_diff_hours`, `field_cmp_field`, `array_any_match`, `coalesce_field`)
--   2. Hardened `trg_sop_predicate_lifecycle` rejecting direct `INSERT` as `SDM_SIGNED_OFF`
--      and rejecting tautological `REQUIRE_BUCKET` configs (`applies_to_buckets = ARRAY[required_bucket]`)

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions;
SET LOCAL ROLE graphlode_owner;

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
    v_lkey     TEXT;
    v_rkey     TEXT;
    v_cmp      TEXT;
    v_mode     TEXT;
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
            'GL010', 'SopPolicyViolationError', v_tid, NULL,
            pg_catalog.jsonb_build_object(
                'error_code', 'GL010', 'reason', 'condition_ast_depth_exceeded', 'max_depth', 16,
                'remediation_hint', 'Flatten nested condition_ast boolean expressions to depth <= 16.'
            )
        );
    END IF;

    IF p_ast IS NULL OR pg_catalog.jsonb_typeof(p_ast) <> 'object' THEN
        PERFORM graphlode.raise_gl_error(
            'GL010', 'SopPolicyViolationError', v_tid, NULL,
            pg_catalog.jsonb_build_object(
                'error_code', 'GL010', 'reason', 'invalid_condition_ast',
                'remediation_hint', 'condition_ast must be a JSON object with a supported op field.'
            )
        );
    END IF;

    v_op := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'op', '')), '');
    IF v_op IS NULL THEN
        PERFORM graphlode.raise_gl_error(
            'GL010', 'SopPolicyViolationError', v_tid, NULL,
            pg_catalog.jsonb_build_object(
                'error_code', 'GL010', 'reason', 'invalid_condition_ast',
                'remediation_hint', 'Missing required op field in condition_ast node.'
            )
        );
    END IF;

    -- Boolean composition
    IF v_op IN ('and', 'or') THEN
        v_args := p_ast->'args';
        IF v_args IS NULL OR pg_catalog.jsonb_typeof(v_args) <> 'array'
           OR pg_catalog.jsonb_array_length(v_args) < 1 OR pg_catalog.jsonb_array_length(v_args) > 64
        THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'op', v_op, 'reason', 'invalid_condition_ast',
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
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010', 'reason', 'condition_ast_too_large', 'max_nodes', 128,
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
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'op', 'not', 'reason', 'invalid_condition_ast',
                    'remediation_hint', 'Boolean not node requires arg object or single-element args array.'
                )
            );
        END IF;
        v_cnt := v_cnt + v_sub;
        IF v_cnt > 128 THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'reason', 'condition_ast_too_large', 'max_nodes', 128,
                    'remediation_hint', 'Reduce condition_ast size to <= 128 total AST nodes.'
                )
            );
        END IF;
        RETURN v_cnt;

    ELSIF v_op IN (
        'field_eq', 'field_ne', 'field_in', 'num_gt', 'num_gte', 'num_lt', 'num_lte',
        'field_missing_or_empty', 'field_truthy'
    ) THEN
        v_key := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'key', '')), '');
        IF v_key IS NULL OR v_key !~ '^[A-Za-z0-9_.-]{1,64}$' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'op', v_op, 'key', v_key, 'reason', 'invalid_condition_ast',
                    'remediation_hint', 'Leaf field predicate requires key matching ^[A-Za-z0-9_.-]{1,64}$.'
                )
            );
        END IF;

        v_source := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'source', '')), '');
        IF v_source IS NOT NULL THEN
            IF v_source NOT IN ('custom_fields', 'work_event', 'work_events', 'agreement', 'agreements', 'engineer', 'engineers', 'ledger', 'entry') THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010', 'op', v_op, 'source', v_source, 'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Unsupported condition_ast source; allowed: custom_fields, work_event, agreement, engineer, ledger.'
                    )
                );
            END IF;

            IF v_source IN ('work_event', 'work_events')
               AND v_key NOT IN ('priority_level', 'urgency_tier', 'escalation_tier', 'urgency_protocol', 'external_source_model', 'net_hours', 'debit_hours', 'service_timestamp', 'rate_tier', 'ci_asset_refs')
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010', 'op', v_op, 'source', v_source, 'key', v_key, 'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Unsupported work_event key in condition_ast.'
                    )
                );
            ELSIF v_source IN ('agreement', 'agreements')
              AND v_key NOT IN ('commercial_archetype', 'archetype', 'external_agreement_ref', 'prepaid_hours_cap', 'prepaid_reset_cadence', 'ruleset_status')
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010', 'op', v_op, 'source', v_source, 'key', v_key, 'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Unsupported agreement key in condition_ast.'
                    )
                );
            ELSIF v_source IN ('engineer', 'engineers')
              AND v_key NOT IN ('engineer_id', 'skill_tags', 'held_clearances', 'loaded_hourly_cost')
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010', 'op', v_op, 'source', v_source, 'key', v_key, 'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Unsupported engineer key in condition_ast.'
                    )
                );
            ELSIF v_source IN ('ledger', 'entry')
              AND v_key NOT IN ('bucket', 'realization_class', 'debit_hours')
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010', 'op', v_op, 'source', v_source, 'key', v_key, 'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Unsupported ledger key in condition_ast.'
                    )
                );
            END IF;
        END IF;

        IF v_op IN ('field_eq', 'field_ne') THEN
            IF NOT pg_catalog.jsonb_exists(p_ast, 'value') OR pg_catalog.jsonb_typeof(p_ast->'value') IN ('object', 'array') THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010', 'op', v_op, 'reason', 'invalid_condition_ast',
                        'remediation_hint', 'field_eq/field_ne requires scalar or null value.'
                    )
                );
            END IF;
        ELSIF v_op = 'field_in' THEN
            v_val := CASE WHEN pg_catalog.jsonb_exists(p_ast, 'values') THEN p_ast->'values' ELSE p_ast->'value' END;
            IF v_val IS NULL OR pg_catalog.jsonb_typeof(v_val) <> 'array'
               OR pg_catalog.jsonb_array_length(v_val) < 1 OR pg_catalog.jsonb_array_length(v_val) > 64
               OR EXISTS (SELECT 1 FROM pg_catalog.jsonb_array_elements(v_val) AS iv WHERE pg_catalog.jsonb_typeof(iv) IN ('object', 'array'))
            THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010', 'op', 'field_in', 'reason', 'invalid_condition_ast',
                        'remediation_hint', 'field_in requires scalar values array of 1..64 elements.'
                    )
                );
            END IF;
        ELSIF v_op IN ('num_gt', 'num_gte', 'num_lt', 'num_lte') THEN
            IF NOT pg_catalog.jsonb_exists(p_ast, 'value') OR pg_catalog.jsonb_typeof(p_ast->'value') IN ('boolean', 'object', 'array', 'null') THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010', 'op', v_op, 'value', p_ast->'value', 'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Numeric comparison requires finite numeric threshold value.'
                    )
                );
            END IF;
            v_hrs_txt := pg_catalog.btrim(COALESCE(p_ast->>'value', ''));
            IF v_hrs_txt !~ '^-?[0-9]{1,18}(\.[0-9]{1,6})?$' THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010', 'op', v_op, 'value', p_ast->'value', 'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Numeric comparison requires finite numeric threshold value.'
                    )
                );
            END IF;
        END IF;
        RETURN 1;

    ELSIF v_op = 'engineer_has_tag' THEN
        v_tag_txt := pg_catalog.btrim(
            COALESCE(CASE WHEN pg_catalog.jsonb_exists(p_ast, 'tag') AND p_ast->'tag' <> 'null'::jsonb
                          THEN p_ast->>'tag' ELSE p_ast->>'value' END, '')
        );
        IF v_tag_txt !~ '^[A-Za-z0-9_.:-]{1,64}$' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'op', 'engineer_has_tag', 'reason', 'invalid_condition_ast',
                    'remediation_hint', 'engineer_has_tag requires tag matching ^[A-Za-z0-9_.:-]{1,64}$.'
                )
            );
        END IF;
        RETURN 1;

    ELSIF v_op = 'within_maintenance_window_hours' THEN
        v_val := CASE
            WHEN pg_catalog.jsonb_exists(p_ast, 'hours') AND p_ast->'hours' <> 'null'::jsonb THEN p_ast->'hours'
            WHEN pg_catalog.jsonb_exists(p_ast, 'window_hours') AND p_ast->'window_hours' <> 'null'::jsonb THEN p_ast->'window_hours'
            ELSE p_ast->'value'
        END;
        IF v_val IS NULL OR pg_catalog.jsonb_typeof(v_val) IN ('boolean', 'object', 'array', 'null') THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'op', v_op, 'reason', 'invalid_condition_ast',
                    'remediation_hint', 'within_maintenance_window_hours requires positive numeric hours.'
                )
            );
        END IF;
        v_hrs_txt := pg_catalog.btrim(COALESCE(v_val #>> '{}', ''));
        IF v_hrs_txt !~ '^[0-9]{1,6}(\.[0-9]{1,4})?$' OR v_hrs_txt::NUMERIC <= 0 THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'op', v_op, 'reason', 'invalid_condition_ast',
                    'remediation_hint', 'within_maintenance_window_hours requires positive numeric hours.'
                )
            );
        END IF;
        IF pg_catalog.jsonb_exists(p_ast, 'key') AND p_ast->'key' <> 'null'::jsonb THEN
            v_key := pg_catalog.btrim(COALESCE(p_ast->>'key', ''));
            IF v_key <> '' AND v_key !~ '^[A-Za-z0-9_.-]{1,64}$' THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010', 'op', v_op, 'key', v_key, 'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Optional key must match ^[A-Za-z0-9_.-]{1,64}$.'
                    )
                );
            END IF;
        END IF;
        IF pg_catalog.jsonb_exists(p_ast, 'direction') AND p_ast->'direction' <> 'null'::jsonb THEN
            v_dir_txt := pg_catalog.btrim(COALESCE(p_ast->>'direction', ''));
            IF v_dir_txt NOT IN ('after', 'around') THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', v_tid, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010', 'op', v_op, 'direction', v_dir_txt, 'reason', 'invalid_condition_ast',
                        'remediation_hint', 'Optional direction must be after or around.'
                    )
                );
            END IF;
        END IF;
        RETURN 1;

    -- TRIZ-03 Generic Composable Primitives (closed interpreter only)
    ELSIF v_op = 'ts_diff_hours' THEN
        v_key := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'key', '')), '');
        v_hrs_txt := pg_catalog.btrim(COALESCE(p_ast->>'max_hours', p_ast->>'hours', ''));
        v_dir_txt := COALESCE(NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'direction', '')), ''), 'after');
        IF v_key IS NULL OR v_key !~ '^[A-Za-z0-9_.-]{1,64}$'
           OR v_hrs_txt !~ '^[0-9]{1,6}(\.[0-9]{1,4})?$' OR v_hrs_txt::NUMERIC <= 0
           OR v_dir_txt NOT IN ('after', 'before', 'abs')
        THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'op', v_op, 'reason', 'invalid_condition_ast',
                    'remediation_hint', 'ts_diff_hours requires valid key, positive max_hours, and direction in (after, before, abs).'
                )
            );
        END IF;
        RETURN 1;

    ELSIF v_op = 'field_cmp_field' THEN
        v_lkey := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'left_key', '')), '');
        v_rkey := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'right_key', '')), '');
        v_cmp  := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'cmp', '')), '');
        IF v_lkey IS NULL OR v_lkey !~ '^[A-Za-z0-9_.-]{1,64}$'
           OR v_rkey IS NULL OR v_rkey !~ '^[A-Za-z0-9_.-]{1,64}$'
           OR v_cmp IS NULL OR v_cmp NOT IN ('eq', 'ne', 'gt', 'gte', 'lt', 'lte')
        THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'op', v_op, 'reason', 'invalid_condition_ast',
                    'remediation_hint', 'field_cmp_field requires left_key, right_key, and cmp in (eq, ne, gt, gte, lt, lte).'
                )
            );
        END IF;
        RETURN 1;

    ELSIF v_op = 'array_any_match' THEN
        v_key  := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'key', '')), '');
        v_mode := COALESCE(NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'match_mode', '')), ''), 'exact');
        v_val  := COALESCE(p_ast->'values', CASE WHEN pg_catalog.jsonb_exists(p_ast, 'prefix') THEN pg_catalog.jsonb_build_array(p_ast->'prefix') ELSE NULL END);
        IF v_key IS NULL OR v_key !~ '^[A-Za-z0-9_.-]{1,64}$'
           OR v_mode NOT IN ('exact', 'prefix')
           OR v_val IS NULL OR pg_catalog.jsonb_typeof(v_val) <> 'array'
           OR pg_catalog.jsonb_array_length(v_val) < 1 OR pg_catalog.jsonb_array_length(v_val) > 64
        THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'op', v_op, 'reason', 'invalid_condition_ast',
                    'remediation_hint', 'array_any_match requires valid key, match_mode in (exact, prefix), and non-empty values/prefix.'
                )
            );
        END IF;
        RETURN 1;

    ELSIF v_op = 'coalesce_field' THEN
        v_args := p_ast->'keys';
        IF v_args IS NULL OR pg_catalog.jsonb_typeof(v_args) <> 'array'
           OR pg_catalog.jsonb_array_length(v_args) < 1 OR pg_catalog.jsonb_array_length(v_args) > 8
           OR EXISTS (SELECT 1 FROM pg_catalog.jsonb_array_elements_text(v_args) AS k WHERE k !~ '^[A-Za-z0-9_.-]{1,64}$')
           OR (NOT pg_catalog.jsonb_exists(p_ast, 'value') AND NOT pg_catalog.jsonb_exists(p_ast, 'values'))
        THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', v_tid, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'op', v_op, 'reason', 'invalid_condition_ast',
                    'remediation_hint', 'coalesce_field requires 1..8 valid keys and a scalar value or values array.'
                )
            );
        END IF;
        RETURN 1;

    ELSE
        PERFORM graphlode.raise_gl_error(
            'GL010', 'SopPolicyViolationError', v_tid, NULL,
            pg_catalog.jsonb_build_object(
                'error_code', 'GL010', 'op', v_op, 'reason', 'unknown_condition_ast_operator',
                'remediation_hint', 'Unsupported condition_ast operator; use closed allowlist only.'
            )
        );
    END IF;

    RETURN 0;
END;
$$;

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
    v_rval     JSONB;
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
    v_cmp      TEXT;
    v_mode     TEXT;
    v_diff_hrs NUMERIC;
    v_k        TEXT;
    v_tid      TEXT := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
BEGIN
    IF p_depth > 16 OR p_ast IS NULL OR pg_catalog.jsonb_typeof(p_ast) <> 'object' THEN
        PERFORM graphlode.raise_gl_error(
            'GL010', 'SopPolicyViolationError', v_tid, NULL,
            pg_catalog.jsonb_build_object(
                'error_code', 'GL010', 'reason', 'invalid_condition_ast',
                'remediation_hint', 'SOP predicate condition_ast is invalid or exceeds depth limit.'
            )
        );
    END IF;

    v_op := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'op', '')), '');

    IF v_op = 'and' THEN
        IF pg_catalog.jsonb_typeof(p_ast->'args') <> 'array' OR pg_catalog.jsonb_array_length(p_ast->'args') < 1 THEN
            RETURN false;
        END IF;
        FOR v_elem IN SELECT value FROM pg_catalog.jsonb_array_elements(p_ast->'args')
        LOOP
            IF NOT graphlode.eval_sop_condition_ast(
                v_elem, p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx,
                p_leg_ctx, p_skill_tags, p_service_ts, p_depth + 1
            ) THEN RETURN false; END IF;
        END LOOP;
        RETURN true;

    ELSIF v_op = 'or' THEN
        IF pg_catalog.jsonb_typeof(p_ast->'args') <> 'array' OR pg_catalog.jsonb_array_length(p_ast->'args') < 1 THEN
            RETURN false;
        END IF;
        FOR v_elem IN SELECT value FROM pg_catalog.jsonb_array_elements(p_ast->'args')
        LOOP
            IF graphlode.eval_sop_condition_ast(
                v_elem, p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx,
                p_leg_ctx, p_skill_tags, p_service_ts, p_depth + 1
            ) THEN RETURN true; END IF;
        END LOOP;
        RETURN false;

    ELSIF v_op = 'not' THEN
        v_elem := CASE
            WHEN pg_catalog.jsonb_exists(p_ast, 'arg') THEN p_ast->'arg'
            WHEN pg_catalog.jsonb_typeof(p_ast->'args') = 'array' AND pg_catalog.jsonb_array_length(p_ast->'args') = 1 THEN p_ast->'args'->0
            ELSE NULL
        END;
        RETURN NOT graphlode.eval_sop_condition_ast(
            v_elem, p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx,
            p_leg_ctx, p_skill_tags, p_service_ts, p_depth + 1
        );

    ELSIF v_op = 'field_eq' THEN
        v_fval := graphlode.resolve_sop_ast_field(p_ast->>'source', p_ast->>'key', p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx);
        RETURN graphlode.sop_jsonb_scalar_eq(v_fval, p_ast->'value');

    ELSIF v_op = 'field_ne' THEN
        v_fval := graphlode.resolve_sop_ast_field(p_ast->>'source', p_ast->>'key', p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx);
        RETURN NOT graphlode.sop_jsonb_scalar_eq(v_fval, p_ast->'value');

    ELSIF v_op = 'field_in' THEN
        v_fval := graphlode.resolve_sop_ast_field(p_ast->>'source', p_ast->>'key', p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx);
        v_arr  := COALESCE(p_ast->'values', p_ast->'value');
        IF v_arr IS NULL OR pg_catalog.jsonb_typeof(v_arr) <> 'array' THEN RETURN false; END IF;
        FOR v_target IN SELECT value FROM pg_catalog.jsonb_array_elements(v_arr)
        LOOP
            IF graphlode.sop_jsonb_scalar_eq(v_fval, v_target) THEN RETURN true; END IF;
        END LOOP;
        RETURN false;

    ELSIF v_op IN ('num_gt', 'num_gte', 'num_lt', 'num_lte') THEN
        v_fval := graphlode.resolve_sop_ast_field(p_ast->>'source', p_ast->>'key', p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx);
        IF v_fval IS NULL OR v_fval = 'null'::jsonb OR pg_catalog.jsonb_typeof(v_fval) NOT IN ('number', 'string') THEN
            RETURN false;
        END IF;
        v_fstr := pg_catalog.btrim(v_fval #>> '{}');
        v_tstr := pg_catalog.btrim(COALESCE(p_ast->>'value', ''));
        IF v_fstr !~ '^-?[0-9]{1,18}(\.[0-9]{1,6})?$' OR v_tstr !~ '^-?[0-9]{1,18}(\.[0-9]{1,6})?$' THEN
            RETURN false;
        END IF;
        v_fnum := v_fstr::NUMERIC;
        v_tnum := v_tstr::NUMERIC;
        IF v_op = 'num_gt' THEN RETURN v_fnum > v_tnum;
        ELSIF v_op = 'num_gte' THEN RETURN v_fnum >= v_tnum;
        ELSIF v_op = 'num_lt' THEN RETURN v_fnum < v_tnum;
        ELSE RETURN v_fnum <= v_tnum;
        END IF;

    ELSIF v_op = 'field_missing_or_empty' THEN
        v_fval := graphlode.resolve_sop_ast_field(p_ast->>'source', p_ast->>'key', p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx);
        IF v_fval IS NULL OR v_fval = 'null'::jsonb THEN RETURN true; END IF;
        IF pg_catalog.jsonb_typeof(v_fval) = 'string' THEN RETURN pg_catalog.length(pg_catalog.btrim(v_fval #>> '{}')) = 0;
        ELSIF pg_catalog.jsonb_typeof(v_fval) = 'array' THEN RETURN pg_catalog.jsonb_array_length(v_fval) = 0;
        ELSIF pg_catalog.jsonb_typeof(v_fval) = 'object' THEN RETURN v_fval = '{}'::jsonb;
        END IF;
        RETURN false;

    ELSIF v_op = 'field_truthy' THEN
        v_fval := graphlode.resolve_sop_ast_field(p_ast->>'source', p_ast->>'key', p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx);
        IF v_fval IS NULL OR v_fval = 'null'::jsonb THEN RETURN false; END IF;
        IF pg_catalog.jsonb_typeof(v_fval) = 'boolean' THEN RETURN (v_fval = 'true'::jsonb);
        ELSIF pg_catalog.jsonb_typeof(v_fval) = 'number' THEN
            v_fstr := pg_catalog.btrim(v_fval #>> '{}');
            IF v_fstr ~ '^-?[0-9]{1,18}(\.[0-9]{1,6})?$' THEN RETURN v_fstr::NUMERIC <> 0; END IF;
            RETURN false;
        ELSIF pg_catalog.jsonb_typeof(v_fval) = 'string' THEN
            RETURN pg_catalog.lower(pg_catalog.btrim(v_fval #>> '{}')) IN ('true', '1', 'yes', 'y', 'on');
        END IF;
        RETURN false;

    ELSIF v_op = 'engineer_has_tag' THEN
        v_tag := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'tag', p_ast->>'value', '')), '');
        IF v_tag IS NULL THEN RETURN false; END IF;
        RETURN v_tag = ANY(COALESCE(p_skill_tags, '{}'::TEXT[]));

    ELSIF v_op = 'within_maintenance_window_hours' THEN
        v_tstr := pg_catalog.btrim(COALESCE(p_ast->>'hours', p_ast->>'window_hours', p_ast->>'value', ''));
        IF v_tstr !~ '^[0-9]{1,6}(\.[0-9]{1,4})?$' THEN RETURN false; END IF;
        v_mhrs := v_tstr::NUMERIC;
        IF v_mhrs <= 0 OR p_service_ts IS NULL OR pg_catalog.jsonb_typeof(p_custom_fields) <> 'object' THEN RETURN false; END IF;
        v_mkey := NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'key', '')), '');
        IF v_mkey IS NOT NULL THEN
            v_mts_txt := NULLIF(pg_catalog.btrim(COALESCE(p_custom_fields->>v_mkey, '')), '');
        ELSE
            IF NULLIF(pg_catalog.btrim(COALESCE(p_custom_fields->>'maintenance_window_ts', '')), '') IS NOT NULL THEN v_mkey := 'maintenance_window_ts';
            ELSIF NULLIF(pg_catalog.btrim(COALESCE(p_custom_fields->>'maintenance_window_end_ts', '')), '') IS NOT NULL THEN v_mkey := 'maintenance_window_end_ts';
            ELSIF NULLIF(pg_catalog.btrim(COALESCE(p_custom_fields->>'maintenance_window_start_ts', '')), '') IS NOT NULL THEN v_mkey := 'maintenance_window_start_ts';
            END IF;
            v_mts_txt := CASE WHEN v_mkey IS NOT NULL THEN NULLIF(pg_catalog.btrim(COALESCE(p_custom_fields->>v_mkey, '')), '') ELSE NULL END;
        END IF;
        IF v_mts_txt IS NULL THEN RETURN false; END IF;
        BEGIN v_mts := v_mts_txt::TIMESTAMPTZ; EXCEPTION WHEN OTHERS THEN RETURN false; END;
        IF NOT pg_catalog.isfinite(v_mts) OR NOT pg_catalog.isfinite(p_service_ts) THEN RETURN false; END IF;

        v_dir := COALESCE(NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'direction', '')), ''), 'after');
        IF v_dir = 'around' THEN
            BEGIN RETURN pg_catalog.abs(extract(epoch FROM (p_service_ts - v_mts))) <= (v_mhrs * 3600.0);
            EXCEPTION WHEN OTHERS THEN RETURN false; END;
        END IF;

        v_start_ts := v_mts;
        IF v_mkey = 'maintenance_window_end_ts'
           AND NULLIF(pg_catalog.btrim(COALESCE(p_custom_fields->>'maintenance_window_start_ts', '')), '') IS NOT NULL
        THEN
            BEGIN
                v_start_ts := (p_custom_fields->>'maintenance_window_start_ts')::TIMESTAMPTZ;
                IF NOT pg_catalog.isfinite(v_start_ts) THEN v_start_ts := v_mts;
                ELSE v_start_ts := LEAST(v_mts, v_start_ts); END IF;
            EXCEPTION WHEN OTHERS THEN v_start_ts := v_mts; END;
        END IF;
        BEGIN RETURN p_service_ts >= v_start_ts AND p_service_ts <= (v_mts + (v_mhrs * INTERVAL '1 hour'));
        EXCEPTION WHEN OTHERS THEN RETURN false; END;

    -- TRIZ-03 Generic Composable Primitives
    ELSIF v_op = 'ts_diff_hours' THEN
        v_fval := graphlode.resolve_sop_ast_field(p_ast->>'source', p_ast->>'key', p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx);
        v_tstr := pg_catalog.btrim(COALESCE(p_ast->>'max_hours', p_ast->>'hours', ''));
        IF v_fval IS NULL OR v_fval = 'null'::jsonb OR v_tstr !~ '^[0-9]{1,6}(\.[0-9]{1,4})?$' OR p_service_ts IS NULL THEN
            RETURN false;
        END IF;
        v_mhrs := v_tstr::NUMERIC;
        BEGIN v_mts := pg_catalog.btrim(v_fval #>> '{}')::TIMESTAMPTZ; EXCEPTION WHEN OTHERS THEN RETURN false; END;
        IF NOT pg_catalog.isfinite(v_mts) OR NOT pg_catalog.isfinite(p_service_ts) THEN RETURN false; END IF;
        v_dir := COALESCE(NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'direction', '')), ''), 'after');
        BEGIN
            v_diff_hrs := extract(epoch FROM (p_service_ts - v_mts))::NUMERIC / 3600.0;
        EXCEPTION WHEN OTHERS THEN RETURN false; END;
        IF v_dir = 'abs' THEN RETURN pg_catalog.abs(v_diff_hrs) <= v_mhrs;
        ELSIF v_dir = 'before' THEN RETURN v_diff_hrs <= 0 AND (-v_diff_hrs) <= v_mhrs;
        ELSE RETURN v_diff_hrs >= 0 AND v_diff_hrs <= v_mhrs;
        END IF;

    ELSIF v_op = 'field_cmp_field' THEN
        v_fval := graphlode.resolve_sop_ast_field(p_ast->>'left_source', p_ast->>'left_key', p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx);
        v_rval := graphlode.resolve_sop_ast_field(p_ast->>'right_source', p_ast->>'right_key', p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx);
        v_cmp  := p_ast->>'cmp';
        IF v_cmp = 'eq' THEN RETURN graphlode.sop_jsonb_scalar_eq(v_fval, v_rval);
        ELSIF v_cmp = 'ne' THEN RETURN NOT graphlode.sop_jsonb_scalar_eq(v_fval, v_rval);
        END IF;
        IF v_fval IS NULL OR v_rval IS NULL OR v_fval = 'null'::jsonb OR v_rval = 'null'::jsonb THEN RETURN false; END IF;
        v_fstr := pg_catalog.btrim(v_fval #>> '{}');
        v_tstr := pg_catalog.btrim(v_rval #>> '{}');
        IF v_fstr !~ '^-?[0-9]{1,18}(\.[0-9]{1,6})?$' OR v_tstr !~ '^-?[0-9]{1,18}(\.[0-9]{1,6})?$' THEN RETURN false; END IF;
        IF v_cmp = 'gt' THEN RETURN v_fstr::NUMERIC > v_tstr::NUMERIC;
        ELSIF v_cmp = 'gte' THEN RETURN v_fstr::NUMERIC >= v_tstr::NUMERIC;
        ELSIF v_cmp = 'lt' THEN RETURN v_fstr::NUMERIC < v_tstr::NUMERIC;
        ELSIF v_cmp = 'lte' THEN RETURN v_fstr::NUMERIC <= v_tstr::NUMERIC;
        ELSE RETURN false;
        END IF;

    ELSIF v_op = 'array_any_match' THEN
        v_fval := graphlode.resolve_sop_ast_field(p_ast->>'source', p_ast->>'key', p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx);
        IF v_fval IS NULL OR pg_catalog.jsonb_typeof(v_fval) <> 'array' THEN RETURN false; END IF;
        v_mode := COALESCE(NULLIF(pg_catalog.btrim(COALESCE(p_ast->>'match_mode', '')), ''), 'exact');
        v_arr  := COALESCE(p_ast->'values', pg_catalog.jsonb_build_array(p_ast->'prefix'));
        FOR v_elem IN SELECT value FROM pg_catalog.jsonb_array_elements(v_fval)
        LOOP
            v_fstr := COALESCE(v_elem #>> '{}', '');
            FOR v_target IN SELECT value FROM pg_catalog.jsonb_array_elements(v_arr)
            LOOP
                v_tstr := COALESCE(v_target #>> '{}', '');
                IF v_mode = 'prefix' THEN
                    IF pg_catalog.left(v_fstr, pg_catalog.length(v_tstr)) = v_tstr THEN RETURN true; END IF;
                ELSE
                    IF graphlode.sop_jsonb_scalar_eq(v_elem, v_target) THEN RETURN true; END IF;
                END IF;
            END LOOP;
        END LOOP;
        RETURN false;

    ELSIF v_op = 'coalesce_field' THEN
        v_fval := NULL;
        FOR v_k IN SELECT value FROM pg_catalog.jsonb_array_elements_text(p_ast->'keys')
        LOOP
            v_rval := graphlode.resolve_sop_ast_field(p_ast->>'source', v_k, p_custom_fields, p_we_ctx, p_agr_ctx, p_eng_ctx, p_leg_ctx);
            IF v_rval IS NOT NULL AND v_rval <> 'null'::jsonb
               AND (pg_catalog.jsonb_typeof(v_rval) <> 'string' OR pg_catalog.length(pg_catalog.btrim(v_rval #>> '{}')) > 0)
            THEN
                v_fval := v_rval;
                EXIT;
            END IF;
        END LOOP;
        IF pg_catalog.jsonb_exists(p_ast, 'values') AND pg_catalog.jsonb_typeof(p_ast->'values') = 'array' THEN
            FOR v_target IN SELECT value FROM pg_catalog.jsonb_array_elements(p_ast->'values')
            LOOP
                IF graphlode.sop_jsonb_scalar_eq(v_fval, v_target) THEN RETURN true; END IF;
            END LOOP;
            RETURN false;
        END IF;
        RETURN graphlode.sop_jsonb_scalar_eq(v_fval, p_ast->'value');

    ELSE
        PERFORM graphlode.raise_gl_error(
            'GL010', 'SopPolicyViolationError', v_tid, NULL,
            pg_catalog.jsonb_build_object(
                'error_code', 'GL010', 'op', v_op, 'reason', 'unknown_condition_ast_operator',
                'remediation_hint', 'SOP predicate contains an unsupported AST operator.'
            )
        );
    END IF;

    RETURN false;
END;
$$;

-- Hardened lifecycle trigger: disallows direct INSERT as SDM_SIGNED_OFF & rejects tautological REQUIRE_BUCKET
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
    PERFORM graphlode.validate_sop_condition_ast(NEW.condition_ast, 0);

    IF NEW.effect = 'REQUIRE_BUCKET' THEN
        v_req_bkt := NULLIF(
            pg_catalog.btrim(COALESCE(NEW.effect_params->>'required_bucket', NEW.effect_params->>'bucket', '')),
            ''
        );
        IF v_req_bkt IS NULL OR v_req_bkt NOT IN (
            'COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN', 'VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER'
        ) THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'sop_rule_code', NEW.sop_rule_code, 'effect', NEW.effect,
                    'reason', 'invalid_effect_params',
                    'remediation_hint', 'REQUIRE_BUCKET requires valid effect_params.required_bucket.'
                )
            );
        END IF;
        -- Reject tautological no-op REQUIRE_BUCKET (applies_to_buckets contains ONLY required_bucket)
        IF pg_catalog.cardinality(NEW.applies_to_buckets) = 1 AND NEW.applies_to_buckets[1] = v_req_bkt THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'sop_rule_code', NEW.sop_rule_code, 'effect', NEW.effect,
                    'required_bucket', v_req_bkt, 'reason', 'tautological_require_bucket',
                    'remediation_hint', 'applies_to_buckets must include disallowed alternative buckets so REQUIRE_BUCKET can fire.'
                )
            );
        END IF;
    ELSIF NEW.effect = 'REQUIRE_REALIZATION_CLASS' THEN
        v_req_rc := NULLIF(
            pg_catalog.btrim(COALESCE(NEW.effect_params->>'required_realization_class', NEW.effect_params->>'realization_class', '')),
            ''
        );
        IF v_req_rc IS NULL OR v_req_rc NOT IN ('HARD_EXTERNAL_CASH', 'INTERCEPTED_SALARIED_HOURS', 'QBR_GOODWILL_MEMO') THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'sop_rule_code', NEW.sop_rule_code, 'effect', NEW.effect,
                    'reason', 'invalid_effect_params',
                    'remediation_hint', 'REQUIRE_REALIZATION_CLASS requires valid effect_params.required_realization_class.'
                )
            );
        END IF;
    ELSIF NEW.effect = 'CAP_DEBIT_HOURS' THEN
        v_cap_txt := pg_catalog.btrim(COALESCE(NEW.effect_params->>'max_debit_hours', NEW.effect_params->>'max_hours', ''));
        IF v_cap_txt !~ '^[0-9]{1,8}(\.[0-9]{1,2})?$' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'sop_rule_code', NEW.sop_rule_code, 'effect', NEW.effect,
                    'reason', 'invalid_effect_params',
                    'remediation_hint', 'CAP_DEBIT_HOURS requires non-negative numeric effect_params.max_debit_hours.'
                )
            );
        END IF;
    END IF;

    IF TG_OP = 'INSERT' THEN
        IF NEW.status = 'SDM_SIGNED_OFF' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'sop_rule_code', NEW.sop_rule_code,
                    'reason', 'direct_signoff_insert_forbidden',
                    'remediation_hint', 'Insert SOP predicates as DRAFT first and promote via SDM approval UPDATE.'
                )
            );
        END IF;
        NEW.signed_doc_sha256 := NULL;
        NEW.signed_off_by     := NULL;
        NEW.signed_off_at     := NULL;
    ELSIF TG_OP = 'UPDATE' THEN
        IF OLD.status = 'REVOKED' AND NEW.status = 'SDM_SIGNED_OFF' THEN
            PERFORM graphlode.raise_gl_error(
                'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                pg_catalog.jsonb_build_object(
                    'error_code', 'GL010', 'sop_rule_code', NEW.sop_rule_code,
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
                    'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010', 'sop_rule_code', NEW.sop_rule_code,
                        'reason', 'missing_signed_off_by',
                        'remediation_hint', 'SDM_SIGNED_OFF SOP predicates require non-empty signed_off_by actor.'
                    )
                );
            END IF;
            IF NEW.signed_doc_sha256 IS NOT NULL AND NEW.signed_doc_sha256 <> NEW.source_doc_sha256 THEN
                PERFORM graphlode.raise_gl_error(
                    'GL010', 'SopPolicyViolationError', NEW.tenant_id, NULL,
                    pg_catalog.jsonb_build_object(
                        'error_code', 'GL010', 'sop_rule_code', NEW.sop_rule_code,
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

RESET ROLE;
