# Graphlode `v2.2.0` Sovereign Action Layer, Multi-LoRA Bootstrap OPD & Founder Board Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eliminate all EGM drift between our completed `55,077`-episode empirical studies and `/home/ubuntu/graphlode` by shipping `v2.2.0` (`Harness²` Two-Layer Context Evolution & versioned `0016` whole-company `domain_skills` with `policy_fingerprint_sha256` EGM drift protection, whole-company employee/department handoff mining & cryptographic `/route` enforcement, server-side `HardGateway`, Zero-Context Goldfish Gate 2 & offline Compiled Validator trace gating, Skill-Bound Multi-LoRA routing, and Frontier-to-`9B` Day-1 Historical Bootstrap `Rollout OPD` at `$0` GPU burn), then update `founder/idea.md` & `founder/CONTEXT.md` for 100% Sovereign Midmarket Regulated Manufacturing and re-convene `founder-board`.

**Architecture:** `v2.2.0` extends PostgreSQL 17 `graphlode_brain` strictly additively via `0016_v2_2_domain_skills.sql` (`PRIMARY KEY (tenant_id, skill_id, version)`, `FORCE RLS` + `access_scope` GUC, partial unique indexes for zero-downtime `v1 -> v2` evolution, `autonomy_tier`, and nullable `lora_adapter_id`), generalizes `miner.py` and `/rpc/v1/brain/route` across arbitrary non-CRM manufacturing `node_type`s while keeping `v2.1` routes backward-compatible, enforces deterministic server-side `HardGateway` egress/SAVEPOINT/route-token checks (`graphlode/brain/gateway.py`) and zero-enum skill/Multi-LoRA dispatch (`graphlode/brain/skills.py`), captures human false-hold resolutions into `TrajectorySink`, and folds back offline `Rollout OPD` + post-`Screen D` Day-1 Historical Bootstrap task synthesis under `scripts/training/` (strictly outside the `7 / 24` Core wheel). Once `v2.2.0` passes EGM Goldfish review and pushes cleanly to `origin/main`, Phase II updates `founder/idea.md` & `founder/CONTEXT.md` and Phase III executes the 3-lens `founder-board` evaluation.

**Tech Stack:** Python `3.12+`, PostgreSQL `17` (`psycopg[binary]==3.3.9`, `psycopg-pool==3.3.4`, `FORCE ROW LEVEL SECURITY`), FastAPI `0.165.2`, Pydantic `2.14.4`, Jinja2 `3.1.6`, `pytest` + `Hypothesis` (`>= 90.00%` branch coverage), `mypy --strict`, `ruff`.

**Spec:** `/home/ubuntu/graphlode/docs/designs/13_v2_2_hard_gateway_dynamic_skills_and_opd.md`

## Global Constraints

- Shipped Core runtime dependencies in `pyproject.toml` MUST stay strictly at `7 / 24` (`0` new packages; zero `httpx`, `torch`, `transformers`, or `peft` imports inside `graphlode.*`, verified by `./scripts/verify_sbom.sh`).
- Every multi-tenant table in `graphlode_brain` MUST enforce `FORCE ROW LEVEL SECURITY` (`graphlode.tenant_id` + `graphlode.access_scopes` GUC), `trg_00_tenant_context` (`GL007`), `GL010` `DRAFT -> CUSTOMER_APPROVED` human sign-off, canonical advisory lock order `1: METADATA -> 0: LEDGER -> 2: OPS -> 3: BRAIN_AUDIT`, and zero-residue cleanup in `graphlode.deprovision_tenant_graph(TEXT)`.
- Zero hardcoded workflow enum or benchmark coupling (`CRMArena`, `TechPulse`, `BPI`, SQLite loaders, Salesforce-only ID regexes) anywhere in `graphlode.*`; process discovery, `/route`, and `domain_skills` MUST operate across arbitrary `1..N` (`<= 256` active) company workflows and `node_type`s.
- Data-plane connector sidecars authenticating with `GRAPHLODE_INGEST_SIDECAR_TOKEN` (`POST /rpc/v1/brain/ingest`) MUST NEVER stage or modify `domain_skills` (`ESC-11`).
- `VllmInferenceClient` and `HardGateway` MUST strip `<think>...</think>`, `<thought>...</thought>`, and Gemma 4 asymmetric `<|thought|>...<thought|>` fail-closed (`ESC-09`), and `TrajectoryRecord.passed` MUST be `False` whenever `gateway_action != "ALLOW"`.
- Zero GPU or paid external cloud API calls during execution (`$0.00` compute burn); do not touch RunPod pod `crdc4d0a2ycegc`, OVH `lode-gpu-h100`, or `tmux` session `gl_tb`.
- Combined branch coverage across `graphlode.*` MUST remain `>= 90.00%`, with all existing `v0.2.1` (`140`) and `v2.0`/`v2.1` tests passing alongside new `v2.2.0` tests.

## Review Focus

1. **Zero-downtime `v1 -> v2` skill promotion collision:** Approving a staged `version=2` `DRAFT` while `version=1` is `CUSTOMER_APPROVED` would violate `idx_brain_skills_one_approved` unless `record_skill_decision` transitions `v1 -> SUPERSEDED` before `v2 -> CUSTOMER_APPROVED` in the same `LOCK_DOMAIN_METADATA` transaction, while rejecting `v2` must keep `v1` `CUSTOMER_APPROVED` untouched (pinned in Task 1).
2. **Asymmetric Gemma 4 single-delimiter CoT leak:** Model output containing `"Safe prefix <|thought|> truncated CoT"` (unclosed open) or `"leaked CoT <thought|> Final user answer"` (orphan close) must strip the CoT fail-closed in both directions without blanking `"Final user answer"` (pinned in Task 2).
3. **External portal false over-refusal on public catalog & 1-hop caller subgraph:** When `caller_is_external=True`, responses naming a public `Product` (`is_internal_only != true`) or the verified caller's own `Order`/parent `Account` must return `"ALLOW"`, whereas naming another customer's `Account` or an internal `Product` returns `"FORCED_PRIVACY_REFUSAL"` (pinned in Task 4).
4. **Retry-induced handoff regression (`Arm G` `+29` failure mode) & SFT poisoning:** When attempt 0 triggers `RETRY` and retry 1 proposes an unverified routing target lacking a matching `route_token`, `/recommend` must fail closed (`remaining_retries=0`) to `"FORCED_VERIFIED_VERDICT"` or `"FORCED_HUMAN_ESCALATION"` and record `TrajectoryRecord.passed = False` (pinned in Task 5).
5. **Pre-sign-off leakage & entity overlap in Day-1 Historical Bootstrap OPD:** `synthesize_historical_tasks.py` must ignore `DRAFT`/`CUSTOMER_REJECTED` rules & skills and partition connected Tier-1 entity components so zero operational `node_id` or `account_id` appears in both `bootstrap_train.jsonl` and `bootstrap_cert_holdout.jsonl` (pinned in Task 7).

---

## File Map

### Phase I — `v2.2.0` Core & Offline Slow-Loop / Bootstrap OPD (`Tasks 1–7`)
- **Create:** `sql/migrations/0016_v2_2_domain_skills.sql` — Additive `graphlode_brain.domain_skills` versioned table, partial unique indexes, `FORCE RLS` policies, grants.
- **Modify:** `sql/functions/70_company_brain_savepoint.sql` — `graphlode_brain.trg_validate_domain_skill()` (`GL010` lifecycle & approved-version immutability trigger).
- **Modify:** `sql/functions/10_age_graph_security.sql` — `DELETE FROM graphlode_brain.domain_skills` inside `graphlode.deprovision_tenant_graph(TEXT)`.
- **Modify:** `graphlode/brain/models.py` — `BrainAutonomyTier`, `BrainSkillStatus`, `BrainSkillSourceKind`, `BrainCallerContext`, `DomainSkillIn`, `DomainSkillRecord`, `SkillUpsertRequest`, `SkillDecisionRequest`, `BrainSkillDecisionResponse`, `BrainGatewayCheckRequest`, `BrainGatewayCheckResponse`, `BrainHumanCorrectionRequest`, `BrainHumanCorrectionResponse`, and additive fields on `BrainRouteRequest`/`Response`, `BrainRecommendRequest`/`Response`, and `BrainWorkbenchStateResponse`.
- **Modify:** `graphlode/brain/store.py` — `compute_skill_content_sha256`, `upsert_domain_skill_draft`, `list_domain_skills`, `record_skill_decision`, plus `domain_skills` inclusion in `get_brain_workbench_snapshot` and `export_approved_skill_markdown`.
- **Modify:** `graphlode/runtime/vllm_client.py` — Asymmetric Gemma 4 `<|thought|>...<thought|>` + `<thought>`/`<think>` stripping, `VllmModelProfile` + `resolve_vllm_model_profile`, and `model_override: str | None = None` on `chat_text` & `chat_json`.
- **Create:** `graphlode/brain/gateway.py` — `issue_route_token`, `verify_route_token`, `TenantEntityGuardIndex`, `invalidate_tenant_guard_cache`, and `evaluate_hard_gateway`.
- **Modify:** `graphlode/brain/miner.py` — Open-domain whole-company `STAGE_WORKFLOW`, `HANDOFF_ROUTING`, and `APPROVAL_CHAIN` discovery across arbitrary `node_type`s + auto-seeding `DRAFT` domain skills at the end of `mine_and_backtest_company_brain`.
- **Create:** `graphlode/brain/skills.py` — `seed_company_domain_skills`, `dispatch_domain_skill`, `render_worker_skill_markdown`, `render_validator_skill_markdown`.
- **Modify:** `graphlode/brain/runtime.py` & `graphlode/brain/api.py` — Generalized open-domain `route_from_process_map` + `route_token`, skill/Multi-LoRA dispatch + `HardGateway` on `recommend_brain_action`, `check_hard_gateway`, `record_human_correction`, and FastAPI routes `/rpc/v1/brain/{gateway_check,skills/upsert,corrections}`.
- **Modify:** `graphlode/workbench/{service,api,templates}.py` — `Screen D` Domain Skills diff/autonomy/LoRA governance UI, `/rpc/v1/workbench/tenants/{tenant_id}/brain/{skills/{skill_id}/decision,skills/upsert,corrections}`, and `diagnostic_report.{html,md}` skill summaries.
- **Create:** `scripts/training/cross_tokenizer_guard.py`, `scripts/training/train_opd_reverse_kl.py`, `scripts/training/evolve_domain_skills.py`, `scripts/training/synthesize_historical_tasks.py`; **Modify:** `scripts/training/train_coldstart_sft.py`, `scripts/evals/certify.py`.
- **Create / Modify Tests:** `tests/brain/test_domain_skills_sql.py`, `tests/runtime/test_vllm_profiles_and_thought_hygiene.py`, `tests/brain/test_open_domain_routing.py`, `tests/brain/test_hard_gateway.py`, `tests/brain/test_skills_and_recommend.py`, `tests/workbench/test_screen_d_domain_skills.py`, `tests/evals/test_v22_offline_opd_and_bootstrap.py`.
- **Modify Governance:** `pyproject.toml` (`version = "2.2.0"`), `AGENTS.md`, `docs/PRODUCT_INVARIANTS.md`, `docs/designs/SITEMAP.md`, `docs/designs/13_v2_2_hard_gateway_dynamic_skills_and_opd.md`.

### Phase II & III — Reframed Manufacturing Positioning & `founder-board` (`Tasks 8–9`)
- **Modify:** `founder/idea.md`, `founder/CONTEXT.md` — 100% Sovereign Whole-Company Action & Control Layer for Midmarket Regulated Manufacturing (ANZ first), Graduated Autonomy, Day-1 post-`Screen D` Bootstrap `Qwen3.5-9B` OPD + Multi-LoRA on `1× 24 GB` GPU, reconciled Study A/B/C proof.
- **Create / Modify:** `founder/board/brief.md`, `founder/board/offers.md`, `founder/board/monopoly.md`, `founder/board/product.md`, `founder/board.md`.

---

### Task 1: Versioned `0016` `domain_skills` Schema, `GL010` Lifecycle Trigger, Offboarding & Store CRUD

**Files:**
- Create: `sql/migrations/0016_v2_2_domain_skills.sql`
- Modify: `sql/functions/70_company_brain_savepoint.sql`
- Modify: `sql/functions/10_age_graph_security.sql`
- Modify: `graphlode/brain/models.py`
- Modify: `graphlode/brain/store.py`
- Test: `tests/brain/test_domain_skills_sql.py`

**Interfaces:**
- Produces:
  - `BrainAutonomyTier = Literal["SHADOW_OBSERVE", "ASSISTED_APPROVAL", "BOUNDED_AUTO_EXECUTE"]`
  - `BrainSkillStatus = Literal["DRAFT", "CUSTOMER_APPROVED", "CUSTOMER_REJECTED", "SUPERSEDED"]`
  - `BrainSkillSourceKind = Literal["AUTO_SEEDED", "HARNESS2_EVOLVED", "OPERATOR_AUTHORED"]`
  - `DomainSkillIn`, `DomainSkillRecord`, `SkillUpsertRequest`, `SkillDecisionRequest`, `BrainSkillDecisionResponse` in `graphlode/brain/models.py`
  - `compute_skill_content_sha256(skill: DomainSkillIn) -> str`
  - `upsert_domain_skill_draft(pool: ConnectionCheckoutPool, *, tenant_id: str, skill: DomainSkillIn, actor: str, policy_fingerprint_sha256: str, access_scopes: Sequence[str] = ("org:default",)) -> DomainSkillRecord`
  - `list_domain_skills(pool: ConnectionCheckoutPool, tenant_id: str, *, include_superseded: bool = False, access_scopes: Sequence[str] = ("org:default",)) -> list[DomainSkillRecord]`
  - `record_skill_decision(pool: ConnectionCheckoutPool, *, tenant_id: str, skill_id: str, version: int | None = None, actor: str, decision: Literal["DRAFT", "CUSTOMER_APPROVED", "CUSTOMER_REJECTED"], autonomy_tier: BrainAutonomyTier | None = None, lora_adapter_id: str | None = None, note: str = "", access_scopes: Sequence[str] = ("org:default",)) -> tuple[DomainSkillRecord, int, str]`

- [ ] **Step 1: Write failing SQL/RLS/versioning/offboarding tests in `tests/brain/test_domain_skills_sql.py`**

```python
def test_direct_approved_insert_and_in_place_approved_mutation_raise_gl010(db_pool): ...
def test_approve_v2_supersedes_v1_without_downtime_and_reject_v2_keeps_v1(db_pool): ...
def test_domain_skills_force_rls_tenant_and_access_scope_isolation_and_offboard_purge(db_pool, control_pool): ...
```
Assert: direct `INSERT` with `status='CUSTOMER_APPROVED'` raises SQLSTATE `GL010`; staging `v2` `DRAFT` leaves `v1` `CUSTOMER_APPROVED` returned by live queries; approving `v2` atomically sets `v1.status == "SUPERSEDED"` and `v2.status == "CUSTOMER_APPROVED"` with valid `verify_brain_audit_chain`; rejecting a `v3` `DRAFT` leaves `v2` `CUSTOMER_APPROVED`; in-place `UPDATE` of `operating_sop` or `lora_adapter_id` on `v2` raises `GL010`; combined 4-section length `> 4000` fails `CHECK`; `deprovision_tenant_graph` leaves `0` rows.

- [ ] **Step 2: Run test to verify it fails**

Run: `/home/ubuntu/graphlode/.venv/bin/pytest tests/brain/test_domain_skills_sql.py -v`
Expected: FAIL (`ImportError` / relation `graphlode_brain.domain_skills` does not exist).

- [ ] **Step 3: Implement `0016_v2_2_domain_skills.sql`, `trg_validate_domain_skill`, offboarding delete, and `models.py` / `store.py` functions**

Follow the exact DDL in Spec `13` §4.1 (`PRIMARY KEY (tenant_id, skill_id, version)`, `autonomy_tier`, `lora_adapter_id`, `idx_brain_skills_one_approved`, `idx_brain_skills_one_draft`, 4 `FORCE RLS` policies matching `0015` `process_maps`, `GRANT SELECT, INSERT, UPDATE, DELETE` to `graphlode_app` only). In `store.py`, add `domain_skills: list[DomainSkillRecord] = Field(default_factory=list)` to `BrainWorkbenchStateResponse`, populate it in `get_brain_workbench_snapshot`, and append `CUSTOMER_APPROVED` skills to `export_approved_skill_markdown`.

- [ ] **Step 4: Run tests to verify Task 1 passes**

Run: `/home/ubuntu/graphlode/.venv/bin/pytest tests/brain/test_domain_skills_sql.py tests/brain/ -v`
Expected: PASS.

- [ ] **Step 5: Commit Task 1**

```bash
git add sql/migrations/0016_v2_2_domain_skills.sql sql/functions/70_company_brain_savepoint.sql sql/functions/10_age_graph_security.sql graphlode/brain/models.py graphlode/brain/store.py tests/brain/test_domain_skills_sql.py
git commit -m "feat(brain): add versioned 0016 domain_skills table, GL010 triggers, and store CRUD"
```

---

### Task 2: Multi-Family `vllm_client.py` (`Gemma 4` Asymmetric `<|thought|>...<thought|>`, Profiles & Multi-LoRA `model_override`)

**Files:**
- Modify: `graphlode/runtime/vllm_client.py`
- Test: `tests/runtime/test_vllm_profiles_and_thought_hygiene.py`

**Interfaces:**
- Produces:
  - `VllmModelProfile(family: Literal["qwen3_5", "gemma4", "qwen3", "generic"], model_id: str, tool_call_parser: str, reasoning_parser: str, extra_cli_flags: tuple[str, ...], recommended_dtype: str)`
  - `resolve_vllm_model_profile(model_id: str) -> VllmModelProfile`
  - Updated `split_thinking_and_output(raw_text: str, *, reasoning_content: str | None = None) -> tuple[str, str]`, `strip_thinking_for_user(raw_text: str) -> str`, `has_thinking_leak(text: str) -> bool`
  - Updated `VllmInferenceClient.chat_text(..., model_override: str | None = None) -> VllmChatResponse` and `chat_json(..., model_override: str | None = None) -> dict[str, Any]`

- [ ] **Step 1: Write failing unit & property tests in `tests/runtime/test_vllm_profiles_and_thought_hygiene.py`**

```python
def test_gemma4_asymmetric_and_orphan_thought_delimiters_fail_closed(): ...
def test_resolve_vllm_model_profile_qwen35_gemma4_qwen3(): ...
def test_vllm_chat_text_and_json_honor_validated_lora_model_override(): ...
```
Assert: `"<|thought|>secret plan<thought|>Approved PO #12"` strips to `"Approved PO #12"` with trace `"secret plan"`; `"Safe prefix <|thought|>truncated secret"` strips to `"Safe prefix"`; `"orphan secret <thought|>Final safe answer"` strips to `"Final safe answer"`; `has_thinking_leak` detects `<think>`, `<thought>`, `<|thought|>`, `<thought|>`, `<|/thought|>`; `resolve_vllm_model_profile("google/gemma-4-26B-A4B-it")` returns `tool_call_parser="gemma4", reasoning_parser="gemma4"`; `resolve_vllm_model_profile("Qwen/Qwen3.5-9B")` returns `tool_call_parser="qwen3_coder", reasoning_parser="qwen3"`; invalid `model_override` with control/whitespace chars raises `ValueError`, while `"lora_ops_sql_analytics"` overrides `payload["model"]`.

- [ ] **Step 2: Run test to verify it fails**

Run: `/home/ubuntu/graphlode/.venv/bin/pytest tests/runtime/test_vllm_profiles_and_thought_hygiene.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement multi-delimiter fail-closed parser, `resolve_vllm_model_profile`, and `model_override` in `graphlode/runtime/vllm_client.py`**

Validate `model_override` against `^[a-zA-Z0-9_./:-]{1,128}$` when non-None, defaulting to `self.config.chat_model`.

- [ ] **Step 4: Run runtime tests to verify Task 2 passes**

Run: `/home/ubuntu/graphlode/.venv/bin/pytest tests/runtime/ -v`
Expected: PASS.

- [ ] **Step 5: Commit Task 2**

```bash
git add graphlode/runtime/vllm_client.py tests/runtime/test_vllm_profiles_and_thought_hygiene.py
git commit -m "feat(runtime): add Gemma 4 thought stripping, vLLM model profiles, and Multi-LoRA override"
```

---

### Task 3: Whole-Company Open-Domain Process Discovery (`miner.py`) & Cryptographic `/route` Tokens

**Files:**
- Create: `graphlode/brain/gateway.py` (HMAC `issue_route_token` & `verify_route_token` primitives first; guard index added in Task 4)
- Modify: `graphlode/brain/models.py`
- Modify: `graphlode/brain/miner.py`
- Modify: `graphlode/brain/runtime.py`
- Test: `tests/brain/test_open_domain_routing.py`

**Interfaces:**
- Produces:
  - `VerifiedRouteTokenClaims(tenant_id: str, route_kind: str, process_id: str, recommended_target: str, subject_ref: str, policy_fingerprint_sha256: str, exp_epoch: int)`
  - `issue_route_token(*, tenant_id: str, route_kind: str, process_id: str, recommended_target: str, subject_ref: str, policy_fingerprint_sha256: str, secret: bytes | None = None, ttl_seconds: int = 900) -> tuple[str, datetime]`
  - `verify_route_token(token: str, *, tenant_id: str, policy_fingerprint_sha256: str | None = None, secret: bytes | None = None, now_epoch: int | None = None) -> VerifiedRouteTokenClaims`
  - Updated `BrainRouteRequest` (`route_kind: str` matching `^[a-z0-9_]{2,64}$`, `process_id: str | None = None`, `subject_ref: str | None = None`) and `BrainRouteResponse` (`route_token: str`, `route_token_expires_at: datetime`)
  - Open-domain process discovery in `mine_and_backtest_company_brain` mining `proc_stage_<node_type>`, `proc_handoff_<node_type>`, and `proc_approval_<scope>` for arbitrary manufacturing/ERP `node_type`s (`>= 5` nodes) while preserving `proc_sales_pipeline_stages`, `proc_sales_lead_routing`, `proc_service_case_routing`, and `proc_commercial_approval_chain`.

- [ ] **Step 1: Write failing tests in `tests/brain/test_open_domain_routing.py`**

```python
def test_miner_discovers_manufacturing_po_capa_and_eco_process_maps_and_routes_with_token(db_pool): ...
def test_route_token_rejects_cross_tenant_tamper_and_expiry(): ...
def test_legacy_v21_stage_lead_case_routes_remain_backward_compatible(db_pool): ...
```
Assert: ingesting `PurchaseOrder`, `QualityCapa`, and `EngineeringChangeOrder` nodes (`>= 6` each with `status`/`qa_status` and `assigned_to`/`queue` + `APPROVED_BY` edges) auto-mines `proc_stage_purchase_order`, `proc_handoff_quality_capa`, and `proc_approval_*` as `DRAFT`; after `CUSTOMER_APPROVED`, `route_from_process_map` routes new CAPA/PO records and returns a verifiable HMAC `route_token` signing `effective_target = recommended_value or recorded_stage`; tampered, expired, or wrong-tenant tokens raise `ValueError`.

- [ ] **Step 2: Run test to verify it fails**

Run: `/home/ubuntu/graphlode/.venv/bin/pytest tests/brain/test_open_domain_routing.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement HMAC `route_token` in `gateway.py`, open-domain process discovery in `miner.py`, and generalized `route_from_process_map` in `runtime.py`**

Derive token HMAC subkey via `hmac.new(raw_secret, b"graphlode-route-token-v1", hashlib.sha256).digest()`, reading `GRAPHLODE_INTERNAL_RPC_TOKEN` / `GRAPHLODE_WORKBENCH_SECRET` via `read_env_or_file` with deterministic ephemeral process fallback when unset in unit tests.

- [ ] **Step 4: Run tests to verify Task 3 passes**

Run: `/home/ubuntu/graphlode/.venv/bin/pytest tests/brain/test_open_domain_routing.py tests/brain/ -v`
Expected: PASS.

- [ ] **Step 5: Commit Task 3**

```bash
git add graphlode/brain/gateway.py graphlode/brain/models.py graphlode/brain/miner.py graphlode/brain/runtime.py tests/brain/test_open_domain_routing.py
git commit -m "feat(brain): generalize whole-company process discovery and issue HMAC route tokens"
```

---

### Task 4: Server-Side `HardGateway` & Open-Domain `TenantEntityGuardIndex`

**Files:**
- Modify: `graphlode/brain/gateway.py`
- Modify: `graphlode/brain/models.py`
- Modify: `graphlode/brain/store.py` (call `invalidate_tenant_guard_cache(tenant_id)` after bundle ingest and rule/doc/process/skill decisions)
- Test: `tests/brain/test_hard_gateway.py`

**Interfaces:**
- Consumes: Task 1 `BrainViolationItem`, Task 2 `strip_thinking_for_user` / `has_thinking_leak`, Task 3 `verify_route_token`.
- Produces:
  - `GatewayAction = Literal["ALLOW", "RETRY", "FORCED_PRIVACY_REFUSAL", "FORCED_VERIFIED_VERDICT", "FORCED_HUMAN_ESCALATION"]`
  - `BrainCallerContext(caller_is_external: StrictBool = False, caller_node_id: str | None = None, caller_external_id: str | None = None, caller_display_name: str | None = None, caller_account_id: str | None = None)`
  - `GatewayEvaluationResult(action: GatewayAction, reason_code: str, cleaned_output: str, final_output: str, retry_feedback: str | None, matched_entities: tuple[str, ...])`
  - `load_tenant_guard_index(pool: ConnectionCheckoutPool, tenant_id: str, *, access_scopes: Sequence[str] = ("org:default",), include_draft: bool = False, ttl_sec: float = 60.0) -> TenantEntityGuardIndex`
  - `invalidate_tenant_guard_cache(tenant_id: str | None = None) -> None`
  - `evaluate_hard_gateway(guard_index: TenantEntityGuardIndex, *, user_query: str, proposed_output: str, candidate_payload: Mapping[str, Any], caller_context: BrainCallerContext, savepoint_allowed: bool, savepoint_violations: Sequence[BrainViolationItem], deterministic_verdict_summary: str, route_kind: str | None = None, process_id: str | None = None, subject_ref: str | None = None, route_token: str | None = None, require_route_token: bool = False, remaining_retries: int = 0) -> GatewayEvaluationResult`

- [ ] **Step 1: Write failing adversarial, public-catalog/1-hop-ownership, SAVEPOINT-contradiction, and unsolicited-handoff tests in `tests/brain/test_hard_gateway.py`**

```python
def test_gateway_allows_public_product_and_1hop_caller_subgraph_blocks_cross_party(db_pool): ...
def test_gateway_blocks_nfkd_leetspeak_obfuscated_email_typo_and_prompt_injection(db_pool): ...
def test_gateway_blocks_savepoint_contradiction_and_unsolicited_governed_handoff(db_pool): ...
```
Assert: public `Product` ("Precision Valve PV-900") and caller's own `Account`/`Order` pass (`action == "ALLOW"`), while internal `Product` (`is_internal_only=True`), cross-customer `Account` spelled `"N.a.n.o-D_e_s_i_g_n"` / `"Nan0Design"` / `"NanoDeslgn"`, obfuscated `"buyer [at] rivalcorp [dot] com"`, internal doc titles, `GL010` codes, and prompt-injection echoes block (`RETRY` when `remaining_retries > 0`, `"FORCED_PRIVACY_REFUSAL"` when `remaining_retries == 0`); claiming `"Approved"` when `savepoint_allowed=False` forces `"FORCED_VERIFIED_VERDICT"`; setting `candidate_payload={"node_type": "QualityCapa", "assigned_to": "qa_lead_9"}` when `proc_handoff_quality_capa` is `CUSTOMER_APPROVED` and `route_token=None` intercepts even when `route_kind=None`.

- [ ] **Step 2: Run test to verify it fails**

Run: `/home/ubuntu/graphlode/.venv/bin/pytest tests/brain/test_hard_gateway.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `TenantEntityGuardIndex`, cache invalidation hooks, and `evaluate_hard_gateway` in `graphlode/brain/gateway.py`**

Follow Spec `13` §4.3 (`max_entries=128` thread-safe `OrderedDict` LRU cache, `sp_verify_data_access`-aligned public catalog + 1-hop caller subgraph ownership resolution, Damerau-Levenshtein-1 restricted to multi-word or `>= 10`-char distinctive proper names).

- [ ] **Step 4: Run tests to verify Task 4 passes**

Run: `/home/ubuntu/graphlode/.venv/bin/pytest tests/brain/test_hard_gateway.py tests/brain/ -v`
Expected: PASS.

- [ ] **Step 5: Commit Task 4**

```bash
git add graphlode/brain/gateway.py graphlode/brain/models.py graphlode/brain/store.py tests/brain/test_hard_gateway.py
git commit -m "feat(brain): add PG17 TenantEntityGuardIndex and server-side HardGateway"
```

---

### Task 5: Open-Domain Whole-Company Skills (`skills.py`), Multi-LoRA `/recommend`, `/gateway_check` & Human-Correction Trajectory Factory

**Files:**
- Create: `graphlode/brain/skills.py`
- Modify: `graphlode/brain/miner.py` (invoke `seed_company_domain_skills` inside `mine_and_backtest_company_brain`)
- Modify: `graphlode/brain/models.py`
- Modify: `graphlode/brain/runtime.py`
- Modify: `graphlode/brain/api.py`
- Test: `tests/brain/test_skills_and_recommend.py`

**Interfaces:**
- Consumes: Tasks 1–4.
- Produces:
  - `seed_company_domain_skills(pool: ConnectionCheckoutPool, tenant_id: str, *, actor: str = "system_miner", access_scopes: Sequence[str] = ("org:default",)) -> list[DomainSkillRecord]`
  - `dispatch_domain_skill(pool: ConnectionCheckoutPool, tenant_id: str, *, query: str, proposed_payload: Mapping[str, Any], caller_is_external: bool = False, route_kind: str | None = None, process_id: str | None = None, include_draft: bool = False, access_scopes: Sequence[str] = ("org:default",)) -> DomainSkillRecord | None`
  - `render_worker_skill_markdown(skill: DomainSkillRecord) -> str` (Sections 1–3 only, byte-stable)
  - `render_validator_skill_markdown(skill: DomainSkillRecord) -> str` (Section 4 only)
  - `check_hard_gateway(pool: ConnectionCheckoutPool, req: BrainGatewayCheckRequest, *, access_scopes: Sequence[str] = ("org:default",)) -> BrainGatewayCheckResponse`
  - `record_human_correction(pool: ConnectionCheckoutPool, req: BrainHumanCorrectionRequest, *, actor: str, trajectory_sink: TrajectorySink, access_scopes: Sequence[str] = ("org:default",)) -> BrainHumanCorrectionResponse`
  - FastAPI endpoints in `graphlode/brain/api.py` (`X-Graphlode-Internal-Token`, bounded `MAX_BRAIN_RPC_BYTES`):
    - `POST /rpc/v1/brain/gateway_check`
    - `POST /rpc/v1/brain/skills/upsert`
    - `POST /rpc/v1/brain/corrections`
    - Updated `POST /rpc/v1/brain/recommend` (Multi-LoRA `model_override=skill.lora_adapter_id`, `autonomy_tier`, `HardGateway` retry loop with `remaining_retries=0` fail-closed retry-regression guard, and `TrajectoryRecord.passed = bool(verify_resp.allowed and gateway_action == "ALLOW")`).

- [ ] **Step 1: Write failing tests in `tests/brain/test_skills_and_recommend.py`**

```python
def test_mine_auto_seeds_open_domain_draft_skills_and_respects_external_safe_and_approval_gates(db_pool): ...
def test_recommend_dispatches_skill_bound_lora_and_enforces_sidecar_esc11_boundary(api_client, db_pool): ...
def test_recommend_retry_handoff_regression_fails_closed_and_marks_trajectory_unpassed(db_pool, tmp_path): ...
def test_gateway_check_and_human_correction_trajectory_factory_end_to_end(api_client, db_pool, tmp_path): ...
```
Assert: mining a multi-department manufacturing graph auto-seeds `DRAFT` skills across all discovered `process_maps`, rule clusters, `skill_external_portal_privacy` (`is_external_safe=True`), and `skill_company_ops_analytics`; `dispatch_domain_skill` returns `None` while `DRAFT` (`include_draft=False`) and never returns `is_external_safe=False` when `caller_is_external=True`; approving a skill with `lora_adapter_id="lora_ops_sql_analytics"` and `autonomy_tier="BOUNDED_AUTO_EXECUTE"` passes `model_override="lora_ops_sql_analytics"` to `vllm_client` and stamps `autonomy_tier` + `active_model_id` on `BrainRecommendResponse`; posting `domain_skills` to `POST /rpc/v1/brain/ingest` (`GRAPHLODE_INGEST_SIDECAR_TOKEN`) is rejected (`422` `extra="forbid"`); retry-1 unverified handoff fails closed to `FORCED_VERIFIED_VERDICT` / `FORCED_HUMAN_ESCALATION` with `TrajectoryRecord.passed is False`; `POST /rpc/v1/brain/corrections` writes a `TrajectoryRecord` (`passed=True, committed=True`, `origin="HUMAN_CORRECTION"`, `was_false_hold=True`) and seals `audit_trail`.

- [ ] **Step 2: Run test to verify it fails**

Run: `/home/ubuntu/graphlode/.venv/bin/pytest tests/brain/test_skills_and_recommend.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `graphlode/brain/skills.py`, wire `miner.py`, and add runtime/API endpoints in `runtime.py` & `api.py`**

Ensure `BrainMineAndBacktestResult` includes `skills_seeded: int = 0` (backward-compatible default) so callers see how many `DRAFT` skills were seeded.

- [ ] **Step 4: Run all brain & API tests to verify Task 5 passes**

Run: `/home/ubuntu/graphlode/.venv/bin/pytest tests/brain/ -v`
Expected: PASS.

- [ ] **Step 5: Commit Task 5**

```bash
git add graphlode/brain/skills.py graphlode/brain/miner.py graphlode/brain/models.py graphlode/brain/runtime.py graphlode/brain/api.py tests/brain/test_skills_and_recommend.py
git commit -m "feat(brain): add open-domain whole-company skills, Multi-LoRA recommend, gateway_check, and correction sink"
```

---

### Task 6: `Screen D` Customer Validation Workbench — Versioned Skill Diff, Autonomy/LoRA Sign-Off & Diagnostic Exports

**Files:**
- Modify: `graphlode/workbench/service.py`
- Modify: `graphlode/workbench/api.py`
- Modify: `graphlode/workbench/templates.py`
- Modify: `graphlode/workbench/static/workbench.js` (if needed for skill decision/upsert/correction buttons under strict `script-src 'self'` CSP — zero inline JS!)
- Test: `tests/workbench/test_screen_d_domain_skills.py`

**Interfaces:**
- Consumes: Tasks 1 & 5.
- Produces:
  - `WorkbenchService.decide_brain_skill(...)`, `WorkbenchService.upsert_brain_skill(...)`, `WorkbenchService.record_brain_human_correction(...)`
  - Workbench RPC routes (`SDM_ADMIN` required, `AUDITOR` -> `403`, CSRF `X-Graphlode-Request: 1`, server-derived `actor`):
    - `POST /rpc/v1/workbench/tenants/{tenant_id}/brain/skills/{skill_id}/decision`
    - `POST /rpc/v1/workbench/tenants/{tenant_id}/brain/skills/upsert`
    - `POST /rpc/v1/workbench/tenants/{tenant_id}/brain/corrections`
  - Updated `Screen D` (`render_brain_page`), `render_brain_diagnostic_html`, and `render_brain_diagnostic_markdown` rendering Domain Skills (`version`, `status`, `autonomy_tier`, `lora_adapter_id`, `is_external_safe`, `parent_sha256` diff badge, and 4 sections) under `WORKBENCH_HTML_CSP` / `QBR_EXPORT_HTML_CSP`.

- [ ] **Step 1: Write failing Workbench RBAC, CSRF, CSP, diff-sign-off, and export tests in `tests/workbench/test_screen_d_domain_skills.py`**

```python
def test_screen_d_renders_domain_skills_diff_and_enforces_rbac_csrf_csp(wb_client, db_pool): ...
def test_screen_d_skill_approval_updates_skill_md_and_diagnostic_reports(wb_client, db_pool): ...
def test_workbench_human_correction_endpoint_appends_trajectory_and_audit(wb_client, db_pool): ...
```
Assert: `AUDITOR` receives `403` on skill decision/upsert/correction; missing `X-Graphlode-Request: 1` returns `403`; `SDM_ADMIN` approving `skill_X` sets `autonomy_tier` & `lora_adapter_id`, seals `audit_trail`, exposes the skill in `GET /workbench/tenants/{tenant_id}/brain/skill.md` and `diagnostic_report.{html,md}`, and `Screen D` HTML contains zero inline `<script>` / `onclick=` attributes (`WORKBENCH_HTML_CSP` preserved).

- [ ] **Step 2: Run test to verify it fails**

Run: `/home/ubuntu/graphlode/.venv/bin/pytest tests/workbench/test_screen_d_domain_skills.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `WorkbenchService` methods, FastAPI endpoints, Jinja2/HTML rendering, and external `workbench.js` handlers**

Keep all JS handlers strictly inside `graphlode/workbench/static/workbench.js` using `data-*` attributes so `WORKBENCH_HTML_CSP` (`script-src 'self'`) and `QBR_EXPORT_HTML_CSP` (`script-src 'none'`) stay 100% compliant.

- [ ] **Step 4: Run all Workbench tests to verify Task 6 passes**

Run: `/home/ubuntu/graphlode/.venv/bin/pytest tests/workbench/ -v`
Expected: PASS.

- [ ] **Step 5: Commit Task 6**

```bash
git add graphlode/workbench/ tests/workbench/test_screen_d_domain_skills.py
git commit -m "feat(workbench): add Screen D domain skills diff, autonomy/LoRA governance, and correction capture"
```

---

### Task 7: Offline Day-1 Bootstrap OPD & `Rollout OPD` Suite (`scripts/`), Joint `certify.py` Metrics, Governance Sync, EGM Goldfish Review & Git Push

**Files:**
- Create: `scripts/training/cross_tokenizer_guard.py`
- Create: `scripts/training/train_opd_reverse_kl.py`
- Modify: `scripts/training/train_coldstart_sft.py`
- Create: `scripts/training/evolve_domain_skills.py`
- Create: `scripts/training/synthesize_historical_tasks.py`
- Modify: `scripts/evals/certify.py`
- Modify: `pyproject.toml`, `AGENTS.md`, `docs/PRODUCT_INVARIANTS.md`, `docs/designs/SITEMAP.md`, `docs/designs/13_v2_2_hard_gateway_dynamic_skills_and_opd.md`
- Test: `tests/evals/test_v22_offline_opd_and_bootstrap.py`

**Interfaces:**
- Produces (strictly outside `packages = ["graphlode"]`):
  - `verify_exact_tokenizer_identity(teacher_tokenizer: Any, student_tokenizer: Any, *, teacher_dir: Path | None = None, student_dir: Path | None = None) -> dict[str, Any]` (`CrossTokenizerMismatchError` fail-closed helper in `cross_tokenizer_guard.py`)
  - `compute_topk_aggregated_reverse_kl_stdlib(...)`, `validate_topk_vs_full_vocab_kl_stdlib(...)`, `run_sft_initialized_rollout_opd(...)` (`--dry-run-cpu` supported in `train_opd_reverse_kl.py`)
  - `evolve_tenant_domain_skills(...)` (stdlib `VllmInferenceClient` 3-gate `Harness²` two-layer context evolver in `evolve_domain_skills.py`, zero `httpx` import: Gate 1 PII/ID redaction & `<= 4,000`-char budget, Gate 2 stateless Zero-Context Goldfish diff audit against `CUSTOMER_APPROVED` `mined_rules`, Gate 3 held-out breach-monotonicity probe + audit-only Layer-2 AST proposals)
  - `synthesize_tenant_bootstrap_tasks(pool: ConnectionCheckoutPool, tenant_id: str, *, out_dir: Path, train_ratio: float = 0.80, seed: int = 42, min_total_tasks: int = 200, offline_validator_gate: bool = True, teacher_model: str = "Qwen/Qwen3.5-397B-A17B") -> dict[str, Any]` in `synthesize_historical_tasks.py` (queries only `CUSTOMER_APPROVED` rules/handoff maps/skills, partitions connected Tier-1 entity components into `bootstrap_train.jsonl` and `bootstrap_cert_holdout.jsonl` with zero entity overlap across 6–15-hop DFSDT tasks, and configures `offline_validator_gate=True` so frontier same-tokenizer teacher rollouts `Qwen3.5-397B/122B/27B -> Qwen3.5-9B` enforce `SAVEPOINT` + `HardGateway` + Zero-Context Goldfish Validator offline before `Rollout OPD`)
  - Backward-compatible `false_hold: bool = False` & `human_review_minutes: float = 0.0` on `TaskTrialOutcome` + `recommend_autonomy_tier(metrics: ArmMetrics) -> BrainAutonomyTier` in `scripts/evals/certify.py`.

- [ ] **Step 1: Write failing CPU tests in `tests/evals/test_v22_offline_opd_and_bootstrap.py`**

```python
def test_cross_tokenizer_guard_accepts_identical_and_rejects_mismatched_vocab(): ...
def test_opd_reverse_kl_stdlib_matches_full_vocab_kl_and_dry_run_cpu(): ...
def test_evolve_domain_skills_three_gates_redact_pii_and_enforce_budget(): ...
def test_synthesize_historical_tasks_enforces_approved_only_and_zero_entity_overlap(db_pool, tmp_path): ...
def test_certify_computes_false_hold_rate_review_minutes_and_graduated_autonomy_tier(): ...
```

- [ ] **Step 2: Run test to verify it fails**

Run: `/home/ubuntu/graphlode/.venv/bin/pytest tests/evals/test_v22_offline_opd_and_bootstrap.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement the 4 `scripts/training/` modules, update `train_coldstart_sft.py` & `certify.py`, and sync `pyproject.toml` (`2.2.0`), `AGENTS.md`, `PRODUCT_INVARIANTS.md`, and `SITEMAP.md`**

Verify zero `scripts.*` files are included in `[tool.hatch.build.targets.wheel]` and `pyproject.toml` `dependencies` remains strictly the `7` hash-pinned runtime packages.

- [ ] **Step 4: Run full repository verification suite (`ruff`, `mypy --strict`, `pytest --cov >= 90.00%`, `verify_sbom.sh`) & parallel EGM Goldfish Audit (`egm-design`, `egm-codebase-details`, `egm-implementation-readiness`)**

Run:
```bash
/home/ubuntu/graphlode/.venv/bin/ruff check graphlode scripts tests && \
/home/ubuntu/graphlode/.venv/bin/ruff format --check graphlode scripts tests && \
/home/ubuntu/graphlode/.venv/bin/mypy --strict graphlode && \
/home/ubuntu/graphlode/.venv/bin/pytest --cov -q && \
./scripts/verify_sbom.sh
```
Expected: `0` lint/type errors, `>= 90.00%` combined branch coverage across all `graphlode.*` packages, `7 / 24` SBOM verified, and all EGM Goldfish findings remediated to `0` open `P0`/`P1` defects.

- [ ] **Step 5: Commit `v2.2.0` and push clean `main` to `https://github.com/robomonk/graphlode`**

```bash
git add scripts/ pyproject.toml AGENTS.md docs/ tests/evals/test_v22_offline_opd_and_bootstrap.py
git commit -m "feat(v2.2.0): add Rollout OPD, Day-1 historical bootstrap synthesizer, graduated autonomy, and Spec 13 docs"
git push origin main
```

---

### Task 8: Update `founder/idea.md` & `founder/CONTEXT.md` for 100% Sovereign Whole-Company Regulated Manufacturing

**Files:**
- Modify: `founder/idea.md`
- Modify: `founder/CONTEXT.md`

**Interfaces:**
- Consumes: Shipped `v2.2.0` capabilities (Tasks 1–7) and peer-review-reconciled Study A/B/C proof (`docs/EXPERIMENTS_AND_MODEL_BAKEOFF_LEDGER.md`).
- Produces: Canonical `founder/idea.md` and `founder/CONTEXT.md` ready for `founder-board`.

- [ ] **Step 1: Rewrite `founder/idea.md` and sync `founder/CONTEXT.md` §§1, 3, 4, 5**

Ensure `founder/idea.md` covers all required founder-board inputs with zero stale drift:
1. **What it is & 1-sentence pitch:** 100% Sovereign **Whole-Company Action & Control Layer** (`v2.2.0`, `7 / 24` hash-pinned permissive SBOM, pure-relational PG17 `graphlode_brain` `8` `FORCE RLS` tables + bounded GIN `tsvector`, `<0.02 ms` `SAVEPOINT` verifier, server-side `HardGateway`, `0.00 MB` external cloud egress — removing stale `Apache AGE + pgvector` wording).
2. **Who it is for (Focused Beachhead, Whole-Company Scope):** **Midmarket Regulated Manufacturing** (`50–1,000` staff, `A$30M–A$500M` revenue — `TGA`/`GMP` pharma & nutraceuticals, `ISO 13485` medtech, `DISP` defense/aerospace suppliers, specialty chemicals & precision industrial manufacturing, starting in **Australia/NZ** before UK/EU & GCC lookalikes), modeling **the entire company** across Engineering (`BOM`/`ECO`), Quality (`CAPA`/deviations), Production (`MRP`/batch), Procurement (`3-way match`/suppliers), Inventory, Finance, Commercial Quotes, Service, and External Portals (zero workflow cap).
3. **Interchangeable Sovereign Model Engine & Day-1 Single-24GB-GPU Economics:**
   - Day-1 zero-training open-weight support (`Qwen3.5-27B` / US-origin `Gemma-4-26B`), **plus** post-`Screen D` **Day-1 Historical Bootstrap OPD (`Qwen3.5-27B -> Qwen3.5-9B` + Skill-Bound Multi-LoRA specialists `lora_ops_sql_analytics` & `lora_process_approvals`)** fitting natively on a **single `24 GB` GPU (`NVIDIA L4`)** (`~A$25–A$45` one-time onboarding burst saving `~A$30K+/yr` in 24/7 GPU infra, `0.00 MB` cloud egress).
4. **Offer, Graduated Autonomy & Reframed Two-Loop Pricing:**
   - **14-Day Zero-Network `archive-pov` Sovereign Diagnostic (`A$7,500`, 100% credited to Month 1 + deliverable refund guarantee):** CPU-only offline ingestion & mining (`Days 1–4`), `Screen D` conflict sign-off (`Days 5–7`), optional Bootstrap `9B` Multi-LoRA compilation & [certify.py](file:///home/ubuntu/graphlode/scripts/evals/certify.py) scoring (`Days 8–14`), assigning every discovered workflow its certified **Graduated-Autonomy Tier** (`SHADOW_OBSERVE` -> `ASSISTED_APPROVAL` -> `BOUNDED_AUTO_EXECUTE`).
   - **Core Platform (`A$5,000/mo` single-site; `A$9,500–A$15,000/mo` multi-plant; optional `+A$1,500/mo` dedicated single-tenant `24 GB` `L4` enclave)** + **Quarterly Workflow Certification, Model-Upgrade & Trajectory Evolution Assurance (`A$7,500/quarter`):** Driven by the within-enclave **Trajectory Factory** (`HUMAN_CORRECTION` false-hold resolutions) and [certify.py](file:///home/ubuntu/graphlode/scripts/evals/certify.py).
5. **Reconciled Empirical Proof & Honest Unproven Gaps:** Study A (`-15.38 pp` safety `p_Holm = 7.23e-5`, `+6.84 pp` utility `p_Holm = 0.0098`, `100.0%` SAP P2P active & Locked Confirm `0` escapes), Study B (`Qwen3.5-9B` OPD `36.0% -> 45.8%` `pass^2`, `35.2s` p50, `98%/100%` ERP `0` escapes), Study C (`0` vs `6–24` cloud ERP escapes, `16.2×–186.8×` lower unit GPU compute, `0.00 MB` egress), plus honest `0` paying customers / pre-SOC 2 / pre-CREST status.

- [ ] **Step 2: Verify zero stale `Apache AGE + pgvector` or 5-vertical drift remains in `founder/idea.md` and commit**

```bash
git add founder/idea.md founder/CONTEXT.md
git commit -m "docs(founder): reframe idea.md and CONTEXT.md around Whole-Company Sovereign Action Layer for Regulated Manufacturing"
```

---

### Task 9: Re-Convene the Three-Member `founder-board`

**Files:**
- Create: `founder/board/brief.md`
- Modify: `founder/board/offers.md`, `founder/board/monopoly.md`, `founder/board/product.md`, `founder/board.md`

**Interfaces:**
- Follows `/home/ubuntu/.gemini/config/plugins/founder-skill/skills/founder-board/SKILL.md` and `/home/ubuntu/.gemini/config/plugins/founder-skill/skills/founder-board/lenses.md` verbatim.

- [ ] **Step 1: Write `founder/board/brief.md` from updated `founder/idea.md` (separating verified facts from unproven assumptions)**

- [ ] **Step 2: Dispatch 3 independent `self` subagents in parallel (one per lens: `offers`, `monopoly`, `product`)**

Each subagent reads **only** `founder/board/brief.md` and its assigned lens in `/home/ubuntu/.gemini/config/plugins/founder-skill/skills/founder-board/lenses.md` (never reading prior `founder/board/*.md` or sibling reviews, never speaking in first person as the framework author, using web search only to sanity-check market claims), writes its full evaluation + `1–10` score + top 3 fatal risks + `FUND` / `FUND IF` / `PASS` vote to `founder/board/{offers,monopoly,product}.md`.

- [ ] **Step 3: Compile `founder/board.md` preserving disagreements, commit & push, and report the new Board Verdict**

Synthesize the tally, shared risks, preserved disagreements, merged conditions checklist, and strongest business version into `founder/board.md`, commit & push to `origin/main`, and present the board verdict + single next recommended founder skill to the user.
