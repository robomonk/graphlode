# Graphlode (v5.0 — Sovereign Executable Company Brain Platform) · Business plan

**Verdict: Not yet**

- ✓ Each active enterprise subscription-month earns $4748.50 before fixed costs (73% contribution).
- ✓ Year 1 operating profit: $46,898.
- ✓ Break-even is 5 active enterprise subscription-months a day against a capacity of 25.
- ✗ 0 of 20 simulated buyers buy (0%, the bar is 25%).

| key number | |
| --- | ---: |
| Price | $6525.00 a active enterprise subscription-month |
| Profit margin at plan | 48% per active enterprise subscription-month |
| Break-even | 5 active enterprise subscription-months a day |
| Year 1 operating profit | $46,898 |
| Startup spend | $48,500 |
| Cash needed before it pays for itself | $139,015 |
| Startup money earned back | not in year 1 |
| Buyer panel | 0 buy · 20 pass |

## The idea

- **What it is:** A sovereign, installable **Executable Company Brain Platform** for regulated mid-market enterprises. Deployed inside the customer's own environment (air-gapped or private-VPC container, `<25` hash-pinned permissive runtime packages, zero frontier-lab data egress), Graphlode connects via opt-in sidecars to allowlisted operational systems (ERP handoffs, ticketing, CRM, finance systems, shared operational email/Slack, policy and contract stores), compiles scattered company know-how into a **Two-Tier Hybrid Graph** (Tier 1: deterministic `PostgreSQL 17` + `Apache AGE` structural graph and closed-AST `SAVEPOINT` policy compiler; Tier 2: `pgvector` evidence store with exact source provenance) plus versioned **Executable Skills (`.md`)**, and enforces every AI agent or worker recommendation through a **`<5 ms` PostgreSQL `SAVEPOINT` Business Compiler** (`0%` escaped illegal database writes) with decoupled deterministic audit trails and one-click undo.
- **Plain-English One-Line Pitch:** Graphlode installs inside a regulated company's own environment to turn scattered ERP handoffs, tickets, emails, and policies into an executable Company Brain—giving workers and AI agents verified recommendations with `0%` illegal database writes on Day 1, and certified zero-regression private model upgrades every quarter.
- **Who it is for:** Regulated mid-market enterprises (`50–1,000` employees, `A$15M–A$500M` annual revenue) across **Financial Services / Wealth / Lending**, **Insurance & Claims / MGAs**, **Healthcare & Clinical Operations**, **Logistics & Supply Chain**, and **B2B Commercial Operations** in **Australia/NZ** (`APRA CPS 230`, `Privacy Act`, `DISP`), **GCC — UAE & Saudi Arabia** (`UAE NESA` / `PDPL`, `KSA NCA ECC` / `PDPL`), and **UK/EU** (`FCA`, `DORA`, `NIS2`, `GDPR`). Primary buyers and committee stakeholders: **COOs / VPs of Operations**, **CTOs / Heads of AI & Data**, and **CISOs / Heads of Risk & Compliance** who need reliable, auditable AI execution on high-stakes operational decisions (refunds & credit approvals, pricing & discount exceptions, claims & policy adjudications, vendor invoice disputes, compliance escalations) without renting intelligence from US frontier clouds or risking unverified writes into live ERPs and finance systems. *(Fully drops the prior `v4.2` MSP/External-Odoo-only beachhead.)*
- **What it sells, at what price (AUD baseline before tax; USD, AED, SAR, GBP, and EUR parity price books):**
  - **14-Day Paid Sovereign Process Diagnostic — `A$7,500` (`100%` credited to Month 1):** Installed inside the customer's staging/VPC environment on **one high-friction operational workflow** (ERP handoffs + allowlisted email/tickets/documents). Maps actual process handoffs and policy-vs-practice contradictions, compiles their first verified Executable Skill + PostgreSQL `SAVEPOINT` Business Compiler + 50-case living eval suite, and quantifies illegal-write risk and rework before production rollout.
  - **Core Platform Subscription (Fast Loop — BYO-VPC Software) — `A$5,000/month` (`A$60,000/yr` anchor; enterprise multi-department tiers `A$9,500–A$15,000/mo`):** Runs Day 1 on off-the-shelf sovereign open-weight reasoning models (`Qwen3-8B` / `Qwen3-32B` `thinking=ON`) with zero fragile per-customer GPU RL required. Includes the Two-Tier Hybrid Graph, Executable Skills compiler, `<5 ms` PostgreSQL `SAVEPOINT` Business Compiler & MCP/API Policy Firewall (serving both external company agents and Graphlode's built-in worker recommendation/drafting loop), Operations Control Room (approvals, 60-second undo, decoupled deterministic audit trail), Option 1 allowlisted sidecar connectors (architecture-ready for Option 2 per-user ACLs via `access_scope`), and continuous living verified trace archive.
  - **Optional Turnkey Sovereign GPU Enclave Add-On — `+A$1,500/month`:** Dedicated single-tenant OVHcloud (Sydney / EU) warm-shift open-weight `vLLM` GPU enclave for non-air-gapped customers wanting zero GPU VM management.
  - **Quarterly Model Evolution & Certified Upgrade Upsell (Slow Loop — Managed Service) — `A$7,500/quarter` (`A$2,500/mo` equivalent):** High-margin recurring managed service turning silent model-upgrade and fine-tuning regressions into a retention moat. Once a customer accumulates real verified production traces inside their enclave, Graphlode runs `~90%` automated replay-harness certification + engineer-signed diff scorecards for controlled fine-tuning and zero-regression open-weight base-model upgrades (`Qwen3 → Qwen4 / Llama 5`), promoting a new model **only** when the customer's own historical traces and `SAVEPOINT` rules prove strict improvement with zero regressions.
- **Where and how:** Headquartered in Australia (**Huginn Pty Ltd** trading as **Graphlode**; `A$47/1yr` ASIC Business Name). Delivered online as a signed, air-gappable OCI/Docker container (`<25` pinned permissive dependencies) installed directly into customer VPCs/on-prem (ANZ, GCC, UK/EU) or optional OVHcloud Sydney/EU single-tenant enclaves. Customers find Graphlode through founder-led direct outbound to regulated mid-market COOs/CTOs/CISOs, open reproducible engineering benchmarks (`tau-bench` Business Compiler proof), compliance/AI-governance executive briefings, and ERP/systems-integrator referral partnerships.
- **Budget, stage, and constraints:**
  - **Team & Traction:** Solo technical founder (Australia), pre-revenue (`0` paying customers, `0` signed LOIs today), targeting **YC Spring 2027** (early February 2027). Because the warm MSP/Odoo beachhead is intentionally dropped, distribution starts cold across regulated mid-market enterprises.
  - **What is empirically proven today (`v2.1.0` shipped + Boutique Full-ERP Bake-Off, Dec 19, 2026):**
    1. Production-hardened `v2.1.0` single-engine `PostgreSQL 17` + `Apache AGE` + `pgvector` Sovereign Company Brain platform (`7 / 24` hash-pinned runtime SBOM, `15` migrations + `7` repeatable SQL modules including additive `graphlode_brain`, `FORCE RLS` + `access_scope` GUC, `SDM_ADMIN`/`AUDITOR` RBAC, Screen D Validation Workbench + Printable Diagnostic Reports, Multi-Level SOP Trace Tags into `TrajectorySink`, offline Slow-Loop `AM-Distill`/`DFSDT`/`GRPO` & `certify.py` pipeline, jump-box PII scrubber, `>=90%` branch coverage, `0` HIGH/CRITICAL CVEs).
    2. **Phase 1B Messy-Enterprise Extraction (`CRMArena-Pro` B2B Org, `660` blind tasks on CPU, zero peeking):** Ingested `5,287` nodes / `12,252` edges / `4,977` unstructured docs in `8.20s`, auto-surfaced `PROSE_VS_DATA_CONFLICT` (`30.42%` prose vs `77.13%` empirical), `HIGH_HISTORICAL_DRIFT`, and `FIELD_CONTRADICTION` (`384` records) — achieving **`100.0%`** confidential blocking, **`98.0%`** quote approval (`3.96 ms` p50), **`97.5%`** PII blocking, **`94.0%`** case routing, **`90.0%`** lead routing, and **`100.0%`** invalid-config violation recall.
    3. Isolated `graphlode-spike-v2` benchmark (`3,650` total `tau-bench` Retail + unseen Airline episodes on `L4` & `H100`, staged reproducibly in `scripts/evals/run_gpu_spike_ablations.py`): PostgreSQL `SAVEPOINT` Business Compiler cut escaped illegal database writes to **`0 / 1,940` (`0.00%`)** vs. **`25.2%`** of Retail Baseline sessions (`114` illegal writes) and **`21.0%`** of Airline Baseline sessions (`48` illegal writes) at `3.95–5.74 ms` p50 latency; on **100% unseen Airline**, zero-shot Savepoint jumped stock `Qwen3-8B` (`thinking=ON`) by **`+10.00 pp` `pass^1`** (`19.0% → 29.0%`, McNemar `p = 0.0414`, task sign `p = 0.0129`), **`2.0×` `pass^2`** (`10% → 20%`), **`9×` passing DB mutations**, and **`-100%` raw tool errors** — while empirically proving both naive SFT (`-3.05 pp`) and single-wave offline GRPO (`-4.78 pp` / `-12.17 pp` `pass@2`, `p = 0.0094`) regress working workflows without gated replay certification.
    4. **Boutique Full-ERP (`BPI 2019/2020` SAP P2P) & Active `Harness²` / 2025–2026 Teacher-Student Model Bake-Off ([EXPERIMENTS_AND_MODEL_BAKEOFF_LEDGER.md](file:///home/ubuntu/graphlode/docs/EXPERIMENTS_AND_MODEL_BAKEOFF_LEDGER.md)):** Achieved **`0 / 14,400`** escaped illegal approvals on chronological full-ERP replay (`0.005 ms` p50), **`84.33%` live `Qwen3-8B` + Brain vs. `57.67%` `Qwen3-32B-FP8` generic (`+26.66 pp`, `-82%` breaches)** across `300` future ERP cases, and Track A `arm4`/`arm5` matching & edging past `32B-FP8` at `1/4` size (`27.02%` `pass^1` / `17.29%` `pass^2`, `0 / 1,584` `arm4` mandate breaches, weights-only `arm5b` `+3.89 pp` `p = 0.024`) — with Arm 6 `Harness²` context evolution and the surveyed 2025–2026 single-H100 student upgrade (`Qwen3.5-27B`/`35B-A3B`/`GLM-4.7-Flash`/`Gemma 4 31B` + frontier teacher OPD) queued next on `lode-gpu-h100`.
  - **Honest unproven gaps today (Commercial & External Assurance):**
    1. **Commercial Traction (`0` paying customers, `0` signed LOIs):** Need `>= 2` warm Founding Design Partners validating real customer exports beyond public benchmarks.
    2. **SOC 2 Type I/II & CREST Pen-Test:** Not yet externally certified (budgeted in startup capital).
    3. **Non-Odoo First-Party Connectors:** First-party External-Odoo & Archive auto-projection plus `POST /rpc/v1/brain/ingest` sidecar intake are shipped in `v2.1.0`; additional ERP connectors (NetSuite/Salesforce/M365/Zendesk) ship as opt-in sidecars per Founding Design Partner stack.

## Summary

**Verdict: Not yet** *(computed by `compile.py`: `3` financial checks pass, `1` demand check fails — **`0 of 20` simulated cold buyers buy [`0%`, below the `25%` bar]**, and `cfo.md` flags that the `A\$48,500` startup spend earns back in Month 13 rather than Month 12, missing Year-1 payback by `-A\$1,602`).*

#### What Has to Change First (and Which Skill Changes It — Engineering Status Updated Dec 18, 2026)
Cold regulated mid-market enterprises refuse to be "Customer Zero" for an uncertified, pre-revenue vendor with `0` live references—even with a 100% money-back `A\$7,500` offline diagnostic and flat `A\$5,000/month` pricing (`100%` unstrained on Van Westendorp). Technical item **(2) CPU Phase 1B messy-data extraction + generalized `v2.1.0` Company Brain schema/Workbench** is **now complete and empirically verified** (`CRMArena-Pro` `660` tasks). Before spending the `A\$48,500` startup budget or running cold outbound, two commercial/assurance gates remain: **(1) Narrow the market & close `1–2` warm Founding Design Partners at `A\$0` upfront fee** (`/founder-board` & `/founder-launch` — pick **one** regulated vertical/workflow/region); and **(2) Complete the independent CREST pen-test and SOC 2 Type I report before cold outbound begins** (`/founder-ops` & `/founder-consumer` re-test once certifications and reference proof are in hand).

#### What Graphlode Is & Who It Is For
Graphlode (**Huginn Pty Ltd**, Australia) is an installable, sovereign **Pre-Write Policy Firewall and Executable Company Brain** that turns scattered operational policies, ERP handoffs, tickets, and emails into deterministic `<5 ms` PostgreSQL `SAVEPOINT` checks (`0%` escaped illegal database writes) and replay-certified open-weight model upgrades. It targets COOs, CTOs, and CISOs at regulated mid-market enterprises (`50–1,000` employees, `A\$15M–A\$500M` revenue across Financial Services, Insurance/Claims, Healthcare, Logistics, and B2B Ops in ANZ, GCC, and UK/EU) who cannot send operational records to US frontier clouds or tolerate per-seat/runaway credit bills.

#### The Numbers Behind the Verdict (AUD Ex-Tax)
- **Unit economics pass:** Blended ARPU **`A\$6,525/month`** (`A\$5,000/mo` Core BYO-VPC anchor + tier mix + optional `+A\$1,500/mo` OVH GPU + `A\$7,500/qtr` outcome-gated Quarterly Model Evolution) leaves **`A\$4,748.50/month` (`73%` contribution)**, breaking even at **`5` active enterprises** (capacity `25`), with **`48%` net operating margin** at `14` accounts and **`A\$46,898` Year-1 operating profit** on `A\$443,700` revenue.
- **Demand fails today:** **`0 buy · 20 pass (0%)`** on both the baseline and risk-reversed v2 cold panels (`seed 502026`), even though buyer willingness-to-pay rose (`IPP A\$4,508.75`, `PME A\$9,982.50`).

#### Where the Board and Buyer Panel Agreed — and Disagreed
- **Strong agreement:** Both the Board (`0 FUND · 1 FUND IF · 2 PASS`, `4.3/10`) and all `20/20` panelists validated the `<5 ms` PostgreSQL `SAVEPOINT` write firewall (`0 / 1,940` illegal writes on `tau-bench`) and flat `A\$5,000/mo` pricing, while rejecting cold five-vertical outreach without completed CREST/SOC 2 reports, proven Phase 1B messy-data extraction, or live regulated peer references.
- **Disagreement:** The Offers lens (`5/10 FUND IF`) and panelists saw a strong commercial wedge once offline `archive-pov`, first-party connectors, and completed certifications are in place, whereas the Monopoly (`4/10 PASS`) and Product (`4/10 PASS`) lenses argued Graphlode must cut scope aggressively to **one** vertical, **one** workflow, and **one** core product (shelving GPU hosting and quarterly fine-tuning services) to survive incumbent ERP and Credal.ai/Cohere North competition.

#### Biggest Risk & Mitigation
The `#1` risk is burning **`A\$139,015` peak working capital** (`A\$48,500` startup + 6 months of cold burn) into a `0%`-converting cold enterprise wall. Mitigation: enforce the **`< A\$500` 3-week real-world validation test** in [launch.md](file:///home/ubuntu/graphlode/founder/launch.md) (`25` executive calls + live pricing page + CPU Phase 1B proof), gating all `A\$48.5K` spend strictly on signing `>= 2` written Founding Design Partners and `>= 3` conditional cold diagnostic commitments.

#### What You Need to Start & The One Thing to Do This Week
- **To start full execution:** **`A\$139,015`** peak working capital (covering `A\$48,500` startup spend + Month-6 trough) *only after* the `< A\$500` pre-spend validation test clears.
- **The one thing to do this week (`Dec 18–24, 2026`):** With **Phase 1B CPU messy-data extraction and `v2.1.0` Company Brain Core now complete**, register `graphlode.com` + ASIC Business Name (`A\$47`), put up the real-price landing page, and book the first `10` warm + `15` cold executive calls to secure `2` Founding Design Partners on **one** narrowed workflow before spending a dollar on CREST/SOC 2.

*Simulated buyer panel and projected financial inputs only; real customers, written quotes, and qualified Australian legal, accounting, and tax advice must confirm every assumption before spending capital.*

## What the board said

* **Vote:** **0 FUND · 1 FUND IF · 2 PASS**
* **Average Score:** **4.3 / 10**
  * **Offers Lens ([offers.md](file:///home/ubuntu/graphlode/founder/board/offers.md)):** `5 / 10` — **FUND IF**
  * **Monopoly Lens ([monopoly.md](file:///home/ubuntu/graphlode/founder/board/monopoly.md)):** `4 / 10` — **PASS**
  * **Product Lens ([product.md](file:///home/ubuntu/graphlode/founder/board/product.md)):** `4 / 10` — **PASS**

> A `PASS` is a result, not a failure. All three lenses acknowledged the genuine empirical strength of the `<5 ms` PostgreSQL `SAVEPOINT` Business Compiler (`0 / 1,940` escaped illegal database writes; `+10.00 pp` `pass^1` and `2×` `pass^2` zero-shot on unseen Airline) and the unseen engineering craft in `v0.2.1` (`7 / 24` hash-pinned SBOM, `140 / 140` tests, `0` CVEs), while rejecting the current v5.0 horizontal scope.

---

### 1. Shared Risks Raised by Multiple Board Members (Most Dangerous First)

1. **Abandoning a Small Dominatable Niche for Five Verticals × Three Regions Cold *(Raised by All 3 Lenses)*:**
   * Dropping the warm beachhead leaves a solo, pre-revenue team (`0` customers, `0` LOIs, no SOC 2 Type I/II or CREST pen-test) selling `A$60K–A$180K/yr` operational middleware cold to three-executive regulated buying committees (COO, CTO, CISO) across Financial Services, Insurance/MGAs, Healthcare, Logistics, and B2B Commercial Ops in ANZ, GCC, and UK/EU simultaneously.
   * Vertically, this destroys shared schema/connector economies and invites direct collision with entrenched ERPs, enterprise AI workspaces, and process-mining incumbents.
2. **Unbuilt Front-Door Ingestion (`Phase 1B`), Unbuilt v2 Schema, and a `29.00%` Unseen Task-Completion Ceiling *(Raised by All 3 Lenses)*:**
   * The actual customer-facing product—extracting messy unwritten rules from real ERP handoffs, emails, Slack, and documents (`Phase 1B`), the generalized v2 schema (`v0.2.1` still carries legacy MSP columns `agreement_id`, `engineer_id`, `debit_hours`), and the Operations Control Room UI—does not exist yet.
   * Even on clean unseen Airline tasks with the `SAVEPOINT` compiler active, `71%` of runs still fail `pass^1` (`29.00%` pass) and `80%` fail `pass^2` (`20.00%` pass). Preventing `100%` of illegal writes satisfies compliance, but operators abandon an approval queue that fails seven out of ten tasks.
   * If Phase 1B cannot automate rule extraction on messy real data, every `A$7,500` diagnostic and `A$7,500/quarter` model certification degenerates into a linear, low-margin services consultancy.
3. **High Buyer Friction & Unowned Deployment Seams *(Raised by All 3 Lenses)*:**
   * *Sidecar connector seam:* Pushing ERP/email/Slack connectors into third-party Singer/MCP/CDC sidecars undermines both end-to-end reliability and the `<25`-dependency CISO SBOM pledge when unvetted connector packages enter the VPC.
   * *External ERP "60-second undo" seam:* A PostgreSQL `SAVEPOINT` rolls back Graphlode's internal database, not a live external ERP, finance ledger, or claims system—requiring either hold queues (live-state drift) or fragile per-ERP compensating reversals.
   * *Cold onboarding delay & zero diagnostic risk reversal:* Asking a cold regulated buyer with zero security certifications to pay `A$7,500` upfront (with no refund guarantee), clear CISO review, provision a VPC + GPU, and wire live ERP/mailbox access stretches "14 days" into months of InfoSec stall—even though literal zero-network `archive-pov` (`network_mode: "none"`) already exists.
4. **Contradicted `A$7,500/quarter` Fine-Tuning Upsell & Solo-Founder Four-Product Overload *(Raised by Offers & Product; Margin Risk Echoed by Monopoly)*:**
   * Pitching a separate `A$7,500/quarter` (`A$2,500/mo`) "Quarterly Model Evolution & Certified Upgrade" managed service that includes controlled fine-tuning contradicts the brief's own benchmark data, where both SFT (`-3.05 pp`) and single-wave offline GRPO (`-4.78 pp` `pass^1`, `-12.17 pp` `pass@2`, `p = 0.0094`) regressed in-domain Retail workflows.
   * Trying to simultaneously build unstructured process discovery, a headless API/MCP policy firewall, an employee Control Room UI, managed OVHcloud GPU enclaves (`+A$1,500/mo`), and quarterly white-glove model evolution exceeds solo bandwidth ahead of YC Spring 2027.
5. **Replicable Open Primitives, Zero Cross-Tenant Network Effects, and Month-6 ERP Copycat Risk *(Raised by Monopoly)*:**
   * Strict air-gapped single-tenant enclaves forbid cross-customer data pooling, eliminating cross-customer network effects by design. Publishing open `tau-bench` `SAVEPOINT` blueprints hands well-funded ERP incumbents (who already own the primary live transactional ledger) the exact recipe unless Graphlode builds compounding vertical policy libraries and cross-system lock-in first.

---

### 2. Key Disagreements Preserved Across the Board

* **`Offers (5/10 · FUND IF)` vs. `Monopoly (4/10 · PASS)` & `Product (4/10 · PASS)` on Recoverability of the Commercial Wedge:**
  * *Offers Lens* sees a salvageable high-ticket wedge (`A$7,500` diagnostic → `A$5,000/mo`) if Graphlode immediately narrows to one vertical/workflow/geography, defaults the diagnostic to zero-network `archive-pov` scrubbed exports to slash buyer effort, and adds a hard money-back diagnostic guarantee plus real cohort scarcity.
  * *Monopoly Lens* votes **PASS** because even a risk-reversed diagnostic does not fix the absence of a dominatable small market, cold multi-committee enterprise distribution, or ten-year durability against native ERP sandboxes.
  * *Product Lens* votes **PASS** and disagrees with keeping a broad multi-component "Company Brain" stack at all—insisting Graphlode cut 80% of its scope to pick **either** a headless API/MCP pre-write `SAVEPOINT` firewall **or** a single-workflow operational tool, replace third-party sidecars with one first-party audited connector, and cut both the `+A$1,500/mo` GPU enclave and `A$7,500/quarter` fine-tuning upsell.

---

### 3. Merged Board Conditions Checklist (To Clear Across the Rest of the Pack)

- [ ] **1. Narrow to One Dominatable Wedge (1 Vertical × 1 High-Cost Cross-System Workflow × 1 Starting Region):** Validate reachable account count, urgency of pain, and competitor positioning/pricing via `/founder-competitors` and `/founder-consumer` rather than pitching five verticals across three continents cold.
- [ ] **2. Complete Competitor & Copycat Defense Audit (`/founder-competitors`):** Map existing enterprise AI workspaces, process miners, ERP native AI, and policy-guardrail vendors, their public prices, customer complaints, and why an incumbent ERP cannot trivially copy Graphlode in month six.
- [ ] **3. Validate Cold Enterprise Buyer Willingness-to-Pay, Accuracy Bar & Upsell Demand (`/founder-consumer` & `/founder-pricing`):** Test cold COO/CTO/CISO acceptance of `A$7,500` diagnostic + `A$5,000/mo` core + `+A$1,500/mo` GPU + `A$7,500/quarter` model evolution, identify the minimum acceptable task-completion bar (above `29%`), and verify whether `A$7,500/quarter` should be folded into core retention until fine-tuning beats stock models.
- [ ] **4. Rebuild the Offer Stack Around Low-Effort `archive-pov` Diagnostic & Hard Risk Reversal (`/founder-offer`):** Default the 14-day diagnostic to zero-network `archive-pov` (`network_mode: "none"`) scrubbed exports, add an explicit money-back/fee-waiver guarantee, add honest solo capacity scarcity, close the third-party sidecar CISO SBOM gap, and clarify how external ERP undo works safely.
- [ ] **5. Prove Cold Enterprise Unit Economics, CAC & Certification Capital (`/founder-cfo`):** Model fully loaded cold-outbound enterprise CAC, diagnostic delivery hours, quarterly engineer-sign-off labor, OVHcloud GPU margins, and upfront SOC 2 Type I/II + CREST pen-test capital.
- [ ] **6. Prove Phase 1B Front-Door Rule Extraction & Generalized v2 Core Before Live Sales:** Benchmark automated multi-source rule & contradiction extraction on real messy data, verify operator-usable assisted accuracy well above `29%`, generalize the `v0.2.1` schema, and replace unvetted sidecars on the initial wedge with a first-party audited connector.
- [ ] **7. Close `>= 3` Cold Paid Diagnostics (`A$7,500`) Before Scaling Spend (`/founder-launch`):** Prove real regulated buyers will pay cold cash before spending capital on multi-region expansion or custom RL infrastructure.

---

### 4. The Strongest Version of This Business the Board Can See

The strongest version of Graphlode is **not** a five-vertical, three-continent "Company Brain Platform" with bundled GPU hosting and quarterly fine-tuning services; it is a **ruthlessly focused, sovereign Pre-Write Policy Compiler & Exception Verification Engine for one regulated vertical and one high-cost cross-system operational workflow in one starting region (ANZ)** — describable in one plain sentence and entered through a **risk-reversed, zero-network `archive-pov` 14-day diagnostic** (`A$7,500`, full refund if it fails to surface verified policy-vs-practice contradictions and deliver a working compiled skill + `50`-case replay suite). It builds and proves **Phase 1B** extraction + a **first-party audited connector** for that single anchor ERP/workflow stack so the entire VPC footprint clears CISO review cleanly without sidecar SBOM holes, keeps quarterly open-weight base-model replay certification (`Qwen3 → Qwen4`) folded into core retention (until controlled fine-tuning empirically beats stock models with zero regressions), and compounds defensible vertical policy libraries across lookalike regulated enterprises before expanding laterally to workflow #2, vertical #2, and international regions.

## The competition

* **Research Date:** December 17, 2026
* **Comparable Benchmark Buyer:** Regulated mid-market enterprise (**`250` total employees**, `~50–100` active operations/approver staff, **`A$50M–A$150M` revenue**) in ANZ, GCC, or UK/EU under `APRA CPS 230` / `DISP` / `UAE NESA` / `KSA NCA ECC` / `FCA` / `DORA` / `NIS2`.
* **Currency Conversion Basis:** `1 USD ≈ 1.54 AUD`, `1 EUR ≈ 1.65 AUD`. All competitor facts, prices, ratings, and quotes below come strictly from public sources verified December 2026.
* **Graphlode v5.0 Benchmark Offer:** **`A$7,500`** 14-day Paid Sovereign Process Diagnostic (`100%` credited to Month 1) $\rightarrow$ **`A$5,000/month`** (`A$60,000/yr`) BYO-VPC Core Platform (`+A$1,500/mo` optional OVHcloud Sydney/EU GPU enclave) + **`A$7,500/quarter`** (`A$2,500/mo` eq.) Quarterly Model Evolution & Certified Upgrade upsell.

---

### 1. Competitor Table (Sorted by Directness)

Mirrors [competitors.csv](file:///home/ubuntu/graphlode/founder/competitors.csv).

| Competitor | Type | Deployment & Sovereignty | Price for Comparable `250`-Person Mid-Market Firm | What It Sells | Verbatim Positioning Line | Public Rating & Review Count |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **[Palantir Foundry + AIP](https://www.palantir.com/platforms/aip/)** | **Direct** | Cloud, On-Prem, & Fully Air-Gapped via Apollo + self-hosted LLMs ([palantir.com](https://www.palantir.com/platforms/aip/)) | **Quote-only:** Market/G-Cloud benchmarks start at **`~US\$10K–US\$50K+/mo`** (`~A\$15.4K–A\$77K+/mo`) scaling to `$1M+/yr` + Foundry compute-seconds ([palantir.com](https://www.palantir.com/platforms/aip/), [G2](https://www.g2.com/products/palantir-foundry/reviews?qs=pros-and-cons)) | Operational Ontology, AIP agents, custom workflows, and air-gapped LLM compute modules | *"Sovereign AI Systems for Every Decision."* ([palantir.com](https://www.palantir.com/platforms/aip/)) | **4.0/5** (`41` reviews on [G2](https://www.g2.com/products/palantir-foundry/reviews?page=3)) |
| **[Cohere North (`North 2`)](https://cohere.com/north)** | **Direct** | Customer VPC, On-Prem bare metal, & **Fully Air-Gapped** ([cohere.com/north](https://cohere.com/north)) | **Quote-only enterprise** (no public tiers; dedicated Model Vault instances `~US\$3–US\$7+/hr` = `~A\$3.4K–A\$8K+/mo` per instance atop platform fee) | Private/air-gapped agentic AI workplace, cross-session memory, enterprise connectors, model-agnostic governance | *"North 2: Enterprise AI Without Compromises."* ([cohere.com/north](https://cohere.com/north)) | **Not rated** on G2 (`0` reviews — *thin*) |
| **[Credal.ai](https://www.credal.ai/)** | **Direct** | Cloud, Managed Single-Tenant, **In-VPC**, & **Air-Gapped On-Prem**; SOC 2 Type II + PCI pen-test ([credal.ai](https://www.credal.ai/)) | **Quote-only annual enterprise contract** (scales by users, deployment mode, API/token volume) | Enterprise AI control plane, governed MCP server gateway, dynamic Okta/SCIM permission inheritance, PII redaction, SIEM audit logs | *"Context in. Accurate, cost-efficient agents out."* ([credal.ai](https://www.credal.ai/)) | Gartner Peer Insights listed (*public G2 review corpus thin*) |
| **[Glean](https://www.glean.com/)** | **Direct** | Multi-tenant SaaS or **Managed Customer-Hosted AWS/GCP VPC** (requires remote vendor management; **no offline bare-metal air-gap**) | **Quote-only:** Benchmarks cite `US\$35–US\$50/user/mo` with `US\$25K–US\$50K` ACV floor $\implies$ **`~US\$8,750–US\$12,500/mo`** (`~A\$13.5K–A\$19.3K/mo` at `250` users) + pooled FlexCredits | Permission-aware enterprise search, assistant, and knowledge-grounded agents across `100+` SaaS apps | *"The enterprise AI that works"* ([glean.com](https://www.glean.com/)) | **4.7/5** (`338` reviews on [G2](https://www.g2.com/products/glean-technologies-glean/reviews?qs=pros-and-cons)) |
| **[Dust](https://dust.tt/)** | **Direct** | **Cloud SaaS only** (`US`/`EU` hosting; **no self-hosted or customer VPC**) ([dust.tt](https://dust.tt/)) | **Published:** `US\$24–US\$30/seat/mo` Pro (`~US\$6,000–US\$7,500/mo` = **`~A\$9.2K–A\$11.6K/mo`** at `250` seats); `US\$120–US\$150/seat` Max; custom Enterprise | Multiplayer multi-model AI agents connected to Slack, Drive, Notion, Salesforce & Zendesk | *"Multiplayer AI for human-agent collaboration"* ([dust.tt](https://dust.tt/)) | **4.6–4.9/5** ([G2](https://www.g2.com/products/dust-dust/reviews?qs=pros-and-cons)) |
| **[Celonis Process Intelligence](https://www.celonis.com/)** | **Indirect** | Cloud & hybrid enterprise (multi-year non-cancelable contracts, often via Big-4 SIs) | **Quote-only enterprise** priced on Analyzed Process Capacity (APC) data volume & source connectors (widely reported as six-figure enterprise spend) | ERP event-log process mining, Context Model digital twin, bottleneck detection, agent enablement | *"Give every organization the freedom to reimagine how work gets done."* ([celonis.com](https://www.celonis.com/)) | **4.5/5** (`389` reviews on [G2](https://www.g2.com/products/celonis/reviews?qs=pros-and-cons)) |
| **[Microsoft 365 Copilot + Copilot Studio](https://www.microsoft.com/en-us/microsoft-copilot/microsoft-copilot-studio)** | **Indirect** | Azure regional cloud (EU Data Boundary; **no air-gapped local weights**) | **Published:** `US\$30/user/mo` M365 Copilot (`US\$7,500/mo` = **`~A\$11.6K/mo`** at `250` users) + `US\$200/25K` Copilot Credits or **uncapped Azure PAYG `US\$0.01/credit`** (`100` credits/reasoning turn) | M365 Copilot + low-code autonomous agent studio integrated with SharePoint, Teams & Dataverse | *"Build agents that automate business processes"* ([microsoft.com](https://www.microsoft.com/en-us/microsoft-copilot/microsoft-copilot-studio)) | **4.4/5** (`191` reviews on [G2](https://www.g2.com/products/microsoft-microsoft-copilot-studio/reviews?page=6&qs=pros-and-cons)) |
| **[ServiceNow Now Assist + AI Agents](https://www.servicenow.com/)** | **Indirect** | Enterprise Cloud SaaS | **Quote-only:** Benchmarks cite `~US\$70–US\$200+/fulfiller/mo` (`~A\$10.8K–A\$30.8K+/mo` for `100` fulfillers) + Assist pools (custom agents require top `Prime` tier) | Enterprise ITSM/CSM/ops platform with native AI Agents, Agent Studio, and AI Control Tower | *"Put AI to work for people"* ([servicenow.com](https://www.servicenow.com/)) | **4.3–4.5/5** (G2) |
| **[UiPath Agentic Automation](https://www.uipath.com/)** | **Indirect** | Cloud & hybrid enterprise | **Quote-only ELA** (`~US\$420/mo` developer seat baseline + bot capacity, AI units, & Maestro orchestration) | Enterprise RPA bots, Maestro multi-agent orchestration, and human-in-the-loop workflows | *"Agentic AI pilots are not enough."* ([uipath.com](https://www.uipath.com/)) | **4.6/5** (`6,000+` ecosystem reviews on G2) |
| **[Databricks Mosaic AI + LangSmith](https://www.databricks.com/)** | **Indirect** | Cloud / Customer VPC | **Published:** Serverless DBU consumption; LangSmith `US\$39/seat/mo` Plus + trace overages or custom Enterprise annual contract | Developer LLM evaluation, trace observability, model serving, and fine-tuning plumbing | *"Data Intelligence Platform"* ([databricks.com](https://www.databricks.com/)) | **4.5/5** (G2) |
| **[DIY Self-Hosted `n8n` + Open-Weight LLM + RAG](https://n8n.io/)** | **Substitute** | Self-hosted Docker/VM (fair-code Sustainable Use License) | **Published:** `€0` Community or **`€667/mo` (`~A\$1,100/mo`)** Self-Hosted Business + GPU infra **+ `~A\$150K–A\$300K/yr` (`1–2` internal engineers)** | General-purpose visual workflow orchestrator wired manually to local LLMs & ERP webhooks | *"Build the agent. Understand its workflow."* ([n8n.io](https://n8n.io/)) | **4.7–4.8/5** (`330+` reviews on G2) |
| **Manual Approval Queues, Spreadsheets & Periodic Audit** | **Substitute** | In-house operations & compliance staff | **`A\$0` software**, plus **`A\$120K–A\$360K+/yr`** (`1–3` FTE manual cross-checking) + unmitigated error/compliance leakage | Human review of tickets, emails, PDF policies, and manual ERP/finance exception approvals | *N/A (Status quo)* | *N/A* |

---

### 2. Price Range for the Comparable Item (`250`-Person Regulated Mid-Market Enterprise)

Normalizing across direct enterprise AI workspaces / agent platforms and realistic substitutes (`1 USD ≈ 1.54 AUD`, `1 EUR ≈ 1.65 AUD`):

- **Lowest (DIY / Entry Tools):** **`A$1,100/month`** software-only (`n8n` Self-Hosted Business `€667/mo`) or `~A$3,200/month` (`US$25K/yr` floor for small-team Glean), **rising to `A$13,600–A$26,100/month` all-in** once `1–2` internal AI/DevOps engineers are counted for DIY.
- **Median (Direct Mid-Market Enterprise AI Platform at `250` Users):** **`A$9,200–A$19,300/month`** (`Dust Pro` `~A$9.2K–A$11.6K/mo`; `M365 Copilot` base `~A$11.6K/mo` before Copilot Credits; `Glean` `~A$13.5K–A$19.3K/mo` before FlexCredits).
- **Highest (Enterprise Sovereign / Process Suites):** **`A$15,400–A$77,000+/month`** (`Palantir Foundry/AIP` mid-market entry `US$10K–US$50K+/mo` to `$1M+/yr`; `Celonis` / `ServiceNow Prime` / `UiPath ELA` multi-year enterprise deals; plus documented **`US$47,000` / `A$100,000+` single-month runaway Copilot Studio PAYG bills**).

**Pricing Takeaway for `/founder-pricing`:** At **`A$5,000/month`** (`A$60,000/yr` flat BYO-VPC software — zero per-seat tax, zero runaway credit meters) or **`A$7,500/month` effective** with Quarterly Model Evolution (`A$9,000/month` with hosted GPU + Quarterly Evolution), Graphlode undercuts `250`-seat Glean/Dust/Copilot/Palantir deployments by **`35%–70%`** while staying well below the `~A$150K–A$300K/yr` cost of building and maintaining a DIY internal AI engineering stack.

---

### 3. Positioning Map (Text)

The two axes that separate winners from shelfware for a regulated COO + CTO + CISO buying committee are:
- **Horizontal Axis (X) — Sovereignty & Cost Predictability:** Multi-Tenant Cloud / Per-Seat + Uncapped Token Meters (`Left`) $\longleftrightarrow$ Air-Gapped / Customer-VPC Flat-Fee Sovereign Stack (`Right`).
- **Vertical Axis (Y) — Execution Safety & Deterministic Verification:** Read-Only Search / Probabilistic Prompt Agents (`Bottom`) $\longleftrightarrow$ Deterministic Pre-Write Transactional Policy Compiler (`0%` Illegal Writes) + Replay-Gated Upgrades (`Top`).

```text
               DETERMINISTIC PRE-WRITE POLICY COMPILER + REPLAY-GATED UPGRADES
                                              ▲
                                              │
                                              │                  ★ [GRAPHLODE v5.0]
                                              │                  (<5 ms PG17 SAVEPOINT Compiler,
                                              │                   0/1,940 illegal DB writes,
                                              │                   replay-gated model upgrades,
                                              │                   flat A$5K/mo BYO-VPC;
                                              │                   Phase 1B ingestion still unproven)
                                              │
                                              │     [Palantir Foundry + AIP]
                                              │     (Ontology + air-gapped Apollo +
                                              │      operational actions, but A$15K-A$77K+/mo
                                              │      + heavy engineer lock-in)
                                              │
  ◄───────────────────────────────────────────┼───────────────────────────────────────────►
  MULTI-TENANT CLOUD / PER-SEAT               │             AIR-GAPPED / IN-VPC SOVEREIGN
  & METERED CREDIT BILLING                    │             FLAT-FEE PREDICTABLE INFRA
                                              │
   [ServiceNow / UiPath / Celonis]            │     [Credal.ai]          [Cohere North 2]
   (Strong ERP/ITSM orchestration or          │     (In-VPC/air-gap      (Air-gapped private
    process mining, but high TCO,             │      MCP gateway +        workplace + agents,
    long ETL setup, prompt-level AI)          │      Okta ACLs, no        enterprise custom quote,
                                              │      SQL SAVEPOINT        no SQL SAVEPOINT
   [M365 Copilot Studio]   [Glean]            │      write compiler)      write compiler)
   (Runaway PAYG bills,    (4.7/5 search,     │
    cloud-bound, weak       VPC managed,      │     [DIY n8n + Local LLM + RAG]
    external ERP auth)      hallucinations)   │     (Sovereign & cheap license, but 1-2 FTE
                                              │      engineering burden, zero rollback compiler)
   [Dust]                  [Databricks/LS]    │
   (Cloud-only, steep       (Raw ML eval      │     [Manual Approval Queues & Audits]
    prompt tuning,           plumbing only)   │     (100% sovereign, slow & leaky)
    expiring credits)                         ▼
                    READ-ONLY SEARCH / PROBABILISTIC PROMPT WRAPPERS
```

---

### 4. Customer Complaints (Ranked, with Counts & Linked Verbatim Quotes)

1. **Unpredictable Consumption / Credit Bills & Prohibitive Enterprise Pricing (`11` G2 cost mentions on Glean; `5` G2 cost mentions on Palantir Foundry; widespread 2025–2026 Reddit/consulting reports on Copilot Studio; recurring G2 cost cons on Celonis & UiPath):**
   - *Verbatim Quotes:*
     - *"I think the cost of subscription is on higher side. Since it indexes data across multiple apps and software's as it may lead to confidential risks."* — `seenu s.`, Enterprise, [G2 Glean Reviews](https://www.g2.com/products/glean-technologies-glean/reviews?qs=pros-and-cons)
     - *"Unfortunately, everyone needs their own license to fully leverage the benefits of using Glean. For a large company, that can be a significant investment"* — Verified Mid-Market User, [G2 Glean Reviews](https://www.g2.com/products/glean-technologies-glean/reviews?qs=pros-and-cons)
     - *"It's quite expensive, and it takes a lot of time to build and set up the ETL."* — Verified Enterprise User, [G2 Celonis Reviews](https://www.g2.com/products/celonis/reviews?qs=pros-and-cons)
     - *"With pay-as-you-go, there is no ceiling. The meter runs, and the bill follows at the end of the month."* — Analysis of the `US$47,000` single-agent Copilot Studio Azure bill, [Bane Consulting](https://www.banecs.com/post/how-a-single-copilot-studio-agent-can-generate-a-47000-azure-bill)
2. **AI Hallucinations, Unreliable Field Updates & Lack of Verifiable Execution Trust (`22` G2 inaccuracy mentions on Glean; `13` G2 agent-setup/tuning mentions on Dust; recurring hallucination cons on ServiceNow):**
   - *Verbatim Quotes:*
     - *"I find it slow and sometimes it hallucinates."* — Verified Enterprise User, [G2 Glean Reviews](https://www.g2.com/products/glean-technologies-glean/reviews?qs=pros-and-cons)
     - *"Sometimes its AI results are not accurate"* — Verified Mid-Market User, [G2 Glean Reviews](https://www.g2.com/products/glean-technologies-glean/reviews?qs=pros-and-cons)
     - *"The initial setup and prompt tuning needed to get custom agents reliably updating the right HubSpot fields, plus having to double-check that it matches..."* — Ayesha N., [G2 Dust Reviews](https://www.g2.com/products/dust-dust/reviews?qs=pros-and-cons)
3. **Steep Learning Curve & Hidden Dependency on Dedicated Engineers (`21` G2 onboarding/learning-curve mentions on Dust; `12` G2 steep-learning-curve mentions on Palantir Foundry; recurring G2 learning-curve cons on Celonis, UiPath & n8n):**
   - *Verbatim Quotes:*
     - *"I find Palantir Foundry not that intuitive as a regular user, so those of us who aren't engineers can't take full advantage of it. We have to rely on our operations data specialist to start building dashboards."* — Fernando J., Compliance Ops Specialist (`11/18/2026`), [G2 Palantir Foundry Reviews](https://www.g2.com/products/palantir-foundry/reviews?qs=pros-and-cons)
     - *"I think Dust could be more intuitive. New users sometimes take a long time to learn how to use it."* — Andrés C., Mid-Market, [G2 Dust Reviews](https://www.g2.com/products/dust-dust/reviews?qs=pros-and-cons)
     - *"While Dust makes it easy to get basic AI agents up and running, things become a little more challenging when you move beyond simple Q&A bots..."* — Gourav S., [G2 Dust Reviews](https://www.g2.com/products/dust-dust/reviews?qs=pros-and-cons)
4. **Complex, Slow Data Integration & ETL Setup (`6` G2 integration-setup mentions on Celonis; recurring setup cons on Palantir Foundry & ServiceNow):**
   - *Verbatim Quotes:*
     - *"For me, the initial hurdle is relatively high: I first have to understand how data models and dashboards are built and how the tool works... The initial setup was also relatively complex."* — Verified Enterprise User (`11/3/2026`), [G2 Celonis Reviews](https://www.g2.com/products/celonis/reviews?qs=pros-and-cons)
     - *"Time required to implement the tool for processes"* — Justyna S., Enterprise, [G2 Celonis Reviews](https://www.g2.com/products/celonis/reviews?qs=pros-and-cons)
5. **Cloud-Only / Managed-Access Sovereignty Limits (`Dust` cloud-only; `Glean` managed VPC requires remote vendor operational access and lacks bare-metal air-gap; `M365 Copilot Studio` cloud-bound):**
   - Public docs confirm [Dust](https://dust.tt/) offers zero self-hosted/VPC option, and [Glean](https://www.glean.com/) Customer-Hosted VPC still requires remote vendor service-account management and does not support disconnected bare-metal air-gaps.

---

### 5. The Gap — Brutally Honest Assessment

**First, an honest warning (confirming the Board's concern):** The horizontal **"Company Brain / Enterprise AI Workspace"** category is **NOT** uncontested—it is fiercely crowded. **Glean**, **Dust**, **Microsoft Copilot Studio**, **Cohere North 2**, **Credal.ai**, **Palantir AIP**, **Celonis**, **ServiceNow**, and **UiPath** already spend hundreds of millions targeting the exact same COO/CTO/CISO budget. Even **"air-gapped / in-VPC deployment"** is no longer unique on its own—**Palantir AIP**, **Cohere North 2**, and **Credal.ai** already ship air-gapped/in-VPC deployments (and Credal already has SOC 2 Type II + PCI pen-test + dynamic Okta/SCIM permissions).

**Where the real, evidence-backed gap actually sits:**
1. **Deterministic Pre-Write Transactional Policy Verification (`0%` Illegal Writes) at Mid-Market Flat Pricing:** Every search/agent workspace (`Glean`, `Dust`, `Copilot Studio`, `Cohere North`, `Credal.ai`) relies on probabilistic prompt guardrails or read-time access permissions; none compiles messy business policies into a **`<5 ms` PostgreSQL `SAVEPOINT` dry-run business compiler** that mathematically blocks illegal writes before touching permissive ERP/finance APIs (`0 / 1,940` escaped illegal writes; `+10.0 pp` `pass^1` & `2×` `pass^2` zero-shot on unseen Airline).
2. **Mid-Market Price Predictability Without Per-Seat Taxes or Runaway Credit Bills:** Regulated `50–1,000`-person companies are priced out of Palantir (`A$15.4K–A$77K+/mo`) and Celonis (six-figure multi-year ETL), burned by uncapped Copilot Studio PAYG bills (`US$47K`–`A$100K+`), and forced to pay per-seat across 250 staff on Glean (`A$13.5K–A$19.3K/mo`) or Dust (`A$9.2K–A$11.6K/mo`). Flat `A$5,000/month` BYO-VPC software with zero per-seat meter hits an underserved mid-market pocket.
3. **Replay-Certified Zero-Regression Model Upgrades:** None of the incumbent workspaces turns verified historical operations traces into an automated regression gate certifying open-weight model upgrades (`Qwen3 → Qwen4`) before cutover.

**Bottom line on the gap:** There **is** a genuine architectural and pricing gap—**specifically for high-stakes transactional operational workflows where illegal writes carry financial or regulatory penalties**—NOT for generic company search or Q&A chat. If Graphlode pitches itself as a broad "Company Brain for everything," buyers will compare it directly to Glean, Credal, Cohere North, and Copilot Studio and pass on connector count and SOC 2 maturity.

---

### 6. The Threat: Who Could Copy Graphlode Fastest, and How

1. **Fastest Direct Threat — [Credal.ai](https://www.credal.ai/) (`6–9 months`):** Already ships in-VPC and air-gapped deployments, a governed MCP server gateway, dynamic Okta/SCIM permission inheritance, SIEM audit logs, SOC 2 Type II, and PCI pen-testing. Adding a pre-write deterministic policy dry-run layer inside its MCP gateway is a direct one-step extension into Graphlode's core wedge.
2. **Fastest Down-Market Sovereign Threat — [Cohere North 2](https://cohere.com/north) & [Palantir AIP](https://www.palantir.com/platforms/aip/) (`9–15 months`):** Both already own air-gapped regulated enterprise credibility. Palantir's Ontology already supports deterministic action validation (at 5×–20× the price), and Cohere North 2 already controls local open/private weights and governance—either could package a lightweight mid-market policy-verification bundle.
3. **Fastest Structural Incumbent Threat — Native ERP / Core System Vendors (`ServiceNow`, `SAP`, `NetSuite`, `Salesforce`, `Odoo`) (`12–18 months`):** Because they own the authoritative primary transactional database, adding native dry-run pre-commit sandboxes directly inside their own databases eliminates shadow-sync lag and external undo fragility—meaning Graphlode's durable defense MUST rest on **cross-system policy verification** (joining ERP records + email/Slack approvals + external PDF contracts/regulations that no single ERP owns alone).

## The buyer panel

**0 buy · 20 pass** (0% buy) out of 20 simulated buyers. Seed 502026, so the same cards can be dealt again.

These are simulated buyers, not customers. Use this to find objections and weak spots, then confirm the big ones with real people before you spend.

### By segment

| group | buyers | buy rate |
| --- | ---: | ---: |
| Regulated Mid-Market CTO or Head of AI & Data Engineering (evaluating sovereign open-weight models, MCP/agent guardrails, and predictable flat-fee infra vs runaway cloud credits) | 5 | 0%  (thin) |
| Healthcare, Logistics & B2B Commercial Operations VP or Operations Director (Privacy Act / PDPL / GDPR / NIS2, 50-1,000 staff, ERP/ticketing/invoice/pricing exception workflows) | 5 | 0%  (thin) |
| Financial Services, Wealth & Insurance COO or VP of Operations (APRA CPS 230 / FCA / DORA / UAE NESA / KSA NCA, 50-1,000 staff, high-volume claims, credit, refund & compliance exception handoffs) | 6 | 0%  (thin) |
| Regulated Enterprise CISO or Head of Risk & Compliance (veto holder on data residency, air-gapped deployment, SOC 2 / pen-testing, third-party sidecars, and deterministic AI write-path auditability) | 4 | 0%  (thin) |

### By buying behaviour

| group | buyers | buy rate |
| --- | ---: | ---: |
| Proof-first skeptic of unproven AI & fine-tuning hype | 3 | 0%  (thin) |
| Burned by per-seat AI bloat & runaway PAYG credit bills | 3 | 0%  (thin) |
| Paranoid about AI hallucinations writing bad ERP/finance data | 4 | 0%  (thin) |
| Strict sovereign CISO / compliance gatekeeper | 4 | 0%  (thin) |
| Exhausted by Palantir/Celonis/DIY engineering & ETL complexity | 3 | 0%  (thin) |
| Pragmatic workflow-first operations leader | 3 | 0%  (thin) |

### By income

| group | buyers | buy rate |
| --- | ---: | ---: |
| $283,000 to $366,000 | 7 | 0%  (thin) |
| under $283,000 | 6 | 0%  (thin) |
| $366,000 and up | 7 | 0%  (thin) |

### Why they pass

| reason | buyers | in their words |
| --- | ---: | --- |
| trust | 20 | "The flat sovereign pricing, zero-network offline diagnostic, and outcome-gated optimization fit our exact compliance headaches, so price is not the issue. I am passing for now because I will not spend two weeks of senior engineering, InfoSec, and ops team bandwidth—plus vendor onboarding for a A$7,500 PO—being customer zero for a pre-revenue vendor with only a SOC 2 engagement letter and a synthetic tau-bench score." (P001) · "I like the flat A$5,000/month pricing with no per-seat or consumption surprises, especially after IT and finance just pushed back on our Copilot and Glean spend. Even with the offline diagnostic and money-back guarantee, I cannot put my credibility on the line to be a pre-revenue vendor's founding guinea pig when SOC 2 is still just an engagement letter and the proof so far is a benchmark rather than live regulated ERP deployments." (P002) |

### Why they buy

| reason | buyers | in their words |
| --- | ---: | --- |

### What would flip a no

- At least one live referenceable deployment in a regulated enterprise alongside a completed SOC 2 report and finished CREST pentest my CISO can inspect upfront before we commit team time or a PO.
- Completed CREST and SOC 2 reports already in hand plus two live referenceable mid-market ops customers running the same ERP connector in production with documented dollar ROI and clear SLA accountability for connector failures.
- Completed independent CREST pen-test and SOC 2 Type II reports already in hand, backed by two or three verifiable live deployments in regulated healthcare, logistics, or B2B operations.
- Having your finished CREST pen-test and a completed SOC 2 report in hand alongside at least one verified live reference in a regulated operations team—or waiving the A$7,500 upfront fee for founding cohorts so we only pay once live deployment clears our CISO.
- An issued SOC 2 Type II report and completed CREST pen-test, at least two live regulated financial-services or insurance reference customers, and a turnkey deployment inside our existing approved cloud VPC that requires zero dedicated GPU ops headcount.
- Putting a completed, clean independent CREST penetration-test report, an actual issued SOC 2 audit report (not an engagement letter), and the full signed SBOM covering the core container and first-party connectors in front of my CISO before we commit internal security and engineering cycles to the diagnostic.
- A completed SOC 2 Type II report and finished CREST pen-test report in hand, at least two regulated enterprise reference deployments running the same ERP connector cleanly in production, cyber/E&O-backed liability coverage commensurate with regulated risk, and an audited failure-mode spec for connector errors after the 60-second outbox hold.
- A completed SOC 2 report and CREST pen-test already in hand alongside one verifiable regulated production deployment proving the system cuts manual ops exception volume without reviewer fatigue, rather than just academic tau-bench write-blocking scores.
- Show me an already-issued independent CREST penetration-test report and completed SOC 2 Type I (ideally Type II) attestation—plus at least two referenceable regulated enterprise deployments in production—before asking for a paid diagnostic or engineering cycles.
- Two live reference customers in regulated financial services or insurance with a completed SOC 2 report who can show real 90-day payback in net exception-handling hours saved, not just blocked-write metrics.
- A completed SOC 2 Type II report and finished CREST pen-test already in hand, paired with at least one live regulated financial services or insurance reference proving it integrates into existing queues without internal engineering setup.
- Bill the A$7,500 diagnostic strictly in arrears (A$0 upfront, payable only after it passes our precision bar on messy PDF/email cases and clears CISO sign-off) once your CREST pen test and SOC 2 report are actually issued and you have one live regulated financial-services reference.

20 buyers gave all four price answers. Run founder-pricing's van_westendorp.py on the answers folder.

## Pricing

* **Inputs Verified:** 20-buyer v5.0 Van Westendorp curve ([pricing-curve.md](file:///home/ubuntu/graphlode/founder/pricing-curve.md) from [answers_v1_baseline](file:///home/ubuntu/graphlode/founder/panel/answers_v1_baseline), `n = 20`, `0` dropped), public competitor pricing audit ([competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md)), and bottom-up unit economics ([numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json)).
* **Currency & Tax Basis:** All figures are quoted in **AUD before tax** (`+10%` AU GST, `+5%` UAE VAT, `+15%` KSA VAT, or `+20%` UK VAT added where applicable; parity price books in USD, AED, SAR, GBP, and EUR).
* **Honest Caveat:** Simulated buyer price answers select what to test with real enterprise prospects; they are not proof of conversion (`0/20` bought the un-hardened v1 baseline pitch due to trust/risk-reversal blockers, NOT price).

---

### 1. The Recommended Price, and Why

#### Core Anchor Price: **A\$5,000/month (`A\$60,000/yr`)** — Core Platform BYO-VPC Software (Flat Fee, Zero Per-Seat Tax, Zero Metered Credit Bills)
*(With **`+A\$1,500/month`** optional Turnkey Dedicated Single-Tenant OVHcloud [Sydney / EU] Warm-GPU Enclave Add-On = **`A\$6,500/month`** hosted, plus **`A\$7,500/quarter`** [`A\$2,500/month` eq.] optional Quarterly Model Evolution & Certified Upgrade Managed Service.)*

##### A. Where It Sits on the Van Westendorp Curve (`n = 20` Regulated Mid-Market Buyers)

| Van Westendorp Threshold | Price (AUD / Month) | Strategic Interpretation |
| :--- | ---: | :--- |
| **PMC** (Point of Marginal Cheapness) | **A\$2,006.25** | Below this, regulated buyers dismiss the tool as toy software lacking enterprise security. |
| **OPP** (Optimal Price Point) | **A\$2,006.25** | Minimum-resistance floor; pricing here destroys margins and loses money every month. |
| **IPP** (Indifference Price Point) | **A\$4,031.25** | Equal share calling it a bargain vs. getting expensive (`median bargain = A\$3,500`). |
| **Core Anchor (`A\$5,000/mo`)** | **A\$5,000.00** | **`100%` inside acceptable range, `100%` unstrained** (`<= expensive` for all 20 buyers). |
| **Median `getting expensive`** | **A\$7,500.00** | Exact boundary where Core (`A\$5,000`) + Quarterly Evolution (`A\$2,500/mo` eq.) sits. |
| **PME** (Point of Marginal Expensiveness) | **A\$8,486.25** | Hard mid-market ceiling before unstrained acceptance collapses (`5%` at `A\$8,500`). |
| **Median `too expensive`** | **A\$12,000.00** | Enterprise multi-department expansion territory (`Tier 3`). |

##### B. Expected Monthly Revenue Curve Across Candidate Software Prices (`n = 20`)

| Candidate Monthly Software Price | Share in Acceptable Window (`too_cheap < P < too_expensive`) | Share Unstrained (`too_cheap < P <= expensive`) | Unstrained Expected Revenue / Buyer | CFO Unit Economics Check (`unit_economics.py`, stressed `A\$1,776.50` var, `A\$23K` fixed) |
| ---: | ---: | ---: | ---: | :--- |
| A\$3,500/mo | 100.0% | 100.0% | A\$3,500 | **FAILS:** `49.2%` contrib, break-even `14` accts, Year 1 **`-A\$158,802`** loss |
| **A\$5,000/mo *(Core Anchor)*** | **100.0%** | **100.0%** | **A\$5,000** | Pure core (`0%` upsell/tiers): `64.5%` contrib (`A\$3,223.50`), break-even `8` accts, `32%` margin at 14 |
| **A\$6,000/mo *(Split-Test High)*** | **100.0%** | **95.0%** | **A\$5,700 (Peak)** | Pure core (`0%` upsell/tiers): `70.4%` contrib (`A\$4,223.50`), break-even `6` accts, `+A\$11,198` Y1 profit |
| **A\$6,525/mo *(Blended ARPU)*** | **100.0%** | **85.0%** | **A\$5,525** | **Base Plan:** `72.8%` contrib (`A\$4,748.50`), break-even **`5` accts**, `48%` margin at 14, **`+A\$46,898` Y1 profit** |
| A\$7,500/mo *(Core + Qtrly Evo)* | 100.0% | 65.0% | A\$4,875 | Inside `PME` (`A\$8,486`), high-value expansion bundle once live traces prove ROI |
| A\$8,500/mo *(Above PME)* | 95.0% | 5.0% | A\$425 | Breaches mid-market single-workflow ceiling; reserved for multi-department Enterprise |

##### C. Against Verified Competitors ([competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md))
At **`A\$5,000/month`** flat (or **`A\$6,525/month`** blended ARPU across tiers + optional GPU + Quarterly Model Evolution), Graphlode:
- Undercuts `250`-seat **Glean (`~A\$13.5K–A\$19.3K/mo`)**, **Dust Pro (`~A\$9.2K–A\$11.6K/mo`)**, and **Microsoft 365 Copilot (`~A\$11.6K/mo` before uncapped PAYG Copilot Credits)** by **`35%–65%`** while eliminating per-seat expansion penalties and surprise `US\$47K`/`A\$100K+` agent loop bills.
- Undercuts **Palantir Foundry/AIP (`~A\$15.4K–A\$77K+/mo`)** and **DIY internal AI engineering (`~A\$13.6K–A\$26.1K/mo` loaded for 1–2 engineers + `n8n`)** by **`60%–85%`**.

---

### 2. The Price Ladder (Good / Better / Best + Add-Ons)

| Rung | Monthly Software Price (BYO Air-Gapped VPC) | Optional Hosted OVH GPU Add-On | Target Buyer & Scope | Reason to Step Up |
| :--- | :--- | :--- | :--- | :--- |
| **Good — Single-Workflow Policy Firewall** | **A\$3,500/month** (`A\$42,000/yr`) *(Available strictly on annual prepay or single-workflow narrow entry — never the main plan anchor)* | `+A\$1,500/mo` (`A\$5,000/mo`) | Small regulated firm (`50–150` staff), **`1` workflow** (e.g., refunds or invoice exceptions), headless API/MCP `SAVEPOINT` policy firewall only | Entry firewall for engineering teams that already run an internal agent and want `0%` illegal writes on one workflow. |
| **Better (Anchor) — Core Operational Brain** | **A\$5,000/month** (`A\$60,000/yr`) *(Split-test `A\$5,000` vs `A\$6,000/mo`)* | `+A\$1,500/mo` (`A\$6,500/mo`) | Regulated mid-market enterprise (`100–500` staff), **`1–3` high-stakes workflows** | **Step-up driver:** Adds the Operations Control Room (draft-first approval queue, 60-second pre-dispatch hold/undo, decoupled deterministic audit trail), Option 1 allowlisted multi-source ingestion, `<50 ms` historical rule regression probe, and living verified trace archive. |
| **Best — Enterprise Multi-Department & Certified Evolution** | **A\$9,500–A\$15,000/month** (`A\$114K–A\$180K/yr`) | `+A\$1,500–A\$2,500/mo` | Regulated multi-division enterprise (`500–1,000+` staff), **`4+` workflows / departments** | **Step-up driver:** Activates **Option 2 per-department/per-user ACLs (`access_scope`)**, customer IdP OIDC/SSO, SIEM audit streaming, multi-region VPC nodes, and bundles **Quarterly Model Evolution & Certified Upgrade**. |
| **Slow-Loop Upsell (Standalone Add-On for Core Tier)** | **A\$7,500/quarter** (`A\$2,500/mo` eq.) | Included in burst replay compute | Any Core account with **`>= 90` days & `1,000+` verified live traces** | **Outcome-gated:** `~90%` automated replay-harness certification + engineer-signed diff scorecard for zero-regression open-weight upgrades (`Qwen3 → Qwen4 / Llama 5`) and controlled tuning. **Zero charge if no non-regressing candidate beats current production.** |

---

### 3. The Opening Launch Offer (No Discount Training, Hard End Date)

* **Charter Founding Cohort Offer (Valid Through March 31, 2027; Strictly Capped at `2` Diagnostics/Month for Solo Delivery):**
  * **14-Day Air-Gapped Offline Sovereign Process Diagnostic — `A\$7,500` Fee-at-Risk (`100%` Credited to Month 1):**
    * Runs strictly offline (`archive-pov`, `network_mode: "none"`) on a locally scrubbed historical export (`graphlode_scrub.py`) of **one** high-friction workflow—requiring **zero live VPC sidecars, zero production ERP credentials, and zero IT infrastructure setup**.
    * **Risk-Reversed Fee Trigger:** `A\$0` owed if CISO review vetoes the offline container SBOM/pen-test pack, and **100% money-back / fee-waived** if Graphlode fails within 14 days to uncover verified policy-vs-practice contradictions and deliver a working compiled Executable Skill + `SAVEPOINT` policy compiler + `50`-case replay benchmark at pre-agreed citation precision.
    * **No fake anchors:** No fabricated "was `A\$15,000`" strikethrough discounts. The credit applies strictly toward Month 1 of a live subscription.

---

### 4. What to Test With Real Buyers Before Scaling Spend

1. **Core Tier Split Test (`A\$5,000/mo` vs. `A\$6,000/mo`):** Present `A\$5,000/mo` to the first `5` qualified regulated enterprise prospects and `A\$6,000/mo` to the next `5` matched prospects (on two identical proposal templates). Both sit at `95%–100%` unstrained acceptance on the panel, while `A\$6,000/mo` moves pure Core break-even from `8` down to `6` accounts and flips Year-1 pure-Core profit positive without relying on upsell attach.
2. **Slow-Loop Packaging Test (`Standalone A\$7,500/quarter` vs. `Included Upgrade Certification + Paid Custom Tuning`):** Test during Day-60 expansion reviews whether COOs/CTOs prefer buying Quarterly Model Evolution as a standalone `A\$7,500/quarter` managed retainer or stepping up to the `A\$9,500/mo` Enterprise tier where quarterly open-weight upgrade certification is bundled.

---

### 5. Top 3 Verbatim Price & Value Objections From the 20-Buyer Panel (For `/founder-offer` & Marketing)

1. **Upfront `A\$7,500` Risk Without Proven Real-World Rule Extraction (`P019`):**
   > *"Paying A\$7,500 upfront and committing our security and IT teams to wire an un-pen-tested, pre-revenue platform and third-party sidecars into our VPC puts all the compliance, integration, and financial risk on us before proving it can extract clean rules from messy real-world ERP data, emails, and PDFs."*
2. **Paying `A\$7,500/quarter` Extra for Unproven Fine-Tuning (`P004`):**
   > *"There is no completed security audit or live regulated customer proof, the headline unseen accuracy is only 29%, and pitching an extra A\$7,500/quarter for 'Quarterly Model Evolution' when fine-tuning hasn't even proven it beats off-the-shelf open-weight upgrades makes this feel like paying enterprise money to fund someone else's R&D."*
3. **ROI Proof Bar Against Existing Certified Platforms (`P005`):**
   > *"You are pre-revenue with no completed SOC 2 or independent CREST pen-test report, no stated dependency audit for the Singer/MCP/CDC sidecars beyond the <25 core container packages, and no regulated financial services reference customers—while a 29% unseen airline benchmark does not prove a 90-day payback on claims or credit exception workflows."*

## The offer

* **Offer Name:** **The Zero-Risk Sovereign Pre-Write Policy Firewall & Offline Diagnostic Charter**
* **Evidence Base:** Baseline 20-buyer panel ([results_v1_baseline.md](file:///home/ubuntu/graphlode/founder/panel/results_v1_baseline.md) — `0/20`, `0%`), same-seed (`502026`) re-test panel ([results.md](file:///home/ubuntu/graphlode/founder/panel/results.md) — `0/20`, `0%`), Board critique ([board.md](file:///home/ubuntu/graphlode/founder/board.md)), Competitor audit ([competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md)), Van Westendorp curve ([pricing-curve.md](file:///home/ubuntu/graphlode/founder/pricing-curve.md)), and CFO unit economics ([numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json)).

---

### 1. The Buyer Obstacle List (18 Real Obstacles in Buyer Words: Before, During & After)

#### Before Buying (Compliance, Cold Trust, Pricing & Setup)
1. **US / Frontier Cloud Residency Veto:** *"APRA CPS 230, DISP, UAE NESA, KSA NCA ECC/PDPL, FCA, and DORA forbid shipping our ERP, claims, credit, and email records to US multi-tenant AI APIs."*
2. **Pre-Revenue & Uncertified Vendor Veto (`20/20` panel buyers):** *"We cannot onboard an uncertified pre-revenue vendor with zero regulated references and only a SOC 2 engagement letter into our VPC."*
3. **Live Staging / Sidecar InfoSec Bottleneck (`P001`, `P006`, `P016`, `P020`):** *"Wiring third-party Singer, MCP, webhook, and CDC sidecars into ERP, finance, ticketing, and shared mailboxes creates a multi-month InfoSec review and breaks your `<25`-package SBOM claim."*
4. **Upfront `A\$7,500` Risk Without Real-Data Proof (`P004`, `P017`, `P019`):** *"Paying A\$7,500 upfront before you prove rule extraction works on our messy ERP, emails, and PDFs puts all the financial and IT risk on us."*
5. **Internal Scrubber & Export Effort Tax (`P001`, `P003`, `P019`):** *"Even if the A\$7,500 invoice is refunded, two weeks of InfoSec, Legal, and Ops effort pulling regulated exports and verifying an unvetted Python scrubber is wasted if Risk Committee blocks live deployment."*
6. **Runaway Consumption & Per-Seat Bloat (`P002`, `P018`):** *"Glean and Dust charge per seat across 250 staff, and Copilot Studio PAYG agent loops can trigger surprise five-figure Azure bills."*
7. **Unproven `A\$7,500/quarter` Fine-Tuning Upsell (`P004`):** *"Why pay A\$7,500/quarter extra for fine-tuning when your own tests haven't proven fine-tuning beats stock open-weight upgrades yet?"*

#### During Onboarding & First 30 Days (Accuracy, Integration & Floor UX)
8. **Synthetic Benchmark vs. Messy Reality (`P001`, `P005`, `P017`):** *"Stopping illegal writes on synthetic `tau-bench` retail/airline tasks doesn't prove you can extract unwritten rules from messy real-world ERP tables, PDFs, and email threads."*
9. **`29%` Unseen Autonomous Accuracy Fear (`P001`, `P004`, `P014`, `P018`):** *"If the model fails seven out of ten complex workflows autonomously, our operations team will drown in manual approval-queue noise."*
10. **Second-Portal Rejection (`P006`, `P014`, `P016`):** *"Floor operations staff refuse to open another standalone AI dashboard and ignore recommendations that don't show exact policy citations and source links inside existing queues."*
11. **Palantir / Celonis Engineering Dependency (`competitors.md`):** *"We don't have a team of forward-deployed engineers or six months for complex ETL pipelines."*
12. **GPU VM Management Burden:** *"We want sovereign open-weight inference without hiring ML infrastructure engineers to babysit GPU VMs."*

#### After Go-Live (Write-Path Blast Radius, Upgrades & Lock-In)
13. **External ERP `"60-Second Undo"` Illusion (`P002`, `P007`, `P015`):** *"A local PostgreSQL `SAVEPOINT` rolls back your internal DB, not a settled invoice, payout, or journal entry written into our live ERP."*
14. **Connector Failure Blast Radius (`P002`, `P007`, `P015`):** *"If a connector breaks mid-flight during an invoicing or claims run, who owns the cleanup—a 12-month fee cap barely scratches operational damage."*
15. **Silent Model Upgrade Regressions (`experiment_log.md`):** *"Upgrading open-weight models (`Qwen2.5 → Qwen3` or fine-tuning) silently breaks working workflows."*
16. **Annual Lock-In Fear:** *"Enterprise vendors like Celonis lock us into multi-year non-cancelable contracts before adoption is proven."*
17. **Broad Horizontal Scope Dilution (`board.md`):** *"Selling one generic 'Company Brain' across five verticals sounds like vaporware compared to deep vertical tools."*
18. **Vendor Viability Risk (`P018`, `P020`):** *"What happens to our rules and workflows if a solo-founder startup disappears?"*

---

### 2. Solutions Scored, Trimmed & Kept (`Value 1–5` vs. `CFO Cost 1–5`)

| Candidate Solution | Obstacles Solved | Buyer Value (`1–5`) | CFO Cost (`1–5`) | Decision |
| :--- | :--- | :---: | :---: | :--- |
| **Offline Zero-Network `archive-pov` (`network_mode: "none"`) Diagnostic + Local `graphlode_scrub.py`** | #1, #3, #5, #8 | **5** | **1** (Already built in `v0.2.1`) | **KEEP (Bonus 1)** — Removes live VPC/ERP credentials and IT plumbing from the 14-day diagnostic. |
| **Audited First-Party Read/Draft Connectors Inside Signed SBOM** *(Replacing Unvetted Third-Party Singer/CDC Sidecars on Core Wedge)* | #3, #11, #14 | **5** | **2** | **KEEP (Core)** — Closes the CISO SBOM gap for the entire deployed VPC footprint. |
| **Draft-First Writes + True 60-Second Pre-Dispatch Outbox Hold + Embedded Policy Citations** | #9, #10, #13 | **5** | **1** (Already built in `v0.2.1` Outbox) | **KEEP (Core)** — Clarifies `"60-second undo"` honestly as pre-dispatch cancellation + draft-only ERP writes (zero unverified settled ledger mutations). |
| **100% Risk-Reversed Diagnostic Guarantee (`A\$0` on CISO Veto + 100% Refund if Criteria Miss) + Month-to-Month First 90 Days** | #4, #16 | **5** | **2** (`A\$162.50/mo` stressed 15% reserve in `numbers.json`) | **KEEP (Guarantee)** — Eliminates financial downside on the `A\$7,500` diagnostic. |
| **Include Base-Model Upgrade Replay Certification in Core + Outcome-Gate `A\$7,500/qtr` Managed Evolution (`A\$0` if No Candidate Beats Baseline)** | #7, #15 | **5** | **2** (`A\$265/mo` blended compute/sign-off in `numbers.json`) | **KEEP (Bonus 2 + Slow-Loop Guarantee)** — Stops buyers feeling billed for R&D; ties quarterly fee strictly to proven non-regression scorecards. |
| **Portable `.md` Skills, Open PostgreSQL Schema & Escrowed Docker Artifacts** | #18 | **4** | **1** | **KEEP (Bonus 3)** — Gives regulated buyers clean exit portability under `CPS 230` / `DORA`. |
| *Unvetted Third-Party Singer / CDC Sidecars on Day 1* | — | 2 | 4 | **TRIMMED** — Created massive CISO veto friction. |
| *Day-1 Paid Fine-Tuning / Autonomous Unassisted 8B Replacement Pitch* | — | 1 | 4 | **TRIMMED** — Contradicted by `29%` unseen `pass^1` and GRPO regression telemetry. |

---

### 3. The Final Stacked Offer: *The Zero-Risk Sovereign Pre-Write Policy Firewall & Offline Diagnostic Charter*

1. **The Core Outcome:** Eliminate illegal ERP, claims, pricing, and finance writes (`0%` escaped illegal database writes at `<5 ms`) and attach exact policy citations + source records directly inside existing workflow queues—at a predictable flat **`A\$5,000/month` (`A\$60,000/yr`) BYO-VPC software license** (zero per-seat tax, zero runaway PAYG credit bills, month-to-month for the first 90 days; optional `+A\$1,500/month` turnkey OVHcloud Sydney/EU warm-GPU enclave).
2. **Three Included Bonuses (`A\$0` Extra):**
   - **Bonus 1 — Zero-Network Offline Diagnostic Kit (`archive-pov` + `graphlode_scrub.py`):** Run the 14-day diagnostic offline on locally anonymized historical exports—zero live credentials, zero network interfaces, zero VPC plumbing.
   - **Bonus 2 — Included Quarterly Open-Weight Base-Model Replay Certification:** Automated diff scorecards certifying major open-weight model releases (`Qwen3 → Qwen4 / Llama 5`) against your historical `SAVEPOINT` rules before cutover.
   - **Bonus 3 — Full Exit Portability Pack:** Plain-text versioned Executable Skills (`.md`), open PostgreSQL 17 SQL schemas, and deterministic audit exports so you own your company brain permanently under `APRA CPS 230` / `DORA`.
3. **Dual-Stage CFO-Modeled Guarantee:**
   - **14-Day Offline Diagnostic (`A\$7,500` fee-at-risk, `100%` credited to Month 1):** **`A\$0` owed** on CISO veto of the offline SBOM/container, and **100% refunded/waived** if Graphlode fails within 14 days to uncover verified policy-vs-practice contradictions, compile a working Executable Skill + `<5 ms` `SAVEPOINT` compiler blocking `100%` of illegal writes, and deliver a `50`-case replay benchmark at pre-agreed assisted precision.
   - **Live VPC Production Gate:** Live deployment and `A\$5,000/mo` billing begin **only after** your CISO clears the completed independent CREST pen-test report, SOC 2 Type I engagement/report, and full signed SBOM covering core + first-party connectors.
   - **Outcome-Gated Slow Loop (`A\$7,500/quarter`, post-90 days / `1,000+` live traces):** **`A\$0` billed** for any quarter where no candidate model strictly beats current production with zero regressions on your replay suite.
4. **Honest Scarcity & Urgency:** Strictly capped at **`2` founding diagnostic cohorts per month** through **March 31, 2027** due to solo senior engineering delivery capacity (`24` modeled hours/diagnostic).

---

### 4. Value Equation Score: Before (`pitch-v1`) vs. After (`pitch-v2`)

| Value Equation Driver | Before (`pitch-v1`, `1–10`) | After (`pitch-v2`, `1–10`) | What Moved (and What Still Caps It) |
| :--- | :---: | :---: | :--- |
| **Dream Outcome** | `5 / 10` | **`7 / 10`** | Clarified outcome around pre-write safety, embedded policy citations, and flat-fee predictability vs. runaway credit bills. |
| **Perceived Likelihood** | `2 / 10` | **`4 / 10`** | Offline anonymized proof + money-back guarantee + outcome-gated Slow Loop helped, **but `0` live regulated references and uncompleted SOC 2 / CREST reports keep regulated buyer belief below the buying threshold (`4/10`)**. |
| **Time Delay** | `3 / 10` | **`6 / 10`** | Switching Day-1 diagnostic to zero-network `archive-pov` removed months of upfront VPC/sidecar InfoSec waiting. |
| **Effort & Sacrifice** | `2 / 10` | **`5 / 10`** | Removed live ERP credentials, third-party sidecars, and upfront financial risk, **but pulling regulated exports and vetting the scrubber still carries real internal InfoSec/Ops effort (`P001`, `P017`, `P019`)**. |

---

### 5. Same-Seed Empirical Re-Test Result (`seed 502026`, `n = 20`) — Honest Verdict: **NOTHING MOVED ON BUY RATE**

* **Before (`pitch-v1.md`, `seed 502026`, `n = 20`):** **`0 buy · 20 pass (0% buy rate)`** (`20/20` `trust`). Van Westendorp: `PMC A\$2,006.25`, `IPP A\$4,031.25`, `PME A\$8,486.25`.
* **After (`pitch.md`, identical `20` personas, `seed 502026`, `n = 20`):** **`0 buy · 20 pass (0% buy rate)`** (`20/20` `trust`). Van Westendorp **improved**: `PMC A\$2,007.50`, **`IPP A\$4,508.75` (`+A\$477.50`)**, **`PME A\$9,982.50` (`+A\$1,496.25`)**.
* **Which Objections Dropped — And Why Buy Rate Stayed `0%`:**
  * **Dropped:** Complaints about `A\$7,500/quarter` fine-tuning hype (`P004`), runaway credits/price (`P002`, `P018`), third-party sidecars (`P006`, `P020`), and live staging plumbing (`P001`, `P019`) were explicitly acknowledged as resolved by panelists—lifting their acceptable price ceiling (`PME`) by **`+A\$1,496/month`**.
  * **Did NOT Drop (The Structural Cold-Start Regulated Wall):** **All `20/20` buyers still passed on `trust` for one consistent structural reason:** **regulated mid-market enterprises will NOT spend two weeks of InfoSec, Legal, and senior Ops bandwidth—or raise a `A\$7,500` PO—to be "Customer Zero" for a cold, pre-revenue startup whose SOC 2 report and independent CREST pen-test are not yet completed and that has zero live regulated production references.**
  * **Diagnostic Conclusion (Per `founder-offer` Rule):** **The blocker is NO LONGER the offer copy or the price—it is the go-to-market sequencing.** Cold regulated mid-market buyers require **three real-world proof assets in hand *before* cold outbound converts:**
    1. Completed independent CREST pen-test report + completed SOC 2 Type I report (not merely an engagement letter);
    2. Verified **Phase 1B** rule-extraction proof on messy enterprise records (beyond `tau-bench`); and
    3. **`1–2` live referenceable regulated Founding Design Partners acquired via warm founder/network doors at `A\$0` upfront fee** (invoiced or converted only after proving live production value)—before spending cold outbound budget on `A\$7,500` diagnostics.

## The numbers

### CFO's Note (Bottom-Up Audit & Panel Ramp Sanity Check)

* **Unit Convention & Tax Basis:** In [numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json), `days_per_month = 1` and `unit = "active enterprise subscription-month"`, so every `"a day"` figure in `unit_economics.py` below equals **active paying enterprise subscriptions billed per month**. All amounts are in **AUD before tax** (`+10%` AU GST, `+5%` UAE VAT, `+15%` KSA VAT, or `+20%` UK VAT added on customer invoices). Every input traces to [cfo-sources.md](file:///home/ubuntu/graphlode/founder/cfo-sources.md).
* **The Margin (`72.8%` Contribution; `47.6%` Net Operating Margin at Plan):**
  * Each active enterprise subscription-month averages **A\$6,525.00** blended ARPU (`A\$5,450` weighted core software across `15%` `A\$3.5K` / `70%` `A\$5K` / `15%` `A\$9.5K`, plus `30%` attach of `+A\$1,500/mo` OVH GPU enclave and `25%` attach of `A\$7,500/qtr` [`A\$2,500/mo` eq.] Quarterly Model Evolution).
  * After **A\$1,776.50** in stressed variable costs (infra `A\$192.60`, quarterly replay/sign-off `A\$265.00`, stressed `24-hr × 1.50` diagnostic onboarding + `3.5 hr/mo` support `A\$825.00`, `15%` guarantee reserve `A\$162.50`, partner co-sell + FX `A\$331.40`), each account contributes **A\$4,748.50/month (`72.8%`)**.
  * Against **A\$23,000/month** lean fixed overhead, **operating break-even is `4.84 → 5` active enterprises** (reached in Month 7), scaling to **`48%` (`47.6%`) net operating margin** at `14` accounts (`A\$91,350/mo` MRR / `A\$1.10M` exit ARR).
* **The Line to Watch & Critical Ramp Sanity Check (`Volume -20%` Swings Year 1 Negative; Panel Returned `0%` Cold Buy Rate):**
  * **Monthly ramp (`ramp_per_day`)** moves profit more than any other input: a `Volume -20%` shock swings Year-1 operating profit by **`-A\$64,580`** (`+A\$46,898 → -A\$17,682`), whereas `Unit costs +15%` still leaves `+A\$28,778` operating profit.
  * **Brutally Honest Panel Sanity Check:** Our 20-buyer cold consumer panel ([results.md](file:///home/ubuntu/graphlode/founder/panel/results.md)) returned **`0 buy · 20 pass (0%)`** — every buyer passed on `trust` because regulated enterprises will not be cold "Customer Zero" without completed SOC 2 + CREST reports and `1–2` live references. **Therefore, the `[0, 0, 1, 2, 3, 4, 6, 7, 9, 10, 12, 14]` ramp ONLY holds if Months 1–2 complete Phase 1B + CREST + SOC 2 Type I and close `1–2` Founding Design Partners via warm founder/network doors at `A\$0` upfront fee.** Without that cold-start bridge, Month-3–6 revenue drops toward `A\$0`.
* **Cash Needed & Startup Payback Flag (`A\$139,015` Peak Cash; Payback Misses Month 12 by `-A\$1,602`):**
  * With `A\$48,500` startup capital (`A\$18.5K` CREST pen-test, `A\$16K` SOC 2 Type I, `A\$6K` legal/IP, `A\$4.5K` ABM/demo, `A\$3.5K` Phase 1B GPU/build) and `0` paying customers in Months 1–2, cumulative cash troughs at **`-A\$139,015` in Month 6**.
  * Year-1 operating profit (`+A\$46,898`) misses full startup payback in Month 12 by **`-A\$1,602`** (recovering in **Month 13**). Note also that pure Core at `A\$5,000/mo` with `0%` tier/upsell blend loses `-A\$56,802` in Year 1 (`--price 5000`), confirming that either the `A\$6,000/mo` price test, multi-department tiers, or Slow-Loop attach is financially required.
* **Three Quantified Ways to Improve Margin & Pull Payback Inside Year 1 (Verified via `unit_economics.py`):**
  1. **Automate Phase 1B Ingestion & First-Party Connectors (`-40%` on onboarding/support labor, `A\$825 → A\$495/mo`):** Lifts contribution to **`A\$5,078.50/mo` (`77.8%`)**, raises plan margin `47.6% → 52.7%`, cuts break-even to **`4.53` (`5`) accounts**, lifts Year-1 operating profit by **`+A\$22,440` (`A\$69,338`)**, pulls full startup payback to **Month 12 (`+A\$20,838` net)**, and lowers cash needed to `A\$135,715`.
  2. **Validate Core Anchor at `A\$6,000/mo` (`+A\$700` blended ARPU → `A\$7,225/mo`, well below the `A\$9,982.50` re-test `PME`):** Lifts contribution to **`A\$5,448.50/mo` (`75.4%`)**, raises plan margin to **`52.7%`**, drops break-even to **`4.22` (`5`) accounts**, doubles Year-1 operating profit to **`A\$94,498` (`+A\$47,600`)**, achieves **Month-12 payback (`+A\$45,998` net)**, and cuts peak cash needed to `A\$132,015`.
  3. **Lift Post-Day-90 Quarterly Model Evolution Attach from `25% → 50%` (`ARPU A\$7,150/mo`, variable `A\$1,866.50/mo`):** Lifts contribution to **`A\$5,283.50/mo` (`73.9%`)**, raises plan margin to **`50.9%`**, lifts Year-1 operating profit by **`+A\$36,380` (`A\$83,278`)**, pulls startup payback to **Month 12 (`+A\$34,778` net)**, and trims peak cash needed to `A\$133,665`.
* **Verification Against `founder/board.md` Financial Conditions:**
  * *Cold CAC & unit economics modeled:* Met (`A\$7,943` fully-loaded cold CAC, `1.7-month` contribution payback once trust gate clears).
  * *SOC 2 & CREST capital funded:* Met (`A\$34,500` inside `A\$48,500` startup + `A\$3,400/mo` ongoing observation & `A\$10M` Cyber/PI cover), **provided the founder has `>= A\$145K–A\$165K` runway (or YC/pre-seed funding) before committing fixed burn**.
  * *Not yet met:* Startup payback (`Month 13`) and real-world cold demand (`0/20` panel pass until certifications + `1–2` warm references exist).
* *Disclaimer:* This model is operational unit-economics projection, not financial, tax, or legal advice. Have a qualified Australian accountant review Huginn Pty Ltd's GST/VAT treatment, R&D Tax Incentive eligibility, contractor/payroll structure, and tax obligations before committing capital.

---

Every number below comes from the input file. Nothing is looked up or guessed.

### One active enterprise subscription-month

| line | per active enterprise subscription-month |
| --- | ---: |
| Price | \$6,525.00 |
| Weighted sovereign infra COGS (30% OVH warm-L4 GPU + VPS enclave @ A\$600/mo; 70% BYO-VPC artifact registry @ A\$18/mo) | -\$192.60 |
| Quarterly Model Evolution replay compute & engineer sign-off (25% attach @ A\$360/mo) + core replay CI amortization (A\$175/mo) | -\$265.00 |
| Stressed 14-day diagnostic & onboarding labor (24 hrs x 1.50 ratio @ A\$150/hr over 18m) + 3.5 hrs/mo connector/rule support | -\$825.00 |
| Risk-reversed diagnostic & 90-day guarantee reserve (stressed 15% claim rate amortized over 18m) | -\$162.50 |
| ERP/SI co-sell referral commission (15% on 30% partner-sourced deals) + B2B payment/FX fees | -\$331.40 |
| **Contribution** (what each active enterprise subscription-month leaves to pay the fixed costs) | **\$4,748.50** (73%) |

### The margin that matters

Fixed costs: \$23,000 a month (Founder living draw (A\$8.5K/mo) + H2-averaged fractional ingestion/connector engineering (A\$3.0K/mo) \$11,500, Cold regulated enterprise outbound GTM, ABM data, CISO/COO briefings & benchmark distribution \$5,500, SOC 2 Type II continuous audit observation, annual CREST re-test amortization & A\$10M Cyber/Tech PI insurance \$3,400, Central R&D Foundry OVHcloud infrastructure (L4/H100 burst evals, CI/CD, SBOM signing) \$1,600, Corporate accounting, tax, legal & ASIC compliance (Huginn Pty Ltd) \$1,000).

- **Break-even: 5 active enterprise subscription-months a day.** Below that you lose money every month.
- **Profit margin at your plan** (14 a day): **48%** of every sale, after every cost.
- Capacity: 25 a day.

### Year 1, month by month

| month | active enterprise subscription-months a day | revenue | profit | cumulative (after \$48,500 startup) |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 0 | \$0 | -\$23,000 | -\$71,500 |
| 2 | 0 | \$0 | -\$23,000 | -\$94,500 |
| 3 | 1 | \$6,525 | -\$18,252 | -\$112,752 |
| 4 | 2 | \$13,050 | -\$13,503 | -\$126,254 |
| 5 | 3 | \$19,575 | -\$8,754 | -\$135,009 |
| 6 | 4 | \$26,100 | -\$4,006 | -\$139,015 |
| 7 | 6 | \$39,150 | \$5,491 | -\$133,524 |
| 8 | 7 | \$45,675 | \$10,240 | -\$123,284 |
| 9 | 9 | \$58,725 | \$19,736 | -\$103,548 |
| 10 | 10 | \$65,250 | \$24,485 | -\$79,063 |
| 11 | 12 | \$78,300 | \$33,982 | -\$45,081 |
| 12 | 14 | \$91,350 | \$43,479 | -\$1,602 |

- **Year 1 operating profit: \$46,898** on \$443,700 of revenue.
- After the \$48,500 startup spend: -\$1,602.
- Startup money earned back: not within year 1.
- Cash you need before it pays for itself: **\$139,015**.

### What if

| scenario | margin at plan | break-even a day | year 1 profit |
| --- | ---: | ---: | ---: |
| Base plan | 48% | 5 | \$46,898 |
| Price -10% | 42% | 6 | \$2,528 |
| Volume -20% | 41% | 5 | -\$17,682 |
| Unit costs +15% | 44% | 6 | \$28,778 |

### Red flags

- The startup spend is not earned back within year 1.

## Marketing

* **Evidence Inputs:** 20-buyer v5.0 panel ([results.md](file:///home/ubuntu/graphlode/founder/panel/results.md) — `0/20` cold buy due to pre-revenue/uncertified trust wall; `IPP = A\$4,508.75`, `PME = A\$9,982.50`), Competitor & Gap Audit ([competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md)), Offer Stack ([offer.md](file:///home/ubuntu/graphlode/founder/offer.md)), Pricing ([pricing.md](file:///home/ubuntu/graphlode/founder/pricing.md)), and CFO Unit Economics ([numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json), [cfo.md](file:///home/ubuntu/graphlode/founder/cfo.md)).
* **Honest Prerequisite Gate (Non-Negotiable):** Because `20/20` simulated regulated enterprise buyers refused to buy cold as "Customer Zero" without completed security reports and live peer proof, **do NOT spend paid outbound dollars until Gate 0 is cleared**: **(1)** Phase 1B messy-data extraction benchmark published, **(2)** independent CREST pen-test + SOC 2 Type I report completed (funded in `startup`), and **(3)** `1–2` live referenceable Founding Design Partners secured via warm founder/investor/advisor doors at `A\$0` upfront fee. The 30-day public campaign below launches immediately upon clearing Gate 0 (**Target Public Launch Day: March 2, 2027**).

---

### 1. Positioning (Three Versions + Recommendation)

* **Version A — Pre-Write Policy Firewall Wedge *(Recommended — Strongest Panel & Competitor Alignment)*:**
  > For **COOs, CTOs, and CISOs at regulated mid-market enterprises (starting with ANZ Financial Services, Insurance/Claims, and high-stakes ERP operations)** who **want AI to clear messy cross-system exception queues but cannot risk hallucinated ERP/finance writes, US cloud egress, or runaway per-seat/credit bills**, **Graphlode** is the **sovereign pre-write policy firewall and executable company brain** that **verifies every AI recommendation against compiled company rules inside `<5 ms` PostgreSQL `SAVEPOINT` dry-runs (`0%` escaped illegal writes) at flat BYO-VPC pricing with certified zero-regression model upgrades**, unlike **Glean, Dust, Microsoft Copilot Studio, and Credal.ai (which charge per seat or uncapped credits and rely on probabilistic prompts without transactional rollback verification)**.
  * *Evidence support:* Directly answers the exact gap in [competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md) (none of the 12 competitors offers `<5 ms` deterministic pre-write SQL verification + flat mid-market pricing + replay-gated model upgrades) and hits the exact pain points praised by panelists (`P001`, `P002`, `P004`, `P018`, `P020`) while dropping broad five-vertical "Company Brain for everything" dilution flagged by [board.md](file:///home/ubuntu/graphlode/founder/board.md).
* **Version B — "Own Your Intelligence" Sovereignty Positioning:**
  > For **CTOs and Heads of AI at regulated mid-market companies** who **refuse to rent frontier intelligence token-by-token or let silent model upgrades break production workflows**, **Graphlode** is the **sovereign open-weight operations platform** that **turns daily ERP handoffs and exceptions into executable skills, deterministic guardrails, and replay-certified quarterly open-weight model upgrades**, unlike **Cohere North 2 and Databricks Mosaic AI (which lack a deterministic transactional business compiler)**.
* **Version C — Anti-Bill-Shock Mid-Market Alternative:**
  > For **mid-market COOs and CFOs** who **were burned by per-seat Glean/Dust renewals, surprise five-figure Copilot Studio PAYG bills, or six-figure Palantir/Celonis implementations**, **Graphlode** is the **flat-fee (`A\$5,000/month`) air-gappable operations brain** that **proves policy-verified exception handling offline on anonymized historical exports in 14 days before touching live infrastructure**, unlike **seat-metered cloud AI suites and consulting-heavy process miners**.

---

### 2. Channels (Start With 3; Explicit Exclusions)

**Monthly Marketing Budget:** **`A\$5,500/month`** (from [numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json)).

| Channel | Why It Fits Regulated Mid-Market Buyers | Monthly Budget | Success Metric (Weekly) |
| :--- | :--- | ---: | :--- |
| **1. Technical Proof & Open Benchmark Publishing (GitHub + Technical Substack/Blog + Hacker News / LinkedIn Founder Posts)** | CTOs, Heads of AI, and CISOs ignore vendor fluff but read reproducible engineering autopsies (e.g., `0 / 1,940` illegal DB writes on `tau-bench`, why single-wave GRPO collapsed `-12.17 pp` `pass@2`, how `<5 ms` SQL `SAVEPOINT` beats prompt guardrails). Builds organic credibility before cold outreach lands. | **A\$1,000/mo** *(diagram/video polish, hosting, lightweight LinkedIn thought-leader boosts on best benchmark posts)* | `>= 500` targeted technical/exec reads per post; `>= 3` inbound CISO/CTO architecture calls/month |
| **2. Precision Account-Based Outbound (LinkedIn + Direct Email to `150` Named ANZ → GCC/UK Regulated Mid-Market Accounts)** | Reaches the exact 3-person buying committee (COO, CTO, CISO) at `100–500`-person Financial Services, Insurance/Claims, and regulated B2B ops firms—leading with the reproducible benchmark + zero-network offline `archive-pov` diagnostic offer. | **A\$3,000/mo** *(verified B2B contact data, deliverability infra, ABM enrichment, personalized workflow teardowns)* | `>= 8%` positive executive reply rate; `>= 4` qualified COO/CTO/CISO discovery calls/week |
| **3. Boutique ERP, Compliance & Virtual-CISO Partner Co-Selling (`15%` Year-1 Referral Share)** | Regulated enterprises trust their existing vCISOs, SOC 2/APRA CPS 230 compliance advisors, and mid-market ERP/NetSuite/Odoo/claims integrators far more than cold startups—directly neutralizing the "Customer Zero" trust wall. | **A\$1,500/mo** *(partner enablement kits, live CISO security-pack briefings, co-hosted roundtables; `15%` referral commission funded in COGS)* | `>= 2` active signed referral partners/quarter; `>= 2` partner-introduced diagnostic meetings/month |

* **What We Are Explicitly NOT Doing (and Why):**
  * **No Google Paid Search / Generic "Enterprise AI" PPC:** CPCs on "enterprise AI platform" and "AI agents" are dominated by Microsoft, ServiceNow, Palantir, and Glean; burning `A\$5.5K/mo` on broad search buys clicks from unqualified SMBs.
  * **No TikTok / Instagram / Consumer Social:** Wrong audience; regulated COOs and CISOs do not buy `A\$60K/yr` VPC infrastructure from short-form consumer feeds.
  * **No Giant Expo Booths (`A\$25K+` sponsorships):** Destroys pre-seed cash trough (`-A\$139K`); stick to `12`-person curated CISO/COO technical dinners or partner roundtables only after closing Customers `#1–#3`.

---

### 3. Ten Objection-Answering Hooks (Ready for Format)

*(Derived strictly from panel research and public competitor complaints—never presented as fake customer quotes.)*

1. **LinkedIn Opening Line (3-second hook — vs. Copilot Studio runaway bills):** *"A single test AI agent on pay-as-you-go cloud credits can ring up a five-figure monthly bill overnight. Here is why flat-fee sovereign open-weight models + a 5-millisecond SQL compiler make metered AI billing obsolete."*
2. **Cold Email Subject + Line 1 (CISO — killing live VPC/sidecar fear):** *Subject: Offline policy check — zero VPC access, zero live credentials* / *"Before asking InfoSec to approve a single VPC connector, run our zero-network container offline on 50 locally anonymized exceptions and inspect every line of the SBOM."*
3. **Hero Headline (Landing Page — killing generic "Company Brain" bloat):** *"Stop AI from writing bad data into your ERP. Compile your messy policies into a `<5 ms` sovereign pre-write firewall—flat `A\$5,000/month`, zero per-seat tax."*
4. **Video Opener (2-min YC / Executive Demo — killing `29%` autonomy fear & `"60s undo"` doubt):** *"We don't let an AI blindly post to your finance ledger. Every recommendation cites the exact policy clause inside your existing queue—and holds in a 60-second pre-dispatch outbox before any draft touches your ERP."*
5. **Technical Blog Title (CTO — turning our failed GRPO run into authority):** *"We ran 3,650 `tau-bench` episodes on an H100: Why our `<5 ms` PostgreSQL `SAVEPOINT` compiler hit `0%` illegal writes—and why single-wave RL silently broke working workflows."*
6. **CISO One-Pager Header (killing unvetted sidecar & cloud-residency fear):** *"Air-gapped by default (`network_mode: none`), `<25` hash-pinned core packages, audited first-party connectors, zero US frontier APIs—built for APRA CPS 230, DORA, UAE NESA, and KSA NCA ECC."*
7. **COO Cold Email Opener (killing Palantir/Celonis 6-month ETL fear):** *"You shouldn't need a 6-month Celonis ETL project or forward-deployed Palantir engineers just to stop pricing, claims, and refund exceptions from leaking margin."*
8. **Comparison Ad / LinkedIn Carousel Slide 1 (vs. Glean & Dust per-seat tax):** *"Paying `US\$30–\$50/user/month` for 250 employees to get read-only AI search that still hallucinates on exceptions? Move to flat `A\$5,000/month` deterministic pre-write verification."*
9. **CTO Upgrade-Safety Hook (introducing Slow-Loop certification):** *"Swapping `Qwen3` for `Qwen4` or fine-tuning a private model can silently collapse edge-case accuracy by `12+` points. Never promote a model without a zero-regression replay scorecard on your own history."*
10. **Founder Charter CTA (killing `A\$7,500` upfront risk):** *"14-day offline diagnostic on your anonymized history (`A\$7,500`, 100% credited to Month 1): `A\$0` owed on a CISO veto, 100% refunded if we don't compile a working skill and 50-case replay suite. Strictly capped at 2 cohorts/month through March 31, 2027."*

---

### 4. The 30-Day Launch Campaign Calendar (`L-14` to `L+16` | Target Launch: **March 2, 2027**)

*(Assumes Gate 0 complete by mid-February 2027: Phase 1B benchmark live, CREST + SOC 2 Type I reports ready, `1–2` warm Founding Design Partners active. Charter Launch Offer ends **March 31, 2027**.)*

| Day | Date (2027) | Channel | Action & Message |
| :--- | :--- | :--- | :--- |
| **L-14** | Feb 16 | GitHub + Blog | Publish open reproducible `tau-bench` Business Compiler benchmark (`0 / 1,940` illegal writes, `+10 pp` unseen Airline lift) + full methodology. |
| **L-12** | Feb 18 | LinkedIn (Founder) | Hook #5 post: honest engineering autopsy of why naive SFT & single-wave GRPO regressed—introducing deterministic replay certification. |
| **L-10** | Feb 20 | Partner Outreach | Brief 10 ANZ boutique vCISO / APRA CPS 230 & ERP consultancies with the Security Assurance Pack (CREST + SOC 2 Type I + `<25`-dep SBOM). |
| **L-8** | Feb 22 | LinkedIn + Email | Hook #1 post comparing flat-fee sovereign open-weight inference against unpredictable PAYG credit loops (`US\$47K` Copilot Studio case). |
| **L-6** | Feb 24 | ABM Wave 1 (`50` ANZ accounts) | Personalized CISO + COO cold outreach (Hooks #2 & #7) targeting ANZ Financial Services & Insurance/Claims Ops leads. |
| **L-4** | Feb 26 | Behind the Scenes | Post live 90-second terminal screencast: `graphlode_scrub.py` stripping PII locally + `network_mode: "none"` offline diagnostic run. |
| **L-2** | Feb 28 | LinkedIn + Partners | Publish Phase 1B messy-data extraction demo (ERP handoffs + email contradictions → compiled `.md` skill + `<50 ms` 50-case conflict probe). |
| **L-Day** | **Mar 2** | **All 3 Channels** | **Public Launch of the Charter Offer (2 cohorts/mo cap, ends Mar 31, 2027):** Launch post + 2-minute demo video (Hook #4) + open CISO Security Trust Pack download + ABM Wave 1 follow-up. |
| **L+2** | Mar 4 | ABM Wave 2 (`50` accounts) | Outreach to ANZ Healthcare, Logistics & B2B Ops COOs/CTOs highlighting Draft-First 60s Pre-Dispatch Outbox Hold (Hook #4). |
| **L+4** | Mar 6 | LinkedIn (Founder) | Hook #8 carousel: TCO teardown for a 250-person regulated firm (Glean vs. Copilot Studio vs. Palantir vs. flat `A\$5,000/mo` Graphlode). |
| **L+7** | Mar 9 | Partner Briefing | Live 30-minute technical Q&A webinar with partner vCISOs on `APRA CPS 230` & `DORA` AI write-path audit trails (decoupled from raw `<think>`). |
| **L+9** | Mar 11 | Behind the Scenes | Architecture teardown: Why PostgreSQL `SAVEPOINT` rollbacks take `4 ms` and how first-party draft connectors prevent settled-ledger corruption. |
| **L+11** | Mar 13 | ABM Wave 3 (`50` GCC/UK accounts) | Targeted outreach to UAE/KSA (`NESA`/`NCA ECC`) & UK (`FCA`/`DORA`) regulated CTOs/CISOs (Hook #6). |
| **L+13** | Mar 15 | LinkedIn + Email | Mid-month Charter cohort update: exact honest slot status (`X of 2` March slots remaining before March 31 close — never fabricated). |
| **L+16** | Mar 18 | Review & Retarget | Publish anonymized Phase 1B / diagnostic technical lessons; follow up all warm benchmark readers & CISO pack downloaders ahead of Mar 31 Charter close. |

* **What to Post When There Is Nothing New to Say:** (1) Weekly 60-second `SAVEPOINT` diff teardowns showing one real policy edge case caught in `4 ms`; (2) Open-weight model benchmark diffs (`Qwen3` vs new releases on deterministic policy compliance); (3) Container SBOM / CVE hygiene breakdowns for regulated CISOs; (4) Honest build-in-public logs of messy document-extraction edge cases fixed.

---

### 5. Budget Split, Max Allowable CAC & Weekly Stop-Loss Numbers

* **Monthly Budget (`A\$5,500/mo`):** ABM Outbound & Data **`A\$3,000` (`55%`)** · Partner Co-Sell & Briefings **`A\$1,500` (`27%`)** · Technical Proof & Content Distribution **`A\$1,000` (`18%`)**.
* **Maximum Allowable CAC (Computed From [numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json)):**
  * Monthly contribution per active enterprise = **`A\$4,748.50/month`**.
  * Expected 18-month initial customer tenure (`18` renewals) $\implies$ **18-Month Gross Contribution LTV = `18 × A\$4,748.50 = A\$85,473`**.
  * Targeting disciplined `< 6`-month contribution payback caps **Maximum Allowable Fully-Loaded CAC at `A\$28,491`** (and `< 3`-month cash payback at **`A\$14,245`**). Our CFO plan models **`A\$7,943`** fully-loaded Cold CAC (`1.7-month` payback), leaving wide headroom if conversion works—and exposing immediately if cold trust stalls.
* **Three Weekly Numbers to Watch (With Hard Change Triggers):**
  1. **Qualified COO/CTO/CISO Discovery Calls Booked / Week** — *Target:* `>= 3–4/week`. *Change trigger:* `< 2/week` for 2 consecutive weeks $\implies$ tighten messaging to ONE vertical & workflow (e.g., ANZ Insurance Claims/Refunds only) and pause multi-vertical outreach.
  2. **CISO Security Pack Pass Rate (Discovery → Offline Diagnostic Signed)** — *Target:* `>= 30%`. *Change trigger:* `< 15%` or repeated requests for SOC 2 Type II / specific connector $\implies$ halt cold spend and close the named security/connector gap first.
  3. **Offline Diagnostic → Paid Month-1 Conversion Rate** — *Target:* `>= 65%` (modeled `1.50` diagnostics per landed account). *Change trigger:* `< 50%` after first `4` diagnostics $\implies$ audit Phase 1B rule-extraction precision and operator workflow friction before booking more diagnostics.

*Compliance Note:* Disclose all `15%` partner referral relationships transparently; follow Australian Consumer Law (ACCC), UK ASA, and regional GCC B2B advertising rules regarding benchmark claims and money-back guarantee terms (not legal advice).

## Brand

* **Brief Inputs:** [idea.md](file:///home/ubuntu/graphlode/founder/idea.md), [marketing.md](file:///home/ubuntu/graphlode/founder/marketing.md) (Positioning Version A: Sovereign Pre-Write Policy Firewall & Executable Company Brain), [competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md) (stay clear of `Glean`, `Dust`, `Credal`, `Cohere`, `Palantir`, `Celonis`, `ServiceNow`, `UiPath`, `Databricks`, `n8n`), and [panel/results.md](file:///home/ubuntu/graphlode/founder/panel/results.md).
* **Legal Entity Note:** **Huginn Pty Ltd** (Australia) trading as **Graphlode** (ASIC business name `A\$47/1yr` or `A\$108/3yr`). Keep *Huginn* strictly in legal/contract footers to avoid collision with the open-source Huginn automation project.

---

### 1. Name Candidates (10 Across Styles) & Shortlist Checks

| # | Candidate | Style | What It Says | Sound Out Loud | Sign / 32px Icon Readability | Key Risk |
| :---: | :--- | :--- | :--- | :--- | :--- | :--- |
| **1** | **Graphlode** *(Recommended — Active Name)* | Evocative / Compound | Deep rich vein ("motherlode") of verified company graph truth | Crisp 2-syllable (`GRAF-lohd`) | Clean wordmark; strong geometric `G`/vein icon | Mild confusion with academic *Graph ODE* papers; easy to clarify. |
| **2** | **PolicyLode** | Descriptive | Concentrated repository of executable company policies | Clear 4-syllable (`POL-ih-see-lohd`) | Longer in 32px app chrome | Sounds slightly narrower (policy only, less graph/model evolution). |
| **3** | **RuleLode** | Descriptive | Deterministic rule vault powering AI decisions | Punchy 2-syllable (`ROOL-lohd`) | Very legible | Sounds slightly rules-engine-legacy vs. modern sovereign AI. |
| 4 | **Savepoint** | Descriptive (Technical) | Instant database rollback before committing writes | Strong 2-syllable (`SAYV-point`) | Strong | Too generic/descriptive to register cleanly as a trademark in Class 9/42. |
| 5 | **Lodegate** | Compound / Evocative | Hard pre-write gate protecting operational value | Crisp 2-syllable (`LOHD-gayt`) | Strong | `lodegate.com` is already registered (RDAP HTTP 200). |
| 6 | **ClauseGuard** | Descriptive | Guardrail checking actions against contract clauses | Clear 2-syllable | Clear | `clauseguard.ai` already resolves; skews purely legal-tech. |
| 7 | **IronLedger** | Evocative | Immutable deterministic financial/policy ledger | Heavy 4-syllable | Good | `ironledger.com` and `.ai` already resolve; sounds crypto/Web3. |
| 8 | **Verilode** | Invented | Verified vein of operational truth | Smooth 3-syllable (`VAIR-ih-lohd`) | Good | `verilode.com` already resolves. |
| 9 | **Huginn Ops** | Founder / Entity | Existing Australian Pty Ltd name | Niche Norse reference | Weak | Collides directly with the popular open-source `huginn` GitHub agent project. |
| 10 | **SouthernVault** | Place / Sovereignty | Regional ANZ sovereign data vault | Clear 3-syllable | Medium | Locks brand geographically to Australia/NZ when expanding to GCC & UK/EU. |

#### Shortlist Verification (`Graphlode`, `PolicyLode`, `RuleLode`)

> *Disclaimer: These are public web, DNS, and RDAP checks run December 17, 2026 — **not legal advice**. Nothing is protected until officially filed, and a qualified trademark attorney must confirm clearance before spending on permanent brand collateral.*

| Check | **1. Graphlode *(Top Pick)*** | **2. PolicyLode** | **3. RuleLode** |
| :--- | :--- | :--- | :--- |
| **Domains (Live RDAP / DNS Dec 17, 2026)** | `graphlode.com`: **RDAP 404 (likely available)**; `graphlode.com.au`, `.ai`, `.io`: no active A-record (confirm at registrar — AU `.com.au` requires ABN/ACN via auDA). | `policylode.com`: **RDAP 404 (likely available)**; `.com.au` confirm via registrar. | `rulelode.com`: **RDAP 404 (likely available)**; `.com.au` confirm via registrar. |
| **Social / Dev Handles (Public Search Dec 17, 2026)** | Zero active public accounts found for `github.com/graphlode`, `x.com/graphlode`, `youtube.com/@graphlode`, `instagram.com/graphlode` (verify TikTok & LinkedIn Company Page directly at signup). | No active public accounts surfaced. | No active public accounts surfaced (`RuleLock` exists separately at `rulelock.app`). |
| **Competitor Confusion Check ([competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md))** | Zero overlap with `Glean`, `Dust`, `Credal`, `Cohere`, `Palantir`, `Celonis`, `ServiceNow`, `UiPath`, `Databricks`, or `n8n`. | Zero direct overlap. | Zero direct overlap (avoid confusion with `RuleLock`). |
| **Official Trademark Registers to Check & File (`Class 9` Software + `Class 42` SaaS/AI)** | - **AU (IP Australia):** [search.ipaustralia.gov.au](https://search.ipaustralia.gov.au/trademarks/search/quick) (`A\$500` Picklist or `A\$660` TM Headstart for 2 classes)<br>- **US (USPTO):** [tmsearch.uspto.gov](https://tmsearch.uspto.gov/)<br>- **UK (UKIPO):** [trademarks.ipo.gov.uk](https://trademarks.ipo.gov.uk/ipo-tmtext)<br>- **EU (EUIPO):** [euipo.europa.eu/eSearch](https://euipo.europa.eu/eSearch/) | Same 4 official registers in Classes `9` & `42`. | Same 4 official registers in Classes `9` & `42`. |

---

### 2. Voice, Promise & Taglines

* **One-Line Promise (What Every Customer Can Count On, Every Time):**
  > *No AI recommendation touches your live operational database until your own compiled company rules verify it inside your own security perimeter.*
* **Three Tagline Options:**
  1. **`Zero illegal writes. 100% yours.`** *(Recommended — sharp, technical, sovereign, memorable for CTOs and CISOs.)*
  2. **`The compiler for enterprise AI.`** *(Strong YC / engineering-authority framing.)*
  3. **`Deterministic guardrails for sovereign operations.`** *(Best fit for compliance/APRA CPS 230/DORA executive decks.)*
* **Brand Voice (3 Adjectives + Do / Don't):**
  1. **Deterministic** — *Do:* Lead with verifiable numbers (`0 / 1,940`, `<5 ms`, `<25` pinned packages, exact SQLSTATE codes). *Don't:* Use hand-wavy AI hype ("magical," "autonomous superintelligence," "revolutionary").
  2. **Sovereign** — *Do:* Speak like an infrastructure security architect who respects CISO vetoes and customer data ownership. *Don't:* Sound like a Silicon Valley SaaS marketer pushing multi-tenant cloud lock-in.
  3. **Candid** — *Do:* State exact limits upfront (e.g., draft-first pre-dispatch hold vs. external ERP rollback; why we gate model upgrades after proving RL can regress). *Don't:* Bury caveats in fine print or inflate benchmark metrics.
* **Before / After Rewrite From [pitch.md](file:///home/ubuntu/graphlode/founder/pitch.md):**
  * *Before (`pitch-v1.md`):* *"Installed inside your own VPC or on-prem environment as a lean container (<25 hash-pinned permissive core packages, zero frontier-lab data egress), Graphlode connects via opt-in sidecars (Singer, MCP, webhooks, CDC) to allowlisted operational ERP, ticketing, CRM, finance, email/Slack, and document stores—compiling scattered company know-how into a Two-Tier Hybrid Graph..."*
  * *After (Graphlode Voice):* *"Run Graphlode offline inside your own perimeter on 50 anonymized exceptions first—zero network access, zero live credentials, zero third-party sidecars. Every policy check executes in under 5 milliseconds before a single draft ever reaches your ERP."*

---

### 3. Visual Identity Brief (Colours, Type, Logo & First 5 Touchpoints)

* **Colour Palette (3 Core Colours — All Verified WCAG 2.1 AA/AAA Contrast):**
  * **Obsidian Slate (`#0F172A`) — Primary Structure & Authority:** Headers, dark technical console surfaces, primary body text on light backgrounds (`17.06:1` **AAA** on `#F8FAFC`).
  * **Alabaster Paper (`#F8FAFC`) — Clean Audit Canvas:** Executive scorecards, QBR/CISO PDF packs, light UI backgrounds (`17.06:1` **AAA** with `#0F172A`).
  * **Deep Lode Ochre (`#92400E`) / Lode Amber Accent (`#D97706`) — The Vein of Value:** Primary CTAs (`#FFFFFF` on `#92400E` = `7.09:1` **AAA**; `#0F172A` on `#D97706` = `5.60:1` **AA** for badges/buttons) symbolizing refined operational value extracted from raw data.
  * *Functional Semantic Verification Accent:* **Deep Emerald (`#065F46`)** strictly for `SAVEPOINT PASS` / `0 ILLEGAL WRITES` badges (`7.34:1` **AAA** on `#F8FAFC`; `7.68:1` **AAA** with `#FFFFFF`).
* **Typography (100% Free Open Font License — Zero Licensing Risk):**
  * **Display / Headings:** **`Space Grotesk`** (SIL Open Font License 1.1, [Google Fonts](https://fonts.google.com/specimen/Space+Grotesk)) — geometric precision suited to systems engineering and CISO briefings.
  * **Body / UI:** **`IBM Plex Sans`** (SIL Open Font License 1.1, [Google Fonts](https://fonts.google.com/specimen/IBM+Plex+Sans)) — ultra-legible tables, contracts, and regulated audit reports.
  * **Code / SQL / Diffs / Audit IDs:** **`IBM Plex Mono`** (SIL Open Font License 1.1, [Google Fonts](https://fonts.google.com/specimen/IBM+Plex+Mono)) — SHA-256 hashes, `SAVEPOINT` diffs, SBOM manifests.
* **Logo Brief:**
  * *What it must say:* Precision, containment, and verified structure — a hexagonal or crystalline ledger prism split by a single luminous amber/emerald vein representing a `SAVEPOINT` gate.
  * *Where it must work:* Crisp monochrome `32×32 px` favicon / terminal ASCII banner, white-on-slate Docker/GitHub avatar, and high-resolution print header on CISO security packs and board scorecards.
  * *What to avoid:* Generic glowing brains, neural-network sparkles, purple AI gradients, or anything resembling Palantir's orb, Glean's sparkle, or Celonis's circle. *(Concepts can be generated on request via `image-generator` and marked strictly as concepts, not finished trademarked artwork.)*
* **The First Five Touchpoints:**
  1. **Homepage Hero:** Obsidian Slate header, 12-word value proposition (*"Compile messy company rules into a `<5 ms` sovereign pre-write AI firewall"*), side-by-side live `SAVEPOINT BLOCKED → BACKTRACK → PASS` diff terminal visual, and one primary CTA (`Download CISO Security Pack & Book Offline Diagnostic`).
  2. **Offline Diagnostic Packaging (`archive-pov` Kit):** A clean versioned `.tar.gz` + `.sha256` bundle containing `graphlode_scrub.py`, signed SBOM (`syft`/`trivy` JSON + plain-English PDF summary), and a 1-page air-gapped quickstart card.
  3. **Invoice & Diagnostic Confirmation:** Clean Xero/Airwallex PDF stating exact scope (`1` workflow, `14` days, `A\$7,500` fee-at-risk), explicit money-back criteria, CISO veto `$0` clause, and `100%` Month-1 credit rule.
  4. **First Public Launch Post (LinkedIn / GitHub):** Open reproducible `tau-bench` engineering table (`0 / 1,940` illegal writes, `+10 pp` unseen Airline lift, honest GRPO autopsy) — zero hype, link to code and methodology.
  5. **Reply to First Customer Complaint or Parser Miss:** Acknowledge within `2` business hours, reproduce the exact exception inside a rolled-back `SAVEPOINT` test fixture, attach the deterministic failing/passing diff and patch SHA-256, and show the updated `50`-case replay probe proving zero regressions before asking the operator to re-approve.

## Operations

* **Operating Base:** Australia (`Huginn Pty Ltd` trading as **Graphlode**), serving ANZ first, then GCC (`UAE`/`KSA`) and UK/EU regulated mid-market enterprises.
* **CFO Cost Verification:** All public supplier rates verified below stay within the conservative buffers modeled in [numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json) (`A\$600/mo` hosted OVH enclave COGS, `A\$18.5K` CREST pen-test, `A\$16K` SOC 2 kickoff, `A\$1,000/mo` accounting/admin, `0.58%` wire/FX fees). No emergency re-run of `numbers.json` is triggered.

---

### 1. The Daily & Weekly Operating Cycle (`[CV]` = Customer-Visible)

1. **08:00 AEST — Infrastructure, Security & Replay Health Check:** Verify hosted OVHcloud enclaves (zero dead-letter outbox stalls, Postgres backup integrity, GPU warm-shift schedule) and nightly `trivy`/`syft` CVE scans on base Docker images.
2. **08:30 AEST — Customer Support & Policy-Miss Triage `[CV]`:** Respond to any active diagnostic or production Slack/email/ticket questions (`< 2-hour` SLA); reproduce any parser/rule edge case inside a rolled-back local `SAVEPOINT` fixture.
3. **09:30 AEST — Deep Engineering / Active Diagnostic Delivery `[CV]`:** Build Phase 1B ingestion/connectors, compile client anonymized exports inside offline `archive-pov`, review extracted policy contradictions, and generate 50-case replay scorecards.
4. **13:00 AEST — Outbound, Partner Briefings & Executive Demos `[CV]`:** Run COO/CTO/CISO discovery calls, walk CISOs through the SBOM + CREST/SOC 2 assurance pack, and coordinate vCISO/ERP partner introductions.
5. **16:00 AEST — Release Hygiene, Billing & Audit Logging `[CV]`:** Sign container releases (`cosign`/SHA-256), send Xero/Airwallex invoices, update SOC 2 evidence collection (Vanta/Drata), and close the daily incident/decision log.
6. **Friday 15:00 AEST — Weekly Cadence:** Run full `./scripts/verify_sbom.sh` & `./scripts/backup_restore_verify.sh --verify-roundtrip`, review weekly marketing KPIs (`discovery calls`, `CISO pass rate`, `diagnostic conversion`), and prepare quarterly model-upgrade replay schedules for enrolled accounts.

---

### 2. Verified Suppliers & Public Price Benchmarks (December 2026)

| Category | Suppliers (2–3 Real Options) | Public Price / Quote Path | MOQ, Lead Time & Payment Terms | Sources |
| :--- | :--- | :--- | :--- | :--- |
| **Sovereign GPU & Core Hosting (`+A\$1.5K/mo` Add-On + R&D)** | 1. **OVHcloud Public Cloud** (Sydney / Gravelines EU)<br>2. **Vultr / Australian Sovereign Cloud (AUCloud / Vault Cloud)** *(for Australian ISM/DISP hosted requests)* | OVHcloud `l4-90` (`1× NVIDIA L4 24GB`, 22 vCPU, 90GB RAM): **`US\$1.00/hr` (`~A\$1.54/hr`; `~A\$407/mo` at 264 warm-shift hrs)** or `US\$720/mo` 24/7; `l40s-90` (`48GB`): **`US\$1.80/hr` (`€1.40/hr`)**; `vRack` + free egress included. AUCloud/Vault: custom quote. | No MOQ on OVHcloud hourly; `< 10 min` provision; monthly postpaid card/wire. *(Matches `A\$600/mo` COGS buffer incl. Core VPS `~A\$115/mo` + storage.)* | [OVHcloud Public Cloud Prices](https://www.ovhcloud.com/en-au/public-cloud/prices/) |
| **Independent CREST Penetration Testing (`A\$18.5K` Startup)** | 1. **Siege Cyber** (AU CREST-approved)<br>2. **Vectra Corporation** (AU CREST-approved)<br>3. **Vertex Cyber Security** / **CyberCX** (AU CREST-approved) | Quote-only (`5–7` consultant-days for container + first-party connector + Control Room grey-box scope + re-test; AU boutique benchmark `A\$15K–A\$22K`; open question: obtain 3 written quotes before committing). | 1 engagement; **`2–4` weeks** booking lead time + `1–2` weeks execution/report; 50% deposit / 50% report. | [CREST Approved Directory](https://www.crest-approved.org/), [Siege Cyber](https://siegecyber.com.au/), [Vectra](https://www.vectra-corp.com/), [Vertex](https://vertexcybersecurity.com.au/) |
| **SOC 2 Type I/II Compliance Platform & Auditor (`A\$16K` Startup)** | 1. **Vanta** + Boutique AICPA/ASAE 3150 CPA (e.g., **AssuranceLab** AU / **Prescient Assurance**)<br>2. **Drata** + **Sensiba** / **Johanson Group** | Quote-only startup bundles (`~US\$5K–US\$10K/yr` platform + `~US\$6K–US\$12K` Type I audit; total `~A\$16K–A\$25K`; open question: request 2 written startup quotes). | Annual platform + fixed-fee audit; **`4–8` weeks** readiness to Type I report (`3–6` months observation for Type II). | [Vanta](https://www.vanta.com/), [Drata](https://drata.com/), [AssuranceLab](https://www.assurancelab.com.au/) |
| **B2B Payments, Multi-Currency FX & Accounting** | 1. **Airwallex Australia** (primary B2B multi-currency AUD/USD/AED/GBP/EUR)<br>2. **Stripe Australia** (optional card checkout)<br>3. **Xero Australia** (bookkeeping & BAS/GST) | **Airwallex Explore:** `A\$0/mo` (with `A\$5K/mo` deposit or `A\$10K` balance; else `A\$29/mo`), **`0.5%` FX** on major currencies. **Stripe AU:** `1.65% + A\$0.30` domestic cards (note: RBA banned card surcharging from Oct 1, 2026); `1% + A\$0.30` capped `A\$3.50` BECS/PayTo. **Xero AU Grow:** **`A\$78/mo` inc. GST** (multi-currency + 2 payroll seats). | No MOQ; 1–3 business days KYC; monthly billing. Prefer B2B Airwallex bank transfer/PayTo over cards on `A\$5K–A\$7.5K` invoices to avoid `1.65%–5.15%` card/FX drag. | [Airwallex AU](https://www.airwallex.com/au), [Stripe AU](https://stripe.com/au/pricing), [Xero AU](https://www.xero.com/au/pricing-plans/) |
| **Tech PI & Cyber Insurance (`A\$10M` Limit)** | 1. **BizCover Australia** (SME/tech broker)<br>2. **Upcover** / **Marsh Australia** / **Dual Australia** | Quote-only (`A\$10M` Tech Professional Indemnity + `A\$2M–A\$5M` Cyber Liability; AU B2B SaaS benchmark `~A\$12K–A\$20K/yr` inside our `A\$3,400/mo` insurance + SOC 2 line; open question: pull 2 formal broker quotes). | Annual policy; `3–7` business days underwriting; monthly or annual pay. | [BizCover AU](https://www.bizcover.com.au/), [Upcover AU](https://www.upcover.com/) |

---

### 3. People & Weekly Staffing Rota

* **Benchmark Wage Assumption (Australia 2026):** Public AU market benchmarks put Senior Software Engineers at **`A\$135,000–A\$180,000/yr` base** (`Levels.fyi` median total comp `~A\$193K–A\$204K`) plus **`12%` mandatory Australian Superannuation Guarantee** ([Levels.fyi AU](https://www.levels.fyi/t/software-engineer/levels/senior/locations/australia)). Fractional senior contractor billing of **`A\$150/hr`** (`~A\$1,200/day`) aligns cleanly with `numbers.json`.
* *Accountant Flag:* Have an Australian accountant verify contractor vs. employee sham-contracting tests, Superannuation Guarantee (`12%`) obligations on sole-trader contractors, WorkCover (state workers' compensation), and state payroll tax thresholds before hiring.

| Phase | Roles | Weekly Hours & Rota | Monthly Cash Cost |
| :--- | :--- | :--- | :--- |
| **Months 1–4 (Slow Start / Gate 0 & Customers #1–#2)** | **Solo Technical Founder** (Engineering, Diagnostics, Sales, CISO Briefings, Ops) | `55–65 hrs/wk`: Mon–Thu AM engineering/diagnostics (`28h`), Mon–Thu PM outreach/CISO calls (`16h`), Fri QA/SBOM/admin/content (`12h`). **Hard cap: `2` diagnostics/month.** | `A\$8,500/mo` founder draw (`A\$0` contractor payroll) |
| **Months 5–12 (Planned Volume: `4 → 14` Active Accounts)** | **Founder** (`55 hrs/wk`) + **Fractional Senior Ingestion / Connector Engineer** (`~20–35 hrs/mo` averaged across H2) | Founder owns sales, architecture, CISO sign-off & quarterly scorecards; Fractional Engineer runs Tue/Thu blocks (`10–15 hrs/wk` peak) building first-party ERP draft connectors and supporting `A\$7,500` diagnostic data cleanup. | `A\$11,500/mo` blended (`A\$8.5K` draw + `A\$3.0K` H2-averaged fractional eng; scales up as accounts cross `10+`) |

---

### 4. One-Page Standard Operating Procedures (SOPs)

#### SOP 1 — Morning Operations & Security Check (`15 min`, Mon–Fri)
1. Check hosted OVHcloud enclave health endpoints (`/healthz`, disk `< 75%`, backup verification timestamp `< 24h`, outbox dead-letter count `== 0`).
2. Review automated overnight GitHub Actions `trivy` CVE scan on pinned base images (`0` fixable `HIGH`/`CRITICAL` allowed).
3. Check customer support inbox/Slack channels; acknowledge any alert within `2` business hours.
4. Confirm warm-shift GPU start/stop timers align with customer business hours (preventing idle GPU spend).

#### SOP 2 — 14-Day Offline Sovereign Process Diagnostic (`archive-pov` Fulfillment)
1. **Day 1 (Kickoff & Local Scrubbing):** Send customer the signed `.tar.gz` kit (`graphlode_scrub.py` + `archive-pov` container + SBOM PDF). Customer selects `1` workflow (`50–200` historical cases + written policy docs), runs `python3 -I scripts/graphlode_scrub.py` locally to strip all PII, and verifies `0` raw PII remains.
2. **Days 2–4 (Offline Ingestion & Contradiction Mining):** Customer (or founder over screen-share on anonymized export) loads the scrubbed bundle into `archive-pov` (`network_mode: "none"`). Run Phase 1B extraction to surface policy-vs-practice contradictions with exact source IDs.
3. **Days 5–7 (Human Rule Sign-Off & Compilation):** Hold a `60-minute` Ops Lead review resolving contradictions, compile the versioned Executable Skill (`.md`) + closed-AST PostgreSQL `SAVEPOINT` policy predicates, and run `<50 ms` 50-case conflict probes.
4. **Days 8–12 (Replay Benchmark):** Execute the `50`-case historical replay benchmark (`Qwen3` `thinking=ON` + `SAVEPOINT` compiler) measuring `0%` escaped illegal writes and pre-agreed assisted-decision citation precision.
5. **Days 13–14 (Executive Readout & Gate Decision):** Deliver deterministic Diff Scorecard PDF. If all pre-agreed criteria pass, credit `A\$7,500` toward Month 1 upon CISO clearance; if criteria miss or CISO vetoes, execute 100% refund/waiver within `5` business days.

#### SOP 3 — Handling a Customer Complaint or Policy Parser Miss (`< 24-Hour` Closure)
1. Acknowledge receipt within `2` business hours; log incident ID, tenant/workspace, and exact affected workflow record.
2. Never patch live production rules ad-hoc. Capture the anonymized failing case as a permanent regression fixture.
3. Author the rule/parser fix in a branch, run the `50`-case rolled-back `SAVEPOINT` behavioral-contrast probe (`<50 ms`) + full `pytest` suite (`>= 90%` coverage).
4. Share the deterministic before/after `SAVEPOINT` diff and updated regression report with the customer's Ops Lead; deploy signed container update only after approval (retaining 60-second outbox hold / instant rollback).

#### SOP 4 — Quarterly Model Evolution & Certified Upgrade Run (`Slow Loop`)
1. Export the customer's `>= 1,000` human-verified, scrubbed historical production traces inside their isolated replay environment (zero cross-customer data mixing).
2. Run the automated replay harness comparing the current production model vs. candidate open-weight release (e.g., `Qwen3 → Qwen4`) or controlled tuned adapter across identical `SAVEPOINT` rules and `0%` illegal-write gates.
3. Senior engineer audits any task-level regressions (`McNemar` / task sign diffs) and signs the Executive Diff Scorecard (`~4–6` hrs total).
4. **Hard Gate:** Promote candidate **only** if it strictly improves target workflow metrics with `0` safety/policy regressions. If no candidate beats baseline, keep current production model and invoice **`A\$0`** for the quarter.

#### SOP 5 — Friday Close & Weekly Reorder / Cash Check (`30 min`)
1. Run `./scripts/verify_sbom.sh` and `./scripts/backup_restore_verify.sh --verify-roundtrip` on release candidate; archive artifacts.
2. Reconcile Xero bank feeds + Airwallex balances + OVHcloud monthly GPU burn vs. budget (`alert if GPU > 110%` of forecast).
3. Review weekly sales/marketing stop-loss metrics (`discovery calls`, `CISO pass rate`, `diagnostic conversion`) and update Cohort Capacity (`X/2` slots).

---

### 5. Minimal Production Tool Stack (Published 2026 Prices)

| Function | Tool | Published Price (AUD) | Why This Tool |
| :--- | :--- | ---: | :--- |
| **Bookkeeping & BAS/GST** | [Xero Australia Grow](https://www.xero.com/au/pricing-plans/) | **A\$78/mo** (inc. GST) | Australian GST/BAS native, multi-currency (AUD/USD/AED/GBP/EUR), direct Airwallex feed. |
| **B2B Multi-Currency Banking & FX** | [Airwallex Explore](https://www.airwallex.com/au) | **A\$0/mo** (`0.5%` FX; `A\$29/mo` if under threshold) | Eliminates `3%–5%` wire/card fees on `A\$5K–A\$7.5K` cross-border ANZ/GCC/UK B2B invoices. |
| **Card / Direct Debit Fallback** | [Stripe Australia](https://stripe.com/au/pricing) | Pay-as-you-go (`1.65% + A\$0.30` card; `A\$3.50` cap PayTo/BECS) | Clean fallback for `A\$7,500` diagnostic PayTo/direct-debit without violating Oct 2026 surcharge ban. |
| **Code, CI, Issue Tracking & Docs** | [GitHub Team](https://github.com/pricing) | `US\$4/user/mo` (`~A\$6–A\$12/mo`) | Single source of truth for code, signed OCI containers, SBOM CI, and customer SOPs. |
| **Cloud & GPU Infrastructure** | [OVHcloud Public Cloud](https://www.ovhcloud.com/en-au/public-cloud/prices/) | Usage (`~A\$1,600/mo` R&D + `A\$600/mo` per hosted enclave) | Non-US sovereign European/APAC cloud with zero egress fees and native private `vRack`. |
| **Compliance Evidence Automation** | [Vanta](https://www.vanta.com/) or [Drata](https://drata.com/) | Included in `A\$16K` startup + `A\$3.4K/mo` compliance line | Automates continuous SOC 2 Type I/II control monitoring and CISO trust-center portal. |

---

### 6. Licences, Permits, Compliance & Insurance Checklist (Australia — Huginn Pty Ltd)

> *Not legal, tax, or regulatory advice. Rules vary by state/jurisdiction and change regularly — confirm every item below with an Australian commercial lawyer, accountant, and insurance broker.*

- [ ] **ASIC Business Name (`Graphlode` under `Huginn Pty Ltd`):** `A\$47/1yr` or `A\$108/3yr` — [asic.gov.au/for-business/registering-a-business-name](https://asic.gov.au/for-business/registering-a-business-name/)
- [ ] **IP Australia Trademark Filing (`Graphlode`, Classes `9` & `42`):** `A\$500` Picklist (`A\$660` TM Headstart) — [ipaustralia.gov.au/trade-marks](https://www.ipaustralia.gov.au/trade-marks)
- [ ] **ATO ABN, GST Registration (`>= A\$75K` turnover threshold) & R&D Tax Incentive Eligibility:** Confirm 43.5% refundable AU R&DTI eligibility on Phase 1B/compiler R&D — [ato.gov.au](https://www.ato.gov.au/) & [business.gov.au/grants-and-programs/research-and-development-tax-incentive](https://business.gov.au/grants-and-programs/research-and-development-tax-incentive)
- [ ] **Australian Privacy Act 1988 (APPs) & Notifiable Data Breaches (NDB) Scheme:** Maintain zero-PII scrubber procedures and NDB response plan — [oaic.gov.au](https://www.oaic.gov.au/privacy/australian-privacy-principles)
- [ ] **APRA CPS 230 Material Service Provider Readiness Pack (CUEC Matrix):** Publish Customer Shared-Responsibility matrix, exit/portability plan, and BCP/DR test records — [apra.gov.au/operational-risk-management](https://www.apra.gov.au/operational-risk-management)
- [ ] **GCC (`UAE PDPL/NESA`, `KSA PDPL/NCA ECC`) & UK/EU (`UK GDPR`, `DORA`, `NIS2`) Cross-Border Data Transfer Posture:** Default to `100%` in-country BYO-VPC deployment (`0` cross-border data export) backed by standard B2B DPAs.
- [ ] **`A\$10M` Tech Professional Indemnity & Cyber Liability Insurance:** Confirm policy explicitly covers AI software/advisory errors and contractual liability cap (`12` months' fees) before first live enterprise MSA.

---

### 7. Ten-Item Operational Risk Register

| # | Risk | Likelihood | Impact | Concrete Mitigation & Fallback Plan |
| :---: | :--- | :---: | :---: | :--- |
| **1** | **Cold enterprise sales stall at `0%` due to missing SOC 2 / CREST & `0` live references** *(Proven by `0/20` panel)* | **High** | **Critical** | Do not burn cold ABM spend before Gate 0: close `1–2` warm Founding Design Partners at `A\$0` upfront fee while completing CREST pen-test + SOC 2 Type I report. |
| **2** | **Phase 1B fails to auto-extract clean rules from messy real ERP/email/PDF data** | **High** | **Critical** | Benchmark Phase 1B offline on CPU (`CRMArena-Pro` + ugly PDFs/emails) *before* rewriting v2 core; restrict v1 to `1` well-structured workflow family if open extraction is noisy. |
| **3** | **Solo founder illness or bandwidth burnout (`> 2` diagnostics/month)** | **Medium** | **High** | Enforce hard `2` diagnostics/month Charter cap; pre-vet 1 Australian fractional senior backend contractor by Month 3 with documented SOPs & automated CI. |
| **4** | **First-party ERP connector breaks on customer ERP schema update** | **Medium** | **High** | Draft-only / 60-second pre-dispatch outbox hold prevents silent ledger corruption; schema-introspection pre-flight check (`fields_get` pattern) fails closed and alerts Ops immediately. |
| **5** | **Customer CISO vetoes deployment over un-audited dependencies or scrubber PII miss** | **Medium** | **High** | Zero-dependency stdlib `graphlode_scrub.py` with local canary verification before upload; automated `./scripts/verify_sbom.sh` blocks any release with `> 24` core deps or `HIGH`/`CRITICAL` CVEs. |
| **6** | **OVHcloud Sydney/EU GPU instance shortage or region outage** | **Low–Med** | **Medium** | Core `PostgreSQL 17` + deterministic rule checks stay online on Node 1 CPU (`0` data loss); maintain tested fallback Terraform profile for AWS Sydney / Azure Australia East BYO-VPC `vLLM`. |
| **7** | **Quarterly open-weight upgrade or fine-tuning run regresses production accuracy** | **Medium** | **High** | Hard automated replay promotion gate (`0` regressions required); auto-retain current production weights and bill `A\$0` for that quarter (turning the gate itself into proof of value). |
| **8** | **Peak cash trough (`-A\$139K`) exhausted before Month-7 break-even** | **Medium** | **Critical** | Gate `A\$34.5K` CREST/SOC 2 spend and `A\$5.5K/mo` cold outbound behind `>= 2` signed Founding Design Partner LOIs or YC/pre-seed funding; cut fixed draw/GTM immediately if Month-4 MRR `< A\$10K`. |
| **9** | **Diagnostic refund disputes over subjective success criteria** | **Medium** | **Medium** | Write objective numeric pass/fail criteria (exact contradiction count, `0%` illegal writes on `50` planted/historical replay cases, citation accuracy %) into the signed 1-page diagnostic SOW before Day 1. |
| **10** | **Customer demands live ERP rollback after a committed write** | **Low–Med** | **High** | Explicitly document in MSA and UI that v1 writes strictly as ERP drafts/internal notes or behind a 60-second pre-dispatch hold—never claiming post-settlement financial ledger undo. |

## Launch plan

* **Start Date:** December 18, 2026
* **Target Public Launch Date (Cold Outbound & Charter Launch):** **Tuesday, March 2, 2027** *(Earliest realistic date given `Phase 1B` proof + `v2` core build + `4–8` week SOC 2 Type I & `3–6` week CREST pen-test lead times in [ops.md](file:///home/ubuntu/graphlode/founder/ops.md) and `L-14` marketing kickoff on February 16, 2027 in [marketing.md](file:///home/ubuntu/graphlode/founder/marketing.md).)*
* **Charter Opening Offer End Date:** **March 31, 2027** (`2` cohorts/month cap).

---

### 1. Test Before You Spend (`< A\$500` Real-World Validation Gate — Dec 18, 2026 to Jan 8, 2027)

Because both the Board (**`0 FUND · 1 FUND IF · 2 PASS`**, `4.3/10`) and the 20-buyer cold panel (**`0 buy · 20 pass`**, `0%`) flagged the exact same existential risk—cold regulated buyers refusing to be "Customer Zero"—**do NOT commit the `A\$48,500` startup budget (`A\$18.5K` CREST + `A\$16K` SOC 2 + legal/ABM) until this cheap 3-week real-world test passes:**

* **The Real-World Test:**
  1. **Landing Page With Real Prices (`< A\$150` domain + static site):** Publish `graphlode.com` with the exact positioning from [marketing.md](file:///home/ubuntu/graphlode/founder/marketing.md), real published pricing (`A\$5,000/month` flat BYO-VPC; `A\$7,500` risk-reversed offline diagnostic), open reproducible `tau-bench` proof (`0 / 1,940` illegal writes), and a direct **"Request Offline Diagnostic Kit / Founding Cohort Slot"** button.
  2. **25 Direct Executive Discovery Interviews (`10` Warm/2nd-Degree Network + `15` Cold ANZ Regulated COOs/CTOs/CISOs):** Focus on Financial Services, Insurance/Claims, and regulated B2B Ops (`50–1,000` staff) to test **which single bleeding workflow** triggers immediate urgency and whether buyers will run the zero-network offline `archive-pov` diagnostic.
  3. **CPU-Only Phase 1B Proof (`A\$0` GPU Spend):** Benchmark automated messy-data rule extraction on public ERP/email/contract records on `lode-dev` CPU so real prospects see messy-data proof, not just synthetic `tau-bench`.
* **Pre-Registered Success Line (Locked Before Running):**
  * **PASS (Unlock Startup Spend & v2 Build):** **`>= 2` Founding Design Partners** sign a written offline diagnostic agreement (`A\$0` upfront fee for Founding Partners `#1–#2`, converting to `A\$5,000/mo` upon passing 50-case replay + CISO gate) **AND `>= 3` cold regulated executives** confirm in writing they will trigger a paid `A\$7,500` risk-reversed offline diagnostic once CREST + SOC 2 Type I reports are delivered.
  * **FAIL / STOP-LOSS (Do NOT Spend `A\$48.5K`):** If `< 2` regulated teams will even export 50 anonymized exceptions into a zero-network container at `A\$0` upfront after `25` conversations, **trust real buyers over projections**—freeze the broad five-vertical push, re-narrow immediately to **one** reachable vertical where warm founder doors exist (including re-evaluating warm AU/ME Odoo partners as Wedge #1 under the Company Brain architecture), and return to `/founder-offer` and `/founder-pricing`.

---

### 2. The Countdown (Dec 18, 2026 $\rightarrow$ March 2, 2027)

*`[CP]` = **Critical Path** (slipping this task moves the March 2, 2027 public launch date).*

| Week | Dates | Track | Tasks, Owners (`Founder` unless noted) & Deadlines |
| :--- | :--- | :--- | :--- |
| **W1** | Dec 18–24 | **Test + Legal** | Register `Graphlode` ASIC business name (`A\$47`), register `graphlode.com` / `.com.au`, file IP Australia TM Headstart check (`Classes 9 & 42`), launch pricing landing page, kick off CPU-only **Phase 1B** messy-data extraction proof `[CP]`, send first `10` warm + `15` cold executive invites `[CP]`. |
| **W2–W3** | Dec 25–Jan 8 | **Real Test + Phase 1B** | Complete `25` executive discovery calls `[CP]`; publish CPU **Phase 1B** messy-data extraction + contradiction-mining benchmark `[CP]`; pull `3` written AU CREST pen-test quotes (`Siege Cyber`, `Vectra`, `Vertex`), `2` SOC 2 Type I quotes (`Vanta`/`Drata` + `AssuranceLab`), and `2` `A\$10M` Tech PI/Cyber quotes. **Jan 8 Go/No-Go Decision Gate `[CP]`.** |
| **W4–W5** | Jan 9–22 | **Build + Compliance** | *(Assuming Jan 8 Gate PASS)*: Sign `1–2` Founding Design Partners (`A\$0` offline diagnostic) `[CP]`; kick off **SOC 2 Type I** readiness in Vanta/Drata (`4–8` wk lead time) `[CP]`; book **CREST pen-test** slot (`2–4` wk lead time) `[CP]`; generalize `v0.2.1` into **Graphlode v2 Core** (`workspaces`, `access_scopes`, `entities`, `handoff_events`, `skills`, `policy_predicates`, `resource_ledger`) + **1st-party audited connector** for Founding Partner #1's ERP `[CP]`; instruct IT lawyer on B2B MSA + 12-mo cap + DPAs (`A\$6K`). |
| **W6–W7** | Jan 23–Feb 5 | **Soft Open (Founding Pilots) + YC** | Run **Soft Open / Founding Offline Diagnostics** (`archive-pov`) on Founding Partners `#1–#2` real anonymized exports `[CP]`; tune Phase 1B parser & confirm `< 5%` false positives / `0%` illegal writes; bind `A\$10M` Tech PI/Cyber insurance; lock Airwallex Explore + Xero Grow billing; record **2-minute YC Spring 2027 demo** (early Feb deadline). |
| **W8** | Feb 6–15 | **Security Certification + Brand** | Complete **independent CREST penetration test** execution & re-test remediation `[CP]`; complete **SOC 2 Type I** auditor fieldwork `[CP]`; finalize CISO Trust Pack PDF (CREST report + SOC 2 Type I + signed `<25`-dep SBOM + CUEC matrix); finalize `graphlode.com` brand visuals (`Space Grotesk`/`IBM Plex`, dark terminal `SAVEPOINT` diff hero) and verify `150` named ANZ/GCC/UK ABM accounts. |
| **W9 (`L-14` to `L-7`)** | Feb 16–23 | **Marketing Pre-Launch** | Execute [marketing.md](file:///home/ubuntu/graphlode/founder/marketing.md) `L-14` to `L-8`: publish open `tau-bench` Business Compiler benchmark (Feb 16), GRPO autopsy post (Feb 18), brief `10` ANZ vCISO/ERP partners with live CREST + SOC 2 Type I pack (Feb 20), publish Copilot PAYG vs flat-fee post (Feb 22). Confirm Founding Partner `#1` live reference permission `[CP]`. |
| **W10 (`L-6` to `L-1`)** | Feb 24–Mar 1 | **ABM Wave 1 + Dress Rehearsal** | Launch ABM Wave 1 (`50` ANZ Financial Services / Insurance accounts, Feb 24); post `graphlode_scrub.py` offline screencast (Feb 26) & Phase 1B demo (Feb 28); run full dress rehearsal of `./scripts/verify_sbom.sh`, `./scripts/backup_restore_verify.sh --verify-roundtrip`, diagnostic `.tar.gz` download, and Xero/Airwallex invoice templates (Mar 1) `[CP]`. |

---

### 3. Launch Day Run Sheet — Tuesday, March 2, 2027 (AEST)

| Time (AEST) | Owner | Channel / System | Action | Fallback (From [ops.md](file:///home/ubuntu/graphlode/founder/ops.md)) |
| :--- | :--- | :--- | :--- | :--- |
| **07:30** | Founder | Infra & CI | Run final health check on `graphlode.com`, CISO Trust Pack download link, demo sandbox on OVHcloud Sydney, and signed `archive-pov` artifact SHA-256. | If OVH demo VM stalls, serve pre-recorded crisp 2-min screencast + local laptop replay mirror. |
| **08:30** | Founder | LinkedIn + GitHub + Blog | Publish Launch Post & 2-Minute Demo Video (Hook #4: *"Zero illegal writes. 100% yours."*) announcing **2 Founding Charter Offline Diagnostic slots/month** (closing **March 31, 2027**). | If LinkedIn throttles links, place benchmark repo & CISO pack URL in first comment within 60s. |
| **09:30** | Founder | ABM Email Wave 1 Follow-Up | Send personalized launch note + direct CISO Trust Pack link to `50` warm/ABM ANZ COO/CTO/CISO targets. | Keep daily send volume `< 30`/mailbox to protect domain reputation. |
| **11:00** | Founder | Partner Channel | Message all `10` briefed ANZ vCISO / ERP consultancies with co-brandable 1-page CISO Assurance brief and `15%` partner referral terms. | Offer direct 15-min live SBOM walkthrough for any partner's hottest regulated client. |
| **13:00–17:00** | Founder | Live Responses & Discovery | Reply to every GitHub issue, LinkedIn comment, and executive email within `30 minutes`; book 20-minute qualification calls strictly around **1 painful workflow** + offline `archive-pov` diagnostic. | If any prospect requests live VPC connectors on Day 1, enforce SOP 2 (offline anonymized diagnostic first; live VPC only after CISO sign-off). |
| **17:30** | Founder | Analytics & CRM | Log Day-1 metrics (CISO pack downloads, discovery calls booked, GitHub stars/clones, objections heard) and queue Day-2 follow-ups. | Document any brand-new objection verbatim for Day-7 messaging update. |

---

### 4. The First 30 Days (`March 2 – April 1, 2027`)

#### Weekly Scorecard & Hard Change Triggers
| Metric | Source | Weekly Target | Trigger Level ("Change Something Immediately") |
| :--- | :--- | :--- | :--- |
| **Active Paying Enterprise Subscriptions** | [cfo.md](file:///home/ubuntu/graphlode/founder/cfo.md) | Month 3: `1` (from Founding Partner `#1`); Break-even: `5` by Month 7 | `0` paying conversions by Day 30 $\implies$ freeze `A\$5.5K/mo` outbound burn; audit why Founding Partner `#1` stalled. |
| **Qualified COO/CTO/CISO Discovery Calls** | [marketing.md](file:///home/ubuntu/graphlode/founder/marketing.md) | `3–4` calls/week | `< 2` calls/week for 2 straight weeks $\implies$ collapse pitch to **one single vertical & workflow** (ANZ Insurance/Financial Services). |
| **CISO Pack → Offline Diagnostic Signed** | [marketing.md](file:///home/ubuntu/graphlode/founder/marketing.md) | `>= 30%` (`2` paid `A\$7.5K` diagnostics signed in March) | `< 15%` or repeated SOC 2 Type II / specific ERP veto $\implies$ pause cold ads and close that single compliance/connector blocker. |
| **Diagnostic Delivery Hours / Account** | [cfo.md](file:///home/ubuntu/graphlode/founder/cfo.md) | `<= 24` hrs (target `< 15` hrs) | `> 30` hrs on Diagnostic `#1` $\implies$ automate repeating parser bottleneck before accepting Cohort `#2`. |

#### Structured Post-Launch Reviews
* **Day 7 Review (`March 9, 2027`):** Which exact hook (flat pricing vs. Copilot bill shock, `0%` illegal writes, or zero-network offline diagnostic) drove the highest executive reply rate? Did any CISO raise a security gap not answered by the CREST + SOC 2 Type I + SBOM pack? Cut underperforming hooks immediately.
* **Day 14 Review (`March 16, 2027`):** Compare real cold conversion against our panel's `0%` pre-certification baseline—did having completed CREST + SOC 2 Type I + Founding Partner `#1` actually unlock cold `A\$7,500` offline diagnostic POs? Check `A\$5,000/mo` vs. `A\$6,000/mo` proposal split feedback.
* **Day 30 Review (`April 1, 2027` — Charter Close):** Tally March paid diagnostics, Month-1 recurring conversion, real diagnostic engineering hours vs. the `24-hr` CFO assumption, and cash burn vs. the `-A\$139K` trough budget. Decide: **(a)** double down on the single highest-converting vertical/workflow and bring on the fractional connector engineer, OR **(b)** keep burn frozen until `>= 2` live paying references are running smoothly.

_The panel is simulated buyers and the numbers are projections from your inputs. Confirm demand with real customers and costs with real quotes before you spend. Not financial, legal or tax advice._
