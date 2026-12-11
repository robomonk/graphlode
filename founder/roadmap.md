# Graphlode Product, Sovereignty & Commercial Roadmap (`v0.1.3` -> `v0.3.0+`)

* **Date:** December 11, 2026
* **Legal Entity:** Huginn Pty Ltd (Australia) trading as **Graphlode**
* **Baseline Release:** `v0.1.3` (`219d500` — `5 / 24` runtime SBOM, `12` SQL migrations `0001`–`0012`, `107 / 107` tests passing at `90.08%` combined branch coverage, `DEFECT-2026-001`..`011` closed)
* **Strategic North Star:** Build the sovereign, deterministic contract-and-margin brain for regulated B2B2B service practices — preserving a lean, air-gappable `<25`-dependency runtime kernel while offering opt-in sidecar plugins and leak-proof customer-hosted `DFSDT` QLoRA specialization.

---

## 1. Architectural Guardrails Governing Every Roadmap Phase

Every future release MUST preserve the core invariants in `AGENTS.md` and `docs/PRODUCT_INVARIANTS.md`:

1. **Lean Core vs. Optional Sidecar Boundary:** The shipped core appliance stays strictly `<= 24` (`5 / 24` today) `==`-pinned permissive runtime packages (`Apache 2.0`, `PostgreSQL`, `BSD`, `MIT`), `6` `graphlode` core tables + `3` `graphlode_ops` operational tables, `FORCE ROW LEVEL SECURITY`, `GL001`–`GL009`, and dual air-gap profiles (`archive-pov` `network_mode: "none"` and `private-vlan` `internal: true`). Training pipelines and external connectors run in **separate opt-in containers / Docker Compose profiles** so disabled capabilities introduce zero dependencies, credentials, CVEs, or egress routes.
2. **Memory (`FORCE RLS`) vs. Weights (`DFSDT` QLoRA) Separation:**
   - Extra operational data from opt-in plugins lands strictly in tenant-isolated `graphlode.domain_entities` (`untrusted_data: true`, `FORCE RLS`, per-tenant `Apache AGE` graph) for instant grounded retrieval and instant client offboarding via `deprovision_tenant_graph()`.
   - Shared customer-hosted QLoRA weights **never** train on raw SaaS documents. They train strictly on `SAVEPOINT` + Goldfish/SDM-verified trajectories pseudonymized via `scripts/graphlode_scrub.py` (`ORG_<HEX>`, `CONTACT_<HEX>`, `CI_<HEX>`, `PHONE_<HEX>`) and audited with adversarial cross-client canary extraction probes (`0` Client A secrets regurgitated under Client B prompts).
3. **MCP at the Edge, Never Unconstrained Inside Reasoning:** Optional plugins may consume vendor MCP/REST APIs to normalize allowlisted records into `/rpc/v1/ingest/*` and `/rpc/v1/runtime/runbooks`, and Graphlode itself may expose a governed **Graphlode MCP Server** (`read-only` + `dry_run(commit=False)`). Live reasoning never invokes external MCP mutators outside `SAVEPOINT` + Transactional Outbox (`GL009` + 60-second undo).
4. **CISO Non-Negotiables:** Never require blanket tenant-wide M365/Gmail `Mail.Read` inbox scraping or un-scoped corporate Slack/Notion crawls; ingest strictly fenced operational chatter attached to tickets/contracts or explicitly allowlisted client folders/objects.

---

## 2. Sequenced Execution Roadmap

### Phase 0 — `v0.1.3` Enclave C Certification & Stage 3 Proving Ground *(Active Now)*
- **Objective:** Pass `12 / 12` black-box certification gates (`./redteam/verify_release_gates.sh`) on `v0.1.3` (`219d500`), run blind intake + Screen B onboarding across all 10 ANZ/GCC tenants, execute 450 triage/settlement episodes + CPU smoke check, and snapshot verified baseline metrics.
- **Exit Criteria:** `12 / 12` release gates green; baseline stock 14B accuracy, latency, and `scorecard.chain_proof.valid == true` recorded.

---

### Phase 1 — `v0.1.4` Investor & Boardroom Workbench UI Polish *(Next: ~3–5 Focused Days | `0` New Runtime Dependencies)*
- **Why Now:** Investors and MSP boards buy what they can *see* in a 5-minute live demo. All backend APIs, Dual-Column Scorecards, provenance excerpts, SHA-256 chain proofs, and 60-second undo mechanics already work; upgrading the presentation layer turns the live 10-tenant / 450-episode dataset into a Series-A-grade executive demo with zero backend or SBOM risk.
- **Scope (`templates.py`, `workbench.css`, `workbench.js` only — `100%` offline, strict CSP `'self'`):**
  1. **Screen A (Executive ROI Hero Screen):** Fintech-grade visual hierarchy + pure-SVG charts: `3x` Charter Guarantee progress bar/gauge, Column A (Hard External Cash) vs. Column B1 (Intercepted Salaried) vs. Column B2 (QBR Goodwill) stacked breakdown, per-agreement Actual EHR vs. Target Floor horizontal bars, and interactive period selector.
  2. **Screen C (Live Demo "Aha!" Screen):** Replace raw `json.dumps(proposed_payload)` cells with structured **Decision Cards** showing Ticket + Priority + Hours -> Proposed Action & Dollar Recovery -> Cited Contract Clause excerpt -> Goldfish verdict badge -> expandable **Odoo Internal Note (`mail.mt_note`) preview** + smooth `[60-Second Undo Last Rule]` countdown bar (minimizing full-page reloads).
  3. **Screen B (Commercial Zero-SSH Onboarding):** Replace raw JSON textareas for Rate Card Matrix and `x_studio_*` Field Mappings with clean structured form rows, and replace engineering jargon (`GL002`, `DRAFT_UNVERIFIED`, `X-Graphlode-Internal-Token`, `Drain Outbox`) with executive commercial copy.

---

### Phase 2 — Sprint 2 Warm AU & ME Real-Data Shadow PoVs *(Dec 2026 – Jan 2027)*
- **Objective:** Run 90-day retrospective read-only Shadow PoVs (`archive-pov` / scrubbed Path B or in-country Path A) on Top-10–15 highest-burn contracts from our warm Australian and Middle East External-Odoo MSP design partners.
- **Deliverables:**
  - Verify `< 4`-hour ingestion, `< 90`-minute SDM Top-10–15 Ruleset Sign-Off, `< 5%` SDM-graded false positives, and audited Dual-Column QBR Scorecards.
  - Capture authentic, dirty-world **`SAVEPOINT` error-recovery trajectories** (`trajectories/*.jsonl`) to seed Phase 3 `DFSDT` QLoRA training.
  - Convert `1–2` warm design partners into paid Month-1 pilots or binding LOIs.

---

### Phase 3 — `v0.2.0` Leak-Proof Customer-Hosted `DFSDT` QLoRA & Opt-In MCP Sidecar Plugin Bus *(Sprint 3 / Pre-YC: ~5–8 Focused Days)*
- **Why Wait Until Post-PoV:** Real Sprint-2 trajectories prevent overfitting synthetic data and yield credible investor benchmarks on live dirty MSP workloads.
- **Deliverables:**
  1. **Burst-GPU `DFSDT` Dataset Compiler & QLoRA Trainer (`~2–3 days`, separate `docker/trainer` image):**
     - Exports `SAVEPOINT` + Goldfish/SDM-verified episodes from `TrajectorySink` (`<SYNTAX>`, `<ERROR_ANALYSIS>`, `<BACKTRACK>`, `<VERIFY>`).
     - Runs deterministic `graphlode_scrub.py` PII pseudonymization + zero-canary pre-training gate.
     - Trains 4-bit QLoRA adapters (e.g. `Qwen2.5-14B-Instruct`) on a single burst GPU (`L40S`), benchmarked offline against stock 14B and regional frontier baselines, plus an automated **cross-client canary memorization extraction audit** (`0` Client A leaks under Client B prompts).
  2. **`vLLM` Multi-LoRA Serving (`~1 day`):**
     - Mount trained adapters via `vLLM --enable-lora` and add optional per-tenant adapter routing in `graphlode/runtime/vllm_client.py` (shared scrubbed MSP reasoning adapter + optional isolated per-client LoRA for Tier-3 `DISP`/classified clients).
  3. **Opt-In Sidecar Plugin Contract + 1–2 Reference MCP/REST Bridges (`~2–3 days`):**
     - Standardized Docker Compose opt-in plugin contract (`--profile plugin-*`, per-plugin egress allowlist, explicit object/folder scope allowlist, `untrusted_data: true`, strict handoff to `/rpc/v1/ingest/*` and `/rpc/v1/runtime/runbooks`).
     - Ship `1–2` high-signal read-only reference sidecars:
       - **MCP Knowledge Bridge** (IT Glue / Hudu or explicitly scoped Notion/Confluence runbook folder -> `/rpc/v1/runtime/runbooks`).
       - **Commercial SOW Bridge** (optional Salesforce/CRM SOW PDFs + renewal metadata -> archive/rider ingestion).
     - Expose a governed **Graphlode MCP Server** (`read-only` scope/runbook lookup + `dry_run(commit=False)`), positioning Graphlode as the deterministic contract-truth layer for customers' existing internal agents.

---

### Phase 4 — `v0.3.0` SOC 2 Type I / ISO 27001 Readiness & Phase-1B PSA Expansion *(Post-Pilot Commercial Scale: Months 3–7)*

#### A. Closing the 4 Technical SOC 2 Type I Gaps *(~7–12 Engineering Days)*
*Commission external certification spend only after first paid pilot conversions (BYO air-gapped PoVs rely on the Pre-SOC-2 CREST Pen-Test + Signed SBOM CISO Gate first).*
1. **Per-User Identity, RBAC & Bound `actor` (`CC6.1–CC6.3`, 3–5 days):** OIDC/SSO (or reverse-proxy-verified IdP/JWT headers) with role separation (`viewer`, `sdm`, `admin`), MFA via customer IdP, and server-bound `actor` attribution on sign-offs and approvals (replacing caller-supplied `actor` strings and the single shared Workbench login token).
2. **Structured Security Audit Log & Auth Throttling (`CC7.2–CC7.3`, 2–3 days):** Tamper-evident SIEM-ready JSON audit stream (logins, failures, `401`/`403`, control-plane & terms mutations with verified user ID, IP, UTC timestamp, request ID), PostgreSQL `log_connections` / `log_disconnections` / `log_statement = 'ddl'`, and Workbench login rate-limiting.
3. **Transport & Certificate Hardening (`CC6.7`, 1–2 days):** Bundled TLS/HSTS termination option for `private-vlan`, Postgres `sslmode=verify-full` against managed/rotatable CA certs (replacing 10-year self-signed certs), and `unix_socket_permissions = 0770`.
4. **File-Mounted Secrets, Encrypted Backups & CUEC Pack (`CC6.1`, `C1.1–C1.2`, 1–2 days):** `*_FILE` Docker secrets + dual-token zero-downtime rotation window, encrypted `backup_restore_verify.sh --snapshot` output, automated runtime retention/purge policy, and a formal Customer Shared-Responsibility (CUEC) matrix.

*Indicative SOC 2 Type I External Budget (2026 startup rates):*
- **Lean DIY Path:** `~$11,000–$15,000 USD` (`~A$17k–A$23k`), `4–8 weeks`.
- **Turnkey Path** *(compliance platform + AICPA CPA Type I + independent grey-box pentest)*: `~$27,500–$49,500 USD` (`~A$42k–A$76k`), `6–10 weeks`. Map overlapping controls (`~80%`) to **ISO 27001** for ANZ (`DISP`/`CPS 230`) and GCC (`NCA ECC`/`NESA`) enterprise procurement.

#### B. Vertical Integration & Frontend Scaling *(Months 6–18)*
- **Tier-1 Specialty IT MSP Rails (Priority Order):**
  1. **`adapter_halopsa` Sidecar (Month 6–7):** Unlocks UK (`~39%` PSA share) and ANZ pure-play MSPs (`Customers #10–#100`).
  2. **IT Glue / Hudu Deep Runbook Sync:** Per-client CI/asset & L3 runbook enrichment.
  3. **ConnectWise PSA & Datto Autotask (Year 2):** North American & legacy MSP scale.
- **Tier-2 Conditional Sidecars (Customer-Pulled Only):** Salesforce/HubSpot CRM-vs-PSA contract bridge; Jira Service Management (JSM) + Tempo for cloud-native MSPs; Xero/QBO draft variation export; ServiceNow in Phase 2/3 enterprise.
- **Tier-3 Permanently Excluded (CISO Moat):** Blanket M365/Gmail inbox scraping, un-scoped Slack/Teams/Notion crawls, Jira Software dev sprint boards, and raw RMM device-alert polling.
- **Optional Dedicated SPA Frontend (Post-Seed, `2–3 weeks`):** Static React/Tailwind bundle served by FastAPI (`0` added Python runtime deps) adding an interactive `Apache AGE` Contract -> Clause -> Waiver -> Ticket lineage explorer and multi-user workflows.
