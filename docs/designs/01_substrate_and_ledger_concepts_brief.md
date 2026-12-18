# Concepts Brief: `01_substrate_and_ledger` (Sovereign PostgreSQL 17 World Model & Bi-Temporal Substrate)

- **Status:** Draft v0.1 (Aligned to Exact Repo Tree — Ready for `/egm:egm-draft`)
- **Entity:** Huginn Pty Ltd (trading as Graphlode)
- **Target Sprint Gate:** Gate 1 (December 19, 2026 — AU & ME External-Odoo MSP/MSSP Board PoC)
- **Governing Repo Contracts:** `AGENTS.md` (v4.3), `docs/PRODUCT_INVARIANTS.md` (v4.3), `founder/board.md` (Gates #1, #2, #4, #5, #6), `founder/offer.md` (Bonus 1–3), `founder/cfo.md`

---

## 1. Overview & Anchored Feature Hypothesis
`01_substrate_and_ledger` delivers Graphlode's single-process data, conservation-physics, and bi-temporal memory foundation inside one hardened `PostgreSQL 17` container (`Apache AGE v1.7` + `pgvector` + 6 C-constraint relational tables in schema `graphlode`), shipped with zero `Headless Odoo` runtime bloat (`<25` pinned permissive dependencies passing `syft`/`trivy` CISO audits per `founder/board.md` Gate #2 and `founder/offer.md` Bonus 1) and dual Docker Compose network profiles (`archive-pov` literal `network_mode: "none"` vs. `private-vlan` zero-internet internal bridge per `founder/board.md` Gate #4). By combining per-tenant Row-Level Security and per-tenant AGE graph schemas with C-level `DEFERRABLE` double-entry conservation triggers and timezone-aware ANZ/UAE/KSA workweek calendars, it provides a `<1ms` binary correctness oracle (`Value(y') in {0, 1}`) for speculative `SAVEPOINT` dry-runs and `<50ms` 50-ticket historical regression probes.

---

## 2. Goals & Non-Goals

### Goals
1. **Single-Engine Co-Location:** Run relational conservation tables (`graphlode.*`), OpenCypher provenance graphs (`Apache AGE v1.7`), and multilingual English/Arabic runbook/clause semantic embeddings (`pgvector v0.8+`) inside one `PostgreSQL 17` instance to eliminate distributed two-phase commit hazards and enable single-connection `SAVEPOINT` rollbacks.
2. **Hermetic Multi-Tenant & Prompt-Injection Isolation (`founder/offer.md` Obstacle #13):** Enforce `FORCE ROW LEVEL SECURITY` across all 6 relational tables using a non-superuser application role (`graphlode_app`) plus isolated per-tenant AGE graph namespaces (`ag_<tenant_slug>`) so inbound ticket prompt injection can never traverse another client's MSAs or chatter.
3. **Deterministic Conservation Physics (`Value(y') in {0, 1}`):** Enforce balanced hours (`SUM(debit_hours) == SUM(credit_hours)`), disaggregated `realization_class` (`HARD_EXTERNAL_CASH` vs. `INTERCEPTED_SALARIED_HOURS` vs. `QBR_GOODWILL_MEMO` per `founder/board.md` Gate #6), non-negative prepaid block burndowns, engineer security clearance gates (`DISP`, `NV1`, `NCA_CLEARED`, `NESA_CLEARED`), mandatory SDM contract ruleset sign-off (`SDM_SIGNED_OFF`), bi-temporal waiver validity (`t_valid_from <= service_timestamp <= t_valid_to`), and per-tenant cryptographic SHA-256 hash chaining.
4. **ANZ & GCC Multi-Jurisdiction Calendar Physics (`founder/offer.md` Bonus 3):** Natively evaluate `ANZ_MON_FRI` (`AUD`), `UAE_MON_FRI_FRI_PRAYER` (`AED`, including Friday prayer windows), and `KSA_SUN_THU` (`SAR`, plus holiday overrides) inside deterministic SQL functions without external runtime APIs.
5. **CISO-Auditable Container Footprint (`founder/board.md` Gate #2):** Multi-stage Docker build (`postgres:17-bookworm`) stripping all C/LLVM build toolchains from the final runtime image and keeping top-level Python runtime dependencies `<25` (`Apache 2.0` / `MIT` / `PostgreSQL` / `BSD` only).

### Non-Goals (Strictly Out of Scope for `01`)
- Bundling `Headless Odoo 19` (`LGPLv3`) inside the customer appliance container (runs strictly in Graphlode's external Central Stage-A Foundry per `founder/board.md` Gate #2).
- External API polling, PDF OCR parsing, or `mail.message` RPC writebacks (owned by `02` Outbox and `03` Adapters).
- LLM planning, `vLLM` orchestration, or `Harness2` rule generation (owned by `04`).

---

## 3. Seven-Lens Goldfish Skeptic Analysis & Mitigations

| Goldfish Lens | Skeptical Challenge Raised | Architectural Resolution Adopted |
| :--- | :--- | :--- |
| **1. Contrarian / YAGNI** | *Do you even need `Apache AGE` in Sprint 1 if relational foreign keys + `JSONB` + `pgvector` handle 1-hop ticket-to-clause links?* | **Keep AGE, Narrow Its Job:** Multi-hop causal chains (`Ticket -> CI Asset -> Historical Ticket -> Chatter Promise -> Superseded SOW Rider -> Base MSA Clause`) become brittle recursive CTE spaghetti in pure SQL. Keep `TSTZRANGE` validity windows on Table #6 (`domain_entities`) so hot-path `<50ms` trigger checks run in C-level GiST/B-Tree indexes while AGE serves multi-hop graph traversal and Cypher provenance citations. |
| **2. Cost, Quota & Latency** | *A global SHA-256 hash chain on `conservation_ledger` serializes every concurrent insert and breaks on `SAVEPOINT` `BIGSERIAL` sequence gaps.* | **Per-Tenant Monotonic Hash Chain:** Partition the hash chain by `tenant_id` (`tenant_seq BIGINT` incremented via `pg_advisory_xact_lock(hashtext(tenant_id))` + current tail lookup). Concurrent tenants never contend, and `ROLLBACK TO SAVEPOINT` leaves zero sequence or hash gaps. |
| **3. UX & Dev Ergonomics** | *Raw PostgreSQL trigger exceptions emit cryptic `P0001` strings that break `<ERROR_ANALYSIS>` parsing and confuse zero-SSH SDM admins.* | **Structured SQLSTATE + JSON Error Payloads:** Map every domain violation to a dedicated `GLxxx` custom `SQLSTATE` (`GL001`=`LedgerImbalanceError`, `GL002`=`RulesetUnsignedError`, `GL003`=`ClearanceMismatchError`, `GL004`=`WaiverExpiredError`, `GL005`=`EntitlementMismatchError`, `GL006`=`BlockHoursExhaustedError`) with structured JSON `DETAIL` payloads. |
| **4. Migration & Rollback** | *How do air-gapped (`network_mode: "none"`) customer VPCs apply schema updates safely without Alembic/ORM dependency bloat?* | **Idempotent Pure-SQL Numbered Migrations:** Use a 60-line zero-dependency `psycopg3` migration runner executing checksummed `sql/migrations/0001_*.sql` inside a single transaction. |
| **5. Observability & Zero-SSH SRE** | *When a trigger rejects a batch inside a zero-SSH KSA or DISP enclave (`founder/board.md` Shared Risk #1), how does the MSP admin or SDM diagnose what failed?* | **Self-Diagnosing Health & Diagnostic Functions:** Expose read-only SQL diagnostic functions (`graphlode.verify_chain_integrity(tenant_id)`, `graphlode.explain_constraint_failure(payload)`) surfaced directly in the local LAN Workbench Diagnostics tab—zero SSH needed. |
| **6. Long-Term Tech Debt** | *A single shared `Apache AGE` graph across 150 tenants risks Cypher cross-tenant leakage and makes single-client GDPR/PDPL deletion painful.* | **Per-Tenant AGE Graph Namespace (`ag_<tenant_slug>`):** Provision one AGE graph per `tenant_id`. Guarantees physical graph isolation against Cypher injection and enables instant single-command `drop_graph('ag_...', true)` tenant offboarding. |
| **7. Inventive Catalyst** | *Can Table #6 unify `Apache AGE` untyped `agtype` provenance with `<0.1ms` PostgreSQL C-level `TSTZRANGE` triggers without adding a 7th table?* | **Unified Bi-Temporal Anchor on `domain_entities`:** Add `valid_window TSTZRANGE`, `tx_recorded_at TIMESTAMPTZ`, `tx_superseded_at TIMESTAMPTZ`, `embedding vector(1024)`, and `age_element_id BIGINT` directly onto Table #6 (`graphlode.domain_entities`). |

---

## 4. Alternatives Weighed
1. **Stock `postgres:17` + External Neo4j/FalkorDB Container:** Rejected. Violates single-`SAVEPOINT` atomicity (requires 2PC) and introduces `GPLv3` (Neo4j Community) or `SSPL` (FalkorDB) license contamination.
2. **Bundling Headless Odoo 19 Inside Customer Container:** Rejected for customer appliance (`founder/board.md` Gate #2). Pulls 80+ `LGPLv3`/system dependencies (`lxml`, `reportlab`, `pillow`), breaking the `<25`-dependency CISO SBOM pledge (`founder/offer.md` Bonus 1).
3. **Single Shared Multi-Tenant AGE Graph vs. Per-Tenant AGE Graphs:** Selected **Per-Tenant AGE Graphs** (`ag_<tenant_slug>`) paired with relational `FORCE ROW LEVEL SECURITY` on all 6 `graphlode.*` tables for defense-in-depth against prompt-injected Cypher queries.

---

## 5. Key Decisions Ready for `/egm:egm-draft`
1. **Runtime Base OS:** Multi-stage `postgres:17-bookworm` (`debian:bookworm-slim`) compiling `Apache AGE v1.7.0` + `pgvector v0.8.0` in stage 1 and copying only `.so`/`.sql`/`.control` artifacts into stage 2.
2. **Multilingual Embedding Dimension:** `vector(1024)` (`BAAI/bge-m3`, `MIT` license) supporting bilingual Arabic/English GCC contracts and ANZ technical English natively.
3. **Hard vs. Salaried Ledger Disaggregation:** `realization_class` column (`HARD_EXTERNAL_CASH`, `INTERCEPTED_SALARIED_HOURS`, `QBR_GOODWILL_MEMO`) enforced directly on `graphlode.conservation_ledger` (`founder/board.md` Gate #6).
