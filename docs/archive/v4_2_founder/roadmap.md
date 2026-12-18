# Graphlode Product, Sovereignty & Commercial Roadmap (`v0.2.1` -> `v0.4.0+`)

* **Date:** December 15, 2026
* **Legal Entity:** Huginn Pty Ltd (Australia) trading as **Graphlode**
* **Current Shipped Release:** `v0.2.1` (Security, Concurrency, SQL Modularization, RBAC & Operational Hardening atop `v0.1.4` & `v0.2.0`; `7 / 24` top-level `==`-pinned runtime SBOM with hash-pinned `requirements.lock`; `14` immutable SQL migrations `0001`–`0014` + `6` repeatable `sql/functions/*.sql` modules; `7` ratified `graphlode` core tables + `7` `graphlode_ops` operational tables; `GL001`–`GL010`)
* **Strategic North Star:** Build the sovereign, deterministic contract-and-margin brain for regulated B2B2B service practices — preserving a lean, air-gappable `<25`-dependency runtime kernel while offering opt-in sidecar plugins and leak-proof customer-hosted `DFSDT` QLoRA specialization.

---

## 1. Architectural Guardrails Governing Every Roadmap Phase

Every future release MUST preserve the core invariants in `AGENTS.md` and `docs/PRODUCT_INVARIANTS.md`:

1. **Lean Core vs. Optional Sidecar Boundary (`ESC-01` & `ESC-03`):** The shipped core appliance stays strictly `<= 24` (`7 / 24` today) `==`-pinned runtime packages with permissive licenses (`Apache-2.0`, `PostgreSQL`, `BSD`, `MIT`, `PSF-2.0`, `ISC`) plus the single narrow ratified `psycopg*` (`LGPL-3.0-only`) PostgreSQL client-driver carve-out (`zero` Odoo `LGPLv3`/GPL/AGPL/SSPL/fair-code packages), `7` ratified `graphlode` core tables + `7` `graphlode_ops` operational tables, `FORCE ROW LEVEL SECURITY`, `GL001`–`GL010`, and dual air-gap profiles (`archive-pov` `network_mode: "none"` and `private-vlan` `internal: true`, plus `docker-compose.private-vlan.override.yml.example` for LAN TLS & allowlisted egress). Training pipelines and external connectors run in **separate opt-in containers / Docker Compose profiles**.
2. **Memory (`FORCE RLS`) vs. Weights (`DFSDT` QLoRA) Separation:**
   - Extra operational data from opt-in plugins lands strictly in tenant-isolated `graphlode.domain_entities` (`untrusted_data: true`, `FORCE RLS`, per-tenant `Apache AGE` graph) for instant grounded retrieval and instant client offboarding via `deprovision_tenant_graph()` / `graphlode-offboard`.
   - Shared customer-hosted QLoRA weights **never** train on raw SaaS documents. They train strictly on `SAVEPOINT` + Goldfish/SDM-verified trajectories pseudonymized via `scripts/graphlode_scrub.py` (`ORG_<HEX>`, `CONTACT_<HEX>`, `CI_<HEX>`, `PHONE_<HEX>`) and audited with adversarial cross-client canary extraction probes (`0` Client A secrets regurgitated under Client B prompts).
3. **MCP at the Edge, Never Unconstrained Inside Reasoning:** Optional plugins may consume vendor MCP/REST APIs to normalize allowlisted records into `/rpc/v1/ingest/*` and `/rpc/v1/runtime/runbooks`, and Graphlode itself may expose a governed **Graphlode MCP Server** (`read-only` + `dry_run(commit=False)`). Live reasoning never invokes external MCP mutators outside `SAVEPOINT` + Transactional Outbox (`GL009` + 60-second undo).
4. **CISO Non-Negotiables:** Never require blanket tenant-wide M365/Gmail `Mail.Read` inbox scraping or un-scoped corporate Slack/Notion crawls; ingest strictly fenced operational chatter attached to tickets/contracts or explicitly allowlisted client folders/objects.

---

## 2. Shipped Milestones & Sequenced Execution Roadmap (`ESC-04` Option A)

### Shipped — `v0.1.3` -> `v0.1.4` -> `v0.2.0` -> `v0.2.1`
- **`v0.1.3` (`219d500`):** Closed `DEFECT-2026-007`..`011` (`0012_staff_authority_and_approvers.sql`, `12/12` Enclave C black-box release gates green).
- **`v0.1.4`:** Closed `DEFECT-2026-012`..`015` (scoped `S1`–`S9` MSA clause recovery, lapsed waiver expiry, `scrub_entities.jsonl` + vendor/company exclusion, `SCRUBBER_VERSION` manifest attestation; `docs/designs/09_v0_1_4_enclave_c_parser_waiver_scrubber_hardening.md`).
- **`v0.2.0`:** Shipped `DEFECT-2026-016` & `017` (temporal `rate_schedule`, boundary shift splitting across superseding signed agreements, `realization_routing`, `clause_role`, `MONTHLY` vs `AGREEMENT_TERM` prepaid pools, opt-in covered-delivery salaried accounting) plus Migration `0013` Declarative SOP-SAVEPOINT Engine (`graphlode.tenant_sop_predicates`, `GL010`, `/rpc/v1/context/retrieve`, Screen B SOP controls; documented in `docs/milestone_report_master_memory_v0_2_0.md` and `docs/designs/10_v0_2_0_sop_savepoint_and_commercial_engine.md`).
- **`v0.2.1` *(Current Release)*:** Full zero-history EGM audit remediation (`ESC-01`–`ESC-07` Option A):
  - `graphlode_graph_writer` isolated AGE role & stored procedures (`C-B01`), lock-free commit-time ledger hash sealing + $O(\Delta)$ `chain_checkpoints` (`C-B05`/`C-B12`), modular `sql/functions/*.sql` (`ESC-07`), canonical `LOCK_DOMAIN_*` deadlock prevention (`C-B11`), `IN_FLIGHT`/`UNDO_REQUESTED` outbox lease crash recovery (`C-B10`), and single authoritative `compute_prepaid_burndown` (`C-B14`).
  - `worker-vlan` background outbox drain daemon & `control_dsn` split (`TRIZ-06`), `docker-compose.private-vlan.override.yml.example` (`ESC-06`), hash-pinned `requirements.lock` + pinned base image digests (`7/24` deps), two-phase collision-safe multi-tenant AGE DR restore (`C-B06`), and isolated `verify_sbom.sh` (`C-B02`).
  - Workbench operator RBAC (`SDM_ADMIN` / `AUDITOR`), server-derived `actor`, per-IP login rate-limiting, PostgreSQL fail-closed session revocation (`ESC-05`), Jinja2 auto-escaped templates + guided SOP presets + 50-ticket SAVEPOINT SOP approval impact probe (`ESC-07`/`TRIZ-03`), segregated `covered_delivery_salaried_memo_value` (`ESC-02`), and `graphlode_scrub.py` `0.2.1` single-pass pseudonymization (`C-B08`/`C-M16`).

---

### Next — `v0.2.2` Investor & Boardroom Workbench UI Polish *(~3–5 Focused Days | `0` New Runtime Dependencies)*
- **Why Now:** With `v0.2.1` backend security, Jinja2 templating, RBAC, and vendored offline `htmx.min.js` in place, `v0.2.2` upgrades the visual presentation layer for live 5-minute MSP boardroom demos with zero SBOM risk.
- **Scope (`templates.py`, `workbench.css`, `workbench.js`, vendored `htmx.min.js` — `100%` offline, strict CSP `'self'`):**
  1. **Screen A (Executive ROI Hero Screen):** Pure-SVG `3x` Charter Guarantee gauge, stacked Column A vs. Column B1 vs. Column B2 vs. Covered Delivery Memo visual breakdown, per-agreement EHR vs. Target Floor bars, and interactive HTMX period switcher.
  2. **Screen C (Live Demo "Aha!" Screen):** Structured **Decision Cards** replacing raw JSON payload cells (Ticket + Priority + Hours -> Proposed Action & Dollar Recovery -> Cited Clause excerpt -> Goldfish verdict -> expandable `mail.mt_note` preview) + HTMX partial swaps eliminating full-page reloads.
  3. **Screen B (Commercial Zero-SSH Onboarding):** Structured form editors for Rate Card Matrix, `rate_schedule`, and `x_studio_*` mappings alongside the guided SOP Rule Builder.

---

### Sprint 2 — Warm AU & ME Real-Data Shadow PoVs *(Dec 2026 – Jan 2027)*
- **Objective:** Run 90-day retrospective read-only Shadow PoVs (`archive-pov` scrubbed Path B or in-country Path A) on Top-10–15 highest-burn contracts from warm Australian and Middle East External-Odoo MSP design partners.
- **Exit Criteria:** `< 4`-hour ingestion, `< 90`-minute SDM Ruleset Sign-Off, `< 5%` SDM-graded false positives, audited Dual-Column QBR Scorecards, authentic `SAVEPOINT` error-recovery trajectories (`trajectories/*.jsonl`), and `1–2` paid Month-1 pilots or binding LOIs.

---

### `v0.3.0` — Leak-Proof Customer-Hosted `DFSDT` QLoRA & Opt-In MCP Sidecar Plugin Bus *(Sprint 3 / Pre-YC: ~5–8 Focused Days)*
- **Deliverables:**
  1. **Burst-GPU `DFSDT` Dataset Compiler & QLoRA Trainer (`docker/trainer` separate image):** Exports `SAVEPOINT` + Goldfish/SDM-verified trajectories -> deterministic `graphlode_scrub.py` pseudonymization + zero-canary gate -> 4-bit QLoRA adapters (`Qwen2.5-14B-Instruct`) + cross-client canary memorization audit (`0` Client A leaks under Client B prompts).
  2. **`vLLM` Multi-LoRA Serving:** Mount trained adapters via `vLLM --enable-lora` with optional per-tenant adapter routing in `graphlode/runtime/vllm_client.py`.
  3. **Opt-In Sidecar Plugin Contract & Governed Graphlode MCP Server:** `--profile plugin-*` read-only reference sidecars (IT Glue/Hudu knowledge bridge, CRM SOW bridge) + governed read-only + `dry_run(commit=False)` Graphlode MCP Server.

---

### `v0.3.x` / `v0.4.0` — Full SOC 2 Type I / ISO 27001 Enterprise Closure & Phase-1B PSA Expansion *(Months 3–18)*
- **Remaining Enterprise Identity & Compliance Closures:** Customer IdP OIDC/SSO (with MFA & enterprise group-to-role sync building atop `v0.2.1`'s `SDM_ADMIN`/`AUDITOR` RBAC, JSON audit stream, `*_FILE` secrets, `verify-full` TLS override, and CUEC runbook in `docs/OPERATIONS.md`), encrypted snapshot envelope automation (`age`/`gpg`), and external AICPA SOC 2 Type I + ISO 27001 certification upon pilot conversion.
- **Phase-1B Vertical PSA Rails:** `adapter_halopsa` sidecar (UK/ANZ), IT Glue / Hudu deep sync, ConnectWise / Autotask (Year 2), and optional static React/Tailwind AGE lineage explorer.
