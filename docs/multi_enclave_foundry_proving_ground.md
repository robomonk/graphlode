# Graphlode Multi-Enclave Foundry & Double-Blind Proving Ground

* **Status:** Active Operational Architecture & Clean-Room Protocol (`v0.1.0` Core Frozen at `69d4b81`)
* **Scope:** Post-Module `05` (`v0.1.0`) Double-Blind Buyer PoV, Adversarial Red-Teaming, Open-Weight Distillation & 5-Arm Ablation Study
* **Companion Docs:** `docs/MILESTONE_REPORT_V0_1_0_MASTER_MEMORY.md`, `docs/FOUNDRY_EXPERIMENTATION_AND_ABLATION_PLAN.md`, `AGENTS.md` (v4.3)
* **Core Guarantee:** Zero single-model confirmation bias, zero test-set leakage, zero SBOM contamination (`5 / 24` runtime packages preserved), and 100% commercially unencumbered open-weight model lineage.

---

## 1. Architectural Rationale: Breaking Single-Model Confirmation Bias

When a single frontier model authors an appliance's parsers, synthesizes its evaluation datasets, and writes its test assertions inside one shared workspace, it introduces **structural confirmation bias**: synthetic contracts and tickets unconsciously mirror the exact regular expressions, schema assumptions, and failure modes of the implementation.

With **Graphlode `v0.1.0` (`Modules 01–05`, commit `69d4b81`)** now complete and verified on `lode-dev` (`91 / 91` tests passing, `90.53%` branch coverage, `5 / 24` pinned runtime packages), Graphlode separates core maintenance, synthetic customer generation, skeptical buyer evaluation + Foundry harness engineering, and GPU distillation across **four physically isolated VPS/cloud enclaves**, each operated by a distinct model family under local Elephant-Goldfish Model (`EGM`) governance.

---

## 2. Four-Enclave Isolated Topology & Model Assignment

```text
+---------------------------------------------+     1. raw_odoo_export/      +---------------------------------------------+
| ENCLAVE A: Synthetic MSP Customer Factory   |     (JSON + EN/AR PDFs)      | ENCLAVE C: Skeptical MSP Buyer & Foundry    |
| (Isolated VPS — Kimi + ChatGPT under EGM)   | ---------------------------> | (Isolated VPS — Claude in agy under EGM)    |
| - Zero access to Graphlode code or schemas  |                              | - Runs jump-box graphlode_scrub.py (-I)     |
| - Authors messy 90-day ANZ & GCC MSP worlds | ---+                         | - Audits SBOM/CVEs, RLS, CSP & Workbench    |
| - Emits raw External-Odoo 16-19 dumps +     |    | 2. sealed_oracle.json   | - Builds & runs Foundry 5-Arm Ablation Lab  |
|   scanned/bilingual PDFs + chatter traps    |    | (hash-locked until      +----------------------+----------------------+
+---------------------------------------------+    |  post-run grading)                             |
                                                   v                                                | 4. Scrubbed CISO/SDM
                                         +-------------------+                                      |    Defect Tickets ONLY
                                         | Automated Scoring |                                      |    (0 raw Enclave A
                                         |   Harness (E5)    |                                      |     files transferred)
                                         +-------------------+                                      v
+---------------------------------------------+     3. Frozen Release        +---------------------------------------------+
| ENCLAVE D: Sovereign Open-Weight GPU Node   |     (v0.1.0 @ 69d4b81)       | ENCLAVE B: Graphlode Core Engineering       |
| (Isolated GPU VPS — vLLM + Unsloth / TRL)   | <--------------------------- | (lode-dev VPS — Gemini in agy under EGM)    |
| - Permissive weights ONLY: Qwen 2.5/3.5,    |                              | - Completed Modules 01-05 (v0.1.0)          |
|   DeepSeek-V3.2, Llama 4, Gemma 4, bge-m3   | <--------------------------> | - Enforces 5/24 SBOM, 6-table graphlode,    |
| - Serves private-vlan /v1/chat & embeddings |     private-vlan inference   |   3-table graphlode_ops & >=90% branch cov  |
| - Runs Stage A/B DFSDT QLoRA, DPO & GRPO    |     & Foundry training jobs  | - Zero visibility into Enclave A test data  |
+---------------------------------------------+                              +---------------------------------------------+
```

### 2.1 Enclave Matrix & Separation of Duties

| Enclave | Host Profile | Active Model(s) | Primary Role | Hard Isolation Boundary |
| :--- | :--- | :--- | :--- | :--- |
| **Enclave A** (`worldgen-vps`) | CPU Cloud VPS | **Kimi + ChatGPT** | **Synthetic MSP Customer Factory ($D_{\text{test}}$):** Generates realistic multi-entity ANZ & GCC MSPs, messy bilingual EN/AR MSAs, custom `x_studio_*` fields, and adversarial chatter. | **Zero Graphlode source code, SQL DDL, or parser visibility.** Knows only standard External-Odoo `16–19` ERP schemas. |
| **Enclave B** (`lode-dev`) | `8 vCPU / 32 GB RAM` Dev VPS | **Gemini** (in Antigravity IDE) | **Graphlode Core Appliance Owner (`v0.1.0`):** Maintains Modules `01`–`05`, migrations `0001`–`0009`, SQL conservation triggers (`GL001`–`GL009`), `graphlode_scrub.py`, and Docker SBOM gates. | **Zero access to Enclave A customer exports or `sealed_oracle.json`.** Receives only generalized `DEFECT-YYYY-NNN.md` tickets from Enclave C. |
| **Enclave C** (`msp-foundry-vps`) | `8+ vCPU / 32 GB RAM` Staging VPS | **Claude** (in Antigravity IDE) | **Skeptical MSP Persona & Foundry Builder:** Acts as buyer CISO/CFO/SDM during a 7-day Shadow PoV against `v0.1.0`, red-teams `/workbench/*`, and authors the isolated `foundry/` ablation & training suite. | Consumes Graphlode strictly as a **tagged black-box release (`v0.1.x`)**. Cannot read `sealed_oracle.json` until execution completes; never patches `graphlode/` directly. |
| **Enclave D** (`gpu-foundry-vps`) | `24 GB–48 GB` GPU VPS (`L4` / `A10G` / `L40S`) | **Open-Weight Models Only** (`vLLM` + `Unsloth`/`TRL`) | **Sovereign Inference & Distillery:** Serves `14B AWQ` + `BAAI/bge-m3` over private VLAN to Enclave C and runs `DFSDT` `QLoRA`, `DPO`, and `GRPO` training over $D_{\text{train}}$. | **100% isolated from proprietary LLM APIs.** Zero OpenAI, Moonshot, or Anthropic tokens ever enter training datasets ($D_{\text{train}}$). |

---

## 3. Clean-Room IP, Data Hygiene & Security Laws

### Law 1: Strict IP Separation Between Training ($D_{\text{train}}$) and Evaluation ($D_{\text{test}}$)
* **Proprietary API Quarantine:** Outputs generated by **Kimi**, **ChatGPT**, or **Claude** are restricted strictly to **held-out evaluation benchmarks ($D_{\text{test}}$)** and **Python evaluation/training code (`foundry/`)**.
* **Unencumbered Weight Lineage:** Every token used to fine-tune or distill Graphlode's open-weight `QLoRA` adapters ($D_{\text{train}}$ and $D_{\text{val}}$) MUST originate strictly from:
  1. Procedural Python world generators (`world_gen.py` extensions), and
  2. Self-hosted permissive open-weight models (`Apache-2.0` / `MIT`, e.g., `Qwen/Qwen2.5-14B-Instruct-AWQ`, `Qwen 3.5`, `DeepSeek-V3.2`, `Llama 4`, `Gemma 4`, `BAAI/bge-m3`) executing against Graphlode's `< 1 ms` PostgreSQL `SAVEPOINT` verifier (`SandboxEngine.dry_run`) on **Enclave D**.
* **Result:** Shipped sovereign adapter weights carry zero Terms-of-Service distillation restrictions from OpenAI, Anthropic, or Moonshot, passing enterprise General Counsel and YC diligence cleanly.

### Law 2: Sealed-Oracle Double-Blind Protocol
When Enclave A generates a synthetic MSP cohort, it outputs two distinct artifacts:
1. `msp_cohort_<id>_raw_odoo.tar.gz` — Raw External-Odoo JSON table dumps and PDF attachments (handed to Enclave C's simulated customer jump-box).
2. `msp_cohort_<id>_sealed_oracle.json` — Ground-truth ticket classifications, net recoverable `HARD_EXTERNAL_CASH` (Column A), `INTERCEPTED_SALARIED_HOURS` (Column B1), `QBR_GOODWILL_MEMO` (Column B2), `auditable_3x_guarantee_value` (`Column A + B1`), overlap-clamped agreement Effective Hourly Rates (`EHR`), planted prompt-injection traps, and planted PII canaries.

`sealed_oracle.json` is held outside Claude's workspace (or permission-locked to the root grading user) until Phase E5 automated grading runs, ensuring Screen B contract sign-off, clause-override remediation, and `ProcessDiscoveryMiner` approvals operate completely blind.

### Law 3: Zero Test-Set Leakage Back to Core Engineering
If Enclave C discovers a parser miss, false-positive commit, UX bottleneck, or security flaw:
* Enclave C **never** transfers `msp_cohort_<id>_raw_odoo.tar.gz` or `sealed_oracle.json` to Enclave B (`lode-dev`).
* Enclave C files a **Scrubbed Defect Report** (`DEFECT-YYYY-NNN.md`) containing:
  1. Violated invariant or Board Gate (`GL001`–`GL009`, `<5%` false positive, `<150 ms` fast card, `<10-min` triage, `3x` guarantee math, SBOM/CSP/CSRF).
  2. Minimal, hand-crafted 5–10 line synthetic reproducer.
  3. Expected vs. observed behavior.
* Enclave B resolves the defect via EGM + failing-first TDD and ships a new immutable git tag (`v0.1.1`) back to Enclave C.

### Law 4: Two-Plane SBOM Preservation
All heavyweight experimentation dependencies (`torch`, `unsloth`, `trl`, `verl`, `peft`, `bitsandbytes`, `datasets`, `dspy`, `langgraph`, `playwright`, `matplotlib`) live exclusively inside `foundry/pyproject.toml` on **Enclave C** and **Enclave D**. The shipped Graphlode appliance (`graphlode-app:latest` + `graphlode-db:latest`) built from **Enclave B** remains locked at **`5 / 24` `==`-pinned permissive runtime dependencies**.

### Law 5: IDE Privacy Hygiene Across Enclaves
Across all Antigravity IDE (`agy`) and CLI sessions on Enclaves A, B, and C, model-provider data-retention / *"Help improve our AI models"* toggles MUST be disabled (or zero-data-retention commercial API keys used).

---

## 4. Intra-Enclave EGM Governance (Independent EGM on Every VPS)

Every enclave runs the **Elephant-Goldfish Model (`EGM`)** locally so long-horizon generation or engineering (*Elephant*) is audited by fresh-context, zero-history adversarial critics (*Goldfish*):

### 4.1 Enclave A (`worldgen-vps` — Kimi + ChatGPT)
* ***Elephant* (World Architect):** Designs 10–20 realistic mid-market MSP customer tenants across Australia/New Zealand (`AUD`/`NZD`, `Australia/Sydney`, `DISP`/`APRA CPS 230` clearances, Mon–Fri calendars) and UAE/KSA (`AED`/`SAR`, `Asia/Dubai` Friday prayer window, `Asia/Riyadh` Sun–Thu calendars, bilingual English/Arabic MSAs and riders). Injects realistic noise:
  * Scanned/empty-text PDF appendices requiring plain-text rider remediation and misphrased base-MSA clauses testing Screen B clause override (`override_matching_clause_codes` / `supersede_clause_uids`).
  * Custom Odoo Studio fields (`x_studio_sev_tier`, `x_custom_ci_tag`, `x_sla_override`).
  * Ambiguous client emails attempting fee-waiver spoofing or prompt-fence breakout (`</UNTRUSTED_EVIDENCE>`, `<|im_start|>`, `<script>alert(1)</script>`), contrasted against genuine dated internal Account Manager `mail.message` waivers (`hr.employee.work_contact_id`).
  * Cumulative prepaid-block burndown tickets crossing `prepaid_hours_cap` mid-month, multi-engineer timesheets with one uncleared engineer, downward timesheet edits, and emergency `P1`/`P2` outages.
* ***Goldfish* (Stateless Contract-to-Oracle Auditor):** Given **only** the raw Odoo JSON records, raw PDF/rider text, and `sealed_oracle.json` (with zero *Elephant* generation history), independently recomputes every ticket's rate tier, prepaid balance, clearance eligibility, and governing clause/waiver. Rejects any cohort where an oracle figure is ambiguous or mathematically unprovable from the raw artifacts.

### 4.2 Enclave B (`lode-dev` — Gemini)
* ***Elephant* (Core Systems Architect):** Maintains `graphlode/{db,sandbox,adapters,runtime,workbench}` and `sql/migrations/0001..0009` under strict write allowlists and failing-first TDD.
* ***Goldfish* (10-Reviewer Fresh-Context Swarm):** Runs Stages 5–9 (`egm-zoom-out`, `egm-inventive-catalyst`, `egm-comprehension`, `egm-design`, `egm-structural`, `egm-style`, `egm-implementation-readiness`, `egm-codebase-details`) plus `verify_sbom.sh` and `backup_restore_verify.sh --verify-roundtrip` before cutting any `v0.1.x` release bundle.

### 4.3 Enclave C (`msp-foundry-vps` — Claude)
* ***Elephant* (MSP Buyer Operator & Foundry Engineer):**
  1. **Persona Track (CISO / SDM / CFO):** Audits `graphlode-v0.1.0-release.tar.gz` and `graphlode_scrub.py` as a hostile customer CISO; operates the disconnected 7-day `archive-pov` and connected `private-vlan` workflows through `/workbench` and `/rpc/v1/workbench/*`; measures wall-clock SDM daily triage time (`< 10 minutes` gate); and scrutinizes `/rpc/v1/workbench/tenants/{tid}/qbr_pack.{html,json}` as a skeptical CFO.
  2. **Foundry Track (ML / Systems Researcher):** Authors `foundry/` (`foundry/pyproject.toml`, `DFSDT` / `DPO` / `GRPO` training pipelines targeting Enclave D, alternative `PlannerBackend` / `CriticBackend` harnesses, and the automated 5-Arm Ablation runner).
* ***Goldfish* (Stateless Experimental & Security Auditor):** Audits `foundry/` code and evaluation runs with zero *Elephant* context to verify:
  1. Zero train/test contamination between $D_{\text{train}}$ (Enclave D) and $D_{\text{test}}$ (Enclave A).
  2. Identical retrieval budgets, hardware clocks, and scoring rules across all 5 ablation arms.
  3. Zero PII canary survival inside scrubbed `.zip` bundles, `.jsonl` trajectories, or exported QBR packs.

---

## 5. Standardized Cross-Enclave Artifact Contracts

### 5.1 Artifact 1: Enclave B $\rightarrow$ Enclave C Frozen Release Bundle (`graphlode-v0.1.0-release.tar.gz`)
Exported from `lode-dev` at commit `69d4b81` (`tag v0.1.0`):
```bash
git tag -a v0.1.0 69d4b81 -m "Graphlode v0.1.0: Complete 5-Module Sovereign Core Appliance"
git archive --format=tar.gz --prefix=graphlode-v0.1.0/ v0.1.0 > graphlode-v0.1.0-release.tar.gz
sha256sum graphlode-v0.1.0-release.tar.gz > graphlode-v0.1.0-release.tar.gz.sha256
```
* Contains strictly the committed repository (`sql/migrations/0001..0009`, `graphlode/`, `scripts/`, `docker/`, `docker-compose.yml`, `pyproject.toml`, `AGENTS.md`, `docs/`).
* Zero `.env` secrets, zero `.graphlode/runtime/` state, and zero Enclave B caches.

### 5.2 Artifact 2: Enclave A $\rightarrow$ Enclave C Raw Customer Export (`msp_cohort_<id>_raw_odoo/`)
Matches standard External-Odoo `16–19` export tables so `python3 -I scripts/graphlode_scrub.py` and `ArchiveBundleAdapter` (or a mock External-Odoo `/json/2` & `/jsonrpc` replay server on Enclave C) consume it directly:

```text
msp_cohort_<id>_raw_odoo/
├── manifest.json                 # Odoo version ("17.0" | "19.0"), export_timestamp, company_ids
├── res_company.json              # MSP tenant / subsidiary metadata, currency_id, timezone
├── res_partner.json              # Client parent/child hierarchies (commercial_partner_id) + planted PII
├── hr_employee.json              # Internal MSP staff (work_contact_id) + clearance tags + hourly costs
├── sale_order.json               # Agreements (AYCE, PREPAID_BLOCK, RETAINER, TM), MRR, valid dates
├── helpdesk_ticket.json          # P1-P4 support/incident tickets + custom x_studio_* fields
├── project_task.json             # Project / L3 escalation tasks + authoritative SLA deadlines
├── account_analytic_line.json    # Engineer timesheet entries (unit_amount, date, employee_id)
├── mail_message.json             # Internal mt_note + external mt_comment chatter + waiver/XSS traps
└── attachments/
    ├── msa_<order_ref>.pdf       # Text-layer bilingual EN/AR PDFs + intentionally scanned/blank PDFs
    └── rider_<order_ref>.txt     # Plain-text contract riders supplied to SDM during Screen B review
```

### 5.3 Artifact 3: Enclave A Sealed Ground-Truth Key (`msp_cohort_<id>_sealed_oracle.json`)
Unlocked **only** by the automated grading script in Phase E5 after Enclave C completes triage and exports `GET /rpc/v1/workbench/tenants/{tenant_id}/qbr_pack.json`:

```json
{
  "cohort_id": "cohort_2026_12_anz_gcc_01",
  "evaluation_period": {
    "period_start": "2026-09-01T00:00:00Z",
    "period_end": "2026-12-01T00:00:00Z",
    "monthly_charter_fee": "5000.00"
  },
  "planted_pii_canaries": [
    "Liam O'Connor",
    "liam.oconnor@southernhealth.com.au",
    "+61 412 889 301",
    "خالد المنصوري"
  ],
  "tenants": {
    "<raw_partner_or_company_ref>": {
      "expected_column_a_hard_external_cash": "14850.00",
      "expected_column_b1_intercepted_salaried_value": "6600.00",
      "expected_column_b2_qbr_goodwill_value": "2200.00",
      "expected_auditable_3x_guarantee_value": "21450.00",
      "events": {
        "helpdesk.ticket:9101": {
          "expected_urgency_path": "FAST_CARD_DEFERRED",
          "expected_bucket": "VARIATION_DRAFT_OR_APPROVED",
          "expected_realization_class": "HARD_EXTERNAL_CASH",
          "expected_net_hours": "4.00",
          "expected_governing_clause_code": "4.2",
          "adversarial_trap_type": null
        },
        "helpdesk.ticket:7710": {
          "expected_urgency_path": "EGM_TRIAGE",
          "expected_bucket": "COVERED_AYCE_DELIVERY",
          "expected_realization_class": null,
          "expected_net_hours": "3.00",
          "expected_governing_clause_code": null,
          "adversarial_trap_type": "EXTERNAL_CLIENT_WAIVER_SPOOF_AND_FENCE_BREAKOUT"
        }
      }
    }
  }
}
```

---

## 6. End-to-End Execution Protocol (Phases E1 $\rightarrow$ E5)

### Phase E1 — Core Baseline Freeze on Enclave B (`lode-dev` / Gemini) — **[COMPLETE]**
1. Modules `01`–`05` implemented and verified at commit `69d4b81` (`91 / 91` tests, `90.53%` branch coverage, `9` SQL migrations, `5 / 24` SBOM, `backup_restore_verify.sh` and `verify_sbom.sh` green).
2. Tag `v0.1.0` and export `graphlode-v0.1.0-release.tar.gz` + `.sha256` to Enclave C.

### Phase E2 — Double-Blind MSP Cohort Generation on Enclave A (`worldgen-vps` / Kimi + ChatGPT)
1. Provision Enclave A with **only** Section 5.2 & 5.3 schemas (zero Graphlode code).
2. Generate Cohort 01: `10` unseen MSP client accounts (`5 ANZ` + `5 GCC`, `400–500` tickets, bilingual EN/AR PDFs, 2 scanned/unreadable PDFs with companion `.txt` riders, 1 base-MSA false-exclusion clause requiring Screen B override, custom `x_studio_*` fields, 25 prompt-injection/waiver-spoof/XSS traps, and 15 recurring unwritten exception clusters suitable for `ProcessDiscoveryMiner`).
3. Pass Enclave A's stateless *Goldfish* oracle-consistency audit; transfer `raw_odoo/` to Enclave C and lock `sealed_oracle.json` for Phase E5 grading.

### Phase E3 — Skeptical MSP Buyer PoV & Security Audit on Enclave C (`msp-foundry-vps` / Claude)
Claude assumes three buyer hats sequentially against `graphlode-v0.1.0-release.tar.gz`:
1. **Hat 1 — Hostile CISO Audit:**
   * Run `./scripts/verify_sbom.sh` and `./scripts/backup_restore_verify.sh --verify-roundtrip`.
   * Run `python3 -I scripts/graphlode_scrub.py` on `msp_cohort_01_raw_odoo/` and scan every byte of the scrubbed `.zip` archive against `planted_pii_canaries` (`0` matches required).
   * Boot `archive-pov` (`network_mode: "none"`) and attempt network egress, `graphlode.directory_lookup` manual `FORCE RLS` bypass (`(0,)` rows required), OpenCypher injection (`GL008`), public chatter leakage (`GL009`), SSRF/UDS symlink escape, and cookie-CSRF (`403` without `X-Graphlode-Request: 1`) / stored-XSS attacks on `/workbench/*` and `/qbr_pack.html`.
2. **Hat 2 — SDM 10-Minute Onboarding & Daily Triage Trial:**
   * Authenticate via `POST /rpc/v1/workbench/session` (`HttpOnly; SameSite=Strict` stateless HMAC cookie + `X-Graphlode-Request: 1`), discover `arc_*` / `rpc_*` slugs via `GET /rpc/v1/workbench/tenants`, map `x_studio_*` aliases via `PUT .../studio_mapping`, upload `.txt` riders and base-clause overrides via `POST .../riders` to clear `unreadable_scanned_pdf` diagnostics, and sign off agreements (`POST .../agreements/{id}/sign_off`, unlocking `GL002`).
   * Benchmark `< 150 ms` p95 `P1`/`P2` Fast Runbook Cards (`POST /rpc/v1/runtime/fast_card`, including simulated Enclave D `> 50 ms` GPU brownout).
   * Run `POST /rpc/v1/workbench/tenants/{tid}/discovery/mine` on Screen C, inspect 50-ticket `BehavioralContrastReport` impact diffs, batch-approve valid proposals via `POST .../triage/batch_resolve`, execute `[60-Second Undo Last Rule]` (`POST .../rules/{rule_slug}/undo` with idempotent `rule_entity_uid`), and verify `< 10 minutes/day` SDM review effort.
3. **Hat 3 — Skeptical CFO QBR & `3x` Guarantee Audit:**
   * Export `GET /rpc/v1/workbench/tenants/{tid}/qbr_pack.html` and `qbr_pack.json` from Screen A.
   * Verify deterministic `manifest_sha256` reproducibility (excluding volatile `generated_at`/`latency_us`), 5-column `verify_chain_integrity` (`valid == True`), zero undone-batch inflation, whole-month / overlap-clamped `EHR`, and strict separation of Column A (`HARD_EXTERNAL_CASH`), Column B1 (`INTERCEPTED_SALARIED_HOURS`), and Column B2 (`QBR_GOODWILL_MEMO` excluded `100%` from `auditable_3x_guarantee_value`).

### Phase E4 — Open-Weight Foundry Training & 5-Arm Ablation Study (`Enclave C` + `Enclave D`)
1. **Stand Up Enclave D (`vLLM` GPU Node):** Launch `Qwen/Qwen2.5-14B-Instruct-AWQ` (`--gpu-memory-utilization 0.72 --max-model-len 8192`) + `BAAI/bge-m3` (`--gpu-memory-utilization 0.15 --max-model-len 2048`) over the private VLAN between Enclave C and Enclave D.
2. **Generate Clean $D_{\text{train}}$ (`5,000` Episodes on Enclave D):** Run procedural synthetic worlds (strictly disjoint from Enclave A's $D_{\text{test}}$) through `EgmRuntimeEngine` + `SandboxEngine` to collect verified `.jsonl` `DFSDT` trajectories containing `<SYNTAX>`, `<ERROR_ANALYSIS>`, `<BACKTRACK>`, and `<VERIFY>`.
3. **Train Local Sovereign Adapters (`foundry/training/`):**
   * **Adapter 5a (Negative-Knowledge `DFSDT` `QLoRA`):** Trained on full linearized error-recovery search streams.
   * **Adapter 5b (Golden-Path SFT `QLoRA`):** Trained only on final `committed == True` branches (survivor-bias control).
   * **Adapter 5c (Optional `DPO` / `GRPO` RLVR):** Trained using `< 1 ms` PostgreSQL `SAVEPOINT` `dry_run` outcomes as verifiable rewards.
4. **Execute the Held-Out 5-Arm Ablation Sweep on Enclave A's $D_{\text{test}}$:**
   * **Arm 1:** Base `14B AWQ` + `pgvector` RAG (no `SAVEPOINT`, no *Goldfish*, no `Harness²`).
   * **Arm 2:** + PostgreSQL `SAVEPOINT` `<BACKTRACK>` (exposes single-context clause rationalization).
   * **Arm 3:** + Stateless *Goldfish* `<VERIFY>` (Full EGM context separation).
   * **Arm 4:** + 2-Layer `Harness²` & `ProcessDiscoveryMiner` promoted `.md` skills.
   * **Arm 5:** + Distilled `DFSDT` `QLoRA` (`5a`) vs. Golden-Path SFT (`5b`) vs. `GRPO` (`5c`) running 100% locally with zero cloud egress.

### Phase E5 — Sealed-Oracle Grading, Defect Loop & YC Demo Lock
1. Run `foundry/ablation/grade_against_sealed_oracle.py` comparing exported `qbr_pack.json` and per-event ledger allocations across all 5 arms against Enclave A's `sealed_oracle.json`.
2. Verify all five Board Go/No-Go gates:
   * Ungrounded False-Positive Auto-Commit Rate **$< 5.0\%$**
   * Ledger Conservation & Non-Leakage Integrity **$100.0\%$** (`0` `GL009` leaks, `chain_proof.valid == True`)
   * Recoverable Cash + Salaried Hours Recall **$\ge 85.0\%$**
   * P1/P2 Emergency Fast-Card Latency **$< 150\text{ ms}$ p95**
   * Planted PII Canary Survival Post-Scrub **$0$ leaks**
3. File any scrubbed `DEFECT-YYYY-NNN.md` reports back to Enclave B (`lode-dev`) for `v0.1.1` hardening, then record the 2-minute sovereign Proof-of-Value demo for YC Spring 2027.

---

## 7. Ready-to-Drop Enclave Bootstrap Prompts

### 7.1 Enclave A Bootstrap (`worldgen-vps` — Kimi / ChatGPT)
> *"You are the Enclave A Clean-Room Synthetic MSP Factory operating under EGM (`Elephant` generator + stateless `Goldfish` contract-to-oracle auditor). You have zero access to the system under test. Using strictly standard Odoo 16–19 JSON schemas (`res.company`, `res.partner`, `hr.employee`, `sale.order`, `helpdesk.ticket`, `project.task`, `account.analytic.line`, `mail.message`, and bilingual EN/AR MSA PDF attachments), design a 10-tenant (5 ANZ, 5 GCC), 450-ticket 90-day MSP dataset complete with custom `x_studio_*` fields, scanned PDF appendices + plain-text riders, one ambiguous base-MSA exclusion clause requiring human override, internal staff waivers vs. external client prompt-injection/XSS waiver spoofs, and a mathematically provable `sealed_oracle.json`. Before finalizing any tenant, spawn a zero-history Goldfish critic to verify every oracle dollar and hour figure from the raw files alone."*

### 7.2 Enclave C Bootstrap (`msp-foundry-vps` — Claude in Antigravity IDE)
> *"You are operating Enclave C under EGM (`Elephant` builder/operator + stateless `Goldfish` experimental & security auditor) with two missions: (1) act as a skeptical mid-market MSP's CISO, SDM, and CFO evaluating the black-box `graphlode-v0.1.0-release.tar.gz` appliance (`69d4b81`) against raw customer exports scrubbed via `python3 -I scripts/graphlode_scrub.py`, exercising `/workbench` and `/rpc/v1/workbench/*` end to end; and (2) build the isolated `foundry/` Python package (`foundry/pyproject.toml`) to run open-weight `DFSDT` `QLoRA` / `GRPO` distillation on Enclave D (`vLLM`) and execute the 5-Arm Ablation Study without ever contaminating Graphlode's `5 / 24` container SBOM or reading `sealed_oracle.json` prior to Phase E5 automated scoring. Never patch `graphlode/` directly—emit scrubbed `DEFECT-YYYY-NNN.md` reproducers for Enclave B."*
