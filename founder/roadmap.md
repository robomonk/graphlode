# Graphlode Product, Sovereignty & Commercial Roadmap (`v5.0` — Company Brain Pivot)

* **Date:** December 18, 2026
* **Legal Entity:** Huginn Pty Ltd (Australia) trading as **Graphlode**
* **Current Shipped Codebase:** **`v2.0.0`** (`tag: v2.0.0` on `github.com/robomonk/graphlode`) — Sovereign Executable Company Brain Platform (`graphlode_brain` 7 `FORCE RLS` + `access_scope` tables, Front-Door Process & Policy Miner, Screen D Customer Validation Workbench, zero-I/O Odoo projector, fail-closed `strip_thinking_for_user()`, offline `scripts/evals/certify.py`, preserving `v0.2.1` intact; `7 / 24` hash-pinned runtime SBOM, `159` default / `160` full tests at `90.52%` combined branch coverage, `0` fixable HIGH/CRITICAL CVEs, DR round-trip verified).
* **Strategic North Star:** Build the **Sovereign Executable Company Brain Platform** for regulated mid-market enterprises—compiling scattered operational know-how into deterministic `SAVEPOINT` business rules, executable skills, and certified zero-regression private open-weight models.

---

## 1. Non-Negotiable Architectural Guardrails

1. **Lean Core vs. Opt-In Sidecar Boundary (`ESC-11`):** The shipped Core container stays strictly `<25` (`7 / 24`) hash-pinned permissive runtime packages (`Apache-2.0`, `PostgreSQL`, `BSD`, `MIT`, `PSF-2.0`, `ISC`, plus narrow `psycopg*` `LGPL-3.0-only` driver carve-out), `FORCE ROW LEVEL SECURITY`, dual network profiles (`archive-pov` literal `network_mode: "none"` vs. `private-vlan` zero-internet internal bridge + TLS override), dedicated `GRAPHLODE_INGEST_SIDECAR_TOKEN`, zero compilers/`git`, and zero frontier-lab lock-in. Connectors (Singer/MCP/CDC) and offline GPU certification (`scripts/evals/certify.py`) execute strictly outside Core.
2. **Two-Tier Hybrid Graph Discipline (`ESC-08`):**
   - *Tier 1 (Deterministic Backbone — Pure-Relational `PostgreSQL 17` + Closed-AST `SAVEPOINT` Predicates):* Owns `nodes`, `edges`, `process_maps`, `mined_rules`, `<5 ms` dry-run checks, regression backtests, and server-sealed SHA-256 `audit_trail` diffs (zero Apache AGE mirroring on `graphlode_brain`).
   - *Tier 2 (Bounded GIN `tsvector` Evidence Store anchored to Tier 1):* Owns unstructured email/ticket/task/contract/policy excerpts with exact provenance and fail-closed `is_internal_only DEFAULT TRUE` (deferring optional `pgvector` HNSW to additive `0016` when GPU tenants require vector recall).
3. **Mandatory Human Validation Gate & Decoupled Audit Trail (`ESC-09`, *Bhambri et al., ACL 2026*):** Auto-mined rules and process maps stay `DRAFT` until `SDM_ADMIN` sign-off on Screen D; private model `<think>` is stripped fail-closed via `strip_thinking_for_user()`, while employee recommendations and audit trails render `100%` deterministically from PostgreSQL `SAVEPOINT` diffs and Tier-1 provenance.
4. **Option 1 Scoped Operational Ingestion Now, Option 2 ACL-Ready:** Allowlist operational sources in v1; stamp `access_scope` on every `graphlode_brain` row and enforce via `graphlode.access_scopes` GUC in `FORCE RLS` so department/per-user ACLs (Option 2) activate cleanly in Enterprise tiers.
5. **Zero Unverified Model Promotion (`ESC-10`):** No fine-tuned adapter or new open-weight base model (`Qwen4`, `Llama 5`, etc.) ever promotes to production without passing offline `scripts/evals/certify.py` (`escaped_illegal_writes == 0`, `think_leaks == 0`, exact non-inferiority, SHA-256 manifest).

---

## 2. Sequenced Execution Roadmap (Dec 2026 – Dec 2027)

### Phase 1B — Front-Door Ingestion & Rule Discovery Proof *(COMPLETED, Dec 17–18, 2026 — CPU-Only on `lode-dev`)*
- **Objective:** Prove the missing half of the Company Brain—reliably extracting real unwritten operational rules and policy-vs-practice contradictions from messy multi-source records into the Two-Tier Hybrid Graph + Executable Skills + `SAVEPOINT` predicates.
- **Completed Deliverables:**
  1. Validated zero-peeking CPU ingestion, mining, and Customer Validation Workbench on Salesforce Research's `34 MB` `CRMArena-Pro` B2B database (`5,287` nodes, `12,252` edges, `4,977`–`14,754` docs) and verified end-to-end against shipped `v2.0.0` (`24` closed-AST rules + `3` process maps + `500`-quote backtest at `3.20 ms` p50; auto-caught `PROSE_VS_DATA_CONFLICT`, `HIGH_HISTORICAL_DRIFT`, and `2` `Lead` `FIELD_CONTRADICTION`s; blind `660`-task eval: `100%` confidential knowledge blocking, `98.0%` quote approval, `97.5%` privacy isolation, `94%` case routing, `90%` lead routing, `81%/94%` stage rectification, `100%` recall on `80/80` config violations).
  2. Ratified `docs/designs/11_v2_0_company_brain_platform.md` (EGM Module 11) + `AGENTS.md` `v5.0` (`ESC-08`–`ESC-11`).

### Phase 2 — Graphlode `v2.0.0` Sovereign Company Brain Core *(COMPLETED & TAGGED `v2.0.0`, Dec 18, 2026)*
- **Objective:** Preserve frozen `v0.2.1` cleanly on `main` and ship additive **Graphlode `v2.0.0`** inside `/home/ubuntu/graphlode` with 3-agent EGM Goldfish auditing across Waves 1–3.
- **Shipped Deliverables (`tag: v2.0.0`, `7 / 24` SBOM, `159` default / `160` full tests @ `90.52%` branch cov, `0` fixable HIGH/CRIT CVEs, DR verified):**
  1. Pure-relational PG17 `graphlode_brain` schema (`0015`, `7` `FORCE RLS` + `access_scope` tables) + closed-AST `SAVEPOINT` verifier (`70_company_brain_savepoint.sql`) with SQL-verified internal waivers and append-only SHA-256 `audit_trail` (`ERRCODE 55000`).
  2. Front-Door Process & Policy Miner (`graphlode/brain/miner.py`) with `PROSE_VS_DATA_CONFLICT`, hybrid `HIGH_HISTORICAL_DRIFT`, and `FIELD_CONTRADICTION` detectors + Pre-Flight Policy Firewall API (`/rpc/v1/brain/*`, isolated `GRAPHLODE_INGEST_SIDECAR_TOKEN`) + zero-I/O `odoo_projector.py`.
  3. **Screen D Customer Validation Workbench** (`/workbench/tenants/{tid}/brain`) with `SDM_ADMIN`/`AUDITOR` RBAC, conflict resolution, fail-closed Public vs. Internal-Only doc toggles, and DB-backed `company_brain_skill.md` export.
  4. Fail-closed `strip_thinking_for_user()` in `vllm_client.py` (default `Qwen/Qwen3-8B`) + offline Quarterly Model Certification Harness (`scripts/evals/certify.py`).

### Phase 3 — Founding Design Partners, First Paid 14-Day Diagnostics & `v2.1` Connectors *(Jan – Apr 2027)*
- **Objective:** Validate real regulated enterprise demand on **one** narrowed high-pain workflow before spending certification capital (`< A$500` pre-spend discovery sprint -> `1–2` Founding Design Partners -> `3–5` paid **14-Day Sovereign Process Diagnostics at `A$7,500`**, 100% credited to Month 1, delivered zero-network via `archive-pov`).
- **Engineering (`v2.1`, driven by Diagnostic #1's stack):** Ship first production opt-in sidecar connectors (NetSuite / Salesforce / Zendesk / M365 shared-mailbox allowlist posting `CanonicalBrainIngestionBundle` via `GRAPHLODE_INGEST_SIDECAR_TOKEN`) and generalized multi-system write-back + 60-second undo.
- **Compliance Gate:** Commission independent CREST penetration test (`A$18,500`) + SOC 2 Type I readiness platform & auditor kickoff (`A$16,000`) once real Founding Partner / diagnostic commitments clear, paired with `7 / 24` signed SBOM and CUEC pack.

### Phase 4 — Core Platform Scale + Quarterly Model Evolution Managed Service *(May – Dec 2027)*
- **Fast Loop Expansion:** Convert diagnostic clients to **`A$5,000/mo`** BYO-VPC Core Platform subscriptions (plus optional `+A$1,500/mo` OVHcloud Sydney/EU warm-GPU enclave), expanding inside approved enclaves from Workflow #1 → Workflows #2–#5 and layering additive `0016` Tier-2 `pgvector` HNSW where GPU semantic recall is needed.
- **Slow Loop Upsell Activation (`A$7,500/quarter`):** Once early cohorts accumulate `1,000+` real verified `TrajectorySink` traces, activate the **Quarterly Model Evolution & Certified Upgrade** managed service powered by `scripts/evals/certify.py` (`Qwen3 → Qwen4 / Llama 5` upgrades and controlled multi-wave fine-tuning behind strict zero-regression diff scorecards).
- **Enterprise Closure (H2 2027):** Complete SOC 2 Type I/II + ISO 27001 mapping, customer IdP OIDC/SSO, and activate Option 2 per-department/per-user ACLs (`access_scope`) for `500–1,000+` employee regulated accounts.
