# Board Briefing Packet: Graphlode v5.0 (Sovereign Executable Company Brain Platform)

* **Date:** December 17, 2026
* **Legal Entity:** Huginn Pty Ltd (registered Australian Pty Ltd) trading as **Graphlode** (`A$47/1yr` ASIC Business Name).
* **Reference Files Available in Workspace:**
  * `/home/ubuntu/graphlode/founder/idea.md`
  * `/home/ubuntu/graphlode/founder/CONTEXT.md`
  * `/home/ubuntu/graphlode/founder/roadmap.md`

---

## 1. The Business Idea

- **What it is:** A sovereign, installable **Executable Company Brain Platform** for regulated mid-market enterprises. Deployed inside the customer's own VPC or on-premise environment (air-gapped or private-VPC container, `<25` hash-pinned permissive runtime packages, zero frontier-lab cloud data egress), Graphlode connects via opt-in sidecars to allowlisted operational systems (ERP handoffs, ticketing, CRM, finance systems, shared operational email/Slack, policy and contract stores). It compiles scattered company know-how into a **Two-Tier Hybrid Graph** (Tier 1: deterministic `PostgreSQL 17` + `Apache AGE` structural graph and closed-AST `SAVEPOINT` policy compiler; Tier 2: `pgvector` evidence store with exact source provenance) plus versioned **Executable Skills (`.md`)**, and validates every AI agent or worker recommendation through a **`<5 ms` PostgreSQL `SAVEPOINT` Business Compiler** (`0%` escaped illegal database writes) with decoupled deterministic audit trails and one-click undo.
- **One-line pitch:** Graphlode installs inside a regulated company's own environment to turn scattered ERP handoffs, tickets, emails, and policies into an executable Company Brain—giving workers and AI agents verified recommendations with `0%` illegal database writes on Day 1, and certified zero-regression private model upgrades every quarter.
- **Who it is for:** Regulated mid-market enterprises (`50–1,000` employees, `A$15M–A$500M` revenue) across **Financial Services / Wealth / Lending**, **Insurance & Claims / MGAs**, **Healthcare & Clinical Operations**, **Logistics & Supply Chain**, and **B2B Commercial Operations** in **Australia/NZ** (`APRA CPS 230`, `Privacy Act`, `DISP`), **GCC — UAE & Saudi Arabia** (`UAE NESA` / `PDPL`, `KSA NCA ECC` / `PDPL`), and **UK/EU** (`FCA`, `DORA`, `NIS2`, `GDPR`). Primary buyers and buying committee: **COOs / VPs of Operations**, **CTOs / Heads of AI & Data**, and **CISOs / Heads of Risk & Compliance**. High-stakes target workflows include refunds & credit approvals, pricing & discount exceptions, claims & policy adjudications, vendor invoice disputes, and compliance escalations. *(Note: The founder deliberately pivoted away from the prior `v4.2` MSP / External-Odoo-only beachhead to pursue the broader regulated enterprise Company Brain market.)*

---

## 2. Two-Loop Product & Commercial Model

1. **Fast Loop — Core Platform (Day 1 Value, Zero GPU Training Required):**
   - Runs on off-the-shelf sovereign open-weight reasoning models (`Qwen3-8B` / `Qwen3-32B` `thinking=ON`) + `<5 ms` PostgreSQL `SAVEPOINT` Business Compiler.
   - Hybrid Brain + Governed Execution Engine: exposes compiled skills, verified cross-system facts, and pre-action `SAVEPOINT` dry-runs via API/MCP for external company agents **and** runs Graphlode's own worker recommendation & draft-action loop (embedded in existing workflows + Operations Control Room with approval queues, 60-second undo, and deterministic `SAVEPOINT`-diff audit cards; private `<think>` reasoning never surfaces to users).
   - Every employee approval, exception, and policy edit updates the Company Graph, `.md` Skills, and `SAVEPOINT` rules—regression-tested against historical cases in milliseconds—while recording clean human-verified traces.
   - Data boundary: v1 uses **Option 1 (Scoped Operational Ingestion)** — allowlisted operational mailboxes, Slack channels, ERP/finance/ticketing tables, and approved SOP/contract folders (never blanket personal executive/HR inboxes), while stamping `access_scope` on every row/skill/trace to support **Option 2 (Per-Department / Per-User ACLs)** in Enterprise tiers.
   - Connectors: open-source ecosystems (Singer taps, MCP servers, webhooks, CDC) run as opt-in sidecars so core stays `<25` dependencies, while Graphlode handles cross-system entity linking, idempotent write-back with undo, and permission/privacy boundaries.
2. **Slow Loop — Quarterly Model Evolution & Certified Upgrade Upsell (Managed Service):**
   - Once a customer accumulates real verified production traces inside their enclave, Graphlode runs a `~90%` automated replay-harness certification plus white-glove engineer sign-off to test controlled fine-tuning and certify major new open-weight model releases (`Qwen3 → Qwen4 / Llama 5 / DeepSeek`) against the customer's exact historical production traces and `SAVEPOINT` rules—promoting a new model **only** when the automated diff scorecard proves strict improvement with zero regressions.

---

## 3. Pricing & Delivery (AUD Baseline Ex-Tax; USD/AED/SAR/GBP/EUR Parity)

- **14-Day Paid Sovereign Process Diagnostic:** **`A$7,500`** (`100%` credited to Month 1) — installed inside customer staging/VPC on 1 high-friction workflow (ERP handoffs + allowlisted email/tickets/documents) to map contradictions and deliver the first verified Executable Skill + `SAVEPOINT` policy compiler + 50-case living eval benchmark.
- **Core Platform Subscription (BYO-VPC Software):** **`A$5,000/month`** (`A$60,000/yr` anchor; enterprise multi-department tiers `A$9,500–A$15,000/month`).
- **Optional Turnkey Sovereign GPU Enclave Add-On:** **`+A$1,500/month`** (dedicated single-tenant OVHcloud Sydney / EU warm-shift `vLLM` GPU enclave).
- **Quarterly Model Evolution & Certified Upgrade Upsell (Managed Service):** **`A$7,500/quarter`** (`A$2,500/month` equivalent).
- **Distribution:** Founder-led cold outbound to regulated mid-market COOs/CTOs/CISOs, public reproducible benchmark releases (`tau-bench` Business Compiler results), compliance/AI-governance briefings, and ERP/systems-integrator partnerships.

---

## 4. Empirical Evidence & Honest Current State (December 17, 2026)

- **Founder & Stage:** Solo technical founder in Australia (`Huginn Pty Ltd`), pre-revenue (`0` paying customers, `0` signed LOIs today), targeting **YC Spring 2027** (early February 2027). Because the warm MSP/Odoo beachhead was dropped, enterprise distribution starts cold.
- **Built & Verified Engineering Substrate (`v0.2.1`):**
  - Single-engine `PostgreSQL 17` + `Apache AGE` + `pgvector` container with `7 / 24` hash-pinned permissive runtime packages (`requirements.lock --require-hashes --no-deps`, narrow `psycopg*` `LGPL-3.0-only` driver carve-out only), `FORCE ROW LEVEL SECURITY`, `RBAC`, DB-backed fail-closed session revocation, dual network profiles (`archive-pov` literal `network_mode: "none"` vs `private-vlan` zero-internet bridge + TLS override), 100%-stdlib jump-box PII scrubber (`graphlode_scrub.py`), `140 / 140` passing tests (`90.19%` branch coverage), `0` HIGH/CRITICAL CVEs, verified DR restore.
- **Independent Benchmark Results (`graphlode-spike` & `graphlode-spike-v2` on `sierra-research/tau-bench`, `3,650` total episodes across `L4` & `H100`):**
  - **PostgreSQL `SAVEPOINT` Business Compiler (PROVEN):** Across `1,940` Phase 2 Savepoint episodes (Retail Dev/Train/Test + unseen Airline Test), escaped illegal database writes were **`0 / 1,940` (`0.00%`)** vs **`25.2%`** of Retail Baseline sessions (`114` illegal writes) and **`21.0%`** of Airline Baseline sessions (`48` illegal writes), at **`3.95–5.74 ms`** median latency.
  - **Zero-Shot Unseen Domain Lift (Airline — 100% unseen, permissive API like real ERPs):** Adding the PostgreSQL `SAVEPOINT` compiler zero-shot lifted stock `Qwen/Qwen3-8B` (`thinking=ON`) from **`19.00% → 29.00%` `pass^1`** (`+10.00 pp`, exact McNemar `p = 0.0414`, task sign-test `12 vs 2`, `p = 0.0129`), doubled `pass^2` (`10.00% → 20.00%`), multiplied passing database mutations **`9×` (`1 → 9`)**, and dropped raw tool errors **`-100%` (`55 → 0`)** — with zero fine-tuning.
  - **Native Reasoning + Decoupled Audit Trail:** `thinking=ON` beat `thinking=OFF` on Retail Dev (`160` eps) by `+6.25 pp` `pass^1`, `3×` `pass^8`, `90.0%` `pass@8`, `0` context crashes, and `0` leaked `<think>` tags across `6,939` turns.
  - **Empirical Falsification of Naive SFT & Single-Wave Offline GRPO:** Cross-model SFT (`63` `Qwen2.5-14B` traces onto `Qwen3-8B`) regressed Retail `pass^1` `18.70% → 15.65%` and halved `pass^2` (`13.04% → 6.96%`). Single-wave 2-epoch offline `GRPO` (`2,434` segments from `84` Retail tasks) regressed Retail `pass^1` (`26.96% → 22.17%`, `-4.78 pp`) and collapsed `pass@2` (`42.61% → 30.43%`, `-12.17 pp`, `p = 0.0094`) due to a `50×` Epoch-2 KL spike (`0.0026 → 0.1327`) — even though it did not hurt unseen Airline (`29% → 33%`, `+14 pp` vs Base `p = 0.0026`). This directly motivates the **Quarterly Model Evolution & Certified Upgrade** replay-gate service.
- **Unproven / Unbuilt Gaps Today:**
  1. **Front-Door Ingestion Engine (Phase 1B):** Extracting messy, unwritten rules from real multi-source ERP handoffs + emails/Slack/documents into the Two-Tier Hybrid Graph has NOT yet been benchmarked on real messy enterprise data.
  2. **Clean-Slate Graphlode v2 Core Schema:** The existing `v0.2.1` core schema still carries legacy MSP billing columns (`agreement_id`, `engineer_id`, `debit_hours`) and has NOT yet been generalized to domain-agnostic Company Brain tables (`workspaces`, `access_scopes`, `entities`, `process_records`, `handoff_events`, `skills`, `policy_predicates`, `resource_ledger`).
  3. **No External Security Certifications Yet:** SOC 2 Type I/II and independent CREST pen-test are planned, not yet completed.
  4. **No Confirmed Market Size, Competitor Audit, Consumer Panel, or Unit Economics Yet for v5.0:** To be tested by `/founder-competitors`, `/founder-consumer`, `/founder-pricing`, and `/founder-cfo`.
