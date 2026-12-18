# Graphlode Engineering Laws (v4.4 — Ratified `v0.2.1` Architecture & Security Lock)

These repository invariants apply unconditionally across all design specifications, Elephant planning sessions, stateless Goldfish reviews, and implementation commits.

## 0. Canonical Source-of-Truth Hierarchy (Preventing v4.0 Drift)
1. **`AGENTS.md`** (this file) & **`docs/PRODUCT_INVARIANTS.md`** — Active v4.4 engineering & scope laws (ratifying `ESC-01`–`ESC-07` from the `v0.2.1` zero-history EGM audit).
2. **`docs/designs/*.md`** — Approved EGM module specifications (`01`–`10`).
3. **`founder/`** (`founder/CONTEXT.md`, `founder/idea.md`, `founder/board.md`, `founder/board/*.md`, `founder/offer.md`, `founder/pricing.md`, `founder/cfo.md`, `founder/numbers.json`, `founder/competitors.md`, `founder/panel/results.md`, `founder/roadmap.md`) — Canonical v4.2/v4.4 empirical validation truth.
4. **Ignore `docs/archive/v4_0/`:** Archived v4.0 drafts (`graphlode_*_v4_0.md`, legacy root `idea.md` / `brief.md`) are historical snapshots ONLY and MUST NOT be used for architectural or pricing decisions.

## 1. Shipped Container SBOM & License Ceiling (<25 Pinned Permissive Packages)
- Customer-deployed containers MUST contain strictly `<25` top-level `==`-pinned runtime packages in `pyproject.toml` (`7 / 24` in `v0.2.1`, installed from hash-pinned `requirements.lock` with `--require-hashes --no-deps`), verified via `syft` and `trivy` in CI with zero compiler/linker/VCS toolchains left in the final runtime stage, satisfying `founder/board.md` Gate #2 and `founder/offer.md` Bonus 1.
- Runtime Python packages MUST carry strictly permissive SPDX licenses (`Apache-2.0`, `PostgreSQL`, `BSD-2-Clause`, `BSD-3-Clause`, `MIT`, `PSF-2.0`, `ISC`), with a single narrow ratified carve-out (`ESC-03`): the PostgreSQL dynamic client driver family (`psycopg`, `psycopg-binary`, `psycopg-c`, `psycopg-pool` — `LGPL-3.0-only`, allowlisted in `scripts/verify_sbom.sh`).
- Zero `GPLv3`, `AGPLv3`, `SSPL`, fair-code (`n8n` Sustainable Use License), or `LGPLv3` Odoo packages inside the shipped customer appliance. (`Headless Odoo 19` runs strictly in Graphlode's external Stage-A R&D Foundry ontology compiler, NEVER inside the customer container.)

## 2. Single-Engine Database & Atomic Savepoint Invariants
- Single `PostgreSQL 17` process co-locating `graphlode` (strictly `7` ratified core tables: `tenants`, `agreements`, `work_events`, `capacity_allocations`, `conservation_ledger`, `domain_entities`, and `tenant_sop_predicates` enforcing `GL001`–`GL010`, ratified per `ESC-01` via `docs/designs/10_v0_2_0_sop_savepoint_and_commercial_engine.md`), `graphlode_ops` operational tables, `Apache AGE v1.7`, and `pgvector`.
- `FORCE ROW LEVEL SECURITY` (`current_setting('graphlode.tenant_id', true)`) enforced on every multi-tenant relational table, paired with per-tenant AGE graph isolation (`ag_<tenant_slug>`) mediated by the dedicated non-owner `graphlode_graph_writer` role; zero superuser connections in application workers.
- All speculative agent evaluations and `Harness2` 50-ticket historical regression probes MUST execute inside a single pinned `psycopg3` connection `SAVEPOINT` (`commit=False` default; `<1ms` per candidate branch, `<50ms` per 50-ticket behavioral-contrast probe), with zero dynamic `EXECUTE` in SOP/conservation PL/pgSQL functions.

## 3. External-Odoo Safety & Non-Leakage Invariants
- Zero custom `ir.ui.view` XML modules installed inside customer External-Odoo instances and zero technician browser extensions on endpoints (`founder/offer.md` §2).
- All outbound External-Odoo `mail.message` writes MUST hardcode internal-note visibility (`subtype_xmlid='mail.mt_note'`, zero external/portal `partner_ids`) enforced by a deterministic pre-flight guard that raises `PublicChatterLeakError` (`GL009`) if any portal or public recipient flag is present.

## 4. Network Profile Separation (`founder/board.md` Gate #4)
- `archive-pov` profile: Literal Docker `network_mode: "none"` (offline exported ZIP/PDF staging diagnostic per `founder/offer.md` Bonus 2; quantized CPU fallback permitted for asynchronous batch jobs).
- `private-vlan` profile: Core `docker-compose.yml` enforces Docker `internal: true` bridge with zero host port bindings across `db-vlan`, `sandbox-vlan` (app-only role, zero `control_dsn`), and `worker-vlan` (periodic outbox drain & `control_dsn` offboard CLI). Production LAN TLS ingress, `:ro` CA cert `sslmode=verify-full`, and allowlisted External-Odoo / Node 2 vLLM egress layer on top via `docker-compose.private-vlan.override.yml.example` (`ESC-06`; zero `0.0.0.0/0` internet route; warm 24GB GPU required for live `<BACKTRACK>` inference).

## 5. Testing & Code Quality Bar
- Python 3.12+, strict `mypy` / `ruff` typing, Pydantic v2 contracts at every boundary.
- Every database invariant MUST ship with failing-first `pytest` + `Hypothesis` property-based tests proving constraint enforcement, tenant isolation, and zero-residue `SAVEPOINT` rollback (`>=90%` combined branch coverage).
