-- 0014_v0_2_1_security_concurrency_and_scale.sql
-- Immutable DDL for v0.2.1 security, concurrency, operational state, and indexing:
--   1. Restricted `graphlode_graph_writer` role isolating AGE Cypher execution from `graphlode_owner`
--   2. `graphlode.agreements.current_terms_sha256` trigger-maintained O(1) GL002 hash cache
--   3. `graphlode_ops.outbox_queue` crash-safe `IN_FLIGHT`/`UNDO_REQUESTED` states & `lease_expires_at`
--   4. `graphlode_ops.triage_queue` atomic `PROMOTING` claim state
--   5. `graphlode_ops.chain_checkpoints` (FORCE RLS) for O(delta) incremental hash-chain verification
--   6. `graphlode_ops.wb_revoked_sessions` & `wb_session_watermark` for multi-worker fail-closed logout
--   7. `graphlode_ops.schema_functions` checksum registry for repeatable `sql/functions/*.sql` modules
--   8. Missing hot-path partial B-tree indexes on `domain_entities`, `conservation_ledger`, `outbox_queue`,
--      plus AGE vertex property indexes on existing `ag_*` graphs.

-- ============================================================================
-- 1. Restricted AGE execution role (`graphlode_graph_writer`)
-- ============================================================================
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'graphlode_graph_writer') THEN
        CREATE ROLE graphlode_graph_writer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
    EXECUTE format('GRANT graphlode_graph_writer TO %I', CURRENT_USER);
END $$;

REVOKE ALL ON SCHEMA graphlode FROM graphlode_graph_writer;
REVOKE ALL ON SCHEMA graphlode_ops FROM graphlode_graph_writer;
GRANT USAGE ON SCHEMA ag_catalog TO graphlode_graph_writer;
GRANT USAGE ON SCHEMA extensions TO graphlode_graph_writer;
GRANT SELECT ON ag_catalog.ag_graph, ag_catalog.ag_label TO graphlode_graph_writer;

DO $$
DECLARE
    fn RECORD;
BEGIN
    FOR fn IN
        SELECT p.oid::regprocedure AS sig, p.proname
          FROM pg_catalog.pg_proc p
          JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
         WHERE n.nspname = 'ag_catalog'
           AND p.proname NOT IN (
               'create_graph',
               'drop_graph',
               'alter_graph',
               'create_vlabel',
               'create_elabel',
               'drop_label',
               'alter_label',
               'load_labels_from_file',
               'load_edges_from_file'
           )
    LOOP
        EXECUTE pg_catalog.format(
            'GRANT EXECUTE ON FUNCTION %s TO graphlode_graph_writer',
            fn.sig
        );
    END LOOP;
END $$;

-- Grant graph-table access (and add property GIN indexes) on any already-provisioned `ag_*` tenant graphs
DO $$
DECLARE
    g_rec RECORD;
    v_lbl TEXT;
BEGIN
    FOR g_rec IN
        SELECT name::text AS gname
          FROM ag_catalog.ag_graph
         WHERE name::text LIKE 'ag\_%' ESCAPE '\'
    LOOP
        EXECUTE pg_catalog.format('GRANT USAGE ON SCHEMA %I TO graphlode_graph_writer', g_rec.gname);
        EXECUTE pg_catalog.format(
            'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA %I TO graphlode_graph_writer',
            g_rec.gname
        );
        EXECUTE pg_catalog.format(
            'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA %I TO graphlode_graph_writer',
            g_rec.gname
        );

        FOREACH v_lbl IN ARRAY ARRAY[
            'WorkEvent', 'Agreement', 'ContractClause', 'Waiver',
            'ChatterPromise', 'Runbook', 'CIAsset', 'DomainEntity'
        ]
        LOOP
            IF EXISTS (
                SELECT 1
                  FROM pg_catalog.pg_class c
                  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                 WHERE n.nspname = g_rec.gname
                   AND c.relname = v_lbl
                   AND c.relkind = 'r'
            ) THEN
                EXECUTE pg_catalog.format(
                    'CREATE INDEX IF NOT EXISTS %I ON %I.%I USING gin (properties)',
                    'idx_' || pg_catalog.lower(v_lbl) || '_props_gin',
                    g_rec.gname,
                    v_lbl
                );
            END IF;
        END LOOP;
    END LOOP;
END $$;

-- ============================================================================
-- 2. Switch to `graphlode_owner` for schema `graphlode` & `graphlode_ops` DDL
-- ============================================================================
SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions;
SET LOCAL ROLE graphlode_owner;

-- 2a. Trigger-maintained `current_terms_sha256` on `graphlode.agreements` (never overwrites `signed_terms_sha256`)
ALTER TABLE graphlode.agreements
    ADD COLUMN IF NOT EXISTS current_terms_sha256 CHAR(64);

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
           SET current_terms_sha256 = graphlode.compute_agreement_terms_sha256(v_tid, a.agreement_id)
         WHERE a.tenant_id = v_tid
           AND a.current_terms_sha256 IS NULL;
    END LOOP;
    PERFORM pg_catalog.set_config('graphlode.directory_lookup', v_prev_dir, true);
    PERFORM pg_catalog.set_config('graphlode.tenant_id', v_prev_tid, true);
EXCEPTION WHEN OTHERS THEN
    PERFORM pg_catalog.set_config('graphlode.directory_lookup', v_prev_dir, true);
    PERFORM pg_catalog.set_config('graphlode.tenant_id', v_prev_tid, true);
    RAISE;
END $$;

-- 2b. Widen `graphlode_ops.outbox_queue` status CHECK for crash-safe IN_FLIGHT / UNDO_REQUESTED states
ALTER TABLE graphlode_ops.outbox_queue
    ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ;

DO $$
DECLARE
    v_conname TEXT;
BEGIN
    FOR v_conname IN
        SELECT conname
          FROM pg_catalog.pg_constraint
         WHERE conrelid = 'graphlode_ops.outbox_queue'::regclass
           AND contype = 'c'
           AND pg_catalog.pg_get_constraintdef(oid) LIKE '%DEAD_LETTER%'
    LOOP
        EXECUTE pg_catalog.format(
            'ALTER TABLE graphlode_ops.outbox_queue DROP CONSTRAINT %I',
            v_conname
        );
    END LOOP;

    ALTER TABLE graphlode_ops.outbox_queue
        ADD CONSTRAINT chk_outbox_queue_status
        CHECK (status IN (
            'PENDING',
            'IN_FLIGHT',
            'DISPATCHED',
            'UNDO_REQUESTED',
            'CANCELLED_BY_UNDO',
            'DEAD_LETTER'
        ));
END $$;

-- 2c. Widen `graphlode_ops.triage_queue` status CHECK for atomic `PROMOTING` claim state
DO $$
DECLARE
    v_conname TEXT;
BEGIN
    FOR v_conname IN
        SELECT conname
          FROM pg_catalog.pg_constraint
         WHERE conrelid = 'graphlode_ops.triage_queue'::regclass
           AND contype = 'c'
           AND pg_catalog.pg_get_constraintdef(oid) LIKE '%AUTO_COMMITTED%'
    LOOP
        EXECUTE pg_catalog.format(
            'ALTER TABLE graphlode_ops.triage_queue DROP CONSTRAINT %I',
            v_conname
        );
    END LOOP;

    ALTER TABLE graphlode_ops.triage_queue
        ADD CONSTRAINT chk_triage_queue_status
        CHECK (status IN (
            'OPEN',
            'PROMOTING',
            'AUTO_COMMITTED',
            'APPROVED',
            'REJECTED',
            'SUPERSEDED'
        ));
END $$;

-- 2d. `graphlode_ops.chain_checkpoints` (FORCE RLS) for O(delta) incremental hash-chain verification
CREATE TABLE IF NOT EXISTS graphlode_ops.chain_checkpoints (
    tenant_id       TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    checkpoint_seq  BIGINT NOT NULL CHECK (checkpoint_seq > 0),
    checkpoint_hash CHAR(64) NOT NULL CHECK (checkpoint_hash ~ '^[0-9a-f]{64}$'),
    verified_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, checkpoint_seq)
);

ALTER TABLE graphlode_ops.chain_checkpoints ENABLE ROW LEVEL SECURITY;
ALTER TABLE graphlode_ops.chain_checkpoints FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS chain_checkpoints_tenant_sel ON graphlode_ops.chain_checkpoints;
CREATE POLICY chain_checkpoints_tenant_sel ON graphlode_ops.chain_checkpoints
    FOR SELECT
    USING (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''));

DROP POLICY IF EXISTS chain_checkpoints_tenant_ins ON graphlode_ops.chain_checkpoints;
CREATE POLICY chain_checkpoints_tenant_ins ON graphlode_ops.chain_checkpoints
    FOR INSERT
    WITH CHECK (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''));

DROP POLICY IF EXISTS chain_checkpoints_tenant_upd ON graphlode_ops.chain_checkpoints;
CREATE POLICY chain_checkpoints_tenant_upd ON graphlode_ops.chain_checkpoints
    FOR UPDATE
    USING (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''))
    WITH CHECK (tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), ''));

DROP POLICY IF EXISTS chain_checkpoints_owner_del ON graphlode_ops.chain_checkpoints;
CREATE POLICY chain_checkpoints_owner_del ON graphlode_ops.chain_checkpoints
    FOR DELETE
    USING (
        CURRENT_USER = 'graphlode_owner'
        AND tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
    );

DROP TRIGGER IF EXISTS trg_00_tenant_context ON graphlode_ops.chain_checkpoints;
CREATE TRIGGER trg_00_tenant_context
    BEFORE INSERT OR UPDATE ON graphlode_ops.chain_checkpoints
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_enforce_tenant_context();

REVOKE ALL ON graphlode_ops.chain_checkpoints FROM PUBLIC, graphlode_app, graphlode_control;
GRANT SELECT, INSERT, UPDATE ON graphlode_ops.chain_checkpoints TO graphlode_app;

-- 2e. Multi-worker fail-closed Workbench session revocation tables (non-tenant global ops state)
CREATE TABLE IF NOT EXISTS graphlode_ops.wb_revoked_sessions (
    jti        TEXT PRIMARY KEY CHECK (pg_catalog.length(jti) BETWEEN 8 AND 128),
    issued_us  BIGINT NOT NULL CHECK (issued_us >= 0),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_wb_revoked_sessions_expires
    ON graphlode_ops.wb_revoked_sessions (expires_at);

CREATE TABLE IF NOT EXISTS graphlode_ops.wb_session_watermark (
    id                  SMALLINT PRIMARY KEY CHECK (id = 1),
    min_valid_issued_us BIGINT NOT NULL DEFAULT 0 CHECK (min_valid_issued_us >= 0),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO graphlode_ops.wb_session_watermark (id, min_valid_issued_us)
VALUES (1, 0)
ON CONFLICT (id) DO NOTHING;

REVOKE ALL ON graphlode_ops.wb_revoked_sessions, graphlode_ops.wb_session_watermark
    FROM PUBLIC, graphlode_control;
GRANT SELECT, INSERT, UPDATE, DELETE ON graphlode_ops.wb_revoked_sessions TO graphlode_app;
GRANT SELECT, UPDATE ON graphlode_ops.wb_session_watermark TO graphlode_app;

-- 2f. Checksum registry for repeatable `sql/functions/*.sql` modules
CREATE TABLE IF NOT EXISTS graphlode_ops.schema_functions (
    module_name TEXT PRIMARY KEY,
    sha256      CHAR(64) NOT NULL,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

REVOKE ALL ON graphlode_ops.schema_functions FROM PUBLIC, graphlode_app, graphlode_control;
GRANT SELECT ON graphlode_ops.schema_functions TO graphlode_app, graphlode_control;

-- 2g. Strictly scoped owner-only RLS UPDATE policy permitting commit-time sealing of uncommitted
--     negative placeholder rows (`tenant_seq < 0 -> tenant_seq > 0`) inside trg_zz_seal_ledger_hash_chain.
--     Committed rows (`tenant_seq > 0`) remain double-locked by both RLS and trg_05_immutable_conservation_ledger.
DROP POLICY IF EXISTS conservation_ledger_owner_seal_upd ON graphlode.conservation_ledger;
CREATE POLICY conservation_ledger_owner_seal_upd ON graphlode.conservation_ledger
    FOR UPDATE
    USING (
        CURRENT_USER = 'graphlode_owner'
        AND tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
        AND tenant_seq < 0
    )
    WITH CHECK (
        CURRENT_USER = 'graphlode_owner'
        AND tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')
        AND tenant_seq > 0
    );

-- 2h. Missing hot-path partial B-tree indexes (C-M09)
CREATE INDEX IF NOT EXISTS idx_domain_entities_contract_clauses_agr
    ON graphlode.domain_entities (tenant_id, (canonical_payload->>'external_agreement_ref'))
    WHERE entity_type = 'contract_clause' AND tx_superseded_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_ledger_tenant_provenance
    ON graphlode.conservation_ledger (tenant_id, provenance_entity_uid)
    WHERE provenance_entity_uid IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_ledger_tenant_event_bucket
    ON graphlode.conservation_ledger (tenant_id, agreement_id, event_id)
    WHERE bucket = 'PREPAID_BLOCK_BURNDOWN';

CREATE INDEX IF NOT EXISTS idx_outbox_inflight_lease
    ON graphlode_ops.outbox_queue (tenant_id, lease_expires_at)
    WHERE status IN ('IN_FLIGHT', 'UNDO_REQUESTED');

RESET ROLE;
