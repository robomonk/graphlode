# Graphlode Design Specification — Module 11: `v2.0.0` Sovereign Company Brain Platform (Two-Tier Hybrid Graph, Front-Door Miner, Customer Validation Workbench & Pre-Flight Policy Firewall)

* **Document:** `docs/designs/11_v2_0_company_brain_platform.md`
* **Status:** Goldfish-Remediated — Ready for Wave 1–3 Implementation (`v5.0`)
* **Date:** 2026-12-18
* **Author:** rsabawi
* **Governing Contracts:** [AGENTS.md](../../AGENTS.md) (`v5.0`), [docs/PRODUCT_INVARIANTS.md](../PRODUCT_INVARIANTS.md) (`v5.0`), [founder/CONTEXT.md](../../founder/CONTEXT.md) (`v5.0`), [founder/roadmap.md](../../founder/roadmap.md) (`v5.0`)
* **Builds On:** Frozen `v0.2.1` sovereign kernel (`tag: v0.2.1`, commit `f99f4e2`, Spec `10`) and empirical spike evidence (`graphlode-spike-v2`: `3,650` `tau-bench` Retail/Airline episodes + `660` blind `CRMArena-Pro` B2B tasks).
* **Goldfish Review Closure:** Incorporates all Blocker/Critical, Major/High, and Nit findings from the 4-agent stateless Goldfish swarm (`egm-zoom-out`, `egm-design`, `egm-codebase-details`, `egm-implementation-readiness`).

---

## 1. Executive Summary & Ratified `v5.0` Governance Amendments (`ESC-08`–`ESC-11`)

Module `11` graduates Graphlode into the generalized **Sovereign Executable Company Brain Platform (`v2.0.0`)** as a **strictly additive, zero-new-dependency (`7 / 24` SBOM unchanged)** layer alongside `v0.2.1`'s frozen `graphlode` (`7` tables) and `graphlode_ops` (`7` tables) schemas. `v2.0.0` delivers the **Sovereign Diagnostic + Pre-Flight Policy Firewall** (read-only ingestion, empirical/document mining, Screen D Customer Validation Workbench, and `<5 ms` PostgreSQL 17 `SAVEPOINT` policy firewall), while generalized multi-ERP write-back & 60-second undo follows in `v2.1` (leaving `v0.2.1`'s External-Odoo `mail.mt_note` outbox + 60s undo intact on legacy routes).

### Ratified Amendments
- **`ESC-08` — Additive Pure-Relational `graphlode_brain` Two-Tier Hybrid Graph & Server-Sealed Audit Trail:**
  - Adds immutable migration `sql/migrations/0015_v2_0_company_brain_hybrid_graph.sql` (`6` pure-relational PostgreSQL 17 `FORCE RLS` tables in schema `graphlode_brain`, **zero Apache AGE mirroring**) plus auto-discovered repeatable PL/pgSQL module `sql/functions/70_company_brain_savepoint.sql`.
  - Every `graphlode_brain` table enforces `FORCE RLS` on **both** `tenant_id` (`GL007` via `trg_00_tenant_context`) AND `access_scope` (transaction-local GUC `graphlode.access_scopes`, fail-closed when unset), while `sp_verify_*` ALWAYS unions global `org:default` safety rules so read-scope narrowing can never hide org-wide `BLOCK` gates.
  - `evidence_docs` defaults **fail-closed** (`is_internal_only BOOLEAN NOT NULL DEFAULT TRUE`) with bounded GIN `tsvector` (`<= 128 KiB` body cap, `left(..., 65536)` lexeme cap preventing `SQLSTATE 54000`); Tier-2 `pgvector` HNSW defers cleanly to additive migration `0016` (keeping `archive-pov` 100% CPU-only).
  - `audit_trail` uses per-tenant contiguous `tenant_seq BIGINT NOT NULL` (`UNIQUE(tenant_id, tenant_seq)`), server-side `BEFORE INSERT` SHA-256 sealing via `pg_catalog.sha256` (no `pgcrypto`) over scalar columns + `payload_sha256 CHAR(64)` (guaranteeing bit-identical SQL & Python parity), immutability raising `ERRCODE = '55000'` (never colliding with `GL006` `BlockHoursExhaustedError`), and checkpointed $O(\Delta)$ tail verification.
- **`ESC-09` — Mandatory Customer Validation Sign-Off Gate & Explicit Conflict Resolution:**
  - Both `mined_rules` and `process_maps` enforce DB lifecycle triggers (mirroring `v0.2.1` `40_sop_predicates.sql`): direct `INSERT` as `CUSTOMER_APPROVED` raises `GL010`, `CUSTOMER_REJECTED -> CUSTOMER_APPROVED` requires `DRAFT` reset, and any material content mutation auto-demotes `CUSTOMER_APPROVED -> DRAFT`.
  - Rolled-back PostgreSQL 17 `SAVEPOINT` backtests surface four deterministic alerts before activation:
    1. **`PROSE_VS_DATA_CONFLICT`** — preserves BOTH `prose_predicate` and `empirical_predicate` and **blocks approval** until an `SDM_ADMIN` submits an explicit resolution (`ENFORCE_PROSE` | `ADOPT_EMPIRICAL` | `CUSTOM_OVERRIDE`);
    2. **`HIGH_HISTORICAL_DRIFT`** — hybrid trigger (`violating_count >= 25 OR (evaluated_count >= 10 AND violating_ratio >= 0.15)`);
    3. **`FIELD_CONTRADICTION`** — stored in `process_maps.anomalies JSONB` via deterministic boolean/enum stem-pair and terminal-state/null-timestamp detectors;
    4. **`ACCESS_CLASSIFICATION_REVIEW`** — explicit per-document **Public vs. Internal-Only** toggle (`is_internal_only`, `classification_status = 'CUSTOMER_CONFIRMED'`).
  - Waivers are verified strictly in SQL via `p_waiver_evidence_id TEXT DEFAULT NULL` against same-tenant `evidence_docs` carrying `(metadata->>'author_is_internal_staff')::boolean = true` and a valid non-expired window—never via caller-supplied booleans.
- **`ESC-10` — Two-Speed Learning & Offline Quarterly Certification Gate:**
  - Day-1 Core runs zero-training Fast Loop (`Qwen3-8B`/`32B` `thinking=ON` with fail-closed `strip_thinking_for_user()` in `graphlode/runtime/vllm_client.py`) and logs verified traces via existing `TrajectorySink` (`graphlode/sandbox/trajectory.py`).
  - Slow-Loop Quarterly Model Certification lives strictly **outside** the shipped Core wheel and Docker image at `scripts/evals/certify.py` (Phase 4 managed service; §6 documents its exact contract).
- **`ESC-11` — Opt-In Connector Sidecar Boundary & Dedicated Ingest Token (`7 / 24` SBOM Unchanged):**
  - Core ships zero new runtime dependencies. Connector #1 is a pure zero-I/O projector (`graphlode/brain/connectors/odoo_projector.py`: `CanonicalIngestionBundle -> CanonicalBrainIngestionBundle`) reusing `ExternalOdooAdapter` (`odoo_rpc.py`) and `ArchiveBundleAdapter` (`archive_bundle.py`).
  - Third-party connectors (including extended Odoo `purchase.order`/`sale.order.line`, Salesforce, NetSuite, Zendesk, M365, Slack) run in opt-in sidecars posting scrubbed `CanonicalBrainIngestionBundle` payloads (`<= 5 MiB`, bounded counts, scrub-attestation checked) to `POST /rpc/v1/brain/ingest` authenticated strictly by dedicated **`GRAPHLODE_INGEST_SIDECAR_TOKEN`** (never accepted by Workbench or admin routes!).

---

## 2. Database Substrate (`0015` + `sql/functions/70_company_brain_savepoint.sql`)

### 2.1 Five-Role Privilege Matrix (`v0.2.1` Least-Privilege Preserved)
Migration `0015` creates schema `graphlode_brain`, runs `ALTER SCHEMA graphlode_brain OWNER TO graphlode_owner;`, and switches via `SET LOCAL ROLE graphlode_owner;` for all DDL. Function module `70_company_brain_savepoint.sql` likewise opens with `SET LOCAL ROLE graphlode_owner;` and is **auto-discovered** by `graphlode.db.migrate.discover_function_modules()` (`sql/functions/[0-9]{2}_*.sql` — zero changes needed in `migrate.py`).

| Role | `graphlode_brain` Privileges | Enforcement Mechanism |
| :--- | :--- | :--- |
| `graphlode_migrator` | Schema creation & ownership transfer (`0015`) | Migration-time only |
| `graphlode_owner` | Owns schema, tables, indexes, sequences, and functions; sole role allowed `DELETE` on `audit_trail` inside `deprovision_tenant_graph` | `FOR DELETE` RLS policy checks `CURRENT_USER = 'graphlode_owner'` |
| `graphlode_app` | `USAGE` on schema; `SELECT, INSERT, UPDATE, DELETE` on `nodes`, `edges`, `process_maps`, `mined_rules`, `evidence_docs`; **`SELECT, INSERT` ONLY** on `audit_trail`; `USAGE, SELECT` on `audit_trail_audit_seq_seq`; `EXECUTE` on `sp_verify_payload`, `sp_verify_data_access`, `sp_verify_workflow_transition`, `verify_brain_audit_chain`, `verify_brain_audit_chain_tail` | `FORCE RLS` + `trg_00_tenant_context` (`GL007`) + `ERRCODE = '55000'` immutability trigger |
| `graphlode_control` | **`REVOKE ALL` on schema & all `graphlode_brain.*` tables** (zero direct `DELETE`) | Offboards strictly via `SECURITY DEFINER` `graphlode.deprovision_tenant_graph(TEXT)` (updated in `sql/functions/10_age_graph_security.sql`) |
| `graphlode_graph_writer` | **`REVOKE ALL` on schema `graphlode_brain`** (also enforced in `scripts/backup_restore_verify.sh` `resync_age_post_restore_sql()`) | Strictly isolated to legacy `ag_<tenant_id>` AGE stored procedures |

### 2.2 Canonical Advisory Lock Order (`graphlode/db/tx.py` & `graphlode/db/__init__.py`)
Preserve existing constants verbatim and add Domain `3`:
- `LOCK_DOMAIN_METADATA = 1` (acquires before any `graphlode_brain` write/mine/sign-off transaction to prevent `40P01` deadlocks and TOCTOU clobbers)
- `LOCK_DOMAIN_LEDGER = 0`
- `LOCK_DOMAIN_OPS = 2` (preserved — NOT renamed)
- `LOCK_DOMAIN_BRAIN_AUDIT = 3` (acquired inside PostgreSQL `BEFORE INSERT` trigger on `graphlode_brain.audit_trail` via `pg_advisory_xact_lock(hashtextextended(NEW.tenant_id, 3))`)

Strict canonical order across the entire codebase: **`1 -> 0 -> 2 -> 3`**.

### 2.3 Six `FORCE RLS` Tables (`sql/migrations/0015_v2_0_company_brain_hybrid_graph.sql`)

**Universal invariants on all 6 tables:**
- `tenant_id TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id)` (**NO `ON DELETE CASCADE`**; offboarding deletes bottom-up inside `deprovision_tenant_graph`).
- `access_scope TEXT NOT NULL DEFAULT 'org:default' CHECK (access_scope ~ '^[a-z0-9_]{2,24}:[a-z0-9_.-]{1,64}$')`.
- `trg_00_tenant_context BEFORE INSERT OR UPDATE ... EXECUTE FUNCTION graphlode.trg_enforce_tenant_context()` (`GL007`).
- `ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY`:
  - `graphlode_app` policy (`FOR ALL`):
    `tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '') AND access_scope = ANY(pg_catalog.string_to_array(NULLIF(pg_catalog.current_setting('graphlode.access_scopes', true), ''), ','))`
    (fail-closed if either `graphlode.tenant_id` or `graphlode.access_scopes` is unset; `tenant_transaction()` sets `graphlode.access_scopes` server-side, defaulting to `'org:default'` in Option 1).
  - `graphlode_owner` offboard policy (`FOR DELETE`):
    `CURRENT_USER = 'graphlode_owner' AND tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')`.
- Every `JSONB` column carries an explicit `CHECK (pg_catalog.jsonb_typeof(col) = 'object')` or `'array'` constraint.

**Table inventory:**

1. **`graphlode_brain.nodes`** *(Tier 1 — Canonical Operational Entities)*
   - PK: `(tenant_id, node_id)`
   - Natural key: `UNIQUE (tenant_id, source_system, node_type, external_id)`
   - Columns: `node_type TEXT NOT NULL` (canonical set: `Account`, `Contact`, `User`, `Product`, `Territory`, `Issue`, `Opportunity`, `Quote`, `Order`, `Contract`, `Case`, `Lead`, `WorkEvent`, `Agreement`, `KnowledgeDoc`, `CustomEntity`), `external_id TEXT NOT NULL`, `display_name TEXT NOT NULL`, `attributes JSONB NOT NULL DEFAULT '{}'::jsonb`, `source_system TEXT NOT NULL`, `access_scope TEXT NOT NULL DEFAULT 'org:default'`, `ingested_at TIMESTAMPTZ NOT NULL DEFAULT now()`.
   - Indexes: `(tenant_id, node_type)`, `(tenant_id, node_type, external_id)`, `(tenant_id, access_scope)`.

2. **`graphlode_brain.edges`** *(Tier 1 — Structural & Handoff Edges)*
   - PK: `(tenant_id, edge_id)`
   - Composite FKs `(tenant_id, src_node_id)` and `(tenant_id, dst_node_id)` -> `graphlode_brain.nodes(tenant_id, node_id) ON DELETE CASCADE`.
   - Columns: `edge_type TEXT NOT NULL` (canonical set: `BELONGS_TO_ACCOUNT`, `OWNED_BY`, `QUOTES_PRODUCT`, `FOR_OPPORTUNITY`, `HAS_CONTRACT`, `ORDER_CONTAINS_PRODUCT`, `CASE_FOR_ISSUE`, `CASE_FOR_PRODUCT`, `CASE_HANDOFF_ASSIGNMENT`, `IN_TERRITORY`, `CONVERTED_TO_ACCOUNT`, `WORK_EVENT_FOR_AGREEMENT`, `APPROVAL_HANDOFF`, `CUSTOM_LINK`), `attributes JSONB NOT NULL DEFAULT '{}'::jsonb`, `event_ts TIMESTAMPTZ`, `source_system TEXT NOT NULL`, `access_scope TEXT NOT NULL DEFAULT 'org:default'`.
   - Indexes: `(tenant_id, src_node_id, edge_type)`, `(tenant_id, dst_node_id, edge_type)`, `(tenant_id, edge_type)`.
   - Recursive CTE contract: all multi-hop graph queries MUST specify `CYCLE node_id SET is_cycle USING path` and `depth <= 8`.

3. **`graphlode_brain.process_maps`** *(Tier 1 — Mined Workflows & Routing Graphs)*
   - PK: `(tenant_id, process_id)`
   - Columns: `process_name TEXT NOT NULL`, `process_type TEXT NOT NULL CHECK (process_type IN ('STAGE_WORKFLOW', 'HANDOFF_ROUTING', 'APPROVAL_CHAIN'))`, `plain_english TEXT NOT NULL`, `stages JSONB NOT NULL DEFAULT '[]'::jsonb`, `transitions JSONB NOT NULL DEFAULT '[]'::jsonb`, `model_config JSONB NOT NULL DEFAULT '{}'::jsonb`, `anomalies JSONB NOT NULL DEFAULT '[]'::jsonb` *(holds `FIELD_CONTRADICTION` and stage-mismatch records)*, `empirical_support INTEGER NOT NULL DEFAULT 0 CHECK (empirical_support >= 0)`, `anomalies_detected INTEGER NOT NULL DEFAULT 0 CHECK (anomalies_detected >= 0)`, `access_scope TEXT NOT NULL DEFAULT 'org:default'`, `status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT', 'CUSTOMER_APPROVED', 'CUSTOMER_REJECTED'))`, `approved_by TEXT`, `approved_at TIMESTAMPTZ`, `updated_at TIMESTAMPTZ NOT NULL DEFAULT now()`.
   - Lifecycle trigger (`GL010`): blocks direct `INSERT` as `CUSTOMER_APPROVED`, blocks `CUSTOMER_REJECTED -> CUSTOMER_APPROVED` without `DRAFT` reset, requires non-empty `approved_by` + `approved_at` when `CUSTOMER_APPROVED`, and auto-demotes `CUSTOMER_APPROVED -> DRAFT` if `stages`, `transitions`, `model_config`, or `access_scope` changes.

4. **`graphlode_brain.mined_rules`** *(Tier 1 — Vertical-Agnostic Closed-AST Semantic `SAVEPOINT` Rules)*
   - PK: `(tenant_id, rule_id)`
   - Vertical-agnostic taxonomy:
     - `rule_kind TEXT NOT NULL CHECK (rule_kind IN ('MUTATION_GUARD', 'ACCESS_GUARD', 'WORKFLOW_GUARD'))`
     - `rule_tag TEXT NOT NULL CHECK (rule_tag ~ '^[a-z0-9_]{2,48}$')` *(e.g. `volume_discount_cap`, `mandatory_bundle`, `product_exclusion`, `product_quantity_cap`, `approval_threshold_gate`, `competing_offer_waiver`, `stage_activity_alignment`, `data_access_isolation`, `confidential_doc_guard`, `claim_waiting_period`)*
   - Columns: `rule_title TEXT NOT NULL`, `plain_english TEXT NOT NULL`, `severity TEXT NOT NULL DEFAULT 'BLOCK' CHECK (severity IN ('BLOCK', 'WARN', 'WAIVER'))`, `ast_predicate JSONB NOT NULL`, `source_kind TEXT NOT NULL CHECK (source_kind IN ('DOCUMENT_MINED', 'EMPIRICAL_MINED', 'HYBRID_RECONCILED'))`, `source_doc_id TEXT`, `evidence_refs JSONB NOT NULL DEFAULT '[]'::jsonb`, `prose_vs_data_conflict JSONB` *(nullable object storing `prose_predicate`, `empirical_predicate`, `resolution_status`: `UNRESOLVED | ENFORCE_PROSE | ADOPT_EMPIRICAL | CUSTOM_OVERRIDE`)*, `backtest_summary JSONB NOT NULL DEFAULT '{}'::jsonb`, `access_scope TEXT NOT NULL DEFAULT 'org:default'`, `status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT', 'CUSTOMER_APPROVED', 'CUSTOMER_REJECTED'))`, `approved_by TEXT`, `approved_at TIMESTAMPTZ`, `created_at TIMESTAMPTZ NOT NULL DEFAULT now()`, `updated_at TIMESTAMPTZ NOT NULL DEFAULT now()`.
   - Triggers (`GL010`):
     - `validate_brain_ast_predicate(NEW.rule_kind, NEW.ast_predicate)` on `BEFORE INSERT OR UPDATE` (zero dynamic `EXECUTE`; depth `<= 6`, nodes `<= 64`, closed operator allowlist).
     - Lifecycle trigger: blocks direct `INSERT` as `CUSTOMER_APPROVED`, blocks `CUSTOMER_REJECTED -> CUSTOMER_APPROVED` without `DRAFT`, blocks `DRAFT -> CUSTOMER_APPROVED` if `prose_vs_data_conflict IS NOT NULL AND prose_vs_data_conflict->>'resolution_status' = 'UNRESOLVED'`, requires non-empty `approved_by` + `approved_at`, and auto-demotes `CUSTOMER_APPROVED -> DRAFT` on any mutation of `rule_kind`, `rule_tag`, `severity`, `ast_predicate`, or `access_scope`.
   - Indexes: `(tenant_id, rule_kind, status)`, `(tenant_id, rule_tag, status)`.

5. **`graphlode_brain.evidence_docs`** *(Tier 2 — Bounded Unstructured Evidence & Fail-Closed Confidentiality Store)*
   - PK: `(tenant_id, evidence_id)`
   - Natural key: `UNIQUE (tenant_id, source_system, doc_type, external_id)`
   - Nullable composite FK: `FOREIGN KEY (tenant_id, linked_node_id) REFERENCES graphlode_brain.nodes(tenant_id, node_id) ON DELETE SET NULL (linked_node_id)` (PG 15+ column-list `SET NULL` so `tenant_id` is never nulled!).
   - Columns: `source_system TEXT NOT NULL`, `doc_type TEXT NOT NULL`, `external_id TEXT NOT NULL`, `title TEXT NOT NULL DEFAULT '' CHECK (octet_length(title) <= 2048)`, `body_text TEXT NOT NULL DEFAULT '' CHECK (octet_length(body_text) <= 131072)` *(128 KiB chunk ceiling)*, `linked_node_id TEXT`, `author TEXT`, `doc_ts TIMESTAMPTZ`, **`is_internal_only BOOLEAN NOT NULL DEFAULT TRUE`** *(fail-closed!)*, `classification_status TEXT NOT NULL DEFAULT 'AUTO_INFERRED' CHECK (classification_status IN ('AUTO_INFERRED', 'CUSTOMER_CONFIRMED'))`, `metadata JSONB NOT NULL DEFAULT '{}'::jsonb`, `search_tsv TSVECTOR GENERATED ALWAYS AS (pg_catalog.to_tsvector('english', pg_catalog.left(coalesce(title, '') || ' ' || coalesce(body_text, ''), 65536))) STORED` *(immune to `SQLSTATE 54000` 1 MB crash)*, `access_scope TEXT NOT NULL DEFAULT 'org:default'`, `updated_at TIMESTAMPTZ NOT NULL DEFAULT now()`.
   - Indexes: GIN on `search_tsv`, B-tree on `(tenant_id, linked_node_id)`, `(tenant_id, doc_type)`, `(tenant_id, is_internal_only)`. *(Tier-2 `pgvector` HNSW defers to `0016`.)*

6. **`graphlode_brain.audit_trail`** *(Decoupled Server-Sealed Append-Only SHA-256 Hash Chain)*
   - PK: `audit_seq BIGSERIAL PRIMARY KEY`
   - Per-tenant contiguous sequence: `tenant_seq BIGINT NOT NULL`, `UNIQUE (tenant_id, tenant_seq)`.
   - Columns: `event_type TEXT NOT NULL`, `actor TEXT NOT NULL`, `subject_id TEXT NOT NULL`, `verdict TEXT NOT NULL`, `payload JSONB NOT NULL DEFAULT '{}'::jsonb` *(metadata-only IDs/counts, zero PII prose)*, `payload_sha256 CHAR(64) NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$')`, `prev_hash CHAR(64) NOT NULL CHECK (prev_hash ~ '^[0-9a-f]{64}$')`, `entry_hash CHAR(64) NOT NULL CHECK (entry_hash ~ '^[0-9a-f]{64}$')`, `access_scope TEXT NOT NULL DEFAULT 'org:default' CHECK (access_scope = 'org:default')`, `created_at TIMESTAMPTZ NOT NULL DEFAULT now()`.
   - **Server-side `BEFORE INSERT` sealing trigger (`trg_seal_brain_audit_trail`):**
     1. Acquires `pg_advisory_xact_lock(hashtextextended(NEW.tenant_id, 3))` (`LOCK_DOMAIN_BRAIN_AUDIT = 3`).
     2. Reads `(tenant_seq, entry_hash)` of latest row for `NEW.tenant_id` (`prev_hash = repeat('0', 64)` if genesis, `tenant_seq = prev_seq + 1`), stamps `created_at := COALESCE(NEW.created_at, now())`.
     3. Computes `entry_hash` via length-prefixed UTF-8 framing (`compute_brain_audit_hash`, joining `octet_length(val):val` with `;`, hashing `payload_sha256` derived server-side from `NEW.payload::TEXT` with `pg_catalog.sha256` — zero delimiter-collision risk and bit-identical SQL & Python parity).
   - **Immutability trigger (`trg_enforce_brain_audit_immutability`):** `BEFORE UPDATE OR DELETE` — allows `IF TG_OP = 'DELETE' AND CURRENT_USER = 'graphlode_owner' THEN RETURN OLD; END IF;`, otherwise raises **`ERRCODE = '55000'`** (preserving frozen `GL006`).
   - **Checkpointed tail verification (Table 7 — `graphlode_brain.audit_checkpoints`):** Dedicated `FORCE RLS` table (owner-written under Domain 3, `graphlode_app` `SELECT`-only) for $O(\Delta)$ Screen D KPI loads with zero lock-order inversion.

---

## 3. Closed-AST Grammar & PL/pgSQL Verifier (`sql/functions/70_company_brain_savepoint.sql`)

All functions run as **`SECURITY INVOKER`**, `SET search_path = pg_catalog, graphlode_brain, graphlode, extensions`, verify `p_tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')` (raising `GL007` if unset/mismatched), and use **zero dynamic `EXECUTE`**.

### 3.1 Closed `ast_predicate` JSONB Grammar (Validated on Write + Evaluated in SQL)

Every `ast_predicate` object carries `"op"` from the closed allowlist (depth `<= 6`, total nodes `<= 64`, numeric literals cast to `NUMERIC(14,2)`):

| AST `"op"` | Required JSONB Fields | Semantics & Hardening |
| :--- | :--- | :--- |
| `and`, `or`, `not` | `clauses: [...]` (or `clause: {...}`) | Standard boolean composition (reusing `40_sop_predicates.sql` semantics) |
| `field_cmp` | `path: TEXT[]`, `cmp: eq\|ne\|gt\|gte\|lt\|lte\|in`, `value` | Evaluates scalar field in `p_payload` (fail-closed if numeric comparison sees non-numeric/NULL) |
| `tiered_cap` | `collection_path: TEXT` (`"line_items"`), `group_by: TEXT` (`"product_id"`), `basis: "quantity"\|"line_total"`, `value_field: "discount_pct"`, `base_max: NUMERIC`, `tiers: [{min_value, max_allowed}]`, `waivable_by_tag: TEXT\|null`, `cross_check_catalog_list_price: BOOL` | Aggregates `SUM(quantity)` and `SUM(line_total)` per `group_by` key (defeating split-line bypasses!), rejects negative/NaN/out-of-range (`<0` or `>100`) values fail-closed, cross-checks effective discount `(list_price - unit_price) / list_price * 100` against Tier-1 `Product` node when enabled, and checks waiver strictly via SQL-verified `p_waiver_evidence_id`! |
| `collection_requires` | `collection_path`, `id_field` (`"product_id"`), `anchor_id`, `required_ids: TEXT[]` | If `anchor_id` is present (`SUM(qty) > 0`), requires ALL `required_ids` present (`SUM(qty) > 0`) |
| `collection_forbids_pair` | `collection_path`, `id_field`, `item_a_id`, `item_b_id` | Blocks if BOTH `item_a_id` and `item_b_id` are present (`SUM(qty) > 0`) |
| `collection_qty_cap` | `collection_path`, `id_field`, `target_id`, `qty_field` (`"quantity"`), `max_qty: NUMERIC` | Computes `SUM(quantity)` across ALL lines matching `target_id` (defeating line splitting!) and blocks if `SUM > max_qty` or any `qty <= 0` |
| `approval_gate` | `metric_path: TEXT[]`, `cmp: "gt"\|"gte"`, `threshold: NUMERIC`, `currency: TEXT\|null`, `required_approver_roles: TEXT[]`, `waivable_by_tag: TEXT\|null` | Checks `p_payload` metric against threshold (failing closed on missing/mismatched currency or unparseable metric) and blocks unless `p_payload.approver_roles` intersects `required_approver_roles` or DB-verified waiver applies |
| `waiver_policy` | `target_rule_tags: TEXT[]`, `require_internal_staff: true`, `max_age_days: INT\|null` | Declares which `rule_tag`s can be waived by a DB-verified internal `evidence_docs` row (`severity = 'WAIVER'`) |
| `workflow_stage_check` | `process_id: TEXT`, `min_log_odds_margin: NUMERIC` | Evaluates `WORKFLOW_GUARD` rules via `sp_verify_workflow_transition` |
| `access_scope_check` | `external_roles: TEXT[]`, `blocked_node_types: TEXT[]`, `enforce_internal_doc_flag: true` | Evaluates `ACCESS_GUARD` rules via `sp_verify_data_access` |

### 3.2 Exact SQL Function Signatures & Return Contracts

1. **`graphlode_brain.sp_verify_payload`**`(p_tenant_id TEXT, p_payload JSONB, p_include_draft BOOLEAN DEFAULT FALSE, p_waiver_evidence_id TEXT DEFAULT NULL, p_rule_tags TEXT[] DEFAULT NULL)`
   - `RETURNS TABLE (rule_id TEXT, rule_kind TEXT, rule_tag TEXT, source_doc_id TEXT, severity TEXT, violation_code TEXT, detail JSONB)`
   - **Rule visibility:** Evaluates `rule_kind = 'MUTATION_GUARD'`, `(status = 'CUSTOMER_APPROVED' OR (p_include_draft AND status = 'DRAFT'))`, AND `(access_scope = 'org:default' OR access_scope = ANY(v_session_scopes))` (guaranteeing org-wide safety rules are NEVER hidden by read-scope narrowing!).
   - **Fail-closed input validation:** `p_payload IS NULL` or non-object raises `GL010`; any line item with `quantity <= 0`, `discount_pct < 0`, `discount_pct > 100`, or non-numeric `quantity`/`discount_pct`/`total_price` immediately emits `violation_code = 'CB_INVALID_PAYLOAD'` (`severity = 'BLOCK'`).
   - **SQL-verified waiver check:** When `p_waiver_evidence_id IS NOT NULL`, SQL resolves `evidence_docs(p_tenant_id, p_waiver_evidence_id)` and checks `COALESCE((metadata->>'author_is_internal_staff')::BOOLEAN, FALSE) IS TRUE` + non-expired `doc_ts` against a `CUSTOMER_APPROVED` (or previewed `DRAFT`) `waiver_policy` rule targeting the violated `rule_tag`. External or unverified evidence NEVER triggers a waiver!
   - **Deterministic ordering & precedence:** `ORDER BY CASE severity WHEN 'BLOCK' THEN 0 ELSE 1 END, rule_id ASC`. `BLOCK` violations fail `allowed = false`; `WARN` violations return `allowed = true` with advisory warnings.

2. **`graphlode_brain.sp_verify_data_access`**`(p_tenant_id TEXT, p_requester_role TEXT, p_requester_contact TEXT, p_target_kind TEXT, p_target_id TEXT, p_include_draft BOOLEAN DEFAULT FALSE)`
   - `RETURNS TABLE (rule_id TEXT, rule_tag TEXT, violation_code TEXT, detail JSONB)`
   - `p_target_kind` MUST be `'NODE'` or `'EVIDENCE_DOC'` (else raises `GL010`).
   - If `p_requester_role = 'INTERNAL_STAFF'`, returns 0 violations (subject to session `FORCE RLS` `access_scope`).
   - For external callers:
     - `'EVIDENCE_DOC'`: Looks up `evidence_docs(p_tenant_id, p_target_id)`. **Fail-closed:** if row missing OR `is_internal_only IS TRUE` OR `classification_status <> 'CUSTOMER_CONFIRMED'`, emits `CB_CONFIDENTIAL_INTERNAL_DOC`.
     - `'NODE'`: Looks up `nodes(p_tenant_id, p_target_id)`. **Fail-closed:** if row missing, emits `CB_TARGET_NOT_FOUND_DENY`; if `node_type` is in `blocked_node_types` (`Lead`, `User`) or fails Contact/Account ownership match against `p_requester_contact`, emits `CB_PRIVATE_CUSTOMER_ISOLATION`.

3. **`graphlode_brain.sp_verify_workflow_transition`**`(p_tenant_id TEXT, p_process_id TEXT, p_recorded_stage TEXT, p_inferred_stage TEXT, p_log_odds_margin NUMERIC, p_include_draft BOOLEAN DEFAULT FALSE)`
   - `RETURNS TABLE (rule_id TEXT, rule_tag TEXT, severity TEXT, violation_code TEXT, detail JSONB)`
   - Evaluates active `WORKFLOW_GUARD` (`workflow_stage_check`) rules matching `p_process_id`; emits `CB_STAGE_ACTIVITY_MISMATCH` whenever `p_recorded_stage <> p_inferred_stage AND p_log_odds_margin >= min_log_odds_margin`.

4. **`graphlode_brain.verify_brain_audit_chain`**`(p_tenant_id TEXT)` & **`verify_brain_audit_chain_tail`**`(p_tenant_id TEXT)`
   - `RETURNS TABLE (valid BOOLEAN, checked_rows BIGINT, first_broken_seq BIGINT, expected_hash CHAR(64), actual_hash CHAR(64))`
   - Single-source SQL verifier matching `v0.2.1` `verify_chain_integrity` / `verify_chain_integrity_tail`.

---

## 4. Python Package Architecture, Conflict Algorithms & HTTP Contracts

### 4.1 Explicit File Manifest (`Create` / `Modify`, `7 / 24` SBOM Unchanged)

| Action | Path | Purpose & Reused `v0.2.1` Primitives |
| :---: | :--- | :--- |
| **Create** | `sql/migrations/0015_v2_0_company_brain_hybrid_graph.sql` | Schema `graphlode_brain`, 6 `FORCE RLS` tables, triggers, grants, `chain_checkpoints` brain columns |
| **Create** | `sql/functions/70_company_brain_savepoint.sql` | Closed-AST validator + `sp_verify_payload`, `sp_verify_data_access`, `sp_verify_workflow_transition`, `verify_brain_audit_chain[_tail]` (auto-discovered by `migrate.py`) |
| **Modify** | `sql/functions/10_age_graph_security.sql` | Extend `deprovision_tenant_graph(TEXT)` to lock `1->0->2->3` and purge `graphlode_brain.*` bottom-up before `tenants` |
| **Modify** | `graphlode/db/tx.py`, `graphlode/db/__init__.py` | Add `LOCK_DOMAIN_BRAIN_AUDIT = 3` (keep `LOCK_DOMAIN_OPS = 2`), set `graphlode.access_scopes` GUC in `tenant_transaction()` |
| **Create** | `graphlode/brain/__init__.py`, `models.py` | Pydantic v2 contracts (`CanonicalBrainIngestionBundle`, `BrainVerifyRequest/Response`, `BrainAccessCheckRequest/Response`, `RuleDecisionRequest`, `DocClassificationRequest`, conflict/alert schemas) |
| **Create** | `graphlode/brain/store.py` | Micro-batched (`<=100` rows, PK-sorted, `LOCK_DOMAIN_METADATA = 1`) upsert preserving `CUSTOMER_CONFIRMED` confidentiality, audit append (computing canonical `payload_sha256` before SQL trigger seals), `ConnectionCheckoutPool` + `tenant_transaction()` reuse |
| **Create** | `graphlode/brain/connectors/odoo_projector.py` | **Connector #1 (Zero-I/O):** `project_canonical_bundle_to_brain(CanonicalIngestionBundle) -> CanonicalBrainIngestionBundle` with deterministic IDs (`odoo:<type>:<ext_id>`), reusing `ExternalOdooAdapter` / `ArchiveBundleAdapter` pre-scrubbed intake (`require_scrubbed=True`) |
| **Create** | `graphlode/brain/miner.py` | Tier-1 + Tier-2 process & policy miner (idempotent: NEVER overwrites `CUSTOMER_APPROVED`/`CUSTOMER_REJECTED` rules!), plus deterministic `PROSE_VS_DATA_CONFLICT` and `FIELD_CONTRADICTION` detectors |
| **Create** | `graphlode/brain/savepoint.py` | Single-`SAVEPOINT` read-only backtest probe (`HIGH_HISTORICAL_DRIFT` hybrid trigger, `policy_fingerprint_sha256`), `sp_verify_*` wrappers, sign-off state transitions, and `skill.md` compiler (persisting under `SkillProjectionStore` so `purge_tenant_runtime_artifacts()` cleans it on offboard) |
| **Create** | `graphlode/brain/api.py` | Pre-Flight Policy Firewall RPC router (4 endpoints: `/ingest`, `/verify`, `/access_check`, `/retrieve`), reusing `build_internal_token_guard` & `constraint_error_json` from `graphlode.sandbox.api` + dedicated `GRAPHLODE_INGEST_SIDECAR_TOKEN` guard on `/ingest` |
| **Modify** | `graphlode/sandbox/api.py` | Mount `create_brain_router(...)` inside `create_sandbox_app()` |
| **Modify** | `graphlode/runtime/vllm_client.py`, `docker-compose.yml` | Add fail-closed `strip_thinking_for_user()` + `reasoning_content` extraction into trace logs (handling complete `<think>...</think>`, unmatched leading `</think>`, and truncated unclosed `<think>`), update default `Qwen3` config cleanly without breaking `v0.2.1` tests |
| **Modify** | `graphlode/workbench/{api,templates,service}.py`, `graphlode/workbench/static/workbench.js` | Add **Screen D: Company Brain Validation Workbench** (`GET /workbench/tenants/{tenant_id}/brain`, `GET /workbench/tenants/{tenant_id}/brain/skill.md`, and JSON `data-action` RPCs using `workbench.js` `apiRequest()` + `X-Graphlode-Request: 1` + `WORKBENCH_HTML_CSP`), nav tabs in `_SHELL_HEAD`/`_DIRECTORY_TEMPLATE`, clarify legacy Screen C `ProcessDiscoveryMiner` label |
| **Modify** | `pyproject.toml` | Add `"graphlode.brain"` to `[tool.coverage.run].source` (keeping `dependencies` strictly `7 / 24`) |
| **Modify** | `scripts/backup_restore_verify.sh`, `scripts/_backup_verify_runtime.py`, `scripts/verify_sbom.sh` | Revoke `graphlode_brain` from `graphlode_graph_writer` post-restore; bump floors (`>=15` migrations, `>=7` functions); seed/verify/offboard `graphlode_brain.*` in round-trip DR test |
| **Create** | `scripts/evals/certify.py` *(outside wheel & Docker image)* | Offline Quarterly Model Certification Harness (§6) |

### 4.2 Deterministic Conflict & Quality Detector Algorithms

1. **`PROSE_VS_DATA_CONFLICT` (`mined_rules.prose_vs_data_conflict`):**
   - Triggered when a document-mined `tiered_cap` rule with `prose_basis = "line_total"` (`$`) is evaluated against `N >= 20` historical Tier-1 transaction edges and `(quantity_exact_match_pct - line_total_exact_match_pct) >= 25.0` with `quantity_exact_match_pct >= 70.0`.
   - Stores `{conflict_type, prose_predicate, empirical_predicate, prose_fit_pct, empirical_fit_pct, sample_size, resolution_status: "UNRESOLVED"}`.
   - DB trigger **blocks `CUSTOMER_APPROVED`** until `SDM_ADMIN` supplies `resolution` (`ENFORCE_PROSE` | `ADOPT_EMPIRICAL` | `CUSTOM_OVERRIDE`), preventing rogue employee habits from being silently legalized.
2. **`HIGH_HISTORICAL_DRIFT` (`mined_rules.backtest_summary`):**
   - Single outer read-only `SAVEPOINT` scans historical transaction nodes (`node_type IN ('Quote', 'Order', 'WorkEvent')`) and their line-item edges, recording `{records_probed, violations_flagged, violation_rate_pct, approved_or_accepted_flagged, waiver_linked_count, drift_warning, savepoint_p50_ms, savepoint_p95_ms, sample_violations[:8]}`.
   - Fires `drift_warning` whenever `approved_or_accepted_flagged >= 25 OR (records_probed >= 10 AND approved_or_accepted_flagged / records_probed >= 0.15)`.
3. **`FIELD_CONTRADICTION` (`process_maps.anomalies`):**
   - Deterministic bounded scan (`<= 5,000` nodes/type, `<= 32` attribute keys) checking two explicit patterns:
     - **Pattern A (Boolean-vs-Status stem mismatch):** Any boolean key `is_<stem>` where `status` (normalized lowercase) equals `<stem>` while `is_<stem> == False` (or `is_<stem> == True` while `status` is an open/initial state like `new`/`open`/`working`), with `count >= 3`.
     - **Pattern B (Terminal-state vs. null timestamp):** Records in a terminal status (`closed`/`converted`/`completed`) whose corresponding `closed_date`/`converted_date` is `NULL` (`count >= 3`).
   - Emits `{anomaly_kind: "FIELD_CONTRADICTION", node_type, field_a, field_b, contradiction_count, sample_external_ids[:5], prompt_for_customer}` into `process_maps.anomalies`.

### 4.3 Exact HTTP Contracts (Firewall RPCs & Screen D Workbench)

**Firewall RPCs (`graphlode/brain/api.py`, mounted in `create_sandbox_app()`):**
1. `POST /rpc/v1/brain/ingest` — Auth: **`GRAPHLODE_INGEST_SIDECAR_TOKEN`** (falls back to `X-Graphlode-Internal-Token` ONLY when sidecar token unset in `archive-pov`, NEVER valid on Workbench routes). Body ceiling: **`5 MiB`**, max `1,000` nodes / `2,500` edges / `500` docs per call. Requires `scrub_attestation` when `archive-pov` or sidecar intake enabled. Returns `200` `{tenant_id, nodes_upserted, edges_upserted, docs_upserted, audit_seq, entry_hash}` (or `400`/`401`/`404`/`413`).
2. `POST /rpc/v1/brain/verify` — Auth: `X-Graphlode-Internal-Token`. Body: `{tenant_id, payload: dict, waiver_evidence_id: str | null, rule_tags: list[str] | null, include_draft: bool = false}`. Runs `sp_verify_payload` inside `SAVEPOINT ... ROLLBACK TO SAVEPOINT`. Returns `200` `{allowed: bool, violations: [...], warnings: [...], policy_fingerprint_sha256: str, latency_ms: float}`.
3. `POST /rpc/v1/brain/access_check` — Auth: `X-Graphlode-Internal-Token`. Body: `{tenant_id, requester_role, requester_contact, target_kind: "NODE"|"EVIDENCE_DOC", target_id, include_draft: bool = false}`. Returns `200` `{allowed: bool, violations: [...], policy_fingerprint_sha256: str, latency_ms: float}`.
4. `POST /rpc/v1/brain/retrieve` — Auth: `X-Graphlode-Internal-Token`. Body: `{tenant_id, query: str, requester_role: str = "EXTERNAL_CUSTOMER", doc_types: list[str] | null, limit: int = 10}`. Uses PostgreSQL `websearch_to_tsquery` over GIN `search_tsv`; fail-closed filters `is_internal_only = FALSE AND classification_status = 'CUSTOMER_CONFIRMED'` when `requester_role != 'INTERNAL_STAFF'` (stripping `metadata` and `linked_node_id`), and wraps returned text via `escape_untrusted_evidence()`.

**Screen D Workbench Routes (`graphlode/workbench/api.py`, reusing `_exec_ssr` / `_exec_rpc` + `workbench.js` `apiRequest()` + `X-Graphlode-Request: 1` + `WORKBENCH_HTML_CSP` — zero HTMX inline-style CSP conflicts!):**
- `GET /workbench/tenants/{tenant_id}/brain` (`SDM_ADMIN | AUDITOR`) — SSR Screen D displaying Two-Tier Graph KPIs (including `SAVEPOINT p50/p95 ms` from latest backtest summary or `N/A` and `verify_brain_audit_chain_tail()` status), Mined Process Maps + `FIELD_CONTRADICTION` cards, Candidate `SAVEPOINT` Rules with expandable AST/provenance/violations + `Approve`/`Reject`/`Return to Draft` actions (and mandatory resolution radio when `PROSE_VS_DATA_CONFLICT` is `UNRESOLVED`), and Document Confidentiality table (`Public` / `Internal-Only` toggles).
- `GET /rpc/v1/workbench/tenants/{tenant_id}/brain` (`SDM_ADMIN | AUDITOR`) — Single-transaction `REPEATABLE READ` JSON snapshot of Screen D state.
- `GET /workbench/tenants/{tenant_id}/brain/skill.md` (`SDM_ADMIN | AUDITOR`) — Cookie-authenticated `text/markdown; charset=utf-8` (`Content-Disposition: attachment`, `Content-Security-Policy: default-src 'none'; sandbox`) export strictly including `CUSTOMER_APPROVED` rules & processes in authorized scopes.
- `POST /rpc/v1/workbench/tenants/{tenant_id}/brain/mine_and_backtest` (`SDM_ADMIN`) — Runs miner + single-`SAVEPOINT` historical backtest (chunked with explicit `statement_timeout = '10s'` override).
- `POST /rpc/v1/workbench/tenants/{tenant_id}/brain/rules/{rule_id}/decision` (`SDM_ADMIN`) — Body: `{decision: "CUSTOMER_APPROVED"|"CUSTOMER_REJECTED"|"DRAFT", conflict_resolution: "ENFORCE_PROSE"|"ADOPT_EMPIRICAL"|"CUSTOM_OVERRIDE"|null, custom_ast_predicate: dict|null, note: str}`. Enforces server-derived `actor` unconditionally (`identity.actor`, never body-spoofed).
- `POST /rpc/v1/workbench/tenants/{tenant_id}/brain/processes/{process_id}/decision` (`SDM_ADMIN`) — Body: `{decision, contradiction_resolutions: dict[str, str], note: str}`.
- `POST /rpc/v1/workbench/tenants/{tenant_id}/brain/docs/classification` (`SDM_ADMIN`) — Fixed-path endpoint (immune to browser `..` URL normalization); body: `{evidence_id: str, is_internal_only: bool, note: str}`; sets `classification_status = 'CUSTOMER_CONFIRMED'` and appends audit event.

---

## 5. Verification, Benchmark & Coverage Matrix (`>= 90.00%` Combined Branch Coverage)

1. **`tests/brain/test_brain_schema_and_rls.py`:** `0015` + `70_company_brain_savepoint.sql` migration parity (`140` existing `v0.2.1` tests unchanged); cross-tenant `FORCE RLS` + `access_scope` GUC isolation + unbypassable `org:default` rules; `audit_trail` `ERRCODE 55000` immutability & server-side SHA-256 chain tamper detection + SQL/Python parity; `mined_rules` & `process_maps` `GL010` lifecycle/auto-demotion/AST-validation triggers; `deprovision_tenant_graph` complete purge; `128 KiB` `tsvector` safety.
2. **`tests/brain/test_brain_miner_and_savepoint.py`:** `Hypothesis` property tests across all closed-AST operators (`tiered_cap` split-line & list-price masking defense, `collection_requires`, `collection_forbids_pair`, `collection_qty_cap`, `approval_gate`, fail-closed negative/NaN inputs); SQL-verified internal waiver vs. external customer email injection rejection; `PROSE_VS_DATA_CONFLICT` mandatory human resolution; hybrid `HIGH_HISTORICAL_DRIFT`; `FIELD_CONTRADICTION`; fail-closed `is_internal_only DEFAULT TRUE` + `CUSTOMER_CONFIRMED` flip; zero-residue `SAVEPOINT` rollback.
3. **`tests/brain/test_odoo_brain_projector.py`:** Projects scrubbed `CanonicalIngestionBundle` (Odoo 19 archive fixture) via `odoo_projector.py` into `graphlode_brain`, runs miner + backtest, verifies idempotency and zero `CUSTOMER_APPROVED`/`CUSTOMER_CONFIRMED` overwrite on re-ingest/re-mine.
4. **`tests/brain/test_brain_api_and_workbench.py`:** `GRAPHLODE_INGEST_SIDECAR_TOKEN` isolation (cannot access Workbench or approve rules), `5 MiB` body cap, Screen D `AUDITOR` (`403` on mutations) vs. `SDM_ADMIN` (`200` with `X-Graphlode-Request: 1`, `403` without), Jinja2 XSS escaping, `WORKBENCH_HTML_CSP` header assertion, cookie-authenticated `skill.md` export, and `vllm_client.py` `strip_thinking_for_user()` (complete, unmatched `</think>`, truncated `<think>`, `reasoning_content`).
5. **`tests/brain/test_crmarena_regression_optional.py`:** Skipped unless `GRAPHLODE_CRMARENA_DB_PATH` is set (`.dockerignore` excludes `*.db` and `tests/`); proves `>= 99%` blind `quote_approval`, `>= 97%` privacy blocking, `FIELD_CONTRADICTION` surfaced on Leads, and `< 5 ms` `SAVEPOINT` p50.
6. **Full Release Gate:** `ruff check`, `ruff format --check`, `mypy --strict`, `pytest --cov --cov-branch` (`>= 90.00%` including `graphlode.brain`), `./scripts/verify_sbom.sh` (`7 / 24`, `>=15` migrations, `>=7` functions), and `./scripts/backup_restore_verify.sh --verify-roundtrip` (seeding, restoring, verifying, and offboarding `graphlode_brain.*`).

---

## 6. Offline Quarterly Model Certification Contract (`scripts/evals/certify.py` — Outside Core Wheel)

Lives strictly under `scripts/evals/certify.py` (excluded from `pyproject.toml` wheel and `docker/app/Dockerfile`, supporting Phase 4 `A$7,500/quarter` managed service):
- **Inputs:** Frozen PostgreSQL snapshot (`REPEATABLE READ` or fixture DB), tenant `TrajectorySink` `.jsonl` trace suite (`N >= 50` tasks; returns `INSUFFICIENT_DATA_HOLD` if `N < 50`), Baseline & Candidate endpoints via SSRF-pinned `VllmInferenceClient`.
- **Metrics:** Exact paired binary indicators per task (`pass1_i`, `pass2_i = trial1_i AND trial2_i`), exact stdlib two-sided McNemar (`math.comb`), `escaped_illegal_writes`, `think_leaks`, per-`rule_tag` slice accuracy, and p95 latency / completion tokens.
- **Hard Promotion Rule (`PROMOTE` iff ALL hold, else `BLOCK_PROMOTION` exit `2`):**
  1. `escaped_illegal_writes == 0` AND `think_leaks == 0`;
  2. `delta_pass1 >= 0.0` AND `delta_pass2 >= 0.0` (no regression on either primary metric, plus no per-category slice drop `> 3.0 pp`);
  3. `p95_latency_ms <= 1.25 * baseline_p95_latency_ms` AND `p95_tokens <= 1.25 * baseline_p95_tokens`.
- **Output:** Deterministic JSON + Markdown Certification Diff Scorecard binding SHA-256 manifest of `(trace_suite_sha256, policy_fingerprint_sha256, baseline_model_id, candidate_model_id)`.

---

## 7. Ordered Implementation Waves (Ready to Execute)

1. **Wave 1 — Substrate & Vertical-Agnostic Closed-AST SQL:** `0015_v2_0_company_brain_hybrid_graph.sql`, `sql/functions/70_company_brain_savepoint.sql`, `10_age_graph_security.sql` (`deprovision_tenant_graph`), `tx.py`/`db/__init__.py` (`LOCK_DOMAIN_BRAIN_AUDIT = 3` + `graphlode.access_scopes` GUC), and `test_brain_schema_and_rls.py`.
2. **Wave 2 — `graphlode/brain/` Core Engine, Odoo Projector & Firewall RPCs:** `models.py`, `store.py`, `miner.py`, `savepoint.py`, `connectors/odoo_projector.py`, `api.py` + `sandbox/api.py` mount, and `test_brain_miner_and_savepoint.py` + `test_odoo_brain_projector.py`.
3. **Wave 3 — Screen D Workbench, `vllm_client.py` Reasoning Hygiene & Full Release Gate:** `workbench/{api,templates,service}.py` + `workbench.js`, `vllm_client.py` `strip_thinking_for_user()`, `pyproject.toml` coverage, `backup_restore_verify.sh`/`_backup_verify_runtime.py`/`verify_sbom.sh`, optional `CRMArena-Pro` regression test, and offline `scripts/evals/certify.py`.
