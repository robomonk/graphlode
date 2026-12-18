# CFO Input Audit & Line-Item Sources: Graphlode v5.0 (`numbers.json`)

Every figure in [numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json) and [cfo.md](file:///home/ubuntu/graphlode/founder/cfo.md) traces to a public vendor price sheet, panel measurement, or explicitly labeled estimate below. All amounts are **AUD excluding GST/VAT** (`1 USD ≈ 1.54 AUD`, `1 EUR ≈ 1.65 AUD`).

---

## 1. Unit Definition & Blended Monthly Price (`A\$6,525.00 / active enterprise subscription-month`)

* **Unit Convention:** `days_per_month = 1` and `unit = "active enterprise subscription-month"`, so `per_day` in `unit_economics.py` equals **exact active paying enterprise customers billed each month**.
* **Software Base Mix (`A\$5,450.00/mo` — Estimate grounded in [pricing.md](file:///home/ubuntu/graphlode/founder/pricing.md) & [pricing-curve.md](file:///home/ubuntu/graphlode/founder/pricing-curve.md)):**
  * `15%` Good — Single-Workflow Policy Firewall (`A\$3,500/mo`) = `A\$525.00`
  * `70%` Better (Anchor) — Core Operational Brain (`A\$5,000/mo`) = `A\$3,500.00`
  * `15%` Best — Multi-Department Enterprise (`A\$9,500/mo` floor) = `A\$1,425.00`
* **Optional `+A\$1,500/mo` Turnkey Dedicated OVHcloud Warm-GPU Enclave (`+A\$450.00/mo` — Estimate):**
  * Modeled at **`30%` hosted attach** (non-air-gapped ANZ/UK/EU firms wanting zero GPU VM ops) and `70%` BYO air-gapped VPC (`0.30 × A\$1,500 = A\$450.00/mo`).
* **Optional `A\$7,500/quarter` (`A\$2,500/mo` eq.) Quarterly Model Evolution & Certified Upgrade Upsell (`+A\$625.00/mo` — Estimate):**
  * Modeled conservatively at **`25%` Year-1 blended attach** because customers only qualify after `90+` days and `>= 1,000` verified live traces (`0.25 × A\$2,500 = A\$625.00/mo`).

---

## 2. Variable Costs per Active Enterprise Subscription-Month (`A\$1,776.50/mo` Total)

1. **Weighted Sovereign Infrastructure COGS — `A\$192.60/mo` (OVHcloud Public Rate Card + Mix Estimate):**
   * *Hosted Single-Tenant OVHcloud Enclave (`A\$600.00/mo` COGS; `60%` add-on margin):* Core VPS (`8 vCPU / 32 GB RAM / NVMe` + `vRack` + snapshots `~A\$115/mo`) + warm-shift OVHcloud Public Cloud `NVIDIA L4 24 GB` GPU (`264 hrs/mo` @ `~€0.80–€0.85/hr` [`~A\$1.35–A\$1.40/hr`] + model volume `~A\$485/mo`). Source: [OVHcloud Public Cloud GPU Pricing](https://www.ovhcloud.com/en-au/public-cloud/prices/).
   * *BYO Air-Gapped Customer VPC (`A\$18.00/mo`):* Signed OCI container registry bandwidth, SBOM attestation signing, offline release storage.
   * *Weighted:* `(0.30 × 600) + (0.70 × 18) = A\$180.00 + A\$12.60 =` **`A\$192.60/mo`**.
2. **Quarterly Model Evolution Replay Compute & White-Glove Sign-Off — `A\$265.00/mo` (OVHcloud Rate Card + Estimate):**
   * For enrolled Slow-Loop accounts (`25%` attach): `~90%` automated replay harness on burst OVH `L40S`/`H100` (`~A\$180/qtr`) + `6` senior engineer scorecard sign-off hours/quarter @ `A\$150/hr` (`A\$900/qtr`) = `A\$1,080/qtr` (`A\$360/mo` per enrolled account $\implies$ `85.6%` upsell gross margin; `0.25 × A\$360 = A\$90.00/mo` blended).
   * Plus **`A\$175.00/mo`** core base-model upgrade replay CI & burst GPU amortization across all accounts (`~1 hr/mo` engineering + burst GPU).
3. **Stressed 14-Day Diagnostic & Live Onboarding Labor — `A\$825.00/mo` (Stressed Engineering Estimate):**
   * Models `24` senior engineering hours per diagnostic (`× 1.50` diagnostic-to-paid ratio = `36` hrs per landed paying account @ `A\$150/hr` = `A\$5,400`, amortized over `18` months = `A\$300.00/mo`, conservatively ignoring retained diagnostic fees from non-converting passed diagnostics) + `3.5 hrs/mo` ongoing connector/policy support @ `A\$150/hr` (`A\$525.00/mo`) = **`A\$825.00/mo`**.
4. **Risk-Reversed Diagnostic & 90-Day Guarantee Reserve — `A\$162.50/mo` (Stressed Actuarial Estimate):**
   * Stressed `15%` claim rate across diagnostic refund + early month-to-month exit exposure (`0.15 × A\$19,500 ÷ 18 months = A\$162.50/mo`).
5. **ERP/SI Partner Co-Sell Share & B2B Payment/FX Fees — `A\$331.40/mo` (Commercial Policy Estimate):**
   * `15%` Year-1 referral share on `30%` partner-sourced accounts (`0.30 × 0.15 × A\$6,525 = A\$293.63`) + `0.58%` B2B wire/Stripe/FX fees (`A\$37.77`) = **`A\$331.40/mo`**.

---

## 3. Fixed Monthly Operating Costs (`A\$23,000.00/mo`) & Cold Enterprise CAC

1. **Founder Draw (`A\$8,500/mo`) + H2-Averaged Fractional Connector/Ingestion Engineer (`A\$3,000/mo`) — `A\$11,500.00/mo` (Estimate):** Lean solo burn during Months 1–4, adding fractional engineering in H2 to prevent diagnostic bottlenecks.
2. **Cold Regulated Enterprise Outbound GTM, ABM Data & Benchmark Distribution — `A\$5,500.00/mo` (`A\$66,000/yr`, Estimate):** Targets `14` net cold Year-1 enterprise accounts (`~21` diagnostics run).
   * **Implied Fully-Loaded Cold Enterprise CAC:** `A\$66,000` fixed GTM + `A\$20,000` Year-1 partner commissions (`68` active months × `A\$293.63`) + `A\$25,200` non-converted diagnostic labor (`7` non-converting diagnostics × `24 hrs × A\$150/hr`) = `A\$111,200 ÷ 14` = **`A\$7,943` direct/fully-loaded Cold CAC** (or **`A\$4,714`** direct cash GTM ex-commission/labor), paying back in **`1.7 months`** of contribution (`A\$4,748.50/mo`) — **strictly contingent on clearing the pre-cold certification and reference-customer gate first**.
3. **SOC 2 Type II Continuous Observation, Annual CREST Re-Test Amortization & `A\$10M` Cyber/Tech PI Insurance — `A\$3,400.00/mo` (Market Quote Benchmark):** `~A\$22K/yr` ongoing compliance/re-test + `~A\$18.8K/yr` `A\$10M` Tech PI & Cyber cover required for regulated enterprise MSAs.
4. **Central R&D Foundry OVHcloud Infrastructure — `A\$1,600.00/mo` (OVHcloud Rate Card Estimate):** Dev VPS + periodic `L4`/`H100` replay/benchmark runs + CI/SBOM signing.
5. **Corporate Accounting, Tax, Legal & ASIC Compliance — `A\$1,000.00/mo` (Market Benchmark):** Australian Pty Ltd BAS/GST, tax return, MSA reviews.

---

## 4. One-Off Pre-Launch Startup Spend (`A\$48,500.00` Total)

1. **Independent Third-Party CREST Penetration Test — `A\$18,500.00` (ANZ/UK Boutique CREST Quote Benchmark):** Core container, first-party connectors, and Operations Control Room (`5–7` consultant-days + re-test attestation).
2. **SOC 2 Type I Readiness Platform (Vanta/Drata) & AICPA/ASAE 3150 Auditor Kickoff — `A\$16,000.00` (Market Benchmark):** Compliance platform (`~A\$7.5K`) + Type I audit firm engagement (`~A\$8.5K`). *(Must be completed — not merely engaged — before scaling cold enterprise outbound per the `0/20` panel finding.)*
3. **B2B Enterprise MSA, Liability-Cap Schedules, ANZ/GCC/EU DPAs & ASIC/Trademark Filings — `A\$6,000.00` (Estimate):** Includes `A\$47` ASIC business name + IP Australia trademark filing (`A\$250–A\$400/class`) + commercial IT counsel review.
4. **Regulated Mid-Market ABM List, Outbound Tooling & Live Diagnostic Demo — `A\$4,500.00` (Estimate).**
5. **Phase 1B Ingestion & v2 Core Build OVHcloud Compute — `A\$3,500.00` (OVHcloud Rate Card Estimate).**
