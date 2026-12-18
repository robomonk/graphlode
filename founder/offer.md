# Risk-Reversed Offer Stack: Graphlode v5.0

* **Offer Name:** **The Zero-Risk Sovereign Pre-Write Policy Firewall & Offline Diagnostic Charter**
* **Evidence Base:** Baseline 20-buyer panel ([results_v1_baseline.md](file:///home/ubuntu/graphlode/founder/panel/results_v1_baseline.md) — `0/20`, `0%`), same-seed (`502026`) re-test panel ([results.md](file:///home/ubuntu/graphlode/founder/panel/results.md) — `0/20`, `0%`), Board critique ([board.md](file:///home/ubuntu/graphlode/founder/board.md)), Competitor audit ([competitors.md](file:///home/ubuntu/graphlode/founder/competitors.md)), Van Westendorp curve ([pricing-curve.md](file:///home/ubuntu/graphlode/founder/pricing-curve.md)), and CFO unit economics ([numbers.json](file:///home/ubuntu/graphlode/founder/numbers.json)).

---

## 1. The Buyer Obstacle List (18 Real Obstacles in Buyer Words: Before, During & After)

### Before Buying (Compliance, Cold Trust, Pricing & Setup)
1. **US / Frontier Cloud Residency Veto:** *"APRA CPS 230, DISP, UAE NESA, KSA NCA ECC/PDPL, FCA, and DORA forbid shipping our ERP, claims, credit, and email records to US multi-tenant AI APIs."*
2. **Pre-Revenue & Uncertified Vendor Veto (`20/20` panel buyers):** *"We cannot onboard an uncertified pre-revenue vendor with zero regulated references and only a SOC 2 engagement letter into our VPC."*
3. **Live Staging / Sidecar InfoSec Bottleneck (`P001`, `P006`, `P016`, `P020`):** *"Wiring third-party Singer, MCP, webhook, and CDC sidecars into ERP, finance, ticketing, and shared mailboxes creates a multi-month InfoSec review and breaks your `<25`-package SBOM claim."*
4. **Upfront `A\$7,500` Risk Without Real-Data Proof (`P004`, `P017`, `P019`):** *"Paying A\$7,500 upfront before you prove rule extraction works on our messy ERP, emails, and PDFs puts all the financial and IT risk on us."*
5. **Internal Scrubber & Export Effort Tax (`P001`, `P003`, `P019`):** *"Even if the A\$7,500 invoice is refunded, two weeks of InfoSec, Legal, and Ops effort pulling regulated exports and verifying an unvetted Python scrubber is wasted if Risk Committee blocks live deployment."*
6. **Runaway Consumption & Per-Seat Bloat (`P002`, `P018`):** *"Glean and Dust charge per seat across 250 staff, and Copilot Studio PAYG agent loops can trigger surprise five-figure Azure bills."*
7. **Unproven `A\$7,500/quarter` Fine-Tuning Upsell (`P004`):** *"Why pay A\$7,500/quarter extra for fine-tuning when your own tests haven't proven fine-tuning beats stock open-weight upgrades yet?"*

### During Onboarding & First 30 Days (Accuracy, Integration & Floor UX)
8. **Synthetic Benchmark vs. Messy Reality (`P001`, `P005`, `P017`):** *"Stopping illegal writes on synthetic `tau-bench` retail/airline tasks doesn't prove you can extract unwritten rules from messy real-world ERP tables, PDFs, and email threads."*
9. **`29%` Unseen Autonomous Accuracy Fear (`P001`, `P004`, `P014`, `P018`):** *"If the model fails seven out of ten complex workflows autonomously, our operations team will drown in manual approval-queue noise."*
10. **Second-Portal Rejection (`P006`, `P014`, `P016`):** *"Floor operations staff refuse to open another standalone AI dashboard and ignore recommendations that don't show exact policy citations and source links inside existing queues."*
11. **Palantir / Celonis Engineering Dependency (`competitors.md`):** *"We don't have a team of forward-deployed engineers or six months for complex ETL pipelines."*
12. **GPU VM Management Burden:** *"We want sovereign open-weight inference without hiring ML infrastructure engineers to babysit GPU VMs."*

### After Go-Live (Write-Path Blast Radius, Upgrades & Lock-In)
13. **External ERP `"60-Second Undo"` Illusion (`P002`, `P007`, `P015`):** *"A local PostgreSQL `SAVEPOINT` rolls back your internal DB, not a settled invoice, payout, or journal entry written into our live ERP."*
14. **Connector Failure Blast Radius (`P002`, `P007`, `P015`):** *"If a connector breaks mid-flight during an invoicing or claims run, who owns the cleanup—a 12-month fee cap barely scratches operational damage."*
15. **Silent Model Upgrade Regressions (`experiment_log.md`):** *"Upgrading open-weight models (`Qwen2.5 → Qwen3` or fine-tuning) silently breaks working workflows."*
16. **Annual Lock-In Fear:** *"Enterprise vendors like Celonis lock us into multi-year non-cancelable contracts before adoption is proven."*
17. **Broad Horizontal Scope Dilution (`board.md`):** *"Selling one generic 'Company Brain' across five verticals sounds like vaporware compared to deep vertical tools."*
18. **Vendor Viability Risk (`P018`, `P020`):** *"What happens to our rules and workflows if a solo-founder startup disappears?"*

---

## 2. Solutions Scored, Trimmed & Kept (`Value 1–5` vs. `CFO Cost 1–5`)

| Candidate Solution | Obstacles Solved | Buyer Value (`1–5`) | CFO Cost (`1–5`) | Decision |
| :--- | :--- | :---: | :---: | :--- |
| **Offline Zero-Network `archive-pov` (`network_mode: "none"`) Diagnostic + Local `graphlode_scrub.py`** | #1, #3, #5, #8 | **5** | **1** (Already built in `v0.2.1`) | **KEEP (Bonus 1)** — Removes live VPC/ERP credentials and IT plumbing from the 14-day diagnostic. |
| **Audited First-Party Read/Draft Connectors Inside Signed SBOM** *(Replacing Unvetted Third-Party Singer/CDC Sidecars on Core Wedge)* | #3, #11, #14 | **5** | **2** | **KEEP (Core)** — Closes the CISO SBOM gap for the entire deployed VPC footprint. |
| **Draft-First Writes + True 60-Second Pre-Dispatch Outbox Hold + Embedded Policy Citations** | #9, #10, #13 | **5** | **1** (Already built in `v0.2.1` Outbox) | **KEEP (Core)** — Clarifies `"60-second undo"` honestly as pre-dispatch cancellation + draft-only ERP writes (zero unverified settled ledger mutations). |
| **100% Risk-Reversed Diagnostic Guarantee (`A\$0` on CISO Veto + 100% Refund if Criteria Miss) + Month-to-Month First 90 Days** | #4, #16 | **5** | **2** (`A\$162.50/mo` stressed 15% reserve in `numbers.json`) | **KEEP (Guarantee)** — Eliminates financial downside on the `A\$7,500` diagnostic. |
| **Include Base-Model Upgrade Replay Certification in Core + Outcome-Gate `A\$7,500/qtr` Managed Evolution (`A\$0` if No Candidate Beats Baseline)** | #7, #15 | **5** | **2** (`A\$265/mo` blended compute/sign-off in `numbers.json`) | **KEEP (Bonus 2 + Slow-Loop Guarantee)** — Stops buyers feeling billed for R&D; ties quarterly fee strictly to proven non-regression scorecards. |
| **Portable `.md` Skills, Open PostgreSQL Schema & Escrowed Docker Artifacts** | #18 | **4** | **1** | **KEEP (Bonus 3)** — Gives regulated buyers clean exit portability under `CPS 230` / `DORA`. |
| *Unvetted Third-Party Singer / CDC Sidecars on Day 1* | — | 2 | 4 | **TRIMMED** — Created massive CISO veto friction. |
| *Day-1 Paid Fine-Tuning / Autonomous Unassisted 8B Replacement Pitch* | — | 1 | 4 | **TRIMMED** — Contradicted by `29%` unseen `pass^1` and GRPO regression telemetry. |

---

## 3. The Final Stacked Offer: *The Zero-Risk Sovereign Pre-Write Policy Firewall & Offline Diagnostic Charter*

1. **The Core Outcome:** Eliminate illegal ERP, claims, pricing, and finance writes (`0%` escaped illegal database writes at `<5 ms`) and attach exact policy citations + source records directly inside existing workflow queues—at a predictable flat **`A\$5,000/month` (`A\$60,000/yr`) BYO-VPC software license** (zero per-seat tax, zero runaway PAYG credit bills, month-to-month for the first 90 days; optional `+A\$1,500/month` turnkey OVHcloud Sydney/EU warm-GPU enclave).
2. **Three Included Bonuses (`A\$0` Extra):**
   - **Bonus 1 — Zero-Network Offline Diagnostic Kit (`archive-pov` + `graphlode_scrub.py`):** Run the 14-day diagnostic offline on locally anonymized historical exports—zero live credentials, zero network interfaces, zero VPC plumbing.
   - **Bonus 2 — Included Quarterly Open-Weight Base-Model Replay Certification:** Automated diff scorecards certifying major open-weight model releases (`Qwen3 → Qwen4 / Llama 5`) against your historical `SAVEPOINT` rules before cutover.
   - **Bonus 3 — Full Exit Portability Pack:** Plain-text versioned Executable Skills (`.md`), open PostgreSQL 17 SQL schemas, and deterministic audit exports so you own your company brain permanently under `APRA CPS 230` / `DORA`.
3. **Dual-Stage CFO-Modeled Guarantee:**
   - **14-Day Offline Diagnostic (`A\$7,500` fee-at-risk, `100%` credited to Month 1):** **`A\$0` owed** on CISO veto of the offline SBOM/container, and **100% refunded/waived** if Graphlode fails within 14 days to uncover verified policy-vs-practice contradictions, compile a working Executable Skill + `<5 ms` `SAVEPOINT` compiler blocking `100%` of illegal writes, and deliver a `50`-case replay benchmark at pre-agreed assisted precision.
   - **Live VPC Production Gate:** Live deployment and `A\$5,000/mo` billing begin **only after** your CISO clears the completed independent CREST pen-test report, SOC 2 Type I engagement/report, and full signed SBOM covering core + first-party connectors.
   - **Outcome-Gated Slow Loop (`A\$7,500/quarter`, post-90 days / `1,000+` live traces):** **`A\$0` billed** for any quarter where no candidate model strictly beats current production with zero regressions on your replay suite.
4. **Honest Scarcity & Urgency:** Strictly capped at **`2` founding diagnostic cohorts per month** through **March 31, 2027** due to solo senior engineering delivery capacity (`24` modeled hours/diagnostic).

---

## 4. Value Equation Score: Before (`pitch-v1`) vs. After (`pitch-v2`)

| Value Equation Driver | Before (`pitch-v1`, `1–10`) | After (`pitch-v2`, `1–10`) | What Moved (and What Still Caps It) |
| :--- | :---: | :---: | :--- |
| **Dream Outcome** | `5 / 10` | **`7 / 10`** | Clarified outcome around pre-write safety, embedded policy citations, and flat-fee predictability vs. runaway credit bills. |
| **Perceived Likelihood** | `2 / 10` | **`4 / 10`** | Offline anonymized proof + money-back guarantee + outcome-gated Slow Loop helped, **but `0` live regulated references and uncompleted SOC 2 / CREST reports keep regulated buyer belief below the buying threshold (`4/10`)**. |
| **Time Delay** | `3 / 10` | **`6 / 10`** | Switching Day-1 diagnostic to zero-network `archive-pov` removed months of upfront VPC/sidecar InfoSec waiting. |
| **Effort & Sacrifice** | `2 / 10` | **`5 / 10`** | Removed live ERP credentials, third-party sidecars, and upfront financial risk, **but pulling regulated exports and vetting the scrubber still carries real internal InfoSec/Ops effort (`P001`, `P017`, `P019`)**. |

---

## 5. Same-Seed Empirical Re-Test Result (`seed 502026`, `n = 20`) — Honest Verdict: **NOTHING MOVED ON BUY RATE**

* **Before (`pitch-v1.md`, `seed 502026`, `n = 20`):** **`0 buy · 20 pass (0% buy rate)`** (`20/20` `trust`). Van Westendorp: `PMC A\$2,006.25`, `IPP A\$4,031.25`, `PME A\$8,486.25`.
* **After (`pitch.md`, identical `20` personas, `seed 502026`, `n = 20`):** **`0 buy · 20 pass (0% buy rate)`** (`20/20` `trust`). Van Westendorp **improved**: `PMC A\$2,007.50`, **`IPP A\$4,508.75` (`+A\$477.50`)**, **`PME A\$9,982.50` (`+A\$1,496.25`)**.
* **Which Objections Dropped — And Why Buy Rate Stayed `0%`:**
  * **Dropped:** Complaints about `A\$7,500/quarter` fine-tuning hype (`P004`), runaway credits/price (`P002`, `P018`), third-party sidecars (`P006`, `P020`), and live staging plumbing (`P001`, `P019`) were explicitly acknowledged as resolved by panelists—lifting their acceptable price ceiling (`PME`) by **`+A\$1,496/month`**.
  * **Did NOT Drop (The Structural Cold-Start Regulated Wall):** **All `20/20` buyers still passed on `trust` for one consistent structural reason:** **regulated mid-market enterprises will NOT spend two weeks of InfoSec, Legal, and senior Ops bandwidth—or raise a `A\$7,500` PO—to be "Customer Zero" for a cold, pre-revenue startup whose SOC 2 report and independent CREST pen-test are not yet completed and that has zero live regulated production references.**
  * **Diagnostic Conclusion (Per `founder-offer` Rule — Updated Dec 18, 2026 `v2.1.0`):** **The blocker is NO LONGER the offer copy, the price, or Phase 1B engineering—it is go-to-market sequencing and external assurance.** Cold regulated mid-market buyers require **three real-world proof assets in hand *before* cold outbound converts:**
    1. Completed independent CREST pen-test report + completed SOC 2 Type I report (not merely an engagement letter);
    2. ~~Verified **Phase 1B** rule-extraction proof on messy enterprise records~~ **DONE (`v2.1.0`):** verified on `660` blind `CRMArena-Pro` B2B tasks (`100.0%` confidential blocking, `98.0%` quote approval, `97.5%` PII blocking, `94.0%` case routing, `90.0%` lead routing, `PROSE_VS_DATA_CONFLICT` + `HIGH_HISTORICAL_DRIFT` + `FIELD_CONTRADICTION` auto-detected on CPU); and
    3. **`1–2` live referenceable regulated Founding Design Partners acquired via warm founder/network doors at `A\$0` upfront fee** (invoiced or converted only after proving live production value)—before spending cold outbound budget on `A\$7,500` diagnostics.
