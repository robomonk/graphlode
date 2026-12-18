# Graphlode — Master Context, Strategy & Empirical Evidence (v5.0)
*Last updated: December 17, 2026 (`v5.0` — Sovereign Executable Company Brain Platform Pivot, Proven Two-Loop Fast/Slow Engine & Quarterly Model Evolution Upsell) | Legal Entity: Huginn Pty Ltd (Australia) trading as Graphlode*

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

## 2. Empirical Proof & Honest Falsification (`3,650` `tau-bench` Episodes, Dec 16–17, 2026)

Before rewriting the core codebase, Graphlode ran an isolated, double-blind-split benchmark (`graphlode-spike` & `graphlode-spike-v2` on OVHcloud `NVIDIA L4 24 GB` and `NVIDIA H100 PCIe 80 GB`) against the independent MIT-licensed **`sierra-research/tau-bench`** benchmark across **Retail** (`500` train / `20` dev / `115` held-out test tasks) and **100% unseen Airline** (`50` held-out test tasks) with deterministic DB-hash + policy grading.

### 2.1 What Passed Decisively (CLEAR GO — Day-1 Production Moat)
1. **PostgreSQL 17 `SAVEPOINT` Business Compiler (`0.00%` Escaped Illegal Writes):**
   - Across **`1,940` Phase 2 Savepoint episodes** (and `920` Spike 1 episodes), escaped illegal database writes dropped to **`0 / 1,940` (`0.00%`)**, compared to **`25.2%` of Retail Baseline sessions (`114` illegal writes)** and **`21.0%` of Airline Baseline sessions (`48` illegal writes)**—even with `Qwen/Qwen3-8B` native reasoning (`thinking=ON`) enabled.
   - Median Savepoint dry-run latency was **`3.95 ms`** (Retail) and **`5.74 ms`** (Airline).
2. **Zero-Shot Accuracy & Reliability Jump on Permissive Enterprise APIs (Unseen Airline):**
   - Just like real ERPs and finance systems (NetSuite, Odoo, Salesforce, claims platforms), the Airline backend API does *not* enforce company business policy itself.
   - Adding Graphlode's PostgreSQL `SAVEPOINT` Business Compiler + compiled `skill.md` **zero-shot (zero fine-tuning)** lifted stock `Qwen/Qwen3-8B` (`thinking=ON`) from **`19.00% → 29.00%` `pass^1`** (**`+10.00 pp`**, exact McNemar `p = 0.0414`, task sign-test `12 vs 2`, `p = 0.0129`), **doubled consistency (`pass^2`: `10.00% → 20.00%`)**, multiplied passing database mutations **`9×` (`1 → 9`)**, and eliminated raw tool errors **`-100%` (`55 → 0`)**.
3. **Native Reasoning + Decoupled Audit Trail (*Bhambri et al., ACL 2026*):**
   - Enabling `Qwen3-8B` native `<think>` (`thinking=ON` with `strip_thinking_for_user()`) beat `thinking=OFF` on `TASKS_DEV` (`160` eps) by **`+6.25 pp` `pass^1`** (`47.50% → 53.75%`), **`+8.57 pp` `pass^2`**, **`3.0×` `pass^8`** (`5% → 15%`), **`90.0%` `pass@8`**, `0` context crashes, and `0` leaked `<think>` tags across `6,939` reasoning turns.
   - Keeping `<think>` strictly internal while rendering employee-facing recommendations and audit trails `100%` deterministically from PostgreSQL `SAVEPOINT` diffs and Tier-1 graph provenance guarantees faithfulness and CISO auditability.

### 2.2 What Failed for Day-1 Production — And Became Our Paid Retention Moat
1. **Spike 1 Cross-Model SFT Cloning (`Qwen2.5-14B` traces → `Qwen3-8B`):** Regressed held-out Retail `pass^1` from **`18.70% → 15.65%`** (`-3.05 pp`) and halved `pass^2` (`13.04% → 6.96%`) due to off-policy teacher ceiling and placeholder overfitting.
2. **Phase 2 Single-Wave Offline `GRPO` RL (`960` rollouts → `2,434` segments, 2 epochs BF16 LoRA `r=64` on H100):** While it avoided catastrophic forgetting on unseen Airline (`29.0% → 33.0%`, `+14.0 pp` vs Base `p = 0.0026`), on in-domain Retail it regressed `pass^1` (`26.96% → 22.17%`, `-4.78 pp`, `p = 0.169`) and collapsed `pass@2` (`42.61% → 30.43%`, **`-12.17 pp`, `p = 0.0094`**) due to a `50×` Epoch-2 KL spike (`0.0026 → 0.1327`) over stale rollouts and noisy binary `0/1` simulator rewards.
3. **The Commercial Breakthrough:** We empirically proved *twice* that fine-tuning or upgrading open-weight models silently breaks working enterprise workflows unless gated by an automated historical trace replay harness. That turns our exact verification gate into a high-margin recurring upsell: **Quarterly Model Evolution & Certified Upgrade**.

---

## 3. Product Architecture: Two-Loop Sovereign Company Brain

### 3.1 The Two-Loop Value Architecture
1. **Fast Loop — Core Platform (Day-1 Value, Zero GPU Training Required):**
   - Runs on off-the-shelf sovereign open-weight reasoning models (`Qwen3-8B` / `Qwen3-32B` `thinking=ON`) inside the customer's VPC or optional dedicated OVHcloud Sydney/EU warm-GPU enclave.
   - **Two-Tier Hybrid Graph (Single `PostgreSQL 17` Engine + `Apache AGE` + `pgvector`):**
     - *Tier 1 (Deterministic Structural Graph & Business Compiler):* Maps ERP handoff records, approvals, entities, resource conservation limits, and versioned closed-AST `SAVEPOINT` policy predicates (`Draft → Signed Off → Revoked`, zero dynamic `EXECUTE`). Powers `<5 ms` dry-run checks, 50-case historical regression probes, and deterministic audit diffs.
     - *Tier 2 (`pgvector` Semantic Evidence Store anchored to Tier 1):* Links allowlisted emails, tickets, chat threads, SOPs, and contracts onto Tier-1 entity/workflow nodes with exact provenance for candidate rule discovery and runtime exception context (never used as ungrounded hard triggers).
   - **Hybrid Brain + Governed Execution Engine (Option A):** Exposes compiled skills, verified cross-system facts, and pre-action `SAVEPOINT` simulation checks via API / MCP so *any* internal or external AI agent is policy-firewalled, **and** runs Graphlode's own worker recommendation & draft-action loop (embedded in existing workflows + Operations Control Room with approval queues, 60-second undo, and decoupled deterministic audit trails).
   - **Continuous Living Evolution on Day 1:** Every employee approval, exception override, and policy update compiles immediately into the Company Graph, `.md` Skills, and `SAVEPOINT` rules—regression-tested against historical cases in milliseconds—while logging clean, human-verified production traces.
2. **Slow Loop — Quarterly Model Evolution & Certified Upgrade Upsell (`A$7,500/quarter` Managed Service):**
   - Once a customer has accumulated thousands of clean, human-verified production traces inside their enclave, Graphlode runs `~90%` automated replay-harness certification plus white-glove engineer sign-off to:
     - Certify major new open-weight model releases (`Qwen3 → Qwen4 / Llama 5 / DeepSeek`) against the customer's **exact historical production trace suite and `SAVEPOINT` rules**; and/or
     - Run controlled multi-wave fine-tuning / distillation behind a strict **zero-regression promotion gate** (delivering an executive Diff Scorecard before any model switch).

### 3.2 Security, Ingestion Scope & Connector Boundaries
- **Lean, Auditable Core SBOM:** Shipped core container stays strictly `<25` (`7 / 24` in `v0.2.1`) hash-pinned permissive runtime packages (`requirements.lock --require-hashes --no-deps`), zero compilers/`git`, zero GPLv3/AGPLv3/SSPL/fair-code packages (`psycopg*` `LGPL-3.0-only` narrow dynamic driver carve-out only), `FORCE ROW LEVEL SECURITY`, RBAC, fail-closed DB-backed session revocation, dual network profiles (`archive-pov` literal `network_mode: "none"` vs. `private-vlan` zero-internet internal bridge + TLS override), and stdlib jump-box PII scrubber (`graphlode_scrub.py`).
- **Option 1 Scoped Operational Ingestion (v1) + Option 2 ACL-Ready (`access_scope`):** Customers explicitly allowlist operational sources (ERP/finance/ticketing tables, shared ops/support/billing mailboxes, approved Slack/Teams channels, approved contract/SOP folders—never blanket personal executive or HR inboxes). Every row, skill, and trace stamps `access_scope` so per-department and per-user ACLs (Option 2) activate cleanly in Enterprise tiers without cross-group weight leakage.
- **Opt-In Sidecar Connectors:** Open-source connector ecosystems (Singer taps, MCP servers, webhooks, database CDC) run in isolated opt-in sidecar profiles so core stays `<25` dependencies, while Graphlode owns the three hard unsolved layers: **(1) cross-system entity linking**, **(2) safe idempotent write-back with undo**, and **(3) permission & privacy boundaries**.

---

## 4. Target Market & Commercial Model (AUD Baseline; Global Parity)

- **Target Universe:** Regulated mid-market enterprises (`50–1,000` staff, `A$15M–A$500M` revenue) across **Financial Services / Wealth / Lending**, **Insurance & Claims / MGAs**, **Healthcare & Clinical Ops**, **Logistics / Supply Chain**, and **B2B Commercial Operations** in **ANZ** (`APRA CPS 230`, `DISP`, `Privacy Act`), **GCC — UAE & KSA** (`UAE NESA`, `KSA NCA ECC`, `PDPL`), and **UK/EU** (`FCA`, `DORA`, `NIS2`, `GDPR`).
- **Pricing Structure (AUD ex-tax; USD/AED/SAR/GBP/EUR parity):**
  1. **14-Day Paid Sovereign Process Diagnostic:** **`A$7,500`** (`100%` credited to Month 1) — 1 painful operational workflow mapped, compiled into Executable Skill + `SAVEPOINT` Business Compiler + 50-case eval suite inside the customer's staging/VPC environment.
  2. **Core Platform Subscription (Fast Loop — BYO-VPC Software):** **`A$5,000/month`** (`A$60,000/yr` anchor for 1–3 production workflows / single business unit; multi-department Enterprise `A$9,500–A$15,000/mo`).
  3. **Optional Turnkey Sovereign GPU Enclave Add-On:** **`+A$1,500/month`** (dedicated single-tenant OVHcloud Sydney / EU warm-shift `vLLM` GPU enclave).
  4. **Quarterly Model Evolution & Certified Upgrade Upsell (Slow Loop — Managed Service):** **`A$7,500/quarter`** (`A$2,500/mo` equivalent) — `~90%` automated replay-harness certification + engineer-signed diff scorecard for controlled fine-tuning and zero-regression open-weight model upgrades.

---

## 5. Honest Build Status & What Remains Unproven

| Capability | Current Status (`Dec 17, 2026`) | Evidence / Next Gate |
| :--- | :--- | :--- |
| **Sovereign Container, PG17+AGE+pgvector, RBAC, SBOM (`7/24`), PII Scrubber** | **BUILT & VERIFIED (`v0.2.1`)** | `140 / 140` tests, `90.19%` branch cov, `./scripts/verify_sbom.sh` green, DR restore green. |
| **`<5 ms` PostgreSQL `SAVEPOINT` Business Compiler & Replay Certification Gate** | **EMPIRICALLY PROVEN (`graphlode-spike-v2`)** | `0 / 1,940` escaped illegal DB writes; `+10.0 pp` / `2×` `pass^2` / `9×` passing writes zero-shot on unseen Airline (`p = 0.0414`). |
| **Phase 1B Front-Door Ingestion Engine** *(ERP handoffs + messy email/Slack/docs → Hybrid Graph + Skills + Savepoint Rules)* | **EMPIRICALLY PROVEN — STEP 1 (`CRMArena-Pro`, CPU-Only)** | Ingested `34 MB` Salesforce `CRMArena-Pro` DB (`5,287` nodes, `12,252` edges, `14,754` evidence docs) blind on CPU; mined `3` process maps + `25` closed-AST `SAVEPOINT` rules (`1.72 ms` p50), auto-caught Prose-vs-Data currency typo & `91%` historical drift in Customer Validation Workbench; scored blind on `660` third-party tasks (`100%` quote approval, `97.5%` privacy isolation, `94%` case routing, `90%` lead routing, `100%` recall on all `80/80` config violations). |
| **Clean-Slate Graphlode v2 Generalized Core Schema** *(Module 11 — Two-Tier Hybrid Graph + Workbench)* | **DESIGNING NOW (`v5.0` / Spec `11`)** | `v0.2.1` frozen & tagged on `main` (`f99f4e2`); graduating off `graphlode-spike-v2` into `/home/ubuntu/graphlode` under EGM Module 11. |
| **Paying Enterprise Customers & Cold Distribution** | **`0` Paying Customers / `0` LOIs** | Dropping the warm MSP/Odoo beachhead removes warm board access; cold enterprise demand & CAC must be validated via real paid diagnostics first. |
