# Board Brief — Graphlode (Second Meeting, 23 Dec 2026)

*Neutral brief for three independent board members. It contains everything a stranger needs; it does not contain an opinion on the idea. Verified facts are separated from assumptions. All prices AUD ex-GST.*

---

## 1. The business

- **Name / entity:** Graphlode, operated by Huginn Pty Ltd (Australia). Solo technical founder. Pre-revenue: `0` paying customers, `0` signed LOIs. Target: YC Spring 2027.
- **One sentence:** An installable control layer that runs inside a regulated manufacturer's own environment, builds one company graph from their ERP, quality system, engineering changes, SOPs and operational email, and blocks any approval, handoff or AI action that breaks a human-approved rule before it commits — with zero cloud data egress.
- **How it works (shipped as `v2.2.0`):**
  1. A read-only extractor pulls historical ERP + QMS + SOP + email data. The system mines the company's actual approval chains, handoffs and stage workflows, and flags where written SOPs contradict real ERP behaviour.
  2. A customer admin reviews and signs off every mined rule in a validation screen before it is enforced.
  3. Approved rules run as deterministic database checks (`<0.02 ms`). A server-side gateway also blocks confidential-data leaks and unauthorised handoffs. Language models (open-weight, run locally) only draft recommendations; they are never the compliance authority. Raw model reasoning is stripped; users and auditors see deterministic line-item diffs and source citations.
  4. Each workflow is certified into one of three autonomy tiers (shadow only / human approves / bounded auto-execute) based on measured safety, utility, false-hold rate and review minutes.
  5. Optionally, a compact model (Qwen3.5-9B) is distilled per customer and run on a single 24 GB GPU.

## 2. Target customer

- **Market:** ANZ midmarket regulated manufacturers, `50–1,000` staff, `A\$30M–A\$500M` revenue.
- **Launch wedge:** `ISO 13485` medical device / diagnostics plants running Odoo Enterprise (the only ERP with a built first-party connector). Then `DISP` / `AS9100D` defence and precision industrial; then `TGA` / `PIC/S` GMP pharma and nutraceuticals.
- **Scope:** whole company, up to `256` governed workflows (Engineering ECO/BOM, Quality CAPA/deviations/holds, Production, Procurement PO/3-way match, Inventory/RMA, Finance AP, Sales quotes, Service, external portals).
- **Buying committee:** COO / Plant Director (economic buyer), Head of QA/RA and CISO (veto holders), CTO / Head of ERP.
- **Public pool sizes (from registries/industry bodies):** `1,430+` DISP members and `~900+` Australian defence-supplying manufacturers (no public DISP roster); `500–850` Australian medtech companies (an estimated `~120–200` commercial-scale makers in the 50–1,000 staff band; searchable on the TGA ARTG); `~81–86` TGA-licensed complementary-medicine sites and `~160–220` total domestic GMP sites (searchable on TGA TBS). Exact count of Odoo-running ISO 13485 plants: **unknown**.

## 3. The offer and prices

- **14-day air-gapped plant diagnostic:** `A\$0` upfront. `A\$7,500` billed in arrears only if Operations and QA both sign off on Day 14 that it proved (1) `0` escaped illegal approvals on `>= 50` real historical cases for `1–2` priority chains, (2) `<1 s` pre-computed hold reviews inside the native ERP approval workflow without ERP kernel edits, (3) a verified 90-day payback. Fee credited 100% to Month 1.
- **Plans** (all include up to 256 workflows, no per-seat or usage meters, month-to-month for first 90 days):
  - Air-Gapped On-Prem Plant Core: `A\$5,000/month` on customer hardware, or `A\$49,500/year` prepaid. Choice of US-origin Gemma 4 or Qwen 3.5 weights.
  - **Turnkey Sovereign Assured Plant (main plan): `A\$6,500/month`** — adds a dedicated single-tenant OVHcloud Sydney 24 GB GPU enclave and scheduled calibration releases gated by the customer's QA change control.
  - Multi-Plant Enterprise: `A\$11,500/month` (2–3 sites).
- **Included:** frozen model weights by default; an ISO 13485 Clause 4.1.6 / PIC/S Annex 11 / AS9100D IQ/OQ and change-control validation binder; a vendor-run read-only extractor targeted at `<4 hours` of customer IT/QA time; open PostgreSQL / Markdown export. Live billing starts only after the customer inspects a completed CREST penetration test and `A\$10M` Tech PI / Cyber certificate. Founding cohort: max 3 plants, through 31 Mar 2027 (founder capacity).
- **Distribution plan:** founder-led outbound from public registries (ARTG, TBS, MTAA, AIDN, state defence directories) plus ANZ Odoo / ERP integrators and QA consultants on 15% referral.

## 4. Unit economics (founder's CFO model — inputs are estimates, not quotes)

- Variable cost `A\$1,645` per plant-month (Sydney GPU enclave weighted `A\$355`, calibration `A\$217`, onboarding/support `A\$617`, diagnostic non-convert reserve `A\$95`, referral + fees `A\$361`). Fixed `A\$20,500/month` (founder draw `A\$8.5K` + fractional specialist `A\$2.5K`, GTM `A\$4.5K`, security/insurance `A\$2.8K`, R&D compute `A\$1.2K`, admin `A\$1K`).
- At `A\$6,500/month`: `75%` contribution (`A\$4,855`), break-even `5` plants, `52%` margin at `14` plants, Year-1 operating profit `A\$84,140`, peak cash need `A\$119,450`, startup `A\$45,000` earned back Month 12. Assumed ramp of active plants by month: `0,0,1,2,3,4,6,7,9,10,12,14`. Volume −20% still yields `A\$18,112` Year-1 profit.
- Founder's own stated constraint: maximum `~2` diagnostics/month solo.

## 5. Competitors (public sources)

| Competitor | What it is | Price signal |
| --- | --- | --- |
| Palantir Foundry + AIP | Ontology + agents, can run air-gapped | `~A\$15K–A\$77K+/month` entry |
| Tulip Interfaces | No-code frontline/shop-floor apps, GxP tier | Quote, per active station |
| MasterControl | Validated GxP eQMS (CAPA, ECO, eBR); cloud SaaS | Quote, top cost tier |
| Celonis | ERP event-log process mining | Six-figure multi-year |
| SAP Signavio + Joule / Microsoft Dynamics 365 + Copilot / Epicor Kinetic + Prism / Odoo AI | Copilots embedded in the ERP | Per-user plus AI consumption credits |
| Cohere North, Credal.ai | Air-gapped / in-VPC enterprise AI workspaces | Quote |
| Pronto Xi, MYOB Acumatica | Entrenched ANZ manufacturing ERPs | Quote, partner-implemented |
| Substitutes | Custom Odoo/ERP scripts via integrators; n8n; spreadsheets + manual QA binders + 1–3 staff | `A\$1.1K/month` tooling up to `A\$13.6K–A\$31K/month` loaded |

Recurring public complaints about incumbents: months of setup / partner dependency; click-heavy, slow UIs; expensive licences and uncapped AI meters; embedded copilots giving generic answers that need manual verification.

## 6. Simulated buyer panel (20 AI-simulated ANZ buyers, same personas both runs)

*These are simulated buyers, not customers; they surface objections and are biased toward agreeableness.*

- **Run 1 (older offer: `A\$7,500` diagnostic upfront, refund if no SOP contradiction found, add-ons stacking to `~A\$9,000/month`):** `0 buy / 20 pass`. Reasons: `15` trust, `5` convenience, `0` price, `0` need.
- **Run 2 (current offer above):** **`4 buy / 16 pass` (20%)**. ISO 13485 MedTech COOs `3/6`; DISP defence ops directors `1/6`; QA/RA & CISO `0/4`; CTO / Head of ERP `0/4`. All 16 passes cite trust; `0` convenience.
- **Price answers (Run 2, monthly):** acceptable range `A\$2,524–A\$7,505`; indifference point `A\$4,519`; medians: too cheap `A\$2,000`, bargain `A\$4,000`, getting expensive `A\$6,500`, too expensive `A\$9,000`.
- **Most repeated remaining objections (Run 2):**
  1. CREST report and insurance must be in hand *before* any extractor touches plant data, not just before billing.
  2. No live ANZ reference plant that has survived an external audit and an annual ERP upgrade.
  3. Native ERP write-gating on Pronto / Epicor / MYOB Acumatica is unproven (only a read-only kit exists outside Odoo); without it staff can bypass by clicking Approve inside the ERP.
  4. Diagnostic on "own hardware" assumes a GPU server many plants lack; DISP plants also refuse the Sydney cloud enclave (one buyer asked for a sealed loaner GPU appliance).
  5. Vendor continuity: what if a solo-founder vendor folds?

## 7. Facts vs. assumptions

**Verified:** `v2.2.0` codebase (`221` tests, `90.85%` branch coverage, independent architecture audits passed); benchmark results — `100.0%` SAP P2P procurement accuracy, `0` escaped false approvals (real BPI 2019 SAP event log) vs `6–24` escapes for four frontier cloud models using generic/RAG tools; `-15.38 pp` safety violations vs RAG+RBAC (`p_Holm = 7.23e-5`); `+6.84 pp` utility vs static rules (`p_Holm = 0.0098`); compact 9B model `36.04% → 45.79%` reliability on one 24 GB GPU.

**Unproven / open:**
- No real ANZ plant data has been ingested; benchmarks use a simulated CRM dataset and public European event logs.
- No CREST, ISO 27001, SOC 2 or DISP membership yet.
- Only one first-party ERP connector (Odoo); native write-gating elsewhere not built.
- On complex open-ended tasks, twice-in-a-row reliability is `~46–50%`; humans must approve those workflows.
- CAC, sales-cycle length and real willingness to pay are unmeasured; all CFO inputs are estimates.
- Whether ANZ QA leads accept a vendor-supplied validation binder is untested.
