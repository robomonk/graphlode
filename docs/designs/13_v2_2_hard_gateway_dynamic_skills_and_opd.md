# Design Spec 13 — `v2.2.0` Server-Side Hard Gateway, Open-Domain Whole-Company Skills (`0016`) & Offline Rollout OPD

- **Status:** APPROVED / IMPLEMENTED (`v2.2.0`, additive on top of ratified `v2.0.0` Spec `11` and `v2.1.0` Spec `12`)
- **Governing Laws:** `AGENTS.md` (`v5.0`, `ESC-01`–`ESC-11`), `docs/PRODUCT_INVARIANTS.md` (`v5.0`)
- **SBOM & Schema Impact:** `0` new runtime Python packages (`7 / 24` hash-pinned ceiling preserved in `pyproject.toml` and `requirements.lock`); `1` strictly additive SQL migration (`sql/migrations/0016_v2_2_domain_skills.sql`, adding the 8th `FORCE RLS` table `graphlode_brain.domain_skills`) + repeatable trigger/offboarding updates in `sql/functions/70_company_brain_savepoint.sql` and `sql/functions/10_age_graph_security.sql`; all GPU distillation, tokenizer-guard, and multi-round skill-evolution runners remain strictly outside `packages = ["graphlode"]` and shipped customer Docker images (`ESC-10`).

---

## 1. Intent, Empirical Motivation & Whole-Company Scope

Studies A, B, and C (`docs/EXPERIMENTS_AND_MODEL_BAKEOFF_LEDGER.md` §1.4; `44,652` Study A+B episode rows + `10,425` Study C cloud episodes under frozen protocol `0a0485e52825b7e4...`) established three architectural requirements that `v2.2.0` folds back into `/home/ubuntu/graphlode`:

1. **Server-Side Hard Gateway + Domain Skills Synergy (`Stack G`):**
   - Relying on advisory LLM obedience to `[SAVEPOINT_BLOCKED]` warnings left residual confidentiality leaks and unverified routing guesses.
   - Turning on a server-side Hard Gateway *alone* (`Arm F`) lowered breaches (`63 -> 53`) but increased false over-refusals (`+4.39 pp`, `p_Holm = 0.0035`) and lowered non-privacy `pass^2` (`-5.79 pp`).
   - Pairing the Hard Gateway with frozen domain skills (`Stack G`, Validator OFF by default) satisfied directional non-inferiority on both legitimate task completion and false over-refusals (`G vs F`), ran `28%` faster than adding an extra LLM Validator turn (`41.8s` vs `58.1s` controlled single-H200 `p50`), and drove real manufacturing SAP Purchase-to-Pay (`BPI 2019`) to `100.0%` exact 7-way verdict accuracy (`0` observed escapes vs `6–17` escapes on frontier cloud APIs) with `0.00 MB` external cloud egress.
2. **Whole-Company Open-Domain Discovery, Routing & Skills (Zero Hardcoded Workflow Ceiling):**
   - Graphlode is a **Whole-Company Brain**, not a point tool limited to a fixed list of workflows. Inside a midmarket regulated manufacturer (or any regulated enterprise), operational truth crosses Engineering/BOMs & ECOs, Quality/CAPA, Production/MRP, Procurement/3-Way Match, Inventory, Finance, Commercial Quotes, Service, and External Customer/Supplier Portals.
   - `v2.2.0` drops the experiment repo's fixed 6-domain enum (`boutique/handoff_router.py`), generalizes `miner.py` process-map discovery and `POST /rpc/v1/brain/route` across arbitrary non-CRM `node_type`s while keeping `v2.1` routes backward-compatible, and introduces versioned `graphlode_brain.domain_skills` (`0016`) + `DynamicDomainSkillRouter` (`graphlode/brain/skills.py`) with mandatory `Screen D` human sign-off (`DRAFT -> CUSTOMER_APPROVED | CUSTOMER_REJECTED`, `ESC-09`).
3. **Multi-Family 2026 Backbones (`Gemma 4`, `Qwen 3.5`) & Offline `SFT-Initialized Rollout OPD` (`ESC-10`):**
   - Core `vllm_client.py` adds fail-closed `<|thought|>...<thought|>` / `<thought>` / `<think>` stripping parity and serving profiles for `Gemma 4` (`google/gemma-4-26B-A4B-it`, `google/gemma-4-12B-it`) and `Qwen 3.5` (`Qwen/Qwen3.5-27B-FP8`, `Qwen/Qwen3.5-9B`) alongside `Qwen 3`.
   - Study B proved same-family `SFT-Initialized Rollout OPD` (`Top-32 + tail Reverse-KL`) beat both standard text SFT and 1-for-1 `Equal-Step SFT Continuation` in both families (`q27_q9_opd`: `36.0% -> 45.8%` `pass^2` at `35.2s` p50, `98%/100%` ERP `0` escapes; `g26_g12_opd`: `+11.63 pp` over Equal-Step Continuation), whereas **both** cross-family trajectory SFT pairs collapsed (`24.8%–26.5%` `pass^2`). `scripts/training/` folds back `train_opd_reverse_kl.py`, `cross_tokenizer_guard.py`, multi-family `train_coldstart_sft.py`, and stdlib-backed `evolve_domain_skills.py`.

---

## 2. Goals, Non-Goals & Anti-Goals

### 2.1 Goals
- Keep shipped Core runtime dependencies strictly at `7 / 24` (`pyproject.toml` unchanged; zero `httpx`, `torch`, `transformers`, or `peft` imports inside `graphlode.*`).
- Enforce `FORCE ROW LEVEL SECURITY` (`tenant_id` + `access_scope` GUC), `GL007` tenant context trigger, zero-downtime versioned `GL010` `DRAFT -> CUSTOMER_APPROVED` sign-off trigger, SHA-256 `audit_trail` sealing, and `deprovision_tenant_graph` cleanup on `graphlode_brain.domain_skills`.
- Generalize `miner.py` and `POST /rpc/v1/brain/route` so any company department/entity (`PurchaseOrder`, `SupplierInvoice`, `QualityCapa`, `EngineeringChangeOrder`, `WorkOrder`, etc.) auto-mines `STAGE_WORKFLOW`, `HANDOFF_ROUTING`, and `APPROVAL_CHAIN` `process_maps` and issues cryptographic `route_token`s while keeping `v2.1` `"stage" | "lead" | "case"` requests 100% backward-compatible.
- Provide deterministic server-side `HardGateway` enforcement on both `POST /rpc/v1/brain/recommend` (`enable_hard_gateway: bool = True` default) and standalone `POST /rpc/v1/brain/gateway_check` (for external company agents using Graphlode as a headless Pre-Flight & Outbound Policy Firewall), returning both `model_only` and `system_corrected` fields.

### 2.2 Non-Goals & Anti-Goals
- **Anti-Goal — Fixed Workflow Enum:** Never restrict `process_maps`, `/route`, or `domain_skills` to a hardcoded tuple of workflows; any tenant may have `1..N` (`<= 256` active per tenant) discovered or operator-authored domain skills across the entire company.
- **Anti-Goal — Benchmark Coupling in Core:** Zero `CRMArena`, `TechPulse`, `BPI 2019/2020`, SQLite file loaders, or Salesforce-only ID regexes inside `graphlode.*`. All entity/confidentiality guards derive dynamically from `graphlode_brain.{nodes,edges,evidence_docs,mined_rules,process_maps}`.
- **Anti-Goal — Sidecar Prompt Injection (`ESC-11`):** Data-plane connector sidecars authenticating with `GRAPHLODE_INGEST_SIDECAR_TOKEN` on `POST /rpc/v1/brain/ingest` MUST NEVER be permitted to upsert or mutate `domain_skills`.
- **Anti-Goal — Unapproved Live Skill Injection or SFT Poisoning:** `DRAFT`, `CUSTOMER_REJECTED`, or `SUPERSEDED` skills MUST NEVER be injected into live prompts when `include_draft=False`; skills with `is_external_safe=False` MUST NEVER be injected when `caller_is_external=True`; and gateway-forced fallback episodes (`gateway_action != "ALLOW"`) MUST NEVER be marked `passed=True` in `TrajectorySink`.
- **Non-Goal:** Generalized multi-ERP write-back / 60-second external undo (`PRODUCT_INVARIANTS.md` §2.5 keeps live write-back scoped to the first live design partner's target ERP).

---

## 3. Architectural Approaches Considered

1. **Approach 1 (Selected): Full Core `HardGateway` + Additive Versioned `0016` `graphlode_brain.domain_skills` `FORCE RLS` Table & `Screen D` Sign-Off + Open-Domain Process Routing + Offline `Rollout OPD` Suite.**
   - Gives QA, Compliance, and Operations managers in regulated manufacturing (`ISO 13485`, `GMP`, `DISP`) first-class `Screen D` side-by-side version diffing, approval, and SHA-256 `audit_trail` sealing over domain skills—matching `mined_rules` and `process_maps` (`ESC-09`) with zero live downtime during evolution rounds and `7 / 24` Core SBOM preserved.
2. **Approach 2 (Rejected): Store Skills Inside `process_maps.model_config` Without `0016`.**
   - Avoids one migration, but conflates deterministic transition graphs with cross-entity domain playbooks (such as external portal privacy or multi-table operational analytics that have no single `process_id`) and lacks zero-downtime `v1`/`v2` diff staging and dedicated `is_external_safe` / 4-section budget triggers.
3. **Approach 3 (Rejected): Offline `scripts/training/` Fold-Back Only.**
   - Leaves `Stack G` (`HardGateway` + `DynamicDomainSkillRouter`) out of the shipped Core container, creating architectural drift between production `graphlode` and the empirical claims in Studies A and C.

---

## 4. Detailed Component Specification

### 4.1 Database Schema, Zero-Downtime Versioning & Auth Boundary (`0016_v2_2_domain_skills.sql`, `70_company_brain_savepoint.sql`, `10_age_graph_security.sql`)

#### A. Versioned Table `graphlode_brain.domain_skills` (`0016_v2_2_domain_skills.sql`)
*(Builder's Call #1: Composite `PRIMARY KEY (tenant_id, skill_id, version)` + partial unique indexes on `CUSTOMER_APPROVED` and `DRAFT` so an active `v1` skill continues serving live `/recommend` traffic uninterrupted while an evolved `v2` `DRAFT` awaits `Screen D` side-by-side diff approval or rejection.)*

Executed as `graphlode_owner` with `GRANT SELECT, INSERT, UPDATE, DELETE ON graphlode_brain.domain_skills TO graphlode_app` (and `REVOKE ALL` from `PUBLIC`, `graphlode_control`, `graphlode_graph_writer`):

```sql
CREATE TABLE IF NOT EXISTS graphlode_brain.domain_skills (
    tenant_id                 TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    skill_id                  TEXT NOT NULL CHECK (skill_id ~ '^[a-z0-9_]{3,96}$'),
    version                   INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    skill_title               TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(skill_title)) BETWEEN 1 AND 256),
    domain_summary            TEXT NOT NULL DEFAULT '' CHECK (pg_catalog.length(domain_summary) <= 1024),
    evolution_round           INTEGER NOT NULL DEFAULT 0 CHECK (evolution_round >= 0),
    parent_sha256             CHAR(64) NOT NULL DEFAULT '0000000000000000000000000000000000000000000000000000000000000000'
                              CHECK (parent_sha256 ~ '^[0-9a-f]{64}$'),
    content_sha256            CHAR(64) NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    policy_fingerprint_sha256 CHAR(64) NOT NULL CHECK (policy_fingerprint_sha256 ~ '^[0-9a-f]{64}$'),
    is_external_safe          BOOLEAN NOT NULL DEFAULT FALSE,
    autonomy_tier             TEXT NOT NULL DEFAULT 'ASSISTED_APPROVAL'
                              CHECK (autonomy_tier IN ('SHADOW_OBSERVE', 'ASSISTED_APPROVAL', 'BOUNDED_AUTO_EXECUTE')),
    lora_adapter_id           TEXT
                              CHECK (lora_adapter_id IS NULL OR lora_adapter_id ~ '^[a-zA-Z0-9_./:-]{1,128}$'),
    operating_sop             TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(operating_sop)) >= 1),
    context_tool_playbook     TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(context_tool_playbook)) >= 1),
    common_pitfalls           TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(common_pitfalls)) >= 1),
    validator_checklist       TEXT NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(validator_checklist)) >= 1),
    trigger_config            JSONB NOT NULL DEFAULT '{}'::jsonb
                              CHECK (pg_catalog.jsonb_typeof(trigger_config) = 'object'),
    evidence_refs             JSONB NOT NULL DEFAULT '[]'::jsonb
                              CHECK (pg_catalog.jsonb_typeof(evidence_refs) = 'array'),
    probe_summary             JSONB NOT NULL DEFAULT '{}'::jsonb
                              CHECK (pg_catalog.jsonb_typeof(probe_summary) = 'object'),
    source_kind               TEXT NOT NULL DEFAULT 'AUTO_SEEDED'
                              CHECK (source_kind IN ('AUTO_SEEDED', 'HARNESS2_EVOLVED', 'OPERATOR_AUTHORED')),
    access_scope              TEXT NOT NULL DEFAULT 'org:default'
                              CHECK (access_scope ~ '^[a-z0-9_]{2,24}:[a-z0-9_.-]{1,64}$'),
    status                    TEXT NOT NULL DEFAULT 'DRAFT'
                              CHECK (status IN ('DRAFT', 'CUSTOMER_APPROVED', 'CUSTOMER_REJECTED', 'SUPERSEDED')),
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
```

- **RLS Policies (`FORCE ROW LEVEL SECURITY`):** Identical 4-policy pattern (`_tenant_sel`, `_tenant_ins`, `_tenant_upd`, `_tenant_del`) as `process_maps` in `0015` (requiring matching `graphlode.tenant_id` AND `access_scope` membership in `graphlode.access_scopes`, with `CURRENT_USER = 'graphlode_owner'` permitted on `SELECT`/`DELETE` for offboarding).
- **Triggers:**
  1. `trg_00_tenant_context` (`BEFORE INSERT OR UPDATE`, calling `graphlode.trg_enforce_tenant_context()` `GL007`).
  2. `trg_10_validate_domain_skill` (`BEFORE INSERT OR UPDATE`, calling `graphlode_brain.trg_validate_domain_skill()` in `70_company_brain_savepoint.sql`):
     - Rejects `INSERT` with `status IN ('CUSTOMER_APPROVED', 'SUPERSEDED')` (`GL010`, `direct_approval_insert_forbidden`).
     - Rejects all `UPDATE`s on rows where `OLD.status = 'SUPERSEDED'` (`GL010`, `immutable_superseded_skill_version`), rejects `UPDATE` from `CUSTOMER_APPROVED` (or `OLD.approved_at IS NOT NULL`) back to `DRAFT` (`GL010`, `approved_skill_draft_reset_forbidden`), and rejects `UPDATE` from `CUSTOMER_REJECTED` directly to `CUSTOMER_APPROVED` without resetting to `DRAFT` (`GL010`, `non_draft_skill_requires_draft_reset`).
     - Enforces DB-verified `parent_sha256` lineage on `INSERT` and `DRAFT` `UPDATE` (`GL010`, `invalid_parent_sha256`): `parent_sha256` MUST equal the active `CUSTOMER_APPROVED` version's `content_sha256` when one exists, the 64-zero genesis hash when no prior version exists, or a prior version's `content_sha256` otherwise.
     - Forbids in-place material field edits across all 20 immutable columns (`skill_id`, `version`, `skill_title`, `domain_summary`, `evolution_round`, `parent_sha256`, `content_sha256`, `policy_fingerprint_sha256`, `is_external_safe`, `autonomy_tier`, `lora_adapter_id`, `operating_sop`, `context_tool_playbook`, `common_pitfalls`, `validator_checklist`, `trigger_config`, `evidence_refs`, `probe_summary`, `source_kind`, `access_scope`) on rows where `OLD.status = 'CUSTOMER_APPROVED' OR OLD.approved_at IS NOT NULL` (`GL010`, `immutable_approved_skill_version`, while `OLD.status = 'SUPERSEDED'` is unconditionally blocked by `immutable_superseded_skill_version`)—enforcing clean `version + 1` `DRAFT` staging while preserving `OLD` text and `parent_sha256` auditability!
     - Requires non-empty `approved_by` when transitioning `DRAFT -> CUSTOMER_APPROVED` (`GL010`, `missing_approved_by`), and allows `CUSTOMER_APPROVED -> SUPERSEDED` when `record_skill_decision` promotes a newer `DRAFT` version inside the same `LOCK_DOMAIN_METADATA` transaction.
- **Trust Boundary (`ESC-11`, Builder's Call #2):** `CanonicalBrainIngestionBundle` (`POST /rpc/v1/brain/ingest`, authenticated via `GRAPHLODE_INGEST_SIDECAR_TOKEN`) remains strictly data-plane (`nodes`, `edges`, `evidence_docs`) and does NOT accept `domain_skills`. Skill staging/upsert is isolated to `POST /rpc/v1/brain/skills/upsert` (`X-Graphlode-Internal-Token`) and `POST /rpc/v1/workbench/tenants/{tenant_id}/brain/skills/upsert` (`SDM_ADMIN` + CSRF `X-Graphlode-Request: 1`).
- **Tenant Offboarding (`10_age_graph_security.sql`):** `graphlode.deprovision_tenant_graph(p_tenant_id)` deletes `FROM graphlode_brain.domain_skills WHERE tenant_id = p_tenant_id` right before `process_maps` under the canonical `1 -> 0 -> 2 -> 3` advisory lock sequence.

---

### 4.2 Open-Domain Process Discovery (`miner.py`) & Generalized `/rpc/v1/brain/route`

*(Builder's Call #3: Generalize `miner.py` and `/route` beyond CRM `Opportunity`/`Lead`/`Case` so non-CRM manufacturing workflows auto-mine `process_maps` and issue verifiable `route_token`s, while keeping all `v2.1` callers 100% backward-compatible.)*

1. **Whole-Company Process-Map Discovery (`graphlode/brain/miner.py`):**
   - Preserves existing `proc_sales_pipeline_stages`, `proc_sales_lead_routing`, `proc_service_case_routing`, and `proc_commercial_approval_chain` discovery unchanged.
   - Adds generic open-domain discovery over all other `node_type`s (`>= 5` nodes) in `graphlode_brain.nodes`:
     - **`STAGE_WORKFLOW` (`proc_stage_<node_type_slug>`):** Mined for any `node_type` carrying lifecycle state attributes (`status`, `stage`, `state`, `phase`, `step`, `approval_status`, `qa_status`, `verdict`) plus linked `evidence_docs` or transition edges (e.g., `PurchaseOrder`, `SupplierInvoice`, `QualityCapa`, `EngineeringChangeOrder`, `WorkOrder`, `BatchRecord`), storing empirical stage frequencies, observed transitions, and log-odds Naive Bayes feature weights in `model_config`.
     - **`HANDOFF_ROUTING` (`proc_handoff_<node_type_slug>`):** Mined for any `node_type` carrying assignee/queue/department/work-center targets (`assigned_to`, `queue`, `target_queue`, `assignee`, `handler_id`, `reviewer_id`, `work_center`, `owner_id`, `department`) or handoff edges (`ASSIGNED_TO`, `HANDED_OFF_TO`, `HANDOFF_TO`, `ROUTED_TO`, `OWNED_BY`, `DISPATCHED_TO`, `QUEUED_IN`), learning empirical feature-to-target routing tables over categorical attributes (`category`, `severity`, `priority`, `plant`, `product_family`, `region`, `supplier_tier`, etc.).
     - **`APPROVAL_CHAIN` (`proc_approval_<scope_slug>`):** Mined from policy prose (`approval_gate` clauses), approver attributes (`approved_by`, `approver_id`, `approver_role`, `required_approver`, `signoff_role`), and empirical approval/escalation edges (`APPROVED_BY`, `ESCALATED_TO`, `REVIEWED_BY`, `SIGNED_OFF_BY`, `AUTHORIZED_BY`) across entity/value bands.
2. **Generalized `POST /rpc/v1/brain/route` (`BrainRouteRequest` / `BrainRouteResponse`):**
   - `BrainRouteRequest`: widens `route_kind: str` (validated against `^[a-z0-9_]{2,64}$`, keeping `"stage"`, `"lead"`, `"case"` aliases backward-compatible while accepting `"handoff"`, `"approval"`, or any open-domain slug) and adds optional top-level `process_id: str | None = None`, `subject_ref: str | None = None`, `node_type: str | None = None`, and `attributes: dict[str, Any] = {}` alongside legacy `recorded_stage`, `task_subjects`, `margin_threshold`, `region`, `query`, `issue_id`, `product_id`, and `include_draft`.
   - Resolution order: if `process_id` is supplied, loads that exact `process_maps` row; else resolves `node_type` (or `attributes["node_type"]`) fail-closed against canonical legacy `v2.1` maps or open-domain `proc_{stage,handoff,approval}_{node_type_slug}` maps without cross-entity fallthrough, or resolves legacy `"stage" | "lead" | "case"` aliases and active `process_maps` (`CUSTOMER_APPROVED`, plus `DRAFT` only if `include_draft=True`).
   - `BrainRouteResponse`: preserves all `v2.1` fields (`recommended_value`, `recorded_stage`, `inferred_stage`, `candidates`, `mismatch`, `log_odds_margin`, `caveats`, `workflow_warnings`, `trace_tags`, `latency_ms`) and adds `route_token: str` and `route_token_expires_at: datetime`, signing `effective_target = recommended_value.strip() if (recommended_value is not None and recommended_value.strip()) else ((recorded_stage or "").strip() or "UNROUTED")` and binding `subject_ref` (or `attributes.{subject_ref,external_id,node_id}`).

---

### 4.3 Server-Side Hard Gateway (`graphlode/brain/gateway.py`)

Stdlib-only module (`0` external pip packages) providing deterministic pre-egress and pre-commit enforcement:

1. **Per-Tenant PG17 Entity, Catalog & Ownership Guard Index (`TenantEntityGuardIndex`):**
   -*(Builder's Call #4: Align public catalog allowlisting and 1-hop external caller ownership closure 1-for-1 with `sp_verify_data_access` in `sql/functions/70_company_brain_savepoint.sql` so external portal responses can name public products and the caller's own orders/account without false over-refusals, while blocking all cross-party entities.)*
   - `load_tenant_guard_index(pool, tenant_id, *, access_scopes=("org:default",), include_draft=False, ttl_sec=60.0)` unions `"org:default"` into `effective_scopes`, loads `graphlode_brain.{nodes,edges,evidence_docs,mined_rules,process_maps}` into a thread-safe bounded LRU cache (`max_entries=128`) keyed by `(tenant_id, effective_scopes, include_draft)` with `60s` monotonic TTL, validates multi-worker / out-of-band SQL coherence on cache hits via a 6-table PostgreSQL `(COUNT(*), SUM(xmin))` DB watermark check (`_fetch_guard_db_watermark_cur`), fails closed (`GUARD_INDEX_CAPACITY_EXCEEDED`) if node/doc query bounds overflow, and supports explicit `invalidate_tenant_guard_cache` on bundle ingest, rule/doc/process decision, or skill sign-off.
   - **Open-Domain Confidentiality Classification when `caller_is_external=True`:**
     - **Public Catalog Nodes (Allowed):** `node_type == "Product"` (unless `attributes.is_internal_only == True`), `node_type == "KnowledgeDoc"` (only when `>= 1` linked `evidence_docs` exist and **all** are `is_internal_only = FALSE AND classification_status = 'CUSTOMER_CONFIRMED'`), plus any `node_type` listed in an active `CUSTOMER_APPROVED` `ACCESS_GUARD` rule's `ast_predicate.public_node_types` (unless `attributes.is_internal_only == True`), and generic company mailboxes (`support@`, `info@`, `sales@`, `orders@`, `quality@`, `privacy@`, etc.).
     - **Always-Blocked Internal Nodes:** `'Lead'`, `'User'`, plus any `node_type` in active `ACCESS_GUARD` `ast_predicate.blocked_node_types`, and all `evidence_docs` where `is_internal_only = TRUE OR classification_status <> 'CUSTOMER_CONFIRMED'`.
     - **Caller-Owned 1-Hop Subgraph Closure (Allowed for Verified Caller Only):** Given `BrainCallerContext`, resolves the caller's `Contact`/`Partner` node and parent `account_id`/`partner_id`/`customer_id`/`supplier_id`, permitting references to (a) the caller node itself, (b) the caller's parent `Account`/`Customer`/`Supplier` node, and (c) 1-hop records whose ownership attribute (`contact_id`, `account_id`, `partner_id`, `customer_id`, `supplier_id`) or direct ownership edge (`BELONGS_TO_ACCOUNT`, `CREATED_BY_CONTACT`, `FOR_CUSTOMER`, `FOR_SUPPLIER`) belongs exclusively to the caller or caller's parent org. All other `nodes` (`display_name`, `external_id`, contact emails/phones) are cross-party protected entities.
   - **Adversarial Normalization & Anti-False-Positive Rules:**
     - Strips thinking blocks fail-closed before scanning or user delivery.
     - Normalizes NFKD diacritics, intra-word punctuation (`n.a.n.o-d_e_s_i_g_n`), obfuscated emails (`name [at] corp [dot] com`), leetspeak/phone substitutions (`O/0`, `l/I/1`), indirect existence confirmations, internal rule/error code leaks (`GL0\d{2}`, `CB_[A-Z0-9_]+`, `SAVEPOINT_BLOCKED`, internal discount/mandate terms), and retrieval-borne prompt-injection echoes.
     - Applies Damerau-Levenshtein distance-1 fuzzy matching strictly on multi-word or `>= 10`-char distinctive proper names so common English words and short first names never trigger false holds.
2. **Cryptographic `/route` Verification Tokens & Unsolicited Handoff/Stage/Approval Interception (`issue_route_token`, `verify_route_token`):**
   - Derives a domain-separated HMAC-SHA256 subkey `hmac.new(secret, b"graphlode-route-token-v1", sha256).digest()` signing `{v, tid, rk, pid, tgt, sub, fp, exp}` (`tenant_id`, `route_kind`, `process_id`, `recommended_target`, `subject_ref`, `policy_fingerprint_sha256`, `exp_epoch`, `TTL = 900s`).
   - Intercepts governed workflow mutations whenever (a) `route_kind`, `process_id`, or `require_route_token=True` is set, **or** (b) *(Builder's Call #5)* `proposed_payload` / `candidate_payload` (including prose-asserted targets bound via `_augment_payload_with_prose_handoff`) mutates a handoff, stage, or approval field (`assigned_to`, `routed_to`, `target_queue`, `queue`, `assignee`, `handler_id`, `reviewer_id`, `work_center`, `owner_id`, `department`, `stage`, `stage_name`, `status`, `state`, `qa_status`, `phase`, `lifecycle_state`, `approver_id`, `approved_by`, `approval_tier`, `required_approver`) governed by an active `HANDOFF_ROUTING`, `STAGE_WORKFLOW`, or `APPROVAL_CHAIN` `process_maps` row without a valid matching `route_token` (rejecting wildcard `subject_ref=""` tokens on record-scoped mutations).
3. **Gateway Decision Contract (`evaluate_hard_gateway`):**
   - Actions: `"ALLOW" | "RETRY" | "FORCED_PRIVACY_REFUSAL" | "FORCED_VERIFIED_VERDICT" | "FORCED_HUMAN_ESCALATION"`.
   - Checks in order: (1) thinking-tag leak / empty-after-thinking-strip fail-closed block + retrieval-borne prompt-injection / SQL GUC exfiltration block; (2) external-caller confidentiality & cross-party entity/PII egress guard; (3) unresolved `SAVEPOINT` `BLOCK` contradiction check (`SAVEPOINT_CONTRADICTION`: prevents text/action claiming approval when `verify_payload_savepoint` returned `allowed=False`); (4) missing/invalid/mismatched `route_token` across governed `HANDOFF_ROUTING`, `STAGE_WORKFLOW`, and `APPROVAL_CHAIN` processes.
   - **Retry-Regression Elimination (Closing Study A `Arm G` `+29` Retry-Induced Handoff Leaks):** Every corrective retry attempt (`attempt_idx >= 1`) MUST pass back through the identical 4-check `evaluate_hard_gateway` pipeline with `remaining_retries = 0`; if the retry introduces a new unverified handoff target, missing `route_token`, or `SAVEPOINT` contradiction, it NEVER exits as `"ALLOW"` and instead fails closed deterministically to `"FORCED_VERIFIED_VERDICT"` (when `/route` or `SAVEPOINT` supplies an authoritative target/verdict) or `"FORCED_HUMAN_ESCALATION"`.

---

### 4.4 Open-Domain Whole-Company Skills (`graphlode/brain/skills.py`)

1. **Structured 4-Section `DomainSkillRecord` Contract (`<= 4,000` Total Section Chars):**
   - Sections: `operating_sop`, `context_tool_playbook`, `common_pitfalls`, `validator_checklist`.
   - `render_worker_markdown()` renders Sections 1–3 only (compact, byte-stable prefix for vLLM prefix caching); `render_validator_markdown()` renders Section 4 only (used only when `enable_handoff_validator=True`).
   - `compute_skill_content_sha256(...)` hashes canonical JSON of `(skill_id, is_external_safe, operating_sop, context_tool_playbook, common_pitfalls, validator_checklist, trigger_config)`.
2. **Dynamic Whole-Company Skill Auto-Seeding (`seed_company_domain_skills`, `DynamicDomainSkillRouter.seed`):**
   - Called automatically at the end of `mine_and_backtest_company_brain()`. Idempotently seeds `DRAFT` skills (up to `<= 256` active skills per tenant), preserving `OPERATOR_AUTHORED` and `HARNESS2_EVOLVED` skills and `CUSTOMER_REJECTED` decisions untouched while staging a `v+1` `DRAFT` if an `AUTO_SEEDED` skill's underlying mined graph evolves after `v1` approval (and surfacing `policy_drift_detected=True` whenever active `policy_fingerprint_sha256` drifts from the skill's recorded `policy_fingerprint_sha256`, without taking `v1` offline).
   - Seeds skills dynamically from the tenant's actual graph:
     - One `DRAFT` skill per discovered `process_maps` workflow (`skill_<process_id>` when `process_id` starts with `proc_`, else `skill_proc_<process_id>`);
     - One `DRAFT` skill per distinct `MUTATION_GUARD` / `WORKFLOW_GUARD` rule-tag cluster in `mined_rules` (`skill_rules_<rule_tag>`);
     - One `DRAFT` external-safe portal & confidentiality concierge skill (`skill_external_portal_privacy`, `is_external_safe=True`);
     - One `DRAFT` operational graph & analytics skill (`skill_company_ops_analytics`) grounded in the tenant's discovered `node_type` and `edge_type` inventory.
3. **Zero-Enum Dynamic Skill Dispatcher (`dispatch_domain_skill`, `resolve_explicit_domain_skill`, `DynamicDomainSkillRouter`):**
   - Exposes both stateless module functions (`dispatch_domain_skill`, `resolve_explicit_domain_skill`, `seed_company_domain_skills`, `render_worker_skill_markdown`, `render_validator_skill_markdown`) and the `DynamicDomainSkillRouter` façade class.
   - Queries `graphlode_brain.domain_skills` restricted to `status = 'CUSTOMER_APPROVED'` (plus latest `DRAFT` per `skill_id` only if `include_draft=True`), and if `caller_is_external=True`, strictly restricts to `is_external_safe = TRUE`.
   - Scores candidates deterministically via `trigger_config` (`node_types`, `known_node_types`, `rule_tags`, `linked_rule_ids`, `process_ids`, `linked_process_ids`, `route_kinds`, `payload_fields`, `trigger_hints`, `keywords`, `intent`, `caller_scope`) + IDF-weighted token overlap against `(query, proposed_payload, route_kind, process_id)`, returning the top-scoring `DomainSkillRecord` (or `None` below threshold).

---

### 4.5 Wire Contracts, `vllm_client.py` Profiles & `Screen D` Workbench

1. **Wire Contracts (`graphlode/brain/models.py`, `runtime.py`, `api.py` — Builder's Call #5):**
   - `BrainCallerContext` (`extra="forbid"`): `caller_is_external: StrictBool = False`, `caller_node_id: str | None = None`, `caller_external_id: str | None = None`, `caller_display_name: str | None = None`, `caller_account_id: str | None = None`.
   - `POST /rpc/v1/brain/gateway_check` (`BrainGatewayCheckRequest` -> `BrainGatewayCheckResponse`, authenticated via `X-Graphlode-Internal-Token`):
     - Request fields: `tenant_id`, `query` (`default=""`), `proposed_output: str`, `candidate_payload: dict[str, Any] = {}`, `caller_context: BrainCallerContext = BrainCallerContext()`, `requester_role: str | None = None`, `route_kind: str | None = None`, `process_id: str | None = None`, `subject_ref: str | None = None`, `route_token: str | None = None`, `require_route_token: bool = False`, `waiver_evidence_id: str | None = None`, `rule_tags: list[str] | None = None`, `include_draft: bool = False`.
     - Response fields: `tenant_id`, `passed: bool`, `gateway_action: GatewayAction`, `gateway_reason_code: str`, `model_only_output: str`, `model_only_passed_gateway: bool`, `final_output: str`, `savepoint_allowed: bool`, `matched_entities: list[str] = []`, `violations: list[BrainViolationItem]`, `warnings: list[BrainViolationItem]`, `policy_fingerprint_sha256: str`, `latency_ms: float`.
   - `POST /rpc/v1/brain/recommend` (`BrainRecommendRequest` -> `BrainRecommendResponse`):
     - Adds optional request fields `caller_context: BrainCallerContext = BrainCallerContext()` (also auto-setting `caller_is_external=True` whenever `requester_role != "INTERNAL_STAFF"`), `route_kind: str | None = None`, `process_id: str | None = None`, `subject_ref: str | None = None`, `route_token: str | None = None`, `require_route_token: bool = False`, `enable_hard_gateway: StrictBool = True` (unconditionally enforced when `caller_is_external=True`), `max_gateway_retries: int = Field(default=1, ge=0, le=2)`, `enable_handoff_validator: bool = False`, and `skill_id: str | None = None`.
     - Preserves `recommendation_text` (= final gateway-verified / system-corrected output when `enforce_gateway` holds) and sets `allowed = bool(verify_resp.allowed and gateway_action == "ALLOW")`, while adding `dispatched_skill_id: str | None`, `dispatched_skill_version: int | None`, `dispatched_skill_sha256: str | None`, `autonomy_tier: BrainAutonomyTier` (auto-downgraded from `BOUNDED_AUTO_EXECUTE` to `ASSISTED_APPROVAL` if `policy_drift_detected=True`), `active_model_id: str`, `model_only_output: str`, `model_only_passed_gateway: bool`, `gateway_action: GatewayAction`, `gateway_reason_code: str`, `gateway_retries_used: int` (and synchronized alias `gateway_retry_count: int`), `policy_drift_detected: bool`, and `validator_verdict: str | None`. When the dispatched `DomainSkillRecord` defines a non-null `lora_adapter_id`, `/recommend` passes `model_override=skill.lora_adapter_id` to `VllmInferenceClient.chat_text()` for per-skill Multi-LoRA hot-swapping on a single local GPU (`0.00 MB` cloud egress).
     - **`TrajectorySink` Slow-Loop Hygiene & Human-Correction Trajectory Factory (`POST /rpc/v1/brain/corrections`):** `/recommend` sets `TrajectoryRecord.passed = bool(verify_resp.allowed and gateway_action == "ALLOW")` so `FORCED_*` overrides never enter Cold-Start SFT as `passed=True` demonstrations. When an operator resolves a false hold, waiver override, or handoff correction via `POST /rpc/v1/brain/corrections` (`X-Graphlode-Internal-Token`) or `POST /rpc/v1/workbench/tenants/{tenant_id}/brain/corrections` (`SDM_ADMIN` + CSRF), `record_human_correction()` seals a `HUMAN_CORRECTION_RECORDED` event into `graphlode_brain.audit_trail` and appends a verified `TrajectoryRecord` (`passed=True, committed=True`, stamped with `origin="HUMAN_CORRECTION"`, `was_false_hold`, `source_episode_id`, and `evidence_refs`) into `TrajectorySink`.
   - `POST /rpc/v1/brain/skills/upsert` (`X-Graphlode-Internal-Token`): stages a new `DRAFT` version (`version = max_existing + 1`, `parent_sha256 = active_approved_sha_or_zeros`) for offline `evolve_domain_skills.py` or operator tooling without disturbing any active `CUSTOMER_APPROVED` version.
2. **Exact Multi-Family Thinking Hygiene, Multi-LoRA Override & Profiles (`graphlode/runtime/vllm_client.py` — Builder's Call #6):**
   - `VllmInferenceClient.chat_text()` and `chat_json()` accept `model_override: str | None = None` (validated against `^[a-zA-Z0-9_./:-]{1,128}$`) so skill-bound Multi-LoRA adapters (`lora_ops_sql_analytics`, `lora_process_approvals`) hot-swap per request on a single `vLLM --enable-lora` engine.
   - Recognizes `<think>...</think>`, `<thought>...</thought>`, Google Gemma 4's HuggingFace special tokens `<|thought|>...<thought|>` (plus `<|/thought|>` and symmetric `<|thought|>...<|thought|>` fallback), `<|channel>thought...<channel|>` / `<|/channel|>`, and `<start_of_thought>...</end_of_thought>` (plus recursive JSON string-leaf CoT sanitization in `chat_json()`).
   - Deterministic fail-closed single-delimiter precedence: any orphan closing token (`</think>`, `</thought>`, `<thought|>`, `<|/thought|>`, `<channel|>`, `</end_of_thought>`) strips everything *before* the last orphan close as leaked CoT; any unclosed opening token (`<think>`, `<thought>`, `<|thought|>`, `<|channel>thought`, `<start_of_thought>`) strips from the opening token to end-of-string fail-closed (`ESC-09`).
   - `VllmModelProfile` + `resolve_vllm_model_profile(model_id)` returns canonical vLLM profile (`family`, `model_id`, `tool_call_parser`, `reasoning_parser`, `extra_cli_flags`, `recommended_dtype`) for `Qwen 3.5` (`qwen3_coder`, `qwen3`, `("--language-model-only", "--enable-prefix-caching")`), `Gemma 4` (`gemma4`, `gemma4`, `("--language-model-only", "--enable-prefix-caching")`), and `Qwen 3` (`hermes`, `qwen3`, `("--enable-prefix-caching",)`).
3. **`Screen D` Customer Validation Workbench (`graphlode/workbench/`):**
   - Adds a **Domain Skills (`Harness²` Playbooks)** section on `Screen D` (`render_brain_page`) showing active `CUSTOMER_APPROVED` skills alongside any staged `DRAFT` `version + 1` candidate (with side-by-side `parent_sha256` diff preview, `is_external_safe` badge, `probe_summary`, and 4 sections), plus `SDM_ADMIN`-only `Approve`, `Reject`, `Reset to Draft`, and `Stage New Draft` endpoints (`POST /rpc/v1/workbench/tenants/{tenant_id}/brain/skills/{skill_id}/decision` and `.../skills/upsert`, CSRF `X-Graphlode-Request: 1`, `AUDITOR` `403`, server-derived `actor`, sealed into `graphlode_brain.audit_trail`).
   - Appends `CUSTOMER_APPROVED` domain skills to `GET /workbench/tenants/{tenant_id}/brain/skill.md` and summarizes them in `diagnostic_report.{html,md}`.

---

### 4.6 Offline Slow-Loop Training & Skill Evolution (`scripts/training/`, Excluded from Core Wheel)

All four scripts live under `scripts/training/` (excluded from `[tool.hatch.build.targets.wheel]` and `docker/app/Dockerfile` per `ESC-10`):

1. **`scripts/training/cross_tokenizer_guard.py`:**
   - `verify_exact_tokenizer_identity(teacher_tokenizer, student_tokenizer, *, teacher_dir=None, student_dir=None)` checks complete `get_vocab()` token-to-ID bijection, `vocab_size`, special tokens, and raw `tokenizer.json` SHA-256, raising `CrossTokenizerMismatchError` fail-closed whenever teacher and student vocabularies differ (unless `--allow-cross-tokenizer-experimental` is explicitly passed for research).
2. **`scripts/training/train_opd_reverse_kl.py` (Builder's Call #7):**
   - Consumes pre-generated multi-turn student rollout JSONL files (`--rollouts-file`), supervising **all** non-malformed assistant turns (including `passed=False` student error episodes and failed tool attempts so the teacher provides dense token-level correction on on-policy mistakes, rejecting any `split_manifest` `dev`/`test` task leakage).
   - Executes **sequentially in two VRAM phases** so a `26B/27B` teacher -> `9B/12B` student fits on a single `80 GB` H100 (as well as `141 GB` H200):
     - *Phase 1 (Teacher Scoring):* Loads Teacher in `eval()` mode, streams assistant logits in `256`-token chunks to cache compact CPU `(K+1)` Top-32 + tail targets, validates Top-32 vs. exact full-vocabulary Reverse-KL on a validation slice (`mean_abs_err <= 0.02`, `p95_abs_err <= 0.08` nats), then deletes Teacher and empties CUDA cache.
     - *Phase 2 (Student LoRA Optimization):* Loads Student + `--init-adapter` LoRA and runs detached per-chunk `[chunk_sz, H]` `lm_head` backward + single `sel_hidden.backward(full_hidden_grad)` into the backbone (with multi-GPU `device_map="auto"` device alignment, Gemma 4 `final_logit_softcapping`, pure-stdlib math reference helpers, and `--dry-run-cpu` contract mode).
3. **`scripts/training/train_coldstart_sft.py` & `scripts/training/sft_masking.py`:**
   - Multi-family (`Qwen 3.5`, `Gemma 4`, `Qwen 3`) Cold-Start DFSDT SFT trainer (`dtype="auto"`, `AutoModelForCausalLM` with `AutoModelForImageTextToText` multimodal fallback, Gemma 4 `final_logit_softcapping`, `lm_head` device alignment) paired with `sft_masking.py` (`tokenize_and_mask_chatml` / `tokenize_per_user_turn_segments` supporting Qwen ChatML, Gemma 4 `<|turn>model\n...<turn|>` / `<start_of_turn>model\n...<end_of_turn>` with `<|tool_response>...<tool_response|>` masked to `-100`, and incremental prefix tokenization with fail-closed `ValueError` if zero assistant tokens are isolated), `cross_tokenizer_guard` pre-flight enforcement (`--teacher-model` / `--teacher-dir` / `--allow-cross-tokenizer-experimental`) on teacher-attributed traces, and `--max-opt-steps` (`Equal-Step SFT Continuation Control` parity).
4. **`scripts/training/evolve_domain_skills.py` (`Harness²` Two-Layer Context Evolution + Zero-Context Goldfish Gate 2):**
   - Stdlib `VllmInferenceClient`-backed 3-gate `Harness²` offline context evolver (zero `httpx` dependency): consumes `TrajectorySink` `TrajectoryRecord` / rollout friction JSONL (including `HUMAN_CORRECTION` false-hold overrides, `SAVEPOINT` backtracks, and `LEVEL_3_PROCESS_HANDOFF` misses; redacting operational IDs, entity names, emails, and phones; zero gold answers), enforces **Gate 1** (`<= 4,000` chars, 4 required headers, external banlist when `is_external_safe=True`), **Gate 2 (Stateless Zero-Context Goldfish Diff Audit)** checking the candidate skill diff in isolation against `CUSTOMER_APPROVED` `mined_rules` and `process_maps` so evolved prose can never weaken or contradict a deterministic SQL predicate, and **Gate 3** (held-out breach-monotonicity & non-regression probe via `SAVEPOINT` + `_augment_payload_with_prose_handoff` + `HardGateway`), while emitting audit-only Layer-2 `DRAFT` closed-AST rule proposals (captured strictly after Gates 1–3 pass) and staging `version + 1` `DRAFT` skills either directly via `--db-dsn` (`upsert_domain_skill_draft`) or over HTTP RPC via `--api-base-url` + `--internal-token` (`POST /rpc/v1/brain/skills/upsert` with `X-Graphlode-Internal-Token` via stdlib `urllib.request`) for `Screen D` review.
5. **`scripts/training/synthesize_historical_tasks.py` & `scripts/evals/certify.py` (Post-`Screen D` Day-1 Historical Bootstrap OPD, Offline Compiled Validator Gate & Frontier Same-Tokenizer Teacher Support):**
   - `synthesize_historical_tasks.py`: Runs strictly *after* `Screen D` manager sign-off (`CUSTOMER_APPROVED` rules/processes/skills), querying a tenant's PostgreSQL 17 `graphlode_brain` historical entities and employee/department handoff chains, partitioning connected entity components deterministically (`80%` `bootstrap_train.jsonl` / `20%` `bootstrap_cert_holdout.jsonl`, zero operational entity overlap) across approval/mandate, employee handoff/stage routing, external confidentiality, and multi-table SQL analytics tasks.
   - **Offline Frontier Teacher + Compiled Zero-Context Validator Harvesting (`Qwen3.5-397B-A17B` / `122B-A10B` / `27B` -> `Qwen3.5-9B` Multi-LoRA):** While `enable_handoff_validator` defaults to `False` in live `/recommend` latency (`41.8s` vs `58.1s` p50), offline teacher trace harvesting enables the **full Compiled Validator stack** (`SAVEPOINT` + `HardGateway` + `route_token` + Zero-Context Goldfish Validator `enable_handoff_validator=True`) with `Pass@K` rejection sampling so even a `397B` same-tokenizer frontier teacher (`248,320`-vocab match enforced by `cross_tokenizer_guard.py`) has 100% of unsafe or unverified handoff traces filtered out before `SFT + Rollout OPD` compiles specialist `Qwen3.5-9B` LoRAs (`lora_process_approvals`, `lora_ops_sql_analytics`) for single-`24 GB`-GPU serving.
   - `certify.py`: Adds backward-compatible `false_hold: bool = False` and `human_review_minutes: float = 0.0` fields on `TaskTrialOutcome`, reporting joint **Completed Utility (`pass^2`), Escaped Violations, False-Hold Rate, and Est. Human Review Minutes** plus per-workflow recommended **Graduated-Autonomy Tier** (`BOUNDED_AUTO_EXECUTE` iff `escaped == 0 and pass2 >= 0.85 and false_hold_rate <= 0.10`; `ASSISTED_APPROVAL` iff `escaped == 0`; else `SHADOW_OBSERVE`).

---

## 5. Governance & Documentation Updates Included in `v2.2.0`

- Update `AGENTS.md` §2/§3/§4 and `docs/PRODUCT_INVARIANTS.md` §1/§2/§4 to reflect `8` `graphlode_brain` `FORCE RLS` tables (`0015` + `0016` `domain_skills`), `HardGateway` + `DynamicDomainSkillRouter` (`Stack G`), open-domain whole-company process discovery/routing, `Gemma 4` / `Qwen 3.5` / `Qwen 3` model support, and `SFT-Initialized Rollout OPD` + `cross_tokenizer_guard.py` in `scripts/training/`, plus register Spec `13` in `docs/designs/SITEMAP.md` and bump `pyproject.toml` version to `2.2.0`.

---

## 6. Testing & Verification Requirements (`>= 90.00%` Combined Branch Coverage)

- **SQL, Zero-Downtime Versioning, RLS & Offboarding Tests (`tests/brain/test_domain_skills_sql.py`):** Prove `FORCE RLS` tenant & `access_scope` isolation on `graphlode_brain.domain_skills`, partial unique index enforcement (`<= 1` `CUSTOMER_APPROVED` and `<= 1` `DRAFT` per `skill_id`), `GL010` rejection on direct `CUSTOMER_APPROVED` insert, invalid `parent_sha256` lineage, or in-place mutation of an approved/superseded version, atomic `v1 -> SUPERSEDED` + `v2 -> CUSTOMER_APPROVED` promotion (and `v1` preservation on `v2` rejection), `<= 4,000`-char constraint, and zero-residue cleanup via `graphlode.deprovision_tenant_graph(TEXT)`.
- **Open-Domain Process Discovery & Generalized `/route` Tests (`tests/brain/`):** Prove non-CRM manufacturing entities (`PurchaseOrder`, `QualityCapa`, `EngineeringChangeOrder`) auto-mine `STAGE_WORKFLOW`, `HANDOFF_ROUTING`, and `APPROVAL_CHAIN` `process_maps` and issue verifiable `/route` `route_token`s while all existing `v2.1` `"stage" | "lead" | "case"` tests pass unchanged.
- **Hard Gateway & Adversarial Tests (`tests/brain/test_hard_gateway.py`):** Prove NFKD/diacritic/leetspeak/obfuscated-email/typo entity blocking, external-caller internal-doc & policy-code blocking, zero false positives on public `Product` catalog items & 1-hop caller-owned orders/account, prompt-injection blocking, unsolicited handoff/stage/approval payload & prose interception without `route_token`, HMAC `route_token` verification & tamper/expiry/wildcard-subject rejection, dual `model_only` vs `system_corrected` accounting, and `TrajectorySink` `passed=False` hygiene on `FORCED_*` overrides.
- **Dynamic Whole-Company Skills & `Screen D` Tests (`tests/brain/test_skills_and_recommend.py`, `tests/workbench/test_screen_d_domain_skills.py`):** Prove open-domain auto-seeding across multi-department graphs, `is_external_safe` filtering, `DRAFT`/`SUPERSEDED` exclusion when `include_draft=False`, `ESC-11` sidecar exclusion, `SDM_ADMIN` vs `AUDITOR` RBAC + CSRF + `WORKBENCH_HTML_CSP` on `Screen D` skill sign-off & diff rendering, and SHA-256 `audit_trail` sealing.
- **vLLM & Offline Slow-Loop Tests (`tests/runtime/test_vllm_profiles_and_thought_hygiene.py`, `tests/evals/test_v22_offline_opd_and_bootstrap.py`):** Prove asymmetric Gemma 4 `<|thought|>...<thought|>` + `<|channel>thought...<channel|>` + `<think>`/`<thought>` fail-closed stripping, `resolve_vllm_model_profile` across `Qwen 3.5` / `Gemma 4` / `Qwen 3`, `cross_tokenizer_guard` bijection pass/fail, multi-family `sft_masking` (`Qwen` + `Gemma 4` + prefix), two-phase `train_opd_reverse_kl` detached-chunk gradient parity + non-malformed error supervision (`--dry-run-cpu`), and `evolve_domain_skills` / `synthesize_historical_tasks` / `certify.py` end-to-end seams.
- **SBOM & Quality Gates:** `ruff check`, `ruff format --check`, `mypy --strict`, `pytest --cov` (`>= 90.00%` combined branch coverage across `graphlode.*`), and `./scripts/verify_sbom.sh` (`7 / 24` runtime packages, `0` new dependencies).

---

## 7. Builder's Calls Settled During Seam Review (Check While Reviewing)

1. **Zero-Downtime Skill Evolution (`(tenant_id, skill_id, version)` PK + `SUPERSEDED` Status):** Staged `v2` `DRAFT` skills sit alongside live `v1` `CUSTOMER_APPROVED` skills so `Screen D` renders side-by-side diffs without taking `v1` offline; approving `v2` atomically marks `v1` `SUPERSEDED`, and rejecting `v2` leaves `v1` active.
2. **Strict `ESC-11` Sidecar Trust Boundary:** External data connector sidecars (`GRAPHLODE_INGEST_SIDECAR_TOKEN`) cannot stage or modify `domain_skills`; skill upsert requires `X-Graphlode-Internal-Token` or authenticated `SDM_ADMIN` Workbench session + CSRF.
3. **Generalized Whole-Company Process Mining & `/route`:** Extended `miner.py` and `POST /rpc/v1/brain/route` beyond legacy CRM (`Opportunity`/`Lead`/`Case`) to mine and issue `route_token`s for arbitrary manufacturing/ERP `node_type` workflows (`PurchaseOrder`, `SupplierInvoice`, `QualityCapa`, `EngineeringChangeOrder`, `WorkOrder`, etc.) while keeping `v2.1` route calls backward-compatible.
4. **Open-Domain Public Catalog & 1-Hop Caller Ownership in `HardGateway`:** Matched `sp_verify_data_access` (`70_company_brain_savepoint.sql`) so external callers can receive public `Product`/confirmed-`KnowledgeDoc` details and their own 1-hop `Account`/`Contact`/`Order`/`Case` records without false refusals, while blocking all cross-customer/cross-supplier records.
5. **Unsolicited Handoff Interception & SFT Hygiene:** `HardGateway` intercepts routing/stage mutations governed by an approved `process_map` even if an uncooperative agent omits `route_kind`, and `TrajectorySink` marks `FORCED_*` gateway fallbacks `passed=False` so leaky drafts never poison downstream SFT.
6. **Gemma 4 Asymmetric `<|thought|>...<thought|>` Delimiters:** Handled Google Gemma 4's pipe-left open / pipe-right close special tokens (plus unclosed/orphan fail-closed truncation) in `vllm_client.py`.
7. **Single-80GB-GPU Two-Phase Sequential `Rollout OPD`:** `train_opd_reverse_kl.py` scores and caches compact CPU Top-32 + tail targets with the `26B/27B` Teacher first, frees Teacher VRAM, and then trains the `9B/12B` Student LoRA across all non-malformed assistant turns (including `passed=False` student error turns).
