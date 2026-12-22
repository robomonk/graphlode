# Pricing Strategy & Empirical Revenue Analysis — Graphlode `v2.2.0` (100% Sovereign Whole-Company Action & Control Layer for Regulated Manufacturing)

* **Inputs Verified:** 20-buyer ANZ Regulated Manufacturing Van Westendorp curve ([pricing-curve.md](file:///home/ubuntu/graphlode/founder/pricing-curve.md) from `founder/panel/answers/`, `seed 20261222`, `n = 20`, `0` dropped), public manufacturing ERP/QMS/ontology competitor pricing audit ([competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md)), and bottom-up ANZ manufacturing unit economics ([numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json), [cfo.md](file:///home/ubuntu/graphlode/founder/cfo.md)).
* **Currency & Tax Basis:** All prices are quoted in **AUD before tax** (`+10%` AU GST or `+15%` NZ GST where applicable; parity price books in USD, GBP, EUR, AED, and SAR).
* **Honest Caveat:** Price answers from simulated buyers pick what to test with real ANZ plant directors, QA/RA leads, CISOs, and ERP heads; they are not proof of conversion (`0/20` bought the un-hardened cold pitch due to `15` `trust` and `5` `convenience` blockers—`0` passed on `price`).

---

## 1. The Recommended Price, and Why

### Primary Anchor Price: **`A\$6,500/month` (`A\$78,000/yr`) — Turnkey Sovereign Assured Plant (All-Inclusive Single-Site)**
### Air-Gapped BYO-Hardware Entry Rung: **`A\$5,000/month` (`A\$60,000/yr`) — BYO-Hardware Air-Gapped Plant Core**

#### Why We Eliminated the Old 4-Line-Item Add-On Stack (`A\$5,000 + A\$1,500 + A\$2,500/mo eq. = A\$9,000/mo`)
The 20-buyer ANZ manufacturing panel uncovered a decisive pricing trap that echoed `Offers #3` and `Product #3` from [board.md](file:///home/ubuntu/graphlode/founder/board.md):
1. **Stacking `A\$5,000/mo` Core + `+A\$1,500/mo` Sydney `24 GB` Enclave + `A\$7,500/quarter` (`A\$2,500/mo` eq.) Quarterly Assurance pushed non-GPU plants (`~60%–70%` of midmarket manufacturers) to `A\$9,000/month` (`A\$108,000/yr`)**—which **breaches `PME` (`A\$7,990.50/month`) by `+A\$1,009.50/month`** (`0.0%` unstrained acceptance at `A\$9,000/mo`) while triggering QA fears of mandatory `4x/year` GxP re-validation (`P001`, `P003`, `P005`, `P018`).
2. Conversely, selling **`A\$5,000/month` pure Core alone** with `0%` enclave or evolution attach leaves Year 1 losing **`-A\$17,860`** on operations (break-even `7` plants) and fails to earn back startup spend in Year 1.
3. **Bundling the dedicated single-tenant Sydney `24 GB` `L4` GPU enclave AND Change-Control-gated `Harness²` / `Rollout OPD` calibration + `ISO 13485`/Annex 11 Change-Control delta packets into ONE flat `A\$6,500/month` (`A\$78,000/yr`) Turnkey Sovereign Assured Plant anchor** solves every constraint simultaneously:
   - Sits **`100.0%` inside the acceptable range (`A\$2,010.00` to `A\$7,990.50/mo`)** right on the exact `median getting expensive` marker (`A\$6,500.00/mo`, `A\$1,490.50/mo` safely below `PME`);
   - Saves non-GPU plants `A\$2,500/month` (`A\$30,000/yr`) vs. the old 3-part stack with **zero line-item nickel-and-diming** (so finance never cuts the false-hold calibration loop);
   - Gives `QA/RA` **Frozen-Weight Choice** (calibration updates deploy strictly on the plant's own scheduled semi-annual or quarterly Change-Control window, never forced); and
   - Delivers **`75%` unit contribution (`A\$4,855.00/mo`)**, cuts break-even to **`5` active plants**, hits **`52%` net operating margin at `14` plants** (`+A\$84,140` Year-1 operating profit, **`+A\$39,140` net after `A\$45,000` startup spend**), and **earns back startup capital in Month 12 (`0` CFO red flags)**.

#### A. Van Westendorp Thresholds (`n = 20` ANZ Regulated Manufacturing Buyers, [pricing-curve.md](file:///home/ubuntu/graphlode/founder/pricing-curve.md))

| Van Westendorp Point | Monthly Price (AUD) | Meaning for ANZ Regulated Manufacturing Buyers |
| :--- | ---: | :--- |
| **Median `too cheap`** | **A\$1,500.00** | Toy plugin territory; fails CISO/QA credibility test. |
| **PMC** (Point of Marginal Cheapness) | **A\$2,010.00** | Hard credibility floor; below this, buyers assume unvalidated cloud-wrapper quality. |
| **OPP** (Optimal Price Point) | **A\$2,010.00** | Least price resistance, **but loses `-A\$119,860+` in Year 1** (`unit_economics.py`). |
| **Median `bargain`** | **A\$3,500.00** | Perceived steal, but `11%` plan margin (`12`-plant break-even) starves solo delivery & CREST/CSV spend. |
| **IPP** (Indifference Price Point) | **A\$4,008.00** | Equal share calling it a bargain vs. getting expensive. |
| **Rung 1 — BYO Air-Gapped Plant (`A\$5,000/mo`)** | **A\$5,000.00** | **`100.0%` acceptable · `100.0%` unstrained** (`<= expensive` for all `20/20` buyers). |
| **Peak Unstrained EV (`A\$5,500/mo`)** | **A\$5,500.00** | **`100.0%` acceptable · `100.0%` unstrained** (`A\$5,500` peak unstrained EV; split-test candidate for Rung 1). |
| **Rung 2 Anchor — Turnkey Sovereign Assured (`A\$6,500/mo`)** | **A\$6,500.00** | **`100.0%` acceptable · exact `median getting expensive`**; includes Sydney `24 GB` enclave + Change-Control evolution. |
| **PME** (Point of Marginal Expensiveness) | **A\$7,990.50** | Hard single-site midmarket ceiling; old `A\$9,000/mo` 3-part stack (`0%` unstrained) failed here. |
| **Median `too expensive`** | **A\$9,500.00** | Multi-plant / multi-entity enterprise territory only (`Rung 3`). |

#### B. Candidate Prices vs. Buyer Acceptance & `unit_economics.py` Margins (`A\$1,645/mo` Variable COGS, `A\$20.5K/mo` Fixed, `A\$45K` Startup)

| Candidate Monthly Price | Acceptable (`too_cheap < P < too_exp`) | Unstrained (`too_cheap < P <= exp`) | Unit Contribution (`unit_economics.py`) | Break-Even Plants | Plan Margin (`14` Plants) | Year-1 Operating Profit | Startup Payback |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| A\$3,500/mo | 100.0% | 100.0% | A\$1,855 (`53%`) | `12` plants | `11%` | `-A\$119,860` | Not in Yr 1 *(Red Flag)* |
| **A\$5,000/mo *(Rung 1 BYO)*** | **100.0%** | **100.0%** | **A\$3,355 (`67%`)** | **`7` plants** | **`38%`** | `-A\$17,860` *(pure Rung 1)* | Not in Yr 1 if `100%` Rung 1 |
| **A\$5,500/mo *(Rung 1 Split-Test)*** | **100.0%** | **100.0%** | **A\$3,855 (`70%`)** | **`6` plants** | **`43%`** | **`+A\$16,140`** | Yr 2 M1 |
| **A\$6,500/mo *(Rung 2 Anchor / Blended)*** | **100.0%** | **60.0%** | **A\$4,855 (`75%`)** | **`5` plants** | **`52%`** | **`+A\$84,140` (`+A\$39,140` net)** | **Month 12 (`0` Red Flags)** |
| A\$9,000/mo *(Retired 3-Part Stack)* | 60.0% | **0.0%** | — | — | — | **REJECTED (`> PME A\$7,990.50`)** | — |

#### C. Position Against Public Manufacturing Competitors ([competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md))
At **`A\$5,000/month`** (BYO Air-Gapped Hardware) or **`A\$6,500/month`** (All-Inclusive Turnkey Sydney `24 GB` Enclave + Change-Control Evolution), Graphlode:
- Costs **less than one junior QA/operations coordinator (`~A\$7,500–A\$9,500/mo` loaded in Australia, cited verbatim by `P001` & `P014`)**;
- Undercuts **`150–300` staff deployments** of **MasterControl Quality Excellence (`$$$$$` enterprise quote)**, **Tulip Regulated Industries (`multi-station GxP tier`)**, **M365 Copilot + Copilot Studio (`~A\$11.6K/mo` base at `250` staff before uncapped PAYG credits)**, and **Epicor Kinetic + Prism (`~A\$15.4K–A\$30.8K/mo` at `100` seats)**; and
- Undercuts **Palantir Foundry + AIP (`~A\$15.4K–A\$77K+/mo`)**, **Celonis (`six-figure/yr APC`)**, and **DIY `n8n` + `1–2` internal engineers (`~A\$13.6K–A\$31K/mo` loaded)** by **`50%–85%`**—with **zero per-seat tax, zero per-station escalation, and zero runaway token meters**.

---

## 2. The Price Ladder (`Good / Better / Best` — Whole-Company Scope on Every Rung)

Every rung includes the **entire whole-company `PostgreSQL 17` brain (`<= 256` active workflows across Engineering, Quality, Production, Procurement, Inventory, Finance, Sales, and External Portals — zero per-workflow or per-seat penalty)** and **Frozen-Weight Choice** (weights never change without explicit customer QA Change-Control sign-off):

| Rung | Monthly Price (AUD Ex-Tax) | Annual Price | Who It Is For & What It Includes | Clear Reason to Step Up |
| :--- | ---: | ---: | :--- | :--- |
| **Good — Air-Gapped On-Prem Plant Core** *(BYO Hardware)* | **A\$5,000/month** *(Split-test `A\$5,500/mo`)* | **A\$60,000/yr** | Strict **`DISP` / `AS9100D` defence & ITAR manufacturers** (`50–400` staff) running **100% on customer-owned air-gapped hardware** (`0.00 MB` egress; choice of **US-origin `Gemma 4`** or `Qwen 3.5` weights). Includes whole-company `SAVEPOINT` + `HardGateway` + `/route` control plane, `Screen D`, first-party `Odoo` or supported ERP connector, turnkey `ISO 13485` / `AS9100D` `IQ/OQ` validation pack, and **frozen-weight operation** (plus `1` annual `certify.py` base-model regression check). | Entry point for defence/on-prem plants that already own a `24 GB+` GPU server and want pure air-gapped deterministic governance with frozen weights. |
| **Better (Main Anchor) — Turnkey Sovereign Assured Plant** *(All-Inclusive)* | **A\$6,500/month** | **A\$78,000/yr** | **ANZ `ISO 13485` MedTech, `TGA` GMP Nutraceutical/Pharma, and Precision Manufacturers** (`50–500` staff) without an on-prem GPU server or ML/Docker staff. Includes **everything in Core PLUS:** (1) **Dedicated Single-Tenant CREST-Audited OVHcloud Sydney `24 GB` `L4` Sovereign Enclave** (zero Docker/GPU admin), and (2) **Bundled Change-Control-Gated `Harness²` & `Rollout OPD` Calibration** (up to `4` scheduled releases/yr *on QA's own Change-Control calendar*, reducing false holds via `/corrections` and outputting sign-ready `ISO 13485` Clause `4.1.6` / `PIC/S` Annex 11 Change-Control delta PDFs). | **Eliminates `100%` of GPU/Docker IT burden AND saves `A\$2,500/mo` (`A\$30K/yr`)** vs. buying hosting (`A\$1,500/mo`) and quarterly evolution (`A\$2,500/mo` eq.) separately—keeping total single-site spend safely inside `PME` (`A\$7,990.50/mo`). |
| **Best — Multi-Plant / Multi-Entity Regulated Enterprise** | **A\$11,500/month** *(covers `2–3` plants; `+A\$3,500/mo` per extra plant)* | **A\$138,000/yr** | **Multi-site ANZ / trans-Tasman `TGA` / `ISO 13485` / `DISP` manufacturing groups** (`300–1,000` staff across multiple plants, cleanrooms, or contract-manufacturing entities). | **Step-up driver:** Multi-plant `access_scope` `FORCE RLS` isolation, enterprise IdP OIDC/SSO, SIEM audit streaming, high-availability dual-enclave failover, and white-glove engineer-signed QA validation packs per plant. |

*(Note: For `Good` tier BYO-hardware customers who later want on-demand `Harness²` + `Rollout OPD` calibration outside a bundle, a single scheduled Change-Control Evolution & Certification Release remains available a-la-carte at **`A\$5,000/release`**, strictly outcome-gated: `A\$0` billed if the candidate adapter does not reduce false holds/review minutes with `0` regressions on `certify.py`.)*

---

## 3. The Opening Launch Offer (Zero Discount Training, Hard End Date)

### Founding ANZ Manufacturing Partner Cohort (`Capped at 3 Plants Through March 31, 2027`)
Directly answering the #1 panel flip condition (`P002`, `P004`, `P010`, `P013` — eliminating upfront Customer-Zero PO risk and tightening the weak "SOP contradiction" trigger without discounting the ongoing subscription price):

1. **14-Day Zero-Network `archive-pov` Sovereign Diagnostic — `A\$7,500` Billed Strictly in Arrears Upon Day-14 Sign-Off (`A\$0` Upfront; `100%` Credited to Month 1):**
   - **Zero upfront cash exposure:** Founding Cohort plants pay **`A\$0` upfront**. Runs on customer-controlled air-gapped hardware (`network_mode: "none"`) or inside an isolated single-tenant CREST-tested Sydney diagnostic enclave using Graphlode's turnkey `<4-hour` `Odoo` (or supported beachhead ERP) read-only extractor.
   - **Hard Enforcement & Payback Sign-Off Bar (Replacing "Find Any SOP Contradiction"):** The `A\$7,500` invoice triggers on Day 14 **only if** the diagnostic (a) maps the whole-company archive into `SHADOW_OBSERVE` under `<4 hours` of customer IT time, (b) proves `0` escaped illegal approvals + `<1s` pre-computed hold review on **`1–2` priority cross-department chains** (`PO 3-Way Match <-> Supplier QA/CoA Hold` or `ECO <-> Production BOM Release`) against `>= 50` real historical plant cases, and (c) delivers the auto-generated `ISO 13485` / `AS9100D` / `Annex 11` `IQ/OQ` Validation & 90-Day Payback Dossier signed off by Ops and QA. If it misses any of the three, the plant owes **`A\$0`** and keeps the contradiction report.
2. **No Fake Anchors & No Permanent Subscription Discounting:** Ongoing subscriptions bill at full published list (`A\$5,000/mo` BYO-Hardware or `A\$6,500/mo` Turnkey Sovereign Assured), with the `A\$7,500` Day-14 diagnostic fee credited `100%` against Month 1 (`+Month 2` balance on `A\$5,000/mo`) upon conversion within 30 days. Offer expires **March 31, 2027** or once **3 Founding ANZ Manufacturing Partners** convert.

---

## 4. What to Test With Real Buyers Before Scaling Outbound

1. **BYO Core Split-Test (`A\$5,000/mo` vs. `A\$5,500/mo`) & Turnkey Bundle Take-Rate (`A\$6,500/mo`):**
   - Both `A\$5,000/mo` and `A\$5,500/mo` scored **`100.0%` unstrained acceptance** on the 20-buyer panel, while `A\$5,500/mo` flips even a `100%`-BYO customer base to **`+A\$16,140` Year-1 operating profit** (`6`-plant break-even vs. `7`).
   - *Real-world test:* Across the first `10` qualified ANZ `ISO 13485` / `DISP` Odoo & midmarket ERP discovery proposals, present the 2-option single-site card (**Option A:** `A\$5,000/mo` [or `A\$5,500/mo` in Cohort B] BYO Air-Gapped Hardware vs. **Option B:** `A\$6,500/mo` All-Inclusive Turnkey Sydney `24 GB` Enclave + Scheduled Change-Control Calibration) and measure actual Option B take-rate (target `>= 50%`).
2. **Annual Prepay Procurement Threshold Test (`A\$49,500/yr` Prepay on BYO Rung 1 vs. `A\$5,000/mo` Monthly):**
   - `P018` noted that crossing **`A\$50,000/yr`** triggers a 4-department capital-expenditure committee (`Operations + QA/RA + Security + Finance`), whereas `<A\$50,000/yr` often clears under Plant Director / COO discretionary operational authority. Test offering a **`A\$49,500/yr` annual-prepay option on Rung 1** (`17.5%` prepay discount for upfront Year-1 cash, zero working-capital drag!) against `A\$5,000/mo` quarterly/monthly billing on single-site deals stalling in Finance committee.

---

## 5. Top 3 Verbatim Price & Packaging Objections From the Panel (For `/founder-offer` & `/founder-marketing`)

1. **Add-On Creep Pushing Total Single-Site Cost to a Full QA Coordinator's Wage (`P001`):**
   > *"I appreciate the flat per-site pricing with zero per-seat creep, and ECO-to-BOM releases and supplier CoA holds are genuine bottlenecks on our floor. Still, in an ISO 13485 plant I won't pull my stretched IT/ERP lead into a two-week setup—or commit what reaches A\$6,500 to A\$9,000 a month once you add the Sydney GPU enclave and quarterly assurance, roughly a QA coordinator's wage—on a pre-revenue, pre-SOC 2 vendor..."*
   *(Answered directly by capping the All-Inclusive Turnkey Sovereign Assured Plant bundle—Sydney `24 GB` enclave + Change-Control evolution included—at **`A\$6,500/month`**, eliminating the `A\$9,000/month` stack.)*
2. **Upfront `A\$7,500` Fee Against a Weak "Static SOP Contradiction" Refund Trigger (`P002`):**
   > *"Still, I won't pay A\$7,500 to be Customer Zero for a pre-revenue, pre-CREST vendor with zero live ANZ plant references when your refund guarantee only requires surfacing a static SOP contradiction—which every factory has—rather than proving live ERP enforcement and a 90-day payback on a A\$60,000/year subscription."*
   *(Answered directly by billing the Founding Cohort `A\$7,500` Diagnostic **in arrears upon Day-14 sign-off** against `>= 50` real plant cases, `<4-hour` IT prep, and a signed 90-day payback & `IQ/OQ` dossier.)*
3. **Crossing the `A\$50,000/yr` Multi-Department Committee Threshold Without Turnkey Validation Evidence (`P018`):**
   > *"Gating ECO-to-BOM changes and supplier CoA holds against PDF SOPs without invasive ERP kernel edits is the exact bottleneck I live with, but at A\$60,000 to A\$78,000 a year this crosses my A\$50,000 threshold requiring joint Operations, QA/RA, Security, and Finance sign-off on a 90-day payback."*
   *(Answered by shipping the turnkey `CREST` + `ISO 13485` / `Annex 11` frozen-weight validation pack in `/founder-offer` and testing the `A\$49,500/yr` annual-prepay BYO option for fast discretionary plant sign-off.)*
