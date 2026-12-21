-- sql/functions/10_age_graph_security.sql
-- Repeatable module:
--   1. Restricted AGE executor (`_exec_cypher_as_graph_writer`) owned by `graphlode_graph_writer`
--   2. Hardened `graphlode.exec_cypher` (rejects schema-qualified PG calls, DELETE/DROP/LOAD/CALL)
--   3. Fixed parameterized graph stored procedures (`age_upsert_entity_vertex`, `age_batch_upsert_entities`,
--      `age_merge_edge`, `age_fetch_work_event_ci_context`)
--   4. Updated `trg_provision_tenant_graph` (grants `graphlode_graph_writer` + vertex GIN indexes)
--   5. Updated `deprovision_tenant_graph` (purges `chain_checkpoints` + all tenant tables + drops graph)

-- 1. Restricted inner Cypher executor owned by `graphlode_graph_writer` (ZERO graphlode.* / drop_graph access)
CREATE OR REPLACE FUNCTION graphlode._exec_cypher_as_graph_writer(
    p_graph  TEXT,
    p_cypher TEXT,
    p_params ag_catalog.agtype DEFAULT '{}'::ag_catalog.agtype
) RETURNS SETOF ag_catalog.agtype
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, ag_catalog
AS $$
DECLARE
    v_tag TEXT;
    v_sql TEXT;
BEGIN
    IF p_graph IS NULL OR p_graph !~ '^ag_[a-z0-9_]{3,48}$' THEN
        RAISE EXCEPTION USING ERRCODE = 'GL007', MESSAGE = 'Invalid graph identifier';
    END IF;

    v_tag := '$gl_' || pg_catalog.replace(pg_catalog.gen_random_uuid()::text, '-', '') || '$';
    IF p_cypher IS NULL OR pg_catalog.strpos(p_cypher, v_tag) > 0 THEN
        RAISE EXCEPTION USING ERRCODE = 'GL008', MESSAGE = 'Cypher delimiter collision';
    END IF;

    v_sql := pg_catalog.format(
        'SELECT r FROM ag_catalog.cypher(%L, %s%s%s, $1) AS (r ag_catalog.agtype)',
        p_graph,
        v_tag,
        p_cypher,
        v_tag
    );

    RETURN QUERY EXECUTE v_sql USING COALESCE(p_params, '{}'::ag_catalog.agtype);
END;
$$;

ALTER FUNCTION graphlode._exec_cypher_as_graph_writer(TEXT, TEXT, ag_catalog.agtype)
    OWNER TO graphlode_graph_writer;
REVOKE ALL ON FUNCTION graphlode._exec_cypher_as_graph_writer(TEXT, TEXT, ag_catalog.agtype)
    FROM PUBLIC, graphlode_app, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode._exec_cypher_as_graph_writer(TEXT, TEXT, ag_catalog.agtype)
    TO graphlode_owner;

-- Switch to `graphlode_owner` for public wrappers, triggers, and offboarding
SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions;
SET LOCAL ROLE graphlode_owner;

-- 2. Static Cypher safety guard + session-bound gateway delegating to `graphlode_graph_writer`
CREATE OR REPLACE FUNCTION graphlode.exec_cypher(
    p_cypher TEXT,
    p_params ag_catalog.agtype DEFAULT '{}'::ag_catalog.agtype
) RETURNS SETOF ag_catalog.agtype
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, ag_catalog, graphlode, extensions
AS $$
DECLARE
    v_tenant   TEXT;
    v_graph    TEXT;
    v_stripped TEXT;
    v_fn_match TEXT[];
    v_fn_name  TEXT;
BEGIN
    v_tenant := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_tenant IS NULL OR v_tenant !~ '^[a-z0-9_]{3,48}$' THEN
        PERFORM graphlode.raise_gl_error(
            'GL007',
            'TenantContextError',
            v_tenant,
            NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_tenant,
                'target_tenant_id', v_tenant,
                'reason', 'missing_or_invalid_cypher_tenant_context'
            )
        );
    END IF;

    v_graph := 'ag_' || v_tenant;
    IF NOT EXISTS (SELECT 1 FROM ag_catalog.ag_graph WHERE name = v_graph::name) THEN
        PERFORM graphlode.raise_gl_error(
            'GL007',
            'TenantContextError',
            v_tenant,
            NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_tenant,
                'target_tenant_id', v_tenant,
                'reason', 'tenant_graph_not_provisioned'
            )
        );
    END IF;

    IF p_cypher IS NULL OR pg_catalog.length(pg_catalog.btrim(p_cypher)) = 0 THEN
        PERFORM graphlode.raise_gl_error(
            'GL008',
            'CypherInjectionError',
            v_tenant,
            NULL,
            pg_catalog.jsonb_build_object('reason', 'empty_or_null_cypher')
        );
    END IF;

    -- Block OpenCypher/C-style comments and backtick-quoted identifiers unconditionally BEFORE
    -- literal stripping to eliminate comment/backtick-vs-quote parser differentials
    -- (e.g. `// "\n... // "`, ``RETURN `query_to_xml`(...)``, or ``WITH 1 AS `a'` ... `b'` ``).
    IF p_cypher ~ '(//|/\*|\*/|`)' THEN
        PERFORM graphlode.raise_gl_error(
            'GL008',
            'CypherInjectionError',
            v_tenant,
            NULL,
            pg_catalog.jsonb_build_object(
                'reason', 'disallowed_cypher_comment_or_backtick_syntax',
                'remediation_hint', 'Comments (//, /* */) and backtick identifiers are prohibited in parameterized OpenCypher.'
            )
        );
    END IF;

    -- Strip full AGE single- and double-quoted string literals (including multiline literals,
    -- matching AGE ag_scanner.l `[^'\\]+` / `[^"\\]+`) into a non-quote space placeholder.
    v_stripped := pg_catalog.regexp_replace(
        p_cypher,
        '''([^''\\]|\\.)*''|"([^"\\]|\\.)*"',
        ' ',
        'g'
    );

    -- Fail closed on any residual unclosed quote, backslash, separator, comment, dollar-quoting,
    -- schema-qualified PG call, or destructive/unsafe Cypher clause.
    IF v_stripped ~ '[''"\\]'
       OR v_stripped ~ '(;|--|//|/\*|\*/|`|\\$[A-Za-z0-9_]*\\$|\$[A-Za-z0-9_]*\$)'
       OR v_stripped ~* '\m[a-z_][a-z0-9_]*\s*\.\s*[a-z_][a-z0-9_]*\s*\('
       OR v_stripped ~* '\m(DELETE|DROP|LOAD|CALL|COPY|ALTER|GRANT|REVOKE|TRUNCATE)\M'
    THEN
        PERFORM graphlode.raise_gl_error(
            'GL008',
            'CypherInjectionError',
            v_tenant,
            NULL,
            pg_catalog.jsonb_build_object(
                'reason', 'disallowed_cypher_construct_or_sql_function',
                'remediation_hint', 'Only non-destructive parameterized Cypher without PostgreSQL function calls is permitted.'
            )
        );
    END IF;

    -- Strict allowlist on EVERY non-delimiter token preceding `(` so NO PostgreSQL catalog
    -- function (qualified, unqualified, or non-ASCII/symbol-prefixed) can ever be called.
    FOR v_fn_match IN
        SELECT pg_catalog.regexp_matches(v_stripped, '([^\s,(\[{:=+\-*/<>!|&~^]+)\s*\(', 'g')
    LOOP
        v_fn_name := pg_catalog.lower(v_fn_match[1]);
        IF v_fn_name NOT IN (
            -- Cypher clauses / keywords / relationship arrows legitimately preceding `(`
            'match', 'optional', 'create', 'merge', 'where', 'with', 'return', 'unwind',
            'and', 'or', 'xor', 'not', 'in', 'case', 'when', 'then', 'else', 'as',
            'distinct', 'set', 'on', 'order', 'by', 'limit', 'skip',
            -- Safe OpenCypher built-in scalar/aggregate/graph functions
            'count', 'id', 'labels', 'type', 'properties', 'keys', 'coalesce',
            'tolower', 'toupper', 'size', 'length', 'exists', 'collect',
            'sum', 'min', 'max', 'avg', 'head', 'tail', 'last',
            'startnode', 'endnode', 'tostring', 'tointeger', 'tofloat', 'toboolean',
            'trim', 'ltrim', 'rtrim', 'replace', 'substring', 'split', 'reverse',
            'range', 'nodes', 'relationships'
        ) THEN
            -- Permit relationship pattern right-bracket arrows like `]->(` or `]-(`
            IF v_fn_name ~ '^\]$' THEN
                CONTINUE;
            END IF;
            PERFORM graphlode.raise_gl_error(
                'GL008',
                'CypherInjectionError',
                v_tenant,
                NULL,
                pg_catalog.jsonb_build_object(
                    'reason', 'disallowed_cypher_function_call',
                    'function_name', v_fn_name,
                    'remediation_hint', 'Only allowlisted OpenCypher built-in functions are permitted.'
                )
            );
        END IF;
    END LOOP;

    RETURN QUERY
        SELECT * FROM graphlode._exec_cypher_as_graph_writer(
            v_graph,
            p_cypher,
            COALESCE(p_params, '{}'::ag_catalog.agtype)
        );
END;
$$;

REVOKE ALL ON FUNCTION graphlode.exec_cypher(TEXT, ag_catalog.agtype) FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.exec_cypher(TEXT, ag_catalog.agtype) TO graphlode_owner, graphlode_app;

-- 3. Fixed parameterized graph stored procedures (zero open-ended Cypher from Python workers)
CREATE OR REPLACE FUNCTION graphlode.age_upsert_entity_vertex(
    p_label    TEXT,
    p_key_name TEXT,
    p_key_val  TEXT,
    p_props    JSONB DEFAULT '{}'::jsonb
) RETURNS TEXT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, ag_catalog, graphlode, extensions
AS $$
DECLARE
    v_tenant  TEXT;
    v_graph   TEXT;
    v_cypher  TEXT;
    v_params  JSONB;
    v_set_arr TEXT[] := '{}'::TEXT[];
    v_kv      RECORD;
    v_idx     INTEGER := 0;
    v_res     ag_catalog.agtype;
BEGIN
    v_tenant := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_tenant IS NULL OR v_tenant !~ '^[a-z0-9_]{3,48}$' THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_tenant, NULL,
            pg_catalog.jsonb_build_object('reason', 'missing_or_invalid_cypher_tenant_context')
        );
    END IF;
    v_graph := 'ag_' || v_tenant;

    IF p_label NOT IN (
        'WorkEvent', 'Agreement', 'ContractClause', 'Waiver',
        'ChatterPromise', 'Runbook', 'CIAsset', 'DomainEntity'
    ) THEN
        PERFORM graphlode.raise_gl_error(
            'GL008', 'CypherInjectionError', v_tenant, NULL,
            pg_catalog.jsonb_build_object('reason', 'disallowed_vertex_label', 'label', p_label)
        );
    END IF;

    IF p_key_name NOT IN ('entity_uid', 'event_id', 'agreement_id', 'ci_ref') THEN
        PERFORM graphlode.raise_gl_error(
            'GL008', 'CypherInjectionError', v_tenant, NULL,
            pg_catalog.jsonb_build_object('reason', 'disallowed_vertex_key', 'key', p_key_name)
        );
    END IF;

    v_params := pg_catalog.jsonb_build_object('key_val', p_key_val);
    IF p_props IS NOT NULL AND pg_catalog.jsonb_typeof(p_props) = 'object' THEN
        FOR v_kv IN SELECT key, value FROM pg_catalog.jsonb_each(p_props) ORDER BY key ASC
        LOOP
            IF v_kv.key !~ '^[A-Za-z_][A-Za-z0-9_]{0,63}$' THEN
                PERFORM graphlode.raise_gl_error(
                    'GL008', 'CypherInjectionError', v_tenant, NULL,
                    pg_catalog.jsonb_build_object('reason', 'invalid_property_key', 'key', v_kv.key)
                );
            END IF;
            v_idx := v_idx + 1;
            v_set_arr := pg_catalog.array_append(
                v_set_arr,
                pg_catalog.format('v.%s = $p_%s', v_kv.key, v_idx)
            );
            v_params := v_params || pg_catalog.jsonb_build_object('p_' || v_idx::TEXT, v_kv.value);
        END LOOP;
    END IF;

    IF pg_catalog.array_length(v_set_arr, 1) IS NOT NULL THEN
        v_cypher := pg_catalog.format(
            'MERGE (v:%s {%s: $key_val}) SET %s RETURN id(v)',
            p_label,
            p_key_name,
            pg_catalog.array_to_string(v_set_arr, ', ')
        );
    ELSE
        v_cypher := pg_catalog.format(
            'MERGE (v:%s {%s: $key_val}) RETURN id(v)',
            p_label,
            p_key_name
        );
    END IF;

    SELECT r INTO v_res
      FROM graphlode._exec_cypher_as_graph_writer(
               v_graph,
               v_cypher,
               v_params::text::ag_catalog.agtype
           ) AS r
     LIMIT 1;

    IF v_res IS NULL THEN
        RETURN NULL;
    END IF;
    RETURN pg_catalog.btrim(v_res::text, '"');
END;
$$;

REVOKE ALL ON FUNCTION graphlode.age_upsert_entity_vertex(TEXT, TEXT, TEXT, JSONB)
    FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.age_upsert_entity_vertex(TEXT, TEXT, TEXT, JSONB)
    TO graphlode_owner, graphlode_app;

CREATE OR REPLACE FUNCTION graphlode.age_batch_upsert_entities(
    p_label    TEXT,
    p_key_name TEXT,
    p_items    JSONB
) RETURNS TABLE (
    key_val        TEXT,
    age_element_id TEXT
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, ag_catalog, graphlode, extensions
AS $$
DECLARE
    v_tenant TEXT;
    v_item   JSONB;
    v_k      TEXT;
    v_props  JSONB;
    v_eid    TEXT;
BEGIN
    v_tenant := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_tenant IS NULL OR v_tenant !~ '^[a-z0-9_]{3,48}$' THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_tenant, NULL,
            pg_catalog.jsonb_build_object('reason', 'missing_or_invalid_cypher_tenant_context')
        );
    END IF;

    IF p_label NOT IN (
        'WorkEvent', 'Agreement', 'ContractClause', 'Waiver',
        'ChatterPromise', 'Runbook', 'CIAsset', 'DomainEntity'
    ) OR p_key_name NOT IN ('entity_uid', 'event_id', 'agreement_id', 'ci_ref') THEN
        PERFORM graphlode.raise_gl_error(
            'GL008', 'CypherInjectionError', v_tenant, NULL,
            pg_catalog.jsonb_build_object('reason', 'disallowed_batch_vertex_label_or_key')
        );
    END IF;

    IF p_items IS NULL OR pg_catalog.jsonb_typeof(p_items) <> 'array'
       OR pg_catalog.jsonb_array_length(p_items) = 0
    THEN
        RETURN;
    END IF;

    FOR v_item IN SELECT value FROM pg_catalog.jsonb_array_elements(p_items)
    LOOP
        v_k     := v_item->>'key_val';
        v_props := COALESCE(v_item->'props', '{}'::jsonb);
        IF v_k IS NULL THEN
            CONTINUE;
        END IF;
        v_eid := graphlode.age_upsert_entity_vertex(p_label, p_key_name, v_k, v_props);
        key_val        := v_k;
        age_element_id := v_eid;
        RETURN NEXT;
    END LOOP;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.age_batch_upsert_entities(TEXT, TEXT, JSONB)
    FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.age_batch_upsert_entities(TEXT, TEXT, JSONB)
    TO graphlode_owner, graphlode_app;

CREATE OR REPLACE FUNCTION graphlode.age_merge_edge(
    p_src_label TEXT,
    p_src_key   TEXT,
    p_src_val   TEXT,
    p_edge      TEXT,
    p_dst_label TEXT,
    p_dst_key   TEXT,
    p_dst_val   TEXT,
    p_props     JSONB DEFAULT '{}'::jsonb
) RETURNS TEXT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, ag_catalog, graphlode, extensions
AS $$
DECLARE
    v_tenant  TEXT;
    v_graph   TEXT;
    v_cypher  TEXT;
    v_params  JSONB;
    v_set_arr TEXT[] := '{}'::TEXT[];
    v_kv      RECORD;
    v_idx     INTEGER := 0;
    v_res     ag_catalog.agtype;
BEGIN
    v_tenant := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_tenant IS NULL OR v_tenant !~ '^[a-z0-9_]{3,48}$' THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_tenant, NULL,
            pg_catalog.jsonb_build_object('reason', 'missing_or_invalid_cypher_tenant_context')
        );
    END IF;
    v_graph := 'ag_' || v_tenant;

    IF p_src_label NOT IN (
           'WorkEvent', 'Agreement', 'ContractClause', 'Waiver',
           'ChatterPromise', 'Runbook', 'CIAsset', 'DomainEntity'
       )
       OR p_dst_label NOT IN (
           'WorkEvent', 'Agreement', 'ContractClause', 'Waiver',
           'ChatterPromise', 'Runbook', 'CIAsset', 'DomainEntity'
       )
       OR p_src_key NOT IN ('entity_uid', 'event_id', 'agreement_id', 'ci_ref')
       OR p_dst_key NOT IN ('entity_uid', 'event_id', 'agreement_id', 'ci_ref')
       OR p_edge NOT IN ('GOVERNS', 'WAIVES', 'SUPERSEDES', 'CITES_PROVENANCE', 'AFFECTS_CI', 'RESOLVED_BY')
    THEN
        PERFORM graphlode.raise_gl_error(
            'GL008', 'CypherInjectionError', v_tenant, NULL,
            pg_catalog.jsonb_build_object('reason', 'disallowed_edge_specification')
        );
    END IF;

    v_params := pg_catalog.jsonb_build_object('sval', p_src_val, 'dval', p_dst_val);
    IF p_props IS NOT NULL AND pg_catalog.jsonb_typeof(p_props) = 'object' THEN
        FOR v_kv IN SELECT key, value FROM pg_catalog.jsonb_each(p_props) ORDER BY key ASC
        LOOP
            IF v_kv.key !~ '^[A-Za-z_][A-Za-z0-9_]{0,63}$' THEN
                PERFORM graphlode.raise_gl_error(
                    'GL008', 'CypherInjectionError', v_tenant, NULL,
                    pg_catalog.jsonb_build_object('reason', 'invalid_property_key', 'key', v_kv.key)
                );
            END IF;
            v_idx := v_idx + 1;
            v_set_arr := pg_catalog.array_append(
                v_set_arr,
                pg_catalog.format('e.%s = $p_%s', v_kv.key, v_idx)
            );
            v_params := v_params || pg_catalog.jsonb_build_object('p_' || v_idx::TEXT, v_kv.value);
        END LOOP;
    END IF;

    IF pg_catalog.array_length(v_set_arr, 1) IS NOT NULL THEN
        v_cypher := pg_catalog.format(
            'MERGE (s:%s {%s: $sval}) MERGE (d:%s {%s: $dval}) MERGE (s)-[e:%s]->(d) SET %s RETURN id(e)',
            p_src_label, p_src_key, p_dst_label, p_dst_key, p_edge,
            pg_catalog.array_to_string(v_set_arr, ', ')
        );
    ELSE
        v_cypher := pg_catalog.format(
            'MERGE (s:%s {%s: $sval}) MERGE (d:%s {%s: $dval}) MERGE (s)-[e:%s]->(d) RETURN id(e)',
            p_src_label, p_src_key, p_dst_label, p_dst_key, p_edge
        );
    END IF;

    SELECT r INTO v_res
      FROM graphlode._exec_cypher_as_graph_writer(
               v_graph,
               v_cypher,
               v_params::text::ag_catalog.agtype
           ) AS r
     LIMIT 1;

    IF v_res IS NULL THEN
        RETURN NULL;
    END IF;
    RETURN pg_catalog.btrim(v_res::text, '"');
END;
$$;

REVOKE ALL ON FUNCTION graphlode.age_merge_edge(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, JSONB)
    FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.age_merge_edge(TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, JSONB)
    TO graphlode_owner, graphlode_app;

-- Dedicated parameterized edge cleanup for superseded Runbook -> CIAsset edges
CREATE OR REPLACE FUNCTION graphlode.age_clear_runbook_ci_edges(
    p_runbook_uid UUID
) RETURNS BIGINT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, ag_catalog, graphlode, extensions
AS $$
DECLARE
    v_tenant TEXT;
    v_graph  TEXT;
    v_cypher TEXT;
    v_params JSONB;
    v_res    ag_catalog.agtype;
BEGIN
    v_tenant := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_tenant IS NULL OR v_tenant !~ '^[a-z0-9_]{3,48}$' THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_tenant, NULL,
            pg_catalog.jsonb_build_object('reason', 'missing_or_invalid_cypher_tenant_context')
        );
    END IF;
    v_graph  := 'ag_' || v_tenant;
    v_cypher := 'MATCH (old:Runbook {entity_uid: $old_uid})-[r:AFFECTS_CI]->() DELETE r RETURN count(r)';
    v_params := pg_catalog.jsonb_build_object('old_uid', p_runbook_uid::TEXT);

    SELECT r INTO v_res
      FROM graphlode._exec_cypher_as_graph_writer(
               v_graph,
               v_cypher,
               v_params::text::ag_catalog.agtype
           ) AS r
     LIMIT 1;
    IF v_res IS NULL THEN
        RETURN 0;
    END IF;
    RETURN pg_catalog.btrim(v_res::text, '"')::BIGINT;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.age_clear_runbook_ci_edges(UUID)
    FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.age_clear_runbook_ci_edges(UUID)
    TO graphlode_owner, graphlode_app;

CREATE OR REPLACE FUNCTION graphlode.age_delete_entity_edges(
    p_label    TEXT,
    p_key_name TEXT,
    p_key_val  TEXT,
    p_edge     TEXT
) RETURNS BIGINT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, ag_catalog, graphlode, extensions
AS $$
DECLARE
    v_tenant TEXT;
    v_graph  TEXT;
    v_cypher TEXT;
    v_params JSONB;
    v_res    ag_catalog.agtype;
BEGIN
    v_tenant := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_tenant IS NULL OR v_tenant !~ '^[a-z0-9_]{3,48}$' THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_tenant, NULL,
            pg_catalog.jsonb_build_object('reason', 'missing_or_invalid_cypher_tenant_context')
        );
    END IF;
    v_graph := 'ag_' || v_tenant;

    IF p_label NOT IN (
           'WorkEvent', 'Agreement', 'ContractClause', 'Waiver',
           'ChatterPromise', 'Runbook', 'CIAsset', 'DomainEntity'
       )
       OR p_key_name NOT IN ('entity_uid', 'event_id', 'agreement_id', 'ci_ref')
       OR p_edge NOT IN ('GOVERNS', 'WAIVES', 'SUPERSEDES', 'CITES_PROVENANCE', 'AFFECTS_CI', 'RESOLVED_BY')
    THEN
        PERFORM graphlode.raise_gl_error(
            'GL008', 'CypherInjectionError', v_tenant, NULL,
            pg_catalog.jsonb_build_object('reason', 'disallowed_delete_edge_specification')
        );
    END IF;

    v_cypher := pg_catalog.format(
        'MATCH (s:%s {%s: $kval})-[r:%s]->() DELETE r RETURN count(r)',
        p_label, p_key_name, p_edge
    );
    v_params := pg_catalog.jsonb_build_object('kval', p_key_val);

    SELECT r INTO v_res
      FROM graphlode._exec_cypher_as_graph_writer(
               v_graph,
               v_cypher,
               v_params::text::ag_catalog.agtype
           ) AS r
     LIMIT 1;

    IF v_res IS NULL THEN
        RETURN 0;
    END IF;
    RETURN (pg_catalog.btrim(v_res::text, '"'))::BIGINT;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.age_delete_entity_edges(TEXT, TEXT, TEXT, TEXT)
    FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.age_delete_entity_edges(TEXT, TEXT, TEXT, TEXT)
    TO graphlode_owner, graphlode_app;

DROP FUNCTION IF EXISTS graphlode.age_fetch_work_event_ci_context(UUID);
CREATE OR REPLACE FUNCTION graphlode.age_fetch_work_event_ci_context(
    p_event_id UUID
) RETURNS TABLE (
    ci_ref       TEXT,
    runbook_uid  TEXT,
    agreement_id TEXT
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, ag_catalog, graphlode, extensions
AS $$
DECLARE
    v_tenant TEXT;
    v_graph  TEXT;
    v_cypher TEXT;
    v_params JSONB;
    r_raw    ag_catalog.agtype;
    r_json   JSONB;
BEGIN
    v_tenant := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_tenant IS NULL OR v_tenant !~ '^[a-z0-9_]{3,48}$' THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_tenant, NULL,
            pg_catalog.jsonb_build_object('reason', 'missing_or_invalid_cypher_tenant_context')
        );
    END IF;
    v_graph := 'ag_' || v_tenant;

    v_cypher := 'MATCH (w:WorkEvent {event_id: $ev_id}) '
             || 'OPTIONAL MATCH (w)-[:AFFECTS_CI]->(ci:CIAsset) '
             || 'WITH w, ci '
             || 'OPTIONAL MATCH (rb:Runbook)-[:AFFECTS_CI]->(ci) '
             || 'WITH w, ci, rb '
             || 'OPTIONAL MATCH (a:Agreement)-[:GOVERNS]->(w) '
             || 'RETURN {ci_ref: ci.ci_ref, runbook_uid: rb.entity_uid, agreement_id: a.agreement_id}';
    v_params := pg_catalog.jsonb_build_object('ev_id', p_event_id::TEXT);

    FOR r_raw IN
        SELECT r
          FROM graphlode._exec_cypher_as_graph_writer(
                   v_graph,
                   v_cypher,
                   v_params::text::ag_catalog.agtype
               ) AS r
    LOOP
        r_json       := r_raw::text::jsonb;
        ci_ref       := r_json->>'ci_ref';
        runbook_uid  := r_json->>'runbook_uid';
        agreement_id := r_json->>'agreement_id';
        RETURN NEXT;
    END LOOP;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.age_fetch_work_event_ci_context(UUID)
    FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.age_fetch_work_event_ci_context(UUID)
    TO graphlode_owner, graphlode_app;

-- 4. Updated tenant graph provisioning trigger (grants `graphlode_graph_writer` + vertex GIN indexes)
CREATE OR REPLACE FUNCTION graphlode.trg_provision_tenant_graph()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, ag_catalog, graphlode, extensions
AS $$
DECLARE
    v_session_tid TEXT;
    v_graph       TEXT;
    v_vlabel      TEXT;
    v_elabel      TEXT;
BEGIN
    v_session_tid := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF NEW.tenant_id !~ '^[a-z0-9_]{3,48}$' OR NEW.tenant_id IS DISTINCT FROM v_session_tid THEN
        PERFORM graphlode.raise_gl_error(
            'GL007',
            'TenantContextError',
            v_session_tid,
            NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_session_tid,
                'target_tenant_id', NEW.tenant_id,
                'reason', 'invalid_graph_provision_context'
            )
        );
    END IF;

    v_graph := 'ag_' || NEW.tenant_id;
    IF NOT EXISTS (SELECT 1 FROM ag_catalog.ag_graph WHERE name = v_graph::name) THEN
        PERFORM ag_catalog.create_graph(v_graph::name);
    END IF;

    FOREACH v_vlabel IN ARRAY ARRAY[
        'WorkEvent', 'Agreement', 'ContractClause', 'Waiver',
        'ChatterPromise', 'Runbook', 'CIAsset', 'DomainEntity'
    ]
    LOOP
        EXECUTE pg_catalog.format('SELECT ag_catalog.create_vlabel(%L, %L)', v_graph, v_vlabel);
        EXECUTE pg_catalog.format(
            'CREATE INDEX IF NOT EXISTS %I ON %I.%I USING gin (properties)',
            'idx_' || pg_catalog.lower(v_vlabel) || '_props_gin',
            v_graph,
            v_vlabel
        );
    END LOOP;

    FOREACH v_elabel IN ARRAY ARRAY[
        'GOVERNS', 'WAIVES', 'SUPERSEDES', 'CITES_PROVENANCE', 'AFFECTS_CI', 'RESOLVED_BY'
    ]
    LOOP
        EXECUTE pg_catalog.format('SELECT ag_catalog.create_elabel(%L, %L)', v_graph, v_elabel);
    END LOOP;

    EXECUTE pg_catalog.format(
        'REVOKE ALL ON SCHEMA %I FROM PUBLIC, graphlode_app, graphlode_control',
        v_graph
    );
    EXECUTE pg_catalog.format('GRANT USAGE ON SCHEMA %I TO graphlode_graph_writer', v_graph);
    EXECUTE pg_catalog.format(
        'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA %I TO graphlode_graph_writer',
        v_graph
    );
    EXECUTE pg_catalog.format(
        'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA %I TO graphlode_graph_writer',
        v_graph
    );

    RETURN NEW;
END;
$$;

-- 5. Updated Zero-SSH tenant offboarding (purges `graphlode_brain.*` + `graphlode_ops.*` + `graphlode.*` + AGE graph)
CREATE OR REPLACE FUNCTION graphlode.deprovision_tenant_graph(p_tenant_id TEXT)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, graphlode_brain, extensions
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

    -- Acquire canonical per-tenant advisory locks in strict order: 1 -> 0 -> 2 -> 3
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(p_tenant_id, 1));
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(p_tenant_id, 0));
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(p_tenant_id, 2));
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(p_tenant_id, 3));

    v_prev_tid := COALESCE(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    PERFORM pg_catalog.set_config('graphlode.tenant_id', p_tenant_id, true);

    UPDATE graphlode.capacity_allocations
       SET allowed_tenant_ids = pg_catalog.array_remove(allowed_tenant_ids, p_tenant_id)
     WHERE allowed_tenant_ids IS NOT NULL
       AND allowed_tenant_ids @> ARRAY[p_tenant_id];

    -- Purge v2.0 `graphlode_brain` bottom-up (owner DELETE policies permit cleanup across all scopes)
    BEGIN
        DELETE FROM graphlode_brain.audit_checkpoints WHERE tenant_id = p_tenant_id;
        DELETE FROM graphlode_brain.audit_trail       WHERE tenant_id = p_tenant_id;
        DELETE FROM graphlode_brain.evidence_docs     WHERE tenant_id = p_tenant_id;
        DELETE FROM graphlode_brain.mined_rules       WHERE tenant_id = p_tenant_id;
        DELETE FROM graphlode_brain.domain_skills     WHERE tenant_id = p_tenant_id;
        DELETE FROM graphlode_brain.process_maps      WHERE tenant_id = p_tenant_id;
        DELETE FROM graphlode_brain.edges             WHERE tenant_id = p_tenant_id;
        DELETE FROM graphlode_brain.nodes             WHERE tenant_id = p_tenant_id;

        DELETE FROM graphlode_ops.chain_checkpoints   WHERE tenant_id = p_tenant_id;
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
    EXCEPTION WHEN OTHERS THEN
        PERFORM pg_catalog.set_config('graphlode.tenant_id', v_prev_tid, true);
        RAISE;
    END;
END;
$$;

REVOKE ALL ON FUNCTION graphlode.deprovision_tenant_graph(TEXT) FROM PUBLIC, graphlode_app;
GRANT EXECUTE ON FUNCTION graphlode.deprovision_tenant_graph(TEXT) TO graphlode_control;

RESET ROLE;
