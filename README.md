# Graphlode

**Sovereign Executable Company Brain Platform & Double-Entry Conservation Ledger (`v2.1.0`)**

* **Legal Entity:** Huginn Pty Ltd (Australia) trading as **Graphlode**
* **Current Software Release:** `v2.1.0` (`tag: v2.1.0`, see [Dual-Versioning Guide](#dual-versioning-guide))
* **Governing Laws:** [AGENTS.md](./AGENTS.md) (`v5.0`) & [docs/PRODUCT_INVARIANTS.md](./docs/PRODUCT_INVARIANTS.md) (`v5.0`)

Graphlode installs inside a regulated enterprise's own VPC or air-gapped environment as a single-engine **PostgreSQL 17** (`Apache AGE v1.7.0` + `pgvector v0.8.0` + `btree_gist`) appliance. It ingests operational records, ERP handoffs, tickets, and policy documents into an additive **Two-Tier Hybrid Company Brain** (`graphlode_brain`), mines executable closed-AST `SAVEPOINT` policy predicates and operational process maps, surfaces prose-vs-data conflicts, historical drift, and field contradictions for explicit human sign-off in the **Customer Validation Workbench (`Screen D`)**, and enforces every AI agent or worker action through `<5 ms` rolled-back PostgreSQL `SAVEPOINT` checks (`0%` escaped illegal writes) with decoupled deterministic audit trails. Legacy `v0.2.1` External-Odoo commercial ledger, bilingual MSA/SOW reconciliation, internal-only `mail.mt_note` outbox, and 60-second undo remain preserved backward-compatibly in full.

---

## Architecture at a Glance

- **Single-Engine Database (`db-vlan` / `db-archive`):** One PostgreSQL 17 process co-locating three strictly isolated schemas (`15` DDL migrations + `7` checksummed repeatable `sql/functions/` modules):
  - **`graphlode_brain` (`v2.0.0`, `ESC-08` — `7` pure-relational `FORCE RLS` + `access_scope`-GUC tables):** Tier-1 deterministic graph & rules (`nodes`, `edges`, `process_maps`, `mined_rules`), Tier-2 unstructured evidence (`evidence_docs` with bounded GIN `tsvector`, fail-closed `is_internal_only BOOLEAN NOT NULL DEFAULT TRUE`), and server-sealed append-only per-tenant SHA-256 hash-chained `audit_trail` + `audit_checkpoints` (`ERRCODE = '55000'` immutability). Evaluated by closed-AST `70_company_brain_savepoint.sql` (`sp_verify_payload`, `sp_verify_data_access`, `sp_verify_workflow_transition`) with DB-verified internal-staff waivers and zero dynamic `EXECUTE`.
  - **`graphlode` (`v0.2.1` preserved — `7` `FORCE RLS` commercial core tables):** `tenants`, `agreements`, `work_events`, `capacity_allocations`, `domain_entities`, `conservation_ledger`, `tenant_sop_predicates` enforcing frozen `GL001`–`GL010` invariants, plus per-tenant Apache AGE graphs (`ag_<tenant_id>`) accessed exclusively through parameterized stored procedures owned by `graphlode_graph_writer`.
  - **`graphlode_ops` (`7` operational tables):** `outbox_queue`, `sync_cursors`, `triage_queue`, `chain_checkpoints`, `wb_revoked_sessions`, `wb_session_watermark`, `schema_functions`.
- **Company Brain Platform Services (`graphlode-app`):**
  - **Front-Door Miner & Backtester (`graphlode/brain/miner.py`, `savepoint.py`):** Mines `tiered_cap`, `collection_requires`, `collection_forbids_pair`, `collection_qty_cap`, `approval_gate`, `waiver_policy`, `access_scope_check`, and `workflow_stage_check` rules + empirical `STAGE_WORKFLOW` / `HANDOFF_ROUTING` / `APPROVAL_CHAIN` process maps strictly into `DRAFT`. Automatically flags `PROSE_VS_DATA_CONFLICT` (requiring explicit human resolution), hybrid `HIGH_HISTORICAL_DRIFT`, and `FIELD_CONTRADICTION` before live activation.
  - **Pre-Flight Policy Firewall & Runtime API (`graphlode/brain/api.py`, `runtime.py`):** `POST /rpc/v1/brain/ingest` (authenticated exclusively via dedicated `GRAPHLODE_INGEST_SIDECAR_TOKEN`, isolated from `GRAPHLODE_INTERNAL_RPC_TOKEN`), `POST /rpc/v1/brain/mine_and_backtest`, `POST /rpc/v1/brain/verify` (emitting Multi-Level SOP Trace Tags `LEVEL_1_POLICY_DOC` / `LEVEL_2_EMPIRICAL_RECONCILED` / `LEVEL_3_PROCESS_HANDOFF` into `TrajectorySink`), `POST /rpc/v1/brain/access_check`, `POST /rpc/v1/brain/retrieve`, `POST /rpc/v1/brain/route` (executing mined `process_maps`), `POST /rpc/v1/brain/recommend` (governed recommendation loop with parent-opportunity waiver evidence lookup), and auto-wired zero-I/O `odoo_projector.py` inside `IngestionCoordinator.ingest_bundle()`.
  - **Company-Brain-First Local Workbench (`Screen D` Primary + Legacy `Screens A / B / C`):** Primary **Screen D** (`/workbench/tenants/{tid}/brain`) for `SDM_ADMIN` sign-off (`DRAFT -> CUSTOMER_APPROVED | CUSTOMER_REJECTED`), mandatory conflict resolution, per-document Public vs. Internal-Only access toggles (`POST .../brain/docs/classification`), DB-backed `company_brain_skill.md` export (`GET .../brain/skill.md`), and standalone printable **Sovereign Process Diagnostic Reports** (`GET .../brain/diagnostic_report.{html,md}` under zero-JS `QBR_EXPORT_HTML_CSP` / sandboxed CSP), alongside read-only `AUDITOR` RBAC and legacy `v0.2.1` Screens A/B/C under `Legacy:` navigation links.
  - **Decoupled Reasoning Runtime (`graphlode/runtime/vllm_client.py`):** Default `Qwen/Qwen3-8B` with fail-closed `strip_thinking_for_user()` / `split_thinking_and_output()` stripping private `<think>` / `reasoning_content` (including nested/unclosed tags and JSON `\u003cthink\u003e` escapes) before any employee-facing output or external write.
  - **Offline Slow-Loop Training, Ablations & Quarterly Certification (`scripts/training/`, `scripts/evals/`):** Executed strictly outside the shipped Core wheel and Docker images (`ESC-10`): `AM-Distill` 3-gate trace hygiene (`hygiene_filter.py` consuming `TrajectorySink` JSONL + `rule_tags`), failed-`<TRY>` `-100` SFT masking (`sft_masking.py`), disjoint Arm 3a/3b `DFSDT` dataset builder (`build_datasets.py`), `GRPO` sequential milestone trainer (`grpo_core.py`, `train_grpo.py`, `train_qlora.py`), reproducible CPU & 16-arm GPU ablation runners (`run_cpu_ablations.py`, `run_gpu_spike_ablations.py`), and zero-regression certification gate (`certify.py`).
- **Role-Isolated Services & Zero-Trust Network Profiles:**
  - `sandbox-vlan` (`graphlode_app` only), `worker-vlan` (`graphlode-worker` + `graphlode-offboard`, `graphlode_control`), `sandbox-archive` (`network_mode: "none"` over `0770` `AF_UNIX` sockets for offline CPU diagnostics), and `migrator-archive` / `migrator-vlan` (`graphlode-migrate`).
  - Core [docker-compose.yml](./docker-compose.yml) enforces `internal: true` with zero host port bindings; [docker-compose.private-vlan.override.yml.example](./docker-compose.private-vlan.override.yml.example) layers customer-CA `sslmode=verify-full`, Caddy LAN TLS reverse proxy, and allowlisted VLAN egress.
- **Lean, Auditable SBOM (`7 / 24` Runtime Ceiling):** `7 / 24` top-level `==`-pinned runtime packages (`requirements.lock` installed with `--require-hashes --no-deps`), zero compilers or `git` in the final runtime stage, zero Odoo/GPLv3/AGPLv3/SSPL/fair-code packages, and a single codified `psycopg*` (`LGPL-3.0-only`) carve-out verified by [scripts/verify_sbom.sh](./scripts/verify_sbom.sh) (`0` fixable HIGH/CRITICAL CVEs).

---

## Day-1 Quickstart

### 1. Configure Fail-Closed Secrets (`.env`, mode `0600`)

```bash
cp .env.example .env
chmod 600 .env
# Generate distinct >= 32-byte CSPRNG values for every secret (or mount *_FILE secrets):
openssl rand -hex 32
```

Populate `POSTGRES_PASSWORD`, `GRAPHLODE_CONTROL_PASSWORD`, `GRAPHLODE_APP_PASSWORD`, `GRAPHLODE_INTERNAL_RPC_TOKEN`, `GRAPHLODE_INGEST_SIDECAR_TOKEN` (must be distinct from `GRAPHLODE_INTERNAL_RPC_TOKEN`), `GRAPHLODE_WORKBENCH_SESSION_SECRET`, and either `GRAPHLODE_WORKBENCH_OPERATORS_JSON` (named `SDM_ADMIN`/`AUDITOR` accounts) or `GRAPHLODE_WORKBENCH_ADMIN_PASSWORD`.

### 2. Build & Start (`archive-pov` — Offline CPU Diagnostic Mode)

```bash
docker compose --profile archive-pov build
docker compose --profile archive-pov up -d
docker compose --profile archive-pov ps
```

In `archive-pov`, `sandbox-archive` listens on Unix domain socket `/var/lib/graphlode/sandbox.sock` with zero network interfaces (`network_mode: "none"`) and runs 100% on CPU. Drop scrubbed archive bundles (produced on your jump-box via `python3 -I scripts/graphlode_scrub.py`) into `staging_archives/<tenant_id>/` or push normalized `CanonicalBrainIngestionBundle` batches via local sidecar ingest, then inspect mined rules, conflicts, and process maps on **Screen D** (`/workbench/tenants/<tenant_id>/brain`).

### 3. Build & Start (`private-vlan` — Production LAN Mode)

For live External-Odoo sync, opt-in sidecar ingestion, Node 2 `vLLM` (`Qwen/Qwen3-8B` / `Qwen3-32B`), and LAN HTTPS Workbench access, copy the official override template and follow [docs/OPERATIONS.md](./docs/OPERATIONS.md):

```bash
cp docker-compose.private-vlan.override.yml.example docker-compose.override.yml
# Place customer CA certs under ./certs/ and bind ingress-tls-vlan to Node 1's private VLAN IP
docker compose -f docker-compose.yml -f docker-compose.override.yml --profile private-vlan up -d
```

### 4. Local Developer & Verification Commands

```bash
# Lint, format, strict type-check, and full branch-coverage test suite (>=90% branch cov)
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/mypy graphlode scripts/_backup_verify_runtime.py scripts/graphlode_scrub.py scripts/evals/ scripts/training/
.venv/bin/pytest --cov=graphlode --cov-branch

# Optional external CRMArena-Pro regression & full CPU Company Brain ablation suite
# (third-party cc-by-nc-4.0 dataset kept strictly outside repo/Docker)
GRAPHLODE_CRMARENA_DB_PATH=/path/to/crmarenapro_b2b_data.db \
  .venv/bin/pytest -v --no-cov tests/brain/test_crmarena_regression_optional.py
.venv/bin/python scripts/evals/run_cpu_ablations.py \
  --crmarena-db /path/to/crmarenapro_b2b_data.db \
  --crmarena-tasks /path/to/tasks_b2b.json

# Stage/inspect all 16 prior GPU tau-bench spike ablation arms (3,650 episodes; --plan-only default)
.venv/bin/python scripts/evals/run_gpu_spike_ablations.py

# Container SBOM, CVE, toolchain, fail-closed auth (including sidecar token isolation) & network-profile gates
GRAPHLODE_VERSION=2.1.0 ./scripts/verify_sbom.sh

# Backup + Apache AGE OID-remap + graphlode_brain restore/offboard round-trip verification
./scripts/backup_restore_verify.sh --verify-roundtrip
```

---

## Constraint Error Matrix (`GL001`–`GL010`)

Every financial, graph, and policy invariant is enforced inside PostgreSQL triggers/functions and translated by [graphlode/db/errors.py](./graphlode/db/errors.py) into structured HTTP `400` responses:

| SQLSTATE | Python Exception | Enforced Invariant |
| :--- | :--- | :--- |
| `GL001` | `LedgerImbalanceError` | Double-entry conservation: `<2` legs, non-zero `SUM(debit_hours) - SUM(credit_hours)`, or non-zero economic imbalance within `tx_batch_id`. |
| `GL002` | `RulesetUnsignedError` | Out-of-scope variation settlement (`VARIATION_DRAFT_OR_APPROVED`) blocked until the governing agreement is `SDM_SIGNED_OFF` with matching `signed_terms_sha256`. |
| `GL003` | `ClearanceMismatchError` | Assigned engineer lacks tenant visibility, required security clearances, or `staff_role = 'ENGINEER'` authorization (`COMMERCIAL_APPROVER` cannot book labor). |
| `GL004` | `WaiverExpiredError` | Cited waiver or `chatter_promise` is superseded, outside `valid_window`, missing verified internal staff/commercial-approver provenance, or mismatched to `waived_clause_ref`. |
| `GL005` | `EntitlementMismatchError` | Event outside agreement validity window, non-positive/mismatched server-authoritative `economic_value`, cumulative settled hours exceeding `recorded_timesheet_hours`, or invalid `clause_role`/rate tier. |
| `GL006` | `BlockHoursExhaustedError` | Net `PREPAID_BLOCK_BURNDOWN` hours exceed `agreements.prepaid_hours_cap` (evaluated chronologically per `MONTHLY` or `AGREEMENT_TERM` cadence). |
| `GL007` | `TenantContextError` | Missing, malformed, or mismatched `graphlode.tenant_id` / `graphlode.access_scopes` GUC or invalid tenant slug / IANA timezone under `FORCE RLS`. |
| `GL008` | `CypherInjectionError` | Unsafe OpenCypher parameter, invalid graph label/edge allowlist, or unauthorized graph procedure invocation. |
| `GL009` | `PublicChatterLeakError` | Outbound Odoo `mail.message` attempted non-`mail.mt_note` subtype, `is_internal != true`, or any external/portal `partner_ids`. |
| `GL010` | `SopPolicyViolationError` | Violation of a closed-AST predicate (`tenant_sop_predicates` or `graphlode_brain.mined_rules`), direct insertion of `CUSTOMER_APPROVED` rules/processes bypassing sign-off, unresolved `PROSE_VS_DATA_CONFLICT` approval, or invalid closed-AST JSONB. |

---

## Glossary of Domain & Architecture Terms

| Term | Definition |
| :--- | :--- |
| **`access_scope`** | Regex-validated scope tag (`org:default`, `dept:<slug>`, etc.) stamped on every `graphlode_brain` row and enforced via `graphlode.access_scopes` GUC in `FORCE RLS`, with global `org:default` safety rules always unioned into `sp_verify_*`. |
| **AYCE** | *All-You-Can-Eat* fixed-fee monthly managed services contract (`archetype = 'AYCE'`). |
| **Column A / B1 / B2** | Dual-Column ROI Scorecard buckets: **Column A** (`HARD_EXTERNAL_CASH`), **Column B1** (`INTERCEPTED_SALARIED_HOURS`; covered routine delivery reported separately in `covered_delivery_salaried_memo_*`), **Column B2** (`QBR_GOODWILL_MEMO`). |
| **CUEC** | *Complementary User Entity Controls* — host/network/key-management responsibilities owned by the customer organization (see [docs/OPERATIONS.md](./docs/OPERATIONS.md)). |
| **DFSDT** | *Depth-First Search Decision Tree* — bounded speculative search + `<BACKTRACK>` trajectory executed over rolled-back PostgreSQL `SAVEPOINT`s and persisted to bounded `.jsonl` files via `TrajectorySink`. |
| **DISP / NCA ECC / NESA / CPS 230** | Regional sovereign security frameworks targeted by Graphlode deployments (Australia DISP & APRA CPS 230; Saudi NCA ECC / PDPL; UAE NESA / PDPL; UK FCA / EU DORA / NIS2). |
| **EGM** | *Elephant-Goldfish Model* — dual-role specification & runtime discipline separating context-heavy planners/authors (*Elephant*) from stateless, zero-history adversarial critics (*Goldfish*). |
| **Fast Loop / Slow Loop** | Two-speed architecture (`ESC-10`): **Fast Loop** (Day-1 zero-training open-weight reasoning + Two-Tier Hybrid Graph + `<5 ms` PostgreSQL `SAVEPOINT` firewall); **Slow Loop** (offline Quarterly Model Evolution & Certified Upgrade via `scripts/evals/certify.py`). |
| **`graphlode_brain`** | Pure-relational PG17 Two-Tier Hybrid Graph schema (`0015`) storing Tier-1 `nodes`/`edges`/`process_maps`/`mined_rules`, Tier-2 `evidence_docs`, and append-only SHA-256 `audit_trail` + `audit_checkpoints`. |
| **Harness²** | Two-layer deterministic rule compiler (Layer 1 `.md` skill projection + Layer 2 `DeclarativeRuleGuards` gated by `<50 ms` 50-ticket rolled-back SAVEPOINT probe). |
| **Planted-Oracle** | Deterministic 10-tenant / 300-ticket synthetic world ([tests/simulation/](./tests/simulation/)) verifying exact semantic, financial, and trajectory parity between live External-Odoo RPC and offline Archive Bundle pipelines. |
| **PoV** | *Proof of Value* — offline CPU diagnostic (`archive-pov`) proving mined rules, contradictions, and policy-firewall impact before live deployment. |
| **Screen A / B / C / D** | Local Workbench views: **Screen A** (Dual-Column ROI & QBR Scorecard), **Screen B** (Zero-SSH Onboarding, MSA/Rider/SOP Approval & `x_studio_*` Mapper), **Screen C** (Daily Batch Triage Queue & `[60-Second Undo Last Rule]`), **Screen D** (Company Brain Customer Validation Workbench: mined process maps, closed-AST rules, conflict/drift/contradiction alerts, Public vs. Internal-Only doc toggles, and `company_brain_skill.md` export). |
| **SDM** | *Service Delivery Manager / Operations Admin* — operator role (`SDM_ADMIN` mutating vs. read-only `AUDITOR`) signing off on agreements, mined Company Brain rules, and document visibility. |
| **vRack** | OVHcloud private Layer-2 VLAN isolating Node 1 (DB + App) and Node 2 (GPU `vLLM`) with zero public internet egress. |

---

## Dual-Versioning Guide

This repository uses two distinct version tracks on purpose:

1. **Software Release Version (`v2.1.0`):** Tracked in [pyproject.toml](./pyproject.toml), [graphlode/\_\_init\_\_.py](./graphlode/__init__.py), Docker image tags (`graphlode-db:2.1.0`, `graphlode-app:2.1.0`), and git tags (`v0.2.1` frozen baseline -> `v2.0.0` Sovereign Company Brain -> `v2.1.0` Runtime, Trace Tags & Offline Slow-Loop Pipeline).
2. **Governance & Founder Architecture Generation (`v5.0`):** Tracked in [AGENTS.md](./AGENTS.md), [docs/PRODUCT_INVARIANTS.md](./docs/PRODUCT_INVARIANTS.md), and [founder/](./founder/). Archived snapshots under `docs/archive/v4_0/` and `docs/archive/v4_2_founder/` are historical only and MUST NOT be used for active engineering or commercial decisions.

---

## Key Documentation Index

- [docs/OPERATIONS.md](./docs/OPERATIONS.md) — Production install, `private-vlan` TLS/egress override, `GRAPHLODE_INGEST_SIDECAR_TOKEN`, Screen D RBAC, upgrades, backup/restore DR runbook, secret rotation, offline certification (`certify.py`), offboarding, and CUEC matrix.
- [SITEMAP.md](./SITEMAP.md) & [docs/designs/SITEMAP.md](./docs/designs/SITEMAP.md) — Full repository & EGM design specification registry (`01`–`12`).
- [docs/designs/12_v2_1_company_brain_runtime_and_trace_pipeline.md](./docs/designs/12_v2_1_company_brain_runtime_and_trace_pipeline.md) — Formal specification for `v2.1.0` Company Brain Runtime (`/route`, `/recommend`, `/mine_and_backtest`), Multi-Level SOP Trace Tags, auto-wired Odoo projection, Company-Brain-first Workbench & Diagnostic Reports, and offline Slow-Loop training/ablation pipeline (`scripts/training/`, `scripts/evals/`).
- [docs/designs/11_v2_0_company_brain_platform.md](./docs/designs/11_v2_0_company_brain_platform.md) — Formal specification for `v2.0.0` Sovereign Company Brain Platform (`ESC-08`–`ESC-11`).
- [docs/designs/10_v0_2_0_sop_savepoint_and_commercial_engine.md](./docs/designs/10_v0_2_0_sop_savepoint_and_commercial_engine.md) — Formal specification for frozen `v0.2.1` SOP-SAVEPOINT, commercial engine, RBAC, and operational hardening.
- [docs/EXPERIMENTS_AND_MODEL_BAKEOFF_LEDGER.md](./docs/EXPERIMENTS_AND_MODEL_BAKEOFF_LEDGER.md) — Live empirical ledger for the 2025–2026 Open-Weight Teacher/Student Model Survey, Boutique Track A (`CRMArena-Pro`) + Track B (`BPI 2019/2020` SAP P2P) H100 scorecards (Arms 1–5 complete), and staged Arm 6 `Harness²` evolution.
- [founder/CONTEXT.md](./founder/CONTEXT.md) & [founder/roadmap.md](./founder/roadmap.md) — Active `v5.0` Two-Loop commercial strategy, `tau-bench` + `CRMArena-Pro` + Boutique ERP empirical proof, and execution roadmap.
