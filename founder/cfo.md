# Unit economics: Graphlode v5.0 (Huginn Pty Ltd — Sovereign Executable Company Brain Platform)

## CFO's Note (Bottom-Up Audit & Panel Ramp Sanity Check)

* **Unit Convention & Tax Basis:** In [numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json), `days_per_month = 1` and `unit = "active enterprise subscription-month"`, so every `"a day"` figure in `unit_economics.py` below equals **active paying enterprise subscriptions billed per month**. All amounts are in **AUD before tax** (`+10%` AU GST, `+5%` UAE VAT, `+15%` KSA VAT, or `+20%` UK VAT added on customer invoices). Every input traces to [cfo-sources.md](file:///home/ubuntu/graphlode/founder/cfo-sources.md).
* **The Margin (`72.8%` Contribution; `47.6%` Net Operating Margin at Plan):**
  * Each active enterprise subscription-month averages **A\$6,525.00** blended ARPU (`A\$5,450` weighted core software across `15%` `A\$3.5K` / `70%` `A\$5K` / `15%` `A\$9.5K`, plus `30%` attach of `+A\$1,500/mo` OVH GPU enclave and `25%` attach of `A\$7,500/qtr` [`A\$2,500/mo` eq.] Quarterly Model Evolution).
  * After **A\$1,776.50** in stressed variable costs (infra `A\$192.60`, quarterly replay/sign-off `A\$265.00`, stressed `24-hr × 1.50` diagnostic onboarding + `3.5 hr/mo` support `A\$825.00`, `15%` guarantee reserve `A\$162.50`, partner co-sell + FX `A\$331.40`), each account contributes **A\$4,748.50/month (`72.8%`)**.
  * Against **A\$23,000/month** lean fixed overhead, **operating break-even is `4.84 → 5` active enterprises** (reached in Month 7), scaling to **`48%` (`47.6%`) net operating margin** at `14` accounts (`A\$91,350/mo` MRR / `A\$1.10M` exit ARR).
* **The Line to Watch & Critical Ramp Sanity Check (`Volume -20%` Swings Year 1 Negative; Panel Returned `0%` Cold Buy Rate):**
  * **Monthly ramp (`ramp_per_day`)** moves profit more than any other input: a `Volume -20%` shock swings Year-1 operating profit by **`-A\$64,580`** (`+A\$46,898 → -A\$17,682`), whereas `Unit costs +15%` still leaves `+A\$28,778` operating profit.
  * **Brutally Honest Panel Sanity Check:** Our 20-buyer cold consumer panel ([results.md](file:///home/ubuntu/graphlode/founder/panel/results.md)) returned **`0 buy · 20 pass (0%)`** — every buyer passed on `trust` because regulated enterprises will not be cold "Customer Zero" without completed SOC 2 + CREST reports and `1–2` live references. **Therefore, the `[0, 0, 1, 2, 3, 4, 6, 7, 9, 10, 12, 14]` ramp ONLY holds if Months 1–2 complete Phase 1B + CREST + SOC 2 Type I and close `1–2` Founding Design Partners via warm founder/network doors at `A\$0` upfront fee.** Without that cold-start bridge, Month-3–6 revenue drops toward `A\$0`.
* **Cash Needed & Startup Payback Flag (`A\$139,015` Peak Cash; Payback Misses Month 12 by `-A\$1,602`):**
  * With `A\$48,500` startup capital (`A\$18.5K` CREST pen-test, `A\$16K` SOC 2 Type I, `A\$6K` legal/IP, `A\$4.5K` ABM/demo, `A\$3.5K` Phase 1B GPU/build) and `0` paying customers in Months 1–2, cumulative cash troughs at **`-A\$139,015` in Month 6**.
  * Year-1 operating profit (`+A\$46,898`) misses full startup payback in Month 12 by **`-A\$1,602`** (recovering in **Month 13**). Note also that pure Core at `A\$5,000/mo` with `0%` tier/upsell blend loses `-A\$56,802` in Year 1 (`--price 5000`), confirming that either the `A\$6,000/mo` price test, multi-department tiers, or Slow-Loop attach is financially required.
* **Three Quantified Ways to Improve Margin & Pull Payback Inside Year 1 (Verified via `unit_economics.py`):**
  1. **Automate Phase 1B Ingestion & First-Party Connectors (`-40%` on onboarding/support labor, `A\$825 → A\$495/mo`):** Lifts contribution to **`A\$5,078.50/mo` (`77.8%`)**, raises plan margin `47.6% → 52.7%`, cuts break-even to **`4.53` (`5`) accounts**, lifts Year-1 operating profit by **`+A\$22,440` (`A\$69,338`)**, pulls full startup payback to **Month 12 (`+A\$20,838` net)**, and lowers cash needed to `A\$135,715`.
  2. **Validate Core Anchor at `A\$6,000/mo` (`+A\$700` blended ARPU → `A\$7,225/mo`, well below the `A\$9,982.50` re-test `PME`):** Lifts contribution to **`A\$5,448.50/mo` (`75.4%`)**, raises plan margin to **`52.7%`**, drops break-even to **`4.22` (`5`) accounts**, doubles Year-1 operating profit to **`A\$94,498` (`+A\$47,600`)**, achieves **Month-12 payback (`+A\$45,998` net)**, and cuts peak cash needed to `A\$132,015`.
  3. **Lift Post-Day-90 Quarterly Model Evolution Attach from `25% → 50%` (`ARPU A\$7,150/mo`, variable `A\$1,866.50/mo`):** Lifts contribution to **`A\$5,283.50/mo` (`73.9%`)**, raises plan margin to **`50.9%`**, lifts Year-1 operating profit by **`+A\$36,380` (`A\$83,278`)**, pulls startup payback to **Month 12 (`+A\$34,778` net)**, and trims peak cash needed to `A\$133,665`.
* **Verification Against `founder/board.md` Financial Conditions:**
  * *Cold CAC & unit economics modeled:* Met (`A\$7,943` fully-loaded cold CAC, `1.7-month` contribution payback once trust gate clears).
  * *SOC 2 & CREST capital funded:* Met (`A\$34,500` inside `A\$48,500` startup + `A\$3,400/mo` ongoing observation & `A\$10M` Cyber/PI cover), **provided the founder has `>= A\$145K–A\$165K` runway (or YC/pre-seed funding) before committing fixed burn**.
  * *Not yet met:* Startup payback (`Month 13`) and real-world cold demand (`0/20` panel pass until certifications + `1–2` warm references exist).
* *Disclaimer:* This model is operational unit-economics projection, not financial, tax, or legal advice. Have a qualified Australian accountant review Huginn Pty Ltd's GST/VAT treatment, R&D Tax Incentive eligibility, contractor/payroll structure, and tax obligations before committing capital.

---

Every number below comes from the input file. Nothing is looked up or guessed.

## One active enterprise subscription-month

| line | per active enterprise subscription-month |
| --- | ---: |
| Price | \$6,525.00 |
| Weighted sovereign infra COGS (30% OVH warm-L4 GPU + VPS enclave @ A\$600/mo; 70% BYO-VPC artifact registry @ A\$18/mo) | -\$192.60 |
| Quarterly Model Evolution replay compute & engineer sign-off (25% attach @ A\$360/mo) + core replay CI amortization (A\$175/mo) | -\$265.00 |
| Stressed 14-day diagnostic & onboarding labor (24 hrs x 1.50 ratio @ A\$150/hr over 18m) + 3.5 hrs/mo connector/rule support | -\$825.00 |
| Risk-reversed diagnostic & 90-day guarantee reserve (stressed 15% claim rate amortized over 18m) | -\$162.50 |
| ERP/SI co-sell referral commission (15% on 30% partner-sourced deals) + B2B payment/FX fees | -\$331.40 |
| **Contribution** (what each active enterprise subscription-month leaves to pay the fixed costs) | **\$4,748.50** (73%) |

## The margin that matters

Fixed costs: \$23,000 a month (Founder living draw (A\$8.5K/mo) + H2-averaged fractional ingestion/connector engineering (A\$3.0K/mo) \$11,500, Cold regulated enterprise outbound GTM, ABM data, CISO/COO briefings & benchmark distribution \$5,500, SOC 2 Type II continuous audit observation, annual CREST re-test amortization & A\$10M Cyber/Tech PI insurance \$3,400, Central R&D Foundry OVHcloud infrastructure (L4/H100 burst evals, CI/CD, SBOM signing) \$1,600, Corporate accounting, tax, legal & ASIC compliance (Huginn Pty Ltd) \$1,000).

- **Break-even: 5 active enterprise subscription-months a day.** Below that you lose money every month.
- **Profit margin at your plan** (14 a day): **48%** of every sale, after every cost.
- Capacity: 25 a day.

## Year 1, month by month

| month | active enterprise subscription-months a day | revenue | profit | cumulative (after \$48,500 startup) |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 0 | \$0 | -\$23,000 | -\$71,500 |
| 2 | 0 | \$0 | -\$23,000 | -\$94,500 |
| 3 | 1 | \$6,525 | -\$18,252 | -\$112,752 |
| 4 | 2 | \$13,050 | -\$13,503 | -\$126,254 |
| 5 | 3 | \$19,575 | -\$8,754 | -\$135,009 |
| 6 | 4 | \$26,100 | -\$4,006 | -\$139,015 |
| 7 | 6 | \$39,150 | \$5,491 | -\$133,524 |
| 8 | 7 | \$45,675 | \$10,240 | -\$123,284 |
| 9 | 9 | \$58,725 | \$19,736 | -\$103,548 |
| 10 | 10 | \$65,250 | \$24,485 | -\$79,063 |
| 11 | 12 | \$78,300 | \$33,982 | -\$45,081 |
| 12 | 14 | \$91,350 | \$43,479 | -\$1,602 |

- **Year 1 operating profit: \$46,898** on \$443,700 of revenue.
- After the \$48,500 startup spend: -\$1,602.
- Startup money earned back: not within year 1.
- Cash you need before it pays for itself: **\$139,015**.

## What if

| scenario | margin at plan | break-even a day | year 1 profit |
| --- | ---: | ---: | ---: |
| Base plan | 48% | 5 | \$46,898 |
| Price -10% | 42% | 6 | \$2,528 |
| Volume -20% | 41% | 5 | -\$17,682 |
| Unit costs +15% | 44% | 6 | \$28,778 |

## Red flags

- The startup spend is not earned back within year 1.
