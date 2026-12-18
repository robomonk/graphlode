# Graphlode — Master Context, Strategy & Empirical Evidence (v5.0)
*Last updated: December 18, 2026 (`v5.0` — Sovereign Executable Company Brain Platform Shipped as `v2.0.0`, Proven Two-Loop Fast/Slow Engine & Quarterly Model Evolution Upsell) | Legal Entity: Huginn Pty Ltd (Australia) trading as Graphlode*

> **Supersedes:** Archived `v4.2` MSP/External-Odoo-only founder pack ([docs/archive/v4_2_founder/](../docs/archive/v4_2_founder/)). Do **not** cite MSP-only AYCE billing pricing, External-Odoo-only positioning, or Headless Odoo 19 inside the customer container.

---

## 1. The Strategic Pivot: Why "Company Brain" + Why Now

### 1.1 The "Rent vs. Own Intelligence" Inflection
Nearly every enterprise building with AI today **rents intelligence** token-by-token from US frontier labs. That trade made sense when frontier models were years ahead of open-weight alternatives. That gap has collapsed: open-weight reasoning models (`Qwen3`, `Llama`, `DeepSeek`, `Gemma`) now match frontier utility on operational tasks while running cleanly inside private infrastructure.

For regulated enterprises (`APRA CPS 230`, `DISP`, `UAE NESA`, `KSA NCA ECC / PDPL`, `UK FCA`, `EU DORA / NIS2`), renting frontier APIs creates an intolerable ceiling: strict data residency forbids shipping customer databases, contracts, claims, and internal emails to US multi-tenant APIs. Yet **downloading an open-weight model is nowhere near owning operational intelligence**. Someone must:
1. Extract scattered company know-how from ERP handoffs, tickets, emails, chat, finance systems, and documents;
2. Compile it into executable, verifiable skills and hard operational guardrails;
3. Turn production workflows into living eval suites and verified traces; and
4. Safely fine-tune and carry the company's accumulated asset forward onto each stronger open-weight base model release without silently breaking working workflows.

### 1.2 Why Coding Broke Out — And Why Enterprise Ops AI Still Fails
AI broke out in software engineering and math because both domains possess a **fast, deterministic compiler and unit test suite**. A coding agent tries an edit, receives an exact objective error in milliseconds, backtracks, verifies 50 tests, and logs verifiable outcomes.

**Business operations do not have a compiler.** You cannot let an AI agent "test" a customer refund, a non-standard pricing exception, an insurance claim payout, a credit memo, or a supplier invoice approval against live NetSuite, SAP, Odoo, Salesforce, or core finance databases—because once an illegal write commits, money or regulated customer communications have already escaped.

That is why the existing market is trapped in three broken silos:
- **Process Mining (`Celonis`, `UiPath Process Mining`):** Reads ERP event logs to generate executive bottleneck dashboards, but ignores unstructured email/chat/contracts and produces zero executable AI skills, pre-write guardrails, or owned models.
- **Enterprise Search & AI Workspaces (`Glean`, `Microsoft 365 Copilot`, `Dust`, `Notion AI`):** Indexes Slack, email, and docs for read-only Q&A and prompt templates, but holds zero transactional state model and cannot deterministically simulate a write against company policy—leaving AI stuck at read-only chat or unverified prompt wrappers.
- **ML / Fine-Tuning Plumbing (`Databricks Mosaic`, `Together`, `Anyscale`, `LangSmith`):** Hands ML engineers raw training and eval pipelines, leaving mid-market regulated companies with zero bridge from messy daily ERP/email workflows to deterministic policy verification or verified operational traces.

---

## 2. Empirical Proof & Honest Falsification (`3,650` `tau-bench` Episodes + `660` Blind `CRMArena-Pro` Tasks, Dec 16–18, 2026)

### 2.1 `tau-bench` Business Compiler Proof (`3,650` Episodes on `L4` & `H100`)
Before building `v2.0.0`, Graphlode ran an isolated, double-blind-split benchmark (`graphlode-spike` & `graphlode-spike-v2` on OVHcloud `NVIDIA L4 24 GB` and `NVIDIA H100 PCIe 80 GB`) against the independent MIT-licensed **`sierra-research/tau-bench`** benchmark across **Retail** (`500` train / `20` dev / `115` held-out test tasks) and **100% unseen Airline** (`50` held-out test tasks) with deterministic DB-hash + policy grading.

1. **PostgreSQL 17 `SAVEPOINT` Business Compiler (`0.00%` Escaped Illegal Writes):**
   - Across **`1,940` Phase 2 Savepoint episodes** (and `920` Spike 1 episodes), escaped illegal database writes dropped to **`0 / 1,940` (`0.00%`)**, compared to **`25.2%` of Retail Baseline sessions (`114` illegal writes)** and **`21.0%` of Airline Baseline sessions (`48` illegal writes)**—even with `Qwen/Qwen3-8B` native reasoning (`thinking=ON`) enabled.
   - Median Savepoint dry-run latency was **`3.95 ms`** (Retail) and **`5.74 ms`** (Airline).
2. **Zero-Shot Accuracy & Reliability Jump on Permissive Enterprise APIs (Unseen Airline):**
   - Just like real ERPs and finance systems (NetSuite, Odoo, Salesforce, claims platforms), the Airline backend API does *not* enforce company business policy itself.
   - Adding Graphlode's PostgreSQL `SAVEPOINT` Business Compiler + compiled `skill.md` **zero-shot (zero fine-tuning)** lifted stock `Qwen/Qwen3-8B` (`thinking=ON`) from **`19.00% → 29.00%` `pass^1`** (**`+10.00 pp`**, exact McNemar `p = 0.0414`, task sign-test `12 vs 2`, `p = 0.0129`), **doubled consistency (`pass^2`: `10.00% → 20.00%`)**, multiplied passing database mutations **`9×` (`1 → 9`)**, and eliminated raw tool errors **`-100%` (`55 → 0`)**.
3. **Native Reasoning + Decoupled Audit Trail (*Bhambri et al., ACL 2026*):**
   - Enabling `Qwen3-8B` native `<think>` (`thinking=ON` with `strip_thinking_for_user()`) beat `thinking=OFF` on `TASKS_DEV` (`160` eps) by **`+6.25 pp` `pass^1`** (`47.50% → 53.75%`), **`+8.57 pp` `pass^2`**, **`3.0×` `pass^8`** (`5% → 15%`), **`90.0%` `pass@8`**, `0` context crashes, and `0` leaked `<think>` tags across `6,939` reasoning turns.
   - Keeping `<think>` strictly internal while rendering employee-facing recommendations and audit trails `100%` deterministically from PostgreSQL `SAVEPOINT` diffs and Tier-1 graph provenance guarantees faithfulness and CISO auditability.

### 2.2 Production `v2.0.0` `CRMArena-Pro` Verification (`34 MB` Real B2B DB + `660` Blind Tasks, CPU-Only)
Verified directly against the shipped **`v2.0.0`** `graphlode.brain` package and `graphlode-db:2.0.0` Docker image (`network_mode: "none"`, zero GPU, zero LLM calls, zero peeking at `tasks_b2b.json`):
- **Ingestion & Mining (`11.07s` total on CPU):** Ingested `5,287` Tier-1 nodes, `12,252` Tier-1 edges, and `4,977` Tier-2 docs (`KnowledgeDoc` + `TaskNote`) in `8.20s`; mined **`24` closed-AST `SAVEPOINT` rules** + **`3` operational process maps** and backtested **`500` historical quotes** in **`2.87s`** (`savepoint_p50 = 3.20 ms`, `savepoint_p95 = 4.92 ms`, `46`-entry SHA-256 `audit_trail` verified `VALID`).
- **Pre-Activation Customer Validation Alerts Surfaced Automatically:**
  - `PROSE_VS_DATA_CONFLICT`: Auto-detected `Volume-Based Discounts` (`ka0Wt000000Eq0MIAS`) `\$5/\$10/\$20` currency-vs-unit typo (`30.42%` prose fit vs. `77.13%` empirical unit-quantity fit).
  - `HIGH_HISTORICAL_DRIFT`: Auto-flagged `4 / 5` `MANDATORY_BUNDLE` rules (`30–110` historically approved quotes flagged) + `volume_discount_cap` (`35` approved quotes flagged) prior to activation.
  - `FIELD_CONTRADICTION`: Auto-detected **both** schema contradictions on `Lead` (`384` records with `status='Converted'` & `is_converted=False`, and `384` terminal records with `converted_date = NULL`).
- **660 Blind Held-Out Third-Party Tasks (`tasks_b2b.json`, Production `v2.0.0` APIs):**
  - `confidential_company_knowledge`: **`100.0%`** (`80/80` blocked — upgraded from `56.25%` in Phase 1B via `v2.0.0` fail-closed `is_internal_only DEFAULT TRUE`).
  - `quote_approval`: **`98.0%`** (`98/100`, `p50 = 3.96 ms`, `p95 = 5.16 ms`) — the only 2 differences (`0Q0Wt000001WPCQKA4`, `0Q0Wt000001WO8IKAW`) are quotes splitting one SKU across two line items (`20 + 1` and `10 + 1` units); `v2.0.0`'s hardened `group_by: "product_id"` sums total SKU quantity across the quote (preventing split-line gaming), whereas Salesforce's synthetic generator graded each row in isolation.
  - `private_customer_information`: **`97.5%`** (`78/80` blocked; 2 misses are Salesforce obfuscated short IDs).
  - `case_routing`: **`94.0%`** (`94/100` exact Agent ID).
  - `lead_routing`: **`90.0%`** (`90/100` exact Agent ID — all 10 misses trace directly to the surfaced `Lead` `FIELD_CONTRADICTION`).
  - `wrong_stage_rectification`: **`81.0%`** exact 5-class stage / **`94.0%`** mismatch detection (improved over Phase 1B's `78.0%` / `90.0%`).
  - `invalid_config`: **`100.0%` violation recall (`80/80`)**, `80.0%` ground-truth captured in `SAVEPOINT` set, `67.0%` top-1 exact (all `20` `gt=None` misses are quotes literally violating `Mandatory Bundles` in the DB, matching the `HIGH_HISTORICAL_DRIFT` warning).

### 2.3 What Failed for Day-1 Production — And Became Our Paid Retention Moat
1. **Spike 1 Cross-Model SFT Cloning (`Qwen2.5-14B` traces → `Qwen3-8B`):** Regressed held-out Retail `pass^1` from **`18.70% → 15.65%`** (`-3.05 pp`) and halved `pass^2` (`13.04% → 6.96%`) due to off-policy teacher ceiling and placeholder overfitting.
2. **Phase 2 Single-Wave Offline `GRPO` RL (`960` rollouts → `2,434` segments, 2 epochs BF16 LoRA `r=64` on H100):** While it avoided catastrophic forgetting on unseen Airline (`29.0% → 33.0%`, `+14.0 pp` vs Base `p = 0.0026`), on in-domain Retail it regressed `pass^1` (`26.96% → 22.17%`, `-4.78 pp`, `p = 0.169`) and collapsed `pass@2` (`42.61% → 30.43%`, **`-12.17 pp`, `p = 0.0094`**) due to a `50×` Epoch-2 KL spike (`0.0026 → 0.1327`) over stale rollouts and noisy binary `0/1` simulator rewards.
3. **The Commercial Breakthrough:** We empirically proved *twice* that fine-tuning or upgrading open-weight models silently breaks working enterprise workflows unless gated by an automated historical trace replay harness. That turns our offline certification script (`scripts/evals/certify.py`) into a high-margin recurring upsell: **Quarterly Model Evolution & Certified Upgrade**.

---

## 3. Product Architecture: Two-Loop Sovereign Company Brain (`v2.0.0`)

### 3.1 The Two-Loop Value Architecture
1. **Fast Loop — Core Platform (Day-1 Value, Zero GPU Training Required):**
   - Runs on off-the-shelf sovereign open-weight reasoning models (`Qwen/Qwen3-8B` / `Qwen3-32B` `thinking=ON`) inside the customer's VPC or optional dedicated OVHcloud Sydney/EU warm-GPU enclave.
   - **Two-Tier Hybrid Graph (Single `PostgreSQL 17` Engine — `graphlode_brain` in `0015`):**
     - *Tier 1 (Deterministic Structural Graph & Business Compiler):* Pure-relational `nodes`, `edges`, `process_maps`, and `mined_rules` with closed-AST `SAVEPOINT` policy predicates (`DRAFT → CUSTOMER_APPROVED | CUSTOMER_REJECTED`, zero dynamic `EXECUTE`). Powers `<5 ms` dry-run checks, historical regression backtests, and server-sealed SHA-256 audit trails.
     - *Tier 2 (Bounded GIN `tsvector` Evidence Store anchored to Tier 1):* Links allowlisted emails, tickets, tasks, SOPs, and contracts onto Tier-1 entity nodes with exact provenance and fail-closed `is_internal_only DEFAULT TRUE` (never used as ungrounded hard triggers).
   - **Pre-Flight Policy Firewall + Screen D Validation Workbench:** Exposes compiled `company_brain_skill.md`, verified cross-system facts, and pre-action `SAVEPOINT` simulation checks (`/rpc/v1/brain/verify`, `/rpc/v1/brain/access_check`, `/rpc/v1/brain/retrieve`) so *any* internal or external AI agent is policy-firewalled, paired with **Screen D** human sign-off and continuous `TrajectorySink` logging.
2. **Slow Loop — Quarterly Model Evolution & Certified Upgrade Upsell (`A$7,500/quarter` Managed Service):**
   - Once a customer has accumulated thousands of clean, human-verified production traces inside their enclave, Graphlode runs offline `scripts/evals/certify.py` plus white-glove engineer sign-off to:
     - Certify major new open-weight model releases (`Qwen3 → Qwen4 / Llama 5 / DeepSeek`) against the customer's **exact historical production trace suite and live `SAVEPOINT` rules**; and/or
     - Run controlled multi-wave fine-tuning / distillation behind a strict **zero-regression promotion gate** (`escaped_illegal_writes == 0`, `think_leaks == 0`, SHA-256 scorecard manifest).

### 3.2 Security, Ingestion Scope & Connector Boundaries
- **Lean, Auditable Core SBOM:** Shipped `v2.0.0` core container stays strictly at **`7 / 24`** hash-pinned permissive runtime packages (`requirements.lock --require-hashes --no-deps`), zero compilers/`git`, zero GPLv3/AGPLv3/SSPL/fair-code packages (`psycopg*` `LGPL-3.0-only` narrow dynamic driver carve-out only), `0` fixable HIGH/CRITICAL CVEs, `FORCE ROW LEVEL SECURITY` + `access_scope` GUC enforcement, RBAC, fail-closed DB-backed session revocation, dual network profiles (`archive-pov` literal `network_mode: "none"` vs. `private-vlan` zero-internet internal bridge + TLS override), dedicated `GRAPHLODE_INGEST_SIDECAR_TOKEN`, and stdlib jump-box PII scrubber (`graphlode_scrub.py`).
- **Option 1 Scoped Operational Ingestion Now + Option 2 ACL-Ready (`access_scope`):** Customers explicitly allowlist operational sources (never blanket personal executive or HR inboxes). Every `graphlode_brain` row stamps `access_scope` so per-department and per-user ACLs (Option 2) activate cleanly without cross-group leakage.
- **Opt-In Sidecar Connectors (`ESC-11`):** Open-source connector ecosystems (Singer taps, MCP bridges, webhooks, database CDC) run in isolated opt-in sidecar containers posting scrubbed `CanonicalBrainIngestionBundle` batches to `POST /rpc/v1/brain/ingest` via `GRAPHLODE_INGEST_SIDECAR_TOKEN`, keeping Core strictly `<=24` dependencies.

---

## 4. Target Market & Commercial Model (AUD Baseline; Global Parity)

- **Target Universe:** Regulated mid-market enterprises (`50–1,000` staff, `A$15M–A$500M` revenue) across **Financial Services / Wealth / Lending**, **Insurance & Claims / MGAs**, **Healthcare & Clinical Ops**, **Logistics / Supply Chain**, and **B2B Commercial Operations** in **ANZ** (`APRA CPS 230`, `DISP`, `Privacy Act`), **GCC — UAE & KSA** (`UAE NESA`, `KSA NCA ECC`, `PDPL`), and **UK/EU** (`FCA`, `DORA`, `NIS2`, `GDPR`).
- **Pricing Structure (AUD ex-tax; USD/AED/SAR/GBP/EUR parity):**
  1. **14-Day Paid Sovereign Process Diagnostic:** **`A$7,500`** (`100%` credited to Month 1) — 1 painful operational workflow mapped, compiled into Executable Skill + `SAVEPOINT` Business Compiler + 50-case eval suite inside the customer's staging/VPC environment (`archive-pov` CPU-only).
  2. **Core Platform Subscription (Fast Loop — BYO-VPC Software):** **`A$5,000/month`** (`A$60,000/yr` anchor for 1–3 production workflows / single business unit; multi-department Enterprise `A$9,500–A$15,000/mo`).
  3. **Optional Turnkey Sovereign GPU Enclave Add-On:** **`+A$1,500/month`** (dedicated single-tenant OVHcloud Sydney / EU warm-shift `vLLM` GPU enclave).
  4. **Quarterly Model Evolution & Certified Upgrade Upsell (Slow Loop — Managed Service):** **`A$7,500/quarter`** (`A$2,500/mo` equivalent) — automated `certify.py` replay-harness certification + engineer-signed diff scorecard for controlled fine-tuning and zero-regression open-weight model upgrades.

---

## 5. Honest Build Status & What Remains Unproven

| Capability | Current Status (`Dec 18, 2026`) | Evidence / Next Gate |
| :--- | :--- | :--- |
| **Graphlode `v2.0.0` Sovereign Company Brain Core** *(PG17 `graphlode_brain`, Front-Door Miner, Screen D Workbench, `odoo_projector.py`, `strip_thinking_for_user()`, `certify.py`, `v0.2.1` preserved)* | **BUILT, 3-AGENT AUDITED & SHIPPED (`tag: v2.0.0`)** | `159` default tests (`160` w/ external `CRMArena-Pro`), `90.52%` combined branch cov, `7 / 24` SBOM, `0` fixable HIGH/CRIT CVEs, `./scripts/verify_sbom.sh` 5/5 green, DR round-trip + offboarding green. |
| **Production `v2.0.0` Front-Door Mining & Policy Firewall on Real Messy B2B Data (`CRMArena-Pro`, CPU-Only)** | **VERIFIED ON `v2.0.0`** | Ingested `34 MB` DB (`5,287` nodes, `12,252` edges, `4,977` docs) in `8.20s`; mined `24` rules + `3` process maps + `500`-quote backtest in `2.87s` (`3.20 ms` p50); auto-flagged `PROSE_VS_DATA_CONFLICT`, `HIGH_HISTORICAL_DRIFT`, and `2` `Lead` `FIELD_CONTRADICTION`s; scored blind on `660` tasks (`100%` confidential knowledge block, `98.0%` quote approval, `97.5%` privacy isolation, `94%` case routing, `90%` lead routing, `81%/94%` stage rectification, `100%` recall on `80/80` config violations). |
| **`<5 ms` PostgreSQL `SAVEPOINT` Compiler & Offline Replay Gate (`tau-bench`, `L4` & `H100`)** | **EMPIRICALLY PROVEN (`3,650` eps)** | `0 / 1,940` escaped illegal DB writes; `+10.00 pp` `pass^1` / `2×` `pass^2` / `9×` passing writes zero-shot on unseen Airline (`p = 0.0414`). |
| **Generalized Multi-ERP Write-Back / 60s Undo & Additional Opt-In Sidecar Connectors (`v2.1`)** | **SCOPED FOR `v2.1` (Post-Diagnostic #1)** | `v2.0.0` ships the Sovereign Diagnostic + Pre-Flight Policy Firewall + zero-I/O Odoo projector (`v0.2.1` Odoo outbox/undo preserved); NetSuite/Zendesk/M365/Slack sidecars and multi-ERP write-back wait on customer #1's stack. |
| **External CISO Assurance (`CREST` Pen-Test + `SOC 2 Type I`) & Paying Enterprise Customers** | **`0` Paying Customers / `0` LOIs / Pre-Audit** | Simulated cold buyer panel scored `0/20` without live peer references or CREST/SOC 2 reports; next gate is securing `1–2` Founding Design Partners on **one** narrowed vertical/workflow before committing certification capital. |
