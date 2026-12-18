# 02: Speculative Savepoint Sandbox, Behavioral-Contrast Probe, 60-Second Undo & `mail.mt_note` Outbox (`02_savepoint_sandbox_and_undo`)

*   **Author:** rsabawi
*   **Status:** Approved (Amended in `v0.2.1` — see [10_v0_2_0_sop_savepoint_and_commercial_engine.md](./10_v0_2_0_sop_savepoint_and_commercial_engine.md))
*   **Date:** 2026-12-08

> [!NOTE]
> **v0.2.1 Errata:** Connection pooling migrated from hand-rolled `LifoQueue` to `psycopg-pool==3.3.4` (`7 / 24` SBOM); caller `cypher_calls` on `/rpc/v1/sandbox/dry_run` are rejected (`forbid_cypher_calls=True`); ledger sealing moved to `DEFERRABLE INITIALLY DEFERRED` `trg_99` with partitioned advisory locks (`1 -> 0 -> 2`) and $O(\Delta)$ `chain_checkpoints`; `OutboxWorker` uses `>= 45s` `IN_FLIGHT` leases, `UNDO_REQUESTED` crash reconciliation, and dedicated `worker-vlan` (`graphlode-worker`) execution; `verify_chain_integrity()` was removed from the hot Undo commit path.

--------------------------------------------------------------------------------

## Overview

`02_savepoint_sandbox_and_undo` defines the speculative execution harness, 50-ticket historical regression probe, one-click rule and ledger rollback orchestrator, `mail.mt_note`-locked transactional outbox, and linearized Depth-First Search Decision Tree (`DFSDT`) trajectory logger built atop Module `01` ([01_substrate_and_ledger.md](./01_substrate_and_ledger.md)).

Adding two top-level permissive runtime packages (`fastapi==0.165.2` [`MIT`] and `uvicorn==0.56.0` [`BSD-3-Clause`]), Module `02` brings the shipped container Software Bill of Materials (`SBOM`) from `2 / 24` to `4 / 24` top-level pinned runtime packages (`3` permissive `MIT`/`BSD-3-Clause` packages plus Module `01`'s allowlisted `LGPL-3.0-only` `psycopg[binary]==3.3.9` client driver under [AGENTS.md](../../AGENTS.md) §1–§2). It exposes five capabilities to Modules `03`–`05`:

*   **In-Connection `SAVEPOINT` Dry-Run Engine (`<1 ms` p95) & HTTP Endpoint (`POST /rpc/v1/sandbox/dry_run`, `<5 ms` p95):** Evaluates candidate `domain_entities`, `graphlode.exec_cypher`, `conservation_ledger`, and `outbox_queue` writes as `graphlode_app` inside a single `psycopg3` `SAVEPOINT` (`commit=False` default) in `<1 ms` p95 on `Node 1` (`<5 ms` p95 over Asynchronous Server Gateway Interface [`ASGI`] plus `.jsonl` trajectory logging), mapping `GL001`–`GL009` violations to typed JSON diagnostics with zero post-rollback row or `tenant_seq` residue.
*   **Hybrid Three-Step 50-Ticket Behavioral-Contrast Probe (`<50 ms` p95):** Replays up to 50 settled historical `work_events` chronologically via a lock-free baseline query, `<2 ms` in-memory Python candidate batch synthesis, and one server-side PL/pgSQL batch call (`graphlode_ops.probe_candidate_batches`) that neutralizes matched baseline prepaid hours upfront and tracks cumulative `GL006` cap exhaustion across tickets before any rule promotes.
*   **`[60-Second Undo Last Rule]` Air-Gapped Rollback (`<25 ms` p95):** Stores complete rule bundles authoritatively in `graphlode.domain_entities` and projects plain-text `.graphlode/skills/<tenant_id>/<rule_slug>.md` files on disk (zero `git` binary in `graphlode-app:latest`). On Undo, it supersedes the target rule, mints an active `rule_undo_receipt` provenance row, mirrors every leg of affected ledger batches as balanced credit reversals, cancels `PENDING` outbox rows (`CANCELLED_BY_UNDO`) within the 60-second default hold window, and idempotently queues internal retractions for already-`DISPATCHED` rows.
*   **Dual-Layer `mail.mt_note` Transactional Outbox (`graphlode_ops.outbox_queue`):** Preserves schema `graphlode` at its six Module `01` tables by placing `outbox_queue` in operational schema `graphlode_ops` (`FORCE ROW LEVEL SECURITY`), rejecting any non-internal chatter payload via both Python `PublicChatterLeakError` and PostgreSQL trigger/CHECK `SQLSTATE 'GL009'` across `archive-pov` (`network_mode: "none"`) and `private-vlan` (`internal: true`).
*   **Lossless Tenant-Partitioned `DFSDT` Trajectory Sink:** Appends multi-attempt `episode_id` dry-run traces—carrying exact `action_payload` mutations, `GL001`–`GL009` structured diagnostics, and an optional `CognitiveTraceEnvelope`—to `128 MiB`-capped per-tenant `.jsonl` ring buffers purged on tenant offboarding.

## The Problem

Even with Module `01`'s six-table conservation ledger and `GL001`–`GL008` database triggers in place, a regulated External-Odoo Managed Service Provider (`MSP`) or Managed Security Service Provider (`MSSP`) Service Delivery Manager (`SDM`) or Chief Information Security Officer (`CISO`) cannot connect an autonomous commercial governance engine to active ticket queues until four failure modes are resolved:

1.  **Unbounded planner trial-and-error against live ledger state and locks:** An upstream Elephant-Goldfish Model (`EGM`) planner (*Elephant* in Module `04`) proposes ledger allocations that can collide with unsigned All-You-Can-Eat (`AYCE`) contract rulesets (`GL002`), missing engineer security clearances (`GL003`), expired chatter waivers (`GL004`), Master Services Agreement (`MSA`) or Statement of Work (`SOW`) window mismatches (`GL005`), or exhausted prepaid hour blocks (`GL006`). Without a sub-millisecond `SAVEPOINT` dry-run boundary that bounds `lock_timeout` / `statement_timeout` and never spans external network or Large Language Model (`LLM`) inference calls, speculative checks either mutate live state, leave `tenant_seq` gaps, or stall live per-tenant hash-chain writes behind `pg_advisory_xact_lock`.
2.  **Silent historical regressions when editing contract rules without SSH:** Because 65% of Australia/New Zealand (`DISP`, `APRA CPS 230`) and Gulf Cooperation Council (`KSA NCA ECC`, `UAE NESA`) deployments run inside customer-controlled air-gapped Virtual Private Clouds (`VPCs`) with zero Graphlode Secure Shell (`SSH`) access ([docs/PRODUCT_INVARIANTS.md](../PRODUCT_INVARIANTS.md) §3), SDMs edit `x_studio_*` (customer Odoo Studio custom field) mappings and clause overrides directly from the local Workbench. Promoting a rule without replaying it against 50 settled historical tenant tickets in `<50 ms` can silently reclassify previously covered AYCE support tickets into false-positive client variations, breaching the `<5%` SDM false-positive gate ([founder/board.md](../../founder/board.md) Gate #1).
3.  **Irreversible rule mistakes and `GL004`/`GL005` reversal traps on append-only ledgers:** When an SDM promotes a faulty rule during active ticket triage, operator recovery must complete within 60 seconds without manual SQL intervention. Deleting rows from `graphlode.conservation_ledger` is blocked by `trg_05_immutable_conservation_ledger` and breaks the per-tenant SHA-256 hash chain, yet superseding a rule (`tx_superseded_at = now()`) and citing that superseded `entity_uid` (or a later-expired chatter waiver) on offsetting credit-reversal legs triggers `GL005` (`EntitlementMismatchError`) or `GL004` (`WaiverExpiredError`). Installing `git` (`GPLv2`) or `GitPython` into `graphlode-app:latest` to version `.graphlode/skills/` files expands the container vulnerability surface or consumes `<25`-package SBOM slots.
4.  **Client-visible portal chatter leakage:** In External Odoo, posting a `mail.message` without `subtype_xmlid = 'mail.mt_note'` or with external `partner_ids` emails internal margin calculations, variation drafts, Quarterly Business Review (`QBR`) goodwill notes, or Service Level Agreement (`SLA`) triage notes to the end client ([founder/offer.md](../../founder/offer.md) §2; [AGENTS.md](../../AGENTS.md) §3). Relying on prompt instructions or a single application helper leaves a single-point defect capable of staging public chatter payloads, while losing connectivity to External Odoo after ledger commit drops the audit link between `tx_batch_id` and the outbound `mail.mt_note` receipt.

## Goals

*   **Preserve Schema `graphlode`'s Six-Table Invariant & `4 / 24` Runtime SBOM:** Keep schema `graphlode` at its six Module `01` tables by placing `outbox_queue` in operational schema `graphlode_ops` (`FORCE ROW LEVEL SECURITY` + `deprovision_tenant_graph` purge), storing rule revisions authoritatively in `graphlode.domain_entities` with plain-text `.graphlode/skills/<tenant_id>/<rule_slug>.md` projections (zero `git` binary in `graphlode-app:latest`), and pinning `fastapi==0.165.2` and `uvicorn==0.56.0` (`4 / 24` runtime packages, `httpx==0.29.0` in `[dev]`, `0` fixable `HIGH`/`CRITICAL` Common Vulnerabilities and Exposures [`CVEs`] under `trivy --ignore-unfixed`).
*   **Sub-Millisecond In-Connection `SAVEPOINT` Dry-Run (`<1 ms` p95) & `<5 ms` ASGI/HTTP Boundary:** Evaluate speculative candidate branches as `graphlode_app` inside bounded `SAVEPOINT` subtransactions (`subtransaction depth <= 1`, zero external network or LLM I/O inside open database transactions) in `<1 ms` p95 per pinned-connection branch and `<5 ms` p95 end-to-end across FastAPI ASGI validation and `.jsonl` trajectory logging on `Node 1`.
*   **Sub-50ms Cumulative Behavioral-Contrast Probe (`<50 ms` p95):** Replay up to 50 settled historical `work_events` chronologically against a candidate rule override in `<50 ms` p95 on `Node 1` with zero persistent database or filesystem mutations during preview, accurately detecting cumulative `GL006` prepaid cap overruns, `tickets_flipped_count`, `previously_approved_broken`, and signed net deltas across `HARD_EXTERNAL_CASH`, `INTERCEPTED_SALARIED_HOURS`, and `QBR_GOODWILL_MEMO`.
*   **Dual-Layer `mail.mt_note` Outbox Guard (`PublicChatterLeakError` + `GL009`):** Reject any `graphlode_ops.outbox_queue` write or `OutboxWorker` dispatch where `subtype_xmlid != 'mail.mt_note'`, `is_internal != true`, `recipient_partner_ids` is non-empty, or `email_to` is non-null at both Python (`PublicChatterLeakError`) and PostgreSQL (`SQLSTATE 'GL009'`) layers across `archive-pov` and `private-vlan`.
*   **Atomic Non-Expiring `[60-Second Undo Last Rule]` (`<25 ms` p95):** Supersede a target rule revision, mint an active `rule_undo_receipt` provenance entity, mirror every leg of affected ledger batches to restore net `GL006` prepaid capacity while keeping `graphlode.verify_chain_integrity` valid, cancel `PENDING` outbox rows (`CANCELLED_BY_UNDO`) within the 60-second default hold window, idempotently enqueue internal retractions for `DISPATCHED` rows, and re-project `.graphlode/skills/<tenant_id>/<rule_slug>.md` (`60 seconds` defines the default outbox hold window and operator SLA, not an expiration cutoff).
*   **Lossless Bounded `DFSDT` Trajectory Logging & Zero-SSH Health Diagnostics:** Capture multi-attempt `episode_id` dry-run payloads and optional `CognitiveTraceEnvelope` annotations into `128 MiB`-capped per-tenant `.jsonl` ring buffers (erased alongside `.graphlode/skills/` and `outbox_spool/` on single-tenant offboarding under Saudi Personal Data Protection Law [`KSA PDPL`] and European General Data Protection Regulation [`GDPR`] workflows), and expose `GET /rpc/v1/sandbox/health` for zero-tenant container readiness and per-tenant outbox/chain diagnostics.

## Non-Goals

*   Implementing the live External-Odoo XML-RPC or JSON-RPC HTTP transport client, PDF MSA/SOW parser, or `graphlode_scrub.py` pseudonymizer (owned by `03_odoo_adapter_and_scrubber.md`; Module `02` defines the `OutboxTransport` protocol, `LocalSpoolTransport` for `archive-pov`, and caller-driven `OutboxWorker.drain_tenant_batch`).
*   Implementing `vLLM` inference clients, *Elephant*/*Goldfish* LLM prompt orchestration, or `<150 ms` `pgvector` P1/P2 runbook card retrieval queries (owned by `04_runtime_egm_and_fast_cards.md`).
*   Building HTML/HTMX views or PDF scorecard exports for the SDM Workbench (owned by `05_workbench_and_dual_scorecard.md`; Module `02` exposes a composable FastAPI `APIRouter` and Python service APIs).
*   Running Quantized Low-Rank Adaptation (`QLoRA`) weight training inside the Sprint 1 customer appliance (frozen to Sprint 3 by [docs/PRODUCT_INVARIANTS.md](../PRODUCT_INVARIANTS.md) §2.4; Module `02` emits training-ready `.jsonl` trajectory logs).
*   Adding `adapter_halopsa`, ConnectWise, Autotask, ServiceNow, customer-side Odoo `ir.ui.view` XML modules, or technician browser extensions ([docs/PRODUCT_INVARIANTS.md](../PRODUCT_INVARIANTS.md) §2.1–§2.3).

## Open Questions

None.

## Critical User Journeys (CUJs)

### CUJ 1: Multi-Branch `<BACKTRACK>` Dry-Run & Lossless `DFSDT` Trajectory Capture

*   **Given**: Tenant `tenant_au_001` (`ANZ_MON_FRI`, `required_clearances = {'DISP'}`) has an `SDM_SIGNED_OFF` `PREPAID_BLOCK` agreement (`prepaid_hours_cap = 10.00`, `9.00` net hours already consumed) and an active out-of-scope variation clause in `graphlode.domain_entities`.
*   **When**: An upstream caller (such as Module `04`'s planner emitting `<BACKTRACK>` retry and `<ERROR_ANALYSIS>` diagnostic trace tags) submits Attempt 1 to `POST /rpc/v1/sandbox/dry_run` (`episode_id = 'ep_901'`, `commit = false`) attempting to debit `2.50` hours to `PREPAID_BLOCK_BURNDOWN`, inspects the rejection, and submits Attempt 2 under `ep_901` splitting `1.00` hour to `PREPAID_BLOCK_BURNDOWN` and `1.50` hours to `VARIATION_DRAFT_OR_APPROVED` (`HARD_EXTERNAL_CASH`) with `commit = true` and an internal `mail.mt_note` summary.
*   **Then**:
    1. Attempt 1 evaluates inside `SAVEPOINT sp_branch` in `<1 ms` p95 (`<5 ms` p95 end-to-end ASGI/HTTP), raises `SQLSTATE 'GL006'` (`BlockHoursExhaustedError`, `overrun_hours = "1.50"`), pairs `ROLLBACK TO SAVEPOINT` with `RELEASE SAVEPOINT`, rolls back the outer transaction immediately (releasing `pg_advisory_xact_lock` with zero rows or `tenant_seq` gaps), and appends Attempt 1's lossless `action_payload`, `GL006` JSON `DETAIL`, and `cognitive_trace` to `.graphlode/runtime/trajectories/tenant_au_001/<YYYY-MM-DD>.0.jsonl`.
    2. Attempt 2 commits atomically with `graphlode_ops.outbox_queue` staging one `PENDING` `mail.mt_note` row and appends the verified winning branch to the same `episode_id` trajectory file.

### CUJ 2: Zero-SSH Rule Edit Gated by `<50 ms` Cumulative 50-Ticket Behavioral-Contrast Probe

*   **Given**: An SDM at an air-gapped GCC MSSP (`tenant_sa_002`, `KSA_SUN_THU`, `private-vlan` over TLSv1.3) edits an Active Directory migration exclusion rule from the local Workbench and clicks **Preview 50-Ticket Impact**.
*   **When**: `POST /rpc/v1/sandbox/probe` runs Step A (lock-free read of 50 settled historical `work_events` + multi-leg baseline allocations), Step B (`<2 ms` in-memory candidate synthesis for matched tickets while non-matching tickets stay at baseline), and Step C (superseding the prior active `rule_slug` row and staging the candidate `rule_revision` inside a rolled-back transaction before calling `graphlode_ops.probe_candidate_batches`).
*   **Then**: The probe completes in `<50 ms` p95 with zero disk writes to `.graphlode/skills/` and zero database residue, returning `tickets_evaluated = 50`, `tickets_matched_count`, `tickets_flipped_count`, `candidate_constraint_failures_count` (including cumulative `GL006` cap overruns across the replayed cohort), `previously_approved_broken`, and signed net deltas (`delta_hard_cash`, `delta_salaried_hours`, `delta_goodwill_memo`). When `previously_approved_broken > 0`, `POST /rpc/v1/sandbox/rules/promote` blocks promotion unless `force_override_reason` is non-empty.

### CUJ 3: `[60-Second Undo Last Rule]` Before and After Outbox Dispatch

*   **Given**: An SDM promoted Rule Revision `rev_04` (`rule_slug = 'ad_migration_exclusion'`) for `tenant_au_001`, under which two P3 tickets were booked: Batch `B1` (`PENDING` in `graphlode_ops.outbox_queue` inside its 60-second default `deliver_after` hold window, splitting `1.00` hour to `PREPAID_BLOCK_BURNDOWN` and `1.00` hour / `A$220.00` to `VARIATION_DRAFT_OR_APPROVED`) and Batch `B2` (already `DISPATCHED` after the 60-second hold window with receipt `odoo_msg_8812`, debiting `3.00` hours / `A$660.00` to `VARIATION_DRAFT_OR_APPROVED` / `HARD_EXTERNAL_CASH`).
*   **When**: The SDM triggers `[60-Second Undo Last Rule]` (`POST /rpc/v1/sandbox/undo`, whether 35 seconds or 20 minutes after promotion).
*   **Then**:
    1. Acquiring the canonical per-tenant lock `pg_advisory_xact_lock(hashtextextended('tenant_au_001', 0))` upfront, Graphlode sets `tx_superseded_at = now()` on `rev_04` (`tx_superseded_at` remains write-once) and inserts an active restored clone of `rev_03` (`external_system = 'graphlode_local'`, `external_entity_ref = 'ad_migration_exclusion'`).
    2. Graphlode inserts an active `entity_type = 'rule_undo_receipt'` row (`external_system = 'graphlode_local'`, `external_entity_ref = 'undo:<rev_04_uid>'`, `valid_window = '[-infinity,infinity)'`) and a `:DomainEntity` `SUPERSEDES` edge in `ag_tenant_au_001`.
    3. Graphlode mirrors every leg of `B1` and `B2` as balanced credit-reversal batches (`provenance_entity_uid = NULL` on `ENGINEER_CAPACITY_SOURCE` and `PREPAID_BLOCK_BURNDOWN` legs; `provenance_entity_uid = rule_undo_receipt_uid` on `VARIATION_DRAFT_OR_APPROVED` legs), restoring `1.00` net `GL006` prepaid hour and reducing signed net `HARD_EXTERNAL_CASH` by `A$880.00`.
    4. Graphlode transitions `B1`'s `PENDING` outbox row to `CANCELLED_BY_UNDO` (`0` External-Odoo chatter noise) and idempotently queues one compensating `mail.mt_note` retraction (`[SUPERSEDED BY SDM UNDO]`) citing `odoo_msg_8812` for `B2`.
    5. After commit, Graphlode atomically re-projects `.graphlode/skills/tenant_au_001/ad_migration_exclusion.md` from `rev_03`, and `graphlode.verify_chain_integrity('tenant_au_001')` returns `valid = true`.

### CUJ 4: Dual-Layer `mail.mt_note` Non-Leakage Guard (`PublicChatterLeakError` & `GL009`)

*   **Given**: A defective upstream caller or direct SQL client attempts to stage an outbound chatter row with `subtype_xmlid = 'mail.mt_comment'`, `is_internal = false`, `recipient_partner_ids = [402]`, or `email_to = 'cfo@client.com.au'`.
*   **When**: The payload reaches either the Python outbox validator or a direct `INSERT` / `UPDATE` on `graphlode_ops.outbox_queue` as `graphlode_app`.
*   **Then**: Python's pre-flight validator rejects the call before touching PostgreSQL by raising `PublicChatterLeakError` (`code = 'GL009'`), and any direct SQL write bypassing Python is rejected by `graphlode_ops.trg_05_enforce_internal_note_only` with `SQLSTATE 'GL009'` (`PublicChatterLeakError` mapped in `graphlode/db/errors.py`), preventing any `graphlode_app` caller or `OutboxWorker` drain from staging or dispatching non-`mail.mt_note` or externally addressed payloads.

## Technical Plan (Architecture)

### 1. System Topology, Dual-Profile Containers & `4 / 24` Runtime SBOM

Module `02` runs inside the existing `graphlode-app:latest` multi-stage runtime container (`python:3.12-slim-bookworm`, non-root `UID 10001`, `/var/lib/graphlode` pre-created with `10001:10001` `0700` ownership), adding two profile-scoped services (`sandbox-archive` and `sandbox-vlan`) to `docker-compose.yml` and exposing a composable FastAPI `APIRouter` (`create_sandbox_router()`) that Module `05` mounts in-process.

```text
+-----------------------------------------------------------------------------------+
| DOCKER COMPOSE PROFILES (graphlode-app:latest -> 4 / 24 Runtime SBOM Packages)    |
|                                                                                   |
|  Profile A: archive-pov                       Profile B: private-vlan             |
|  - sandbox-archive (network_mode: "none")     - sandbox-vlan (graphlode_internal) |
|  - Uvicorn UDS:                               - Uvicorn HTTP: 0.0.0.0:8000        |
|    /var/lib/graphlode/sandbox.sock              (internal: true; 0 host ports)    |
|  - DB via Unix socket /var/run/postgresql     - DB via TLSv1.3 db-vlan:5432       |
|  - Outbox: LocalSpoolTransport (.jsonl)       - Optional X-Graphlode-Internal-Token|
+---------------------------------------+-------------------------------------------+
                                        |
              +-------------------------+-------------------------+
              |  FastAPI / Python Service Layer (graphlode.sandbox)|
              |  - ConnectionCheckoutPool      (LifoQueue, 0 deps)|
              |  - SandboxEngine.dry_run()     (<1 ms in-conn p95)|
              |  - BehavioralProbeRunner       (<50 ms 50-tkt p95)|
              |  - RuleUndoOrchestrator        (rule_undo_receipt)|
              |  - OutboxService & Worker      (GL009 pre-flight) |
              |  - SkillProjectionStore        (DB -> .md export) |
              |  - TrajectorySink              (.jsonl ring-buf)  |
              +-------------------------+-------------------------+
                                        |
         psycopg3 (graphlode_app; SET LOCAL graphlode.tenant_id;
         lock_timeout='250ms', statement_timeout='2s'; zero network/LLM IO in tx)
                                        v
+-----------------------------------------------------------------------------------+
| CONTAINER: graphlode-db:latest (PostgreSQL 17 + Apache AGE 1.7.0 + pgvector 0.8.0)|
|                                                                                   |
|  Schema `graphlode` (6 TABLES UNCHANGED)     Schema `graphlode_ops` (0006 DDL)    |
|  1. tenants                                  1. outbox_queue (FORCE RLS)          |
|  2. agreements                                  - trg_00_tenant_context (GL007)   |
|  3. work_events                                 - trg_05_enforce_internal_note    |
|  4. capacity_allocations                          (SQLSTATE 'GL009' + C CHECKs)   |
|  5. domain_entities (rule_revision,          2. probe_candidate_batches(jsonb)    |
|     rule_undo_receipt, contract_clause, ...)    - Upfront cohort neutralization   |
|  6. conservation_ledger (GL001-GL006, sha256)   - Cumulative GL006 subxact replay |
|                                                                                   |
|  Per-Tenant AGE Graphs: ag_<tenant_id> (SUPERSEDES / CITES_PROVENANCE via Cypher) |
+-----------------------------------------------------------------------------------+
```

*   **Runtime Dependency Budget (`4 / 24` Top-Level Pinned Packages):** `[project].dependencies` in `pyproject.toml` pins `psycopg[binary]==3.3.9` (`LGPL-3.0-only` allowlisted client driver), `pydantic==2.14.4` (`MIT`), `fastapi==0.165.2` (`MIT`), and `uvicorn==0.56.0` (`BSD-3-Clause`). `httpx==0.29.0` (`BSD-3-Clause`) is pinned solely under `[project.optional-dependencies].dev` for in-process ASGI tests. Both `docker/app/Dockerfile` and `scripts/verify_sbom.sh` enforce `! command -v gcc g++ clang make bison flex git`.
*   **Zero-Dependency Pre-Warmed `psycopg3` Connection Pool (`ConnectionCheckoutPool`):** Because `psycopg_pool` is excluded from the `4 / 24` runtime SBOM and fresh PostgreSQL 17 `SCRAM-SHA-256` (4,096 PBKDF2 iterations) + TLSv1.3 handshakes take `8–15 ms`, `graphlode/sandbox/engine.py` provides a thread-safe stdlib `queue.LifoQueue[psycopg.Connection[Any]]` pool (`min_size=2, max_size=8`, pre-warmed and closed via FastAPI `lifespan`, executing `conn.rollback()` on checkin and replacing broken sockets). FastAPI routes are declared as synchronous `def` handlers so Starlette's worker threadpool checks out warm connections concurrently without blocking the asyncio event loop.
*   **Unified `.graphlode/` Runtime Layout & Dual-Profile Network Isolation:**
    *   All filesystem artifacts reside under `${GRAPHLODE_RUNTIME_DIR:-/var/lib/graphlode}/.graphlode/` (`0700` directories, `0600` files): `.graphlode/skills/<tenant_id>/<rule_slug>.md`, `.graphlode/runtime/trajectories/<tenant_id>/<YYYY-MM-DD>.<seq>.jsonl`, and `.graphlode/runtime/outbox_spool/<tenant_id>/notes.jsonl`.
    *   `sandbox-archive` (`profiles: ["archive-pov"]`): Runs with Docker `network_mode: "none"`, mounts `graphlode_pgsock:/var/run/postgresql` and `graphlode_runtime_archive:/var/lib/graphlode`, binds Uvicorn to Unix domain socket `/var/lib/graphlode/sandbox.sock`, and defaults outbox delivery to `LocalSpoolTransport`.
    *   `sandbox-vlan` (`profiles: ["private-vlan"]`): Attaches solely to `graphlode_internal` (`internal: true`, zero `0.0.0.0/0` route, zero host port bindings), connects to `db-vlan:5432` with `sslmode=require` as `graphlode_app`, mounts `graphlode_runtime_vlan:/var/lib/graphlode`, binds Uvicorn to `0.0.0.0:8000` on `graphlode_internal`, and enforces an optional constant-time `X-Graphlode-Internal-Token` header check whenever `GRAPHLODE_INTERNAL_RPC_TOKEN` is non-empty.
*   **Role & Caller-Driven Outbox Discipline:** Request handlers and caller-driven `OutboxWorker.drain_tenant_batch(tenant_id)` calls connect strictly as `graphlode_app` (`NOBYPASSRLS`, zero DDL, zero direct `ag_<tenant_id>` schema access). Module `02` runs zero background cross-tenant polling daemons (`archive-pov` batch jobs, Workbench retries, and Module `03`'s tenant-aware External-Odoo adapter invoke `drain_tenant_batch(tenant_id)` or `POST /rpc/v1/sandbox/outbox/drain` with an explicit `tenant_id`). Single-tenant offboarding invokes `graphlode.deprovision_tenant_graph(tenant_id)` via an isolated `graphlode_control` connection, commits, and then calls `purge_tenant_runtime_artifacts(runtime_dir, tenant_id)` to erase all three per-tenant directories (`trajectories`, `outbox_spool`, and `skills`).

### 2. Operational Schema `graphlode_ops`, `GL009` Outbox & Offboarding Hook (`0006_outbox_and_undo.sql`)

To preserve [AGENTS.md](../../AGENTS.md) §2's six-table invariant in schema `graphlode`, migration `sql/migrations/0006_outbox_and_undo.sql` creates operational schema `graphlode_ops` owned by `graphlode_owner` (`REVOKE ALL ON SCHEMA graphlode_ops FROM PUBLIC; GRANT USAGE ON SCHEMA graphlode_ops TO graphlode_owner, graphlode_control, graphlode_app;`). Database `search_path` (`pg_catalog, ag_catalog, graphlode, extensions`) remains unchanged; all `graphlode_ops` objects are schema-qualified.

#### 2.1 `graphlode_ops.outbox_queue` Schema & Dual-Layer `GL009` Guard

| Column | Type | Constraints & Purpose |
| :--- | :--- | :--- |
| `outbox_id` | `UUID` | `PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid()`; `UNIQUE (tenant_id, outbox_id)`. |
| `tenant_id` | `TEXT` | `NOT NULL REFERENCES graphlode.tenants(tenant_id)`. |
| `event_id` | `UUID` | `NOT NULL`; composite `FOREIGN KEY (tenant_id, event_id, agreement_id) REFERENCES graphlode.work_events(tenant_id, event_id, agreement_id)`. |
| `agreement_id` | `UUID` | `NOT NULL`; part of composite `work_events` FK ensuring tenant-scoped event ownership. |
| `tx_batch_id` | `UUID` | Nullable `UUID` linking ledger-settled or undo-reversal batches (`NULL` permitted for Module `04` P1/P2 `Restore First, Ledger Second` fast runbook cards dispatched before post-incident ledger booking). |
| `rule_entity_uid` | `UUID` | Nullable composite `FOREIGN KEY (tenant_id, rule_entity_uid) REFERENCES graphlode.domain_entities(tenant_id, entity_uid)` linking the rule revision that generated this note. |
| `supersedes_outbox_id` | `UUID` | Nullable composite `FOREIGN KEY (tenant_id, supersedes_outbox_id) REFERENCES graphlode_ops.outbox_queue(tenant_id, outbox_id)` populated on post-dispatch Undo retraction notes. |
| `idempotency_key` | `TEXT` | `NOT NULL`; `UNIQUE (tenant_id, idempotency_key)` preventing duplicate chatter posts across worker retries and Undo retraction races. |
| `target_system` | `TEXT` | `NOT NULL CHECK (target_system ~ '^[a-z][a-z0-9_]{1,31}$')` (PSA-agnostic lowercase slug format matching [01_substrate_and_ledger.md](./01_substrate_and_ledger.md); Sprint 1 allowlist `Literal['odoo_ext', 'archive_spool']` enforced in Python Pydantic models). |
| `target_model` | `TEXT` | `NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(target_model)) > 0)` (e.g., `'helpdesk.ticket'`, `'project.task'`). |
| `target_record_ref` | `TEXT` | `NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(target_record_ref)) > 0)` (External-Odoo record ID). |
| `subtype_xmlid` | `TEXT` | `NOT NULL DEFAULT 'mail.mt_note' CHECK (subtype_xmlid = 'mail.mt_note')`. |
| `is_internal` | `BOOLEAN` | `NOT NULL DEFAULT true CHECK (is_internal IS TRUE)`. |
| `recipient_partner_ids` | `BIGINT[]` | `NOT NULL DEFAULT '{}' CHECK (pg_catalog.cardinality(recipient_partner_ids) = 0)`. |
| `email_to` | `TEXT` | `CHECK (email_to IS NULL)`. |
| `note_body_md` | `TEXT` | `NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(note_body_md)) > 0)`. |
| `status` | `TEXT` | `NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'DISPATCHED', 'CANCELLED_BY_UNDO', 'DEAD_LETTER'))`. |
| `deliver_after` | `TIMESTAMPTZ` | `NOT NULL DEFAULT now()` (`now() + interval '60 seconds'` default hold window for P3/P4 rule-driven notes; `now()` for P1/P2 fast cards and post-dispatch Undo retractions). |
| `attempt_count` | `INTEGER` | `NOT NULL DEFAULT 0 CHECK (attempt_count >= 0)`. |
| `max_attempts` | `INTEGER` | `NOT NULL DEFAULT 5 CHECK (max_attempts BETWEEN 1 AND 20)`. |
| `external_receipt_ref` | `TEXT` | Populated upon `DISPATCHED` transition with External-Odoo `mail.message` ID or local spool receipt URI (decoupling post-commit writeback receipts from `graphlode.conservation_ledger` per [01_substrate_and_ledger.md](./01_substrate_and_ledger.md)). |
| `last_error` | `TEXT` | Sanitized transport failure code/reason (never raw credentials or bearer headers). |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT now()`. |
| `dispatched_at` | `TIMESTAMPTZ` | Timestamp when `status` transitioned to `DISPATCHED`. |
| `cancelled_at` | `TIMESTAMPTZ` | Timestamp when `status` transitioned to `CANCELLED_BY_UNDO`. |

#### 2.2 RLS, `GL009` Trigger Precedence, Offboarding & Idempotent Three-Phase Drain

*   **Indexes & `FORCE ROW LEVEL SECURITY`:** Partial indexes `idx_outbox_pending_due (tenant_id, deliver_after) WHERE status = 'PENDING'`, `idx_outbox_batch (tenant_id, tx_batch_id) WHERE tx_batch_id IS NOT NULL`, and `idx_outbox_rule (tenant_id, rule_entity_uid) WHERE rule_entity_uid IS NOT NULL` back worker claims, health lag checks, and Undo lookups. `ENABLE` + `FORCE ROW LEVEL SECURITY` defines `outbox_queue_tenant_sel`, `outbox_queue_tenant_ins`, `outbox_queue_tenant_upd` (`tenant_id = NULLIF(current_setting('graphlode.tenant_id', true), '')`), and `outbox_queue_owner_del` (`CURRENT_USER = 'graphlode_owner'` with matching `graphlode.tenant_id`). `graphlode_app` receives `SELECT, INSERT, UPDATE` only (`DELETE` revoked).
*   **Deterministic `GL009` Trigger Precedence Over Table `CHECK`s:** `trg_00_tenant_context` invokes `graphlode.trg_enforce_tenant_context()` (`GL007`), and `trg_05_enforce_internal_note_only BEFORE INSERT OR UPDATE` runs *before* PostgreSQL evaluates table `CHECK` constraints, invoking `graphlode.raise_gl_error('GL009', 'PublicChatterLeakError', ...)` with structured JSON `DETAIL` (`subtype_xmlid`, `is_internal`, `recipient_count`, `has_email_to`) whenever any of the four internal-note invariants is violated. `graphlode/db/errors.py` registers `PublicChatterLeakError` (`CODE = "GL009"`), and Python's pre-flight `assert_internal_chatter_safe` raises the same exception class before touching PostgreSQL.
*   **Offboarding Update (`graphlode.deprovision_tenant_graph`):** Under `SET LOCAL ROLE graphlode_owner;`, `0006_outbox_and_undo.sql` updates `SECURITY DEFINER` `graphlode.deprovision_tenant_graph(p_tenant_id TEXT)` (`SET search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions`) to execute a single statement `DELETE FROM graphlode_ops.outbox_queue WHERE tenant_id = p_tenant_id;` immediately before `DELETE FROM graphlode.conservation_ledger`.
*   **Three-Phase Outbox Drain Without Holding DB Locks Across I/O:** `OutboxWorker.drain_tenant_batch(tenant_id, limit=25)` executes:
    1.  **Phase A (Claim Lease):** Short transaction (`lock_timeout = '250ms'`) claims up to `limit` due `PENDING` rows (`deliver_after <= now()`) via `FOR UPDATE SKIP LOCKED`, increments `attempt_count`, advances `deliver_after` by a bounded exponential backoff lease (`min(300, 5 * 2^attempt_count)` seconds), and commits (`<2 ms`).
    2.  **Phase B (Connection-Free Delivery):** Calls `OutboxTransport.deliver(item)` with zero database connection open (re-running `assert_internal_chatter_safe` prior to serialization).
    3.  **Phase C (Finalize Receipt, Dead-Letter, or Undo Race Retraction):** Short transaction inspects the claimed row: if `status = 'PENDING'` and delivery succeeded, transitions to `DISPATCHED` with `external_receipt_ref`; if `[60-Second Undo Last Rule]` transitioned the row to `CANCELLED_BY_UNDO` during Phase B and delivery succeeded, records `external_receipt_ref` and inserts a compensating `[SUPERSEDED BY SDM UNDO]` `mail.mt_note` retraction (`idempotency_key = 'undo:' || outbox_id::text`, copying `event_id`, `agreement_id`, `target_system`, `target_model`, `target_record_ref`, `tx_batch_id = NULL`, `rule_entity_uid = NULL`, `supersedes_outbox_id = outbox_id`) via `ON CONFLICT (tenant_id, idempotency_key) DO NOTHING`; if delivery failed while `status = 'PENDING'`, records sanitized `last_error` and sets `DEAD_LETTER` when `attempt_count >= max_attempts`.

### 3. Single-Connection `SAVEPOINT` Dry-Run Engine (`<1 ms` In-Connection / `<5 ms` ASGI p95)

`SandboxEngine.dry_run(request, *, conn=None)` (`graphlode/sandbox/engine.py`) evaluates speculative multi-action candidate branches (`domain_entities`, `cypher_calls`, `ledger_entries`, and `outbox_notes`):

1.  **Pre-Flight Validation (0 DB Locks):** Validates `DryRunRequest`, checks `tenant_id ~ '^[a-z0-9_]{3,48}$'`, and runs `assert_internal_chatter_safe` on every `OutboxNoteInput` (raising `PublicChatterLeakError` [`GL009`] before acquiring a connection).
2.  **Connection Checkout & Transaction Ownership Contract:**
    *   **Pool-Owned or `IDLE` Connection (`owns_outer_tx = True`):** When `conn is None` (checked out from `ConnectionCheckoutPool`) or `conn` is passed in `psycopg.pq.TransactionStatus.IDLE`, `SandboxEngine` starts the outer transaction, sets `SET LOCAL lock_timeout = '250ms'; SET LOCAL statement_timeout = '2s'; SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true); SAVEPOINT sp_branch;`, and owns final `conn.rollback()` / `conn.commit()`.
    *   **Caller-Owned `INTRANS` Connection (`owns_outer_tx = False`):** When a caller passes an already-active `INTRANS` connection (such as pytest's `app_conn` fixture or an in-process multi-branch session), `SandboxEngine` binds `set_config('graphlode.tenant_id', %s, true)` and opens `SAVEPOINT sp_branch;` without calling `conn.rollback()` or `conn.commit()`, preserving the caller's outer transaction state.
3.  **Speculative Mutations & Immediate Deferred Verification:** Inserts candidate `graphlode.domain_entities` rows, invokes parameterized `graphlode.exec_cypher(query, params)` calls (`GL007` `TenantContextError` / `GL008` `CypherInjectionError`), inserts candidate `graphlode.conservation_ledger` legs, stages candidate `graphlode_ops.outbox_queue` rows (`GL009`), and forces deferred trigger evaluation inside `sp_branch`:
    ```sql
    SET CONSTRAINTS ALL IMMEDIATE;
    SET CONSTRAINTS ALL DEFERRED;
    ```
4.  **Deterministic Savepoint Teardown (`subtransaction depth <= 1`):**
    *   **On `commit=False` (default) or `psycopg.Error`:** Maps `GL001`–`GL009` via `map_psycopg_error`, executes `ROLLBACK TO SAVEPOINT sp_branch; RELEASE SAVEPOINT sp_branch;` (PostgreSQL automatically reverts transaction-local GUCs including `graphlode._verified_batch_key` across `ROLLBACK TO SAVEPOINT`, returning subtransaction depth to `0`), and if `owns_outer_tx` is `True`, immediately executes `conn.rollback()` so `pg_advisory_xact_lock(hashtextextended(tenant_id, 0))` is released in `<1 ms`.
    *   **On `commit=True` with zero errors:** Executes `RELEASE SAVEPOINT sp_branch;` and, if `owns_outer_tx` is `True`, immediately executes `conn.commit()`.
5.  **Post-Transaction Lossless `DFSDT` Trace Append:** Outside the database transaction, appends a `TrajectoryRecord` containing `action_payload` and optional `cognitive_trace` to `TrajectorySink`.

### 4. Hybrid Three-Step 50-Ticket Behavioral-Contrast Probe (`<50 ms` p95)

`BehavioralProbeRunner.run_probe` (`graphlode/sandbox/probe.py`) evaluates historical impact in three steps without a PL/pgSQL rule-DSL interpreter or per-ticket client round-trips:

1.  **Step A — Lock-Free Settled Historical Cohort (`1` Read-Only Query, `0` Advisory Locks):**
    *   Queries up to `sample_size` (default `50`, max `100`) recent `graphlode.work_events` having positive net settled `ENGINEER_CAPACITY_SOURCE` hours (`SUM(credit_hours - debit_hours) > 0`, excluding unsettled or net-zero reversed tickets), then orders the sampled cohort chronologically (`service_timestamp ASC, event_id ASC`).
    *   Retrieves agreement metadata (`archetype`, `ruleset_status`, `prepaid_hours_cap`, `rate_card_matrix`, `valid_window`), `graphlode.classify_rate_tier(tenant_id, service_timestamp)`, `loaded_hourly_cost` for the ticket's settled `baseline_engineer_id`, `baseline_prepaid_net_hours`, and the multi-leg baseline sink allocation map (`(bucket, realization_class) -> (net_hours, signed_net_value)`, where signed net value sums `CASE WHEN debit_hours > 0 THEN economic_value ELSE -economic_value END` strictly over sink buckets `bucket <> 'ENGINEER_CAPACITY_SOURCE'`). Closes the read transaction immediately.
2.  **Step B — In-Memory Candidate Synthesis & Non-Matching Passthrough (`<2 ms` in Python):**
    *   If `ProbeRequest.candidate_batches` is pre-supplied (used by Module `04` `Harness2`), uses those batches directly; otherwise evaluates `CandidateRuleSpec` (predicate matching optional `priority_levels`, `escalation_tiers`, `rate_tiers`, `required_ci_tags` subset check, and `external_source_models`, plus open `rule_payload: dict[str, Any]` metadata for Modules `04`–`05`).
    *   **Non-matching tickets** remain at baseline in Python (`0` flip, `0` economic delta) and are omitted from `p_batches` so their committed `PREPAID_BLOCK_BURNDOWN` rows stay untouched in PostgreSQL.
    *   **Matched tickets** synthesize balanced candidate legs using the ticket's settled hours and `baseline_engineer_id`, computing `economic_value` from `hours * rate_card_matrix[rate_tier] * rate_multiplier` (`HARD_EXTERNAL_CASH` / `QBR_GOODWILL_MEMO`) or `hours * loaded_hourly_cost` (`INTERCEPTED_SALARIED_HOURS`), and enter `p_batches` in chronological order.
3.  **Step C — Single-Call Cumulative Server-Side Verification (`graphlode_ops.probe_candidate_batches`, `<15 ms`):**
    *   Opens one rolled-back transaction (`lock_timeout = '250ms'`, `statement_timeout = '2s'`, `SET LOCAL graphlode.tenant_id`), supersedes any existing active `rule_revision` for `(tenant_id, 'graphlode_local', 'rule_revision', rule_slug)` (`tx_superseded_at = now()`) to avoid `uq_domain_entities_ext_ref` collisions, stages the candidate `rule_revision` row (`external_system = 'graphlode_local'`, `valid_window = '[-infinity,infinity)'::tstzrange` default so historical `service_timestamp` values satisfy `GL005`), and calls:
        ```sql
        SELECT * FROM graphlode_ops.probe_candidate_batches(p_batches := %s::jsonb);
        ```
    *   `graphlode_ops.probe_candidate_batches(p_batches JSONB) RETURNS TABLE (event_id UUID, passed BOOLEAN, gl_code TEXT, error_detail JSONB)` runs `SECURITY INVOKER` (`EXECUTE` revoked from `PUBLIC` and `graphlode_control`, granted strictly to `graphlode_app`):
        *   **Upfront Matched-Cohort Prepaid Neutralization:** Before the per-ticket loop, for every matched item in `p_batches` with `baseline_prepaid_net_hours > 0`, inserts a balanced two-leg neutralization batch anchored on that matched ticket's own `(event_id, agreement_id, baseline_engineer_id)` (`debit_hours` on `ENGINEER_CAPACITY_SOURCE` + `credit_hours` on `PREPAID_BLOCK_BURNDOWN`, `provenance_entity_uid = NULL`, verified via `SET CONSTRAINTS ALL IMMEDIATE; SET CONSTRAINTS ALL DEFERRED;`), satisfying composite `work_events` FKs and `GL003` clearances with zero synthetic IDs.
        *   **Cumulative Per-Ticket Subtransaction Loop (Zero Synthetic Exceptions):** Iterates `p_batches` chronologically inside `BEGIN ... EXCEPTION` blocks, inserting candidate legs and running `SET CONSTRAINTS ALL IMMEDIATE; SET CONSTRAINTS ALL DEFERRED;`. Passing tickets exit the block normally (PostgreSQL releases the subtransaction keeping `subtransaction depth <= 1` while retaining cumulative `PREPAID_BLOCK_BURNDOWN` mutations so multi-ticket `GL006` cap exhaustion is detected). Inside `EXCEPTION WHEN OTHERS`, captures `SQLSTATE` and JSON `DETAIL`, and if the failed ticket had `baseline_prepaid_net_hours > 0`, explicitly executes `SET CONSTRAINTS ALL DEFERRED;` first before inserting a balanced two-leg restoration batch on `(event_id, agreement_id, baseline_engineer_id)` followed by `SET CONSTRAINTS ALL IMMEDIATE; SET CONSTRAINTS ALL DEFERRED;` so leg 1 never fires `GL001` prematurely.
    *   Immediately rolls back the outer transaction (`0` DB or disk residue) and returns `BehavioralContrastReport` (`tickets_evaluated`, `tickets_matched_count`, `tickets_flipped_count`, `candidate_constraint_failures_count`, `previously_approved_broken` [matched tickets whose baseline had `0` `HARD_EXTERNAL_CASH` that either failed `GL001`–`GL006` or flipped into `HARD_EXTERNAL_CASH`], `delta_hard_cash`, `delta_salaried_hours`, `delta_goodwill_memo`, and per-ticket `items`).

### 5. DB-Authoritative Skill Bundles, Plain-Text `.md` Projection & `[60-Second Undo Last Rule]`

#### 5.1 DB-Authoritative Skill Revisions & Plain-Text `.md` Materialization (`graphlode/sandbox/skill_store.py`)

`graphlode.domain_entities` (`entity_type = 'rule_revision'`, `external_system = 'graphlode_local'`, `external_entity_ref = rule_slug`) is the single authoritative store for rule revisions, reusing Module `01`'s `uq_domain_entities_ext_ref` partial unique index and `pg_dump` / `pg_restore` durability with zero dual-store split-brain:

*   `canonical_payload` stores `{revision_sha256, parent_entity_uid, rule_slug, rule_spec, markdown_doc}`, where `revision_sha256` is the SHA-256 hex digest of canonical sorted-key JSON `{rule_slug, schema_version, rule_spec, markdown_doc}` (independent of `entity_uid`, so parent-clone restores retain identical content digests).
*   `SkillProjectionStore` materializes human-readable `.graphlode/skills/<tenant_id>/<rule_slug>.md` (`0600`) *after* PostgreSQL `COMMIT` via write-to-temp + `os.fsync` + atomic `os.replace`, embedding deterministic header metadata (`rule_slug`, `entity_uid`, `revision_sha256`, `schema_version`) above the Markdown body and JSON `rule_spec` block for customer exit portability ([founder/offer.md](../../founder/offer.md)).
*   `reconcile_tenant_skills(conn, tenant_id)` queries active `domain_entities` (`entity_type = 'rule_revision'`, `tx_superseded_at IS NULL`) and atomically regenerates `.md` files (removing stale `.md` files with no active rule), recovering 100% of `.graphlode/skills/<tenant_id>/` even on an empty volume after `pg_restore` or a post-commit process crash. At startup, `create_sandbox_app` scans any existing `.graphlode/skills/<tenant_id>/` directories on disk to reconcile them, and `get_active_skill` reconciles lazily on digest mismatch.

#### 5.2 Unified-Lock Rule Promotion & `[60-Second Undo Last Rule]` (`graphlode/sandbox/undo.py`)

*   **Promotion Gate (`promote_rule`):** Runs `BehavioralProbeRunner.run_probe` first; if `previously_approved_broken > 0` and `force_override_reason` is empty, returns `promoted = False` with the probe report before mutating DB or disk. Otherwise, opens a `graphlode_app` transaction (`lock_timeout = '250ms'`, `statement_timeout = '2s'`, `SET LOCAL graphlode.tenant_id`), acquires the canonical per-tenant lock `pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(tenant_id, 0))`, supersedes any prior active `rule_revision` for `(tenant_id, 'graphlode_local', 'rule_revision', rule_slug)`, inserts the new `rule_revision` row (`valid_window = '[-infinity,infinity)'::tstzrange` default) plus a `:DomainEntity {entity_uid: $uid, entity_type: 'rule_revision'}` vertex and `SUPERSEDES` edge in `ag_<tenant_id>`, commits, and projects `.graphlode/skills/<tenant_id>/<rule_slug>.md`.
*   **Non-Expiring `[60-Second Undo Last Rule]` (`undo_rule`, `<25 ms` p95):** `60 seconds` defines the default `deliver_after` hold window on rule-driven P3/P4 `outbox_queue` rows and target operator recovery SLA, not an expiration cutoff:
    1.  **Canonical Per-Tenant Lock & Idempotent Target Resolution:** Opens a `graphlode_app` transaction and acquires `pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(tenant_id, 0))` upfront—serializing cleanly against `SandboxEngine` ledger commits so no in-flight `dry_run(commit=True)` citing the undone rule can commit after Undo finishes.
        *   If `UndoRequest.rule_entity_uid` is provided and an active `rule_undo_receipt` (`external_entity_ref = 'undo:' || rule_entity_uid::text`) already exists, returns that stored receipt idempotently (`already_undone = True`, zero duplicate reversals).
        *   If `rule_entity_uid` is omitted, selects the latest active `rule_revision` (`tx_superseded_at IS NULL`, filtered by optional `rule_slug`, ordered by `tx_recorded_at DESC, entity_uid DESC`; raises `LookupError` -> HTTP `404` if none exists).
    2.  **Supersede Target Rule & Mint `rule_undo_receipt`:**
        *   Sets `tx_superseded_at = now()` on the target `rule_revision` row, and if `parent_entity_uid` existed, inserts a new active `rule_revision` clone of that parent (`external_system = 'graphlode_local'`, `external_entity_ref = rule_slug`) so `tx_superseded_at` remains write-once.
        *   Inserts an active `graphlode.domain_entities` row with `entity_type = 'rule_undo_receipt'`, `external_system = 'graphlode_local'`, `external_entity_ref = 'undo:' || undone_entity_uid::text`, `schema_version = '1.0.0'`, `valid_window = '[-infinity,infinity)'::tstzrange`, and `canonical_payload` recording `undone_entity_uid`, `restored_entity_uid`, `restored_revision_sha256`, `reversed_tx_batch_ids`, `actor`, and `reason`, plus `:DomainEntity` `SUPERSEDES` edge(s) in `ag_<tenant_id>`.
    3.  **Whole-Batch Double-Entry Mirroring (`GL001`–`GL006` Safe):**
        *   Finds all un-reversed `DISTINCT tx_batch_id`s linked to `undone_entity_uid` (via `conservation_ledger.provenance_entity_uid` or `graphlode_ops.outbox_queue.rule_entity_uid`, excluding batches already recorded in an active `rule_undo_receipt`).
        *   Mirrors **every leg** of each matched `tx_batch_id` ordered by `entry_id` under a new `reversal_tx_batch_id`: swaps `debit_hours` and `credit_hours`, preserves non-negative `economic_value`, uses `UndoRequest.acting_engineer_id` if provided (else original `engineer_id`), sets `provenance_entity_uid = NULL` on `ENGINEER_CAPACITY_SOURCE`, `COVERED_AYCE_DELIVERY`, and `PREPAID_BLOCK_BURNDOWN` legs (preventing `GL004` failures on later-expired waivers), and sets `provenance_entity_uid = rule_undo_receipt_uid` on `VARIATION_DRAFT_OR_APPROVED` and `QBR_GOODWILL_LEDGER` legs.
    4.  **Dual-Mode Outbox Cancellation & Idempotent Retraction:** Transitions matching `PENDING` rows in `graphlode_ops.outbox_queue` to `CANCELLED_BY_UNDO` (`cancelled_at = now()`), and for each matching `DISPATCHED` row inserts one compensating `PENDING` `mail.mt_note` retraction (`deliver_after = now()`, `supersedes_outbox_id = old.outbox_id`, `tx_batch_id = reversal_by_orig.get(old.tx_batch_id)`, `idempotency_key = 'undo:' || old.outbox_id::text`) with `ON CONFLICT (tenant_id, idempotency_key) DO NOTHING` citing `old.external_receipt_ref`.
    5.  **Commit & `.md` Re-Projection:** Runs `SET CONSTRAINTS ALL IMMEDIATE; SET CONSTRAINTS ALL DEFERRED;`, commits, and updates or removes `.graphlode/skills/<tenant_id>/<rule_slug>.md` via `SkillProjectionStore`.

### 6. Lossless `DFSDT` Trajectory Sink & FastAPI `/rpc/v1/sandbox/*` Surface

*   **Lossless Tenant-Partitioned `.jsonl` Trajectory Logger (`graphlode/sandbox/trajectory.py`):**
    *   Writes to `${GRAPHLODE_RUNTIME_DIR}/.graphlode/runtime/trajectories/<tenant_id>/<YYYY-MM-DD>.<seq>.jsonl` (`0700` dir, `0600` files, `tenant_id ~ '^[a-z0-9_]{3,48}$'` validated against path traversal), guarded by a per-tenant `threading.Lock`.
    *   Starts at `<YYYY-MM-DD>.0.jsonl`, rolls to `<YYYY-MM-DD>.<seq+1>.jsonl` whenever appending a line would exceed `max_bytes_per_file = 16 MiB`, and prunes oldest `.jsonl` files in the tenant folder whenever file count exceeds `max_rotated_files_per_tenant = 8` (`128 MiB` per-tenant ceiling).
    *   Each line serializes `TrajectoryRecord`, pairing `episode_id`, `attempt_index`, `committed`, `passed`, `gl_code`, `constraint_detail`, and `latency_us` with lossless `action_payload: dict[str, Any]` (exact candidate `ledger_entries`, `domain_entities`, `cypher_calls`, and `outbox_notes`) and optional `cognitive_trace: CognitiveTraceEnvelope | None` (`context_snapshot`, `syntax_grounding`, `error_analysis`, `backtrack_decision`, `verify_verdict`) so Sprint 3 `DFSDT` QLoRA compilers train directly on Module `02`–`04` logs without schema migration.
*   **Composable FastAPI Router (`graphlode/sandbox/api.py`):**
    *   `POST /rpc/v1/sandbox/dry_run` -> HTTP `200` (`DryRunResponse`; deterministic `GL001`–`GL009` rejections return HTTP `200` with `valid=False`, `gl_code`, `explanation`, and `detail`).
    *   `POST /rpc/v1/sandbox/probe` -> HTTP `200` (`BehavioralContrastReport`; HTTP `400` on `GL007`).
    *   `POST /rpc/v1/sandbox/rules/promote` -> HTTP `200` (`RulePromoteResponse`, with `promoted=False` when blocked by `previously_approved_broken > 0`; HTTP `400` on `GL007`).
    *   `POST /rpc/v1/sandbox/undo` -> HTTP `200` (`UndoResponse`, including idempotent retries; HTTP `404` when no matching rule exists; HTTP `400` on `GL002`/`GL003`/`GL007`).
    *   `POST /rpc/v1/sandbox/outbox/drain` -> HTTP `200` (`OutboxDrainResponse`; HTTP `400` on `GL007`).
    *   `GET /rpc/v1/sandbox/health` -> Accepts optional `tenant_id: str | None = None`, `verify_chain: bool = True`, and `force_verify_chain: bool = False`. When `tenant_id` is omitted, executes `SELECT 1` as `graphlode_app` and returns HTTP `200` (`status="ok"`, `db_reachable=True`) for zero-tenant container boot checks; when `tenant_id` is supplied, returns outbox lag/dead-letter metrics plus `graphlode.verify_chain_integrity(tenant_id)` (memoized for `60s` by `(tenant_id, tail_tenant_seq, tail_row_hash)` unless `force_verify_chain=True`; HTTP `400` on `GL007`).

## Alternatives Considered

### Alternative A: External Message Broker (`Redis` / `RabbitMQ` / `Celery`) for Outbox Dispatch & Background Probes

*   **Pros**: Decouples asynchronous job scheduling from PostgreSQL polling and offers standalone queue dashboards.
*   **Cons**: Violates single-engine `PostgreSQL 17` co-location ([AGENTS.md](../../AGENTS.md) §2), consumes extra containers and `<25`-package SBOM slots, and breaks single-transaction atomic commit coupling between `graphlode.conservation_ledger` writes and `mail.mt_note` outbox staging.
*   **Reason for Rejection**: Rejected by author: `graphlode_ops.outbox_queue` with `FOR UPDATE SKIP LOCKED` inside the co-located `PostgreSQL 17` instance guarantees atomic ledger-and-outbox commits with zero extra containers or runtime packages.

### Alternative B: Installing `git` (`GPLv2`) or Dual-Store Filesystem `blobs/` + `heads/` Object Databases for `.graphlode/skills/`

*   **Pros**: Subprocess `git` reuses standard CLI commit/revert workflows, while a custom content-addressed `blobs/<sha256>.json` + `heads/` store avoids `git` binaries.
*   **Cons**: Installing `git` into `graphlode-app:latest` adds `GPLv2` binaries and transitive OS packages to the container scan surface and introduces `.git/index.lock` contention; adding `GitPython`/`dulwich` consumes SBOM slots; and maintaining a separate `blobs/` + `heads/` object store alongside `graphlode.domain_entities` creates dual-store split-brain where `pg_dump` / `pg_restore` onto a fresh container volume loses filesystem-only Markdown docs.
*   **Reason for Rejection**: Rejected by author: Storing `{revision_sha256, parent_entity_uid, rule_slug, rule_spec, markdown_doc}` authoritatively in `graphlode.domain_entities` and projecting plain-text `.graphlode/skills/<tenant_id>/<rule_slug>.md` files post-commit eliminates `git` and dual-store drift while surviving `pg_restore` onto blank volumes.

### Alternative C: In-Place `DELETE` of Recent `conservation_ledger` Rows or Citing Superseded Rule UIDs on Reversal Legs

*   **Pros**: Deleting recent rows avoids reversal entries, while reusing the undone rule's `entity_uid` avoids creating a `rule_undo_receipt` row.
*   **Cons**: Deleting rows from `graphlode.conservation_ledger` is blocked by `trg_05_immutable_conservation_ledger` and breaks SHA-256 audit chains, while setting `tx_superseded_at = now()` on the undone rule and citing that superseded `entity_uid` on `VARIATION_DRAFT_OR_APPROVED` or `QBR_GOODWILL_LEDGER` credit-reversal legs fails `fn_verify_conservation_batch` with `SQLSTATE 'GL005'`.
*   **Reason for Rejection**: Rejected by author: Minting an active `rule_undo_receipt` (`valid_window = '[-infinity,infinity)'`) and mirroring every leg of each affected `tx_batch_id` preserves append-only hash-chain integrity, satisfies `GL001`–`GL006`, and restores net `GL006` prepaid capacity.

### Alternative D: 50-Round-Trip Client Loop, Full PL/pgSQL Rule-DSL Interpreter, or Per-Ticket Synthetic-Exception Subtransaction Rollback

*   **Pros**: Running 50 separate Python `SAVEPOINT` calls reuses `SandboxEngine` directly; embedding the rule predicate DSL in PL/pgSQL runs inside one SQL call; and rolling back every passing ticket via a synthetic exception isolates each ticket to point-in-time state.
*   **Cons**: Issuing 200+ SQL statements over TLSv1.3 (`private-vlan`) threatens `<50 ms` p95 and lengthens advisory-lock hold times; embedding rule predicates in PL/pgSQL duplicates Python validation logic; and rolling back passing tickets hides cumulative `GL006` prepaid cap overruns across a 50-ticket replay cohort.
*   **Reason for Rejection**: Rejected by author: The hybrid three-step probe (lock-free settled snapshot -> `<2 ms` Python candidate synthesis for matched tickets -> one server-side `graphlode_ops.probe_candidate_batches` call with upfront matched-ticket neutralization and normal subtransaction release) keeps rule evaluation in Python while catching cumulative `GL006` overruns in `<15 ms` of database time.

## Risks, Scalability Limits & Mitigations

*   **Per-Tenant Advisory Lock Contention Across Live Writes, 50-Ticket Probes, and Rule Undo:**
    *   *Risk:* `trg_10_seal_ledger_hash_chain`, `promote_rule`, and `undo_rule` share `pg_advisory_xact_lock(hashtextextended(tenant_id, 0))` to guarantee gapless hash chains and prevent post-Undo orphaned commits; a stalled probe or undo transaction on `tenant_x` could delay concurrent ledger writes for `tenant_x`.
    *   *Mitigation:* Step A and Step B of the 50-ticket probe hold zero advisory locks; Step C, `dry_run`, `promote_rule`, and `undo_rule` enforce `SET LOCAL lock_timeout = '250ms'` and `SET LOCAL statement_timeout = '2s'` and terminate outer pool transactions immediately on return; and distinct tenants hash to independent 64-bit lock keys.
*   **Post-Promotion Clearance or Agreement Drift Before Late `[60-Second Undo Last Rule]` Invocation:**
    *   *Risk:* Because `undo_rule` has no expiration cutoff, an SDM invoking Undo hours or days after promotion may encounter a batch whose original `engineer_id` later had a clearance revoked (`GL003`) or whose `agreements.ruleset_status` was reverted to `DRAFT_UNVERIFIED` (`GL002`).
    *   *Mitigation:* `UndoRequest` accepts an optional cleared `acting_engineer_id` override for reversal attribution when a historical engineer is offboarded or de-cleared, `COVERED_AYCE_DELIVERY` and `PREPAID_BLOCK_BURNDOWN` reversal legs clear `provenance_entity_uid = NULL` so expired waivers cannot trip `GL004`, and `GL002`/`GL003` diagnostics return actionable `.explain()` guidance via HTTP `400`.
*   **In-Flight Outbox Delivery Racing Against `[60-Second Undo Last Rule]`:**
    *   *Risk:* `OutboxWorker` may claim a due `PENDING` row after the 60-second hold window (Phase A) and be mid-delivery (Phase B) while an SDM triggers `[60-Second Undo Last Rule]`.
    *   *Mitigation:* Sub-60-second Undos transition `PENDING` rows to `CANCELLED_BY_UNDO` before Phase A claims them; if Undo fires during an active Phase-B lease, Phase C observes `status = 'CANCELLED_BY_UNDO'`, records `external_receipt_ref`, and inserts the `[SUPERSEDED BY SDM UNDO]` retraction note with `ON CONFLICT (tenant_id, idempotency_key) DO NOTHING`.
*   **Process Crash or Fresh-Volume `pg_restore` Desynchronizing `.graphlode/skills/` Files:**
    *   *Risk:* A container `SIGKILL` after PostgreSQL `COMMIT` or a `pg_restore` onto an empty runtime volume leaves `.graphlode/skills/<tenant_id>/` missing or stale.
    *   *Mitigation:* `graphlode.domain_entities` stores the complete `{rule_spec, markdown_doc, revision_sha256}` payload, and `reconcile_tenant_skills(conn, tenant_id)` deterministically regenerates `.md` files on startup and digest mismatch.
*   **Local NVMe Disk Growth & Post-Offboarding Residue:**
    *   *Risk:* Continuous `.jsonl` trajectory logging across 150 tenants could fill local NVMe volumes or leave tenant artifacts on disk after contract termination.
    *   *Mitigation:* `TrajectorySink` enforces a `128 MiB` per-tenant ring buffer (`16 MiB x 8` rotated `<YYYY-MM-DD>.<seq>.jsonl` files under a per-tenant `threading.Lock`), and `purge_tenant_runtime_artifacts` removes `trajectories/<tenant_id>/`, `outbox_spool/<tenant_id>/`, and `skills/<tenant_id>/` after `deprovision_tenant_graph` commits.

## Non-Functional Requirements

*   **Security & Privacy:**
    *   Outbox non-leakage boundary: no `graphlode_ops.outbox_queue` row written by `graphlode_app` or drained by `OutboxWorker` can carry `subtype_xmlid != 'mail.mt_note'`, `is_internal != true`, non-empty `recipient_partner_ids`, or non-null `email_to` (enforced by Python `PublicChatterLeakError`, PostgreSQL `trg_05_enforce_internal_note_only` [`GL009`], and C `CHECK` constraints).
    *   Least-privilege runtime execution: `graphlode_app` runs with `FORCE ROW LEVEL SECURITY` on `graphlode_ops.outbox_queue` (`DELETE` revoked), `EXECUTE` on `graphlode_ops.probe_candidate_batches(JSONB)` is revoked from `PUBLIC` and `graphlode_control`, `.graphlode/` directories enforce `0700`/`0600` permissions (`UID 10001`) and `^[a-z0-9_]{3,48}$` slug validation, and `sandbox-vlan` supports `X-Graphlode-Internal-Token` authentication on `graphlode_internal`.
    *   SBOM & CVE compliance: `4 / 24` top-level `==`-pinned runtime dependencies (`3` permissive `MIT`/`BSD-3-Clause` packages + allowlisted `LGPL-3.0-only` `psycopg[binary]==3.3.9`), zero compiler or `git` binaries in `graphlode-app:latest`, and `0` fixable `HIGH`/`CRITICAL` CVEs (`trivy --ignore-unfixed`).
*   **Performance & Latency (Reference Hardware `Node 1`: `8 vCPU / 32 GB RAM / NVMe`):**
    *   In-connection `SandboxEngine.dry_run` (`SAVEPOINT` + `SET CONSTRAINTS ALL IMMEDIATE` + `ROLLBACK TO SAVEPOINT` + `RELEASE SAVEPOINT`): `<1 ms` p95.
    *   End-to-end in-process ASGI / pre-warmed pool `POST /rpc/v1/sandbox/dry_run` (validation + `SandboxEngine` + `.jsonl` trajectory append): `<5 ms` p95.
    *   Hybrid 50-ticket behavioral-contrast probe (`BehavioralProbeRunner.run_probe`): `<50 ms` p95.
    *   `[60-Second Undo Last Rule]` execution (`RuleUndoOrchestrator.undo_rule`): `<25 ms` p95 (`<= 60s` operator workflow SLA).
*   **Rollout & Rollback:**
    *   `sql/migrations/0006_outbox_and_undo.sql` applies transactionally via `python -m graphlode.db.migrate` with SHA-256 drift detection and is verified across `pg_dump --format=custom` / `pg_restore` by `scripts/backup_restore_verify.sh --verify-roundtrip`.

## Additional Resources

*   [AGENTS.md](../../AGENTS.md) — v4.3 Engineering, Savepoint, SBOM & `mail.mt_note` Non-Leakage Laws
*   [docs/PRODUCT_INVARIANTS.md](../PRODUCT_INVARIANTS.md) — v4.3 Sprint 1 Scope, Zero-SSH Budget & YAGNI Fence
*   [docs/designs/01_substrate_and_ledger.md](./01_substrate_and_ledger.md) — Approved & Implemented Module `01` Substrate Specification
*   [docs/designs/02_savepoint_sandbox_and_undo_concepts_brief.md](./02_savepoint_sandbox_and_undo_concepts_brief.md) — Predecessor Concepts Brief
*   [founder/board.md](../../founder/board.md) — Empirical Board Gates (`<5%` False-Positive Gate #1, `<25`-Dep SBOM Gate #2, Network Profile Gate #4)
*   [founder/offer.md](../../founder/offer.md) — Zero-Writeback Safety, Plain-Text Skill Ownership & Internal-Note Non-Leakage Terms

--------------------------------------------------------------------------------

## Detailed Implementation Plan

Implementation proceeds in four sequential phases using failing-first Test-Driven Development (`pytest` + `Hypothesis`). Every path below is relative to `/home/ubuntu/graphlode` and defines the strict write allowlist (`15` `Create`, `9` `Modify`, `0` `Delete` = `24` single-file targets); no production or test files outside this list may be created or modified.

### Phase 1: Runtime Dependencies, `GL009` Error Contract, `0006` Operational Schema & Outbox Worker

#### 1. `pyproject.toml` (Modify)

*   **Type / Scope**: Python 3.12 Build Configuration & Pinned Dependency Manifest.
*   **Proposed Changes**: Add `"fastapi==0.165.2"` and `"uvicorn==0.56.0"` to `[project].dependencies` (`4 / 24` top-level runtime dependencies). Add `"httpx==0.29.0"` to `[project.optional-dependencies].dev` for FastAPI ASGI testing. Update `[tool.coverage.run]` `source = ["graphlode.db", "graphlode.sandbox"]` and add `fail_under = 90` under `[tool.coverage.report]`.

#### 2. `.env.example` (Modify)

*   **Type / Scope**: Canonical Environment Variable Template.
*   **Proposed Changes**: Add `GRAPHLODE_RUNTIME_DIR=/var/lib/graphlode`, `GRAPHLODE_OUTBOX_GRACE_SECONDS=60`, `GRAPHLODE_SANDBOX_UDS=/var/lib/graphlode/sandbox.sock` (`archive-pov`), `GRAPHLODE_SANDBOX_HOST=0.0.0.0`, `GRAPHLODE_SANDBOX_PORT=8000`, and optional `GRAPHLODE_INTERNAL_RPC_TOKEN=` (`private-vlan`).

#### 3. `tests/db/test_errors_and_migrations_unit.py` (Modify)

*   **Type / Scope**: Failing-First Unit Tests for `GL001`–`GL009` Exception Mapping.
*   **Proposed Changes**: Add `GL009` (`PublicChatterLeakError`, with `subtype_xmlid`, `is_internal`, `recipient_count`, and `has_email_to` in `detail.context`) to the parametrized `map_psycopg_error` and `.explain()` test matrix (`30` collected items in `tests/db/`) so unit tests fail before `errors.py` is updated.

#### 4. `graphlode/db/errors.py` (Modify)

*   **Type / Scope**: Typed PostgreSQL Constraint Exception Hierarchy (`GL001`–`GL009`).
*   **Proposed Changes**: Update module, `GraphlodeConstraintError`, and `map_psycopg_error` docstrings from `GL001-GL008` to `GL001-GL009`; define `PublicChatterLeakError(GraphlodeConstraintError)` (`CODE = "GL009"`, `ERROR_NAME = "PublicChatterLeakError"`, plain-English summary/remediation templates); and register `PublicChatterLeakError` in `_ERROR_BY_CODE`.

#### 5. `graphlode/db/__init__.py` (Modify)

*   **Type / Scope**: Database Package Public Exports.
*   **Proposed Changes**: Export `PublicChatterLeakError` in `__all__`.

#### 6. `graphlode/sandbox/__init__.py` (Create)

*   **Type / Scope**: Sandbox Package Public Exports.
*   **Proposed Changes**: Export Module `02` Pydantic models, `assert_internal_chatter_safe`, `OutboxTransport`, `LocalSpoolTransport`, `OutboxService`, `OutboxWorker`, `ConnectionCheckoutPool`, `SandboxEngine`, `BehavioralProbeRunner`, `SkillProjectionStore`, `RuleUndoOrchestrator`, `TrajectorySink`, `purge_tenant_runtime_artifacts`, `create_sandbox_router`, and `create_sandbox_app`.

#### 7. `graphlode/sandbox/models.py` (Create)

*   **Type / Scope**: Strict Pydantic v2 Contracts (`ConfigDict(frozen=True, extra="forbid")`).
*   **Proposed Changes**: Define complete field contracts:
    *   `LedgerEntrySpec`: `event_id: UUID`, `agreement_id: UUID`, `engineer_id: str`, `bucket: Literal["ENGINEER_CAPACITY_SOURCE", "COVERED_AYCE_DELIVERY", "PREPAID_BLOCK_BURNDOWN", "VARIATION_DRAFT_OR_APPROVED", "QBR_GOODWILL_LEDGER"]`, `realization_class: Literal["HARD_EXTERNAL_CASH", "INTERCEPTED_SALARIED_HOURS", "QBR_GOODWILL_MEMO"] | None = None`, `debit_hours: Decimal = Decimal("0.00")`, `credit_hours: Decimal = Decimal("0.00")`, `economic_value: Decimal = Decimal("0.00")`, `provenance_entity_uid: UUID | None = None`.
    *   `DomainEntitySpec`: `entity_uid: UUID | None = None`, `external_system: str | None = "graphlode_local"`, `external_entity_ref: str | None = None`, `entity_type: str`, `schema_version: str = "1.0.0"`, `canonical_payload: dict[str, Any]`, `valid_window: str = "[-infinity,infinity)"`, `age_element_id: int | None = None`.
    *   `CypherCallSpec`: `query: str`, `params: dict[str, Any] = Field(default_factory=dict)`.
    *   `OutboxNoteInput`: `event_id: UUID`, `agreement_id: UUID`, `rule_entity_uid: UUID | None = None`, `idempotency_key: str`, `target_system: Literal["odoo_ext", "archive_spool"] = "odoo_ext"`, `target_model: str`, `target_record_ref: str`, `subtype_xmlid: str = "mail.mt_note"`, `is_internal: bool = True`, `recipient_partner_ids: list[int] = Field(default_factory=list)`, `email_to: str | None = None`, `note_body_md: str`, `grace_seconds: int | None = None` (leaving `subtype_xmlid` and `is_internal` unconstrained by `Literal` so `assert_internal_chatter_safe` raises `PublicChatterLeakError` [`GL009`] rather than FastAPI HTTP `422`).
    *   `OutboxClaimedItem`: `outbox_id: UUID`, `tenant_id: str`, `event_id: UUID`, `agreement_id: UUID`, `tx_batch_id: UUID | None`, `rule_entity_uid: UUID | None`, `idempotency_key: str`, `target_system: str`, `target_model: str`, `target_record_ref: str`, `subtype_xmlid: str`, `is_internal: bool`, `recipient_partner_ids: list[int]`, `email_to: str | None`, `note_body_md: str`, `attempt_count: int`, `max_attempts: int`.
    *   `CognitiveTraceEnvelope`: `context_snapshot: dict[str, Any] | None = None`, `syntax_grounding: str | None = None`, `error_analysis: str | None = None`, `backtrack_decision: str | None = None`, `verify_verdict: Literal["SUCCESS", "CHECK_REQUIRED"] | None = None`.
    *   `DryRunRequest` / `DryRunResponse`: `DryRunRequest` (`tenant_id: str`, `episode_id: str = Field(default_factory=...)`, `attempt_index: int = 0`, `tx_batch_id: UUID = Field(default_factory=uuid4)`, `commit: bool = False`, `domain_entities: list[DomainEntitySpec] = []`, `cypher_calls: list[CypherCallSpec] = []`, `ledger_entries: list[LedgerEntrySpec] = []`, `outbox_notes: list[OutboxNoteInput] = []`, `cognitive_trace: CognitiveTraceEnvelope | None = None`) -> `DryRunResponse` (`valid: bool`, `committed: bool`, `episode_id: str`, `attempt_index: int`, `tx_batch_id: UUID`, `inserted_entity_uids: list[UUID]`, `queued_outbox_ids: list[UUID]`, `gl_code: str | None = None`, `explanation: dict[str, str] | None = None`, `detail: dict[str, Any] | None = None`, `latency_us: int`).
    *   `CandidateRuleSpec` / `ProbeCandidateBatch`: `CandidateRuleSpec` (`rule_slug: str`, `schema_version: str = "1.0.0"`, `valid_window: str = "[-infinity,infinity)"`, `priority_levels: list[Literal["P1", "P2", "P3", "P4"]] | None = None`, `escalation_tiers: list[Literal["L1", "L2", "L3"]] | None = None`, `rate_tiers: list[str] | None = None`, `required_ci_tags: list[str] | None = None`, `external_source_models: list[str] | None = None`, `target_bucket: Literal["COVERED_AYCE_DELIVERY", "PREPAID_BLOCK_BURNDOWN", "VARIATION_DRAFT_OR_APPROVED", "QBR_GOODWILL_LEDGER"]`, `target_realization_class: Literal["HARD_EXTERNAL_CASH", "INTERCEPTED_SALARIED_HOURS", "QBR_GOODWILL_MEMO"] | None = None`, `rate_multiplier: Decimal = Decimal("1.00")`, `provenance_entity_uid: UUID | None = None`, `markdown_doc: str = ""`, `rule_payload: dict[str, Any] = Field(default_factory=dict)`); `ProbeCandidateBatch` (`event_id: UUID`, `agreement_id: UUID`, `baseline_engineer_id: str`, `baseline_prepaid_net_hours: Decimal`, `legs: list[LedgerEntrySpec]`).
    *   `ProbeRequest` / `TicketContrastItem` / `BehavioralContrastReport`: `ProbeRequest` (`tenant_id: str`, `rule: CandidateRuleSpec`, `sample_size: int = Field(default=50, ge=1, le=100)`, `candidate_batches: list[ProbeCandidateBatch] | None = None`) -> `BehavioralContrastReport` (`tenant_id: str`, `rule_slug: str`, `tickets_evaluated: int`, `tickets_matched_count: int`, `tickets_flipped_count: int`, `candidate_constraint_failures_count: int`, `previously_approved_broken: int`, `delta_hard_cash: Decimal`, `delta_salaried_hours: Decimal`, `delta_goodwill_memo: Decimal`, `items: list[TicketContrastItem]`, `latency_us: int`).
    *   `RulePromoteRequest` / `RulePromoteResponse`: `RulePromoteRequest` (`tenant_id: str`, `rule: CandidateRuleSpec`, `sample_size: int = Field(default=50, ge=1, le=100)`, `force_override_reason: str | None = None`, `actor: str = "sdm"`) -> `RulePromoteResponse` (`promoted: bool`, `rule_entity_uid: UUID | None`, `parent_entity_uid: UUID | None`, `revision_sha256: str`, `skill_md_path: str | None`, `probe_report: BehavioralContrastReport`).
    *   `UndoRequest` / `UndoResponse`: `UndoRequest` (`tenant_id: str`, `rule_entity_uid: UUID | None = None`, `rule_slug: str | None = None`, `acting_engineer_id: str | None = None`, `actor: str = "sdm"`, `reason: str = "sdm_60s_undo"`) -> `UndoResponse` (`already_undone: bool`, `undone_entity_uid: UUID`, `restored_entity_uid: UUID | None`, `rule_undo_receipt_uid: UUID`, `reversed_tx_batch_ids: list[UUID]`, `reversal_tx_batch_ids: list[UUID]`, `cancelled_outbox_count: int`, `retraction_outbox_ids: list[UUID]`, `chain_valid: bool`, `latency_us: int`).
    *   `OutboxDrainRequest` / `OutboxDrainResponse` / `SandboxHealthResponse` / `TrajectoryRecord`: `OutboxDrainRequest` (`tenant_id: str`, `limit: int = Field(default=25, ge=1, le=100)`) -> `OutboxDrainResponse` (`tenant_id: str`, `claimed_count: int`, `dispatched_count: int`, `dead_lettered_count: int`, `retracted_race_count: int`); `SandboxHealthResponse` (`status: Literal["ok", "degraded"]`, `db_reachable: bool`, `tenant_id: str | None = None`, `pending_outbox_count: int = 0`, `oldest_pending_age_seconds: float | None = None`, `dead_letter_count: int = 0`, `last_outbox_error: str | None = None`, `active_rules_count: int = 0`, `chain_valid: bool | None = None`, `chain_checked_rows: int | None = None`); `TrajectoryRecord` (`schema_version: str = "1.0"`, `tenant_id: str`, `episode_id: str`, `attempt_index: int`, `tx_batch_id: UUID`, `recorded_at: datetime`, `committed: bool`, `passed: bool`, `gl_code: str | None`, `constraint_detail: dict[str, Any] | None`, `action_payload: dict[str, Any]`, `cognitive_trace: CognitiveTraceEnvelope | None = None`, `latency_us: int`).

#### 8. `tests/sandbox/__init__.py` (Create)

*   **Type / Scope**: Sandbox Test Package Marker.
*   **Proposed Changes**: Empty marker enabling `mypy --strict graphlode/ tests/`.

#### 9. `tests/sandbox/test_outbox_and_gl009.py` (Create)

*   **Type / Scope**: Failing-First `GL009` Non-Leakage, `FORCE RLS`, Three-Phase Drain & Offboarding Tests.
*   **Proposed Changes**: Author failing tests first asserting:
    1. Schema `graphlode` still contains strictly its 6 core application tables (+ `schema_migrations`), while `graphlode_ops.outbox_queue` enforces `FORCE ROW LEVEL SECURITY` and blocks cross-tenant `SELECT`/`INSERT`/`UPDATE` plus all `graphlode_app` `DELETE` calls.
    2. `assert_internal_chatter_safe` raises `PublicChatterLeakError` (`GL009`) before touching SQL whenever `subtype_xmlid != 'mail.mt_note'`, `is_internal != True`, `recipient_partner_ids` is non-empty, or `email_to` is non-null (verified with `Hypothesis` property-based tests).
    3. Direct SQL `INSERT` and `UPDATE` on `graphlode_ops.outbox_queue` violating any of those four invariants raise `SQLSTATE 'GL009'` mapped to `PublicChatterLeakError` with parsed JSON `DETAIL`.
    4. `OutboxWorker.drain_tenant_batch` claims due rows via `FOR UPDATE SKIP LOCKED`, holds zero DB transaction across `OutboxTransport.deliver()`, writes local spool receipts under `.graphlode/runtime/outbox_spool/<tenant_id>/notes.jsonl`, applies exponential backoff up to `DEAD_LETTER` on failures, and inserts an `ON CONFLICT DO NOTHING` retraction note if `CANCELLED_BY_UNDO` raced an in-flight delivery.
    5. `graphlode.deprovision_tenant_graph` deletes `graphlode_ops.outbox_queue` rows (including self-referential `supersedes_outbox_id` rows) without foreign-key errors.

#### 10. `sql/migrations/0006_outbox_and_undo.sql` (Create)

*   **Type / Scope**: Operational Schema `graphlode_ops`, `GL009` Trigger, `probe_candidate_batches` Function & Offboarding Update Migration.
*   **Proposed Changes**: Execute `SET LOCAL ROLE graphlode_owner;`; create schema `graphlode_ops` (`REVOKE ALL FROM PUBLIC; GRANT USAGE TO graphlode_owner, graphlode_control, graphlode_app`); create `graphlode_ops.outbox_queue` matching Technical Plan §2.1 (`target_system ~ '^[a-z][a-z0-9_]{1,31}$'`, composite FKs, partial indexes, C `CHECK` constraints, `ENABLE`/`FORCE ROW LEVEL SECURITY`, and `outbox_queue_owner_del` policy); attach `trg_00_tenant_context` (`GL007`) and `trg_05_enforce_internal_note_only` (`GL009`); grant `SELECT, INSERT, UPDATE` on `graphlode_ops.outbox_queue` to `graphlode_app`; create `SECURITY INVOKER` `graphlode_ops.probe_candidate_batches(p_batches JSONB) RETURNS TABLE (event_id UUID, passed BOOLEAN, gl_code TEXT, error_detail JSONB)` implementing upfront matched-ticket two-leg prepaid neutralization anchored on `(event_id, agreement_id, baseline_engineer_id)`, cumulative per-ticket `BEGIN ... EXCEPTION` evaluation with normal subtransaction release on pass, and `SET CONSTRAINTS ALL DEFERRED;` before two-leg restoration inside `EXCEPTION WHEN OTHERS` (`REVOKE ALL FROM PUBLIC, graphlode_control; GRANT EXECUTE TO graphlode_app`); update `SECURITY DEFINER` `graphlode.deprovision_tenant_graph(p_tenant_id TEXT)` (`SET search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions`) to delete `graphlode_ops.outbox_queue` rows first; and end with `RESET ROLE;`.

#### 11. `graphlode/sandbox/outbox.py` (Create)

*   **Type / Scope**: Python `GL009` Pre-Flight Validator, `OutboxTransport` Protocol, `LocalSpoolTransport` & Three-Phase `OutboxWorker`.
*   **Proposed Changes**: Implement `assert_internal_chatter_safe`, `OutboxTransport` (`Protocol`), `LocalSpoolTransport` (writing atomic JSONL spool entries under `<runtime_dir>/.graphlode/runtime/outbox_spool/<tenant_id>/notes.jsonl`), `OutboxService.enqueue_note`, and `OutboxWorker.drain_tenant_batch` so `test_outbox_and_gl009.py` passes.

### Phase 2: `ConnectionCheckoutPool`, `SAVEPOINT` Dry-Run Engine & Lossless `DFSDT` Trajectory Logger

#### 12. `tests/sandbox/test_dry_run_and_trajectories.py` (Create)

*   **Type / Scope**: Failing-First `Hypothesis` Savepoint Dry-Run, Caller-`conn` Ownership, Trajectory Ring-Buffer & `<1 ms` Benchmark Tests.
*   **Proposed Changes**: Author failing property and latency tests first asserting:
    1. `SandboxEngine.dry_run` (`commit=False`) evaluates candidate `domain_entities`, `exec_cypher`, `conservation_ledger`, and `outbox_notes` across all `GL001`–`GL009` failure modes, pairs `ROLLBACK TO SAVEPOINT` with `RELEASE SAVEPOINT` (`subtransaction depth <= 1`), preserves caller outer transactions when passed an `INTRANS` `app_conn` while rolling back outer pool-owned transactions immediately (`lock_timeout = '250ms'`, `statement_timeout = '2s'`), and leaves zero rows or `tenant_seq` gaps across `>=100` `Hypothesis` multi-branch episodes.
    2. `commit=True` persists sealed ledger rows, AGE graph edges, and `PENDING` `outbox_queue` rows atomically.
    3. `SandboxEngine.dry_run` achieves `<1 ms` p95 per candidate branch on a pinned `psycopg3` session on `Node 1`-class hardware.
    4. `TrajectorySink` writes `0600` per-tenant `<YYYY-MM-DD>.<seq>.jsonl` records preserving lossless `action_payload` and `cognitive_trace`, serializes concurrent per-tenant appends/rotations via per-tenant `threading.Lock`, rejects invalid `tenant_id` path traversal strings, prunes oldest `.jsonl` files beyond `max_rotated_files_per_tenant`, and removes target tenant `trajectories`, `outbox_spool`, and `skills` directories via `purge_tenant_runtime_artifacts` without affecting sibling tenants.

#### 13. `graphlode/sandbox/trajectory.py` (Create)

*   **Type / Scope**: Lossless Tenant-Partitioned Bounded `.jsonl` `DFSDT` Trajectory Logger & Offboarding File Erasure.
*   **Proposed Changes**: Implement `TrajectorySink` (`append(record: TrajectoryRecord)`, `read_episode(tenant_id, episode_id)`, per-tenant `threading.Lock`, `0700` dir / `0600` file permissions, `^[a-z0-9_]{3,48}$` slug guard, and `<YYYY-MM-DD>.<seq>.jsonl` byte-capped rotation pruning beyond `max_rotated_files_per_tenant = 8`) plus `purge_tenant_runtime_artifacts(runtime_dir: Path, tenant_id: str) -> None` erasing `.graphlode/runtime/trajectories/<tenant_id>`, `.graphlode/runtime/outbox_spool/<tenant_id>`, and `.graphlode/skills/<tenant_id>`.

#### 14. `graphlode/sandbox/engine.py` (Create)

*   **Type / Scope**: `ConnectionCheckoutPool` (`LifoQueue`) & Single-Connection `SAVEPOINT` Speculative Execution Engine (`SandboxEngine`).
*   **Proposed Changes**: Implement `ConnectionCheckoutPool(dsn: str, min_size: int = 2, max_size: int = 8)` and `SandboxEngine.dry_run(request: DryRunRequest, *, conn: psycopg.Connection[Any] | None = None) -> DryRunResponse` enforcing pre-flight `GL009` validation, `IDLE` vs. `INTRANS` transaction ownership, `SAVEPOINT sp_branch`, `SET CONSTRAINTS ALL IMMEDIATE; SET CONSTRAINTS ALL DEFERRED;`, deterministic rollback/release, and post-transaction `TrajectorySink.append` so `test_dry_run_and_trajectories.py` passes.

### Phase 3: Hybrid Three-Step Cumulative 50-Ticket Behavioral-Contrast Probe (`<50 ms` p95)

#### 15. `tests/sandbox/test_behavioral_probe.py` (Create)

*   **Type / Scope**: Failing-First Cumulative 50-Ticket Behavioral-Contrast, Prepaid Neutralization & `<50 ms` Latency Tests.
*   **Proposed Changes**: Author failing tests first asserting:
    1. Step A reads 50 settled historical `work_events` (`net source hours > 0`, ignoring unsettled or net-zero reversed tickets and accurately aggregating multi-leg split baselines) without blocking on a concurrent session holding `pg_advisory_xact_lock(hashtextextended(tenant_id, 0))`.
    2. Replaying 50 historical tickets on an agreement at `10.00 / 10.00` committed `PREPAID_BLOCK_BURNDOWN` hours succeeds without false `GL001` or self-double-counted `GL006` failures when hours stay within cap, catches cumulative multi-ticket `GL006` cap exhaustion when 10 AYCE tickets reclassify into `1.00` hour of remaining prepaid headroom (`9` `GL006` failures, with failed tickets restoring their neutralized baseline prepaid hours via `SET CONSTRAINTS ALL DEFERRED` inside `WHEN OTHERS`), and cleanly previews updates to an already-active `rule_slug` without `uq_domain_entities_ext_ref` `UniqueViolation` or historical `valid_window` `GL005` false failures.
    3. Non-matching historical tickets pass through at baseline (`0` flip, `0` delta), pre-synthesized `ProbeRequest.candidate_batches` bypass Step B cleanly, and `BehavioralContrastReport` leaves zero rows in `domain_entities` / `conservation_ledger` and zero files in `.graphlode/skills/`.
    4. 50-ticket probe execution completes in `<50 ms` p95 on `Node 1`-class hardware.

#### 16. `graphlode/sandbox/probe.py` (Create)

*   **Type / Scope**: Hybrid Three-Step Cumulative 50-Ticket Behavioral-Contrast Probe Runner (`BehavioralProbeRunner`).
*   **Proposed Changes**: Implement `BehavioralProbeRunner.run_probe(request: ProbeRequest, *, conn: psycopg.Connection[Any] | None = None) -> BehavioralContrastReport` executing Step A (read-only settled cohort query + chronological sort), Step B (in-memory `CandidateRuleSpec` matching with non-matching baseline passthrough and `ProbeRequest.candidate_batches` support), and Step C (rolled-back transaction superseding any prior active `rule_slug` row, staging candidate `rule_revision`, and calling `graphlode_ops.probe_candidate_batches`) so `test_behavioral_probe.py` passes.

### Phase 4: DB-Authoritative `.md` Skill Store, `[60-Second Undo Last Rule]`, FastAPI `/rpc/v1/sandbox/*` & Compose/SBOM/Backup Gates

#### 17. `tests/sandbox/test_skill_store_undo_and_api.py` (Create)

*   **Type / Scope**: Failing-First `.md` Skill Projection, Whole-Batch Undo, Concurrent Lock Race & FastAPI Endpoint Tests.
*   **Proposed Changes**: Author failing tests first proving:
    1. `SkillProjectionStore` materializes plain-text `.graphlode/skills/<tenant_id>/<rule_slug>.md` with SHA-256 verification and regenerates missing or tampered `.md` files onto an empty directory directly from active `graphlode.domain_entities` rows via `reconcile_tenant_skills`.
    2. `promote_rule` returns `promoted=False` when `previously_approved_broken > 0` without `force_override_reason` and promotes cleanly when clean or overridden (`external_system = 'graphlode_local'`, `:DomainEntity` `SUPERSEDES` edge in `ag_<tenant_id>`).
    3. `undo_rule` (`<25 ms` p95 benchmark on `Node 1`) serializes via `pg_advisory_xact_lock(hashtextextended(tenant_id, 0))`, works both inside (`PENDING` -> `CANCELLED_BY_UNDO`) and after (`DISPATCHED` -> idempotent `[SUPERSEDED BY SDM UNDO]` `mail.mt_note` retraction) the 60-second hold window, mirrors every leg of multi-split batches (clearing `provenance_entity_uid = NULL` on source/covered/prepaid legs even when original legs cited a later-expired waiver, and setting `rule_undo_receipt_uid` on variation/goodwill legs), supports `acting_engineer_id` override, restores `GL006` prepaid capacity, clones `parent_entity_uid` without mutating past `tx_superseded_at` values, is idempotent on repeated `rule_entity_uid` calls and multiple undos of the same `rule_slug` (`external_entity_ref = 'undo:<uid>'`), and preserves `graphlode.verify_chain_integrity == True`.
    4. All six FastAPI routes (`/rpc/v1/sandbox/{dry_run,probe,rules/promote,undo,outbox/drain,health}`, including zero-tenant `GET /rpc/v1/sandbox/health`, `X-Graphlode-Internal-Token` guard, HTTP `200` `GL009` on `/dry_run` vs. HTTP `400`/`404` error mappings, `--check-health` CLI helper, and `<5 ms` p95 in-process ASGI `POST /rpc/v1/sandbox/dry_run` on `Node 1`) pass end-to-end.

#### 18. `graphlode/sandbox/skill_store.py` (Create)

*   **Type / Scope**: Zero-`git` Plain-Text `.graphlode/skills/<tenant_id>/<rule_slug>.md` Projection & DB Reconciler (`SkillProjectionStore`).
*   **Proposed Changes**: Implement `compute_rule_revision_sha256`, `SkillProjectionStore.project_skill_md`, `remove_skill_md`, `read_projected_skill`, and `reconcile_tenant_skills(conn, tenant_id)` using stdlib `hashlib.sha256`, `os.fsync`, and `os.replace`.

#### 19. `graphlode/sandbox/undo.py` (Create)

*   **Type / Scope**: Unified-Lock Rule Promotion & `[60-Second Undo Last Rule]` Orchestrator (`RuleUndoOrchestrator`).
*   **Proposed Changes**: Implement `RuleUndoOrchestrator.promote_rule` and `RuleUndoOrchestrator.undo_rule` enforcing `pg_advisory_xact_lock(hashtextextended(tenant_id, 0))`, write-once `tx_superseded_at` parent cloning, `rule_undo_receipt` (`external_system = 'graphlode_local'`, `external_entity_ref = f"undo:{undone_uid}"`, `valid_window = '[-infinity,infinity)'`) + `:DomainEntity` `SUPERSEDES` graph edges, bucket-based whole-batch credit-reversal mirroring, `CANCELLED_BY_UNDO` / `ON CONFLICT DO NOTHING` retraction queueing, and post-commit `SkillProjectionStore` updates.

#### 20. `graphlode/sandbox/api.py` (Create)

*   **Type / Scope**: Composable FastAPI `APIRouter`, `LifoQueue` Lifespan Manager & Dual-Profile Uvicorn / Healthcheck CLI.
*   **Proposed Changes**: Implement `create_sandbox_router(...) -> APIRouter` and `create_sandbox_app(...) -> FastAPI` (managing `ConnectionCheckoutPool` lifecycle, startup reconciliation of existing `.graphlode/skills/<tenant_id>/` directories, optional `X-Graphlode-Internal-Token` dependency, and `(tenant_id, tail_seq, tail_hash)` 60-second health memoization), plus `python -m graphlode.sandbox.api` supporting `--uds`, `--host`/`--port`, and `--check-health` (stdlib `socket.AF_UNIX` + `http.client` / `urllib.request` probe).

#### 21. `docker/app/Dockerfile` (Modify)

*   **Type / Scope**: Non-Root `/var/lib/graphlode` Volume Directory Ownership & Build-Time Zero-`git` Binary Gate.
*   **Proposed Changes**: Pre-create `/var/lib/graphlode` with `mkdir -p -m 0700 /var/lib/graphlode && chown graphlode:graphlode /var/lib/graphlode` prior to `USER graphlode` (so Docker named volumes `graphlode_runtime_archive` and `graphlode_runtime_vlan` inherit `10001:10001` `0700` permissions on initialization), and extend the build-time binary loop to `for bin in gcc g++ clang make bison flex git`.

#### 22. `docker-compose.yml` (Modify)

*   **Type / Scope**: Dual-Profile Compose Runtime Services (`sandbox-archive` & `sandbox-vlan`) & Named Volumes.
*   **Proposed Changes**: Declare `graphlode_runtime_archive:` and `graphlode_runtime_vlan:` under top-level `volumes:`. Add `sandbox-archive` (`profiles: ["archive-pov"]`, `network_mode: "none"`, `depends_on` `db-archive` `service_healthy` + `migrator-archive` `service_completed_successfully`, `environment` setting Unix-socket `GRAPHLODE_APP_DSN`, `GRAPHLODE_CONTROL_DSN`, `GRAPHLODE_RUNTIME_DIR=/var/lib/graphlode`, and `GRAPHLODE_OUTBOX_GRACE_SECONDS=60`, volumes `graphlode_pgsock:/var/run/postgresql` and `graphlode_runtime_archive:/var/lib/graphlode`, `command: ["python", "-m", "graphlode.sandbox.api", "--uds", "/var/lib/graphlode/sandbox.sock"]`, and `healthcheck` running `python -m graphlode.sandbox.api --check-health --uds /var/lib/graphlode/sandbox.sock`) and `sandbox-vlan` (`profiles: ["private-vlan"]`, `networks: [graphlode_internal]`, zero host port bindings, TLSv1.3 `GRAPHLODE_APP_DSN` / `GRAPHLODE_CONTROL_DSN`, volume `graphlode_runtime_vlan:/var/lib/graphlode`, `command: ["python", "-m", "graphlode.sandbox.api", "--host", "0.0.0.0", "--port", "8000"]`, and `healthcheck` running `python -m graphlode.sandbox.api --check-health --url http://127.0.0.1:8000/rpc/v1/sandbox/health`).

#### 23. `scripts/verify_sbom.sh` (Modify)

*   **Type / Scope**: CI `==`-Pin, SBOM License, Zero-Compiler/Zero-`git`, `trivy` CVE & Dual-Profile Sandbox Service Gate.
*   **Proposed Changes**: Extend `tomllib` Step `[1/5]` to verify every runtime dependency in `pyproject.toml` uses exact `==` version pinning (`<25` ceiling; `4 / 24` in Module `02`); extend Step `[2/5]` on `graphlode-app:latest` to verify `! command -v git` alongside compilers; retain Step `[3/5]` `syft` SPDX license checks (`psycopg*` `LGPL-3.0-only` allowlist, zero `AGPL`/`SSPL`/fair-code/`odoo*`/non-allowlisted `GPL`) and Step `[4/5]` `trivy --ignore-unfixed` `HIGH,CRITICAL` gate; and extend Step `[5/5]` to boot `sandbox-archive` (`HostConfig.NetworkMode == "none"` + healthy `--check-health --uds` exit `0`) and `sandbox-vlan` (`Internal == true`, `0` host port bindings on both `db-vlan` and `sandbox-vlan`, + healthy `--check-health --url` exit `0`).

#### 24. `scripts/backup_restore_verify.sh` (Modify)

*   **Type / Scope**: Air-Gapped `pg_dump` / `pg_restore` Round-Trip Verifier Including `graphlode_ops` & Post-Restore ACLs.
*   **Proposed Changes**: Compute expected migration count dynamically via `len(discover_migrations())` (`>= 6`), seed `graphlode_ops.outbox_queue` (`PENDING` and `DISPATCHED`) and `rule_revision` `domain_entities` rows prior to `pg_dump --format=custom`, pass `ctrl_pw` into Step `[5/5]`, and verify post-restore `outbox_queue` rows, RLS isolation, `GL009` trigger rejection, `DELETE` denial for `graphlode_app`, `probe_candidate_batches` `EXECUTE` acceptance for `graphlode_app` and denial for `graphlode_control`, `.md` skill projection recovery via `reconcile_tenant_skills` onto a fresh temp directory, and clean `deprovision_tenant_graph` purge.

### Verification Plan

*   **Container, `4 / 24` Pinned SBOM, Zero-`git`/Toolchain, CVE & Dual-Profile Sandbox Gate**:
    `docker compose --profile archive-pov build && docker compose --profile private-vlan build && ./scripts/verify_sbom.sh` — verifies `4 / 24` `==`-pinned top-level runtime dependencies (`tomllib`), zero `AGPL`/`SSPL`/fair-code/`odoo*` or non-allowlisted `GPL`/`LGPL` packages (`syft`), zero compiler or `git` binaries in `graphlode-app:latest`, `0` fixable `HIGH`/`CRITICAL` CVEs (`trivy --ignore-unfixed`), `NetworkMode == "none"` + UDS health readiness on `db-archive` and `sandbox-archive`, and `Internal == true` + `0` host port bindings + HTTP health readiness on `db-vlan` and `sandbox-vlan`.
*   **Unit, Integration, `Hypothesis` Property, `Node 1` Latency & `>=90%` Branch Coverage Gate**:
    `pytest -v --cov=graphlode.db --cov=graphlode.sandbox --cov-branch --cov-fail-under=90 tests/` — 100% pass across all 29 baseline Module `01` test cases plus the `GL009` parameterization (`30` `tests/db/` items) and all Module `02` suites (`tests/sandbox/`), including `Hypothesis` (`max_examples >= 100`) dry-run and `GL009` property tests, `<1 ms` p95 pinned-connection `SandboxEngine.dry_run`, `<5 ms` p95 in-process ASGI `POST /rpc/v1/sandbox/dry_run`, `<50 ms` p95 cumulative 50-ticket behavioral-contrast probe, `<25 ms` p95 whole-batch `[60-Second Undo Last Rule]` with `verify_chain_integrity == True`, and `>=90%` combined branch coverage across `graphlode.db` and `graphlode.sandbox`.
*   **Backup & `Apache AGE` + `graphlode_ops` + `.md` Skill Restore Round-Trip Gate**:
    `./scripts/backup_restore_verify.sh --verify-roundtrip` — confirms `pg_dump --format=custom` and `pg_restore` preserve all 6 `graphlode` tables, `graphlode_ops.outbox_queue` rows/RLS/`GL009` triggers, `probe_candidate_batches` least-privilege ACLs, blank-volume `.graphlode/skills/` `.md` reconstruction from `domain_entities`, `extensions.vector(1024)` HNSW recall, `ag_<tenant_id>` OpenCypher traversal, `verify_chain_integrity`, and `deprovision_tenant_graph` cleanup.
*   **Static Analysis & Strict Typing**:
    `ruff check graphlode/ tests/` and `mypy --strict graphlode/ tests/` — zero lint warnings or typing errors.

--------------------------------------------------------------------------------

<!-- Provenance: Drafted, Goldfish-reviewed (Stages 5-9), and resolved via EGM. -->

*Drafted and reviewed with EGM*
