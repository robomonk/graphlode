# Graphlode Engineering Laws (v4.3 — Sprint 1 PoC & Holiday PoV Lock)

1. **Shipped Container SBOM Ceiling (<25 Pinned Permissive Packages):**
   - Customer-deployed containers MUST contain strictly `Apache 2.0`, `PostgreSQL`, `BSD`, or `MIT` runtime dependencies (`<25` top-level pinned packages, verified via `syft` and `trivy` in CI).
   - Zero `GPLv3`, `AGPLv3`, `SSPL`, fair-code (`n8n`), or `LGPLv3` Odoo packages inside the shipped customer appliance (`Headless Odoo 19` runs strictly in the external Stage-A Foundry ontology compiler, NEVER in the customer container).
2. **Database & Atomic Savepoint Invariants:**
   - Single `PostgreSQL 17` engine co-locating `graphlode.ledger` (6 native C-constraint tables), `Apache AGE v1.7`, and `pgvector`.
   - `FORCE ROW LEVEL SECURITY` (`graphlode.tenant_id`) on every tenant table; zero superuser queries in application workers.
   - All speculative reasoning and `Harness²` 50-ticket historical probes MUST execute inside a single pinned `psycopg3` connection `SAVEPOINT` (`commit=False` default; `<1ms` per branch, `<50ms` per 50-ticket probe).
3. **External-Odoo Safety & Non-Leakage Invariants:**
   - Zero custom `ir.ui.view` XML edits installed inside customer Odoo instances and zero technician browser extensions.
   - Outbound Odoo chatter writes MUST hardcode `subtype_xmlid='mail.mt_note'` (internal note only) enforced by a deterministic Python assertion that raises `PublicChatterLeakError` if any external/portal recipient flag is present.
4. **Network Mode Separation:**
   - `archive-pov` profile: literal Docker `network: none` (offline ZIP/PDF staging diagnostic; CPU-fallback allowed).
   - `private-vlan` profile: `internal: true` bridge + explicit customer-Odoo RPC & LAN Workbench ingress only (zero `0.0.0.0/0` internet egress; GPU required for `<BACKTRACK>` live inference).
