# Graphlode Milestone Report & Master Handoff Memory (`v0.1.0`)

* **Date:** December 10, 2026
* **Legal Entity:** Huginn Pty Ltd (Australia) trading as **Graphlode**
* **Milestone Reached:** Core Sovereign Appliance `v0.1.0` (`Modules 01–05` **100% Complete & Verified** on `main` at commit `69d4b81`)
* **Purpose of This Document:** Canonical cross-chat and cross-enclave memory anchor consolidating commercial positioning, technical invariants, exact repository state, commit lineage, verification metrics, and the active Multi-Enclave Foundry & 5-Arm Ablation roadmap targeting **YC Spring 2027**.

---

## 1. Strategic Context & Evolution (How We Got Here)

### 1.1 The Three-Pillar YC Thesis
Graphlode sits at the intersection of three Y Combinator RFS pillars where single-layer startups hit structural walls:
1. **AI-Native Service / Outcome Guarantee (Front Door):** Customers buy measurable margin and SLA recovery backed by a contractual **`3x` Hard-Recovery Guarantee**, not another DIY agent-builder seat.
2. **Company Brain (Operating System):** Graphlode captures the unwritten `20%` of operational exceptions buried across tickets, `mail.message` chatter, custom `x_studio_*` fields, and bilingual MSA/SOW PDFs into a bi-temporal knowledge graph (`Apache AGE` + `pgvector`) wired directly to a double-entry conservation ledger inside a single `PostgreSQL 17` instance.
3. **Own Your Intelligence & Air-Gapped Economy (Sovereignty & Margin Moat):** Deployed inside the customer's private VLAN / BYO-VPC (or completely disconnected `network_mode: "none"` Proof-of-Value enclave). Human-approved rules live as plain-text `.graphlode/skills/<tenant_id>/<rule_slug>.md` files, and verified `DFSDT` execution traces distill into local open-weight `QLoRA` adapters—eliminating cloud egress and expanding gross margins from `45–55%` toward `75–85%+`.

### 1.2 Empirically Validated Beachhead Refinement (`v4.2 / v4.3`)
Following bottom-up market, competitor, CFO, and 100-buyer panel validation (`98/100` buy intent; `20/20` CISOs; Board score `7.7/10` with 7 hard engineering gates in `founder/`):
* **Initial Vertical Wedge:** Mid-market **Managed Service Providers (`MSPs`) and Managed Security Service Providers (`MSSPs`)** running **External Odoo (`v16–v19+`)** across **Australia & New Zealand (`ANZ`)** and **UAE & Saudi Arabia (`GCC`)**, suffering All-You-Can-Eat (`AYCE`) scope leakage, unbilled after-hours/L3 variations, and SLA risk. *(Note: The canonical entity/ledger substrate remains PSA/ERP-agnostic so finance-close and `HaloPSA` adapters can mount cleanly post-Sprint 1.)*
* **Commercial Offer:** *The Sovereign Zero-Trust AYCE Margin & SLA Recovery Charter* — anchored at **`A$5,000/month`** (`BYO-VPC` / `private-vlan`), `76.5%` contribution margin, `7`-MSP break-even, paired with a **7-Day Disconnected Archive Proof-of-Value (`archive-pov`)** using `graphlode_scrub.py` and a **`3x` Hard-Recovery Guarantee** counting strictly `HARD_EXTERNAL_CASH` + payroll-valued `INTERCEPTED_SALARIED_HOURS` (`0.00` credit claimed for paper `QBR_GOODWILL_MEMO` items).
* **Zero Technician Disruption Law:** Zero customer-side Odoo `ir.ui.view` XML modules and zero endpoint browser extensions. Technicians stay inside standard External-Odoo internal chatter (`subtype_xmlid = 'mail.mt_note'`), while Service Delivery Managers (`SDMs`) and CFOs review exceptions and QBR packs in Graphlode's local SSR Workbench (`< 10 minutes/day`).

---

## 2. Locked Non-Negotiable Engineering Invariants (`AGENTS.md` v4.3)

Any future chat or coding session modifying `graphlode/` **MUST** preserve all seven laws:

1. **`5 / 24` Pinned Permissive Runtime SBOM:** `[project].dependencies` is locked at **5 `==`-pinned permissive packages** (`psycopg[binary]==3.3.9`, `pydantic==2.14.4`, `fastapi==0.165.2`, `uvicorn==0.56.0`, `pypdf==7.3.1`) under the `< 25` (`<= 24`) hard ceiling. Zero `AGPL`/`SSPL`/fair-code/`GPL`, zero `odoo*` imports inside the container, zero compiler/`git` binaries in `graphlode-app:latest`, and `0` fixable `HIGH`/`CRITICAL` CVEs (`scripts/verify_sbom.sh`).
2. **Single-Engine PostgreSQL 17 & Strict Table Discipline:** One `PostgreSQL 17` engine hosting `Apache AGE v1.7.0`, `pgvector v0.8.0`, and `btree_gist` in schema `extensions`. Schema `graphlode` holds **strictly 6 core tables** (`tenants`, `agreements`, `work_events`, `capacity_allocations`, `domain_entities`, `conservation_ledger` + migration ledger `schema_migrations`), and schema `graphlode_ops` holds **strictly 3 operational tables** (`outbox_queue`, `sync_cursors`, `triage_queue`) across 4 least-privilege roles (`graphlode_migrator`, `graphlode_owner`, `graphlode_control`, `graphlode_app`).
3. **`FORCE ROW LEVEL SECURITY` & Per-Tenant `ag_<tenant_id>` Graph Isolation:** Every tenant table enforces `ENABLE` + `FORCE ROW LEVEL SECURITY` (`GL007` when `graphlode.tenant_id` is unset/invalid) and `$1`-parameterized OpenCypher execution via `graphlode.exec_cypher` (`GL008`). `graphlode_ops.list_tenant_directory()` (`0009`) exposes non-sensitive directory metadata + RLS-bound badge counts without relaxing `FORCE RLS` on direct `graphlode_app` queries.
4. **Conservation Physics (`GL001`–`GL009`) & Cryptographic Chain:**
   * `GL001` (`LedgerImbalanceError`): Double-entry `SUM(debit_hours) == SUM(credit_hours)` per `tx_batch_id`.
   * `GL002` (`RulesetUnsignedError`): `VARIATION_DRAFT_OR_APPROVED` requires `agreements.ruleset_status = 'SDM_SIGNED_OFF'`.
   * `GL003` (`ClearanceMismatchError`): Engineer must be tenant-authorized and hold `tenants.required_clearances` (`DISP`, `NESA`, `NCA ECC`, `CPS 230`).
   * `GL004` (`WaiverExpiredError`): Waivers/promises must be active, in-window, and authored by internal staff (`author_is_internal_staff == true`).
   * `GL005` (`EntitlementMismatchError`): Provenance allowlisted strictly to active in-window `('contract_clause', 'waiver', 'chatter_promise', 'rule_revision', 'rule_undo_receipt')`.
   * `GL006` (`BlockHoursExhaustedError`): Net `PREPAID_BLOCK_BURNDOWN` cannot exceed `agreements.prepaid_hours_cap`.
   * `GL007` (`TenantContextError`) & `GL008` (`CypherInjectionError`): Tenant slug & parameterized Cypher enforcement.
   * `GL009` (`PublicChatterLeakError`): Outbound notes locked to `subtype_xmlid = 'mail.mt_note'`, `is_internal = true`, `recipient_partner_ids = '{}'`, `email_to IS NULL`.
5. **Zero-DB-Lock Inference & `< 150 ms` Restore-First Fast Cards:** P1/P2 incidents bypass LLM chat completely (`FastCardService`, `50 ms` embedding cap + `< 5 ms` CPU CI/lexical fallback, read-only `authoritative_sla_due_at`). P3/P4 and post-incident P1/P2 settlements release all `ConnectionCheckoutPool` sessions during `vLLM` calls, strip *Elephant* CoT before fail-closed *Goldfish* `<VERIFY>`, and re-verify `GL003`-safe `unsettled_by_engineer` under an explicit advisory-locked commit transaction.
6. **Bounded 2-Layer `Harness²` (`0` `exec()`/`eval()`) & `[60-Second Undo Last Rule]`:** Rules compile strictly to Layer-1 `.md` `CandidateRuleSpec` skills + Layer-2 `DeclarativeRuleGuards` (`min_hours`, `max_hours`, `excluded_ci_tags`, `agreement_archetypes`), gated by `< 50 ms` 50-ticket `BehavioralProbeRunner` (`previously_approved_broken == 0`) + *Goldfish* diff audit, and remain reversible via `[60-Second Undo Last Rule]` whole-batch credit reversals.
7. **Dual Network Profiles:** `archive-pov` runs under Docker `network_mode: "none"` over `AF_UNIX` sockets (`0` external interfaces, `0` `GRAPHLODE_VLLM_*` / `GRAPHLODE_ODOO_*` vars); `private-vlan` runs under `internal: true` with `0` host port bindings and DNS-pinned, IPv6-unwrapped, zero-redirect SSRF guards.

---

## 3. Completed `v0.1.0` Build Ledger (`Modules 01–05` at `69d4b81`)

### 3.1 Module-by-Module Commit Lineage

| Module & Approved Design Doc | Implementation Commits | Key Deliverables & SQL Migrations |
| :--- | :--- | :--- |
| **`01`: Substrate & Ledger**<br>`docs/designs/01_substrate_and_ledger.md` | `d2f661a..08e624f` | `0001`–`0005` SQL migrations; 6-table `graphlode` core; 4-role model; per-tenant `ag_<tenant_id>` graphs; `GL001`–`GL008` triggers; SHA-256 `verify_chain_integrity`; ANZ/UAE/KSA `STABLE` work calendars; `psycopg3` migrator; Docker profiles. |
| **`02`: Savepoint Sandbox & Undo**<br>`docs/designs/02_savepoint_sandbox_and_undo.md` | `cb08e80..7fa0bcb` | `0006_outbox_and_undo.sql`; `<1 ms` `SAVEPOINT` `SandboxEngine.dry_run`; `<50 ms` 50-ticket `BehavioralProbeRunner`; `.graphlode/skills/` `SkillProjectionStore`; `RuleUndoOrchestrator` (`[60-Second Undo]`); `OutboxWorker` (`GL009`); `.jsonl` `TrajectorySink`. |
| **`03`: Odoo Adapter & Scrubber**<br>`docs/designs/03_odoo_adapter_and_scrubber.md` | `2573dd9..9a87fcb` | `0007_sync_cursors.sql`; dual-protocol `ExternalOdooAdapter` (`16–18` `/jsonrpc` + `19+` `/json/2`) & SSRF-pinned `ExternalOdooRpcTransport`; `O_NOFOLLOW` `ArchiveBundleAdapter`; `Lam-Alef`-safe `BilingualMsaParser` (`pypdf==7.3.1`); stdlib `-I` `scripts/graphlode_scrub.py`; 10-tenant / 300-ticket `world_gen.py` Planted-Oracle parity suite. |
| **`04`: Runtime EGM & Fast Cards**<br>`docs/designs/04_runtime_egm_and_fast_cards.md` (`fd7b871`) | `70ad09d` (P1)<br>`242f2d5` (P2)<br>`3d09eff` (P3)<br>`531357e` (P4) | `0008_triage_queue.sql` (`graphlode_ops.triage_queue` + tightened `GL004`/`GL005` provenance kernel); stdlib SSRF/UDS `vllm_client.py`; `<150 ms` chat-free `FastCardService`; zero-lock `EgmRuntimeEngine` (`&`/`<`/`>` prompt-fence escaping); shared Layer-2 `DeclarativeRuleGuards` + `Harness2Compiler`; non-deadlocking `/rpc/v1/runtime/*` router. |
| **`05`: SDM Workbench & Dual Scorecard**<br>`docs/designs/05_workbench_and_dual_scorecard.md` (`09e3b52`) | `8c21b9b` (P1)<br>`c61a86a` (P2)<br>`aba2cc8` (P3)<br>`69d4b81` (P4) | `0009_workbench_directory.sql` (single-call 11-column `list_tenant_directory()`); sparse/merge-dedup `ingestion_diagnostic_report`; event-anchored undo-safe `ScorecardService` (Column A vs. B1/B2 `3x` guarantee math + `.html`/`.json` QBR packs); Zero-SSH Screen B rider/clause-override & `GL002` sign-off; zero-lock `ProcessDiscoveryMiner`; CSP-locked SSR HTML + stateless HMAC cookie/`X-Graphlode-Request: 1` CSRF `/workbench/*` & `/rpc/v1/workbench/*`. |

### 3.2 Final Full-Appliance Verification Metrics (at `69d4b81`)
* **Test Suite:** **`91 / 91` tests passing** (`tests/db`, `tests/sandbox`, `tests/adapters`, `tests/simulation`, `tests/runtime`, `tests/workbench`, including `Hypothesis` property & `HTMLParser` XSS suites and the 10-tenant / 300-ticket `world_gen.py` full lifecycle).
* **Combined Branch Coverage:** **`90.53%`** across `graphlode.{db,sandbox,adapters,runtime,workbench}` (`>= 90.0%` gate).
* **Static Analysis & Typing:** `ruff check` and `mypy --strict` across **`67` source files** — **`0` warnings, `0` errors**; `python3 -I scripts/graphlode_scrub.py --help` verified stdlib-isolated.
* **Backup & Restore Round-Trip:** `./scripts/backup_restore_verify.sh --verify-roundtrip` — **PASSED** across all **`9` SQL migrations**, `Apache AGE` Cypher graphs, `pgvector` HNSW indexes, `.md` skills, `triage_queue`, and `list_tenant_directory()` `FORCE RLS` `(0,)` non-bypass.
* **Container SBOM, CVE & Static Assets:** `./scripts/verify_sbom.sh` — **PASSED** (`5 / 24` runtime packages, `0` compiler/`git` binaries, `0` fixable `HIGH`/`CRITICAL` CVEs, `['workbench.css', 'workbench.js']` verified in built wheel, healthy `archive-pov` UDS + `private-vlan` internal HTTP probes).

---

## 4. Active Next Milestone: Multi-Enclave Foundry & 5-Arm Ablation Study

With the deterministic substrate and operator appliance complete on **Enclave B (`lode-dev` / Gemini)**, execution moves to **empirical AI validation, open-weight distillation, and double-blind red-teaming** across four isolated VPS enclaves (detailed in `docs/MULTI_ENCLAVE_FOUNDRY_AND_PROVING_GROUND.md` and `docs/FOUNDRY_EXPERIMENTATION_AND_ABLATION_PLAN.md`):

1. **Enclave B (`lode-dev` — Gemini):** Tag `v0.1.0` at `69d4b81` and export `graphlode-v0.1.0-release.tar.gz` + `SHA256SUMS`. Only accepts scrubbed `DEFECT-YYYY-NNN.md` tickets going forward.
2. **Enclave A (`worldgen-vps` — Kimi + ChatGPT under EGM):** Clean-room Synthetic MSP Customer Factory with **zero** Graphlode code visibility. Generates unseen 90-day ANZ & GCC External-Odoo `16–19` raw exports + dirty bilingual PDFs/riders + prompt-injection traps + detached `sealed_oracle.json` ($D_{\text{test}}$ only — never used for weight training).
3. **Enclave D (`gpu-foundry-vps` — Open-Weight GPU Node):** Serves `Qwen/Qwen2.5-14B-Instruct-AWQ` (`0.72` VRAM) + `BAAI/bge-m3` (`0.15` VRAM) via `vLLM` over private VLAN, generates clean open-weight $D_{\text{train}}$ trajectories (`5,000` episodes, `100%` `Apache-2.0`/`MIT` lineage), and runs `Unsloth`/`TRL` `DFSDT` `QLoRA`, Golden-Path SFT, `DPO`, and `GRPO` (`SAVEPOINT` verifiable-reward RL) training.
4. **Enclave C (`msp-foundry-vps` — Claude in Antigravity IDE under EGM):** Operates both as the **Skeptical MSP Buyer Persona** (CISO SBOM/canary/security audit, SDM `<10-min` onboarding/triage trial, CFO QBR `3x` guarantee audit) against black-box `v0.1.0` **and** authors the isolated `foundry/` Python package (`foundry/pyproject.toml`, zero SBOM impact on `graphlode-app`) to run the **5-Arm Ablation Study** and score against `sealed_oracle.json`.

---

## 5. Quick-Start Context Prompt for Any New Chat Session

Copy and paste the block below when opening a fresh chat session on **Enclave B (`lode-dev`)**:

> *"Read `AGENTS.md`, `docs/PRODUCT_INVARIANTS.md`, `docs/MILESTONE_REPORT_V0_1_0_MASTER_MEMORY.md`, and `docs/MULTI_ENCLAVE_FOUNDRY_AND_PROVING_GROUND.md` first. Graphlode `v0.1.0` (Modules `01`–`05`, commit `69d4b81`, `9` SQL migrations, `5 / 24` pinned runtime SBOM packages, `91 / 91` tests at `90.53%` branch coverage) is complete and verified. Preserve all `GL001`–`GL009`, `FORCE RLS`, 6-table `graphlode` / 3-table `graphlode_ops`, and `< 25`-package SBOM invariants under EGM governance."*
