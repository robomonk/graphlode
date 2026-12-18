# Graphlode Milestone Report & Master Handoff Memory (`v0.2.1`)

* **Date:** December 15, 2026
* **Legal Entity:** Huginn Pty Ltd (Australia) trading as **Graphlode**
* **Active Release Track:** `v0.2.1` (Security, Concurrency, SQL Modularization & Operational Hardening atop shipped `v0.1.4` and `v0.2.0`)
* **Governing Specs:** [AGENTS.md](../AGENTS.md) (`v4.4`), [docs/PRODUCT_INVARIANTS.md](./PRODUCT_INVARIANTS.md) (`v4.4`), [docs/designs/10_v0_2_0_sop_savepoint_and_commercial_engine.md](./designs/10_v0_2_0_sop_savepoint_and_commercial_engine.md), [docs/OPERATIONS.md](./OPERATIONS.md)
* **Purpose of This Document:** Canonical Elephant master handoff memory superseding [docs/milestone_report_master_memory_v0_1_3.md](./milestone_report_master_memory_v0_1_3.md) for all new chat sessions, EGM planning cycles, and cross-enclave reviews.

---

## 1. Locked Non-Negotiable Engineering Invariants (`AGENTS.md` v4.4)

Every future commit or EGM specification **MUST** preserve all seven repository laws:

1. **`7 / 24` Hash-Pinned Permissive Runtime SBOM (`ESC-03`, `ESC-07`):**
   - `[project].dependencies` contains **7 `==`-pinned packages** (`psycopg[binary]==3.3.9`, `psycopg-pool==3.3.4`, `pydantic==2.14.4`, `fastapi==0.165.2`, `uvicorn==0.56.0`, `pypdf==7.3.1`, `jinja2==3.1.6`) installed via hash-pinned `requirements.lock` (`--require-hashes --no-deps`) inside a 2-stage wheel build under the `< 25` (`<= 24`) hard ceiling.
   - Strictly `Apache-2.0`, `PostgreSQL`, `BSD`, or `MIT` licenses with a single codified narrow carve-out for `psycopg*` (`LGPL-3.0-only` dynamic client driver); **zero** Odoo `LGPLv3`, `GPLv3`, `AGPLv3`, `SSPL`, or fair-code packages; `0` compilers/`git` in `graphlode-app:latest`; `0` fixable `HIGH`/`CRITICAL` CVEs; `0` Trivy secret findings (`./scripts/verify_sbom.sh`).
2. **Single-Engine PostgreSQL 17 & Ratified `7 + 7` Table Architecture (`ESC-01`):**
   - Schema `graphlode` holds strictly **7 core `FORCE RLS` tables** (`tenants`, `agreements`, `work_events`, `capacity_allocations`, `domain_entities`, `conservation_ledger`, `tenant_sop_predicates` + `schema_migrations`).
   - Schema `graphlode_ops` holds **7 operational tables** (`outbox_queue`, `sync_cursors`, `triage_queue`, `chain_checkpoints`, `wb_revoked_sessions`, `wb_session_watermark`, `schema_functions`).
   - Five least-privilege database roles (`graphlode_migrator`, `graphlode_owner`, `graphlode_control`, `graphlode_app`, and `NOLOGIN` `graphlode_graph_writer`).
   - Two-stage `graphlode-migrate`: immutable DDL in `sql/migrations/` (`0001`–`0014`) + checksum-tracked repeatable PL/pgSQL modules in `sql/functions/` (`10`–`60`), packaged directly inside the wheel.
3. **`FORCE ROW LEVEL SECURITY` & Parameterized Apache AGE Isolation:**
   - Every tenant table enforces `FORCE RLS` (`GL007`).
   - Application and HTTP paths never execute caller-supplied OpenCypher (`forbid_cypher_calls=True` on `/rpc/v1/sandbox/dry_run`); graph mutations and lookups execute strictly through parameterized stored procedures owned by `graphlode_graph_writer` (zero access to `ag_catalog.{create,drop}_graph` or `deprovision_tenant_graph`).
4. **Closed Conservation, Commercial & Governance Kernel (`GL001`–`GL010`, `ESC-02`):**
   - Partitioned advisory locks (`1: METADATA -> 0: LEDGER -> 2: INGESTION`) + `DEFERRABLE INITIALLY DEFERRED` `trg_99` ledger sealing (zero production ledger lock on rolled-back speculative `SAVEPOINT`s) + $O(\Delta)$ checkpointed `verify_chain_integrity_tail()`.
   - Opt-in covered-delivery salaried hours (`COVERED_AYCE_DELIVERY` / `PREPAID_BLOCK_BURNDOWN`) report exclusively in `covered_delivery_salaried_memo_*` and are excluded from `column_b1_intercepted_salaried_value` and `auditable_3x_guarantee_value`.
   - `GL009` internal-only `mail.mt_note` outbox with `IN_FLIGHT`/`UNDO_REQUESTED` crash reconciliation; `GL010` closed PL/pgSQL SOP AST with zero dynamic `EXECUTE` and rolled-back 50-ticket `SAVEPOINT` approval impact probe.
5. **100%-Stdlib Jump-Box PII Scrubber (`python3 -I scripts/graphlode_scrub.py`, `v0.2.1`):**
   - Zero external dependencies; schema-aware preservation of all `v0.2.0` structured keys; pseudonymized contract filenames (`DOC_<HMAC16>`); HTML-normalized Pass 2; `O_NOFOLLOW` atomic writes.
6. **Role-Isolated Dual Network Profiles & Decoupled Workbench RBAC (`ESC-05`, `ESC-06`):**
   - `archive-pov`: literal `network_mode: "none"`, `0770` `AF_UNIX` sockets.
   - `private-vlan`: core `docker-compose.yml` stays `internal: true` (`0` host ports), `sandbox-vlan` holds `APP_DSN` only, `worker-vlan` holds `CONTROL_DSN` + outbox drain loop; `docker-compose.private-vlan.override.yml.example` supplies customer-CA `sslmode=verify-full` (`SAN=DNS:db-vlan`) + Apache-2.0 Caddy LAN TLS ingress + allowlisted egress bridge.
   - Workbench RBAC (`SDM_ADMIN` / `AUDITOR`), server-derived `actor`, per-IP sliding-window login rate limits, PostgreSQL-backed fail-closed session revocation, Jinja2 `autoescape=True`, vendored offline `htmx.min.js`, and `sha256-` QBR CSP (zero `'unsafe-inline'`).
7. **Verification Bar:**
   - `ruff check`, `ruff format --check`, `mypy --strict`, `pytest --cov=graphlode --cov-branch` (`>= 90.00%` combined branch coverage), `./scripts/verify_sbom.sh`, and `./scripts/backup_restore_verify.sh --verify-roundtrip` must all exit `0`.

---

## 2. Release Lineage (`v0.1.0` -> `v0.2.1`)

| Release | Key Spec / Tag | SQL State | Verified Gate Metrics | Summary |
| :--- | :--- | :--- | :--- | :--- |
| **`v0.1.0`** | `01`–`05` (`69d4b81`) | `0001`–`0009` | `91 / 91` (`90.53%`) | Core Modules `01`–`05` (Substrate/Ledger, Savepoint Sandbox & 60s Undo, External-Odoo/Archive Adapters & Scrubber, Runtime EGM & Fast Cards, SDM Workbench & Dual-Column Scorecard). |
| **`v0.1.1`** | `06_v0_1_1_*` | `0001`–`0010` | `102 / 102` (`>= 90%`) | Enclave C red-team hardening (`DEFECT-2026-001`..`004`, server-authoritative `economic_value`, `signed_terms_sha256`, fail-closed auth & `jti` revocation). |
| **`v0.1.2`** | `07_v0_1_2_*` (`f6ec96b`) | `0001`–`0011` | `103 / 103` (`>= 90%`) | `DEFECT-2026-005` (`VOLATILE` trigger + `<2`-leg `GL001`) & `DEFECT-2026-006` (HTML chatter/signature scrubber). |
| **`v0.1.3`** | `08_v0_1_3_*` (`219d500`) | `0001`–`0012` | `107 / 107` (`90.08%`) | `DEFECT-2026-007`..`011` (`studio_mapping` preservation, `COMMERCIAL_APPROVER` roster, alphanumeric clauses, `triage_queue/stage`). |
| **`v0.1.4`** | `09_v0_1_4_*` | `0001`–`0012` | `112 / 112` (`90.15%`) | `DEFECT-2026-012`..`015` (scoped `S1`–`S9` clauses, linear-time expiry + EN/AR internal waivers, `scrub_entities.jsonl`, `manifest.scrubbed` attestation). |
| **`v0.2.0`** | `0013` / Spec `10` (`fb42cdc`) | `0001`–`0013` | `135 / 135` (`90.3%+`) | `DEFECT-2026-016` & `017` (temporal `rate_schedule`, boundary shift splitting, realization routing, `MONTHLY`/`AGREEMENT_TERM` prepaid pools) + Declarative SOP-SAVEPOINT Engine (`tenant_sop_predicates`, `GL010`, `/rpc/v1/context/retrieve`). |
| **`v0.2.1`** | Spec `10` (Current) | `0001`–`0014` + `6` `sql/functions/` | **`140 / 140` (`90.19%`)** | Full EGM audit closure (`ESC-01`..`ESC-07`, `36` fixes across Waves 1–5): parameterized AGE procs (`graphlode_graph_writer`), SQL modularization, deferred ledger sealing + checkpoints, `ESC-02` memo split, exact calendar proration, Workbench RBAC/DB revocation/Jinja2/`htmx`, live Odoo `fields_get` + outbox `IN_FLIGHT`/`UNDO_REQUESTED`, `worker-vlan`, `private-vlan` TLS override, hash-pinned 2-stage wheel build, atomic `--snapshot`/`--restore`, `README.md` + `docs/OPERATIONS.md`. |

---

## 3. Re-Baselined Strategic Roadmap (`ESC-04`, [founder/roadmap.md](../founder/roadmap.md))

1. **Immediate Next (`v0.2.2`, ~3–5 days, `0` new deps) — Investor & Boardroom Workbench UI Facelift:**
   - Pure HTML/CSS/SVG upgrade atop `v0.2.1`'s Jinja2 + offline `htmx.min.js` foundation (strict CSP `'self'` preserved): Screen A pure-SVG charts (`3x` guarantee progress bar, Column A vs. B1/B2/Memo breakdown, Agreement EHR vs. Target Floor bars), Screen C structured Decision Cards + expandable `mail.mt_note` preview + smooth 60-Second Undo bar, and Screen B visual Rate Card / Studio Mapping form rows.
2. **Sprint 2 — Real-Data Shadow PoVs (AU & ME External-Odoo Partners):**
   - Run 90-day retrospective `archive-pov` diagnostics on real Top-10–15 contracts to validate `< 5%` false positives and collect real `SAVEPOINT` trajectories (`trajectories/*.jsonl`).
3. **Sprint 3 (`v0.3.0`, ~5–8 days, Pre-YC) — Leak-Proof Customer-Hosted `DFSDT` QLoRA & Opt-In MCP Sidecar Plugin Bus:**
   - Separate burst-GPU `docker/trainer` image trained on scrubbed `SAVEPOINT` + SDM-verified trajectories with automated cross-client canary memorization audit (`0` leaks) + optional `vLLM --enable-lora` per-tenant routing; opt-in sidecar Compose profiles (`--profile plugin-*`) for read-only runbook/SOW bridges + governed Graphlode MCP Server.
4. **Commercial Scale (`v0.3.x` / `v0.4.0`, Post-Pilot) — Enterprise OIDC/SSO, SOC 2 Type I Closure & Phase-1B HaloPSA:**
   - Enterprise OIDC/SSO federation atop `v0.2.1`'s `SDM_ADMIN`/`AUDITOR` RBAC foundation, formal SOC 2 Type I / ISO 27001 audit package, and `adapter_halopsa` sidecar expansion.

---

## 4. Quick-Start Context Prompt for Any New Chat Session

Copy and paste when opening a fresh session on **Enclave B (`lode-dev`)**:

> *"Read `AGENTS.md`, `README.md`, `SITEMAP.md`, `docs/PRODUCT_INVARIANTS.md`, `docs/OPERATIONS.md`, `docs/designs/10_v0_2_0_sop_savepoint_and_commercial_engine.md`, and `docs/milestone_report_master_memory_v0_2_0.md` first. Graphlode `v0.2.1` (`14` immutable `sql/migrations/` + `6` repeatable `sql/functions/`, `7 / 24` hash-pinned runtime SBOM with narrow `psycopg*` carve-out, ratified `7` `graphlode` + `7` `graphlode_ops` tables, closed `GL001`–`GL010`, `worker-vlan` role separation, Workbench RBAC + DB revocation, and `private-vlan` TLS override) is complete and verified. Preserve all invariants under EGM governance."*
