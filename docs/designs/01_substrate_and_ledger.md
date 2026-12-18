# 01: Sovereign PostgreSQL 17 Substrate & Double-Entry Conservation Ledger (`01_substrate_and_ledger`)

*   **Author:** rsabawi
*   **Status:** Approved *(Amended by Specs `06`–`10` for `v0.2.1`: 7 ratified core tables, `sql/functions/*.sql`, `graphlode_graph_writer`, deferred commit-time chain sealing + `chain_checkpoints`)*
*   **Date:** 2026-12-08

--------------------------------------------------------------------------------

## Overview

`01_substrate_and_ledger` defines the single-process database container, dual-profile network isolation, four-role privilege model, six-table relational schema, per-tenant bi-temporal graph layout, deferred conservation triggers, regional work-calendar SQL functions, zero-ORM migration runner, and property-based verification suite for Graphlode's customer appliance.

The substrate runs `PostgreSQL 17` (`postgres:17-bookworm`), `Apache AGE v1.7.0` (`ag_catalog`), `pgvector v0.8.0` (`extensions`), `btree_gist` (`extensions`), and six relational tables in schema `graphlode` inside one container with zero compiler toolchains and fewer than 25 top-level pinned Python runtime packages ([AGENTS.md](../../AGENTS.md) §1). It excludes `Headless Odoo 19` (`LGPLv3`) from the shipped customer image. Four downstream Sprint 1 specifications depend on this substrate as a binary correctness oracle ($\text{Value}(y') \in \{0, 1\}$):

*   `02_savepoint_sandbox_and_undo.md` — `SAVEPOINT` dry-run HTTP boundary, `[60-Second Undo Last Rule]` Git rollback orchestrator, and `mail.mt_note` Transactional Outbox worker.
*   `03_odoo_adapter_and_scrubber.md` — External-Odoo RPC polling, offline archive bundle ingestion, PDF Master Services Agreement (MSA) / Statement of Work (SOW) OCR extraction, and `graphlode_scrub.py` pseudonymization.
*   `04_runtime_egm_and_fast_cards.md` — Runtime *Elephant-Goldfish Model* (`EGM`, pairing a stateful *Elephant* planner with stateless *Goldfish* verifiers), `<150 ms` P1 runbook cards, live `<BACKTRACK>` branch rollback when PostgreSQL rejects a candidate transaction, and `Harness2` (offline/pre-activation replay engine running a `50-ticket behavioral-contrast probe` against 50 historical tickets inside one rolled-back `SAVEPOINT`).
*   `05_workbench_and_dual_scorecard.md` — Local-VPC Service Delivery Manager (`SDM`) Workbench and Dual-Column Executive Scorecard.

Speculative transactions execute inside a single pinned `psycopg3` connection `SAVEPOINT` in `<1 ms` p95 per candidate branch and `<50 ms` p95 per 50-ticket regression probe on reference hardware (`Node 1`: `8 vCPU / 32 GB RAM / NVMe`).

## The Problem

Regulated mid-market Managed Service Providers (MSPs) and Managed Security Service Providers (MSSPs) across Australia and New Zealand (`APRA CPS 230` / `CRS 230.0`, `DISP`, ASD Essential Eight) and the GCC (`UAE NESA` / `ADHICS`, `KSA NCA ECC` / `PDPL`) deliver 70%–85% of recurring revenue under flat-fee "All-You-Can-Eat" (AYCE) contracts while running External Odoo as their frontline ticketing and billing system. Two operational failures drain the same finite pool of senior L2/L3 engineering hours:

1.  **Uncontrolled AYCE scope drift and SLA breaches:** Informal Account Manager waivers buried in `mail.message` ticket chatter collide with MSA exclusion clauses, expired SOW onboarding riders, and engineer security clearance rules (`DISP`, `NV1`, `NCA_CLEARED`, `NESA_CLEARED`). Existing workflow tools (`Rewst`, `Pia`, `n8n`) execute stateless API calls without a transactional ledger, bi-temporal waiver validity checks, or rollback-safe dry-runs.
2.  **Sovereignty, SBOM, and multi-tenant isolation blockers:** Public cloud AI tools fail CISO audits because customer ticket text and PDF MSAs leave the country or route through US hyperscaler subprocessors. Splitting relational data, graph provenance, and vector search across separate containers (for example, PostgreSQL plus Neo4j or FalkorDB) breaks single-connection `SAVEPOINT` atomicity and introduces `GPLv3` or `SSPL` licenses. Bundling `Headless Odoo 19` inside the customer container pulls 80+ transitive packages, breaking the `<25`-dependency signed SBOM commitment ([founder/board.md](../../founder/board.md) Gate #2; [founder/offer.md](../../founder/offer.md) Bonus 1).

This design resolves both failures by co-locating native PostgreSQL C-engine constraints (`CHECK`, `FOREIGN KEY`, `EXCLUDE USING gist`), PL/pgSQL `DEFERRABLE` conservation triggers, per-tenant `Apache AGE` graphs, and multilingual `pgvector` embeddings inside one hardened `PostgreSQL 17` container with `FORCE ROW LEVEL SECURITY`, per-tenant SHA-256 hash chaining, and zero-SSH chain-verification SQL functions.

## Goals

*   **Single-Engine Co-Location & Savepoint Atomicity:** Co-locate six `graphlode.*` relational tables, `Apache AGE v1.7.0` OpenCypher graphs, and `pgvector v0.8.0` (`vector(1024)`) embeddings in one `PostgreSQL 17` instance so speculative evaluations execute inside a single pinned `psycopg3` `SAVEPOINT` (`<1 ms` p95 per branch, `<50 ms` p95 per 50-ticket behavioral-contrast probe on `Node 1`) with zero post-rollback state or sequence residue.
*   **Row-Level & Per-Tenant Graph Isolation:** Enforce `FORCE ROW LEVEL SECURITY` (`current_setting('graphlode.tenant_id', true)`) across all six relational tables for a non-superuser `graphlode_app` role, paired with physically separated per-tenant `Apache AGE` graph namespaces (`ag_<tenant_id>`) accessed only through a session-GUC-bound `graphlode.exec_cypher` wrapper that mandates `$1` (`p_params`) parameterization and per-call 128-bit random dollar-quote tags.
*   **Deterministic Conservation & Realization Disaggregation:** Enforce native SQL constraints and PL/pgSQL `DEFERRABLE INITIALLY DEFERRED` `CONSTRAINT TRIGGER` checks on every ledger batch asserting balanced hours ($\sum \text{debit\_hours} = \sum \text{credit\_hours}$), mandatory `realization_class` disaggregation (`HARD_EXTERNAL_CASH`, `INTERCEPTED_SALARIED_HOURS`, `QBR_GOODWILL_MEMO`), net non-negative prepaid block caps, engineer tenant-allowlist and clearance matching, `SDM_SIGNED_OFF` and active-window contract gating, bi-temporal waiver bounds ($t_{\text{valid\_from}} \le \text{service\_timestamp} < t_{\text{valid\_to}}$), and per-tenant advisory-locked SHA-256 hash chaining (`GL001`–`GL008` custom `SQLSTATE` codes with JSON `DETAIL`).
*   **Multi-Jurisdiction Calendar Evaluation in SQL:** Evaluate `ANZ_MON_FRI`, `UAE_MON_FRI_FRI_PRAYER` (including Friday prayer windows), and `KSA_SUN_THU` (plus tenant holiday overrides) across ANZ (`AUD`, `NZD`) and GCC (`AED`, `SAR`, `QAR`, `BHD`, `KWD`, `OMR`) tenants inside deterministic `STABLE` PostgreSQL functions with zero external API calls.
*   **CISO-Auditable Container & Dual Network Profiles:** Ship a multi-stage `postgres:17-bookworm` build stripping all C/LLVM toolchains from the runtime stage, keeping top-level runtime Python dependencies `<25` verified via `syft`/`trivy`, and exposing profile-scoped Docker Compose services for `archive-pov` (`network_mode: "none"` over a shared Unix-domain socket volume) and `private-vlan` (`internal: true` bridge with zero default internet route).
*   **Zero-ORM Air-Gapped Migrations & Failing-First Property Verification:** Apply checksummed pure-SQL migrations via a zero-ORM `psycopg3` runner and verify every database invariant with failing-first `pytest` + `Hypothesis` property-based tests.

## Non-Goals

*   Bundling `Headless Odoo 19` (`LGPLv3`) inside the shipped customer appliance container (`Headless Odoo 19` runs exclusively inside Graphlode's external Central Stage-A R&D Foundry—an offline build-time ontology compiler outside customer networks).
*   Implementing External-Odoo RPC polling, offline archive bundle ingestion, PDF MSA/SOW OCR parsing, or `graphlode_scrub.py` PII pseudonymization (owned by `03_odoo_adapter_and_scrubber.md`).
*   Implementing the `/rpc/v1/sandbox/dry_run` HTTP endpoint, `[60-Second Undo Last Rule]` Git rollback orchestrator, or `mail.mt_note` Transactional Outbox worker and post-commit Odoo receipt tracking (owned by `02_savepoint_sandbox_and_undo.md`).
*   Implementing `vLLM` model serving, *Elephant*/*Goldfish* LLM reasoning loops, `<150 ms` runbook card generation, or `Harness2` skill compilation (owned by `04_runtime_egm_and_fast_cards.md`).
*   Supporting `adapter_halopsa`, ConnectWise, Autotask, ServiceNow, or `Act-II` non-MSP vertical expansion schemas during Sprints 1–2 (frozen by [docs/PRODUCT_INVARIANTS.md](../PRODUCT_INVARIANTS.md) §2.1).

## Open Questions

None. Non-superuser `Apache AGE` graph lifecycle isolation, removal of legacy `odoo_*_id` foreign keys, four-role separation (`graphlode_control` replacing user-settable privilege GUCs), `pg_catalog`-native UUID/SHA-256 primitives, and outbox writeback ownership are locked in the Technical Plan below.

## Critical User Journeys (CUJs)

### CUJ 1: CISO Container Audit & Dual-Profile Deployment Verification

*   **Given**: A regulated ANZ (`DISP` / `CPS 230`) or GCC (`KSA NCA ECC` / `UAE NESA`) CISO receives the Graphlode container images and Docker Compose manifest prior to a 7-day Proof of Value.
*   **When**: The CISO runs `scripts/verify_sbom.sh` (`syft` + `trivy`) against `graphlode-db:latest` and `graphlode-app:latest`, then starts either `docker compose --profile archive-pov up -d` for offline archive replay or `docker compose --profile private-vlan up -d` for internal-LAN evaluation.
*   **Then**: The SBOM reports `<25` top-level pinned runtime Python packages (`2` in Module `01`: `pydantic` [`MIT`] and dynamically imported `psycopg[binary]` [`LGPL-3.0-only` client driver mandated by [AGENTS.md](../../AGENTS.md) §2]), zero `GPLv3`/`AGPLv3`/`SSPL`/fair-code (`Sustainable Use License`) or `LGPLv3` Odoo packages, and zero C/LLVM compiler binaries (`gcc`, `clang`, `make`, `bison`, `flex`) in Stage 2; both `db-archive` and `migrator-archive` report Docker `NetworkMode == "none"` while communicating strictly over the `graphlode_pgsock` Unix-domain socket volume; and `private-vlan` attaches `db-vlan` and `migrator-vlan` solely to `graphlode_internal` (`Internal == true`) with zero host port bindings or `0.0.0.0/0` internet route.

### CUJ 2: Speculative Savepoint Rejection with Deterministic `GLxxx` Precedence

*   **Given**: Tenant `tenant_me_014` (`UAE_MON_FRI_FRI_PRAYER`, `required_clearances = {'NESA_CLEARED'}`) has an `SDM_SIGNED_OFF` AYCE agreement (`valid_window = '[2026-01-01, 2027-01-01)'`) and an expired chatter waiver in `graphlode.domain_entities` (`entity_type = 'waiver'`, `valid_window = '[2026-09-01, 2026-09-10)'`, `age_element_id = 844724930131969` linking to the corresponding `Waiver` vertex in `ag_tenant_me_014`).
*   **When**: A worker opens a `psycopg3` transaction as `graphlode_app`, runs `SET LOCAL graphlode.tenant_id = 'tenant_me_014'`, issues `SAVEPOINT sp_01`, inserts a balanced two-row ledger batch (`service_timestamp = '2026-10-15T09:00:00Z'`) assigning a cleared engineer while citing the expired waiver, and runs `SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE`.
*   **Then**: Following deterministic evaluation precedence (`GL001` → `GL006`), PostgreSQL evaluates relational indexes exclusively (zero Cypher overhead in the trigger hot path) and raises `SQLSTATE 'GL004'` (`WaiverExpiredError`) in `<1 ms` p95 with a JSON `DETAIL` payload naming `provenance_entity_uid`, `age_element_id` (`844724930131969`), `service_timestamp`, and `valid_window`; after `ROLLBACK TO SAVEPOINT sp_01; RELEASE SAVEPOINT sp_01; SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;`, zero rows remain in `graphlode.conservation_ledger`, `tenant_seq` has zero gaps, and subtransaction depth returns to `0`.

### CUJ 3: Zero-SSH Integrity Audit & Single-Tenant PDPL/GDPR Offboarding

*   **Given**: An MSP operates 100 client tenants inside an air-gapped in-country VPC with zero Graphlode SSH access, and one client (`tenant_sa_009`) requests a compliance audit followed by contract termination and data erasure under `KSA PDPL`.
*   **When**: The MSP administrator triggers `graphlode.verify_chain_integrity('tenant_sa_009')` from the local LAN Workbench Diagnostics tab (connected as `graphlode_app`), and subsequently confirms tenant offboarding in the Workbench Admin control plane (which connects via the isolated zero-DDL `graphlode_control` pool and invokes `graphlode.deprovision_tenant_graph('tenant_sa_009')`).
*   **Then**: `verify_chain_integrity` recomputes every `pg_catalog.sha256` `row_hash` across `tenant_sa_009`'s monotonic `tenant_seq` and returns `valid = true` with zero cross-tenant scans; `deprovision_tenant_graph` scrubs `'tenant_sa_009'` from `capacity_allocations.allowed_tenant_ids`, deletes `tenant_sa_009`'s relational rows in reverse-FK order under owner `FOR DELETE` RLS policies, and drops `ag_tenant_sa_009` via `ag_catalog.drop_graph('ag_tenant_sa_009', true)` without affecting any other tenant's graph, hash chain, or active transactions.

## Technical Plan (Architecture)

### 1. System Topology & Dual-Profile Container Isolation

All persistent state, relational constraints, bi-temporal graph vertices/edges, and multilingual embeddings run inside a single hardened `PostgreSQL 17` container (`graphlode-db:latest`) built via a two-stage `Dockerfile` (`postgres:17-bookworm`).

```text
+-------------------------------------------------------------------------------+
| DOCKER COMPOSE PROFILES                                                       |
|                                                                               |
|  Profile A: archive-pov                    Profile B: private-vlan            |
|  - Services: db-archive, migrator-archive  - Services: db-vlan, migrator-vlan |
|  - network_mode: "none" on BOTH containers - Network: graphlode_internal      |
|  - IPC via shared Unix-socket volume         (internal: true; zero 0.0.0.0/0  |
|    graphlode_pgsock:/var/run/postgresql      default route, zero host ports)  |
|  - Offline ZIP/PDF diagnostic; CPU allowed - TLS enabled; warm 24GB GPU (04)  |
+--------------------------------------+----------------------------------------+
                                       |
                                       v
+-------------------------------------------------------------------------------+
| CONTAINER: graphlode-db:latest (postgres:17-bookworm runtime, zero compilers) |
| Extensions: age v1.7.0 (ag_catalog), vector v0.8.0 & btree_gist (extensions)  |
| search_path: pg_catalog, ag_catalog, graphlode, extensions                    |
|                                                                               |
|  4-Role Privilege Model (Zero User-Settable Privilege GUCs):                  |
|  1. graphlode_migrator (boot/upgrade init container DDL superuser ONLY)       |
|  2. graphlode_owner    (NOLOGIN; owns schema `graphlode` + SECURITY DEFINER)  |
|  3. graphlode_control  (zero-DDL control plane: roster sync & offboarding)    |
|  4. graphlode_app      (tenant workers; NOBYPASSRLS; zero ag_<tenant> USAGE)  |
|                                                                               |
|  +-----------------------------------+   +----------------------------------+ |
|  | Schema `graphlode` (6 tables)     |   | Per-Tenant AGE Schemas           | |
|  | FORCE ROW LEVEL SECURITY          |   | ag_<tenant_id> (1 per tenant)    | |
|  | 1. tenants                        |   | Accessed ONLY via                | |
|  | 2. agreements (GiST window)       |<->| graphlode.exec_cypher(cypher, p) | |
|  | 3. work_events (composite unique) |   | (128-bit UUID nonce dollar-tag)  | |
|  | 4. capacity_allocations           |   +----------------------------------+ |
|  | 5. domain_entities (vector 1024)  |                                        |
|  | 6. conservation_ledger (sha256)   |   +----------------------------------+ |
|  +-----------------------------------+   | STABLE SQL Functions             | |
|                                          | - classify_rate_tier             | |
|                                          | - is_business_time               | |
|                                          | - verify_chain_integrity         | |
|                                          +----------------------------------+ |
+-------------------------------------------------------------------------------+
```

*   **Multi-Stage Database Image (`docker/db/Dockerfile`):**
    *   **Stage 1 (`builder`, `postgres:17-bookworm`):** Installs `build-essential`, `bison`, `flex`, `postgresql-server-dev-17`, `ca-certificates`, and `curl`. Downloads pinned source archives with SHA-256 verification for `Apache AGE v1.7.0` (`Apache-2.0`) and `pgvector v0.8.0` (`PostgreSQL` license), compiles both against PG17 headers, and stages `.so`, `.sql`, and `.control` artifacts into `/opt/pg-ext`.
    *   **Stage 2 (`runtime`, `postgres:17-bookworm`):** Copies only `/opt/pg-ext` into `/usr/lib/postgresql/17/lib/` and `/usr/share/postgresql/17/extension/`, installs `/etc/postgresql/postgresql.conf`, `/etc/postgresql/pg_hba.conf`, and `/docker-entrypoint-initdb.d/00_init_tls_and_config.sh` (which provisions self-signed VPC TLS `server.crt` / `server.key` (`0600`, owned by `postgres`) inside `$PGDATA` on first init when external certs are not mounted), and invokes `postgres -c config_file=/etc/postgresql/postgresql.conf -c hba_file=/etc/postgresql/pg_hba.conf`. No compiler binaries (`gcc`, `g++`, `clang`, `make`, `bison`, `flex`) or apt caches remain in Stage 2.
*   **Dedicated `extensions` Schema & Zero `pgcrypto` Surface:** `age` installs into its required `ag_catalog` schema; relocatable extensions `vector` and `btree_gist` install into a dedicated `extensions` schema (`GRANT USAGE ON SCHEMA extensions TO PUBLIC`). `pgcrypto` is omitted altogether in favor of built-in `PostgreSQL 17` `pg_catalog.gen_random_uuid()` and `pg_catalog.sha256()`. Both database defaults and all `SECURITY DEFINER` wrappers pin `search_path = pg_catalog, ag_catalog, graphlode, extensions` (retaining `ag_catalog` explicitly as required by `Apache AGE v1.7.0` `create_graph` and `cypher` planner hooks).
*   **Python Runtime SBOM Ceiling (`<25` Top-Level Pinned Packages):** The companion Python runtime image (`graphlode-app:latest`, `python:3.12-slim-bookworm`) pins `2` top-level runtime dependencies in Module `01` (`pydantic==2.14.4` [`MIT`] and dynamically imported `psycopg[binary]==3.3.9` [`LGPL-3.0-only` client driver mandated by [AGENTS.md](../../AGENTS.md) §2]), leaving 22 slots in the `<25` package budget for Modules `02`–`05`. CI (`scripts/verify_sbom.sh`) validates both images with `syft` and `trivy`, rejecting any `GPLv3`, `AGPLv3`, `SSPL`, fair-code (`Sustainable Use License`), or `LGPLv3` Odoo/non-allowlisted package.

### 2. Four-Role Security Model & Session-Bound `Apache AGE` Isolation

Authorization transitions bind exclusively to PostgreSQL role identities (`CURRENT_USER`), eliminating user-settable two-part `SET LOCAL` privilege GUCs. Runtime tenant workers connect exclusively as `graphlode_app` (`LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`) and execute `SET LOCAL graphlode.tenant_id = '<tenant_id>'` at transaction start.

| Role | Login | Privileges | Prohibited Actions |
| :--- | :--- | :--- | :--- |
| `graphlode_migrator` | Yes (`POSTGRES_USER`, boot/upgrade init container only) | Superuser used strictly by `graphlode/db/migrate.py` at boot/upgrade to create C extensions (`0001`), own `graphlode.schema_migrations`, sync SCRAM passwords for `graphlode_app`/`graphlode_control`, and execute `SET LOCAL ROLE graphlode_owner` for `0002`–`0005` DDL. | Credentials never mounted in long-running runtime worker or web containers. |
| `graphlode_owner` | No (`NOLOGIN`, `NOSUPERUSER`) | Owns schema `graphlode`, all 6 tables, all triggers, and all `SECURITY DEFINER` wrappers; holds `CREATE ON DATABASE`, `USAGE` on `ag_catalog`, `EXECUTE` on `ag_catalog` functions, `SELECT/INSERT/UPDATE/DELETE` on `ag_catalog` tables, and `USAGE/SELECT` on `ag_catalog` sequences. | Cannot accept direct client logins. |
| `graphlode_control` | Yes (isolated control-plane pool only) | `NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`; zero DDL; `USAGE` on `graphlode` and `extensions`; `SELECT/INSERT/UPDATE` on `graphlode.capacity_allocations` (engineer roster sync); `EXECUTE` on `graphlode.deprovision_tenant_graph(p_tenant_id)`. | Never used by tenant ticket ingestion, Cypher retrieval, or `SAVEPOINT` sandbox workers; zero `INSERT/UPDATE/DELETE` on tenant or ledger tables. |
| `graphlode_app` | Yes (runtime tenant & sandbox workers) | `NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`; `USAGE` on `graphlode`, `extensions`, and `ag_catalog` (type `ag_catalog.agtype` resolution only); `SELECT/INSERT/UPDATE` on `tenants`, `agreements`, `work_events`, `domain_entities` per RLS; `SELECT`-only on `capacity_allocations`; `SELECT/INSERT`-only on `conservation_ledger`; `EXECUTE` on `exec_cypher`, `classify_rate_tier`, `is_business_time`, `verify_chain_integrity`. | Zero `CREATE` on database; zero table/sequence/function privileges in `ag_catalog`; zero `USAGE` on any `ag_<tenant_id>` schema; zero `UPDATE/DELETE` on `capacity_allocations` or `conservation_ledger`; zero `BYPASSRLS`. |

*   **Automatic Per-Tenant Graph Provisioning (`graphlode.trg_provision_tenant_graph`):**
    *   `AFTER INSERT ON graphlode.tenants FOR EACH ROW`, declared `SECURITY DEFINER` owned by `graphlode_owner` with `SET search_path = pg_catalog, ag_catalog, graphlode, extensions`.
    *   Validates `NEW.tenant_id ~ '^[a-z0-9_]{3,48}$'` and `NEW.tenant_id = NULLIF(current_setting('graphlode.tenant_id', true), '')` (else raises `SQLSTATE 'GL007'` `TenantContextError`), invokes `ag_catalog.create_graph('ag_' || NEW.tenant_id)`, and pre-creates the 8 canonical vertex labels (`WorkEvent`, `Agreement`, `ContractClause`, `Waiver`, `ChatterPromise`, `Runbook`, `CIAsset`, `DomainEntity`) and 6 canonical edge labels (`GOVERNS`, `WAIVES`, `SUPERSEDES`, `CITES_PROVENANCE`, `AFFECTS_CI`, `RESOLVED_BY`).
*   **Zero-SSH Tenant Offboarding (`graphlode.deprovision_tenant_graph(p_tenant_id TEXT)`):**
    *   `SECURITY DEFINER` owned by `graphlode_owner` (`SET search_path = pg_catalog, ag_catalog, graphlode, extensions`), `EXECUTE` granted strictly to `graphlode_control` and `graphlode_migrator` (revoked from `PUBLIC` and `graphlode_app`).
    *   Validates `p_tenant_id ~ '^[a-z0-9_]{3,48}$'` (else `GL007`), binds `set_config('graphlode.tenant_id', p_tenant_id, true)`, removes `p_tenant_id` from `capacity_allocations.allowed_tenant_ids` via `array_remove`, deletes relational rows in exact reverse-FK order (`conservation_ledger` → `work_events` → `domain_entities` → `agreements` → `tenants`) under `CURRENT_USER = 'graphlode_owner'` `FOR DELETE` RLS policies, and drops `'ag_' || p_tenant_id` via `ag_catalog.drop_graph('ag_' || p_tenant_id, true)` if present.
*   **Session-Bound Cypher Gateway (`graphlode.exec_cypher`):**
    *   Signature: `graphlode.exec_cypher(p_cypher TEXT, p_params ag_catalog.agtype DEFAULT '{}'::ag_catalog.agtype) RETURNS SETOF ag_catalog.agtype`, declared `SECURITY DEFINER` owned by `graphlode_owner` with `SET search_path = pg_catalog, ag_catalog, graphlode, extensions`.
    *   Reads `current_setting('graphlode.tenant_id', true)` and validates `^[a-z0-9_]{3,48}$` (else `GL007`), deriving the target graph `'ag_' || tenant_id` solely from the session GUC.
    *   **128-Bit UUID Nonce Dollar-Quoting (`Apache AGE` C-Parser Safe):** Because `Apache AGE`'s `cypher_analyze.c` hook requires a literal dollar-quoted string constant as the second argument and `$1` (`USING p_params`) as the third, `exec_cypher` constructs a per-call random 38-character delimiter tag from `pg_catalog.gen_random_uuid()` (`$gl_<32_lowercase_hex>$`), asserts `strpos(p_cypher, v_tag) = 0` (raising `SQLSTATE 'GL008'` `CypherInjectionError` if matched), and executes `SELECT r FROM ag_catalog.cypher(<quoted_graph>, <v_tag><p_cypher><v_tag>, $1) AS (r ag_catalog.agtype)` via `RETURN QUERY EXECUTE ... USING p_params`. Unlike regex blacklists, this permits legitimate `;` and `$var$` characters inside Cypher queries while preventing SQL delimiter breakout across all ASCII and multibyte UTF-8 characters.
    *   **Single-Column `agtype` Return & Parameterization Contract:** Every Cypher query passed to `exec_cypher` (including mutating `CREATE`/`MERGE` queries and multi-entity reads) MUST end with a single-expression `RETURN` (wrapping multiple values in an `agtype` map or list, e.g., `RETURN {v: v, e: e}`), and all untrusted ticket/contract strings MUST be passed via `p_params` (`$param` placeholders) rather than string concatenation. Within `Apache AGE v1.7.0`, OpenCypher expressions operate strictly on the bound graph's backing label tables and cannot execute cross-schema `SELECT` or `COPY` SQL statements; `tests/db/test_rls_and_age_isolation.py` verifies that Cypher queries executed via `exec_cypher` cannot read `ag_<other_tenant>.*` relations.

### 3. Six-Table `graphlode` Relational Schema (PSA-Agnostic & Composite Same-Tenant FKs)

All six tables reside in schema `graphlode` (owned by `graphlode_owner`) with `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY`. Note on table numbering: `domain_entities` (Table #5 below) and `conservation_ledger` (Table #6 below) match the six-table ceiling in [AGENTS.md](../../AGENTS.md) §2 and [docs/PRODUCT_INVARIANTS.md](../PRODUCT_INVARIANTS.md) §2.1 (where `domain_entities` is nicknamed "Table #6" as the sixth ontology surface added to replace `Headless Odoo 19`). JSONB payload structure on `agreements.rate_card_matrix` and `domain_entities.canonical_payload` is validated at the Python Pydantic v2 boundary in downstream modules (`03`, `04`) so the SQL substrate requires zero DDL migrations when new contract or `Act-II` entity schemas are registered.

```sql
-- 1. TENANTS
CREATE TABLE graphlode.tenants (
    tenant_id           TEXT PRIMARY KEY CHECK (tenant_id ~ '^[a-z0-9_]{3,48}$'),
    external_system     TEXT NOT NULL CHECK (external_system ~ '^[a-z][a-z0-9_]{1,31}$'),
    external_tenant_ref TEXT NOT NULL,
    currency_code       CHAR(3) NOT NULL CHECK (currency_code ~ '^[A-Z]{3}$'),
    work_calendar_code  TEXT NOT NULL CHECK (work_calendar_code IN ('ANZ_MON_FRI', 'UAE_MON_FRI_FRI_PRAYER', 'KSA_SUN_THU')),
    timezone_iana       TEXT NOT NULL,  -- Validated against pg_catalog.pg_timezone_names by BEFORE trigger
    holiday_dates       DATE[] NOT NULL DEFAULT '{}',
    regulatory_profile  TEXT[] NOT NULL DEFAULT '{}',
    required_clearances TEXT[] NOT NULL DEFAULT '{}',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (external_system, external_tenant_ref)
);

-- 2. AGREEMENTS (Non-overlapping GiST validity windows + Service Delivery Manager [SDM] Sign-Off Gate)
CREATE TABLE graphlode.agreements (
    agreement_id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id               TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    external_system         TEXT NOT NULL CHECK (external_system ~ '^[a-z][a-z0-9_]{1,31}$'),
    external_agreement_ref  TEXT NOT NULL,
    archetype               TEXT NOT NULL CHECK (archetype IN ('AYCE', 'PREPAID_BLOCK', 'RETAINER', 'TM')),
    valid_window            TSTZRANGE NOT NULL CHECK (NOT isempty(valid_window) AND lower(valid_window) IS NOT NULL),
    monthly_mrr             NUMERIC(14,2) NOT NULL CHECK (monthly_mrr >= 0),
    target_ehr_floor        NUMERIC(10,2) NOT NULL CHECK (target_ehr_floor > 0),  -- Effective Hourly Rate (EHR) floor
    prepaid_hours_cap       NUMERIC(10,2) NOT NULL DEFAULT 0.0 CHECK (prepaid_hours_cap >= 0),
    rate_card_matrix        JSONB NOT NULL,
    ruleset_status          TEXT NOT NULL DEFAULT 'DRAFT_UNVERIFIED'
                            CHECK (ruleset_status IN ('DRAFT_UNVERIFIED', 'SDM_SIGNED_OFF')),
    signed_off_by           TEXT,
    signed_off_at           TIMESTAMPTZ,
    UNIQUE (tenant_id, agreement_id),
    EXCLUDE USING gist (
        tenant_id WITH =,
        external_system WITH =,
        external_agreement_ref WITH =,
        valid_window WITH &&
    )
);

-- 3. WORK_EVENTS (Model-scoped external ref + composite unique key for ledger event-agreement integrity)
CREATE TABLE graphlode.work_events (
    event_id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id                TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    agreement_id             UUID NOT NULL,
    external_system          TEXT NOT NULL CHECK (external_system ~ '^[a-z][a-z0-9_]{1,31}$'),
    external_source_model    TEXT NOT NULL,  -- e.g. 'helpdesk.ticket' vs 'project.task'
    external_event_ref       TEXT NOT NULL,
    priority_level           TEXT NOT NULL CHECK (priority_level IN ('P1', 'P2', 'P3', 'P4')),
    urgency_protocol         TEXT GENERATED ALWAYS AS (
                                 CASE WHEN priority_level IN ('P1', 'P2') THEN 'RESTORE_FIRST_LEDGER_SECOND'
                                      ELSE 'DRAFT_OR_GATE_AT_INTAKE' END
                             ) STORED,
    service_timestamp        TIMESTAMPTZ NOT NULL,
    authoritative_sla_due_at TIMESTAMPTZ,
    escalation_tier          TEXT NOT NULL DEFAULT 'L1' CHECK (escalation_tier IN ('L1', 'L2', 'L3')),
    ci_asset_refs            TEXT[] NOT NULL DEFAULT '{}',
    UNIQUE (tenant_id, event_id, agreement_id),
    UNIQUE (tenant_id, external_system, external_source_model, external_event_ref),
    FOREIGN KEY (tenant_id, agreement_id) REFERENCES graphlode.agreements(tenant_id, agreement_id)
);

-- 4. CAPACITY_ALLOCATIONS (Practice-wide engineers synced by graphlode_control; optional tenant allowlist)
CREATE TABLE graphlode.capacity_allocations (
    engineer_id           TEXT PRIMARY KEY,
    external_system       TEXT NOT NULL CHECK (external_system ~ '^[a-z][a-z0-9_]{1,31}$'),
    external_engineer_ref TEXT NOT NULL,
    held_clearances       TEXT[] NOT NULL DEFAULT '{}',
    skill_tags            TEXT[] NOT NULL DEFAULT '{}',
    shift_minutes_free    INTEGER NOT NULL CHECK (shift_minutes_free >= 0),
    loaded_hourly_cost    NUMERIC(10,2) NOT NULL CHECK (loaded_hourly_cost > 0),
    allowed_tenant_ids    TEXT[],  -- NULL = available to all tenants; non-NULL = explicit tenant allowlist
    UNIQUE (external_system, external_engineer_ref)
);

-- 5. DOMAIN_ENTITIES (Unified bi-temporal + extensions.vector(1024) + AGE provenance anchor)
CREATE TABLE graphlode.domain_entities (
    entity_uid          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id           TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    external_system     TEXT CHECK (external_system IS NULL OR external_system ~ '^[a-z][a-z0-9_]{1,31}$'),
    external_entity_ref TEXT,
    entity_type         TEXT NOT NULL,  -- e.g. 'contract_clause', 'waiver', 'chatter_promise', 'runbook', 'x_studio_field'
    schema_version      TEXT NOT NULL,
    canonical_payload   JSONB NOT NULL,
    valid_window        TSTZRANGE NOT NULL CHECK (NOT isempty(valid_window) AND lower(valid_window) IS NOT NULL),
    tx_recorded_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    tx_superseded_at    TIMESTAMPTZ,
    embedding           extensions.vector(1024),  -- BAAI/bge-m3 bilingual EN/AR
    age_element_id      BIGINT,
    UNIQUE (tenant_id, entity_uid)
);
CREATE UNIQUE INDEX uq_domain_entities_ext_ref
    ON graphlode.domain_entities (tenant_id, external_system, entity_type, external_entity_ref)
    WHERE external_entity_ref IS NOT NULL AND tx_superseded_at IS NULL;
CREATE INDEX idx_domain_entities_window
    ON graphlode.domain_entities USING gist (tenant_id, entity_type, valid_window);
CREATE INDEX idx_domain_entities_embedding
    ON graphlode.domain_entities USING hnsw (embedding extensions.vector_cosine_ops)
    WHERE embedding IS NOT NULL AND tx_superseded_at IS NULL;

-- 6. CONSERVATION_LEDGER (Append-only per-tenant SHA-256 chain + realization_class + composite FKs)
CREATE TABLE graphlode.conservation_ledger (
    entry_id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tx_batch_id           UUID NOT NULL,
    tenant_id             TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    tenant_seq            BIGINT NOT NULL,
    event_id              UUID NOT NULL,
    agreement_id          UUID NOT NULL,
    engineer_id           TEXT NOT NULL REFERENCES graphlode.capacity_allocations(engineer_id),
    bucket                TEXT NOT NULL CHECK (bucket IN (
                              'ENGINEER_CAPACITY_SOURCE',
                              'COVERED_AYCE_DELIVERY',
                              'PREPAID_BLOCK_BURNDOWN',
                              'VARIATION_DRAFT_OR_APPROVED',
                              'QBR_GOODWILL_LEDGER'
                          )),
    realization_class     TEXT CHECK (realization_class IN (
                              'HARD_EXTERNAL_CASH',
                              'INTERCEPTED_SALARIED_HOURS',
                              'QBR_GOODWILL_MEMO'
                          )),
    debit_hours           NUMERIC(10,2) NOT NULL DEFAULT 0.0 CHECK (debit_hours >= 0),
    credit_hours          NUMERIC(10,2) NOT NULL DEFAULT 0.0 CHECK (credit_hours >= 0),
    economic_value        NUMERIC(14,2) NOT NULL DEFAULT 0.0 CHECK (economic_value >= 0),
    provenance_entity_uid UUID,
    prev_hash             CHAR(64) NOT NULL,
    row_hash              CHAR(64) NOT NULL,
    recorded_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, tenant_seq),
    CHECK ((debit_hours > 0 AND credit_hours = 0) OR (credit_hours > 0 AND debit_hours = 0)),
    CHECK (
        (bucket = 'QBR_GOODWILL_LEDGER' AND realization_class = 'QBR_GOODWILL_MEMO') OR
        (bucket = 'VARIATION_DRAFT_OR_APPROVED' AND realization_class IN ('HARD_EXTERNAL_CASH', 'INTERCEPTED_SALARIED_HOURS')) OR
        (bucket IN ('ENGINEER_CAPACITY_SOURCE', 'COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN') AND realization_class IS NULL)
    ),
    FOREIGN KEY (tenant_id, event_id, agreement_id)
        REFERENCES graphlode.work_events(tenant_id, event_id, agreement_id),
    FOREIGN KEY (tenant_id, provenance_entity_uid)
        REFERENCES graphlode.domain_entities(tenant_id, entity_uid)
);
CREATE INDEX idx_ledger_tenant_batch ON graphlode.conservation_ledger (tenant_id, tx_batch_id);
CREATE INDEX idx_ledger_prepaid_burndown ON graphlode.conservation_ledger (tenant_id, agreement_id)
    WHERE bucket = 'PREPAID_BLOCK_BURNDOWN';
```

*   **Double-Entry Bucket Polarity, Realization Disaggregation & Outbox Boundary:**
    *   Post-commit External-Odoo `mail.mt_note` message IDs are stored in `02_savepoint_sandbox_and_undo.md`'s Transactional Outbox table keyed by `(tenant_id, tx_batch_id)`, keeping `conservation_ledger` pure and append-only with zero post-commit column updates.
    *   Every forward work-delivery batch credits `ENGINEER_CAPACITY_SOURCE` (`credit_hours > 0`, sourcing finite engineer shift hours) and debits one or more sink buckets (`debit_hours > 0`). Because `conservation_ledger` forbids `UPDATE` and `DELETE`, downstream `[60-Second Undo]` (`02`) and SDM reclassification (`05`) reverse a committed batch by appending an offsetting batch that debits `ENGINEER_CAPACITY_SOURCE` (`debit_hours > 0`) and credits the reversed sink bucket (`credit_hours > 0`). Downstream Dual-Column Scorecard aggregations (`05`) net sink `economic_value` by entry polarity (`+economic_value` when `debit_hours > 0`; `-economic_value` when `credit_hours > 0`).

| `bucket` | Required `realization_class` | Forward Entry Polarity | Reversal Entry Polarity | Economic & Commercial Meaning |
| :--- | :--- | :--- | :--- | :--- |
| `ENGINEER_CAPACITY_SOURCE` | `NULL` | `credit_hours > 0` (`economic_value = 0`) | `debit_hours > 0` (`economic_value = 0`) | Finite L1/L2/L3 shift capacity source offsetting sink allocations. |
| `COVERED_AYCE_DELIVERY` | `NULL` | `debit_hours > 0` | `credit_hours > 0` | In-scope flat-fee AYCE delivery covered by monthly recurring revenue. |
| `PREPAID_BLOCK_BURNDOWN` | `NULL` | `debit_hours > 0` | `credit_hours > 0` | Consumption against `agreements.prepaid_hours_cap` (netted as `SUM(debit_hours - credit_hours)` in `GL006`). |
| `VARIATION_DRAFT_OR_APPROVED` | `HARD_EXTERNAL_CASH` or `INTERCEPTED_SALARIED_HOURS` | `debit_hours > 0` (`+economic_value`) | `credit_hours > 0` (`-economic_value`) | Out-of-scope labor counted toward the 90-day `3x` hard-recovery guarantee (`HARD_EXTERNAL_CASH` = approved billable variation cash; `INTERCEPTED_SALARIED_HOURS` = out-of-scope L2/L3 salaried hours intercepted prior to write-off at loaded payroll cost). |
| `QBR_GOODWILL_LEDGER` | `QBR_GOODWILL_MEMO` | `debit_hours > 0` (`+economic_value`) | `credit_hours > 0` (`-economic_value`) | Waived contractual rate-card value tracked separately for Quarterly Business Review (`QBR`) renewal defense; excluded from hard-cash guarantee recovery ([docs/PRODUCT_INVARIANTS.md](../PRODUCT_INVARIANTS.md) §2.2). |

*   **RLS Policy Specification (`FORCE ROW LEVEL SECURITY` on all 6 tables) & `GL007` Pre-Checks:**
    *   On `tenants`, `agreements`, `work_events`, `domain_entities`, and `conservation_ledger`:
        *   Tenant read/write policy (`FOR SELECT`, `FOR INSERT`, `FOR UPDATE` where mutable): `USING (tenant_id = NULLIF(current_setting('graphlode.tenant_id', true), '')) WITH CHECK (tenant_id = NULLIF(current_setting('graphlode.tenant_id', true), ''))`.
        *   Owner offboarding policy (`FOR DELETE`): `USING (CURRENT_USER = 'graphlode_owner' AND tenant_id = NULLIF(current_setting('graphlode.tenant_id', true), ''))` so `SECURITY DEFINER` `deprovision_tenant_graph` can purge the target tenant's rows under `FORCE ROW LEVEL SECURITY`.
        *   `BEFORE INSERT OR UPDATE` trigger on all 5 tenant-scoped tables validates `NEW.tenant_id = NULLIF(current_setting('graphlode.tenant_id', true), '')`, forbids `OLD.tenant_id IS DISTINCT FROM NEW.tenant_id` on `UPDATE`, and (on `tenants`) verifies `EXISTS (SELECT 1 FROM pg_catalog.pg_timezone_names WHERE name = NEW.timezone_iana)`—emitting `SQLSTATE 'GL007'` (`TenantContextError`) JSON `DETAIL` on any violation.
    *   On `capacity_allocations`:
        *   `FOR SELECT`: `USING (CURRENT_USER IN ('graphlode_control', 'graphlode_owner') OR (NULLIF(current_setting('graphlode.tenant_id', true), '') IS NOT NULL AND (allowed_tenant_ids IS NULL OR current_setting('graphlode.tenant_id', true) = ANY(allowed_tenant_ids))))`.
        *   `FOR INSERT` and `FOR UPDATE`: `USING (CURRENT_USER IN ('graphlode_control', 'graphlode_owner')) WITH CHECK (CURRENT_USER IN ('graphlode_control', 'graphlode_owner'))`, allowing `graphlode_control` roster syncs and `graphlode_owner` `deprovision_tenant_graph` `array_remove(allowed_tenant_ids, p_tenant_id)` scrubbing while ensuring `graphlode_app` can never mutate engineer clearances or hourly costs.

### 4. Per-Tenant SHA-256 Hash Chain & `GL001`–`GL008` Deterministic Triggers

*   **Per-Tenant Advisory-Locked Hash Chain (`BEFORE INSERT ON graphlode.conservation_ledger`):**
    *   Acquires `pg_advisory_xact_lock(hashtextextended(NEW.tenant_id, 0))` so distinct tenants execute concurrently while writes to the same tenant serialize per tenant.
    *   Reads the visible tail `(tenant_seq, row_hash)` for `NEW.tenant_id`, assigns `tenant_seq = COALESCE(last_seq, 0) + 1` and `prev_hash = COALESCE(last_hash, repeat('0', 64))`, and computes `row_hash` via `encode(pg_catalog.sha256(convert_to(<payload>, 'UTF8')), 'hex')` over the exact 14-field pipe-delimited (`'|'`) canonical tuple using fixed-scale `NUMERIC::TEXT` formatting:
        1. `tenant_id`
        2. `tenant_seq::TEXT`
        3. `tx_batch_id::TEXT`
        4. `event_id::TEXT`
        5. `agreement_id::TEXT`
        6. `engineer_id`
        7. `bucket`
        8. `COALESCE(realization_class, '')`
        9. `debit_hours::NUMERIC(10,2)::TEXT`
        10. `credit_hours::NUMERIC(10,2)::TEXT`
        11. `economic_value::NUMERIC(14,2)::TEXT`
        12. `COALESCE(provenance_entity_uid::TEXT, '')`
        13. `extract(epoch from recorded_at)::NUMERIC(20,6)::TEXT`
        14. `prev_hash`
    *   Because `tenant_seq` derives from the visible tail rather than a sequence object, `ROLLBACK TO SAVEPOINT` leaves zero gaps in `tenant_seq` and zero broken chain links.
    *   A companion `BEFORE UPDATE OR DELETE` trigger rejects every `UPDATE` unconditionally and rejects every `DELETE` unless `CURRENT_USER = 'graphlode_owner'` (true solely inside `SECURITY DEFINER` `deprovision_tenant_graph`).
*   **Deferred Conservation Trigger (`graphlode.trg_verify_conservation_batch`, `CONSTRAINT TRIGGER ... DEFERRABLE INITIALLY DEFERRED`):**
    *   **Safe Intra-Transaction Batch Deduplication:** Because PostgreSQL `DEFERRABLE` `CONSTRAINT TRIGGER`s fire `FOR EACH ROW`, `trg_verify_conservation_batch` computes the current row count `batch_row_count` for `(NEW.tenant_id, NEW.tx_batch_id)` and checks a transaction-local cache GUC (`graphlode._verified_batch_key`) storing `tenant_id || ':' || tx_batch_id || ':' || batch_row_count`. If already verified at that exact `(tenant_id, tx_batch_id, batch_row_count)`, duplicate per-row invocations return in `O(1)`; if additional rows are inserted into the same `tx_batch_id` later in the transaction after `SET CONSTRAINTS ... IMMEDIATE`, `batch_row_count` changes and forces full re-verification of `GL001`–`GL006`.
    *   **Savepoint Caller Contract:** Dry-run callers evaluate a candidate batch via `SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE`, then run `ROLLBACK TO SAVEPOINT <sp>; RELEASE SAVEPOINT <sp>; SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;` before inserting subsequent multi-row batches in the same transaction.
    *   **Locked Precedence & JSON `DETAIL` Contract:** Every custom error emits `{"code": "GL00x", "error": "<ErrorClass>", "tenant_id": "<str|null>", "tx_batch_id": "<uuid|null>", "context": {...}}` (`tx_batch_id` is `null` for `GL007`/`GL008`). Batch checks execute strictly in order `GL001` → `GL002` → `GL003` → `GL004` → `GL005` → `GL006` using relational indexes exclusively:

| Order / `SQLSTATE` | Error Class | Deterministic Condition Verified | Required JSON `DETAIL.context` Keys |
| :--- | :--- | :--- | :--- |
| 1. `GL001` | `LedgerImbalanceError` | `SUM(debit_hours) != SUM(credit_hours)` within `(tenant_id, tx_batch_id)`. | `debit_hours_sum`, `credit_hours_sum`, `delta_hours` |
| 2. `GL002` | `RulesetUnsignedError` | Batch contains `bucket = 'VARIATION_DRAFT_OR_APPROVED'` while `agreements.ruleset_status != 'SDM_SIGNED_OFF'`. | `agreement_id`, `ruleset_status` |
| 3. `GL003` | `ClearanceMismatchError` | `SELECT held_clearances FROM graphlode.capacity_allocations WHERE engineer_id = row.engineer_id` returns `NOT FOUND` under RLS (engineer excluded by `allowed_tenant_ids`) OR `NOT (tenants.required_clearances <@ held_clearances)`. | `engineer_id`, `tenant_visible`, `required_clearances`, `held_clearances` |
| 4. `GL004` | `WaiverExpiredError` | Cited `provenance_entity_uid` has `entity_type IN ('waiver', 'chatter_promise')` and (`tx_superseded_at IS NOT NULL` OR `NOT (work_events.service_timestamp <@ domain_entities.valid_window)`). | `provenance_entity_uid`, `entity_type`, `age_element_id`, `service_timestamp`, `valid_window`, `tx_superseded_at` |
| 5. `GL005` | `EntitlementMismatchError` | `NOT (work_events.service_timestamp <@ agreements.valid_window)`, OR `bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')` has `provenance_entity_uid IS NULL`, OR cited non-waiver `provenance_entity_uid` has `tx_superseded_at IS NOT NULL` or `NOT (work_events.service_timestamp <@ domain_entities.valid_window)`. | `agreement_id`, `agreement_valid_window`, `service_timestamp`, `bucket`, `provenance_entity_uid`, `age_element_id`, `reason` |
| 6. `GL006` | `BlockHoursExhaustedError` | Net `SUM(debit_hours - credit_hours)` for `bucket = 'PREPAID_BLOCK_BURNDOWN'` on `(tenant_id, agreement_id)` exceeds `agreements.prepaid_hours_cap`. | `agreement_id`, `net_burndown_hours`, `prepaid_hours_cap`, `overrun_hours` |
| Pre-check `GL007` | `TenantContextError` | Missing/invalid `graphlode.tenant_id` GUC, cross-tenant `tenant_id` write/mutation attempt, unknown `timezone_iana` on `tenants`, or missing/mismatched `p_tenant_id` in calendar/diagnostic/offboarding functions. | `session_tenant_id`, `target_tenant_id`, `reason` |
| Gateway `GL008` | `CypherInjectionError` | `exec_cypher` input `p_cypher` contains the generated 128-bit `$gl_<32hex>$` delimiter tag (`strpos(p_cypher, v_tag) > 0`). | `reason` |

### 5. ANZ, UAE & KSA Deterministic `STABLE` SQL Calendar Functions

Two `STABLE` SQL functions evaluate shift windows in the tenant row's `timezone_iana` (`p_ts AT TIME ZONE timezone_iana`) with zero external API calls. Both functions assert `p_tenant_id = NULLIF(current_setting('graphlode.tenant_id', true), '')` and raise `GL007` if mismatched or if the `tenants` row does not exist:

*   `graphlode.classify_rate_tier(p_tenant_id TEXT, p_ts TIMESTAMPTZ) RETURNS TEXT` (`STABLE`)
*   `graphlode.is_business_time(p_tenant_id TEXT, p_ts TIMESTAMPTZ) RETURNS BOOLEAN` (`STABLE`, returns `graphlode.classify_rate_tier(p_tenant_id, p_ts) = 'STANDARD'`)

| `work_calendar_code` | Representative `timezone_iana` | Standard Business Window (`STANDARD`) | Non-Standard Tiers |
| :--- | :--- | :--- | :--- |
| `ANZ_MON_FRI` | `Australia/Sydney`, `Pacific/Auckland` | Mon–Fri `08:00 <= local_time < 18:00` and `local_date != ALL(holiday_dates)` | Sat/Sun or `local_date = ANY(holiday_dates)` → `WEEKEND_HOLIDAY`; Mon–Fri outside standard window → `AFTER_HOURS`. |
| `UAE_MON_FRI_FRI_PRAYER` | `Asia/Dubai` | (Mon–Thu `08:00 <= local_time < 18:00`, or Fri `08:00 <= local_time < 12:00`, or Fri `14:30 <= local_time < 18:00`) and `local_date != ALL(holiday_dates)` | Fri `12:00 <= local_time < 14:30` (non-holiday) → `FRIDAY_PRAYER_WINDOW`; Sat/Sun or `local_date = ANY(holiday_dates)` → `WEEKEND_HOLIDAY`; other Mon–Fri hours → `AFTER_HOURS`. |
| `KSA_SUN_THU` | `Asia/Riyadh` | Sun–Thu `08:00 <= local_time < 17:00` and `local_date != ALL(holiday_dates)` | Fri/Sat or `local_date = ANY(holiday_dates)` → `WEEKEND_HOLIDAY`; Sun–Thu outside standard window → `AFTER_HOURS`. |

### 6. Zero-ORM Migration Runner, Typed Error Mapper & Zero-SSH Chain Audit

*   **Migration Runner (`graphlode/db/migrate.py`):** Pure `psycopg3` runner exposing `run_migrations(dsn: str, migrations_dir: Path = DEFAULT_MIGRATIONS_DIR, app_password: str | None = None, control_password: str | None = None) -> list[str]` and CLI entry point `python -m graphlode.db.migrate`. Connects as `graphlode_migrator`, creates `graphlode.schema_migrations (version TEXT PRIMARY KEY, filename TEXT NOT NULL, sha256 CHAR(64) NOT NULL, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())`, verifies SHA-256 digests of already-applied `sql/migrations/[0-9]{4}_*.sql` files (raising `MigrationChecksumDriftError` on tampering), applies pending SQL files transactionally in lexical order, and syncs `SCRAM-SHA-256` passwords for `graphlode_app` (`GRAPHLODE_APP_PASSWORD`) and `graphlode_control` (`GRAPHLODE_CONTROL_PASSWORD`) via parameterized `psycopg.sql` `ALTER ROLE` statements so secrets never appear inside checksummed SQL files.
*   **Typed Exception Mapper & Diagnostic Renderer (`graphlode/db/errors.py`):** Defines Pydantic v2 `ConstraintDetail(BaseModel)` (`code`, `error`, `tenant_id`, `tx_batch_id`, `context: dict[str, Any]`) and `GraphlodeConstraintError(Exception)` carrying `.detail: ConstraintDetail` plus `.explain() -> dict[str, str]` (returning plain-English `summary` and `remediation` for Workbench diagnostics without a round-trip into PostgreSQL), subclassed by `LedgerImbalanceError` (`GL001`), `RulesetUnsignedError` (`GL002`), `ClearanceMismatchError` (`GL003`), `WaiverExpiredError` (`GL004`), `EntitlementMismatchError` (`GL005`), `BlockHoursExhaustedError` (`GL006`), `TenantContextError` (`GL007`), and `CypherInjectionError` (`GL008`), mapped via `map_psycopg_error(exc: psycopg.Error) -> GraphlodeConstraintError | None`.
*   **Zero-SSH Chain Integrity Function (`graphlode.verify_chain_integrity`):**
    *   `graphlode.verify_chain_integrity(p_tenant_id TEXT) RETURNS TABLE (valid BOOLEAN, checked_rows BIGINT, first_broken_seq BIGINT, expected_hash CHAR(64), actual_hash CHAR(64))` (`STABLE`, callable by `graphlode_app`).
    *   Asserts `p_tenant_id = NULLIF(current_setting('graphlode.tenant_id', true), '')` and tenant existence (else raises `GL007`), returns `(true, 0::BIGINT, NULL::BIGINT, NULL::CHAR(64), NULL::CHAR(64))` when the tenant has `0` ledger rows, and otherwise verifies contiguous `1..N` `tenant_seq` numbering, `prev_hash` linkage, and `pg_catalog.sha256` `row_hash` equality across all rows for `p_tenant_id`.

## Alternatives Considered

### Alternative A: Stock `postgres:17` + External Graph Container (Neo4j Community or FalkorDB)

*   **Pros**: Offloads Cypher query execution and graph indexing to a dedicated graph engine with standalone visualization tooling.
*   **Cons**: Breaks single-connection `psycopg3` `SAVEPOINT` atomicity (requiring two-phase commit or compensating sagas across containers during `<1 ms` candidate branches and `<50 ms` 50-ticket probes), increases customer VPC memory footprint, and introduces `GPLv3` (Neo4j Community) or `SSPL` (FalkorDB) licenses prohibited by [AGENTS.md](../../AGENTS.md) §1.
*   **Reason for Rejection**: Distributed transactions across containers cannot satisfy the `<1 ms` p95 speculative `SAVEPOINT` rollback budget, and copyleft/`SSPL` graph engines fail CISO SBOM procurement gates.

### Alternative B: Bundling `Headless Odoo 19` (`LGPLv3`) Inside the Shipped Customer Appliance

*   **Pros**: Provides pre-built ERP models (`res.partner`, `contract.contract`, `account.move`) and regional localization tables inside the customer container.
*   **Cons**: Pulls 80+ transitive Python and OS packages (`lxml`, `reportlab`, `pillow`, `babel`, `Werkzeug`), breaking the `<25` pinned runtime-dependency SBOM commitment ([founder/board.md](../../founder/board.md) Gate #2, [founder/offer.md](../../founder/offer.md) Bonus 1); duplicates External Odoo's statutory invoicing ownership; and expands the CVE surface inside air-gapped VPCs.
*   **Reason for Rejection**: `Headless Odoo 19` runs exclusively inside Graphlode's external Central Stage-A R&D Foundry, while the shipped customer container models custom company and future `Act-II` nouns through `graphlode.domain_entities` (`canonical_payload` JSONB).

### Alternative C: Single Shared Multi-Tenant `Apache AGE` Graph Instead of Per-Tenant `ag_<tenant_id>` Graphs

*   **Pros**: Avoids creating one PostgreSQL schema per tenant (150 schemas for a Tier-2 MSP) and simplifies cross-tenant aggregate Cypher queries.
*   **Cons**: Exposes all tenants' graph vertices and edges if a Cypher query omits a tenant property filter, and complicates single-client `KSA PDPL` / `GDPR` erasure (requiring label-filtered edge/vertex deletes rather than atomic schema drops).
*   **Reason for Rejection**: Per-tenant `ag_<tenant_id>` graphs paired with session-GUC-bound `graphlode.exec_cypher` (with zero direct `ag_*` schema `USAGE` for `graphlode_app`) enforce physical namespace separation and enable single-command `drop_graph(..., true)` offboarding.

### Alternative D: Global Sequence SHA-256 Hash Chain or Dual-Path Negative-`tenant_seq` Dry-Run Trigger

*   **Pros**: A global sequence produces one practice-wide chronological chain; conversely, a conditional `dry_run` trigger branch skipping `pg_advisory_xact_lock` and fabricating negative `tenant_seq` values avoids per-tenant lock acquisition during speculative probes.
*   **Cons**: A global chain serializes writes across all 30–150 tenants behind one lock and leaves sequence gaps after `SAVEPOINT` rollbacks, whereas a separate `dry_run` trigger code path introduces divergence between speculative dry-run evaluation and real `COMMIT` execution.
*   **Reason for Rejection**: Per-tenant `pg_advisory_xact_lock(hashtextextended(tenant_id, 0))` combined with visible-tail `tenant_seq` and short-lived (`<1 ms` / `<50 ms`) non-LLM-spanning transactions preserves one unified trigger path across dry-runs and commits with zero sequence residue after `ROLLBACK TO SAVEPOINT`.

### Alternative E: ORM-Managed Migrations (Alembic / SQLAlchemy)

*   **Pros**: Auto-generates migration boilerplate from Python model definitions and offers familiar upgrade/downgrade CLI subcommands.
*   **Cons**: Consumes multiple transitive packages against the `<25`-package SBOM ceiling, forces raw `op.execute()` strings for `FORCE RLS`, `Apache AGE`, `EXCLUDE USING gist`, and `DEFERRABLE` triggers, and reduces audit clarity for CISOs inspecting SQL changes.
*   **Reason for Rejection**: A zero-ORM `psycopg3` runner over checksummed `sql/migrations/0001_*.sql` files minimizes runtime dependencies and produces plain SQL diffs for security review.

## Risks, Scalability Limits & Mitigations

*   **Long-Held Transactions & `pg_subtrans` Overflow During Speculative `<BACKTRACK>` Loops:**
    *   *Risk:* Holding an open transaction across multi-second `vLLM` GPU inference calls retains `pg_advisory_xact_lock(hashtextextended(tenant_id, 0))` (blocking live P1/P2 writes for that tenant) and pins `BackendXmin` (blocking `AUTOVACUUM`), while nesting `>64` unreleased `SAVEPOINT`s spills `pg_subtrans` SLRU buffers to disk.
    *   *Mitigation:* Application workers MUST never hold a PostgreSQL transaction open across `vLLM` network calls; `postgresql.conf` enforces `idle_in_transaction_session_timeout = '5s'` and `statement_timeout = '5s'`; and sandbox callers always execute `RELEASE SAVEPOINT` immediately after `ROLLBACK TO SAVEPOINT` so subtransaction depth never exceeds `1`.
*   **`pgvector v0.8.0` Global HNSW Recall Starvation Under `FORCE ROW LEVEL SECURITY`:**
    *   *Risk:* In `pgvector`, a global HNSW scan with default `hnsw.iterative_scan = off` fetches top-`ef_search` (40) neighbors across all tenants and superseded rows *before* PostgreSQL applies RLS `tenant_id` filtering, causing silent 0-row recall collapse for smaller tenants.
    *   *Mitigation:* `idx_domain_entities_embedding` excludes non-embedded and superseded rows (`WHERE embedding IS NOT NULL AND tx_superseded_at IS NULL`), and `postgresql.conf` configures `hnsw.iterative_scan = 'relaxed_order'` with `hnsw.max_scan_tuples = 20000` so HNSW continues scanning until RLS-visible top-`K` neighbors are satisfied.
*   **Per-Tenant `Apache AGE` Catalog Scale Boundary (`>500` Client Tenants):**
    *   *Risk:* Each `ag_<tenant_id>` graph creates 16 `pg_class` relations (8 vertex labels, 6 edge labels, and 2 AGE sequence/graph relations). Across 30–300 tenants (`480–4,800` relations), catalog overhead is minor, whereas Tier-3 enclaves exceeding `500+` tenants (`>8,000` relations) increase per-backend `relcache` memory consumption and `pg_dump` catalog lock iteration time.
    *   *Mitigation:* Monitor `pg_class` count and per-backend RSS on deployments exceeding `500` tenants, sizing connection pools (`max_connections <= 100` via `psycopg_pool`) to bound aggregate `relcache` memory.
*   **Invalid Timezone Onboarding & `Apache AGE` `pg_dump` / `pg_restore` Synchronization:**
    *   *Risk:* Unvalidated `tenants.timezone_iana` strings fail late during query-time `AT TIME ZONE` evaluation, and restoring `Apache AGE` graphs requires `LOAD 'age'`, `ag_catalog` in `search_path`, and preserved `ag_graph`/`ag_label` sequence state.
    *   *Mitigation:* Validate `timezone_iana` against `pg_catalog.pg_timezone_names` in `tenants`'s `BEFORE INSERT OR UPDATE` trigger (`GL007`), and test full `pg_dump --format=custom` / `pg_restore` round-trips over populated `ag_<tenant_id>` graphs via `scripts/backup_restore_verify.sh`.

## Non-Functional Requirements

*   **Security & Privacy:**
    *   Zero superuser or `BYPASSRLS` connections from runtime containers (`graphlode_app` and `graphlode_control` enforce `NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE`; zero custom user-settable privilege GUCs).
    *   `SCRAM-SHA-256` authentication enforced across all `local` Unix-socket (`archive-pov`) and `hostssl` (`private-vlan`) rules in `pg_hba.conf`; `archive-pov` runs both `db-archive` and `migrator-archive` with Docker `network_mode: "none"`.
    *   Container images verified via `syft` (SPDX JSON SBOM) and `trivy` (`HIGH`/`CRITICAL` CVE gate, `<25` top-level Python runtime dependencies, zero `GPLv3`/`AGPLv3`/`SSPL`/fair-code/`LGPLv3` Odoo packages, zero compiler binaries in Stage 2).
*   **Performance & Latency (Reference Hardware `Node 1`: `8 vCPU / 32 GB RAM / NVMe`):**
    *   Single candidate `SAVEPOINT` dry-run (`INSERT` + `SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE` + `ROLLBACK TO SAVEPOINT` + `RELEASE SAVEPOINT`): `<1 ms` p95.
    *   50-ticket historical regression probe inside one pinned `psycopg3` connection: `<50 ms` p95.
    *   `pgvector` partial HNSW cosine lookup (`extensions.vector(1024)`) + `domain_entities` GiST temporal filter under `hnsw.iterative_scan = 'relaxed_order'`: `<20 ms` p95.
    *   Distinct `tenant_id` values acquire distinct 64-bit transaction-scoped advisory lock keys (`hashtextextended(tenant_id, 0)`), preventing global table-level serialization across concurrent tenants (verified via concurrent two-tenant transaction tests with zero lock-wait timeouts).
*   **Rollout & Rollback:**
    *   Migrations execute transactionally (`BEGIN ... COMMIT`) via `graphlode/db/migrate.py` with SHA-256 checksum verification against `graphlode.schema_migrations`; any failed migration rolls back atomically.
    *   `scripts/backup_restore_verify.sh` creates pre-upgrade `pg_dump --format=custom` snapshots prior to applying new migrations in air-gapped environments and validates clean `pg_restore` recovery of relational tables, hash chains, and `ag_<tenant_id>` graphs.

## Additional Resources

*   [AGENTS.md](../../AGENTS.md) — v4.3 Engineering, Savepoint & SBOM Laws
*   [docs/PRODUCT_INVARIANTS.md](../PRODUCT_INVARIANTS.md) — v4.3 Sprint 1 Scope & YAGNI Fence
*   [docs/designs/01_substrate_and_ledger_concepts_brief.md](./01_substrate_and_ledger_concepts_brief.md) — Predecessor Concepts Brief
*   [founder/board.md](../../founder/board.md) — Empirical Board Architecture & SBOM Gates
*   [founder/offer.md](../../founder/offer.md) — Sovereign Enclave & 90-Day Hard-Recovery Offer Terms
*   [founder/pricing.md](../../founder/pricing.md) — Software-Only BYO VPC & Enclave Tier Anchors
*   [founder/cfo.md](../../founder/cfo.md) — Unit Economics & Reference Hardware Cost Model

--------------------------------------------------------------------------------

## Detailed Implementation Plan

Implementation proceeds in four self-contained, incremental phases following failing-first TDD (`pytest` + `Hypothesis`). Every path below is relative to the repository root and constitutes the strict write allowlist (`27` files created, `0` modified, `0` deleted); no production or test code may be written outside these paths.

### Phase 1: Python Package, Failing Unit Tests, Migration/Error Modules & Dual-Profile Containers

#### 1. `pyproject.toml` (Create)
*   **Type / Scope**: Python 3.12 Build System, Pinned Dependencies & Tool Configuration.
*   **Proposed Changes**: Configure `[build-system]` (`requires = ["hatchling==1.33.0"]`, `build-backend = "hatchling.build"`). Pin top-level runtime `dependencies = ["psycopg[binary]==3.3.9", "pydantic==2.14.4"]` (`2` packages, `<25` ceiling; zero `pyyaml`). Configure `[project.optional-dependencies]` `dev = ["pytest==9.2.0", "pytest-cov==7.1.0", "hypothesis==6.170.33", "mypy==2.4.1", "ruff==0.17.6"]`, plus strict `[tool.mypy]` (`strict = true`), `[tool.ruff]`, and `[tool.pytest.ini_options]`.

#### 2. `.env.example` (Create)
*   **Type / Scope**: Canonical Environment Variable Template (tracked per `.gitignore` `!.env.example`).
*   **Proposed Changes**: Document placeholder configuration variables shared across Compose, `migrate.py`, and `tests/conftest.py`: `POSTGRES_USER=graphlode_migrator`, `POSTGRES_PASSWORD`, `POSTGRES_DB=graphlode`, `GRAPHLODE_APP_PASSWORD`, `GRAPHLODE_CONTROL_PASSWORD`, `GRAPHLODE_MIGRATOR_DSN`, `GRAPHLODE_CONTROL_DSN`, and `GRAPHLODE_APP_DSN`.

#### 3. `graphlode/__init__.py` (Create)
*   **Type / Scope**: Top-Level Package Marker.
*   **Proposed Changes**: Export `__version__ = "0.1.0"`.

#### 4. `graphlode/py.typed` (Create)
*   **Type / Scope**: PEP 561 Strict Typing Marker.
*   **Proposed Changes**: Empty marker file enabling `mypy --strict` package type discovery.

#### 5. `graphlode/db/__init__.py` (Create)
*   **Type / Scope**: Database Subpackage Public Exports.
*   **Proposed Changes**: Re-export `ConstraintDetail`, `GraphlodeConstraintError`, all eight `GL001`–`GL008` exception subclasses, `MigrationChecksumDriftError`, `map_psycopg_error`, and `run_migrations`.

#### 6. `tests/__init__.py` (Create)
*   **Type / Scope**: Test Package Marker.
*   **Proposed Changes**: Empty package marker for `mypy --strict graphlode/ tests/`.

#### 7. `tests/db/__init__.py` (Create)
*   **Type / Scope**: Database Test Subpackage Marker.
*   **Proposed Changes**: Empty package marker.

#### 8. `tests/db/test_errors_and_migrations_unit.py` (Create)
*   **Type / Scope**: Failing-First Unit Tests for `GL001`–`GL008` Exception Mapping & Checksum Drift Detection.
*   **Proposed Changes**: Author failing tests first verifying: (a) `map_psycopg_error` parses synthetic `psycopg.Error` diagnostics across all eight `SQLSTATE` codes (`GL001`–`GL008`, including `tx_batch_id: null` on `GL007`/`GL008`) into their corresponding `GraphlodeConstraintError` subclasses with validated `ConstraintDetail` fields; (b) `.explain()` returns non-empty plain-English `summary` and `remediation` keys for every `GL001`–`GL008` code; (c) unknown `SQLSTATE` codes return `None`; and (d) lexical discovery and SHA-256 drift comparison in `migrate.py` raise `MigrationChecksumDriftError` when an applied SQL file's digest changes.

#### 9. `graphlode/db/errors.py` (Create)
*   **Type / Scope**: Typed `GL001`–`GL008` Exception Hierarchy & Plain-English Diagnostic Renderer.
*   **Proposed Changes**: Implement `ConstraintDetail(BaseModel)` (`code`, `error`, `tenant_id`, `tx_batch_id`, `context`), `GraphlodeConstraintError(Exception)` carrying `.detail: ConstraintDetail` and `.explain() -> dict[str, str]`, concrete subclasses (`LedgerImbalanceError`, `RulesetUnsignedError`, `ClearanceMismatchError`, `WaiverExpiredError`, `EntitlementMismatchError`, `BlockHoursExhaustedError`, `TenantContextError`, `CypherInjectionError`), `MigrationChecksumDriftError(Exception)`, and `map_psycopg_error(exc: psycopg.Error) -> GraphlodeConstraintError | None` to pass `test_errors_and_migrations_unit.py`.

#### 10. `graphlode/db/migrate.py` (Create)
*   **Type / Scope**: Zero-ORM `psycopg3` Migration Runner & Role SCRAM Password Sync.
*   **Proposed Changes**: Implement `run_migrations(dsn: str, migrations_dir: Path = ..., app_password: str | None = None, control_password: str | None = None) -> list[str]` and `if __name__ == "__main__":` CLI reading `GRAPHLODE_MIGRATOR_DSN`, `GRAPHLODE_APP_PASSWORD`, and `GRAPHLODE_CONTROL_PASSWORD`. Ensures `graphlode` schema and `graphlode.schema_migrations` exist, validates SHA-256 checksums of applied `[0-9]{4}_*.sql` files, executes pending migrations inside single transactions, and applies parameterized `ALTER ROLE graphlode_app PASSWORD ...` and `ALTER ROLE graphlode_control PASSWORD ...` when credentials are supplied.

#### 11. `docker/db/Dockerfile` (Create)
*   **Type / Scope**: Multi-Stage `postgres:17-bookworm` Build (`Apache AGE v1.7.0` + `pgvector v0.8.0`).
*   **Proposed Changes**:
    *   Stage 1 (`builder`): Install `build-essential`, `bison`, `flex`, `postgresql-server-dev-17`, `ca-certificates`, and `curl`. Download and verify exact SHA-256 checksums for:
        *   `Apache AGE v1.7.0` (PG17 official source archive): `https://archive.apache.org/dist/age/PG17/1.7.0/apache-age-1.7.0-src.tar.gz` — SHA-256 `6b39e23af697f9c7806ca76c8d1247e3091bb5220c8d5634c228bf3c1f8e188c`
        *   `pgvector v0.8.0`: `https://github.com/pgvector/pgvector/archive/refs/tags/v0.8.0.tar.gz` — SHA-256 `867a2c328d4928a5a9d6f052cd3bc78c7d60228a9b914ad32aa3db88e9de27b0`
        Compile both against PG17 (`PG_CONFIG=/usr/lib/postgresql/17/bin/pg_config`) and stage `.so`, `.sql`, and `.control` files into `/opt/pg-ext`.
    *   Stage 2 (`runtime`): Start clean from `postgres:17-bookworm`, copy `/opt/pg-ext` into `/usr/lib/postgresql/17/lib/` and `/usr/share/postgresql/17/extension/`, copy `docker/db/postgresql.conf` to `/etc/postgresql/postgresql.conf`, `docker/db/pg_hba.conf` to `/etc/postgresql/pg_hba.conf`, and `docker/db/init_tls_and_config.sh` (`chmod 0755`) to `/docker-entrypoint-initdb.d/00_init_tls_and_config.sh`, assert `! command -v gcc g++ clang make bison flex`, and set `CMD ["postgres", "-c", "config_file=/etc/postgresql/postgresql.conf", "-c", "hba_file=/etc/postgresql/pg_hba.conf"]`.

#### 12. `docker/db/postgresql.conf` (Create)
*   **Type / Scope**: Hardened PostgreSQL 17 Server Configuration.
*   **Proposed Changes**: Configure `listen_addresses = '*'`, `unix_socket_directories = '/var/run/postgresql'`, `shared_preload_libraries = 'age'`, `search_path = 'pg_catalog, ag_catalog, graphlode, extensions'`, `password_encryption = 'scram-sha-256'`, `ssl = on`, `ssl_cert_file = 'server.crt'`, `ssl_key_file = 'server.key'`, `max_prepared_transactions = 0`, `idle_in_transaction_session_timeout = '5s'`, `statement_timeout = '5s'`, `log_min_error_statement = error`, `hnsw.iterative_scan = 'relaxed_order'`, and `hnsw.max_scan_tuples = 20000`.

#### 13. `docker/db/pg_hba.conf` (Create)
*   **Type / Scope**: Host & Unix-Socket SCRAM Authentication Rules.
*   **Proposed Changes**: Enforce `local all all scram-sha-256` (for `archive-pov` shared Unix-socket IPC and local healthchecks), `hostssl all all 127.0.0.1/32 scram-sha-256`, `hostssl all all ::1/128 scram-sha-256`, `hostssl all all 172.16.0.0/12 scram-sha-256` / `10.0.0.0/8` / `192.168.0.0/16` (`private-vlan` internal bridge subnets), and `hostnossl all all 0.0.0.0/0 reject` / `::/0 reject`.

#### 14. `docker/db/init_tls_and_config.sh` (Create)
*   **Type / Scope**: First-Boot TLS Certificate Provisioning Hook (`/docker-entrypoint-initdb.d/`).
*   **Proposed Changes**: On `initdb`, if `$PGDATA/server.crt` and `$PGDATA/server.key` are not pre-mounted by the customer CISO, generate a 4096-bit RSA / ECDSA P-256 self-signed TLS certificate (`openssl req -new -x509 -days 3650 -nodes ...`), `chmod 0600 "$PGDATA/server.key"`, and `chown postgres:postgres "$PGDATA/server.key" "$PGDATA/server.crt"` so `ssl = on` boots deterministically on first run.

#### 15. `docker/app/Dockerfile` (Create)
*   **Type / Scope**: Python 3.12 Runtime Container (`graphlode-app:latest`).
*   **Proposed Changes**: Base on `python:3.12-slim-bookworm` with zero compiler packages; copy `pyproject.toml`, `graphlode/`, and `sql/migrations/`; install runtime wheel (`pip install --no-cache-dir .`); run as non-root UID `10001` (`graphlode`).

#### 16. `docker-compose.yml` (Create)
*   **Type / Scope**: Profile-Scoped Dual-Network Compose Manifest (`archive-pov` vs. `private-vlan`).
*   **Proposed Changes**: Assign explicit image tags `image: graphlode-db:latest` and `image: graphlode-app:latest`. Using YAML anchors, define two distinct profile pairs:
    *   `profiles: ["archive-pov"]`: `db-archive` and one-shot `migrator-archive` (`python -m graphlode.db.migrate`), BOTH configured with `network_mode: "none"` and mounting shared volumes `graphlode_pgdata:/var/lib/postgresql/data` and `graphlode_pgsock:/var/run/postgresql` (`GRAPHLODE_MIGRATOR_DSN` connecting via `host=/var/run/postgresql`).
    *   `profiles: ["private-vlan"]`: `db-vlan` and one-shot `migrator-vlan` attached solely to `networks: [graphlode_internal]` where `graphlode_internal` declares `internal: true` (zero default internet gateway and zero host `ports:` bindings on `db-vlan`; `GRAPHLODE_MIGRATOR_DSN` connecting over `sslmode=require` to `db-vlan:5432`).

#### 17. `scripts/verify_sbom.sh` (Create)
*   **Type / Scope**: CI SBOM, License, Toolchain & Compose Profile Isolation Gate.
*   **Proposed Changes**:
    1. Parse `pyproject.toml` via Python `tomllib` to assert `<25` top-level runtime `project.dependencies`.
    2. Run `syft` (SPDX JSON, falling back to pinned `anchore/syft` container when host binary is absent) and `trivy` (`HIGH,CRITICAL` unfixed CVE gate, falling back to `aquasec/trivy`) on `graphlode-db:latest` and `graphlode-app:latest`; fail if any Python/application package carries `GPL-*`, `AGPL-*`, `SSPL-*`, fair-code (`Sustainable Use License`), or `odoo*` / non-allowlisted `LGPL-*` (explicitly allowlisting dynamically imported `psycopg` / `psycopg-binary` `LGPL-3.0-only` per [AGENTS.md](../../AGENTS.md) §2).
    3. Verify zero compiler binaries (`gcc`, `g++`, `clang`, `make`, `bison`, `flex`) exist inside `graphlode-db:latest` and `graphlode-app:latest`.
    4. Start `archive-pov` (`docker compose --profile archive-pov up -d db-archive`) and assert `docker inspect` `HostConfig.NetworkMode == "none"`, then tear down; start `private-vlan` (`docker compose --profile private-vlan up -d db-vlan`) and assert `docker network inspect` on `graphlode_internal` reports `Internal == true` and `db-vlan` exposes zero host port bindings.

### Phase 2: Failing Multi-Tenant Isolation Tests & Roles / Schema / RLS / AGE Migrations (`0001`–`0003`)

#### 18. `tests/conftest.py` (Create)
*   **Type / Scope**: `pytest` Database Connection, Migration & Multi-Role Test Fixtures.
*   **Proposed Changes**: Connect to the test `graphlode-db` instance (via `GRAPHLODE_MIGRATOR_DSN` over shared Unix socket `/var/run/postgresql` or local loopback TLS port), invoke `run_migrations(...)` once per session, and yield: (a) `app_conn` (`psycopg3` connection authenticated as `graphlode_app` with `autocommit=False` and per-test outer `ROLLBACK`), (b) `control_conn` (authenticated as `graphlode_control`), (c) `migrator_conn` (privileged connection used strictly for catalog inspection and rolled-back hash-tamper fault injection), and (d) tenant/agreement/engineer/entity factory helpers for ANZ (`AUD`/`NZD`), UAE (`AED`), and KSA (`SAR`) fixtures.

#### 19. `tests/db/test_rls_and_age_isolation.py` (Create)
*   **Type / Scope**: Failing-First Multi-Tenant RLS, Role-Boundary, GiST, Partial-HNSW & `Apache AGE` Property Tests.
*   **Proposed Changes**: Author failing tests first asserting:
    1. Unset or empty `graphlode.tenant_id` returns `0` rows on `SELECT` and raises `GL007` on `INSERT/UPDATE` across all 5 tenant-scoped tables, and invalid `timezone_iana` raises `GL007`.
    2. Tenant A cannot read, update, delete, or link composite FKs to Tenant B rows across any table, and attempting `UPDATE ... SET tenant_id = 'tenant_b'` raises `GL007`.
    3. Overlapping `agreements.valid_window` ranges for the same `(tenant_id, external_system, external_agreement_ref)` fail `EXCLUDE USING gist`, and empty/lower-unbounded `valid_window` fails `CHECK`.
    4. `domain_entities` allows inserting a new active row for the same `(tenant_id, external_system, entity_type, external_entity_ref)` once the prior row has `tx_superseded_at IS NOT NULL`, rejects duplicate active rows (`tx_superseded_at IS NULL`), and executes `extensions.vector(1024)` partial HNSW cosine search + GiST `valid_window` filter under `hnsw.iterative_scan = 'relaxed_order'` returning full top-`K` recall for a `<1%`-share tenant (`<20 ms` p95 benchmark on `Node 1`).
    5. `graphlode_app` cannot `INSERT/UPDATE/DELETE` on `capacity_allocations` (even if attempting `SET LOCAL` custom placeholder GUCs), whereas `graphlode_control` upserts engineers and `graphlode_app` sees only `allowed_tenant_ids IS NULL` or matching-tenant engineers.
    6. `graphlode_app` is denied direct `EXECUTE` on `ag_catalog.{create_graph,drop_graph,alter_graph,create_vlabel,create_elabel,cypher}` and direct `SELECT` on `ag_<tenant_b>.*`; `exec_cypher` allows legitimate `;` and `$var$` inside parameterized `$1` Cypher queries, raises `GL007` when `graphlode.tenant_id` is unset, cannot traverse or read `ag_<tenant_b>` data, and rolls back created vertices/edges cleanly on `ROLLBACK TO SAVEPOINT`.
    7. `graphlode_control` invoking `deprovision_tenant_graph('tenant_a')` scrubs `'tenant_a'` from `capacity_allocations.allowed_tenant_ids`, purges all Tenant A relational rows, and drops `ag_tenant_a` while leaving Tenant B untouched (`graphlode_app` calling `deprovision_tenant_graph` is denied).

#### 20. `sql/migrations/0001_roles_and_extensions.sql` (Create)
*   **Type / Scope**: Extensions, Four-Role Privilege Bootstrap & `ag_catalog` Hardening Migration.
*   **Proposed Changes**: Create schema `extensions` (`GRANT USAGE ON SCHEMA extensions TO PUBLIC`); create `age` (in `ag_catalog`) and `vector`, `btree_gist` (`WITH SCHEMA extensions`); create `graphlode_owner` (`NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`), `graphlode_control` (`LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`), and `graphlode_app` (`LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`); `GRANT graphlode_owner TO CURRENT_USER`; create schema `graphlode AUTHORIZATION graphlode_owner`; revoke `CREATE ON DATABASE` and `CREATE ON SCHEMA public` from `PUBLIC`; `GRANT CREATE ON DATABASE ... TO graphlode_owner`; revoke `ALL` on `ag_catalog` tables/sequences and `EXECUTE` on `ag_catalog` graph/label/cypher functions from `PUBLIC`, `graphlode_app`, and `graphlode_control`; `GRANT USAGE ON SCHEMA ag_catalog TO graphlode_owner, graphlode_app`; `GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA ag_catalog TO graphlode_owner`; `GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA ag_catalog TO graphlode_owner`; and `GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA ag_catalog TO graphlode_owner`.

#### 21. `sql/migrations/0002_core_tables_and_indexes.sql` (Create)
*   **Type / Scope**: Core Relational Schema & Index DDL Migration.
*   **Proposed Changes**: Execute `SET LOCAL ROLE graphlode_owner;` and create all 6 tables (`tenants`, `agreements`, `work_events`, `capacity_allocations`, `domain_entities`, `conservation_ledger`) and indexes exactly matching Technical Plan §3 (`currency_code ~ '^[A-Z]{3}$'`, `external_system ~ '^[a-z][a-z0-9_]{1,31}$'`, `UNIQUE (tenant_id, event_id, agreement_id)` on `work_events`, single composite `(tenant_id, event_id, agreement_id)` FK and no `external_writeback_ref` on `conservation_ledger`, `GENERATED ALWAYS AS IDENTITY` on `entry_id`, `AND tx_superseded_at IS NULL` on `uq_domain_entities_ext_ref` and `idx_domain_entities_embedding`).

#### 22. `sql/migrations/0003_rls_and_age_isolation.sql` (Create)
*   **Type / Scope**: `FORCE RLS` Policies, `GL007` Context/Timezone Trigger & `Apache AGE` Gateway Migration.
*   **Proposed Changes**: Execute `SET LOCAL ROLE graphlode_owner;`; enable and `FORCE ROW LEVEL SECURITY` on all 6 tables; create fail-closed tenant policies, `CURRENT_USER = 'graphlode_owner'` `FOR DELETE` policies, and `CURRENT_USER IN ('graphlode_control', 'graphlode_owner')` `capacity_allocations` policies; create `BEFORE INSERT OR UPDATE` `GL007` tenant-context, immutable-`tenant_id`, and `pg_timezone_names` validation triggers; create `SECURITY DEFINER` (`SET search_path = pg_catalog, ag_catalog, graphlode, extensions`) `trg_provision_tenant_graph` (pre-creating 8 vertex and 6 edge labels), `deprovision_tenant_graph(p_tenant_id TEXT)` (reverse-FK deletion + `array_remove` + `drop_graph`), and `exec_cypher(p_cypher TEXT, p_params ag_catalog.agtype)` (`pg_catalog.gen_random_uuid()` `$gl_<32hex>$` dollar-tag quoting + `GL007`/`GL008`); grant table/function privileges to `graphlode_app` and `graphlode_control` to turn `test_rls_and_age_isolation.py` green.

### Phase 3: Failing Conservation/Savepoint Property Tests & Hash-Chain/Trigger Migration (`0004`)

#### 23. `tests/db/test_conservation_and_savepoints.py` (Create)
*   **Type / Scope**: Failing-First `Hypothesis` Conservation, Precedence, Hash-Chain & `SAVEPOINT` Benchmark Tests.
*   **Proposed Changes**: Author failing property and benchmark tests first proving:
    1. Exact `GL001` → `GL006` precedence and parsed JSON `DETAIL.context` fields across: unbalanced batches (`GL001`), `DRAFT_UNVERIFIED` variation batches (`GL002`), missing clearances *and* RLS-hidden cross-tenant `allowed_tenant_ids` engineers (`GL003`, proving zero PL/pgSQL `NULL` bypass), expired or superseded `waiver`/`chatter_promise` entities including when cited on variation/goodwill rows (`GL004` taking precedence over `GL005` and reporting `age_element_id`), `service_timestamp` outside `agreements.valid_window` or missing/superseded non-waiver provenance (`GL005`), and net `SUM(debit_hours - credit_hours) > prepaid_hours_cap` (`GL006`, plus proving an offsetting `credit_hours > 0` reversal restores prepaid capacity).
    2. Direct `UPDATE` and `DELETE` on `conservation_ledger` as `graphlode_app` (even after setting arbitrary `SET LOCAL` placeholder GUCs) are rejected.
    3. Appending an unbalanced extra row to an already-verified `(tenant_id, tx_batch_id)` after `SET CONSTRAINTS ... IMMEDIATE` inside the same transaction re-triggers `trg_verify_conservation_batch` (via `(tenant_id, tx_batch_id, batch_row_count)` cache keying) and fails `GL001`.
    4. Randomized `Hypothesis` (`max_examples >= 100`) multi-branch `SAVEPOINT` → `SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE` → `ROLLBACK TO SAVEPOINT` → `RELEASE SAVEPOINT` → `SET CONSTRAINTS ... DEFERRED` loops leave zero ledger rows and zero `tenant_seq` gaps; dedicated hardware-calibrated latency benchmarks assert `<1 ms` p95 per single branch and `<50 ms` p95 per 50-ticket probe on `Node 1`-class hardware.
    5. Tenant B commits an `INSERT` without waiting while Tenant A holds an open, uncommitted `conservation_ledger` `INSERT` transaction (distinct per-tenant advisory locks).

#### 24. `sql/migrations/0004_hash_chain_and_conservation_triggers.sql` (Create)
*   **Type / Scope**: Hash-Chain & `GL001`–`GL006` Constraint Trigger Migration.
*   **Proposed Changes**: Execute `SET LOCAL ROLE graphlode_owner;`; create `BEFORE INSERT` per-tenant advisory-locked `pg_catalog.sha256` hash-chain trigger over all 14 canonical fields (including `extract(epoch from recorded_at)::NUMERIC(20,6)::TEXT`); create `BEFORE UPDATE OR DELETE` immutability trigger permitting `DELETE` strictly when `CURRENT_USER = 'graphlode_owner'`; create `DEFERRABLE INITIALLY DEFERRED` `CONSTRAINT TRIGGER` `trg_verify_conservation_batch` keyed by `(tenant_id, tx_batch_id, batch_row_count)` enforcing `GL001` → `GL006` (`IF NOT FOUND OR NOT (...)` in `GL003`, `agreements.valid_window` in `GL005`, net `SUM(debit_hours - credit_hours)` in `GL006`) to turn `test_conservation_and_savepoints.py` green.

### Phase 4: Failing Calendar/Audit/Backup Tests, SQL Calendars (`0005`) & AGE Backup Verification

#### 25. `tests/db/test_calendars_and_diagnostics.py` (Create)
*   **Type / Scope**: Failing-First Regional Calendar, Chain-Integrity & Migration Idempotency Tests.
*   **Proposed Changes**: Author failing tests first proving:
    1. `ANZ_MON_FRI` (`Australia/Sydney` DST transitions and `Pacific/Auckland` `NZD` tenant, plus `holiday_dates`), `UAE_MON_FRI_FRI_PRAYER` (exact `12:00 <= local_time < 14:30` `FRIDAY_PRAYER_WINDOW` boundaries in `Asia/Dubai`), `KSA_SUN_THU` (`08:00 <= local_time < 17:00` Sun–Thu vs. Fri–Sat `WEEKEND_HOLIDAY` in `Asia/Riyadh`), and `GL007` rejection when `p_tenant_id` mismatches `graphlode.tenant_id`.
    2. `verify_chain_integrity` returns `(true, 0, None, None, None)` on an empty tenant, returns `(true, N, None, None, None)` across multi-batch chains, and detects corrupted `row_hash` or `recorded_at` values injected via `migrator_conn` (temporarily disabling the immutability trigger inside a rolled-back transaction).
    3. Re-running `run_migrations` is idempotent (returning `[]`).

#### 26. `sql/migrations/0005_calendars_and_diagnostics.sql` (Create)
*   **Type / Scope**: `STABLE` Regional Work-Calendar & Chain-Integrity SQL Functions Migration.
*   **Proposed Changes**: Execute `SET LOCAL ROLE graphlode_owner;`; create `STABLE` `graphlode.classify_rate_tier(p_tenant_id TEXT, p_ts TIMESTAMPTZ)`, `STABLE` `graphlode.is_business_time(p_tenant_id TEXT, p_ts TIMESTAMPTZ)`, and `STABLE` `graphlode.verify_chain_integrity(p_tenant_id TEXT)` with `GL007` tenant-context guards; grant `EXECUTE` to `graphlode_app` to turn `test_calendars_and_diagnostics.py` green.

#### 27. `scripts/backup_restore_verify.sh` (Create)
*   **Type / Scope**: Air-Gapped Pre-Upgrade `pg_dump` Wrapper & CI `Apache AGE` Restore Verification Script.
*   **Proposed Changes**: Supports `--snapshot <outfile>` (creating a `pg_dump --format=custom` backup prior to applying migrations on air-gapped appliances) and `--verify-roundtrip` (seeding two tenants with relational ledger chains, `extensions.vector(1024)` embeddings, and populated `ag_<tenant_id>` vertices/edges, dumping with `pg_dump --format=custom`, restoring into a clean database via `pg_restore`, running `verify_chain_integrity`, and verifying post-restore OpenCypher queries and new vertex/edge insertions via `graphlode.exec_cypher`).

> **Note on Strict Write Allowlist Count:** Items `1`–`27` above enumerate all `27` single-file `(Create)` targets (`0` multi-file headings, `0` unapproved paths).

### Verification Plan

*   **Container, SBOM & Dual-Profile Network Gate**:
    `docker compose --profile archive-pov build && docker compose --profile private-vlan build && ./scripts/verify_sbom.sh` — verifies `<25` top-level pinned runtime dependencies, zero `GPLv3`/`AGPLv3`/`SSPL`/fair-code (`Sustainable Use License`) or `LGPLv3` Odoo/non-allowlisted packages, zero `HIGH`/`CRITICAL` unfixed CVEs, zero compiler binaries in Stage 2, `NetworkMode == "none"` on `archive-pov`, and `Internal == true` with zero host port bindings on `private-vlan`.
*   **Database Migrations, Property Tests & Coverage Gate**:
    `pytest -v --cov=graphlode.db --cov-branch --cov-fail-under=90 tests/db/` — 100% pass across all unit, RLS, `Apache AGE` isolation, `Hypothesis` (`max_examples >= 100`) conservation/savepoint properties, ANZ/UAE/KSA calendars, chain tamper detection, and at least one failing-path test per `GL001`–`GL008` asserting both `SQLSTATE` and parsed JSON `DETAIL` (`>=90%` branch coverage on `graphlode/db/`), plus `<1 ms` p95 single-branch and `<50 ms` p95 50-ticket `SAVEPOINT` benchmarks on `Node 1`-class hardware.
*   **Backup & `Apache AGE` Restore Round-Trip Gate**:
    `./scripts/backup_restore_verify.sh --verify-roundtrip` — confirms `pg_dump --format=custom` and `pg_restore` preserve `ag_<tenant_id>` graph OIDs/sequences, `extensions.vector(1024)` HNSW recall, and `verify_chain_integrity` validity.
*   **Static Analysis & Strict Typing**:
    `ruff check graphlode/ tests/` and `mypy --strict graphlode/ tests/` — zero lint warnings or typing errors.

--------------------------------------------------------------------------------

<!-- Provenance: Drafted, Goldfish-reviewed (Stages 5-9), and resolved via EGM. -->

*Drafted and reviewed with EGM*
