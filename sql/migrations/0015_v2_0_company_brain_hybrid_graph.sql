-- 0015_v2_0_company_brain_hybrid_graph.sql
-- Immutable DDL for Graphlode v2.0.0 Sovereign Company Brain (ESC-08..ESC-11):
--   Additive pure-relational PostgreSQL 17 schema `graphlode_brain` (zero Apache AGE mirroring):
--     Tier 1: `nodes`, `edges`, `process_maps`, `mined_rules`
--     Tier 2: `evidence_docs` (bounded GIN `tsvector`, fail-closed `is_internal_only DEFAULT TRUE`)
--     Audit : `audit_trail` (server-sealed per-tenant SHA-256 hash chain, `ERRCODE 55000` immutable)
--   Enforces `FORCE ROW LEVEL SECURITY` on `tenant_id` (`GL007`) AND `access_scope` GUC,
--   while ensuring global `org:default` safety rules in `mined_rules` remain visible to scoped readers.

-- ============================================================================
-- 1. Provision schema `graphlode_brain` with strict least-privilege isolation
-- ============================================================================
CREATE SCHEMA IF NOT EXISTS graphlode_brain;
ALTER SCHEMA graphlode_brain OWNER TO graphlode_owner;

REVOKE ALL ON SCHEMA graphlode_brain FROM PUBLIC, graphlode_control, graphlode_graph_writer;
GRANT USAGE ON SCHEMA graphlode_brain TO graphlode_app;

-- ============================================================================
-- 2. Switch to `graphlode_owner` for all `graphlode_brain` DDL & RLS policies
-- ============================================================================
SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, graphlode_brain, extensions;
SET LOCAL ROLE graphlode_owner;

-- ----------------------------------------------------------------------------
-- 2a. Tier-1 Table #1: `graphlode_brain.nodes`
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS graphlode_brain.nodes (
    tenant_id      TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    node_id        TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(node_id)) BETWEEN 1 AND 256),
    node_type      TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(node_type)) BETWEEN 1 AND 64),
    external_id    TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(external_id)) BETWEEN 1 AND 256),
    display_name   TEXT NOT NULL CHECK (pg_catalog.length(display_name) <= 512),
    attributes     JSONB NOT NULL DEFAULT '{}'::jsonb
                   CHECK (pg_catalog.jsonb_typeof(attributes) = 'object'),
    source_system  TEXT NOT NULL CHECK (source_system ~ '^[a-z][a-z0-9_]{1,31}$'),
    access_scope   TEXT NOT NULL DEFAULT 'org:default'
                   CHECK (access_scope ~ '^[a-z0-9_]{2,24}:[a-z0-9_.-]{1,64}$'),
    ingested_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, node_id),
    UNIQUE (tenant_id, source_system, node_type, external_id)
);

CREATE INDEX IF NOT EXISTS idx_brain_nodes_type
    ON graphlode_brain.nodes (tenant_id, node_type);
CREATE INDEX IF NOT EXISTS idx_brain_nodes_ext
    ON graphlode_brain.nodes (tenant_id, node_type, external_id);
CREATE INDEX IF NOT EXISTS idx_brain_nodes_scope
    ON graphlode_brain.nodes (tenant_id, access_scope);

-- ----------------------------------------------------------------------------
-- 2b. Tier-1 Table #2: `graphlode_brain.edges`
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS graphlode_brain.edges (
    tenant_id      TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    edge_id        TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(edge_id)) BETWEEN 1 AND 256),
    src_node_id    TEXT NOT NULL,
    dst_node_id    TEXT NOT NULL,
    edge_type      TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(edge_type)) BETWEEN 1 AND 64),
    attributes     JSONB NOT NULL DEFAULT '{}'::jsonb
                   CHECK (pg_catalog.jsonb_typeof(attributes) = 'object'),
    event_ts       TIMESTAMPTZ,
    source_system  TEXT NOT NULL CHECK (source_system ~ '^[a-z][a-z0-9_]{1,31}$'),
    access_scope   TEXT NOT NULL DEFAULT 'org:default'
                   CHECK (access_scope ~ '^[a-z0-9_]{2,24}:[a-z0-9_.-]{1,64}$'),
    PRIMARY KEY (tenant_id, edge_id),
    FOREIGN KEY (tenant_id, src_node_id)
        REFERENCES graphlode_brain.nodes (tenant_id, node_id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, dst_node_id)
        REFERENCES graphlode_brain.nodes (tenant_id, node_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_brain_edges_src
    ON graphlode_brain.edges (tenant_id, src_node_id, edge_type);
CREATE INDEX IF NOT EXISTS idx_brain_edges_dst
    ON graphlode_brain.edges (tenant_id, dst_node_id, edge_type);
CREATE INDEX IF NOT EXISTS idx_brain_edges_type
    ON graphlode_brain.edges (tenant_id, edge_type);

-- ----------------------------------------------------------------------------
-- 2c. Tier-1 Table #3: `graphlode_brain.process_maps`
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS graphlode_brain.process_maps (
    tenant_id          TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    process_id         TEXT NOT NULL CHECK (process_id ~ '^[a-z0-9_]{3,96}$'),
    process_name       TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(process_name)) BETWEEN 1 AND 256),
    process_type       TEXT NOT NULL
                       CHECK (process_type IN ('STAGE_WORKFLOW', 'HANDOFF_ROUTING', 'APPROVAL_CHAIN')),
    plain_english      TEXT NOT NULL DEFAULT '',
    stages             JSONB NOT NULL DEFAULT '[]'::jsonb
                       CHECK (pg_catalog.jsonb_typeof(stages) = 'array'),
    transitions        JSONB NOT NULL DEFAULT '[]'::jsonb
                       CHECK (pg_catalog.jsonb_typeof(transitions) = 'array'),
    model_config       JSONB NOT NULL DEFAULT '{}'::jsonb
                       CHECK (pg_catalog.jsonb_typeof(model_config) = 'object'),
    anomalies          JSONB NOT NULL DEFAULT '[]'::jsonb
                       CHECK (pg_catalog.jsonb_typeof(anomalies) = 'array'),
    empirical_support  INTEGER NOT NULL DEFAULT 0 CHECK (empirical_support >= 0),
    anomalies_detected INTEGER NOT NULL DEFAULT 0 CHECK (anomalies_detected >= 0),
    access_scope       TEXT NOT NULL DEFAULT 'org:default'
                       CHECK (access_scope ~ '^[a-z0-9_]{2,24}:[a-z0-9_.-]{1,64}$'),
    status             TEXT NOT NULL DEFAULT 'DRAFT'
                       CHECK (status IN ('DRAFT', 'CUSTOMER_APPROVED', 'CUSTOMER_REJECTED')),
    approved_by        TEXT,
    approved_at        TIMESTAMPTZ,
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, process_id)
);

CREATE INDEX IF NOT EXISTS idx_brain_process_maps_status
    ON graphlode_brain.process_maps (tenant_id, status);

-- ----------------------------------------------------------------------------
-- 2d. Tier-1 Table #4: `graphlode_brain.mined_rules` (Vertical-Agnostic Closed AST)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS graphlode_brain.mined_rules (
    tenant_id              TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    rule_id                TEXT NOT NULL CHECK (rule_id ~ '^[a-z0-9_]{3,96}$'),
    rule_kind              TEXT NOT NULL
                           CHECK (rule_kind IN ('MUTATION_GUARD', 'ACCESS_GUARD', 'WORKFLOW_GUARD')),
    rule_tag               TEXT NOT NULL CHECK (rule_tag ~ '^[a-z0-9_]{2,48}$'),
    rule_title             TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(rule_title)) BETWEEN 1 AND 256),
    plain_english          TEXT NOT NULL DEFAULT '',
    severity               TEXT NOT NULL DEFAULT 'BLOCK'
                           CHECK (severity IN ('BLOCK', 'WARN', 'WAIVER')),
    ast_predicate          JSONB NOT NULL
                           CHECK (pg_catalog.jsonb_typeof(ast_predicate) = 'object'),
    source_kind            TEXT NOT NULL
                           CHECK (source_kind IN ('DOCUMENT_MINED', 'EMPIRICAL_MINED', 'HYBRID_RECONCILED')),
    source_doc_id          TEXT,
    evidence_refs          JSONB NOT NULL DEFAULT '[]'::jsonb
                           CHECK (pg_catalog.jsonb_typeof(evidence_refs) = 'array'),
    prose_vs_data_conflict JSONB
                           CHECK (
                               prose_vs_data_conflict IS NULL
                               OR pg_catalog.jsonb_typeof(prose_vs_data_conflict) = 'object'
                           ),
    backtest_summary       JSONB NOT NULL DEFAULT '{}'::jsonb
                           CHECK (pg_catalog.jsonb_typeof(backtest_summary) = 'object'),
    access_scope           TEXT NOT NULL DEFAULT 'org:default'
                           CHECK (access_scope ~ '^[a-z0-9_]{2,24}:[a-z0-9_.-]{1,64}$'),
    status                 TEXT NOT NULL DEFAULT 'DRAFT'
                           CHECK (status IN ('DRAFT', 'CUSTOMER_APPROVED', 'CUSTOMER_REJECTED')),
    approved_by            TEXT,
    approved_at            TIMESTAMPTZ,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, rule_id)
);

CREATE INDEX IF NOT EXISTS idx_brain_rules_kind_status
    ON graphlode_brain.mined_rules (tenant_id, rule_kind, status);
CREATE INDEX IF NOT EXISTS idx_brain_rules_tag_status
    ON graphlode_brain.mined_rules (tenant_id, rule_tag, status);

-- ----------------------------------------------------------------------------
-- 2e. Tier-2 Table #5: `graphlode_brain.evidence_docs` (Fail-Closed Confidentiality)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS graphlode_brain.evidence_docs (
    tenant_id             TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    evidence_id           TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(evidence_id)) BETWEEN 1 AND 256),
    source_system         TEXT NOT NULL CHECK (source_system ~ '^[a-z][a-z0-9_]{1,31}$'),
    doc_type              TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(doc_type)) BETWEEN 1 AND 64),
    external_id           TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(external_id)) BETWEEN 1 AND 256),
    title                 TEXT NOT NULL DEFAULT '' CHECK (pg_catalog.octet_length(title) <= 2048),
    body_text             TEXT NOT NULL DEFAULT '' CHECK (pg_catalog.octet_length(body_text) <= 131072),
    linked_node_id        TEXT,
    author                TEXT,
    doc_ts                TIMESTAMPTZ,
    is_internal_only      BOOLEAN NOT NULL DEFAULT TRUE,
    classification_status TEXT NOT NULL DEFAULT 'AUTO_INFERRED'
                          CHECK (classification_status IN ('AUTO_INFERRED', 'CUSTOMER_CONFIRMED')),
    metadata              JSONB NOT NULL DEFAULT '{}'::jsonb
                          CHECK (pg_catalog.jsonb_typeof(metadata) = 'object'),
    search_tsv            TSVECTOR GENERATED ALWAYS AS (
        pg_catalog.to_tsvector(
            'english',
            pg_catalog.left(coalesce(title, '') || ' ' || coalesce(body_text, ''), 65536)
        )
    ) STORED,
    access_scope          TEXT NOT NULL DEFAULT 'org:default'
                          CHECK (access_scope ~ '^[a-z0-9_]{2,24}:[a-z0-9_.-]{1,64}$'),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, evidence_id),
    UNIQUE (tenant_id, source_system, doc_type, external_id),
    FOREIGN KEY (tenant_id, linked_node_id)
        REFERENCES graphlode_brain.nodes (tenant_id, node_id) ON DELETE SET NULL (linked_node_id)
);

CREATE INDEX IF NOT EXISTS idx_brain_evidence_tsv
    ON graphlode_brain.evidence_docs USING GIN (search_tsv);
CREATE INDEX IF NOT EXISTS idx_brain_evidence_node
    ON graphlode_brain.evidence_docs (tenant_id, linked_node_id)
    WHERE linked_node_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_brain_evidence_type
    ON graphlode_brain.evidence_docs (tenant_id, doc_type);
CREATE INDEX IF NOT EXISTS idx_brain_evidence_internal
    ON graphlode_brain.evidence_docs (tenant_id, is_internal_only, classification_status);

-- ----------------------------------------------------------------------------
-- 2f. Table #6: `graphlode_brain.audit_trail` (Server-Sealed Append-Only Hash Chain)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS graphlode_brain.audit_trail (
    audit_seq      BIGSERIAL PRIMARY KEY,
    tenant_id      TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    tenant_seq     BIGINT NOT NULL CHECK (tenant_seq > 0),
    event_type     TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(event_type)) BETWEEN 1 AND 64),
    actor          TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(actor)) BETWEEN 1 AND 128),
    subject_id     TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(subject_id)) BETWEEN 1 AND 256),
    verdict        TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(verdict)) BETWEEN 1 AND 64),
    payload        JSONB NOT NULL DEFAULT '{}'::jsonb
                   CHECK (pg_catalog.jsonb_typeof(payload) = 'object'),
    payload_sha256 CHAR(64) NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'),
    prev_hash      CHAR(64) NOT NULL CHECK (prev_hash ~ '^[0-9a-f]{64}$'),
    entry_hash     CHAR(64) NOT NULL CHECK (entry_hash ~ '^[0-9a-f]{64}$'),
    access_scope   TEXT NOT NULL DEFAULT 'org:default' CHECK (access_scope = 'org:default'),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, tenant_seq)
);

CREATE INDEX IF NOT EXISTS idx_brain_audit_tenant_seq
    ON graphlode_brain.audit_trail (tenant_id, tenant_seq DESC);

-- ----------------------------------------------------------------------------
-- 2g. Table #7: `graphlode_brain.audit_checkpoints` (Owner-written Domain-3 checkpoints)
-- ----------------------------------------------------------------------------
-- Dedicated checkpoint table inside `graphlode_brain` (never pollutes `graphlode_ops.sync_cursors`,
-- never crosses Domain 3 -> Domain 2 lock order, and `graphlode_app` has SELECT-only access).
CREATE TABLE IF NOT EXISTS graphlode_brain.audit_checkpoints (
    tenant_id  TEXT PRIMARY KEY REFERENCES graphlode.tenants(tenant_id),
    last_seq   BIGINT NOT NULL CHECK (last_seq > 0),
    head_hash  CHAR(64) NOT NULL CHECK (head_hash ~ '^[0-9a-f]{64}$'),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ============================================================================
-- 3. `FORCE ROW LEVEL SECURITY` + `trg_00_tenant_context` (`GL007`) on all 6 tables
-- ============================================================================
DO $$
DECLARE
    v_tbl TEXT;
BEGIN
    -- Strictly scoped tables (nodes, edges, process_maps, evidence_docs):
    --   App SELECT/INSERT/UPDATE/DELETE require BOTH matching tenant_id AND membership in
    --   transaction-local `graphlode.access_scopes` GUC (fail-closed when unset/empty).
    --   Owner DELETE allowed during `deprovision_tenant_graph` regardless of access_scope.
    FOREACH v_tbl IN ARRAY ARRAY['nodes', 'edges', 'process_maps', 'evidence_docs']
    LOOP
        EXECUTE pg_catalog.format('ALTER TABLE graphlode_brain.%I ENABLE ROW LEVEL SECURITY;', v_tbl);
        EXECUTE pg_catalog.format('ALTER TABLE graphlode_brain.%I FORCE ROW LEVEL SECURITY;', v_tbl);

        EXECUTE pg_catalog.format('DROP POLICY IF EXISTS %I ON graphlode_brain.%I;', v_tbl || '_tenant_sel', v_tbl);
        EXECUTE pg_catalog.format(
            $pol$
            CREATE POLICY %I ON graphlode_brain.%I
                FOR SELECT
                USING (
                    tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
                    AND (
                        CURRENT_USER = 'graphlode_owner'
                        OR access_scope = ANY(
                            pg_catalog.string_to_array(
                                NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), ''),
                                ','
                            )
                        )
                    )
                );
            $pol$,
            v_tbl || '_tenant_sel', v_tbl
        );

        EXECUTE pg_catalog.format('DROP POLICY IF EXISTS %I ON graphlode_brain.%I;', v_tbl || '_tenant_ins', v_tbl);
        EXECUTE pg_catalog.format(
            $pol$
            CREATE POLICY %I ON graphlode_brain.%I
                FOR INSERT
                WITH CHECK (
                    tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
                    AND access_scope = ANY(
                        pg_catalog.string_to_array(
                            NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), ''),
                            ','
                        )
                    )
                );
            $pol$,
            v_tbl || '_tenant_ins', v_tbl
        );

        EXECUTE pg_catalog.format('DROP POLICY IF EXISTS %I ON graphlode_brain.%I;', v_tbl || '_tenant_upd', v_tbl);
        EXECUTE pg_catalog.format(
            $pol$
            CREATE POLICY %I ON graphlode_brain.%I
                FOR UPDATE
                USING (
                    tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
                    AND access_scope = ANY(
                        pg_catalog.string_to_array(
                            NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), ''),
                            ','
                        )
                    )
                )
                WITH CHECK (
                    tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
                    AND access_scope = ANY(
                        pg_catalog.string_to_array(
                            NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), ''),
                            ','
                        )
                    )
                );
            $pol$,
            v_tbl || '_tenant_upd', v_tbl
        );

        EXECUTE pg_catalog.format('DROP POLICY IF EXISTS %I ON graphlode_brain.%I;', v_tbl || '_tenant_del', v_tbl);
        EXECUTE pg_catalog.format(
            $pol$
            CREATE POLICY %I ON graphlode_brain.%I
                FOR DELETE
                USING (
                    tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
                    AND (
                        CURRENT_USER = 'graphlode_owner'
                        OR access_scope = ANY(
                            pg_catalog.string_to_array(
                                NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), ''),
                                ','
                            )
                        )
                    )
                );
            $pol$,
            v_tbl || '_tenant_del', v_tbl
        );

        EXECUTE pg_catalog.format('DROP TRIGGER IF EXISTS trg_00_tenant_context ON graphlode_brain.%I;', v_tbl);
        EXECUTE pg_catalog.format(
            $trg$
            CREATE TRIGGER trg_00_tenant_context
                BEFORE INSERT OR UPDATE ON graphlode_brain.%I
                FOR EACH ROW
                EXECUTE FUNCTION graphlode.trg_enforce_tenant_context();
            $trg$,
            v_tbl
        );
    END LOOP;
END $$;

-- `mined_rules`: SELECT always unions global `org:default` safety rules (provided `access_scopes` is
-- non-empty) so narrowing a caller's read scope can NEVER hide org-wide BLOCK policies!
ALTER TABLE graphlode_brain.mined_rules ENABLE ROW LEVEL SECURITY;
ALTER TABLE graphlode_brain.mined_rules FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS mined_rules_tenant_sel ON graphlode_brain.mined_rules;
CREATE POLICY mined_rules_tenant_sel ON graphlode_brain.mined_rules
    FOR SELECT
    USING (
        tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
        AND (
            CURRENT_USER = 'graphlode_owner'
            OR (
                NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), '') IS NOT NULL
                AND (
                    access_scope = 'org:default'
                    OR access_scope = ANY(
                        pg_catalog.string_to_array(
                            pg_catalog.current_setting('graphlode.access_scopes', true),
                            ','
                        )
                    )
                )
            )
        )
    );

DROP POLICY IF EXISTS mined_rules_tenant_ins ON graphlode_brain.mined_rules;
CREATE POLICY mined_rules_tenant_ins ON graphlode_brain.mined_rules
    FOR INSERT
    WITH CHECK (
        tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
        AND access_scope = ANY(
            pg_catalog.string_to_array(
                NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), ''),
                ','
            )
        )
    );

DROP POLICY IF EXISTS mined_rules_tenant_upd ON graphlode_brain.mined_rules;
CREATE POLICY mined_rules_tenant_upd ON graphlode_brain.mined_rules
    FOR UPDATE
    USING (
        tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
        AND access_scope = ANY(
            pg_catalog.string_to_array(
                NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), ''),
                ','
            )
        )
    )
    WITH CHECK (
        tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
        AND access_scope = ANY(
            pg_catalog.string_to_array(
                NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), ''),
                ','
            )
        )
    );

DROP POLICY IF EXISTS mined_rules_tenant_del ON graphlode_brain.mined_rules;
CREATE POLICY mined_rules_tenant_del ON graphlode_brain.mined_rules
    FOR DELETE
    USING (
        tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
        AND (
            CURRENT_USER = 'graphlode_owner'
            OR access_scope = ANY(
                pg_catalog.string_to_array(
                    NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), ''),
                    ','
                )
            )
        )
    );

DROP TRIGGER IF EXISTS trg_00_tenant_context ON graphlode_brain.mined_rules;
CREATE TRIGGER trg_00_tenant_context
    BEFORE INSERT OR UPDATE ON graphlode_brain.mined_rules
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_enforce_tenant_context();

-- `audit_trail`: strictly append-only; owner SELECT for server-side sealing trigger & owner DELETE
-- strictly for `deprovision_tenant_graph`. Scoped app transactions may INSERT metadata-only audit
-- entries (with non-empty access_scopes GUC), while SELECT requires `org:default` scope or owner.
ALTER TABLE graphlode_brain.audit_trail ENABLE ROW LEVEL SECURITY;
ALTER TABLE graphlode_brain.audit_trail FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS audit_trail_tenant_sel ON graphlode_brain.audit_trail;
CREATE POLICY audit_trail_tenant_sel ON graphlode_brain.audit_trail
    FOR SELECT
    USING (
        tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
        AND (
            CURRENT_USER = 'graphlode_owner'
            OR 'org:default' = ANY(
                pg_catalog.string_to_array(
                    NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), ''),
                    ','
                )
            )
        )
    );

DROP POLICY IF EXISTS audit_trail_tenant_ins ON graphlode_brain.audit_trail;
CREATE POLICY audit_trail_tenant_ins ON graphlode_brain.audit_trail
    FOR INSERT
    WITH CHECK (
        tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
        AND NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), '') IS NOT NULL
    );

DROP POLICY IF EXISTS audit_trail_owner_del ON graphlode_brain.audit_trail;
CREATE POLICY audit_trail_owner_del ON graphlode_brain.audit_trail
    FOR DELETE
    USING (
        CURRENT_USER = 'graphlode_owner'
        AND tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
    );

DROP TRIGGER IF EXISTS trg_00_tenant_context ON graphlode_brain.audit_trail;
CREATE TRIGGER trg_00_tenant_context
    BEFORE INSERT OR UPDATE ON graphlode_brain.audit_trail
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_enforce_tenant_context();

-- `audit_checkpoints`: owner-managed monotonic checkpoints; app SELECT within `org:default` only.
ALTER TABLE graphlode_brain.audit_checkpoints ENABLE ROW LEVEL SECURITY;
ALTER TABLE graphlode_brain.audit_checkpoints FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS audit_checkpoints_sel ON graphlode_brain.audit_checkpoints;
CREATE POLICY audit_checkpoints_sel ON graphlode_brain.audit_checkpoints
    FOR SELECT
    USING (
        tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
        AND (
            CURRENT_USER = 'graphlode_owner'
            OR 'org:default' = ANY(
                pg_catalog.string_to_array(
                    NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), ''),
                    ','
                )
            )
        )
    );

DROP POLICY IF EXISTS audit_checkpoints_owner_write ON graphlode_brain.audit_checkpoints;
CREATE POLICY audit_checkpoints_owner_write ON graphlode_brain.audit_checkpoints
    FOR ALL
    USING (
        CURRENT_USER = 'graphlode_owner'
        AND tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
    )
    WITH CHECK (
        CURRENT_USER = 'graphlode_owner'
        AND tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
    );

DROP TRIGGER IF EXISTS trg_00_tenant_context ON graphlode_brain.audit_checkpoints;
CREATE TRIGGER trg_00_tenant_context
    BEFORE INSERT OR UPDATE ON graphlode_brain.audit_checkpoints
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_enforce_tenant_context();

-- ============================================================================
-- 4. Explicit Least-Privilege Grants (`graphlode_app` only; zero control/writer access)
-- ============================================================================
REVOKE ALL ON ALL TABLES IN SCHEMA graphlode_brain
    FROM PUBLIC, graphlode_app, graphlode_control, graphlode_graph_writer;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA graphlode_brain
    FROM PUBLIC, graphlode_app, graphlode_control, graphlode_graph_writer;

GRANT SELECT, INSERT, UPDATE, DELETE
    ON graphlode_brain.nodes,
       graphlode_brain.edges,
       graphlode_brain.process_maps,
       graphlode_brain.mined_rules,
       graphlode_brain.evidence_docs
    TO graphlode_app;

GRANT SELECT, INSERT
    ON graphlode_brain.audit_trail
    TO graphlode_app;

GRANT SELECT
    ON graphlode_brain.audit_checkpoints
    TO graphlode_app;

GRANT USAGE, SELECT
    ON SEQUENCE graphlode_brain.audit_trail_audit_seq_seq
    TO graphlode_app;

RESET ROLE;
