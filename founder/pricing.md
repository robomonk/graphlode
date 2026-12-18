# Pricing Strategy & Empirical Revenue Analysis: Graphlode v5.0

* **Inputs Verified:** 20-buyer v5.0 Van Westendorp curve ([pricing-curve.md](file:///home/ubuntu/graphlode/founder/pricing-curve.md) from [answers_v1_baseline](file:///home/ubuntu/graphlode/founder/panel/answers_v1_baseline), `n = 20`, `0` dropped), public competitor pricing audit ([competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md)), and bottom-up unit economics ([numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json)).
* **Currency & Tax Basis:** All figures are quoted in **AUD before tax** (`+10%` AU GST, `+5%` UAE VAT, `+15%` KSA VAT, or `+20%` UK VAT added where applicable; parity price books in USD, AED, SAR, GBP, and EUR).
* **Honest Caveat:** Simulated buyer price answers select what to test with real enterprise prospects; they are not proof of conversion (`0/20` bought the un-hardened v1 baseline pitch due to trust/risk-reversal blockers, NOT price).

---

## 1. The Recommended Price, and Why

### Core Anchor Price: **A\$5,000/month (`A\$60,000/yr`)** — Core Platform BYO-VPC Software (Flat Fee, Zero Per-Seat Tax, Zero Metered Credit Bills)
*(With **`+A\$1,500/month`** optional Turnkey Dedicated Single-Tenant OVHcloud [Sydney / EU] Warm-GPU Enclave Add-On = **`A\$6,500/month`** hosted, plus **`A\$7,500/quarter`** [`A\$2,500/month` eq.] optional Quarterly Model Evolution & Certified Upgrade Managed Service.)*

#### A. Where It Sits on the Van Westendorp Curve (`n = 20` Regulated Mid-Market Buyers)

| Van Westendorp Threshold | Price (AUD / Month) | Strategic Interpretation |
| :--- | ---: | :--- |
| **PMC** (Point of Marginal Cheapness) | **A\$2,006.25** | Below this, regulated buyers dismiss the tool as toy software lacking enterprise security. |
| **OPP** (Optimal Price Point) | **A\$2,006.25** | Minimum-resistance floor; pricing here destroys margins and loses money every month. |
| **IPP** (Indifference Price Point) | **A\$4,031.25** | Equal share calling it a bargain vs. getting expensive (`median bargain = A\$3,500`). |
| **Core Anchor (`A\$5,000/mo`)** | **A\$5,000.00** | **`100%` inside acceptable range, `100%` unstrained** (`<= expensive` for all 20 buyers). |
| **Median `getting expensive`** | **A\$7,500.00** | Exact boundary where Core (`A\$5,000`) + Quarterly Evolution (`A\$2,500/mo` eq.) sits. |
| **PME** (Point of Marginal Expensiveness) | **A\$8,486.25** | Hard mid-market ceiling before unstrained acceptance collapses (`5%` at `A\$8,500`). |
| **Median `too expensive`** | **A\$12,000.00** | Enterprise multi-department expansion territory (`Tier 3`). |

#### B. Expected Monthly Revenue Curve Across Candidate Software Prices (`n = 20`)

| Candidate Monthly Software Price | Share in Acceptable Window (`too_cheap < P < too_expensive`) | Share Unstrained (`too_cheap < P <= expensive`) | Unstrained Expected Revenue / Buyer | CFO Unit Economics Check (`unit_economics.py`, stressed `A\$1,776.50` var, `A\$23K` fixed) |
| ---: | ---: | ---: | ---: | :--- |
| A\$3,500/mo | 100.0% | 100.0% | A\$3,500 | **FAILS:** `49.2%` contrib, break-even `14` accts, Year 1 **`-A\$158,802`** loss |
| **A\$5,000/mo *(Core Anchor)*** | **100.0%** | **100.0%** | **A\$5,000** | Pure core (`0%` upsell/tiers): `64.5%` contrib (`A\$3,223.50`), break-even `8` accts, `32%` margin at 14 |
| **A\$6,000/mo *(Split-Test High)*** | **100.0%** | **95.0%** | **A\$5,700 (Peak)** | Pure core (`0%` upsell/tiers): `70.4%` contrib (`A\$4,223.50`), break-even `6` accts, `+A\$11,198` Y1 profit |
| **A\$6,525/mo *(Blended ARPU)*** | **100.0%** | **85.0%** | **A\$5,525** | **Base Plan:** `72.8%` contrib (`A\$4,748.50`), break-even **`5` accts**, `48%` margin at 14, **`+A\$46,898` Y1 profit** |
| A\$7,500/mo *(Core + Qtrly Evo)* | 100.0% | 65.0% | A\$4,875 | Inside `PME` (`A\$8,486`), high-value expansion bundle once live traces prove ROI |
| A\$8,500/mo *(Above PME)* | 95.0% | 5.0% | A\$425 | Breaches mid-market single-workflow ceiling; reserved for multi-department Enterprise |

#### C. Against Verified Competitors ([competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md))
At **`A\$5,000/month`** flat (or **`A\$6,525/month`** blended ARPU across tiers + optional GPU + Quarterly Model Evolution), Graphlode:
- Undercuts `250`-seat **Glean (`~A\$13.5K–A\$19.3K/mo`)**, **Dust Pro (`~A\$9.2K–A\$11.6K/mo`)**, and **Microsoft 365 Copilot (`~A\$11.6K/mo` before uncapped PAYG Copilot Credits)** by **`35%–65%`** while eliminating per-seat expansion penalties and surprise `US\$47K`/`A\$100K+` agent loop bills.
- Undercuts **Palantir Foundry/AIP (`~A\$15.4K–A\$77K+/mo`)** and **DIY internal AI engineering (`~A\$13.6K–A\$26.1K/mo` loaded for 1–2 engineers + `n8n`)** by **`60%–85%`**.

---

## 2. The Price Ladder (Good / Better / Best + Add-Ons)

| Rung | Monthly Software Price (BYO Air-Gapped VPC) | Optional Hosted OVH GPU Add-On | Target Buyer & Scope | Reason to Step Up |
| :--- | :--- | :--- | :--- | :--- |
| **Good — Single-Workflow Policy Firewall** | **A\$3,500/month** (`A\$42,000/yr`) *(Available strictly on annual prepay or single-workflow narrow entry — never the main plan anchor)* | `+A\$1,500/mo` (`A\$5,000/mo`) | Small regulated firm (`50–150` staff), **`1` workflow** (e.g., refunds or invoice exceptions), headless API/MCP `SAVEPOINT` policy firewall only | Entry firewall for engineering teams that already run an internal agent and want `0%` illegal writes on one workflow. |
| **Better (Anchor) — Core Operational Brain** | **A\$5,000/month** (`A\$60,000/yr`) *(Split-test `A\$5,000` vs `A\$6,000/mo`)* | `+A\$1,500/mo` (`A\$6,500/mo`) | Regulated mid-market enterprise (`100–500` staff), **`1–3` high-stakes workflows** | **Step-up driver:** Adds the Operations Control Room (draft-first approval queue, 60-second pre-dispatch hold/undo, decoupled deterministic audit trail), Option 1 allowlisted multi-source ingestion, `<50 ms` historical rule regression probe, and living verified trace archive. |
| **Best — Enterprise Multi-Department & Certified Evolution** | **A\$9,500–A\$15,000/month** (`A\$114K–A\$180K/yr`) | `+A\$1,500–A\$2,500/mo` | Regulated multi-division enterprise (`500–1,000+` staff), **`4+` workflows / departments** | **Step-up driver:** Activates **Option 2 per-department/per-user ACLs (`access_scope`)**, customer IdP OIDC/SSO, SIEM audit streaming, multi-region VPC nodes, and bundles **Quarterly Model Evolution & Certified Upgrade**. |
| **Slow-Loop Upsell (Standalone Add-On for Core Tier)** | **A\$7,500/quarter** (`A\$2,500/mo` eq.) | Included in burst replay compute | Any Core account with **`>= 90` days & `1,000+` verified live traces** | **Outcome-gated:** `~90%` automated replay-harness certification + engineer-signed diff scorecard for zero-regression open-weight upgrades (`Qwen3 → Qwen4 / Llama 5`) and controlled tuning. **Zero charge if no non-regressing candidate beats current production.** |

---

## 3. The Opening Launch Offer (No Discount Training, Hard End Date)

* **Charter Founding Cohort Offer (Valid Through March 31, 2027; Strictly Capped at `2` Diagnostics/Month for Solo Delivery):**
  * **14-Day Air-Gapped Offline Sovereign Process Diagnostic — `A\$7,500` Fee-at-Risk (`100%` Credited to Month 1):**
    * Runs strictly offline (`archive-pov`, `network_mode: "none"`) on a locally scrubbed historical export (`graphlode_scrub.py`) of **one** high-friction workflow—requiring **zero live VPC sidecars, zero production ERP credentials, and zero IT infrastructure setup**.
    * **Risk-Reversed Fee Trigger:** `A\$0` owed if CISO review vetoes the offline container SBOM/pen-test pack, and **100% money-back / fee-waived** if Graphlode fails within 14 days to uncover verified policy-vs-practice contradictions and deliver a working compiled Executable Skill + `SAVEPOINT` policy compiler + `50`-case replay benchmark at pre-agreed citation precision.
    * **No fake anchors:** No fabricated "was `A\$15,000`" strikethrough discounts. The credit applies strictly toward Month 1 of a live subscription.

---

## 4. What to Test With Real Buyers Before Scaling Spend

1. **Core Tier Split Test (`A\$5,000/mo` vs. `A\$6,000/mo`):** Present `A\$5,000/mo` to the first `5` qualified regulated enterprise prospects and `A\$6,000/mo` to the next `5` matched prospects (on two identical proposal templates). Both sit at `95%–100%` unstrained acceptance on the panel, while `A\$6,000/mo` moves pure Core break-even from `8` down to `6` accounts and flips Year-1 pure-Core profit positive without relying on upsell attach.
2. **Slow-Loop Packaging Test (`Standalone A\$7,500/quarter` vs. `Included Upgrade Certification + Paid Custom Tuning`):** Test during Day-60 expansion reviews whether COOs/CTOs prefer buying Quarterly Model Evolution as a standalone `A\$7,500/quarter` managed retainer or stepping up to the `A\$9,500/mo` Enterprise tier where quarterly open-weight upgrade certification is bundled.

---

## 5. Top 3 Verbatim Price & Value Objections From the 20-Buyer Panel (For `/founder-offer` & Marketing)

1. **Upfront `A\$7,500` Risk Without Proven Real-World Rule Extraction (`P019`):**
   > *"Paying A\$7,500 upfront and committing our security and IT teams to wire an un-pen-tested, pre-revenue platform and third-party sidecars into our VPC puts all the compliance, integration, and financial risk on us before proving it can extract clean rules from messy real-world ERP data, emails, and PDFs."*
2. **Paying `A\$7,500/quarter` Extra for Unproven Fine-Tuning (`P004`):**
   > *"There is no completed security audit or live regulated customer proof, the headline unseen accuracy is only 29%, and pitching an extra A\$7,500/quarter for 'Quarterly Model Evolution' when fine-tuning hasn't even proven it beats off-the-shelf open-weight upgrades makes this feel like paying enterprise money to fund someone else's R&D."*
3. **ROI Proof Bar Against Existing Certified Platforms (`P005`):**
   > *"You are pre-revenue with no completed SOC 2 or independent CREST pen-test report, no stated dependency audit for the Singer/MCP/CDC sidecars beyond the <25 core container packages, and no regulated financial services reference customers—while a 29% unseen airline benchmark does not prove a 90-day payback on claims or credit exception workflows."*
