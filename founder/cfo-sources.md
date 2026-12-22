# CFO Input Audit & Line-Item Sources — Graphlode `v2.2.0` (`numbers.json`)

Every figure in [numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json) and [cfo.md](file:///home/ubuntu/graphlode/founder/cfo.md) traces to a public vendor rate card, the 20-buyer ANZ Regulated Manufacturing panel ([results.md](file:///home/ubuntu/graphlode/founder/panel/results.md), [pricing-curve.md](file:///home/ubuntu/graphlode/founder/pricing-curve.md)), or an explicitly labeled engineering/market estimate below. All amounts are **AUD before tax** (`+10%` AU GST or `+15%` NZ GST added where applicable; `1 USD ≈ 1.54 AUD`, `1 EUR ≈ 1.65 AUD`).

*(Not financial, tax, or legal advice; an Australian chartered accountant and commercial counsel should verify corporate structure, GST/R&D tax-incentive treatment, payroll/superannuation, and MSA liability caps before capital moves.)*

---

## 1. Unit Definition & Blended Monthly Price (`A\$6,500.00 / active plant subscription-month`)

* **Unit Convention:** `days_per_month = 1` and `unit = "active plant subscription-month"`, so `per_day` in `unit_economics.py` equals **exact active paying manufacturing plants billed each month**.
* **Price Anchor & Conservative Mix (`A\$6,500.00/mo` — Grounded in [pricing.md](file:///home/ubuntu/graphlode/founder/pricing.md) & [pricing-curve.md](file:///home/ubuntu/graphlode/founder/pricing-curve.md)):**
  * Matches **Rung 2 (Main Anchor) — Turnkey Sovereign Assured Plant (`A\$6,500.00/mo`)** directly, and sits conservatively *below* the `35% / 50% / 15%` 3-rung blended ARPU (`35%` Rung 1 BYO Air-Gapped @ `A\$5,000` + `50%` Rung 2 Turnkey Sovereign Assured @ `A\$6,500` + `15%` Rung 3 Multi-Plant @ `A\$11,500` = `A\$6,725/mo`; even at `40% / 50% / 10%`, blended ARPU is `A\$6,400/mo` plus occasional `A\$5,000` a-la-carte Change-Control releases on Rung 1 `≈ A\$6,500/mo`).
  * Sits **`100.0%` inside the 20-buyer Van Westendorp acceptable range (`A\$2,010.00` to `A\$7,990.50/mo`)** right on the exact `median getting expensive` point (`A\$6,500.00/mo`).

---

## 2. Variable Costs per Active Plant Subscription-Month (`A\$1,645.00/mo` Total)

1. **Weighted Sovereign GPU & Enclave COGS — `A\$355.20/mo` (OVHcloud Public Rate Card + 60/40 Hosted Mix Estimate):**
   * *Hosted Single-Tenant OVHcloud Sydney `24 GB` `L4` Enclave (`A\$580.00/mo` COGS):* Dedicated single-tenant app/PG17 VM + `vRack` + encrypted backups (`~A\$105/mo`) + warm-shift `NVIDIA L4 24 GB` (`vLLM --enable-lora` running `Qwen3.5-9B` Multi-LoRA across ANZ business/shift hours `~255 hrs/mo` @ `~€0.80–€0.85/hr` [`~A\$1.35–A\$1.40/hr`] + NVMe model volume `~A\$475/mo`). Source: [OVHcloud Public Cloud GPU Pricing](https://www.ovhcloud.com/en-au/public-cloud/prices/).
   * *BYO Air-Gapped On-Prem Plant (`A\$18.00/mo`):* Signed OCI container registry, SBOM attestation signing, offline release bundle distribution.
   * *Weighted (`60%` Rung 2/3 hosted enclave, `40%` Rung 1 BYO air-gapped):* `(0.60 × 580) + (0.40 × 18) = A\$348.00 + A\$7.20 =` **`A\$355.20/mo`**.
2. **Day-1 Historical Bootstrap OPD Burst + Scheduled Change-Control `Harness²`/OPD Calibration — `A\$217.10/mo` (Measured H200/H100 Compute + Engineering Estimate):**
   * *Day-1 Bootstrap OPD (`~A\$2.10/mo` amortized):* One-time `~1–1.5 hr` isolated single-tenant H100/H200 burst running `synthesize_historical_tasks.py` + `train_opd_reverse_kl.py` + `certify.py` (`~A\$38` direct GPU spend ÷ `18` months = `A\$2.11/mo`, grounded in our measured Study B H200 run rates).
   * *Scheduled Change-Control `Harness²` & `Rollout OPD` Refresh (`A\$215.00/mo`):* Automated `evolve_domain_skills.py` + `train_opd_reverse_kl.py` + `certify.py` burst (`~A\$75/release`) + `3.8` senior engineer QA Change-Control delta review hours @ `A\$150/hr` (`A\$570/release`) = `A\$645/release` × average `4` releases/yr across hosted/enterprise plants (`~A\$215.00/mo` blended).
3. **Standardized Single-ERP Onboarding & Monthly Plant Support — `A\$616.70/mo` (Engineering Labor Estimate):**
   * Focusing Day 1 on first-party `Odoo Enterprise` (`ExternalOdooAdapter`) plus **one** standardized legacy ANZ ERP exporter reduces per-diagnostic founder/engineer hours to **`16 hrs`** (`× 1.25` diagnostic-to-paid conversion ratio = `20 hrs` per landed plant @ `A\$150/hr` = `A\$3,000` ÷ `18` months = `A\$166.67/mo`) + **`3.0 hrs/mo`** ongoing plant rule/connector support @ `A\$150/hr` (`A\$450.00/mo`) = **`A\$616.70/mo`**.
4. **Pay-on-Day-14-Sign-Off Diagnostic Uncollected Compute & SLA Reserve — `A\$95.00/mo` (Conservative Actuarial Reserve):**
   * Under the Founding Cohort pay-in-arrears structure, `20%` non-converting diagnostics incur `~A\$450` uncollected direct burst/enclave staging cost (`A\$90` ÷ `18`m) plus a conservative SLA credit reserve = **`A\$95.00/mo`**.
5. **ANZ Odoo / ERP SI & QA-Consultant Referral Commission + Payment Fees — `A\$361.00/mo` (Channel Policy Estimate):**
   * `15%` Year-1 referral commission on `35%` partner-sourced deals (`0.35 × 0.15 × A\$6,500 = A\$341.25/mo`) + `0.30%` B2B bank-transfer/invoicing/FX processing (`A\$19.75/mo`) = **`A\$361.00/mo`**.

---

## 3. Fixed Monthly Operating Costs (`A\$20,500.00/mo`) & Year-1 Ramp Sanity Check

1. **Founder Living Draw (`A\$8,500/mo`) + H2-Averaged Fractional ERP Connector & QA Validation Specialist (`A\$2,500/mo`) — `A\$11,000.00/mo` (Estimate):** Keeps Months 1–5 burn lean while bringing in specialist ANZ `ISO 13485`/`Annex 11` validation & ERP schema bandwidth as active plants pass `5`.
2. **ANZ Regulated Manufacturing GTM (`ARTG`/`TBS`/`AIDN` Outbound, Odoo/ERP Partner Co-Marketing, AusMedtech Briefings) — `A\$4,500.00/mo` (`A\$54,000/yr`, Estimate):**
   * **Implied Fully-Loaded ANZ Plant CAC (`14` Year-1 Plants):** `A\$54,000` fixed GTM + `A\$23,205` Year-1 partner commissions (`68` plant-months × `A\$341.25`) + `A\$8,400` non-converted diagnostic labor (`3.5` non-converting diagnostics × `16 hrs × A\$150/hr`) = `A\$85,605 ÷ 14` = **`A\$6,115` fully-loaded CAC** (or **`A\$3,857`** direct cash GTM), paying back in **`1.3 months`** of unit contribution (`A\$4,855/mo`) once the pre-launch `CREST` + `ISO 13485` CSV validation pack removes the `0/20` cold-panel trust gate.
3. **`DISP` / Essential Eight Security Maintenance, Annual `CREST` Re-Test Reserve & `A\$10M` Cyber / Tech PI Insurance — `A\$2,800.00/mo` (ANZ Market Benchmark):** Replaces generic US SaaS Vanta/SOC 2 bloat with what ANZ manufacturing CISOs and `DISP` officers actually demanded on the panel (`CREST` container/enclave re-test reserve + Essential Eight hardening + `A\$10M` Tech PI/Cyber insurance).
4. **Central R&D Foundry Ephemeral GPU Bursts & SBOM Signing — `A\$1,200.00/mo` (Measured RunPod/OVH Burst Rate Estimate).**
5. **Corporate Accounting, Tax, Legal & ASIC Compliance (`Huginn Pty Ltd`) — `A\$1,000.00/mo` (Market Benchmark).**
6. **Ramp Sanity Check Against Panel (`[0, 0, 1, 2, 3, 4, 6, 7, 9, 10, 12, 14]`):** Months 1–2 sit at **`0` paying plants** while the `CREST` pen-test (`A\$18.5K`) and `ISO 13485`/Annex 11 `IQ/OQ` validation pack (`A\$9.5K`) finish—directly honoring the `0/20` cold-panel finding that regulated plants will not onboard until `CREST` + turnkey `CSV` artifacts are in hand. Months 3–6 ramp at `1` net plant/month (`<= 2` diagnostics/month solo ceiling, well below the `25`-plant monthly support capacity).

---

## 4. One-Off Pre-Launch Startup Spend (`A\$45,000.00` Total)

1. **Independent `CREST` Penetration Test (`7`-Package Core Container, `ExternalOdooAdapter` & Sydney `L4` Enclave) — `A\$18,500.00` (ANZ Boutique CREST Quote Benchmark).**
2. **Turnkey `ISO 13485` Clause `4.1.6` & `PIC/S` GMP Annex 11 `IQ/OQ/PQ` + Frozen-Weight Change-Control Template Pack (Reviewed by ANZ QA/CSV Consultant) — `A\$9,500.00` (Specialist QA/RA Consulting Estimate).**
3. **`DISP` Entry-Level & ASD Essential Eight Readiness Hardening + Manufacturing MSA / Liability Schedules — `A\$8,500.00` (Estimate).**
4. **Turnkey Legacy ANZ ERP Read-Only Exporter + Live Write-Gate Connector #2 (`MYOB Acumatica` or `Pronto Xi` Sandbox & Test Harness) — `A\$5,500.00` (Estimate).**
5. **ANZ Regulated Manufacturing ABM Data, Partner Demo Sandbox & Prospective Multi-LoRA Plant SQL Benchmark Burst — `A\$3,000.00` (Estimate).**
