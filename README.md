# Graphlode

**Sovereign PostgreSQL 17 Commercial & Operational Control Plane for External-Odoo MSPs/MSSPs**

* **Legal Entity:** Huginn Pty Ltd (Australia) trading as **Graphlode**
* **Current Software Release:** `v0.2.1` (see [Dual-Versioning Guide](#dual-versioning-guide))
* **Governing Laws:** [AGENTS.md](./AGENTS.md) (`v4.4`) & [docs/PRODUCT_INVARIANTS.md](./docs/PRODUCT_INVARIANTS.md) (`v4.4`)

Graphlode sits beside an MSP/MSSP's existing **External-Odoo** (`16–19+`) Helpdesk/Project/Timesheet stack as a self-hosted, single-engine **PostgreSQL 17** (`Apache AGE v1.7.0` + `pgvector v0.8.0` + `btree_gist`) appliance. It reconciles timesheets against signed bilingual (English/Arabic) MSAs/SOWs, dated internal waivers, and declarative tenant SOP predicates inside sub-millisecond rolled-back `SAVEPOINT` branches, recovers out-of-scope variation leakage via internal-only `mail.mt_note` notes (zero customer Odoo modules, zero browser extensions), and proves auditable ROI in the local **SDM Workbench**.

---

## Architecture at a Glance

- **Single-Engine Database (`db-vlan` / `db-archive`):** One PostgreSQL 17 process co-locating `7` `FORCE ROW LEVEL SECURITY` (`FORCE RLS`) core tables in schema `graphlode` (`tenants`, `agreements`, `work_events`, `capacity_allocations`, `domain_entities`, `conservation_ledger`, `tenant_sop_predicates`), `7` operational tables in `graphlode_ops` (`outbox_queue`, `sync_cursors`, `triage_queue`, `chain_checkpoints`, `wb_revoked_sessions`, `wb_session_watermark`, `schema_functions`), and per-tenant Apache AGE graphs (`ag_<tenant_id>`) accessed exclusively through parameterized stored procedures owned by `graphlode_graph_writer`.
- **Role-Isolated Application Services (`graphlode-app`):**
  - `sandbox-vlan`: Production FastAPI runtime + SDM Workbench (holds `GRAPHLODE_APP_DSN` / `graphlode_app` only — never `GRAPHLODE_CONTROL_DSN`).
  - `sandbox-archive`: Offline `archive-pov` FastAPI runtime + SDM Workbench (`network_mode: "none"` over `AF_UNIX` sockets; holds `graphlode_app` + `graphlode_control` for offline archive ingestion).
  - `worker-vlan`: Background outbox drain daemon (`graphlode-worker`) and control-plane admin worker (`graphlode-offboard`, holds `graphlode_control`).
  - `migrator-archive` / `migrator-vlan`: Two-stage schema & function migrator (`graphlode-migrate`) applying immutable `sql/migrations/` DDL and checksummed `sql/functions/` modules under a session advisory lock.
- **Zero-Trust Network Profiles:**
  - `archive-pov`: Literal Docker `network_mode: "none"` over `0770` Unix domain sockets (`AF_UNIX`) for offline 90-day retrospective archive diagnostics (`python3 -I scripts/graphlode_scrub.py` jump-box PII scrubber).
  - `private-vlan`: Core `docker-compose.yml` keeps `db-vlan`, `sandbox-vlan`, and `worker-vlan` on `internal: true` with zero host ports; [docker-compose.private-vlan.override.yml.example](./docker-compose.private-vlan.override.yml.example) adds customer-CA `sslmode=verify-full` (`SAN=DNS:db-vlan`), an Apache-2.0 Caddy LAN TLS reverse-proxy for `/workbench`, and an allowlisted VLAN egress bridge for External-Odoo & Node 2 `vLLM`.
- **Lean, Auditable SBOM:** `7 / 24` top-level `==`-pinned runtime packages (`requirements.lock` installed with `--require-hashes --no-deps`), zero compilers or `git` in the final runtime stage, zero Odoo/GPLv3/AGPLv3/SSPL/fair-code packages, and a single codified `psycopg*` (`LGPL-3.0-only` dynamic client driver) carve-out verified by [scripts/verify_sbom.sh](./scripts/verify_sbom.sh).

---

## Day-1 Quickstart

### 1. Configure Fail-Closed Secrets (`.env`, mode `0600`)

```bash
cp .env.example .env
chmod 600 .env
# Generate >= 32-byte CSPRNG values for every secret (or mount *_FILE secrets):
openssl rand -hex 32
```

Populate `POSTGRES_PASSWORD`, `GRAPHLODE_CONTROL_PASSWORD`, `GRAPHLODE_APP_PASSWORD`, `GRAPHLODE_INTERNAL_RPC_TOKEN`, `GRAPHLODE_WORKBENCH_SESSION_SECRET`, and either `GRAPHLODE_WORKBENCH_OPERATORS_JSON` (named `SDM_ADMIN`/`AUDITOR` accounts) or `GRAPHLODE_WORKBENCH_ADMIN_PASSWORD`.

### 2. Build & Start (`archive-pov` — Offline Diagnostic Mode)

```bash
docker compose --profile archive-pov build
docker compose --profile archive-pov up -d
docker compose --profile archive-pov ps
```

In `archive-pov`, `sandbox-archive` listens on Unix domain socket `/var/lib/graphlode/sandbox.sock` with zero network interfaces (`network_mode: "none"`). Drop scrubbed archive bundles (produced on your jump-box via `python3 -I scripts/graphlode_scrub.py`) into the staging archive volume under `staging_archives/<tenant_id>/`.

### 3. Build & Start (`private-vlan` — Production LAN Mode)

For live External-Odoo sync, Node 2 `vLLM`, and LAN HTTPS Workbench access, copy the official override template and follow [docs/OPERATIONS.md](./docs/OPERATIONS.md):

```bash
cp docker-compose.private-vlan.override.yml.example docker-compose.override.yml
# Place customer CA certs under ./certs/ and bind ingress-tls-vlan to Node 1's private VLAN IP
docker compose -f docker-compose.yml -f docker-compose.override.yml --profile private-vlan up -d
```

### 4. Local Developer & Verification Commands

```bash
# Lint, format, strict type-check, and full branch-coverage test suite
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/mypy graphlode tests scripts/_backup_verify_runtime.py scripts/graphlode_scrub.py
.venv/bin/pytest --cov=graphlode --cov-branch

# Container SBOM, CVE, toolchain, fail-closed auth & network-profile gates
./scripts/verify_sbom.sh

# Backup + Apache AGE OID-remap restore round-trip verification
./scripts/backup_restore_verify.sh --verify-roundtrip
```

---

## Constraint Error Matrix (`GL001`–`GL010`)

Every financial and safety invariant is enforced inside PostgreSQL triggers/functions and translated by [graphlode/db/errors.py](./graphlode/db/errors.py) into structured HTTP `400` responses:

| SQLSTATE | Python Exception | Enforced Invariant |
| :--- | :--- | :--- |
| `GL001` | `LedgerImbalanceError` | Double-entry conservation: `<2` legs, non-zero `SUM(debit_hours) - SUM(credit_hours)`, or non-zero economic imbalance within `tx_batch_id`. |
| `GL002` | `RulesetUnsignedError` | Out-of-scope variation settlement (`VARIATION_DRAFT_OR_APPROVED`) blocked until the governing agreement is `SDM_SIGNED_OFF` with matching `signed_terms_sha256`. |
| `GL003` | `ClearanceMismatchError` | Assigned engineer lacks tenant visibility, required security clearances, or `staff_role = 'ENGINEER'` authorization (`COMMERCIAL_APPROVER` cannot book labor). |
| `GL004` | `WaiverExpiredError` | Cited waiver or `chatter_promise` is superseded, outside `valid_window`, missing verified internal staff/commercial-approver provenance, or mismatched to `waived_clause_ref`. |
| `GL005` | `EntitlementMismatchError` | Event outside agreement validity window, non-positive/mismatched server-authoritative `economic_value`, cumulative settled hours exceeding `recorded_timesheet_hours`, or invalid `clause_role`/rate tier. |
| `GL006` | `BlockHoursExhaustedError` | Net `PREPAID_BLOCK_BURNDOWN` hours exceed `agreements.prepaid_hours_cap` (evaluated chronologically per `MONTHLY` or `AGREEMENT_TERM` cadence). |
| `GL007` | `TenantContextError` | Missing, malformed, or mismatched `graphlode.tenant_id` GUC / invalid tenant slug or IANA timezone under `FORCE RLS`. |
| `GL008` | `CypherInjectionError` | Unsafe OpenCypher parameter, invalid graph label/edge allowlist, or unauthorized graph procedure invocation. |
| `GL009` | `PublicChatterLeakError` | Outbound Odoo `mail.message` attempted non-`mail.mt_note` subtype, `is_internal != true`, or any external/portal `partner_ids`. |
| `GL010` | `SopPolicyViolationError` | Ledger settlement violated an active `SDM_SIGNED_OFF` declarative SOP predicate in `graphlode.tenant_sop_predicates` (evaluated via closed PL/pgSQL AST with zero dynamic `EXECUTE`). |

---

## Glossary of Domain & Architecture Terms

| Term | Definition |
| :--- | :--- |
| **AYCE** | *All-You-Can-Eat* fixed-fee monthly managed services contract (`archetype = 'AYCE'`). |
| **Column A / B1 / B2** | Dual-Column ROI Scorecard buckets: **Column A** (`HARD_EXTERNAL_CASH`, billable subcontractor/variation cash), **Column B1** (`INTERCEPTED_SALARIED_HOURS`, out-of-scope salaried hours prevented from unbilled leakage; counts toward `3x` guarantee — covered routine AYCE/block delivery is reported separately in `covered_delivery_salaried_memo_*`), **Column B2** (`QBR_GOODWILL_MEMO`, contractual renewal goodwill excluded from `3x` guarantee). |
| **CUEC** | *Complementary User Entity Controls* — host/network/key-management responsibilities owned by the customer MSP/MSSP (see [docs/OPERATIONS.md](./docs/OPERATIONS.md)). |
| **DFSDT** | *Depth-First Search Decision Tree* — bounded speculative search + `<BACKTRACK>` trajectory executed over rolled-back PostgreSQL `SAVEPOINT`s and persisted to bounded `.jsonl` files. |
| **DISP / NCA ECC / NESA / CPS 230** | Regional sovereign security frameworks targeted by Graphlode deployments (Australia Defence Industry Security Program & APRA CPS 230; Saudi NCA Essential Cybersecurity Controls; UAE NESA/SIA). |
| **EGM** | *Elephant-Goldfish Model* — dual-role specification & runtime discipline separating context-heavy planners/authors (*Elephant*) from stateless, zero-history adversarial critics (*Goldfish*). |
| **EHR** | *Effective Hourly Rate* (`prorated_mrr / net_covered_and_goodwill_hours`) tracked per agreement against `target_ehr_floor`. |
| **Enclave A / B / C / D** | Four-Enclave Clean-Room Proving Ground defined in [docs/multi_enclave_foundry_proving_ground.md](./docs/multi_enclave_foundry_proving_ground.md): **A** (Headless Odoo Foundry), **B** (`lode-dev` engineering repo), **C** (Double-Blind Black-Box Certification & Buyer PoV), **D** (Open-Weight Distillation & Ablation). |
| **Harness²** | Two-layer deterministic rule compiler (Layer 1 `.md` skill projection + Layer 2 `DeclarativeRuleGuards` gated by `<50 ms` 50-ticket rolled-back SAVEPOINT probe). |
| **Planted-Oracle** | Deterministic 10-tenant / 300-ticket synthetic world ([tests/simulation/](./tests/simulation/)) verifying exact semantic, financial, and trajectory parity between live External-Odoo RPC and offline Archive Bundle pipelines. |
| **PoV** | *Proof of Value* — offline 90-day retrospective archive diagnostic (`archive-pov`) proving auditable margin recovery before live deployment. |
| **QBR** | *Quarterly Business Review* — standalone printable HTML + SHA-256-manifested JSON audit pack exported from Screen A. |
| **Screen A / B / C** | The three local SDM Workbench views: **Screen A** (Dual-Column ROI & QBR Scorecard), **Screen B** (Zero-SSH Onboarding, MSA/Rider/SOP Approval & `x_studio_*` Mapper), **Screen C** (`<10-min` Daily Batch Triage Queue & `[60-Second Undo Last Rule]` bar). |
| **SDM** | *Service Delivery Manager* — primary MSP/MSSP operator approving agreements, SOP predicates, and triaged variations (`SDM_ADMIN` vs read-only `AUDITOR` roles). |
| **vRack** | OVHcloud private Layer-2 VLAN isolating Node 1 (DB + App) and Node 2 (GPU `vLLM`) with zero public internet egress. |

---

## Dual-Versioning Guide

This repository uses two distinct version tracks on purpose:

1. **Software Release Version (`v0.2.1`):** Tracked in [pyproject.toml](./pyproject.toml), [graphlode/\_\_init\_\_.py](./graphlode/__init__.py), Docker image tags, and milestone handoff reports ([docs/milestone_report_master_memory_v0_2_0.md](./docs/milestone_report_master_memory_v0_2_0.md)).
2. **Governance & Founder Architecture Generation (`v4.2` / `v4.4`):** Tracked in [AGENTS.md](./AGENTS.md), [docs/PRODUCT_INVARIANTS.md](./docs/PRODUCT_INVARIANTS.md), and [founder/](./founder/). Archived `v4.0` snapshots under `docs/archive/v4_0/` are historical only and MUST NOT be used for active engineering decisions.

---

## Key Documentation Index

- [docs/OPERATIONS.md](./docs/OPERATIONS.md) — Production install, `private-vlan` TLS/egress override, upgrades, backup/restore DR runbook, secret rotation, dead-letter recovery, offboarding, and CUEC matrix.
- [SITEMAP.md](./SITEMAP.md) & [docs/designs/SITEMAP.md](./docs/designs/SITEMAP.md) — Full repository & EGM design specification registry (`01`–`10`).
- [docs/designs/10_v0_2_0_sop_savepoint_and_commercial_engine.md](./docs/designs/10_v0_2_0_sop_savepoint_and_commercial_engine.md) — Formal specification for `v0.2.0` SOP-SAVEPOINT & commercial engine plus `v0.2.1` security, concurrency, RBAC, and operational hardening.
- [docs/milestone_report_master_memory_v0_2_0.md](./docs/milestone_report_master_memory_v0_2_0.md) — Current Elephant Master Handoff Memory (`v0.1.4` -> `v0.2.0` -> `v0.2.1`).
