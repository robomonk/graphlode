# Graphlode Engineering Laws (v4.3 — Sprint 1 PoC & Holiday PoV Lock)

These repository invariants apply unconditionally across all design specifications, Elephant planning sessions, stateless Goldfish reviews, and implementation commits.

## 0. Canonical Source-of-Truth Hierarchy (Preventing v4.0 Drift)
1. **`AGENTS.md`** (this file) & **`docs/PRODUCT_INVARIANTS.md`** — Active v4.3 engineering & Sprint-1 scope laws.
2. **`docs/designs/*.md`** — Approved EGM module specifications.
3. **`founder/`** (`founder/CONTEXT.md`, `founder/idea.md`, `founder/board.md`, `founder/board/*.md`, `founder/offer.md`, `founder/pricing.md`, `founder/cfo.md`, `founder/numbers.json`, `founder/competitors.md`, `founder/panel/results.md`) — Canonical v4.2 empirical validation truth.
4. **Ignore `docs/archive/v4_0/`:** Archived v4.0 drafts (`graphlode_*_v4_0.md`, legacy root `idea.md` / `brief.md`) are historical snapshots ONLY and MUST NOT be used for architectural or pricing decisions.

## 1. Shipped Container SBOM & License Ceiling (<25 Pinned Permissive Packages)
- Customer-deployed containers MUST contain strictly `Apache 2.0`, `PostgreSQL`, `BSD`, or `MIT` runtime dependencies (`<25` top-level pinned packages in `pyproject.toml`, verified via `syft` and `trivy` in CI with zero compiler toolchains left in the final runtime stage, satisfying `founder/board.md` Gate #2 and `founder/offer.md` Bonus 1).
- Zero `GPLv3`, `AGPLv3`, `SSPL`, fair-code (`n8n` Sustainable Use License), or `LGPLv3` Odoo packages inside the shipped customer appliance. (`Headless Odoo 19` runs strictly in Graphlode's external Stage-A R&D Foundry ontology compiler, NEVER inside the customer container.)

## 2. Single-Engine Database & Atomic Savepoint Invariants
- Single `PostgreSQL 17` process co-locating `graphlode.ledger` (strictly 6 native C-constraint tables), `Apache AGE v1.7`, and `pgvector`.
- `FORCE ROW LEVEL SECURITY` (`current_setting('graphlode.tenant_id', true)`) enforced on every multi-tenant relational table, paired with per-tenant AGE graph isolation (`ag_<tenant_slug>`); zero superuser connections in application workers.
- All speculative agent evaluations and `Harness2` 50-ticket historical regression probes MUST execute inside a single pinned `psycopg3` connection `SAVEPOINT` (`commit=False` default; `<1ms` per candidate branch, `<50ms` per 50-ticket behavioral-contrast probe).

## 3. External-Odoo Safety & Non-Leakage Invariants
- Zero custom `ir.ui.view` XML modules installed inside customer External-Odoo instances and zero technician browser extensions on endpoints (`founder/offer.md` §2).
- All outbound External-Odoo `mail.message` writes MUST hardcode internal-note visibility (`subtype_xmlid='mail.mt_note'`, zero external/portal `partner_ids`) enforced by a deterministic pre-flight guard that raises `PublicChatterLeakError` if any portal or public recipient flag is present.

## 4. Network Profile Separation (`founder/board.md` Gate #4)
- `archive-pov` profile: Literal Docker `network_mode: "none"` (offline exported ZIP/PDF staging diagnostic per `founder/offer.md` Bonus 2; quantized CPU fallback permitted for asynchronous batch jobs).
- `private-vlan` profile: Docker `internal: true` bridge + explicit firewall egress allowlist restricted strictly to the customer's internal Odoo RPC endpoint and local LAN SDM Workbench ingress (zero `0.0.0.0/0` internet route; warm 24GB GPU required for live `<BACKTRACK>` inference).

## 5. Testing & Code Quality Bar
- Python 3.12+, strict `mypy` / `ruff` typing, Pydantic v2 contracts at every boundary.
- Every database invariant MUST ship with failing-first `pytest` + `Hypothesis` property-based tests proving constraint enforcement, tenant isolation, and zero-residue `SAVEPOINT` rollback.