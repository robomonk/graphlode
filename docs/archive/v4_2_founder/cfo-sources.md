# CFO Input Audit & Line-Item Sources: Graphlode v4.2 (`numbers.json`)

Every number in [numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json) and [cfo.md](file:///home/ubuntu/graphlode/founder/cfo.md) traces directly to a verifiable public vendor price sheet, empirical panel finding, or explicitly stressed engineering assumption below. All amounts are in **AUD excluding GST/VAT** (`1 USD ≈ 1.54 AUD`, `1 EUR ≈ 1.65 AUD`, `1 GBP ≈ 1.95 AUD`).

---

## 1. Unit Definition & Blended Monthly Price (`A\$5,700.00 / active MSP subscription-month`)

* **Unit Modeling in `unit_economics.py`:** `days_per_month` is set to `1` and `unit` is `"active MSP subscription-month"`, so `per_day` in `unit_economics.py` equals **exact active paying MSP customers billed in that month** (`units = per_day × 1`).
* **Software Base Mix (`A\$5,175.00/mo` — Estimate grounded in [pricing.md](file:///home/ubuntu/graphlode/founder/pricing.md) & [competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md)):**
  * `20%` Tier 1 (`\le 40` tenants @ `A\$2,500/mo`) = `A\$500.00`
  * `65%` Tier 2 Core (`41–150` tenants @ `A\$5,000/mo`, matching `99%` unstrained acceptance in [pricing-curve.md](file:///home/ubuntu/graphlode/founder/pricing-curve.md)) = `A\$3,250.00`
  * `15%` Tier 3 Enterprise (`150+` tenants @ `A\$9,500/mo` entry floor) = `A\$1,425.00`
* **Optional `+A\$1,500/mo` Turnkey Dedicated OVHcloud (Sydney / EU) Warm-GPU Enclave Attach (`+A\$525.00/mo` — Estimate):**
  * Assumes **`35%` hosted attach** (non-DISP ANZ & UK/EU MSPs choosing zero-VM turnkey management) and **`65%` BYO Air-Gapped VPC** (`100%` of GCC `UAE NESA` / `KSA NCA ECC` & `PDPL` MSPs + ANZ `DISP` defense MSSPs): `0.35 × A\$1,500 = A\$525.00/mo` $\implies$ **Blended ARPU = `A\$5,700.00/mo` (`A\$68,400/yr` ACV)**. *(Pure `A\$5,000/mo` BYO-VPC with `0%` hosted attach is also stress-tested in [cfo.md](file:///home/ubuntu/graphlode/founder/cfo.md).)*

---

## 2. Variable Costs per Active MSP Subscription-Month (`A\$1,342.00/mo` Total)

1. **Weighted Sovereign Infrastructure COGS — `A\$221.70/mo` (Public Cloud Rate Card + Mix Estimate):**
   * **Hosted Single-Tenant OVHcloud Warm-GPU Enclave (`A\$600.00/mo` direct COGS per hosted customer; `60.0%` gross margin on the `+A\$1,500/mo` add-on):**
     * Node 1 (24/7 OVHcloud Sydney `SYD` / EU Public Cloud / Core VPS `8 vCPU, 32GB RAM, NVMe` + private `vRack` + daily encrypted backup snapshots): `~A\$115.00/mo` (OVHcloud APAC/EU published instance & snapshot rates).
     * Node 2 (Warm-shift OVHcloud Public Cloud NVIDIA `L4` 24GB GPU instance run across active `12h/day × 22 business days = 264 hrs/mo` @ `~€0.80–€0.85/hr` [`~A\$1.35–A\$1.40/hr`] + `vLLM` model volume storage + holiday/on-call buffer): `~A\$485.00/mo`.
   * **BYO Air-Gapped Customer VPC (`A\$18.00/mo` per BYO customer):** Signed OCI container registry bandwidth, SBOM attestation signing, and offline release bundle storage (`0` Graphlode GPU hosting cost; customer runs own in-country compute).
   * **Weighted Average (`35%` hosted / `65%` BYO-VPC):** `(0.35 × A\$600.00) + (0.65 × A\$18.00) = A\$210.00 + A\$11.70 =` **`A\$221.70/mo`**.
2. **Burst PoV 90-Day Replay & Quarterly Stage-B QLoRA Distillation Compute — `A\$28.30/mo` (Public Cloud Rate Card + Estimate):**
   * Burst OVHcloud `L40S` (48GB GPU @ `~€1.75–€1.85/hr` [`~A\$2.95/hr`]) running `<4-hour` initial PoV replay (`× 1.35` PoV-to-paid conversion multiplier) + `4` quarterly `DFSDT` QLoRA refresh/regression runs (`~115 hrs/yr` total including synthetic chaos validation) = `~A\$339.60/yr` $\div 12 =$ **`A\$28.30/mo`**.
3. **Stressed Dirty-MSA / `x_studio_*` Onboarding & Ongoing Engineering Support — `A\$630.75/mo` (Stressed Engineering Estimate):**
   * Deliberately stress-tests real-world scanned MSA PDFs, unindexed SOW riders, custom Odoo `x_studio_*` schemas, and CISO security walkthroughs at **`18.0` senior implementation hours per PoV** (`15–20 hr` stressed band) valued at **`A\$145.00/hr` loaded senior engineering cost**, across **`1.35` PoVs executed per `1.0` landed paying MSP** (`26%` PoV non-conversion absorbed into COGS): `18.0 × 1.35 × A\$145.00 = A\$3,523.50` per landed customer; amortized over an conservative `18-month` initial tenure = **`A\$195.75/mo`**.
   * Plus **`3.0 hrs/mo`** ongoing connector/upgrade/rule-tuning support per active MSP @ `A\$145.00/hr` = **`A\$435.00/mo`** $\implies$ **`A\$630.75/mo`**.
4. **90-Day `3x` Hard-Recovery Guarantee Reserve — `A\$85.00/mo` (Stressed Actuarial Estimate):**
   * Assumes a stressed **`15%` guarantee claim rate** (`2.5x–3x` higher than expected post-PoV failure rate given that every customer already passed a 90-day historical `\ge 3x` PoV first): `7.5%` elect a **60-day free extension** (`2 × A\$1,257` non-reserve variable delivery cost = `A\$2,514`) and `7.5%` elect a **100% 90-day pilot-fee refund & exit** (`3 × A\$5,000 = A\$15,000` software fee refunded, net of `A\$5,000` Month-1 PoV credit mechanics), yielding `0.075 × 2,514 + 0.075 × 15,000 = A\$1,313.55` expected exposure per landed customer; amortized over `15.5` net retained months = **`~A\$85.00/mo`**.
5. **Channel Co-Sell Referral Share & Payment/FX Processing — `A\$376.25/mo` (Commercial Policy Estimate):**
   * Regional Odoo Gold/Silver Partners (`Decision Intelligent`, `Hash Code IT`, `Stratum ERP`, etc.) & Phase-1B HaloPSA Implementation Consultants earn a **`15%` Year-1 co-sell referral commission** on an estimated **`40%` partner-sourced share of deals** (`0.40 × 0.15 × A\$5,700 = A\$342.00/mo`) + B2B wire/FX/Stripe invoicing costs (`0.60%` = `A\$34.25/mo`) = **`A\$376.25/mo`**.

---

## 3. Fixed Monthly Operating Costs (`A\$27,000.00/mo`) & Cold Customer `#3–#100` CAC

1. **Founder Living Draw (`A\$9,500/mo`) + Fractional Implementation / Adapter Engineering (`A\$5,000/mo`) — `A\$14,500.00/mo` (Estimate):**
   * Ensures sustainable founder cash burn plus `~35 hrs/mo` of senior contract implementation/adapter capacity in H2 so onboarding `2–3` PoVs/mo + shipping Phase-1B `adapter_halopsa` never bottlenecks on one person.
2. **Cold Customer `#3–#100` Outbound GTM, ABM & Partner Events — `A\$6,500.00/mo` (Estimate):**
   * Covers ANZ, GCC (Dubai/Riyadh), and UK/EU targeted MSP account-based outbound, technical founder demos, and Odoo/Halo partner co-marketing (`A\$78,000/yr`).
   * **Implied Cold Customer `#3–#14` CAC Proof:** Across Year 1, Customers `#1–#2` arrive via warm AU & ME Board doors (`~A\$0` cold media CAC), while `12` net new cold customers (`#3–#14`, assuming `17` cold PoVs run to land `13` gross cold wins minus `1` Day-90 refund exit = `12` net cold wins) consume `A\$78,000` fixed GTM + `12 × 12m × A\$342/mo` (`A\$49,248`) Year-1 partner commissions + `A\$15,912` non-converted PoV labor = **`A\$11,930` fully-loaded Cold CAC per net landed MSP** (`A\$6,500` direct cash GTM CAC ex-commission), achieving a **`2.7-month` fully-loaded contribution payback** (`1.5 months` on direct cash GTM)!
   * **Rail-by-Rail CAC Split (Phase-1A External-Odoo vs. Phase-1B HaloPSA):**
     * *External-Odoo Rail (Customers `#3–#9` in GCC/ANZ/EU):* Higher direct founder/Odoo-partner warm conversion on acute unserved scope pain, slower ERP CISO review (`~45–60 day` cycle; estimated fully-loaded CAC **`A\$11,200–A\$13,000`**).
     * *Phase-1B HaloPSA Rail (Customers `#10–#100` in UK [`39.4%` share] & ANZ):* Higher density & standardized REST/MCP schema cuts onboarding toward `8–10 hrs` (`<21–35 day` cycle via Halo partner consultancies; estimated fully-loaded CAC **`A\$8,500–A\$10,800`**).
3. **SOC 2 Type II Continuous Observation, Annual CREST Re-Test Amortization & `A\$10M` Cyber/Tech PI Insurance — `A\$3,400.00/mo` (Market Quote Benchmark):**
   * `~A\$22,000/yr` (`A\$1,833/mo`) ongoing SOC 2 Type II audit completion & annual CREST delta pen-test reserve + `~A\$18,800/yr` (`A\$1,567/mo`) Australian B2B Cyber & Technology Professional Indemnity (`A\$10M` limit required by `APRA CPS 230` / `DISP` enterprise procurement).
4. **Central Stage-A OVHcloud R&D Foundry & Dev Tooling — `A\$1,600.00/mo` (Public Cloud Benchmark):**
   * Isolated R&D `vRack` core + periodic `L40S` synthetic multi-tenant chaos & `DFSDT` base-model distillation runs + GitHub/CI security scanning.
5. **Corporate Accounting, Tax, Legal & ASIC Administration — `A\$1,000.00/mo` (Market Benchmark):**
   * Australian Pty Ltd BAS/GST, annual company tax return, and standard contract review.

---

## 4. One-Off Pre-Launch Startup Spend (`A\$46,000.00` Total)

1. **Independent Third-Party CREST Penetration Test — `A\$18,500.00` (ANZ/UK Boutique CREST Quote Benchmark):** Scoped to the `<25`-dependency air-gapped Docker stack, local FastAPI Workbench, External-Odoo RPC client, and signed chatter links (`5–7` consultant-days + re-test attestation).
2. **SOC 2 Type I/II Readiness Platform & Auditor Kickoff Deposit — `A\$16,000.00` (Market Benchmark):** Startup compliance automation tier (`~A\$7,500/yr` upfront) + AICPA/ASAE 3150 audit firm engagement deposit (`A\$8,500`) so an official Auditor Engagement Letter accompanies the CREST report in Month 1.
3. **B2B Legal MSA, 12-Month Liability-Cap Schedules, ANZ/GCC/EU DPAs & `Graphlode` Filings — `A\$5,200.00` (Estimate):** Includes `A\$47` ASIC business name, AU/UK trademark filings, and commercial IT lawyer review of the 90-day `3x` guarantee terms and `CPS 230` / `PDPL` data-processing riders.
4. **Phase-1A External-Odoo MSP Outbound Dataset & Demo Collateral — `A\$3,500.00` (Public Directory Benchmark):** Verified ANZ, GCC, and UK/EU Odoo-MSP / MSSP account list (InfoMSP / MSPTarget / Odoo Partner cross-reference) + outreach tooling.
5. **6-Week (`630-hr`) Sprint 1–3 OVHcloud Build & `DFSDT` QLoRA Benchmark Compute — `A\$2,800.00` (OVHcloud Rate Card):** Core VPS + warm PoC demo `L4` + Sprint-3 `L40S` fine-tuning runs.
