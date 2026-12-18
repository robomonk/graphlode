# Operations Manual & Risk Register: Graphlode v5.0 (Australia — Huginn Pty Ltd)

* **Operating Base:** Australia (`Huginn Pty Ltd` trading as **Graphlode**), serving ANZ first, then GCC (`UAE`/`KSA`) and UK/EU regulated mid-market enterprises.
* **CFO Cost Verification:** All public supplier rates verified below stay within the conservative buffers modeled in [numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json) (`A\$600/mo` hosted OVH enclave COGS, `A\$18.5K` CREST pen-test, `A\$16K` SOC 2 kickoff, `A\$1,000/mo` accounting/admin, `0.58%` wire/FX fees). No emergency re-run of `numbers.json` is triggered.

---

## 1. The Daily & Weekly Operating Cycle (`[CV]` = Customer-Visible)

1. **08:00 AEST — Infrastructure, Security & Replay Health Check:** Verify hosted OVHcloud enclaves (zero dead-letter outbox stalls, Postgres backup integrity, GPU warm-shift schedule) and nightly `trivy`/`syft` CVE scans on base Docker images.
2. **08:30 AEST — Customer Support & Policy-Miss Triage `[CV]`:** Respond to any active diagnostic or production Slack/email/ticket questions (`< 2-hour` SLA); reproduce any parser/rule edge case inside a rolled-back local `SAVEPOINT` fixture.
3. **09:30 AEST — Deep Engineering / Active Diagnostic Delivery `[CV]`:** Build Phase 1B ingestion/connectors, compile client anonymized exports inside offline `archive-pov`, review extracted policy contradictions, and generate 50-case replay scorecards.
4. **13:00 AEST — Outbound, Partner Briefings & Executive Demos `[CV]`:** Run COO/CTO/CISO discovery calls, walk CISOs through the SBOM + CREST/SOC 2 assurance pack, and coordinate vCISO/ERP partner introductions.
5. **16:00 AEST — Release Hygiene, Billing & Audit Logging `[CV]`:** Sign container releases (`cosign`/SHA-256), send Xero/Airwallex invoices, update SOC 2 evidence collection (Vanta/Drata), and close the daily incident/decision log.
6. **Friday 15:00 AEST — Weekly Cadence:** Run full `./scripts/verify_sbom.sh` & `./scripts/backup_restore_verify.sh --verify-roundtrip`, review weekly marketing KPIs (`discovery calls`, `CISO pass rate`, `diagnostic conversion`), and prepare quarterly model-upgrade replay schedules for enrolled accounts.

---

## 2. Verified Suppliers & Public Price Benchmarks (December 2026)

| Category | Suppliers (2–3 Real Options) | Public Price / Quote Path | MOQ, Lead Time & Payment Terms | Sources |
| :--- | :--- | :--- | :--- | :--- |
| **Sovereign GPU & Core Hosting (`+A\$1.5K/mo` Add-On + R&D)** | 1. **OVHcloud Public Cloud** (Sydney / Gravelines EU)<br>2. **Vultr / Australian Sovereign Cloud (AUCloud / Vault Cloud)** *(for Australian ISM/DISP hosted requests)* | OVHcloud `l4-90` (`1× NVIDIA L4 24GB`, 22 vCPU, 90GB RAM): **`US\$1.00/hr` (`~A\$1.54/hr`; `~A\$407/mo` at 264 warm-shift hrs)** or `US\$720/mo` 24/7; `l40s-90` (`48GB`): **`US\$1.80/hr` (`€1.40/hr`)**; `vRack` + free egress included. AUCloud/Vault: custom quote. | No MOQ on OVHcloud hourly; `< 10 min` provision; monthly postpaid card/wire. *(Matches `A\$600/mo` COGS buffer incl. Core VPS `~A\$115/mo` + storage.)* | [OVHcloud Public Cloud Prices](https://www.ovhcloud.com/en-au/public-cloud/prices/) |
| **Independent CREST Penetration Testing (`A\$18.5K` Startup)** | 1. **Siege Cyber** (AU CREST-approved)<br>2. **Vectra Corporation** (AU CREST-approved)<br>3. **Vertex Cyber Security** / **CyberCX** (AU CREST-approved) | Quote-only (`5–7` consultant-days for container + first-party connector + Control Room grey-box scope + re-test; AU boutique benchmark `A\$15K–A\$22K`; open question: obtain 3 written quotes before committing). | 1 engagement; **`2–4` weeks** booking lead time + `1–2` weeks execution/report; 50% deposit / 50% report. | [CREST Approved Directory](https://www.crest-approved.org/), [Siege Cyber](https://siegecyber.com.au/), [Vectra](https://www.vectra-corp.com/), [Vertex](https://vertexcybersecurity.com.au/) |
| **SOC 2 Type I/II Compliance Platform & Auditor (`A\$16K` Startup)** | 1. **Vanta** + Boutique AICPA/ASAE 3150 CPA (e.g., **AssuranceLab** AU / **Prescient Assurance**)<br>2. **Drata** + **Sensiba** / **Johanson Group** | Quote-only startup bundles (`~US\$5K–US\$10K/yr` platform + `~US\$6K–US\$12K` Type I audit; total `~A\$16K–A\$25K`; open question: request 2 written startup quotes). | Annual platform + fixed-fee audit; **`4–8` weeks** readiness to Type I report (`3–6` months observation for Type II). | [Vanta](https://www.vanta.com/), [Drata](https://drata.com/), [AssuranceLab](https://www.assurancelab.com.au/) |
| **B2B Payments, Multi-Currency FX & Accounting** | 1. **Airwallex Australia** (primary B2B multi-currency AUD/USD/AED/GBP/EUR)<br>2. **Stripe Australia** (optional card checkout)<br>3. **Xero Australia** (bookkeeping & BAS/GST) | **Airwallex Explore:** `A\$0/mo` (with `A\$5K/mo` deposit or `A\$10K` balance; else `A\$29/mo`), **`0.5%` FX** on major currencies. **Stripe AU:** `1.65% + A\$0.30` domestic cards (note: RBA banned card surcharging from Oct 1, 2026); `1% + A\$0.30` capped `A\$3.50` BECS/PayTo. **Xero AU Grow:** **`A\$78/mo` inc. GST** (multi-currency + 2 payroll seats). | No MOQ; 1–3 business days KYC; monthly billing. Prefer B2B Airwallex bank transfer/PayTo over cards on `A\$5K–A\$7.5K` invoices to avoid `1.65%–5.15%` card/FX drag. | [Airwallex AU](https://www.airwallex.com/au), [Stripe AU](https://stripe.com/au/pricing), [Xero AU](https://www.xero.com/au/pricing-plans/) |
| **Tech PI & Cyber Insurance (`A\$10M` Limit)** | 1. **BizCover Australia** (SME/tech broker)<br>2. **Upcover** / **Marsh Australia** / **Dual Australia** | Quote-only (`A\$10M` Tech Professional Indemnity + `A\$2M–A\$5M` Cyber Liability; AU B2B SaaS benchmark `~A\$12K–A\$20K/yr` inside our `A\$3,400/mo` insurance + SOC 2 line; open question: pull 2 formal broker quotes). | Annual policy; `3–7` business days underwriting; monthly or annual pay. | [BizCover AU](https://www.bizcover.com.au/), [Upcover AU](https://www.upcover.com/) |

---

## 3. People & Weekly Staffing Rota

* **Benchmark Wage Assumption (Australia 2026):** Public AU market benchmarks put Senior Software Engineers at **`A\$135,000–A\$180,000/yr` base** (`Levels.fyi` median total comp `~A\$193K–A\$204K`) plus **`12%` mandatory Australian Superannuation Guarantee** ([Levels.fyi AU](https://www.levels.fyi/t/software-engineer/levels/senior/locations/australia)). Fractional senior contractor billing of **`A\$150/hr`** (`~A\$1,200/day`) aligns cleanly with `numbers.json`.
* *Accountant Flag:* Have an Australian accountant verify contractor vs. employee sham-contracting tests, Superannuation Guarantee (`12%`) obligations on sole-trader contractors, WorkCover (state workers' compensation), and state payroll tax thresholds before hiring.

| Phase | Roles | Weekly Hours & Rota | Monthly Cash Cost |
| :--- | :--- | :--- | :--- |
| **Months 1–4 (Slow Start / Gate 0 & Customers #1–#2)** | **Solo Technical Founder** (Engineering, Diagnostics, Sales, CISO Briefings, Ops) | `55–65 hrs/wk`: Mon–Thu AM engineering/diagnostics (`28h`), Mon–Thu PM outreach/CISO calls (`16h`), Fri QA/SBOM/admin/content (`12h`). **Hard cap: `2` diagnostics/month.** | `A\$8,500/mo` founder draw (`A\$0` contractor payroll) |
| **Months 5–12 (Planned Volume: `4 → 14` Active Accounts)** | **Founder** (`55 hrs/wk`) + **Fractional Senior Ingestion / Connector Engineer** (`~20–35 hrs/mo` averaged across H2) | Founder owns sales, architecture, CISO sign-off & quarterly scorecards; Fractional Engineer runs Tue/Thu blocks (`10–15 hrs/wk` peak) building first-party ERP draft connectors and supporting `A\$7,500` diagnostic data cleanup. | `A\$11,500/mo` blended (`A\$8.5K` draw + `A\$3.0K` H2-averaged fractional eng; scales up as accounts cross `10+`) |

---

## 4. One-Page Standard Operating Procedures (SOPs)

### SOP 1 — Morning Operations & Security Check (`15 min`, Mon–Fri)
1. Check hosted OVHcloud enclave health endpoints (`/healthz`, disk `< 75%`, backup verification timestamp `< 24h`, outbox dead-letter count `== 0`).
2. Review automated overnight GitHub Actions `trivy` CVE scan on pinned base images (`0` fixable `HIGH`/`CRITICAL` allowed).
3. Check customer support inbox/Slack channels; acknowledge any alert within `2` business hours.
4. Confirm warm-shift GPU start/stop timers align with customer business hours (preventing idle GPU spend).

### SOP 2 — 14-Day Offline Sovereign Process Diagnostic (`archive-pov` Fulfillment)
1. **Day 1 (Kickoff & Local Scrubbing):** Send customer the signed `.tar.gz` kit (`graphlode_scrub.py` + `archive-pov` container + SBOM PDF). Customer selects `1` workflow (`50–200` historical cases + written policy docs), runs `python3 -I scripts/graphlode_scrub.py` locally to strip all PII, and verifies `0` raw PII remains.
2. **Days 2–4 (Offline Ingestion & Contradiction Mining):** Customer (or founder over screen-share on anonymized export) loads the scrubbed bundle into `archive-pov` (`network_mode: "none"`). Run Phase 1B extraction to surface policy-vs-practice contradictions with exact source IDs.
3. **Days 5–7 (Human Rule Sign-Off & Compilation):** Hold a `60-minute` Ops Lead review resolving contradictions, compile the versioned Executable Skill (`.md`) + closed-AST PostgreSQL `SAVEPOINT` policy predicates, and run `<50 ms` 50-case conflict probes.
4. **Days 8–12 (Replay Benchmark):** Execute the `50`-case historical replay benchmark (`Qwen3` `thinking=ON` + `SAVEPOINT` compiler) measuring `0%` escaped illegal writes and pre-agreed assisted-decision citation precision.
5. **Days 13–14 (Executive Readout & Gate Decision):** Deliver deterministic Diff Scorecard PDF. If all pre-agreed criteria pass, credit `A\$7,500` toward Month 1 upon CISO clearance; if criteria miss or CISO vetoes, execute 100% refund/waiver within `5` business days.

### SOP 3 — Handling a Customer Complaint or Policy Parser Miss (`< 24-Hour` Closure)
1. Acknowledge receipt within `2` business hours; log incident ID, tenant/workspace, and exact affected workflow record.
2. Never patch live production rules ad-hoc. Capture the anonymized failing case as a permanent regression fixture.
3. Author the rule/parser fix in a branch, run the `50`-case rolled-back `SAVEPOINT` behavioral-contrast probe (`<50 ms`) + full `pytest` suite (`>= 90%` coverage).
4. Share the deterministic before/after `SAVEPOINT` diff and updated regression report with the customer's Ops Lead; deploy signed container update only after approval (retaining 60-second outbox hold / instant rollback).

### SOP 4 — Quarterly Model Evolution & Certified Upgrade Run (`Slow Loop`)
1. Export the customer's `>= 1,000` human-verified, scrubbed historical production traces inside their isolated replay environment (zero cross-customer data mixing).
2. Run the automated replay harness comparing the current production model vs. candidate open-weight release (e.g., `Qwen3 → Qwen4`) or controlled tuned adapter across identical `SAVEPOINT` rules and `0%` illegal-write gates.
3. Senior engineer audits any task-level regressions (`McNemar` / task sign diffs) and signs the Executive Diff Scorecard (`~4–6` hrs total).
4. **Hard Gate:** Promote candidate **only** if it strictly improves target workflow metrics with `0` safety/policy regressions. If no candidate beats baseline, keep current production model and invoice **`A\$0`** for the quarter.

### SOP 5 — Friday Close & Weekly Reorder / Cash Check (`30 min`)
1. Run `./scripts/verify_sbom.sh` and `./scripts/backup_restore_verify.sh --verify-roundtrip` on release candidate; archive artifacts.
2. Reconcile Xero bank feeds + Airwallex balances + OVHcloud monthly GPU burn vs. budget (`alert if GPU > 110%` of forecast).
3. Review weekly sales/marketing stop-loss metrics (`discovery calls`, `CISO pass rate`, `diagnostic conversion`) and update Cohort Capacity (`X/2` slots).

---

## 5. Minimal Production Tool Stack (Published 2026 Prices)

| Function | Tool | Published Price (AUD) | Why This Tool |
| :--- | :--- | ---: | :--- |
| **Bookkeeping & BAS/GST** | [Xero Australia Grow](https://www.xero.com/au/pricing-plans/) | **A\$78/mo** (inc. GST) | Australian GST/BAS native, multi-currency (AUD/USD/AED/GBP/EUR), direct Airwallex feed. |
| **B2B Multi-Currency Banking & FX** | [Airwallex Explore](https://www.airwallex.com/au) | **A\$0/mo** (`0.5%` FX; `A\$29/mo` if under threshold) | Eliminates `3%–5%` wire/card fees on `A\$5K–A\$7.5K` cross-border ANZ/GCC/UK B2B invoices. |
| **Card / Direct Debit Fallback** | [Stripe Australia](https://stripe.com/au/pricing) | Pay-as-you-go (`1.65% + A\$0.30` card; `A\$3.50` cap PayTo/BECS) | Clean fallback for `A\$7,500` diagnostic PayTo/direct-debit without violating Oct 2026 surcharge ban. |
| **Code, CI, Issue Tracking & Docs** | [GitHub Team](https://github.com/pricing) | `US\$4/user/mo` (`~A\$6–A\$12/mo`) | Single source of truth for code, signed OCI containers, SBOM CI, and customer SOPs. |
| **Cloud & GPU Infrastructure** | [OVHcloud Public Cloud](https://www.ovhcloud.com/en-au/public-cloud/prices/) | Usage (`~A\$1,600/mo` R&D + `A\$600/mo` per hosted enclave) | Non-US sovereign European/APAC cloud with zero egress fees and native private `vRack`. |
| **Compliance Evidence Automation** | [Vanta](https://www.vanta.com/) or [Drata](https://drata.com/) | Included in `A\$16K` startup + `A\$3.4K/mo` compliance line | Automates continuous SOC 2 Type I/II control monitoring and CISO trust-center portal. |

---

## 6. Licences, Permits, Compliance & Insurance Checklist (Australia — Huginn Pty Ltd)

> *Not legal, tax, or regulatory advice. Rules vary by state/jurisdiction and change regularly — confirm every item below with an Australian commercial lawyer, accountant, and insurance broker.*

- [ ] **ASIC Business Name (`Graphlode` under `Huginn Pty Ltd`):** `A\$47/1yr` or `A\$108/3yr` — [asic.gov.au/for-business/registering-a-business-name](https://asic.gov.au/for-business/registering-a-business-name/)
- [ ] **IP Australia Trademark Filing (`Graphlode`, Classes `9` & `42`):** `A\$500` Picklist (`A\$660` TM Headstart) — [ipaustralia.gov.au/trade-marks](https://www.ipaustralia.gov.au/trade-marks)
- [ ] **ATO ABN, GST Registration (`>= A\$75K` turnover threshold) & R&D Tax Incentive Eligibility:** Confirm 43.5% refundable AU R&DTI eligibility on Phase 1B/compiler R&D — [ato.gov.au](https://www.ato.gov.au/) & [business.gov.au/grants-and-programs/research-and-development-tax-incentive](https://business.gov.au/grants-and-programs/research-and-development-tax-incentive)
- [ ] **Australian Privacy Act 1988 (APPs) & Notifiable Data Breaches (NDB) Scheme:** Maintain zero-PII scrubber procedures and NDB response plan — [oaic.gov.au](https://www.oaic.gov.au/privacy/australian-privacy-principles)
- [ ] **APRA CPS 230 Material Service Provider Readiness Pack (CUEC Matrix):** Publish Customer Shared-Responsibility matrix, exit/portability plan, and BCP/DR test records — [apra.gov.au/operational-risk-management](https://www.apra.gov.au/operational-risk-management)
- [ ] **GCC (`UAE PDPL/NESA`, `KSA PDPL/NCA ECC`) & UK/EU (`UK GDPR`, `DORA`, `NIS2`) Cross-Border Data Transfer Posture:** Default to `100%` in-country BYO-VPC deployment (`0` cross-border data export) backed by standard B2B DPAs.
- [ ] **`A\$10M` Tech Professional Indemnity & Cyber Liability Insurance:** Confirm policy explicitly covers AI software/advisory errors and contractual liability cap (`12` months' fees) before first live enterprise MSA.

---

## 7. Ten-Item Operational Risk Register

| # | Risk | Likelihood | Impact | Concrete Mitigation & Fallback Plan |
| :---: | :--- | :---: | :---: | :--- |
| **1** | **Cold enterprise sales stall at `0%` due to missing SOC 2 / CREST & `0` live references** *(Proven by `0/20` panel)* | **High** | **Critical** | Do not burn cold ABM spend before Gate 0: close `1–2` warm Founding Design Partners at `A\$0` upfront fee while completing CREST pen-test + SOC 2 Type I report. |
| **2** | **Phase 1B fails to auto-extract clean rules from messy real ERP/email/PDF data** | **High** | **Critical** | Benchmark Phase 1B offline on CPU (`CRMArena-Pro` + ugly PDFs/emails) *before* rewriting v2 core; restrict v1 to `1` well-structured workflow family if open extraction is noisy. |
| **3** | **Solo founder illness or bandwidth burnout (`> 2` diagnostics/month)** | **Medium** | **High** | Enforce hard `2` diagnostics/month Charter cap; pre-vet 1 Australian fractional senior backend contractor by Month 3 with documented SOPs & automated CI. |
| **4** | **First-party ERP connector breaks on customer ERP schema update** | **Medium** | **High** | Draft-only / 60-second pre-dispatch outbox hold prevents silent ledger corruption; schema-introspection pre-flight check (`fields_get` pattern) fails closed and alerts Ops immediately. |
| **5** | **Customer CISO vetoes deployment over un-audited dependencies or scrubber PII miss** | **Medium** | **High** | Zero-dependency stdlib `graphlode_scrub.py` with local canary verification before upload; automated `./scripts/verify_sbom.sh` blocks any release with `> 24` core deps or `HIGH`/`CRITICAL` CVEs. |
| **6** | **OVHcloud Sydney/EU GPU instance shortage or region outage** | **Low–Med** | **Medium** | Core `PostgreSQL 17` + deterministic rule checks stay online on Node 1 CPU (`0` data loss); maintain tested fallback Terraform profile for AWS Sydney / Azure Australia East BYO-VPC `vLLM`. |
| **7** | **Quarterly open-weight upgrade or fine-tuning run regresses production accuracy** | **Medium** | **High** | Hard automated replay promotion gate (`0` regressions required); auto-retain current production weights and bill `A\$0` for that quarter (turning the gate itself into proof of value). |
| **8** | **Peak cash trough (`-A\$139K`) exhausted before Month-7 break-even** | **Medium** | **Critical** | Gate `A\$34.5K` CREST/SOC 2 spend and `A\$5.5K/mo` cold outbound behind `>= 2` signed Founding Design Partner LOIs or YC/pre-seed funding; cut fixed draw/GTM immediately if Month-4 MRR `< A\$10K`. |
| **9** | **Diagnostic refund disputes over subjective success criteria** | **Medium** | **Medium** | Write objective numeric pass/fail criteria (exact contradiction count, `0%` illegal writes on `50` planted/historical replay cases, citation accuracy %) into the signed 1-page diagnostic SOW before Day 1. |
| **10** | **Customer demands live ERP rollback after a committed write** | **Low–Med** | **High** | Explicitly document in MSA and UI that v1 writes strictly as ERP drafts/internal notes or behind a 60-second pre-dispatch hold—never claiming post-settlement financial ledger undo. |
