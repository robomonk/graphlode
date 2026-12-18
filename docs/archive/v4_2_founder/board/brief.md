# Board Briefing Packet: Graphlode v4.2 (Full Empirical Re-Evaluation)

* **Legal Entity:** Huginn Pty Ltd (registered Australian Pty Ltd) trading as **Graphlode** (`A$47/1yr` ASIC Business Name).
* **Canonical Workspace Files Available to Board Members (Read Directly as Needed):**
  * Idea & Sprint Plan (v4.2): `/home/ubuntu/graphlode/founder/idea.md`
  * Deep Technical & Commercial Context (v4.2): `/home/ubuntu/graphlode/founder/CONTEXT.md`
  * Live Public Competitor & Regional Market-Split Audit: `/home/ubuntu/graphlode/founder/competitors.md` & `/home/ubuntu/graphlode/founder/competitors.csv`
  * Prior 20-Buyer v4.1 Diagnostic Baseline (`5 buy · 15 pass`, `25%`): `/home/ubuntu/graphlode/founder/results_quick20_v4_1.md`
  * Full 100-Buyer v4.2 Consumer Panel (`98 buy · 2 pass`, `98%`): `/home/ubuntu/graphlode/founder/panel/results.md` (and `/home/ubuntu/graphlode/founder/pitch.md`, `/home/ubuntu/graphlode/founder/customer.json`)
  * 100-Buyer Van Westendorp & Tier Revenue Optimization: `/home/ubuntu/graphlode/founder/pricing.md` & `/home/ubuntu/graphlode/founder/pricing-curve.md`
  * Final Risk-Reversed Offer Stack: `/home/ubuntu/graphlode/founder/offer.md`
  * Bottom-Up Unit Economics & Input Sources: `/home/ubuntu/graphlode/founder/cfo.md`, `/home/ubuntu/graphlode/founder/numbers.json`, & `/home/ubuntu/graphlode/founder/cfo-sources.md`

---

## 1. What Graphlode Is & Who It Serves (v4.2)

* **One-Line Description:** Graphlode runs inside an air-gapped in-country VPC (`network: none` default)—or an optional dedicated single-tenant OVHcloud Warm-GPU Enclave (`+A$1,500/mo`)—behind an IT Managed Service Provider's (MSP / MSSP) existing frontline External Odoo system (expanding to Native HaloPSA in Phase 1B) to prevent P1/P2 SLA breaches, deliver `<150ms` verified runbooks inside internal ticket chatter, and intercept un-gated out-of-scope L2/L3 engineering labor before it erodes flat-fee All-You-Can-Eat (AYCE) contract margins.
* **Target Buyer & Phase-1A Focus:**
  * Regulated mid-market MSPs, MSSPs, and technical service practices (`A$5M–A$150M` revenue, `20–300` staff, `30–300+` managed corporate client tenants, `70%–85%` recurring revenue in flat-fee AYCE agreements).
  * **Phase-1A Live Day-1 Eligible Universe (Sprints 1–2 Single-Adapter Focus):** 100% focused on **External-Odoo MSPs/MSSPs** across **Australia/NZ** (`APRA CPS 230` / proposed `CRS 230.0`, `DISP`, ASD Essential Eight), **GCC — UAE & Saudi Arabia** (`UAE NESA` / `ADHICS`, `KSA NCA ECC` & `PDPL`), and **UK/EU** (`NIS2`, `DORA`, `UK FCA` / `CSR Bill`), starting with warm board-level access to **1 Australian External-Odoo MSP/MSSP** and **1 Middle East External-Odoo MSP/MSSP** (`0` paying customers and `0` signed LOIs today; `adapter_halopsa`, Odoo v15–v20 matrix sprawl, and Act-II schemas are strictly frozen during the 6-week `630-hr` build/PoV sprint).
  * **Phase-1B Sequenced Scale Rail (H2 / Q2 2027):** Native **HaloPSA** REST/MCP + internal-note connector unlocks mainstream pure-play MSPs in the UK (`39.4%` HaloPSA share) and ANZ over the identical PSA-agnostic Pydantic event bus.

---

## 2. Architecture & Operator Workflow (v4.2)

1. **Hexagonal "Two-Odoos" Wall & Single-`PostgreSQL 17` World Model:**
   * Customer's External Odoo (or Phase-1B HaloPSA) is treated strictly as an untrusted sensory/motor edge (zero shared PostgreSQL database, zero customer-side Odoo addons, zero `ir.ui.view` XML edits). Frontline systems retain 100% authority over sub-minute SLA clocks and statutory tax invoicing.
   * Inside Graphlode's air-gapped `PostgreSQL 17` container sit: (a) UI-blocked **Headless Odoo 19 Community (`graphlode.physics`, `LGPLv3` via `/json/2`)** for multi-company/contract domain nouns (`$0` ERP seat cost), (b) **6 native `Apache 2.0` C-constraint tables (`graphlode.ledger` + `domain_entities`)** under `FORCE ROW LEVEL SECURITY` with hash-chained double-entry conservation triggers executing `<1ms` single-connection `psycopg3` `SAVEPOINT` rollbacks (`30–50ms` per 50-ticket `Harness²` historical conflict probe), and (c) tenant-partitioned **`Apache AGE v1.7` bi-temporal graphs + `pgvector`** linking PDF MSAs, SOW onboarding waivers, and fenced CRM/ticket `mail.message` chatter across four timestamps ($t_{\text{valid\_from}}, t_{\text{valid\_to}}, t_{\text{tx\_recorded}}, t_{\text{tx\_superseded}}$).
   * **Search-Augmented Meta-Cognitive Trace Distillation (`DFSDT`):** Distills verified `SAVEPOINT` failure-recovery trajectories (`<SYNTAX>`, `<ERROR_ANALYSIS>`, `<VERIFY>`, `<BACKTRACK>`) into local 8B–14B/32B open-weight QLoRA models (`Stage A` central OVH R&D synthetic chaos foundry requires zero outbound client telemetry; `Stage B` optional in-perimeter practice specialization at `150+` tenants).
2. **100% Chatter-Native Zero-Extension Operator UX (Browser Extension Killed):**
   * Both Shadow PoVs and live floor operations run **100% inside native External-Odoo RPC internal chatter notes (`mail.message`, `subtype_xmlid='mail.mt_note'`, hard-coded non-public)**—delivering `<150ms` deterministic P1/P2 runbook & SLA cards (zero billing friction on P1/P2 incidents) and clause-cited P3/P4 scope notes with signed local-VPC action links (`[Approve Variation Draft]`, `[Log Contractual QBR Credit]`, `[Teach Permanent Rule]`, `[60-Second Undo]`). Zero custom Odoo XML views and zero browser extensions on technician endpoints.
   * Standalone local-VPC FastAPI Workbench is used solely for Executive Scorecards, `<90-minute` Week-1 SDM Ruleset Sign-Off on the **Top 10–15 highest-burn contracts**, signed action confirmations, and 1-click QBR Goodwill / regulatory evidence exports.
3. **Pre-SOC-2 CISO Assurance Gate & Two-Path PoV Protocol:**
   * Backed by an **Independent Third-Party CREST Penetration-Test Report** (`A$18,500` budgeted in `startup`), signed **`<25`-dependency permissive SBOM**, SOC 2 Type I/II audit in active observation (`A$16,000` deposit + `A$3,400/mo` ongoing SOC 2 & `A$10M` Cyber/Tech PI insurance), and either an **in-country self-hosted PoV container** (including a **Zero-GPU Disconnected Staging-Box mode** on exported contracts/chatter) or **`commercial_partner_id`-consistent `graphlode_scrub.py`** deterministic alias pseudonymization.

---

## 3. Commercial Offer, Empirical Validation & CFO Unit Economics (v4.2)

1. **Competitor & Market-Split Verification (`competitors.md`):**
   * Verified bottom-up market split: **GCC (`2,800+` MSP/IT firms)** is an External-Odoo stronghold (`18+` KSA Gold Partners up to `2,300`-seat deployments; `6` Gold + `15+` Silver UAE IT partners; Halo Cloud has **zero** Middle East AWS region), whereas **UK (`12,867` Companies House MSPs; `977–2,381` CSR-Bill mid-market MSPs per UK DSIT)** and **ANZ (`6,000–8,530` MSP/MSSP firms)** skew heavily to **HaloPSA (`39.4%` #1 UK share)** for pure-play MSPs alongside a niche of hybrid Odoo MSPs (`1` Gold + `~10` Silver AU partners, Stratum ERP, and the 2 warm AU/ME Odoo doors).
   * Live subprocessor audit confirmed all named rivals (**Thread** US-only Bedrock/Azure, **Rewst** AWS Bedrock SaaS, **Pia** Azure cloud + LLM APIs, **HaloPSA** default OpenAI / non-agentic Bedrock, **Odoo IAP** global OpenAI/Gemini, **Gradient** & **CloudOlive** license-count SaaS) fail `network: none` air-gapped sovereignty and none unifies live SLA runbooks with bi-temporal AYCE contract-vs-chatter margin conservation.
2. **Pricing & Offer Stack (`pricing.md`, `offer.md`):**
   * **Core BYO Air-Gapped VPC Software Tiers** (month-to-month first 90 days; **Multi-Jurisdiction Node Rights** included so separate UAE+KSA or AU+NZ VPCs run under one aggregate tenant tier):
     * **Tier 1 (`<=40` client tenants):** `A$2,500/mo` (`A$30,000/yr`)
     * **Tier 2 Anchor (`41–150` client tenants):** `A$5,000/mo` (`A$60,000/yr` — peak of the 100-buyer unstrained expected-revenue curve at `99%` unstrained acceptance inside the `A$2,008.50–A$7,510.79/mo` Van Westendorp window)
     * **Tier 3 (`150+` client tenants):** `A$9,500–A$15,000/mo` (`A$114,000–A$180,000/yr`)
   * **Optional Managed Infrastructure Add-On:** **`+A$1,500/mo`** Turnkey Dedicated Single-Tenant OVHcloud (Sydney / EU) Warm-GPU Enclave (`A$6,500/mo` Tier 2 hosted, `A$600/mo` direct OVH `L4`+VPS COGS = `60%` add-on gross margin).
   * **Dual-Stage Hard-Recovery Guarantee (Capped at `2–3` PoV cohorts/month):**
     * *7-Day PoV (`A$5,000` fee-at-risk, waived for Partners `#1–#3` through Mar 31, 2027, `100%` credited to Month 1):* `$0` owed on CISO veto; payable only if SDM confirms **`>=3x` annualized software fee** (`>=A$180,000/yr` at Tier 2) in hard OOS variations, avoided SLA penalty credits, and direct SDM audit hours saved at **`<5%` SDM false-positive rate**.
     * *90-Day `3x` Hard-Recovery Production Guarantee:* Excludes soft MTTR estimates and paper QBR credits (QBR Goodwill Packs included free as a bonus); counts strictly approved variations, verified OOS L2/L3 hours intercepted prior to write-off (at loaded payroll cost or signed renewal uplift), and verified SDM pre-bill/QBR audit labor saved. Remedy capped at **60-day free extension OR 100% pilot-fee refund/exit**.
3. **Consumer Panel Trajectory (`results_quick20_v4_1.md` $\rightarrow$ `panel/results.md`):**
   * Same-seed (`767365`) 20-buyer v4.1 run scored **`5 buy · 15 pass (25%)`** (driven by `0/6` HaloPSA Q2-2027 waitlist rejections, `8` CISO/SOC-2 `trust` passes, and `17%` GCC buy rate under `A$8,000/mo` GPU-bundled pricing).
   * Full 100-buyer v4.2 panel (`seed 767365`) scored **`98 buy · 2 pass (98%)`** (`20/20 = 100%` on identical cards `P001–P020`; ANZ `30/30`, UK/EU `20/20`, CISOs `20/20`, GCC `28/30`), with the final 2 passes (`P029` pre-GPU offline PoV test; `P048` dual UAE+KSA VPC node licensing) addressed by Bonuses 2 and 3 in `offer.md` *(noting LLM panel agreeableness makes `98%` an upper-bound objection check, not real-world conversion proof)*.
4. **Bottom-Up CFO Numbers (`numbers.json`, `cfo.md`, `cfo-sources.md`):**
   * **Blended ARPU:** `A$5,700.00/mo` (`35%` hosted OVH enclave attach).
   * **Stressed Variable Cost:** `A$1,342.00/mo` (`A$221.70` weighted infra, `A$28.30` burst `L40S`, `A$630.75` stressed `18-hr × 1.35` dirty-MSA/`x_studio_*` onboarding + `3 hr/mo` support @ `A$145/hr`, `A$85.00` stressed `15%` guarantee reserve, `A$376.25` partner co-sell share & fees) $\implies$ **Contribution = `A$4,358.00/mo` (`76.5%`; `91.2%` pure software+infra gross margin)**.
   * **Fixed Overhead & Startup:** `A$27,000/mo` fixed (`A$14,500` founder draw + fractional implementation engineer, `A$6,500` cold outbound GTM, `A$3,400` SOC 2 + CREST + `A$10M` Cyber/PI insurance, `A$1,600` R&D Foundry, `A$1,000` admin) + `A$46,000` startup (`A$18.5K` CREST pen-test, `A$16K` SOC 2 deposit, `A$5.2K` legal, `A$3.5K` ABM data, `A$2.8K` Sprint GPUs).
   * **Break-Even, Payback & Cold CAC:** Break-even at **`7` active MSPs** (Month 7 on `[2,2,3,4,5,6,7,8,10,11,13,14]` Year-1 ramp); **`43%` net operating margin** at `14` MSPs (`A$79.8K` MRR / `A$957.6K` exit ARR); **`A$46,430` Year-1 operating profit** on `A$484,500` revenue; **full startup payback in Month 12 (`+A$430`)**; **`A$112,124` peak cash needed** (Month 6 trough); **`A$11,930` fully-loaded Cold Customer `#3–#14` CAC** (`2.7-month` contribution payback).
