# CFO Note & Unit Economics — Graphlode `v2.2.0` (Huginn Pty Ltd)

* **Revenue & Tax Basis:** All figures are **AUD before tax** (`+10%` AU GST or `+15%` NZ GST added on applicable ANZ invoices). Line-item sources live in [cfo-sources.md](file:///home/ubuntu/graphlode/founder/cfo-sources.md).
* **Disclaimer:** Not financial, tax, or legal advice; an Australian chartered accountant and commercial counsel should check corporate structure, GST/R&D tax-incentive treatment, superannuation/contractor rules, and MSA liability caps before money moves.

### CFO Summary Note
- **The Margin:** At the **`A\$6,500.00/month`** Turnkey Sovereign Assured Plant anchor (`A\$1,645.00/mo` variable COGS), each active plant leaves **`A\$4,855.00/month` (`75%` contribution margin)** to cover `A\$20,500/month` fixed overhead. Break-even is **`5` active plants**, and net operating margin at the `14`-plant Year-1 exit plan is **`52%`** (`+A\$84,140` Year-1 operating profit on `A\$442,000` revenue; **`+A\$39,140` net positive after the `A\$45,000` startup budget**, earning back startup capital in **Month 12** with **`0` CFO red flags**).
- **The Line to Watch (Ramp Volume):** Year-1 onboarding velocity moves profit more than any unit-cost swing: a **`-20%` volume slip** drops Year-1 operating profit by **`-A\$66,028`** (`A\$84,140 -> A\$18,112`, though still profitable!), whereas a `+15%` unit-cost jump reduces profit by only `-A\$16,779` (`-> A\$67,361`) and a `-10%` price drop (`A\$5,850/mo`) still yields `+A\$39,940`. Keeping Day-1 onboarding standardized on first-party `Odoo` + `1` legacy ANZ ERP exporter (`<= 16 hrs/diagnostic`) is what protects that ramp.
- **Cash Needed Before Self-Funding:** **`A\$119,450`** peak cumulative cash trough (hit in Month 6 at `4` active plants, covering `A\$45,000` pre-launch `CREST` + `ISO 13485`/Annex 11 `CSV` + `DISP` hardening + Months 1–6 operating ramp; Month 7 flips cash-flow positive at `+A\$8,630/mo`).
- **Three Verified Ways to Improve Margin & Cash (Tool-Checked via `unit_economics.py`):**
  1. **Land `~20%` Multi-Plant Enterprise Mix (`Rung 3` @ `A\$11,500/mo`), Lifting Blended ARPU from `A\$6,500 -> A\$7,000/mo`:** Raises plan operating margin from **`52% -> 56%`**, cuts break-even from **`5 -> 4` plants**, boosts Year-1 operating profit by **`+A\$34,000` (`A\$84,140 -> A\$118,140`)**, and pulls startup payback forward to **Month 11** (`peak cash drops to A\$115,370`).
  2. **Split-Test Rung 1 BYO Air-Gapped Price at `A\$5,500/mo` vs. `A\$5,000/mo` (`100%` Unstrained on Both):** Even in a worst-case `100%`-BYO customer mix, moving from `A\$5,000 -> A\$5,500/mo` flips Year-1 operating profit by **`+A\$34,000` (`-A\$17,860 -> +A\$16,140`)** and cuts pure-BYO break-even from **`7 -> 6` plants**.
  3. **Offer `A\$49,500/yr` Annual Prepay on Rung 1 (Below `P018`'s `A\$50K` Capex Committee Threshold):** Converting just `2` early BYO plants to upfront annual prepay injects `A\$99,000` of non-dilutive working capital in H1, cutting external peak cash requirement from `A\$119,450` to **`<A\$35,000`**.
- **Board Financial Conditions Check ([board.md](file:///home/ubuntu/graphlode/founder/board.md) Conditions #3 & #4):** **MET.** Diagnostic delivery is capped at `16 hrs` (`<= 25 hrs` board limit) via single-ERP focus, the `A\$18,500` `CREST` pen-test + `A\$9,500` `ISO 13485`/Annex 11 `CSV` pack + `A\$8,500` `DISP` hardening are fully funded upfront inside the `A\$45,000` startup budget, CAC payback is **`1.3 months` (`<12 months` board limit)**, and single-site all-in pricing (`A\$6,500/mo`) stays inside `PME` (`A\$7,990.50/mo`) while hitting Month-12 startup payback.

---

# Unit economics: Graphlode v2.2.0 (Huginn Pty Ltd — Sovereign Whole-Company Action Layer for Regulated Manufacturing)

Every number below comes from the input file (`unit_economics.py founder/numbers.json`). Nothing is looked up or guessed.

## One active plant subscription-month

| line | per active plant subscription-month |
| --- | ---: |
| Price | A\$6,500.00 |
| Weighted sovereign GPU & enclave COGS (60% dedicated OVHcloud Sydney L4-90 24GB enclave @ A\$580/mo; 40% BYO air-gapped registry @ A\$18/mo) | -A\$355.20 |
| Day-1 Bootstrap OPD burst (~A\$38 amortized) + Change-Control-gated Harness2/OPD refresh & engineer sign-off (A\$215/mo) | -A\$217.10 |
| Standardized single-ERP onboarding (16 hrs x 1.25 diagnostic-to-convert ratio @ A\$150/hr over 18m) + 3 hrs/mo plant rule/connector support | -A\$616.70 |
| Pay-on-Day-14-signoff diagnostic uncollected burst/compute reserve (20% non-convert rate @ A\$450 direct cost over 18m) + SLA reserve | -A\$95.00 |
| ANZ Odoo / ERP SI & QA-consultant referral commission (15% on 35% partner-sourced deals @ A\$6,500) + B2B invoicing/payment fees | -A\$361.00 |
| **Contribution** (what each active plant subscription-month leaves to pay the fixed costs) | **A\$4,855.00** (`75%`) |

## The margin that matters

Fixed costs: `A\$20,500` a month (Founder living draw (`A\$8.5K/mo`) + H2-averaged fractional ERP connector & QA validation specialist (`A\$2.5K/mo`) `A\$11,000`, ANZ regulated manufacturing GTM `A\$4,500`, DISP / Essential Eight security maintenance, annual CREST re-test reserve & `A\$10M` Cyber / Tech PI insurance `A\$2,800`, Central R&D Foundry ephemeral GPU bursts `A\$1,200`, Corporate accounting, tax, legal & ASIC compliance `A\$1,000`).

- **Break-even: `5` active plant subscription-months.** Below that you lose money every month.
- **Profit margin at your plan** (`14` active plants): **`52%`** of every sale, after every cost.
- Capacity: `25` active plants.

## Year 1, month by month

| month | active plants | revenue | profit | cumulative (after A\$45,000 startup) |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 0 | A\$0 | -A\$20,500 | -A\$65,500 |
| 2 | 0 | A\$0 | -A\$20,500 | -A\$86,000 |
| 3 | 1 | A\$6,500 | -A\$15,645 | -A\$101,645 |
| 4 | 2 | A\$13,000 | -A\$10,790 | -A\$112,435 |
| 5 | 3 | A\$19,500 | -A\$5,935 | -A\$118,370 |
| 6 | 4 | A\$26,000 | -A\$1,080 | -A\$119,450 |
| 7 | 6 | A\$39,000 | A\$8,630 | -A\$110,820 |
| 8 | 7 | A\$45,500 | A\$13,485 | -A\$97,335 |
| 9 | 9 | A\$58,500 | A\$23,195 | -A\$74,140 |
| 10 | 10 | A\$65,000 | A\$28,050 | -A\$46,090 |
| 11 | 12 | A\$78,000 | A\$37,760 | -A\$8,330 |
| 12 | 14 | A\$91,000 | A\$47,470 | A\$39,140 |

- **Year 1 operating profit: `A\$84,140`** on `A\$442,000` of revenue.
- After the `A\$45,000` startup spend: **`A\$39,140`**.
- Startup money earned back: **Month 12**.
- Cash you need before it pays for itself: **`A\$119,450`**.

## What if

| scenario | margin at plan | break-even plants | year 1 profit |
| --- | ---: | ---: | ---: |
| Base plan | 52% | 5 | A\$84,140 |
| Price -10% | 47% | 5 | A\$39,940 |
| Volume -20% | 47% | 5 | A\$18,112 |
| Unit costs +15% | 48% | 5 | A\$67,361 |

No red flags in these numbers. They are only as good as the inputs: check every cost against a real quote.
