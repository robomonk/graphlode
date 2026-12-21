-- 0016_v2_2_domain_skills.sql
-- Immutable DDL for Graphlode v2.2.0 Open-Domain Whole-Company Skills (`ESC-08`..`ESC-11`):
--   Adds versioned 8th pure-relational PostgreSQL 17 table `graphlode_brain.domain_skills`:
--     - Composite PRIMARY KEY (tenant_id, skill_id, version) + partial unique indexes so active
--       `v1` `CUSTOMER_APPROVED` skills serve live traffic with zero downtime while `v2` `DRAFT`
--       candidates await Screen D side-by-side sign-off (`GL010` trigger in `70_*.sql`).
--     - Enforces `FORCE ROW LEVEL SECURITY` on `tenant_id` (`GL007`) AND `access_scope` GUC.
--     - Least-privilege grants strictly to `graphlode_app` (zero control/graph_writer access).

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, graphlode_brain, extensions;
SET LOCAL ROLE graphlode_owner;

-- ============================================================================
-- 1. Versioned Table #8: `graphlode_brain.domain_skills`
-- ============================================================================
CREATE TABLE IF NOT EXISTS graphlode_brain.domain_skills (
    tenant_id                 TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    skill_id                  TEXT NOT NULL CHECK (skill_id ~ '^[a-z0-9_]{3,96}$'),
    version                   INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    skill_title               TEXT NOT NULL
                              CHECK (pg_catalog.length(pg_catalog.btrim(skill_title)) BETWEEN 1 AND 256),
    domain_summary            TEXT NOT NULL DEFAULT ''
                              CHECK (pg_catalog.length(domain_summary) <= 1024),
    evolution_round           INTEGER NOT NULL DEFAULT 0 CHECK (evolution_round >= 0),
    parent_sha256             CHAR(64) NOT NULL
                              DEFAULT '0000000000000000000000000000000000000000000000000000000000000000'
                              CHECK (parent_sha256 ~ '^[0-9a-f]{64}$'),
    content_sha256            CHAR(64) NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    policy_fingerprint_sha256 CHAR(64) NOT NULL CHECK (policy_fingerprint_sha256 ~ '^[0-9a-f]{64}$'),
    is_external_safe          BOOLEAN NOT NULL DEFAULT FALSE,
    autonomy_tier             TEXT NOT NULL DEFAULT 'ASSISTED_APPROVAL'
                              CHECK (
                                  autonomy_tier IN (
                                      'SHADOW_OBSERVE',
                                      'ASSISTED_APPROVAL',
                                      'BOUNDED_AUTO_EXECUTE'
                                  )
                              ),
    lora_adapter_id           TEXT
                              CHECK (
                                  lora_adapter_id IS NULL
                                  OR lora_adapter_id ~ '^[a-zA-Z0-9_./:-]{1,128}$'
                              ),
    operating_sop             TEXT NOT NULL
                              CHECK (pg_catalog.length(pg_catalog.btrim(operating_sop)) >= 1),
    context_tool_playbook     TEXT NOT NULL
                              CHECK (pg_catalog.length(pg_catalog.btrim(context_tool_playbook)) >= 1),
    common_pitfalls           TEXT NOT NULL
                              CHECK (pg_catalog.length(pg_catalog.btrim(common_pitfalls)) >= 1),
    validator_checklist       TEXT NOT NULL
                              CHECK (pg_catalog.length(pg_catalog.btrim(validator_checklist)) >= 1),
    trigger_config            JSONB NOT NULL DEFAULT '{}'::jsonb
                              CHECK (pg_catalog.jsonb_typeof(trigger_config) = 'object'),
    evidence_refs             JSONB NOT NULL DEFAULT '[]'::jsonb
                              CHECK (pg_catalog.jsonb_typeof(evidence_refs) = 'array'),
    probe_summary             JSONB NOT NULL DEFAULT '{}'::jsonb
                              CHECK (pg_catalog.jsonb_typeof(probe_summary) = 'object'),
    source_kind               TEXT NOT NULL DEFAULT 'AUTO_SEEDED'
                              CHECK (
                                  source_kind IN (
                                      'AUTO_SEEDED',
                                      'HARNESS2_EVOLVED',
                                      'OPERATOR_AUTHORED'
                                  )
                              ),
    access_scope              TEXT NOT NULL DEFAULT 'org:default'
                              CHECK (access_scope ~ '^[a-z0-9_]{2,24}:[a-z0-9_.-]{1,64}$'),
    status                    TEXT NOT NULL DEFAULT 'DRAFT'
                              CHECK (
                                  status IN (
                                      'DRAFT',
                                      'CUSTOMER_APPROVED',
                                      'CUSTOMER_REJECTED',
                                      'SUPERSEDED'
                                  )
                              ),
    approved_by               TEXT,
    approved_at               TIMESTAMPTZ,
    created_at                TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, skill_id, version),
    CHECK (
        pg_catalog.length(operating_sop)
        + pg_catalog.length(context_tool_playbook)
        + pg_catalog.length(common_pitfalls)
        + pg_catalog.length(validator_checklist) <= 4000
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_brain_skills_one_approved
    ON graphlode_brain.domain_skills (tenant_id, skill_id)
    WHERE status = 'CUSTOMER_APPROVED';

CREATE UNIQUE INDEX IF NOT EXISTS idx_brain_skills_one_draft
    ON graphlode_brain.domain_skills (tenant_id, skill_id)
    WHERE status = 'DRAFT';

CREATE INDEX IF NOT EXISTS idx_brain_skills_lookup
    ON graphlode_brain.domain_skills (tenant_id, status, is_external_safe);

-- ============================================================================
-- 2. `FORCE ROW LEVEL SECURITY` + `trg_00_tenant_context` (`GL007`)
-- ============================================================================
ALTER TABLE graphlode_brain.domain_skills ENABLE ROW LEVEL SECURITY;
ALTER TABLE graphlode_brain.domain_skills FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS domain_skills_tenant_sel ON graphlode_brain.domain_skills;
CREATE POLICY domain_skills_tenant_sel ON graphlode_brain.domain_skills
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

DROP POLICY IF EXISTS domain_skills_tenant_ins ON graphlode_brain.domain_skills;
CREATE POLICY domain_skills_tenant_ins ON graphlode_brain.domain_skills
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

DROP POLICY IF EXISTS domain_skills_tenant_upd ON graphlode_brain.domain_skills;
CREATE POLICY domain_skills_tenant_upd ON graphlode_brain.domain_skills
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

DROP POLICY IF EXISTS domain_skills_tenant_del ON graphlode_brain.domain_skills;
CREATE POLICY domain_skills_tenant_del ON graphlode_brain.domain_skills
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

DROP TRIGGER IF EXISTS trg_00_tenant_context ON graphlode_brain.domain_skills;
CREATE TRIGGER trg_00_tenant_context
    BEFORE INSERT OR UPDATE ON graphlode_brain.domain_skills
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_enforce_tenant_context();

-- ============================================================================
-- 3. Explicit Least-Privilege Grants (`graphlode_app` only; zero control/writer access)
-- ============================================================================
REVOKE ALL ON TABLE graphlode_brain.domain_skills
    FROM PUBLIC, graphlode_app, graphlode_control, graphlode_graph_writer;

GRANT SELECT, INSERT, UPDATE, DELETE
    ON graphlode_brain.domain_skills
    TO graphlode_app;

RESET ROLE;
