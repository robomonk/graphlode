# Graphlode Design Specification — Module 10: `v0.2.0` SOP-SAVEPOINT & Commercial Engine + `v0.2.1` Security, Concurrency & Operational Hardening

* **Document:** `docs/designs/10_v0_2_0_sop_savepoint_and_commercial_engine.md`
* **Status:** Approved & Implemented (`v0.2.0` + `v0.2.1` Remediation)
* **Date:** 2026-12-15
* **Author:** rsabawi
* **Governing Contracts:** [AGENTS.md](../../AGENTS.md) (`v4.4`), [docs/PRODUCT_INVARIANTS.md](../PRODUCT_INVARIANTS.md) (`v4.4`)
* **Supersedes / Amends:** Ratifies the 7th core table (`graphlode.tenant_sop_predicates`) and `GL010`, and amends Modules `01`–`09` for SQL modularization, AGE privilege hardening, deferred ledger sealing, Workbench RBAC/Jinja2, and `worker-vlan` role separation.

---

## 1. Executive Summary & Ratified Governance Amendments

Following Enclave C's `v0.1.4` certification (`DEFECT-2026-012`..`015`) and the full-repository Elephant-Goldfish audit (`goldfish_review_report.md`), Module `10` formally specifies and ratifies two contiguous engineering milestones:

1. **`v0.2.0` (`sql/migrations/0013_tenant_sop_predicates.sql`):**
   - Closed `DEFECT-2026-016` (temporal `rate_schedule`, boundary shift splitting across rate schedules and linked superseding signed agreements, `engagement:salaried`/`subcontractor` realization routing, `clause_role` enforcement).
   - Closed `DEFECT-2026-017` (verified internal waiver precedence in `GL004`, `MONTHLY` vs `AGREEMENT_TERM` `PREPAID_BLOCK` pool exhaustion, opt-in covered-delivery salaried valuation).
   - Introduced the **Declarative SOP-SAVEPOINT Engine**: core Table #7 `graphlode.tenant_sop_predicates` (`FORCE RLS`, `DRAFT -> SDM_SIGNED_OFF -> REVOKED` hash-bound lifecycle), a closed PL/pgSQL AST interpreter with zero dynamic `EXECUTE`, constraint code `SQLSTATE 'GL010'` (`SopPolicyViolationError`), Screen B SOP governance routes, and `GET`/`POST /rpc/v1/context/retrieve`.
2. **`v0.2.1` (`sql/migrations/0014_v0_2_1_security_concurrency_and_scale.sql` + `sql/functions/*.sql`):**
   - **Governance Ratifications (`ESC-01`..`ESC-07`):**
     - `ESC-01`: Ratified **7 core `graphlode` tables** (`tenant_sop_predicates`) and **closed `GL001`–`GL010`**.
     - `ESC-02`: Segregated opt-in covered-delivery salaried hours (`COVERED_AYCE_DELIVERY` / `PREPAID_BLOCK_BURNDOWN`) out of `column_b1_intercepted_salaried_value` and `auditable_3x_guarantee_value` into dedicated `covered_delivery_salaried_memo_hours` / `covered_delivery_salaried_memo_value` fields so routine AYCE delivery can never trigger `meets_3x_guarantee = True`.
     - `ESC-03`: Codified the narrow `psycopg*` (`LGPL-3.0-only` dynamic client driver) carve-out alongside strict permissive licensing (`zero` Odoo/GPLv3/AGPLv3/SSPL/fair-code).
     - `ESC-04`: Re-baselined roadmap (`v0.2.1` security/ops hardening -> `v0.2.2` Workbench UI Polish -> `v0.3.0` DFSDT QLoRA + Opt-In MCP Sidecar).
     - `ESC-05`: Decoupled Workbench operator authentication (`SDM_ADMIN` / `AUDITOR` RBAC, server-derived `actor`, per-IP sliding-window login rate limiter, PostgreSQL-backed fail-closed session revocation).
     - `ESC-06`: Preserved `internal: true` (`0` host ports) on core [docker-compose.yml](../../docker-compose.yml) while shipping [docker-compose.private-vlan.override.yml.example](../../docker-compose.private-vlan.override.yml.example) (Apache-2.0 Caddy LAN TLS + `:ro` customer CA cert mount + `SAN=DNS:db-vlan` `sslmode=verify-full` + allowlisted egress bridge).
     - `ESC-07`: Implemented two-stage `migrate.py` (`sql/migrations/` immutable DDL + `sql/functions/` checksum-tracked repeatable PL/pgSQL modules), decomposed `fn_verify_conservation_batch`, and adopted `psycopg-pool==3.3.4` + `jinja2==3.1.6` (`7 / 24` top-level SBOM) plus vendored offline `htmx.min.js`.

---

## 2. Database Substrate, Security & Scale Architecture (`0013`–`0014` & `sql/functions/`)

### 2.1 Core & Operational Table Inventory (`7 + 7`)
- **Schema `graphlode` (`7` core `FORCE RLS` tables + `schema_migrations`):**
  `tenants`, `agreements`, `work_events`, `capacity_allocations`, `domain_entities`, `conservation_ledger`, `tenant_sop_predicates`.
- **Schema `graphlode_ops` (`7` operational tables):**
  `outbox_queue` (`0006`), `sync_cursors` (`0007`), `triage_queue` (`0008`), `chain_checkpoints` (`0014`), `wb_revoked_sessions` (`0014`), `wb_session_watermark` (`0014`), `schema_functions` (`0014`).

### 2.2 Repeatable SQL Function Modules (`sql/functions/`)
To end multi-thousand-line migration copy-pasting (`TRIZ-01`), `graphlode/db/migrate.py` executes immutable DDL in `sql/migrations/` followed by SHA-256 checksum-tracked repeatable modules in `sql/functions/`:
1. `10_age_graph_security.sql` — Narrow `graphlode_graph_writer` role + parameterized Apache AGE stored procedures (`age_upsert_entity_vertex`, `age_merge_edge`, `age_fetch_agreement_context`, `age_fetch_work_event_ci_context`), replacing free-form `exec_cypher` on application/HTTP paths (`C-B01`).
2. `20_waivers_and_agreements.sql` — Canonical `is_waiver_valid_for_event` (enforcing `author_is_internal_staff = true` on `chatter_promise` and `waived_clause_ref` parity), `compute_agreement_terms_sha256` (including `clause_role` & `rate_schedule`), and `compute_prepaid_burndown` (`MONTHLY` vs `AGREEMENT_TERM`, chronological `p_chronological => true` support).
3. `30_valuation_and_schedules.sql` — `compute_expected_ledger_economic_value` with work-calendar tier transition splitting across `rate_schedule` boundaries and linked `supersedes_agreement_id` chains (regardless of archetype change).
4. `40_sop_predicates.sql` — Closed PL/pgSQL AST validator & evaluator for `graphlode.tenant_sop_predicates` (`GL010`) with zero dynamic `EXECUTE`, rejecting direct `INSERT` as `SDM_SIGNED_OFF`, rejecting tautological `REQUIRE_BUCKET` predicates, and dereferencing `rule_revision` in `REQUIRE_WAIVER_ENTITY`.
5. `50_conservation_checks.sql` — Decomposed `GL001`–`GL010` trigger sub-checks (`fn_verify_conservation_batch`), permitting `scope_exclusion` billing without exhausting `PREPAID_BLOCK` pools and inlining parent `clause_role` into Step 5a.
6. `60_chain_sealing_and_probe.sql` — Commit-time `DEFERRABLE INITIALLY DEFERRED` lock trigger (`trg_aa_lock_ledger_commit` serializing domain `0` before `trg_verify_conservation_batch` to eliminate `READ COMMITTED` write-skew) + deferred `trg_zz_seal_ledger_hash_chain` sealing (so rolled-back speculative `SAVEPOINT` dry-runs and 50-ticket probes invoking strictly `trg_verify_conservation_batch` take zero production ledger locks — `TRIZ-02`), `chain_checkpoints` maintenance + $O(\Delta)$ `verify_chain_integrity_tail()`, and lock-free `probe_candidate_batches`.

### 2.3 Partitioned Advisory Locks & Missing Hot-Path Indexes
- `graphlode/db/tx.py` provides unified `tenant_transaction()` and 3 partitioned lock domains (`LOCK_DOMAIN_LEDGER = 0`, `LOCK_DOMAIN_METADATA = 1`, `LOCK_DOMAIN_INGESTION = 2`) enforcing strict canonical acquisition order **`1 -> 0 -> 2`** across `probe.py`, `undo.py`, and `workbench/service.py` to eliminate deadlocks (`C-B11`).
- `0014` adds the two verified missing hot-path partial indexes (`CNT-01`):
  - `idx_domain_entities_contract_clause_agr_ref` on `domain_entities (tenant_id, (canonical_payload->>'external_agreement_ref')) WHERE entity_type = 'contract_clause' AND tx_superseded_at IS NULL`
  - `idx_conservation_ledger_tenant_provenance` on `conservation_ledger (tenant_id, provenance_entity_uid) WHERE provenance_entity_uid IS NOT NULL`

---

## 3. Documented `v0.2.0` & `v0.2.1` HTTP API Surface

All endpoints enforce `X-Graphlode-Internal-Token` (RPC routes) or signed v3 8-part HMAC session cookies + `X-Graphlode-Request: 1` CSRF + `SDM_ADMIN`/`AUDITOR` RBAC (Workbench routes).

### 3.1 Context Retrieval (`graphlode/runtime/api.py`)
- `GET /rpc/v1/context/retrieve` & `POST /rpc/v1/context/retrieve` (`ContextRetrieveResponse`):
  Returns single-source tenant commercial context for a work event or agreement, including signed agreement metadata, active `contract_clause` / `waiver` / `chatter_promise` entities, active `SDM_SIGNED_OFF` SOP predicates, and SQL-computed prepaid burndown via `compute_prepaid_burndown`.

### 3.2 SOP Predicates & Agreement Terms (`graphlode/workbench/api.py`)
- `GET /rpc/v1/workbench/tenants/{tenant_id}/sop_predicates` & `GET /rpc/v1/onboarding/sop_predicates`: Lists tenant SOP predicates (optional `status` filter: `DRAFT | SDM_SIGNED_OFF | REVOKED`).
- `POST /rpc/v1/workbench/tenants/{tenant_id}/sop_predicates` & `POST /rpc/v1/onboarding/sop_predicates`: Creates a `DRAFT` predicate pre-checked by schema-mirrored Pydantic v2 models and authoritatively enforced by PostgreSQL's closed AST validator (`GL010`).
- `POST /rpc/v1/workbench/tenants/{tenant_id}/sop_predicates/{predicate_id}/approve` & `POST /rpc/v1/onboarding/sop_predicates/{predicate_id}/approve`: Runs a rolled-back 50-ticket `SAVEPOINT` historical impact probe (`impact_probe` returned in response) and transitions `DRAFT -> SDM_SIGNED_OFF` (`SDM_ADMIN` only, server-derived `actor`).
- `POST /rpc/v1/workbench/tenants/{tenant_id}/sop_predicates/{predicate_id}/revoke` & `POST /rpc/v1/onboarding/sop_predicates/{predicate_id}/revoke`: Transitions an active predicate to `REVOKED` (`SDM_ADMIN` only).
- `PUT /rpc/v1/workbench/tenants/{tenant_id}/agreements/{agreement_id}/terms` & `PUT /rpc/v1/onboarding/agreements/{agreement_id}/terms`: Updates agreement commercial terms (`archetype`, `rate_card_matrix`, `rate_schedule`, `realization_routing`, `b1_value_covered_delivery`, `b1_covered_salaried_rate`, `clear_b1_covered_salaried_rate`, `prepaid_hours_cap`, `prepaid_reset_cadence`, `monthly_mrr`, `target_ehr_floor`) and automatically demotes `SDM_SIGNED_OFF -> DRAFT_UNVERIFIED` whenever `signed_terms_sha256` drifts.

### 3.3 Operational Outbox Dead-Letter & Zero-SSH Offboarding (`graphlode/sandbox/api.py`)
- `GET /rpc/v1/sandbox/outbox/dead_letters`: Lists `DEAD_LETTER` outbox entries for a tenant.
- `POST /rpc/v1/sandbox/outbox/dead_letters/{outbox_id}/requeue`: Resets a dead-letter entry to `PENDING` for immediate retry (`audit_log` recorded).
- `POST /rpc/v1/sandbox/outbox/dead_letters/{outbox_id}/dismiss`: Marks a dead-letter entry `CANCELLED_BY_UNDO` (`audit_log` recorded) to restore healthy tenant status.
- `POST /rpc/v1/admin/tenants/{tenant_id}/offboard`: Zero-SSH tenant deprovisioning (available when `control_dsn` is configured; also exposed as CLI `graphlode-offboard` on `worker-vlan`).

### 3.4 Workbench Session & Triage Filter Alignment
- `POST /rpc/v1/workbench/session` — Accepts named operator credentials (`username`/`password`) or legacy RPC token (unless `GRAPHLODE_WORKBENCH_DISABLE_RPC_TOKEN_LOGIN=1`), enforces per-IP sliding-window rate limits (`429 Retry-After`), and issues a `HttpOnly` v3 8-part HMAC cookie (`graphlode-wb-session-v3`).
- `POST /rpc/v1/workbench/session/logout` — Records `jti` in `graphlode_ops.wb_revoked_sessions` and advances `wb_session_watermark`.
- `GET /rpc/v1/workbench/tenants/{tenant_id}/triage` — Supports `status` filter across all six `TriageQueueStatus` states (`OPEN`, `PROMOTING`, `AUTO_COMMITTED`, `APPROVED`, `REJECTED`, `SUPERSEDED`, or `ALL`).

---

## 4. Runtime, Adapter, Scrubber & Packaging Hardening (`v0.2.1`)

- **Runtime EGM & `vLLM` Security (`C-M01`, `C-M05`, `C-M06`, `TRIZ-04`):**
  - `custom_fields` moved inside `<UNTRUSTED_EVIDENCE>` XML escaping; `OutboxNoteInput.note_body_md` rendered strictly from deterministic server templates.
  - `HybridCascadingPlanner` pairs CPU Tier-0 deterministic rules with GPU Tier-1 semantic planning; `DeterministicRulePlanner` adds `skill_tags`, `clause_role`, and `GL004`/`GL005`/`GL010` repair rules.
  - HNSW lookups filter strictly by `(canonical_payload->>'embedding_model') = model_id`, preventing `blake2b-hash-v1` fallback vectors from poisoning `bge-m3` queries.
  - Bounded shared DNS executor (`max_workers=4`) + short-TTL IP cache in `vllm_client.py`; IPv6 Teredo/`64:ff9b:1::/48`/`::/96` SSRF blocks + non-loopback cleartext `http://` rejection in `odoo_rpc.py`.
- **External-Odoo & Outbox Crash Safety (`C-B09`, `C-B10`):**
  - Live Odoo sync intersects `fields_get` per model with `StudioMappingSpec`, filters tickets/tasks/timesheets by `partner_id.commercial_partner_id`, and polls `mail.message` strictly by chunked known `(model, res_id)` pairs.
  - `OutboxWorker` uses `>= 45s` `IN_FLIGHT` leases, clamped retry backoff, and `UNDO_REQUESTED` crash reconciliation against Odoo `[graphlode-outbox:<id>]`.
  - Apache AGE mirroring skips unqueried leaf types (`timesheet_entry`, `chatter_message`, `x_studio_mapping`, `ingestion_diagnostic_report`) and uses parameterized stored procedures (`TRIZ-05`).
- **Scrubber `v0.2.0` Schema Parity & Hygiene (`C-B08`, `C-N04`):**
  - `scripts/graphlode_scrub.py` (`SCRUBBER_VERSION = "0.2.1"`) preserves all 9 `v0.2.0` structured keys with schema-aware scrubbing, pseudonymizes contract filenames (`contracts/DOC_<HMAC16>.txt`), scrubs `ci_asset_refs`, strips/normalizes HTML before Pass 2, widens regexes (BSB, 6–15 digit passports, FQDNs, international E.164, dot separators), and writes output/escrow files atomically via `O_NOFOLLOW` + looped `os.write` + 16-hex HMAC tokens.
- **Scorecard & UI Modernization (`ESC-02`, `ESC-07`, `C-M17`, `C-N05`):**
  - Exact local calendar-month proration replaces hardcoded `30`-day billing months (`_exact_calendar_months`).
  - `ScorecardService` calls SQL `compute_prepaid_burndown` directly and uses $O(\Delta)$ `verify_chain_integrity_tail` (with full-genesis `verify_chain_integrity` on QBR pack export).
  - `templates.py` uses Jinja2 `autoescape=True`, vendored offline `htmx.min.js`, guided Screen B SOP rule presets, and `sha256-` hashed QBR `<style>` CSP (zero `'unsafe-inline'`, `X-Frame-Options: DENY`, `COOP: same-origin`).
- **Packaging, Build Reproducibility & Verification (`C-B02`, `C-B04`..`C-B07`, `C-M10`..`C-M15`):**
  - 2-stage `docker/app/Dockerfile` + pinned `@sha256:` Bookworm digests + hash-pinned `requirements.lock` (`--require-hashes --no-deps`) + `pg_drop_privs` assertion in `docker/db/Dockerfile` + isolated `COMPOSE_PROJECT_NAME` in `verify_sbom.sh` + linted `scripts/_backup_verify_runtime.py`.
