# Graphlode Milestone Report & Master Handoff Memory (`v0.1.3`)

* **Date:** December 11, 2026
* **Legal Entity:** Huginn Pty Ltd (Australia) trading as **Graphlode**
* **Baseline Release:** `v0.1.3` (`219d500cd0479ff2f31bb0a048e33d4add81c2d0` on `main`, annotated tag `v0.1.3`)
* **Release Artifact:** `graphlode-v0.1.3-release.tar.gz` (`SHA-256: f77542c6c14d93c189355ebf11a0ed76ab1ba66c93a8a5934403d076f13af3e4`, `0` `.git/` / `.env` / `.graphlode/runtime/` / `artifacts/` entries; transferred to Enclave C for `12/12` gate certification & Stage 3 450-episode run)
* **Purpose of This Document:** Canonical Elephant master handoff memory superseding `docs/milestone_report_master_memory_v0_1_0.md` for all new chat sessions, EGM planning cycles, and cross-enclave reviews.

---

## 1. Locked Non-Negotiable Engineering Invariants (`AGENTS.md` v4.3)

Every future commit or EGM specification **MUST** preserve all seven repository laws:

1. **`5 / 24` Pinned Permissive Runtime SBOM:** `[project].dependencies` stays locked at **5 `==`-pinned permissive packages** (`psycopg[binary]==3.3.9`, `pydantic==2.14.4`, `fastapi==0.165.2`, `uvicorn==0.56.0`, `pypdf==7.3.1`) under the `< 25` (`<= 24`) hard ceiling; `0` compilers/`git` in `graphlode-app:latest`; `0` fixable `HIGH`/`CRITICAL` CVEs; `0` Trivy secret findings (`./scripts/verify_sbom.sh`).
2. **Single-Engine PostgreSQL 17 & Fixed Table Count (`0` New Tables):** Schema `graphlode` holds strictly **6 core tables** (`tenants`, `agreements`, `work_events`, `capacity_allocations`, `domain_entities`, `conservation_ledger` + `schema_migrations`); schema `graphlode_ops` holds strictly **3 operational tables** (`outbox_queue`, `sync_cursors`, `triage_queue`); 4 least-privilege roles (`graphlode_migrator`, `graphlode_owner`, `graphlode_control`, `graphlode_app`).
3. **`FORCE ROW LEVEL SECURITY` & Per-Tenant `ag_<tenant_id>` Graphs:** Every tenant table enforces `FORCE RLS` (`GL007`); `exec_cypher` enforces `$1`-parameterized OpenCypher (`GL008`); `list_tenant_directory()` (`0009`) exposes non-sensitive directory badges without relaxing direct-table `FORCE RLS`.
4. **Closed Conservation & Governance Kernel (`GL001`–`GL009`):**
   - Server-authoritative `economic_value` validation + cumulative settled hours `<= recorded_timesheet_hours` (`0010`), `VOLATILE` trigger + `< 2`-leg `GL001` guard safe under pre-`INSERT` `SET CONSTRAINTS ALL IMMEDIATE` (`0011`), commercial/clause fingerprint `signed_terms_sha256` auto-demotion on material drift (`0010`), and `COMMERCIAL_APPROVER` vs. `ENGINEER` staff-authority separation (`0012`: `GL003` ledger rejection, `GL004` symmetric customer-partner triggers, `probe_candidate_batches` `staff_role = 'ENGINEER'` filter).
   - `GL009` internal-chatter non-leakage (`subtype_xmlid = 'mail.mt_note'`, `is_internal = true`, zero external `partner_ids`).
5. **100%-Stdlib Jump-Box PII Scrubber (`python3 -I scripts/graphlode_scrub.py`):** Zero external dependencies; `0` canary survivors across raw, JSON, HTML-unescaped, URL-unquoted, and NFKC views (including `studio_mappings.jsonl`), while preserving clean declared operational picklists and day-1 unmapped `x_*` enums/tags/clause numbers.
6. **Dual Air-Gap Network Profiles & Fail-Closed Auth:** `archive-pov` runs literal Docker `network_mode: "none"` over `AF_UNIX` sockets; `private-vlan` runs `internal: true` with `0` host ports, `ReadonlyRootfs == true`, `CapDrop == ["ALL"]`, disabled `/docs`/`/redoc`/`/openapi.json` (`404`), fail-closed `>= 32`-byte `GRAPHLODE_INTERNAL_RPC_TOKEN`, and server-side `jti` session revocation on Workbench logout.
7. **Verification Bar:** `ruff check`, `ruff format --check`, `mypy --strict`, `pytest --cov` (`>= 90.00%` combined branch coverage), `./scripts/verify_sbom.sh`, and `PYTHON_BIN=/usr/bin/python3 ./scripts/backup_restore_verify.sh --verify-roundtrip` must all exit `0`.

---

## 2. Release Lineage (`v0.1.0` -> `v0.1.3`)

| Release | Commit / Tag | Migrations | Tests & Branch Cov | Key Changes |
| :--- | :--- | :--- | :--- | :--- |
| **`v0.1.0`** | `69d4b81` / `250d277` | `0001`–`0009` | `91 / 91` (`90.53%`) | Core Modules `01`–`05` (Substrate/Ledger, Savepoint Sandbox & 60s Undo, External-Odoo/Archive Adapters & Scrubber, Runtime EGM & Fast Cards, SDM Workbench & Dual-Column Scorecard). |
| **`v0.1.1`** | `06_v0_1_1_redteam_hardening.md` | `0001`–`0010` | `102 / 102` (`>= 90%`) | Closed `DEFECT-2026-001`..`004` + `13 / 14` CISO/CFO advisories (server-authoritative `economic_value` + timesheet ceiling, expanded stdlib PII scrubbing, `signed_terms_sha256` re-ingest demotion, fail-closed auth, disabled schema routes, `jti` logout revocation). |
| **`v0.1.2`** | `f6ec96b` (`07_v0_1_2_*`) | `0001`–`0011` | `103 / 103` (`>= 90%`) | Closed `DEFECT-2026-005` (`0011` `VOLATILE` trigger + `< 2`-leg `GL001` guard under `SET CONSTRAINTS ALL IMMEDIATE`) and `DEFECT-2026-006` (HTML chatter ABN/domestic landline/signature-block scrubbing). |
| **`v0.1.3`** | `219d500` (`08_v0_1_3_*`) | `0001`–`0012` | **`107 / 107` (`90.08%`)** | Closed `DEFECT-2026-007`..`011`: Screen B `studio_mapping` preservation on `tenant_id=None` re-ingest (`007`); declared `studio_mappings.jsonl` enum preservation + whole-ZIP PII hygiene (`008`); control-plane `hr.employee` EHR mapping + `0012` verified `COMMERCIAL_APPROVER` roster + live Odoo `res.company` exclusion (`009`); alphanumeric/`ORG_<10HEX>` clauses + linear-time hourly-only rates + Screen B `PUT .../agreements/{id}/terms` (`010`); black-box `POST /rpc/v1/runtime/triage_queue/stage` + `P3`/`P4` `defer_settlement=True` + sibling `OPEN` supersession (`011`). |

---

## 3. Approved Strategic Roadmap & Design Decisions (`founder/roadmap.md`)

Full details live in `founder/roadmap.md`. Key architectural commitments locked into Elephant memory:

1. **Immediate Next (`v0.1.4`, ~3–5 days, `0` new deps) — Investor & Boardroom Workbench UI Facelift:**
   - Pure HTML/CSS/SVG upgrade over `templates.py`, `workbench.css`, and `workbench.js` (strict CSP `'self'` preserved): Screen A pure-SVG charts (`3x` guarantee progress bar, Column A vs. B1/B2 breakdown, Agreement EHR vs. Target Floor bars), Screen C structured Decision Cards + expandable Odoo `mail.mt_note` preview + smooth 60-Second Undo bar (replacing raw `json.dumps` cells), and Screen B structured Rate Card / Studio Mapping form rows + executive copy.
2. **Sprint 2 — Real-Data Shadow PoVs (AU & ME External-Odoo Partners):**
   - Run 90-day retrospective PoVs on real Top-10–15 contracts to prove `< 5%` false positives and collect real `SAVEPOINT` trajectories (`trajectories/*.jsonl`) before running QLoRA weight training.
3. **Sprint 3 (`v0.2.0`, ~5–8 days, Pre-YC) — Leak-Proof Customer-Hosted `DFSDT` QLoRA & Opt-In MCP Sidecar Plugin Bus:**
   - **Memory (`FORCE RLS`) vs. Weights (`DFSDT` QLoRA) Rule:** Opt-in plugins enrich tenant-isolated `domain_entities` (`untrusted_data: true`, instant offboarding deletion); shared customer-hosted QLoRA weights train strictly inside a separate burst-GPU `docker/trainer` image on `SAVEPOINT` + SDM-verified trajectories scrubbed via `graphlode_scrub.py`, gated by an automated **cross-client canary memorization extraction audit** (`0` Client A leaks under Client B prompts), with optional `vLLM --enable-lora` per-tenant LoRA routing for `DISP`/classified clients.
   - **MCP at the Edge, Never Unconstrained Inside Reasoning:** Opt-in sidecar Docker Compose profiles (`--profile plugin-*`, keeping core `<25`-dep SBOM untouched) starting with `1–2` read-only reference bridges (IT Glue/Hudu or scoped Notion/Confluence runbook bridge; optional Salesforce SOW metadata bridge) + exposing a governed **Graphlode MCP Server** (`read-only` + `dry_run(commit=False)`). Blanket M365/Gmail `Mail.Read` and un-scoped Slack/Notion scraping remain permanently excluded.
4. **Commercial Scale (`v0.3.0`, Post-Pilot) — SOC 2 Type I / ISO 27001 Technical Closure & Phase-1B PSA Expansion:**
   - **4 Technical SOC 2 Type I Gaps (~7–12 days):** (a) Per-user OIDC/SSO + RBAC + server-bound `actor`, (b) Structured JSON security audit log + Postgres `log_connections`/`ddl` + login rate-limiting, (c) `private-vlan` TLS/HSTS + Postgres `sslmode=verify-full` with rotatable CA certs + `0770` socket perms, (d) `*_FILE` Docker secrets + dual-token rotation + encrypted `pg_dump` snapshots + formal CUEC matrix & retention purge.
   - **PSA Expansion Order:** `adapter_halopsa` sidecar (Month 6–7, UK/ANZ `Customers #10–#100`) -> IT Glue/Hudu -> ConnectWise PSA / Datto Autotask (Year 2) -> conditional Salesforce/JSM bridges.

---

## 4. Quick-Start Context Prompt for Any New Chat Session

Copy and paste when opening a fresh session on **Enclave B (`lode-dev`)**:

> *"Read `AGENTS.md`, `SITEMAP.md`, `docs/PRODUCT_INVARIANTS.md`, `docs/milestone_report_master_memory_v0_1_3.md`, and `founder/roadmap.md` first. Graphlode `v0.1.3` (`219d500`, `12` SQL migrations `0001`–`0012`, `5 / 24` pinned runtime SBOM packages, `107 / 107` tests at `90.08%` combined branch coverage, `DEFECT-2026-001`..`011` closed) is complete and verified. Preserve all `GL001`–`GL009`, `FORCE RLS`, 6-table `graphlode` / 3-table `graphlode_ops`, `< 25`-package SBOM, and Memory-vs-Weights isolation invariants under EGM governance."*
