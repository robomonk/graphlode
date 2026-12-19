# Graphlode — One-Page Business Brief (`v5.0`)

* **Legal Entity:** Huginn Pty Ltd (Australia) trading as **Graphlode** | **Date:** December 19, 2026 | **Computed Plan Verdict:** **`Not yet`** *(unit economics & technical `v2.1.0` + Boutique ERP proof pass; cold simulated buyer demand fails at `0%` pending Founding Design Partners + CREST/SOC 2)*

---

## 1. The Problem
Regulated mid-market enterprises (`50–1,000` staff across ANZ, GCC, and UK/EU) want AI to stop manual rework on messy operational exceptions (refunds, pricing overrides, claims, invoice disputes), but hit three walls: **(1)** US frontier AI APIs violate `APRA CPS 230`, `DISP`, `UAE NESA`, `KSA NCA ECC`, `FCA`, and `DORA` residency rules; **(2)** probabilistic LLM agents commit illegal ERP/finance writes (`21%–25%` of baseline sessions in our `tau-bench` trials) and silently break when base models or fine-tunes change; and **(3)** per-seat AI suites (`Glean`, `Dust`, `M365 Copilot`) and uncapped PAYG credit meters (`US\$47K–A\$100K+` agent loop bills) destroy mid-market budgets.

## 2. The Customer & The Offer
* **Target Buyer:** COOs, CTOs, and CISOs at regulated mid-market enterprises (`50–1,000` staff, `A\$15M–A\$500M` revenue — narrowing first to **one** ANZ regulated vertical/workflow beachhead per Board & Panel findings before multi-region scale).
* **Product (Two-Loop Sovereign Architecture):** Installed inside the customer's own VPC/on-prem (`<25` hash-pinned permissive core packages, audited first-party read/draft connectors, zero US cloud egress).
  * **Fast Loop (Day-1 Core Platform — `A\$5,000/month` flat BYO-VPC; `+A\$1,500/mo` optional OVHcloud Sydney/EU GPU enclave):** Compiles ERP handoffs, tickets, emails, and policies into a Two-Tier Hybrid Graph (`PostgreSQL 17` + `Apache AGE` + `pgvector`), Executable Skills (`.md`), and a **`<5 ms` PostgreSQL `SAVEPOINT` Policy Compiler** with draft-first writes / 60-second pre-dispatch outbox hold, decoupled deterministic audit cards, and included quarterly open-weight base-model upgrade replay certification (`Qwen3 → Qwen4`).
  * **Entry Wedge (`A\$7,500` 14-Day Offline Sovereign Process Diagnostic, `100%` credited to Month 1):** Runs strictly offline (`network_mode: "none"`) on locally anonymized exports (`graphlode_scrub.py`), backed by a `$0` CISO-veto clause and 100% money-back guarantee.
  * **Slow Loop Upsell (`A\$7,500/quarter`, post-90 days / `1,000+` live traces):** Strictly outcome-gated managed model optimization (`A\$0` billed in any quarter without a zero-regression scorecard win).

## 3. Key Numbers Table (AUD Ex-Tax — Exact Match to [business-plan.md](file:///home/ubuntu/graphlode/founder/business-plan.md))

| Key Metric | Value | Status / Note |
| :--- | ---: | :--- |
| **Blended Monthly ARPU** | **A\$6,525.00** / active enterprise-month | `A\$5,000/mo` Core anchor (`100%` unstrained; `PME A\$9,982.50`) + tier/GPU/Slow-Loop mix |
| **Contribution Margin** | **A\$4,748.50** (**73%**) | After stressed `24-hr` diagnostic onboarding, GPU COGS, replay labor, `15%` reserve & partner share |
| **Fixed Monthly Overhead** | **A\$23,000** / month | Lean solo draw + H2 fractional eng + cold GTM + SOC 2/CREST/PI + R&D Foundry |
| **Operating Break-Even** | **5 active enterprises** | Reached in Month 7 on `[0,0,1,2,3,4,6,7,9,10,12,14]` Year-1 ramp (capacity `25`) |
| **Profit Margin at Plan (`14` accts)** | **48%** | `A\$91,350/mo` exit MRR (`A\$1.10M` exit ARR) |
| **Year-1 Operating Profit** | **A\$46,898** | On `A\$443,700` Year-1 revenue (`-A\$1,602` after startup spend; payback Month 13) |
| **Startup Spend / Peak Cash Needed** | **A\$48,500** / **A\$139,015** | Peak trough in Month 6 (`CREST A\$18.5K` + `SOC 2 A\$16K` + legal/ABM/Phase 1B) |
| **Simulated Cold Buyer Panel** | **0 buy · 20 pass (`0%`)** | **FAILS `25%` bar** — `20/20` passed on cold pre-revenue/uncertified "Customer Zero" trust wall |

## 4. Evidence & Honest Gaps
* **Proven Today (`v2.1.0` Shipped):**
  * **Production `v2.1.0` Sovereign Company Brain Core:** `7/24` hash-pinned SBOM, `15` migrations + `7` repeatable SQL modules (additive pure-relational `graphlode_brain` Two-Tier Hybrid Graph + closed-AST `<5 ms` `SAVEPOINT` compiler), Screen D Customer Validation Workbench + Printable Diagnostic Reports, Multi-Level SOP Trace Tags into `TrajectorySink`, offline Slow-Loop `AM-Distill`/`DFSDT`/`GRPO` + `certify.py` pipeline, `>=90%` branch coverage, `0` CVEs.
  * **Phase 1B Messy-Enterprise Extraction (`CRMArena-Pro`, `660` blind tasks on CPU, zero peeking):** Auto-mined `24` rules + `3` process maps from `5,287` nodes / `4,977` unstructured docs in `11.1s`, surfacing `PROSE_VS_DATA_CONFLICT` (`30.42%` vs `77.13%`), `HIGH_HISTORICAL_DRIFT`, and `FIELD_CONTRADICTION` (`384` records) — scoring **`100.0%`** confidential blocking, **`98.0%`** quote approval (`3.96 ms` p50), **`97.5%`** PII blocking, **`94.0%`** case routing, and **`90.0%`** lead routing.
  * **Zero-Illegal-Write Agent Proof (`3,650` `tau-bench` episodes):** **`0 / 1,940` (`0.00%`) escaped illegal DB writes** at `3.95–5.74 ms` p50 (vs. `21%–25%` baseline) and **`+10.0 pp` `pass^1` (`p = 0.0414`) / `2×` `pass^2` / `9×` passing writes** zero-shot on unseen Airline, while proving why replay certification is mandatory (SFT & single-wave GRPO regressed Retail).
  * **Boutique Full-ERP (`BPI 2019/2020` SAP P2P) & Live Model Bake-Off ([EXPERIMENTS_AND_MODEL_BAKEOFF_LEDGER.md](file:///home/ubuntu/graphlode/docs/EXPERIMENTS_AND_MODEL_BAKEOFF_LEDGER.md)):** **`0 / 14,400`** offline escaped illegal ERP approvals (`0.005 ms` p50), **`84.33%` live `Qwen3-8B` + Brain vs. `57.67%` `Qwen3-32B-FP8` generic (`+26.66 pp`, `-82%` breaches)** across `300` future SAP/ERP cases, and Track A `arm4`/`arm5` matching & edging past `32B-FP8` at `1/4` size (`27.02%` `pass^1` / `17.29%` `pass^2`, `0 / 1,584` `arm4` mandate breaches, weights-only `arm5b` `+3.89 pp` `p = 0.024`) — with Arm 6 `Harness²` context evolution and the 2025–2026 Teacher/Student bake-off (`Qwen3.5-27B`/`35B-A3B`/`GLM-4.7-Flash`/`Gemma 4 31B` + frontier teachers) ready next on `lode-gpu-h100`.
* **Competitor Gap ([competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md)):** Horizontal AI workspaces (`Glean`, `Dust`, `Credal.ai`, `Cohere North 2`, `Palantir AIP`, `Copilot Studio`) are crowded, but **none** combines `<5 ms` deterministic SQL pre-write verification + flat `A\$5,000/mo` pricing + replay-gated model upgrades.
* **Honest Remaining Commercial Gaps Blocking Verdict:** Both technical gaps from the Dec 17 Board review (Phase 1B messy-data extraction + generalized `v2` Company Brain schema/Workbench) are **now shipped and verified in `v2.1.0`**. What remains unproven is strictly **commercial & external assurance**: **`0` paying customers**, **`0` signed LOIs**, and **`0` completed CREST/SOC 2 reports** (the structural trust wall behind the `0/20` cold panel pass).

## 5. Use of Funds & Current Ask
* **Immediate Pre-Spend Gate (`< A\$500`, Dec 18 – Jan 8, 2027):** Zero external capital required first. With `v2.1.0` and CPU Phase 1B proof complete, execute `25` direct executive calls to sign **`>= 2` Founding Design Partners** (`A\$0` upfront offline diagnostic) and `>= 3` conditional cold diagnostic commitments.
* **Post-Gate Seed / Working-Capital Ask (`A\$150,000–A\$200,000` AUD / YC Spring 2027 Target):** Funds the `A\$48,500` startup gate (`A\$18.5K` CREST pen-test, `A\$16K` SOC 2 Type I report, legal/IP, ABM) plus `A\$90,515` working-capital runway through Month-7 break-even (`A\$139,015` peak trough + buffer) once Founding Design Partners #1–#2 validate real-world extraction and conversion.

*Note: Panel data represents simulated buyers and financial figures are projections from explicit inputs; confirm demand with real customers and costs with written vendor quotes before spending. Not financial, legal, or tax advice.*
