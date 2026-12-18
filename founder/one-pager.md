# Graphlode — One-Page Business Brief (`v5.0`)

* **Legal Entity:** Huginn Pty Ltd (Australia) trading as **Graphlode** | **Date:** December 17, 2026 | **Computed Plan Verdict:** **`Not yet`** *(unit economics pass; cold simulated buyer demand fails at `0%` pending pre-spend trust gate)*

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
* **Proven Today:** `v0.2.1` hardened sovereign substrate (`7/24` hash-pinned SBOM, `140/140` tests, `90.19%` branch cov, `0` CVEs) + `3,650` `tau-bench` episodes proving **`0 / 1,940` (`0.00%`) escaped illegal DB writes** at `3.95–5.74 ms` p50 (vs. `21%–25%` baseline) and **`+10.0 pp` `pass^1` (`p = 0.0414`) / `2×` `pass^2` / `9×` passing writes** zero-shot on unseen Airline, while proving why replay certification is required (SFT & single-wave GRPO regressed Retail).
* **Competitor Gap ([competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md)):** Horizontal AI workspaces (`Glean`, `Dust`, `Credal.ai`, `Cohere North 2`, `Palantir AIP`, `Copilot Studio`) are crowded, but **none** combines `<5 ms` deterministic SQL pre-write verification + flat `A\$5,000/mo` pricing + replay-gated model upgrades.
* **Unproven Gaps Blocking Verdict:** **(1)** Phase 1B messy multi-source rule extraction not yet benchmarked; **(2)** v2 domain-agnostic schema not yet built; **(3)** `0` paying customers, `0` completed CREST/SOC 2 reports (causing `0/20` cold panel pass and `0 FUND · 1 FUND IF · 2 PASS` Board vote).

## 5. Use of Funds & Current Ask
* **Immediate Pre-Spend Gate (`< A\$500`, Dec 18 – Jan 8, 2027):** Zero external capital required first. Execute CPU Phase 1B proof + `25` direct executive calls to sign **`>= 2` Founding Design Partners** (`A\$0` upfront offline diagnostic) and `>= 3` conditional cold diagnostic commitments.
* **Post-Gate Seed / Working-Capital Ask (`A\$150,000–A\$200,000` AUD / YC Spring 2027 Target):** Funds the `A\$48,500` startup gate (`A\$18.5K` CREST pen-test, `A\$16K` SOC 2 Type I report, legal/IP, ABM) plus `A\$90,515` working-capital runway through Month-7 break-even (`A\$139,015` peak trough + buffer) once Founding Design Partners #1–#2 validate real-world extraction and conversion.

*Note: Panel data represents simulated buyers and financial figures are projections from explicit inputs; confirm demand with real customers and costs with written vendor quotes before spending. Not financial, legal, or tax advice.*
