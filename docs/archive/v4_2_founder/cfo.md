# Unit economics: Graphlode v4.2 (Huginn Pty Ltd — Sovereign Air-Gapped MSP SLA, Runbook & AYCE Margin Brain)

## CFO's Note (Bottom-Up Audit Summary)

* **Unit Convention & Tax Basis:** In [numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json), `days_per_month` is set to `1` and `unit` is `"active MSP subscription-month"`, so `"active MSP subscription-months a day"` in `unit_economics.py`'s output table equals **exact active paying MSP subscriptions billed each month**. All figures are in **AUD before tax** (`+10%` AU GST, `+5%` UAE VAT, `+15%` KSA VAT, or `+20%` UK VAT added on customer invoices as applicable). Every input is documented in [cfo-sources.md](file:///home/ubuntu/graphlode/founder/cfo-sources.md).
* **The Margin (`76.5%` Fully-Loaded Contribution; `91.2%` Pure Software+Infra Gross Margin; `42.6%` Net Operating Margin at Plan):**
  * Each active MSP subscription-month earns **A\$5,700.00** blended ARPU (`A\$5,175.00` weighted software base across `20%` Tier 1 `A\$2,500`, `65%` Tier 2 `A\$5,000`, and `15%` Tier 3 `A\$9,500`, plus `35%` attach of the `+A\$1,500.00/mo` Turnkey Dedicated OVHcloud Warm-GPU Enclave add-on).
  * After **A\$1,342.00** in stressed variable costs—weighted sovereign infra (`A\$221.70`, reflecting `A\$600/mo` OVH Sydney/EU warm-`L4` GPU + VPS COGS on hosted enclaves vs. `A\$18/mo` on BYO air-gapped VPCs), burst `L40S` PoV/QLoRA compute (`A\$28.30`), **stressed `18-hr × 1.35 PoV ratio` dirty-MSA/`x_studio_*` onboarding + `3 hrs/mo` support at `A\$145/hr` (`A\$630.75`)**, a **stressed `15%` 90-day guarantee reserve (`A\$85.00`)**, and **`15%` Odoo/Halo partner co-sell commissions on `40%` of deals + payment fees (`A\$376.25`)**—each customer leaves **A\$4,358.00/month (`76.5%`)** to cover fixed overhead.
  * **Deployment Split Check:** A pure **Tier-2 BYO Air-Gapped VPC customer (`A\$5,000/mo`, `A\$18/mo` infra COGS)** contributes **A\$3,861.70/mo (`77.2%`)**; a **Tier-2 Hosted OVH Warm-GPU Enclave customer (`A\$6,500/mo`, `A\$600/mo` infra COGS)** contributes **A\$4,779.70/mo (`73.5%`, generating `+A\$900/mo` gross profit on the `+A\$1,500/mo` infra add-on)**.
  * Against **A\$27,000/mo** fixed overhead, **operating break-even is `6.20` $\rightarrow$ `7` active MSPs** (reached in **Month 7**), expanding to a **`43%` (`42.6%`) net operating profit margin** (`A\$34,012/mo` net profit) at the Month-12 exit rate of **`14` active MSPs** (`A\$79,800/mo` MRR / `A\$957,600` exit ARR).
* **The Line to Watch (Cold Customer `#3–#14` Ramp Velocity):**
  * The single assumption that moves Year-1 cash and profit most is **monthly customer ramp (`ramp_per_day`)**. In `unit_economics.py`'s sensitivity table below, a **`Volume -20%` shock** (`11.2` exit MSPs instead of `14`) swings Year-1 operating profit by **`-A\$74,086`** (from `+A\$46,430` to `-A\$27,656`), whereas **`Unit costs +15%`** still leaves **`+A\$29,320`** Year-1 operating profit (`39%` plan margin, break-even unchanged at `7` MSPs). Keeping PoV conversion tight via the Zero-GPU Disconnected Staging-Box PoV (`<4-hr` ingest, `<90-min` Top-15 ruleset sign-off) and activating Phase-1B `adapter_halopsa` in Month 6–7 protects the ramp.
* **Cash Needed, Startup Payback & Cold CAC (`A\$112,124` Peak Cash Requirement):**
  * Including **A\$46,000** in upfront pre-launch capital (`A\$18,500` third-party CREST pen-test, `A\$16,000` SOC 2 readiness + auditor deposit, `A\$5,200` B2B MSA/DPAs/ASIC, `A\$3,500` ABM dataset, `A\$2,800` Sprint 1–3 OVH GPU build), cumulative cash troughs in **Month 6 at `-A\$112,124`**—the exact working capital needed before Graphlode pays for itself—and **earns back 100% of the `A\$46,000` startup spend inside Year 1 (`Month 12`, `+A\$430` cumulative)**.
  * **Cold Customer `#3–#14` CAC:** Fully-loaded Cold CAC (combining `A\$78,000/yr` fixed GTM, Year-1 partner commissions, and non-converted PoV labor across `12` net cold wins after warm Partners `#1–#2`) is **`A\$11,930` per landed MSP** (`A\$6,500` direct cash GTM ex-commission), paying back in **`2.7 months`** of contribution.
* **Three Quantified Ways to Improve Margin & Cash (Tested via `unit_economics.py`):**
  1. **Standardize Dirty-MSA OCR & `adapter_halopsa` Onboarding (`-40%` on onboarding/support labor line, from `A\$630.75` $\rightarrow$ `A\$378.45/mo`):** Lifts unit contribution to **`A\$4,610.30/mo` (`80.9%`)**, raises net margin at `14` MSPs from `42.6%` $\rightarrow$ **`47.0%`**, lowers break-even to **`5.86` (`6`) MSPs**, and increases Year-1 operating profit by **`+A\$21,446` (`A\$67,876`)**.
  2. **Lift Optional `+A\$1,500/mo` Turnkey OVH Warm-GPU Enclave Attach from `35%` $\rightarrow$ `55%` across ANZ & UK/EU (`ARPU` `A\$5,700` $\rightarrow$ `A\$6,000/mo`; weighted infra COGS `A\$221.70` $\rightarrow$ `A\$338.10/mo`):** Raises unit contribution by `+A\$183.60/mo` to **`A\$4,541.60/mo`**, lowers break-even to **`5.95` (`6`) MSPs**, cuts peak cash needed to **`A\$108,334`**, and lifts Year-1 operating profit by **`+A\$15,606` (`A\$62,036`)**.
  3. **Accelerate Phase-1B HaloPSA UK/ANZ Partner Co-Sell (`Volume +20%` $\rightarrow$ `16.8` exit MSPs within the `2–3` PoVs/mo capacity cap):** Lifts net operating margin at plan from `42.6%` $\rightarrow$ **`48.3%`**, pulls full startup payback forward to **Month 11**, cuts peak cash needed by **`-A\$14,798` (`A\$97,326`)**, and more than doubles Year-1 operating profit to **`A\$120,516` (`+A\$74,086`)**.
* **Verification Against `founder/board.md` Financial Conditions:**
  * *Warm-GPU compute & BYO-VPC margin clarity:* Met—BYO-VPC (`A\$18/mo` COGS) and `+A\$1,500/mo` OVH warm-GPU enclave (`A\$600/mo` COGS) are priced and costed transparently with zero negative-margin leakage.
  * *Capped guarantee exposure:* Met—soft MTTR and paper QBR credits are removed from the hurdle, uncapped free extensions are replaced by a `60-day` extension or `100%` pilot refund cap, and even a stressed `15%` claim rate costs only `A\$85/mo` (`1.5%` of ARPU).
  * *Stressed dirty-MSA / custom-schema onboarding & Pre-SOC-2 CISO assurance budgeted:* Met—`18 hrs × 1.35` PoV labor (`A\$145/hr`), `A\$18,500` CREST pen-test, `A\$16,000` SOC 2 kickoff, and `A\$3,400/mo` ongoing SOC 2 + `A\$10M` PI/Cyber insurance are all fully funded inside Year-1 payback.
* *Disclaimer:* This model is operational unit-economics analysis, not financial, tax, or legal advice. Have a qualified Australian accountant review Huginn Pty Ltd's GST/VAT treatment, R&D Tax Incentive eligibility, contractor/payroll structure, and cross-border withholding rules before moving funds.

---

Every number below comes from the input file. Nothing is looked up or guessed.

## One active MSP subscription-month

| line | per active MSP subscription-month |
| --- | ---: |
| Price | \$5,700.00 |
| Weighted sovereign infra COGS (35% OVH warm-L4 GPU + VPS enclave @ A\$600/mo; 65% BYO-VPC artifact registry @ A\$18/mo) | -\$221.70 |
| Burst PoV 90-day replay & quarterly Stage-B QLoRA distillation GPU compute (OVH L40S amortized) | -\$28.30 |
| Stressed dirty-MSA / x_studio_* onboarding (18 hrs x 1.35 PoV ratio @ A\$145/hr over 18m) + 3 hrs/mo support | -\$630.75 |
| 90-Day 3x Hard-Recovery Guarantee reserve (stressed 15% claim rate across 60-day extension / 100% pilot refund) | -\$85.00 |
| Odoo / Halo partner co-sell referral share (15% on 40% partner-sourced deals) + B2B payment/FX fees | -\$376.25 |
| **Contribution** (what each active MSP subscription-month leaves to pay the fixed costs) | **\$4,358.00** (76%) |

## The margin that matters

Fixed costs: \$27,000 a month (Founder living draw (A\$9.5K/mo) + fractional implementation/adapter engineering capacity (A\$5.0K/mo) \$14,500, Cold Customer #3-#100 outbound GTM, ABM datasets & regional MSP/Odoo partner events (ANZ, GCC, UK/EU) \$6,500, SOC 2 Type II continuous audit observation, annual CREST re-test amortization & A\$10M Cyber/Tech PI insurance \$3,400, Central Stage-A OVHcloud R&D Foundry (private vRack core + synthetic chaos / CI regression GPUs) \$1,600, Corporate accounting, tax, legal & ASIC compliance (Huginn Pty Ltd) \$1,000).

- **Break-even: 7 active MSP subscription-months a day.** Below that you lose money every month.
- **Profit margin at your plan** (14 a day): **43%** of every sale, after every cost.
- Capacity: 30 a day.

## Year 1, month by month

| month | active MSP subscription-months a day | revenue | profit | cumulative (after \$46,000 startup) |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 2 | \$11,400 | -\$18,284 | -\$64,284 |
| 2 | 2 | \$11,400 | -\$18,284 | -\$82,568 |
| 3 | 3 | \$17,100 | -\$13,926 | -\$96,494 |
| 4 | 4 | \$22,800 | -\$9,568 | -\$106,062 |
| 5 | 5 | \$28,500 | -\$5,210 | -\$111,272 |
| 6 | 6 | \$34,200 | -\$852 | -\$112,124 |
| 7 | 7 | \$39,900 | \$3,506 | -\$108,618 |
| 8 | 8 | \$45,600 | \$7,864 | -\$100,754 |
| 9 | 10 | \$57,000 | \$16,580 | -\$84,174 |
| 10 | 11 | \$62,700 | \$20,938 | -\$63,236 |
| 11 | 13 | \$74,100 | \$29,654 | -\$33,582 |
| 12 | 14 | \$79,800 | \$34,012 | \$430 |

- **Year 1 operating profit: \$46,430** on \$484,500 of revenue.
- After the \$46,000 startup spend: \$430.
- Startup money earned back: month 12.
- Cash you need before it pays for itself: **\$112,124**.

## What if

| scenario | margin at plan | break-even a day | year 1 profit |
| --- | ---: | ---: | ---: |
| Base plan | 43% | 7 | \$46,430 |
| Price -10% | 36% | 8 | -\$2,020 |
| Volume -20% | 34% | 7 | -\$27,656 |
| Unit costs +15% | 39% | 7 | \$29,320 |

No red flags in these numbers. They are only as good as the inputs: check every cost against a real quote.
