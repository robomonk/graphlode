# Pricing Strategy & Empirical Revenue Optimization: Graphlode v4.2

* **Inputs Verified:** 100-buyer v4.2 Van Westendorp curve ([pricing-curve.md](file:///home/ubuntu/graphlode/founder/pricing-curve.md) from [answers](file:///home/ubuntu/graphlode/founder/panel/answers), `n = 100`, `0` dropped), archived 20-buyer v4.1 baseline ([results_quick20_v4_1.md](file:///home/ubuntu/graphlode/founder/results_quick20_v4_1.md), [answers_quick20_v4_1](file:///home/ubuntu/graphlode/founder/answers_quick20_v4_1)), public competitor benchmarks ([competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md)), and bottom-up CFO unit economics ([numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json), [cfo.md](file:///home/ubuntu/graphlode/founder/cfo.md)).
* **Currency & Tax Basis:** All figures are quoted in **AUD per month before tax** (10% AU GST, 5% UAE VAT, 15% KSA VAT, or 20% UK VAT added where applicable; parity price books offered in USD, AED, SAR, GBP, and EUR).

---

## 1. The Recommended Price, and Why

### Core Anchor Price: **A\$5,000/month** (`A\$60,000/yr`) — Tier 2 Software-Only BYO Air-Gapped VPC (`41–150` Client Tenants)
*(With an optional, transparent **`+A\$1,500/month`** Turnkey Dedicated Single-Tenant OVHcloud [Sydney / EU] Warm-GPU Enclave Add-On = **`A\$6,500/month`** all-in hosted.)*

#### A. Where It Sits on Both Empirical Van Westendorp Curves (`n = 20` v4.1 vs. `n = 100` v4.2)

| Van Westendorp Threshold | v4.1 20-Buyer Run (All `n=20`, `A\$8K` Anchor) | v4.1 External-Odoo + CISO Subset (`n=14`) | **v4.2 100-Buyer Run (`n=100`, `A\$5K` BYO-VPC Anchor)** | Strategic Interpretation |
| :--- | ---: | ---: | ---: | :--- |
| **PMC** (Point of Marginal Cheapness) | A\$3,011.25/mo | A\$2,531.25/mo | **A\$2,008.50/mo** | Tier 1 (`A\$2,500/mo`) sits safely above `PMC` (`100%` quality credibility). |
| **OPP** (Optimal Price Point) | A\$3,027.50/mo | A\$2,531.25/mo | **A\$2,008.50/mo** | Equal resistance floor; pricing at `OPP` leaves massive B2B surplus on the table. |
| **IPP** (Indifference Price Point) | A\$5,508.33/mo | A\$5,031.25/mo | **A\$3,503.00/mo** | Exact median "bargain" threshold (`cheap = A\$3,500/mo` in v4.2; `A\$5,000/mo` in v4.1 Odoo subset). |
| **Median `getting expensive`** | A\$8,000.00/mo | A\$8,500.00/mo | **A\$6,500.00/mo** | Exact ceiling for **unstrained** purchasing (`A\$5,000` BYO-VPC + `A\$1,500` hosted = `A\$6,500/mo`). |
| **PME** (Point of Marginal Expensiveness) | A\$8,507.81/mo | A\$8,495.54/mo | **A\$7,510.79/mo** | Hard ceiling: v4.1's `A\$8,000/mo` breached v4.2's `PME`, explaining GCC & BYO-VPC resistance. |

#### B. 100-Buyer Revenue-Optimization Curve (Why `A\$5,000/mo` Beats Both `A\$3,500/mo` and `A\$8,000/mo`)

Evaluating every candidate monthly software price across all 100 buyers' individual `(price_too_cheap, price_expensive, price_too_expensive)` windows proves **`A\$5,000/mo` maximizes Unstrained Expected Monthly Revenue**:

| Candidate Monthly Software Price | Share in Acceptable Window (`too_cheap < P < too_expensive`) | **Share Unstrained (`too_cheap < P <= expensive`)** | **Unstrained Expected Revenue / Buyer (`P × Unstrained %`)** | Broad Window Expected Revenue (`P × Window %`) |
| ---: | ---: | ---: | ---: | ---: |
| A\$2,500/mo *(Tier 1)* | 100% | 100% | A\$2,500 | A\$2,500 |
| A\$3,500/mo *(IPP)* | 100% | 100% | A\$3,500 | A\$3,500 |
| A\$4,500/mo | 100% | 99% | A\$4,455 | A\$4,500 |
| **A\$5,000/mo *(Tier 2 Core Anchor)*** | **99%** | **99%** | **A\$4,950 (Peak)** | **A\$4,950** |
| A\$6,000/mo | 99% | 76% | A\$4,560 | A\$5,940 |
| **A\$6,500/mo *(Tier 2 + OVH Enclave)*** | **99%** | **71%** | **A\$4,615** | **A\$6,435** |
| A\$7,500/mo *(PME Cliff)* | 85% | 24% | A\$1,800 | A\$6,375 |
| A\$8,000/mo *(Old v4.1 Price)* | 73% | **0%** | **A\$0** | A\$5,840 |

* **Segment Uniformity:** Across all four Phase-1A segments—ANZ External-Odoo (`n=30`, `100%` buy), GCC External-Odoo (`n=30`, `93%` buy), UK/EU External-Odoo (`n=20`, `100%` buy), and MSP/MSSP CISOs (`n=20`, `100%` buy)—median price thresholds converged identically at `too_cheap = A\$1,500`, `bargain = A\$3,500`, `getting expensive = A\$6,500`, and `too_expensive = A\$9,000`.
* **Against Competitors ([competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md)):** At `A\$5,000/mo` (`~US\$3,250/mo`), Graphlode sits right alongside published **Thread AI Pro + Chat (`US\$2,925–US\$3,900/mo` = `A\$4,500–A\$6,000/mo`)** and negotiated mid-market **Pia (`~US\$3,000/mo` = `A\$4,600/mo`)**, undercuts **Rewst/Pia all-in TCO (`A\$6,550–A\$13,100/mo` with a `0.5–1.0 FTE` internal workflow builder)**, sits **`45%–57%` below a loaded `A\$110K–A\$140K/yr` L2 engineer**, and eliminates the US-cloud subprocessor disqualifier and GCC BYO-VPC double-charge.
* **Against CFO Unit Economics ([cfo.md](file:///home/ubuntu/graphlode/founder/cfo.md)):** Running `unit_economics.py` on [numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json) confirms:
  * At **`A\$5,700/mo` blended ARPU** (`20%` Tier 1 `A\$2,500`, `65%` Tier 2 `A\$5,000`, `15%` Tier 3 `A\$9,500`, plus `35%` attach of `+A\$1,500/mo` OVH warm-GPU enclave), fully-loaded contribution after stressed 18-hr dirty-MSA onboarding, 15% guarantee reserve, OVH GPU COGS, and partner commissions is **`A\$4,358/mo` (`76.5%` contribution margin; `91.2%` software+infra gross margin)**, breaking even at **`7` active MSPs** (`43%` net operating profit margin at `14` MSPs).
  * Even in a stressed what-if where **100% of buyers pay `A\$5,000/mo` (`--price 5000`)** or **`A\$4,500/mo` (`--price 4500`)** with full blended COGS left unchanged, contribution remains **`73.2%` (`A\$3,658/mo`, break-even `8` MSPs)** and **`70.2%` (`A\$3,158/mo`, break-even `9` MSPs)** respectively—never dropping near variable cost.

---

## 2. The Price Ladder (Good / Better / Best + Infrastructure Add-On)

| Rung | Monthly Software Price (BYO Air-Gapped VPC) | Optional Turnkey OVHcloud (Sydney / EU) Warm-GPU Enclave | Target MSP Cohort | Included Outcomes & Reason to Step Up |
| :--- | :--- | :--- | :--- | :--- |
| **Good — Tier 1: Sovereign Growth** | **A\$2,500/mo** (`A\$30,000/yr`) | `+A\$1,500/mo` (`A\$4,000/mo` hosted) | **Up to `40` managed client tenants** (`15–30` staff boutique regulated MSP/MSSP) | `<150ms` deterministic P1/P2 runbook & SLA notes inside `mail.message` chatter, P3/P4 out-of-scope variation & payroll interception, `<90-min` Top-10–15 contract sign-off, Continuous Self-Healing Runbook & Scope Protection, and QBR Renewal Goodwill Packs. |
| **Better (Anchor) — Tier 2: Sovereign Compliance & Margin** | **A\$5,000/mo** (`A\$60,000/yr`) | `+A\$1,500/mo` (`A\$6,500/mo` hosted) | **`41–150` managed client tenants** (`25–90` staff regulated mid-market MSP/MSSP) | **Step-up driver:** Unlocks `41–150` tenants + automated **APRA `CRS 230.0` / `DISP` / Essential Eight (ANZ)**, **`NCA ECC` / `NESA` (GCC)**, and **`NIS2` / `DORA` (UK/EU)** Client Audit Evidence Packs + **Multi-Jurisdiction Sovereign Node Rights** (deploy separate in-country UAE + KSA or AU + NZ air-gapped containers under one aggregate tenant tier at `\$0` extra license fee). |
| **Best — Tier 3: Enterprise MSSP & Practice Channel** | **A\$9,500–A\$15,000/mo** (`A\$114K–A\$180K/yr`) | `+A\$1,500–A\$2,500/mo` | **`150+` managed client tenants** (`90–300+` staff multi-brand / M&A MSSP) | **Step-up driver:** High-volume `150–300+` tenant scale, multi-instance / Phase-1B multi-PSA connectors, Stage-B in-perimeter custom local model specialization, and **20%–30% Act-II Practice Co-Sell License** for downstream accounting, legal & insurance tenants. |

* **Month-to-Month First 90 Days, Honest Annual Prepay Option Thereafter:** All tiers run **month-to-month during the first 90 days** (zero lock-in). Customers electing annual upfront billing *after* Day 90 receive a standard **1-month prepay credit (`8.3%` effective reduction, e.g., `A\$55,000/yr` upfront on Tier 2)** in exchange for upfront working capital—no fake "was `A\$8,000`" strikethrough anchoring.

---

## 3. The Opening Launch Offer (True Engineering Scarcity, Hard End Date)

* **The Charter Cohort Offer (Valid Through March 31, 2027, Strictly Capped at `2–3` PoV Onboarding Cohorts/Month):**
  1. **CISO-Contingent 7-Day In-Country Historical PoV (`A\$5,000` Fee-at-Risk; Waived for Founding Design Partners `#1–#3`):**
     * **`\$0` owed** if the MSP's CISO vetoes deployment after reviewing the independent CREST penetration-test report and signed `<25`-dependency SBOM.
     * **`\$0` owed** unless the MSP's own Service Delivery Manager confirms **`\ge 3x` the annualized software subscription** (`\ge A\$180,000/yr` at Tier 2; `\ge A\$90,000/yr` at Tier 1) in hard billable out-of-scope variations uncovered, contractual SLA penalty credits avoided, and direct SDM pre-bill/QBR audit labor saved across 90 days of historical External-Odoo data at a **`<5%` SDM false-positive rate**.
     * **100% credited against Month 1** upon proceeding (so buyers never pay extra for proving ROI, and are never trained to wait for subscription discounts).

---

## 4. What to Test With Real Buyers Before Scaling Spend

Because simulated panels overestimate willingness to pay, test two concrete pricing questions on **Cold External-Odoo Cohorts `#3–#8` (February – May 2027)**:
1. **Tier-2 BYO-VPC Price Split Test (`A\$4,500/mo` vs. `A\$5,000/mo`):** Present `A\$4,500/mo` (`A\$162K/yr` `3x` PoV hurdle) vs. `A\$5,000/mo` (`A\$180K/yr` `3x` PoV hurdle) across matched outbound External-Odoo proposals (`3` ANZ/UK proposals vs. `3` GCC proposals). Both sit at `99%–100%` unstrained panel acceptance and `>70%` CFO contribution margin; measure PoV-to-Month-1 close rate and procurement cycle days.
2. **GCC / Multi-VPC Compute Friction Test:** Track what percentage of ANZ/UK/EU buyers select the **`+A\$1,500/mo` Turnkey OVHcloud Warm-GPU Enclave** (modeled at `35%` in [numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json)) vs. self-hosting BYO-VPC, and verify that including **Multi-Jurisdiction Node Rights** (one `A\$5,000/mo` license covering separate UAE + KSA VPC containers up to `150` combined tenants) closes multi-country GCC MSPs without discounting.

---

## 5. Top 3 Verbatim Price & TCO Objections From the 100-Buyer Panel (For `/founder-offer` & Marketing)

1. **Multi-Country GCC Dual-VPC Cost & Cash-Only Hurdle Skepticism (`P048` — the sole `price` pass out of 100 buyers):**
   > *"Even with MTTR excluded, the A\$5,000 PoV fee trigger and 90-day 3x guarantee still count 'SDM audit labor saved' and unbilled 'intercepted L2/L3 hours at direct loaded payroll cost'—which are non-cash soft payroll hours unless a client pays a variation—while running across both UAE (NESA/ADHICS) and Saudi (NCA ECC/PDPL) requires standing up two separate in-country warm-GPU VPC footprints."*
2. **Local BYO-GPU Provisioning Cost on Top of `A\$5,000/mo` Outside Sydney/EU (`P002` — bought, `#1` lingering price doubt across GCC buyers):**
   > *"Because your turnkey OVHcloud warm-GPU enclave is only in Sydney or the EU, UAE NESA/ADHICS and KSA NCA ECC/PDPL rules force us to provision and maintain our own in-country GPU VMs—adding local GCC compute cost and sysadmin overhead on top of the A\$5,000/month software license."*
3. **Single-Subscription Coverage Across Regional Air-Gapped Enclaves (`P004` / `P050` — bought, CISO budget condition):**
   > *"Under DISP, UAE NESA, and KSA NCA ECC/PDPL we cannot pool client MSAs and ticket chatter across borders into a single VPC, so I need confirmation that one A\$5,000/month license covers separate regional container deployments—especially in KSA and UAE where the Sydney/EU OVHcloud GPU add-on cannot be used and we must fund our own sovereign GPU VMs."*
