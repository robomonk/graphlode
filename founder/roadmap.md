# Graphlode Product, Sovereignty & Commercial Roadmap (`v5.0` — Company Brain Pivot)

* **Date:** December 17, 2026
* **Legal Entity:** Huginn Pty Ltd (Australia) trading as **Graphlode**
* **Current Shipped Codebase:** `v0.2.1` sovereign PostgreSQL 17 + Apache AGE + `pgvector` kernel (`7 / 24` hash-pinned runtime SBOM, `140 / 140` tests at `90.19%` branch coverage) + isolated `graphlode-spike-v2` empirically proving the PostgreSQL `SAVEPOINT` Business Compiler across `3,650` `tau-bench` Retail & unseen Airline episodes.
* **Strategic North Star:** Build the **Sovereign Executable Company Brain Platform** for regulated mid-market enterprises—compiling scattered operational know-how into deterministic `SAVEPOINT` business rules, executable skills, and certified zero-regression private open-weight models.

---

## 1. Non-Negotiable Architectural Guardrails

1. **Lean Core vs. Opt-In Sidecar Boundary:** The shipped Core container stays strictly `<25` hash-pinned permissive runtime packages (`Apache-2.0`, `PostgreSQL`, `BSD`, `MIT`, `PSF-2.0`, `ISC`, plus narrow `psycopg*` `LGPL-3.0-only` driver carve-out), `FORCE ROW LEVEL SECURITY`, dual network profiles (`archive-pov` literal `network_mode: "none"` vs. `private-vlan` zero-internet internal bridge + TLS override), zero compilers/`git`, and zero frontier-lab lock-in. Connectors (Singer/MCP/CDC) and optional GPU training/certification runners execute strictly in separate opt-in containers.
2. **Two-Tier Hybrid Graph Discipline:**
   - *Tier 1 (Deterministic Backbone — `PostgreSQL 17` + `Apache AGE` + Closed-AST `SAVEPOINT` Predicates):* Owns hard entities, ERP handoffs, approvals, conservation limits, `<5 ms` dry-run checks, regression probes, and deterministic audit diffs.
   - *Tier 2 (`pgvector` Evidence Store anchored to Tier 1):* Owns unstructured email/Slack/ticket/contract excerpts with exact provenance for candidate rule discovery and runtime context—never used as ungrounded hard triggers or RL reward targets.
3. **Decoupled Employee UX & Audit Trail (*Bhambri et al., ACL 2026*):** Private model `<think>` stays internal to the inference runtime (`strip_thinking_for_user()`). Employee recommendations, drafts, and compliance audit trails render `100%` deterministically from PostgreSQL `SAVEPOINT` diffs and Tier-1 graph provenance.
4. **Option 1 Scoped Operational Ingestion Now, Option 2 ACL-Ready:** Allowlist operational mailboxes, channels, ERP/finance tables, and policy folders in v1; stamp `access_scope` on every row, skill, and trace so department/per-user ACLs (Option 2) activate cleanly in Enterprise tiers.
5. **Zero Unverified Model Promotion:** No fine-tuned adapter or new open-weight base model (`Qwen4`, `Llama 5`, etc.) ever promotes to production without passing the customer's automated historical trace + `SAVEPOINT` replay certification gate with zero regressions.

---

## 2. Sequenced Execution Roadmap (Dec 2026 – Dec 2027)

### Phase 1B — Front-Door Ingestion & Rule Discovery Proof *(COMPLETED Step 1 on `CRMArena-Pro`, Dec 17–18, 2026 — CPU-Only on `lode-dev`)*
- **Objective:** Prove the missing half of the Company Brain—reliably extracting real unwritten operational rules and policy-vs-practice contradictions from messy multi-source records (ERP handoffs + emails/tickets/contracts) into the Two-Tier Hybrid Graph + Executable Skills + `SAVEPOINT` predicates.
- **Completed Deliverables:**
  1. Benchmarked zero-peeking CPU ingestion, mining, and Customer Validation Workbench on Salesforce Research's `34 MB` `CRMArena-Pro` B2B database (`5,287` nodes, `12,252` edges, `14,754` docs → `100%` blind `quote_approval`, `97.5%` privacy blocking, `94%` case routing, `90%` lead routing, `100%` recall on all `80/80` invalid configs, `1.72 ms` PG17 `SAVEPOINT` p50, auto-detected prose typo & historical drift).
  2. Authored formal `docs/designs/11_v2_0_company_brain_platform.md` (EGM Module 11) + `AGENTS.md` `v5.0` amendments, graduating directly off `graphlode-spike-v2` into `/home/ubuntu/graphlode` (wiring Odoo 19 directly as Connector #1 rather than duplicating Odoo work in the throwaway spike).

### Phase 2 — Clean-Slate Graphlode v2 Core Platform *(Weeks 3–6: Jan 2027, Pre-YC)*
- **Objective:** Freeze `v0.2.1` cleanly on `main` and ship generalized **Graphlode v2.0** (`workspaces`, `access_scopes`, `entities`, `entity_links`, `process_records`, `handoff_events`, `skills`, `policy_predicates`, `resource_ledger`), cherry-picking `v0.2.1`'s proven security, RBAC, DB-backed revocation, `SAVEPOINT` compiler, outbox, and PII scrubber primitives.
- **Deliverables:**
  1. Generalized Two-Tier Hybrid Graph + Closed-AST `SAVEPOINT` Business Compiler + MCP/API Policy Firewall (`dry_run(commit=False)` + idempotent write-back with 60-second undo).
  2. Operations Control Room UI (Workflow Handoff Discovery Map, Rule Sign-Off + 50-case `<50 ms` historical conflict probe, Daily Approval Queue, Decoupled Audit Diff Viewer).
  3. Reference opt-in sidecar connectors (REST/CSV/Odoo/NetSuite/Zendesk/M365 shared-mailbox allowlist) + reproducible public `tau-bench` + Phase 1B benchmark demo for **YC Spring 2027**.

### Phase 3 — First Paid 14-Day Sovereign Process Diagnostics & CISO Assurance Gate *(Months 2–4: Feb – Apr 2027)*
- **Objective:** Validate real enterprise willingness to pay with `3–5` cold paid **14-Day Sovereign Process Diagnostics (`A$7,500`, credited to Month 1)** across ANZ/GCC/UK regulated mid-market ops teams (targeting `1` painful workflow per company: pricing exceptions, refunds/credits, invoice disputes, or claims approvals).
- **Compliance Gate:** Commission independent CREST penetration test (`A$18,500`) + SOC 2 Type I readiness platform & auditor kickoff (`A$16,000`) once real diagnostic demand validates the wedge, paired with `<25`-dep signed SBOM and CUEC shared-responsibility pack.

### Phase 4 — Core Platform Scale + Quarterly Model Evolution Managed Service *(Months 5–12: May – Dec 2027)*
- **Fast Loop Expansion:** Convert diagnostic clients to **`A$5,000/mo`** BYO-VPC Core Platform subscriptions (plus optional `+A$1,500/mo` OVHcloud Sydney/EU warm-GPU enclave), expanding inside approved enclaves from Workflow #1 → Workflows #2–#5.
- **Slow Loop Upsell Activation (`A$7,500/quarter`):** Once early cohorts accumulate `1,000+` real verified production traces, activate the **Quarterly Model Evolution & Certified Upgrade** managed service (`~90%` automated replay harness certifying `Qwen3 → Qwen4 / Llama 5` upgrades and controlled multi-wave online RL/distillation behind strict zero-regression diff scorecards).
- **Enterprise Closure (H2 2027):** Complete SOC 2 Type I/II + ISO 27001 mapping, customer IdP OIDC/SSO, and activate Option 2 per-department/per-user ACLs (`access_scope`) for `500–1,000+` employee regulated accounts.
