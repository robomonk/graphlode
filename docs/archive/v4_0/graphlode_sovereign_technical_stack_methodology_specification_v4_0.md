# Graphlode: Sovereign Multi-Client Practice Brain, Hexagonal World-Model Stack & Meta-Cognitive Distillation Specification

**Version:** 4.0 (PSA/ERP-Agnostic Hexagonal Architecture — Hybrid Headless Odoo 19 Ontology + Native PostgreSQL 17 C-Constraint Ledger + OVHcloud `vRack` Topology)  
**Date:** December 8, 2026  
**Entity:** Huginn Pty Ltd (trading as Graphlode)  
**Classification:** Canonical Engineering & Algorithmic Specification

---

## 1. Architectural Philosophy: Resolving the Four Practice-Brain Bottlenecks

Autonomous AI execution inside regulated B2B2B service practices—starting with **IT Managed Service Providers (MSPs) and Managed Security Service Providers (MSSPs)** across **Australia/New Zealand (ANZ)** and the **Middle East (UAE / KSA — GCC)**, and extending into Accounting, Legal, and Insurance practices—must overcome four structural bottlenecks simultaneously:

1. **The Conserved Capacity & 80/20 Tribal Amnesia Bottleneck:** Under flat-fee All-You-Can-Eat (AYCE) contracts (`70%–85%` of MSP recurring revenue), **Live SLA Headroom** and **Contract Effective Hourly Rate (`EHR = Recurring Revenue / Engineer Hours Burned`)** share one conserved resource: **Finite Senior L2/L3 Engineering Hours**. While 80% of tickets follow standard rules, 20% depend on unwritten per-client quirks—L3 root-cause fixes, bilateral Master Services Agreement (MSA) exclusions, temporary SOW migration waivers, and informal Account Manager promises buried in CRM/ticket chatter.
2. **The Stateless Orchestrator Trap (`n8n`, Rewst, Pia):** Workflow DAG builders and MSP RPA bots only model **stateless verbs** (moving webhook JSON between APIs). They lack a persistent **multi-client enterprise world model ("nouns", clearance gates, shift headroom, prepaid block burndowns, double-entry `EHR`/goodwill conservation)**, cannot execute atomic `<BACKTRACK>` dry-runs across external REST endpoints, explode into undiffable conditional node spaghetti under temporary waivers, and fracture QLoRA model distillation across $O(N \times M)$ incompatible vendor API payloads.
3. **The Pure-ORM vs. Raw-SQL Trade-Off:** Relying *exclusively* on a heavyweight Python ERP ORM over HTTP per-request transactions introduces multi-second regression-probe latency and split-connection `SAVEPOINT` hazards; conversely, relying *exclusively* on 5 fixed raw SQL tables discards 20 years of extensible enterprise domain nouns (`ir.model` contracts, partners, multi-currency tax localization, timesheets) needed to model diverse companies and Act-II practices.
4. **The Custodial Sovereignty & Messy-Contract Churn Trap:** Streaming 30–300+ client tenants' logs and contracts into public multi-tenant AI clouds violates **APRA CPS 230 / proposed `CRS 230.0`** (ANZ) and **`UAE NESA` / `ADHICS` / `KSA NCA ECC` & `PDPL`** (GCC). Yet running an air-gapped local 8B–14B model that blindly enforces binary SQL triggers on ambiguous PDF parses—or forces dispatchers into a second daily web console—triggers false-positive client holds and operator rejection.

**Graphlode v4.0** resolves all four bottlenecks via:
* A **Hexagonal Ports-and-Adapters Wall** strictly isolating untrusted customer edge systems (including **External Customer Odoo**, **HaloPSA**, and **ConnectWise**) from Graphlode's internal sovereign engine.
* A **Hybrid Single-`PostgreSQL 17` World Model** combining **Headless Odoo 19 Community (`graphlode.physics`)** for rich extensible domain nouns with **6 native C-constraint hot-path tables (`graphlode.ledger` + `domain_entities`)** and **tenant-partitioned `Apache AGE v1.7` bi-temporal graphs**—delivering `<1ms` single-connection `SAVEPOINT` branches and `<50ms` 50-ticket `Harness²` regression probes.
* **Native Embedded PSA/External-Odoo Ticket Tabs** + **Mandatory Onboarding Contract Ruleset Sign-Off** + **Churn-Safe P3 SDM Draft Defaults**.
* **OVHcloud Dual-Node Private `vRack` Topology** + **Search-Augmented Meta-Cognitive Trace Distillation (`DFSDT`)**.

---

## 2. The "Two-Odoos" Hexagonal Isolation Architecture

Because many mid-market MSPs (particularly across GCC, APAC, and Europe—including Graphlode's initial Australian and Middle East board-level design partners) run **Odoo** as their frontline operational ERP/PSA, while others run **HaloPSA** or **ConnectWise**, Graphlode enforces an ironclad boundary between **the Customer's External Edge System** and **Graphlode's Internal `graphlode.physics` Engine**:

```text
┌─────────────────────────────────────────────────────────┐
│ UNTRUSTED CUSTOMER EDGE (Frontline Human Systems)       │
│ • External Customer Odoo (v15–v20, Comm/Ent, Odoo.sh,   │
│   custom x_studio_* fields, live technician UI)         │
│ • HaloPSA (React SPA, REST API, Webhooks, Native MCP)   │
│ • ConnectWise / Autotask / ServiceNow (Phase 2)         │
│ • Offline Scrubbed PoV Bundle (graphlode_scrub.py)      │
└───────────────────────────┬─────────────────────────────┘
                            │ Scoped Read-Only Tokens / Webhooks In
                            │ Idempotent Transactional Outbox + Embedded Iframe Out
                            ▼
┌─────────────────────────────────────────────────────────┐
│ LAYER-8 HEXAGONAL EDGE ADAPTER BUS (Pydantic Contracts) │
│ • adapter_odoo_external  • adapter_halopsa              │
│ • adapter_canonical_csv  • adapter_psa_rest             │
│ Normalizes tickets, timesheets, contracts, SLA clocks,  │
│ & fenced CRM/chatter notes -> Canonical Practice Events │
└───────────────────────────┬─────────────────────────────┘
                            │ Strict Internal Process & Schema Boundary
                            ▼
┌─────────────────────────────────────────────────────────┐
│ GRAPHLODE SOVEREIGN BRAIN (Single PostgreSQL 17 Engine) │
│ • Schema `public`: Headless Odoo 19 (`graphlode.physics`│
│   — UI-stripped canonical enterprise ontology, LGPLv3)  │
│ • Schema `graphlode`: 6 C-Constraint Hot-Path Tables    │
│   (`graphlode.ledger` + `domain_entities`, Apache 2.0)  │
│ • Schema `ag_catalog`: Tenant-Partitioned Apache AGE    │
│   v1.7 Bi-Temporal Graphs + `pgvector` embeddings       │
└─────────────────────────────────────────────────────────┘
```

### 2.1 Four Non-Negotiable Isolation Invariants
1. **Zero Shared Database or Customer-Side Addon Pollution:** Graphlode never connects directly to a customer's external PostgreSQL database and never installs `graphlode.physics` modules inside a customer's production Odoo instance. Even if a customer runs Odoo 19 externally, it is treated identically to HaloPSA—an external REST/RPC peer mapped through `external_system` + `external_id` namespaces.
2. **Authoritative External SLA & Tax Ownership:** Frontline systems retain 100% authority over live sub-minute SLA countdown timers and statutory customer tax invoices (e.g., Xero, ZATCA e-invoicing, or External Odoo Accounting). Graphlode ingests authoritative `sla_target_at` timestamps and pushes *draft* verified billable/variation lines back via the Transactional Outbox—eliminating split-brain SLA clocks and `$0.01` tax-rounding collisions.
3. **Fenced Operational Chatter Ingestion (Solving "Unwritten MSA Blindness" Safely):** Rather than scraping executive M365/Gmail inboxes or corporate Slack channels, `adapter_odoo_external` ingests `mail.message` (`message_type IN ('comment', 'email')`, excluding internal HR/payroll models) attached strictly to `res.partner`, `sale.order` / `contract.contract`, `helpdesk.ticket`, and `project.task` (and `adapter_halopsa` ingests Client CRM, Agreement, and Ticket notes). This captures informal Account Manager waivers and onboarding leniency inside fenced operational boundaries.
4. **Clean `LGPLv3` + `Apache 2.0` Licensing Segregation:** Headless Odoo 19 Community (`LGPLv3`) runs as an isolated backend service accessed over `/json/2` RPC and shared PostgreSQL foreign keys, while `graphlode.ledger`, `graphlode.sandbox`, `EGM` critics, the `Harness²` compiler bridge, and `DFSDT` distillation pipelines remain cleanly isolated proprietary / `Apache 2.0` packages—preserving 100% IP protection and `$0` ERP seat licensing inside air-gapped customer VPCs.

---

## 3. Layer-by-Layer Sovereign Stack Specification

### 3.1 Layer 1: Hybrid Single-`PostgreSQL 17` World Model (`graphlode.physics` + `graphlode.ledger` + `Apache AGE`)

#### A. `graphlode.physics` — Stripped Headless Odoo 19 Community Ontology (`public` schema)
* **Installed Kernel Only:** `base`, `contacts`, `mail` (`mail.thread`, `mail.tracking.value`), `analytic`, `account` (`l10n_au`, `l10n_ae`, `l10n_sa`, `l10n_uk`), `project`, `hr_timesheet`, and audited `LGPL-3` OCA headless modules (`contract`, `helpdesk_mgmt`, `account_reconcile_oca`).
* **Hardened Headless Surface:** `website`, `portal`, `point_of_sale`, `crm`, and Odoo's cloud AI/voice modules are never installed. Reverse proxy blocks `/web/*` human login routes, exposing strictly `/json/2/<model>/<method>` and internal `/doc` schema introspection to rotated service-bot Bearer keys.
* **Schema Exporter for `<SYNTAX>` Grounding:** A build-time introspection script dumps active `ir.model` and `ir.model.fields` metadata into compact JSON-Schema files inside `.graphlode/skills/schemas/`, giving local LLMs Frappe-style metadata clarity over Odoo's PostgreSQL ORM.

#### B. `graphlode.ledger` — 6 Native C-Constraint Hot-Path & Dynamic Ontology Tables (`graphlode` schema)
Accessed directly via an async/sync `psycopg3` pool for sub-millisecond `SAVEPOINT` verification and `30–50ms` 50-ticket `Harness²` probes, with `ALTER TABLE ... FORCE ROW LEVEL SECURITY` enforcing `current_setting('graphlode.tenant_id')` across every table:

```sql
-- 1. TENANTS: Multi-region ANZ / GCC isolation, calendars, & clearance policies
CREATE TABLE graphlode.tenants (
    tenant_id           TEXT PRIMARY KEY,              -- e.g., 'tenant_au_001', 'tenant_me_014'
    odoo_partner_id     INTEGER NOT NULL,              -- FK -> public.res_partner(id)
    external_system     TEXT NOT NULL,                 -- 'odoo_ext' | 'halopsa' | 'connectwise' | 'csv'
    external_tenant_ref TEXT NOT NULL,
    currency_code       CHAR(3) NOT NULL,              -- 'AUD' | 'AED' | 'SAR' | 'USD' | 'GBP'
    work_calendar_code  TEXT NOT NULL,                 -- 'ANZ_MON_FRI' | 'UAE_MON_FRI_FRI_PRAYER' | 'KSA_SUN_THU'
    regulatory_profile  TEXT[] NOT NULL DEFAULT '{}',  -- e.g., '{CPS230,DISP,E8}' or '{NCA_ECC,NESA,PDPL}'
    required_clearances TEXT[] NOT NULL DEFAULT '{}',
    UNIQUE (external_system, external_tenant_ref)
);

-- 2. AGREEMENTS: Non-overlapping GiST temporal windows + Mandatory SDM Sign-Off Gate
CREATE TABLE graphlode.agreements (
    agreement_id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id           TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    odoo_contract_id    INTEGER,                       -- FK -> public.contract_contract(id)
    external_agr_ref    TEXT NOT NULL,
    archetype           TEXT NOT NULL CHECK (archetype IN ('AYCE', 'PREPAID_BLOCK', 'RETAINER', 'TM')),
    valid_window        TSTZRANGE NOT NULL,
    monthly_mrr         NUMERIC(14,2) NOT NULL CHECK (monthly_mrr >= 0),
    target_ehr_floor    NUMERIC(10,2) NOT NULL CHECK (target_ehr_floor > 0),
    prepaid_hours_cap   NUMERIC(10,2) DEFAULT 0.0,
    rate_card_matrix    JSONB NOT NULL,                -- Standard, after-hours, weekend/holiday multipliers
    ruleset_status      TEXT NOT NULL DEFAULT 'DRAFT_UNVERIFIED'
                        CHECK (ruleset_status IN ('DRAFT_UNVERIFIED', 'SDM_SIGNED_OFF')),
    signed_off_by       TEXT,
    signed_off_at       TIMESTAMPTZ,
    EXCLUDE USING gist (tenant_id WITH =, external_agr_ref WITH =, valid_window WITH &&)
);

-- 3. WORK_EVENTS: Slaved to External PSA/Odoo authoritative SLA clock & Urgency-Split mode
CREATE TABLE graphlode.work_events (
    event_id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id           TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    agreement_id        UUID REFERENCES graphlode.agreements(agreement_id),
    odoo_ticket_id      INTEGER,                       -- FK -> public.helpdesk_ticket(id) / project_task(id)
    external_ticket_ref TEXT NOT NULL,
    priority_level      TEXT NOT NULL CHECK (priority_level IN ('P1', 'P2', 'P3', 'P4')),
    urgency_protocol    TEXT GENERATED ALWAYS AS (
                            CASE WHEN priority_level IN ('P1', 'P2') THEN 'RESTORE_FIRST_LEDGER_SECOND'
                                 ELSE 'DRAFT_OR_GATE_AT_INTAKE' END
                        ) STORED,
    service_timestamp   TIMESTAMPTZ NOT NULL,
    authoritative_sla_due_at TIMESTAMPTZ,
    escalation_tier     TEXT NOT NULL DEFAULT 'L1' CHECK (escalation_tier IN ('L1', 'L2', 'L3')),
    ci_asset_refs       TEXT[] DEFAULT '{}',
    UNIQUE (tenant_id, external_ticket_ref)
);

-- 4. CAPACITY_ALLOCATIONS: Engineer skills, clearances, shift headroom & loaded hourly cost
CREATE TABLE graphlode.capacity_allocations (
    engineer_id         TEXT PRIMARY KEY,
    odoo_employee_id    INTEGER,
    held_clearances     TEXT[] NOT NULL DEFAULT '{}',  -- e.g., '{DISP,NV1}' or '{NCA_CLEARED}'
    skill_tags          TEXT[] NOT NULL DEFAULT '{}',
    shift_minutes_free  INTEGER NOT NULL CHECK (shift_minutes_free >= 0),
    loaded_hourly_cost  NUMERIC(10,2) NOT NULL CHECK (loaded_hourly_cost > 0)
);

-- 5. CONSERVATION_LEDGER: Hash-chained double-entry hours & value conservation
CREATE TABLE graphlode.conservation_ledger (
    entry_id            BIGSERIAL PRIMARY KEY,
    tx_batch_id         UUID NOT NULL,
    tenant_id           TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    event_id            UUID NOT NULL REFERENCES graphlode.work_events(event_id),
    agreement_id        UUID NOT NULL REFERENCES graphlode.agreements(agreement_id),
    bucket              TEXT NOT NULL CHECK (bucket IN (
                            'ENGINEER_CAPACITY_SOURCE',
                            'COVERED_AYCE_DELIVERY',
                            'PREPAID_BLOCK_BURNDOWN',
                            'VARIATION_DRAFT_OR_APPROVED',
                            'QBR_GOODWILL_LEDGER'
                        )),
    debit_hours         NUMERIC(10,2) NOT NULL DEFAULT 0.0 CHECK (debit_hours >= 0),
    credit_hours        NUMERIC(10,2) NOT NULL DEFAULT 0.0 CHECK (credit_hours >= 0),
    economic_value      NUMERIC(14,2) NOT NULL DEFAULT 0.0,
    age_provenance_edge BIGINT,                        -- Mandatory citation edge for OOS / Goodwill
    prev_hash           CHAR(64) NOT NULL,
    row_hash            CHAR(64) NOT NULL
);

-- 6. DOMAIN_ENTITIES: Dynamic JSON-Schema Ontology Registry (Bridging Custom Company Nouns to AGE)
CREATE TABLE graphlode.domain_entities (
    entity_uid          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id           TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    entity_type         TEXT NOT NULL,                 -- e.g., 'vip_sla_rider', 'vendor_warranty', 'matter_guideline'
    schema_version      TEXT NOT NULL,
    canonical_payload   JSONB NOT NULL,
    age_vertex_id       BIGINT
);
```

* **Deterministic `DEFERRABLE CONSTRAINT TRIGGER` Invariants ($\text{Value}(y') \in \{0, 1\}$):**
  At transaction/savepoint boundary, PostgreSQL C-level triggers verify:
  1. `LedgerImbalanceError`: $\sum \text{debit\_hours} \neq \sum \text{credit\_hours}$ within `tx_batch_id`.
  2. `RulesetUnsignedError`: Attempting live client-facing variation staging when `agreements.ruleset_status != 'SDM_SIGNED_OFF'`.
  3. `ClearanceMismatchError`: Assigned engineer lacks `tenants.required_clearances` (e.g., `DISP` or `NCA_CLEARED`).
  4. `WaiverExpiredError` / `EntitlementMismatchError`: Cited `Apache AGE` SOW waiver edge violates $t_{\text{valid\_from}} \le \text{service\_timestamp} \le t_{\text{valid\_to}}$ or lacks a matching MSA exclusion clause.
  5. `BlockHoursExhaustedError`: `PREPAID_BLOCK_BURNDOWN` cumulative debit exceeds `prepaid_hours_cap`.

#### C. Tenant-Partitioned Bi-Temporal Context Graph (`Apache AGE v1.7` + `pgvector`)
* Every policy, MSA clause, SOW waiver, fenced chatter promise (`(:ChatterPromise)`), and verified L3 runbook (`(:VerifiedRunbook)`) edge carries four explicit timestamps:
  * **Real-World Contractual Validity:** $t_{\text{valid\_from}}, t_{\text{valid\_to}}$ (resolved against `tenants.work_calendar_code` timezone).
  * **System Epistemic Time:** $t_{\text{tx\_recorded}}, t_{\text{tx\_superseded}}$ (append-only; superseded rules are never deleted, preserving exact historical state for retroactive `CPS 230` / `NCA` audits).

---

### 3.2 Layer 2: Single-Connection `SAVEPOINT` Sandbox & Transactional Outbox (`graphlode.sandbox`)
* **Fast-Path `psycopg3` Savepoint (`/rpc/v1/sandbox/dry_run`):** Holds a single pinned PostgreSQL connection per evaluation worker, executing `SAVEPOINT sp_branch_k`, running multi-step `graphlode.ledger` postings + `Apache AGE` Cypher queries + `DEFERRABLE` constraint checks (`SET CONSTRAINTS ALL IMMEDIATE`), capturing exact PostgreSQL `RAISE EXCEPTION` payloads in **`<1ms`**, and issuing `ROLLBACK TO SAVEPOINT sp_branch_k` (`commit=False`).
* **Deep-Path Odoo ORM Savepoint (`/json/2/graphlode.sandbox/dry_run`):** Custom Odoo 19 module wrapping multi-step `contract.contract`, `account.analytic.line`, and draft `account.move` validations inside `with env.cr.savepoint():` when complex multi-currency tax/journal validation is required.
* **Idempotent Transactional Outbox (`graphlode.outbox_queue`):** Populated *only* upon verified `COMMIT`. Drains asynchronously to External Customer Odoo (`/json/2` or XML-RPC), HaloPSA REST API, or ConnectWise using deterministic idempotency keys (`sha256(tenant_id + event_id + action_type + rule_version)`).

---

### 3.3 Layer 3: Embedded Native PSA/Odoo Operator Tab + Executive/Onboarding Workbench
* **Eliminating Two-Pane Operator Friction (Native Floor Embedding):**
  * *Inside External Customer Odoo:* A 25-line read-only XML view extension (`ir.ui.view` iframe tab on `helpdesk.ticket` and `project.task`) renders Graphlode's single-ticket **Ops & Margin Action Strip** right inside the customer's existing Odoo screen via signed short-lived JWT.
  * *Inside HaloPSA:* Native HaloPSA **Custom Tab (iframe)** + **Custom Action Buttons** render the identical strip inside the HaloPSA ticket screen.
  * *Operator Controls (4 Zero-Git Actions):*
    1. **`[Attach Verified Runbook]`** (P1–P4 instant L1/L2 resolution steps + historical source ticket citation).
    2. **`[Log One-Off Goodwill Waiver (QBR Credit)]`** (posts value to `QBR_GOODWILL_LEDGER` without mutating permanent rules).
    3. **`[Teach Permanent Runbook / Contract Rule]`** (triggers `<50ms` 50-ticket `Harness²` probe + plain-English conflict preview; optionally graduates a verified P3 rule from *Internal SDM Draft* to *Upfront Client Variation Quote*).
    4. **`[60-Second Undo Last Rule]`** (one-click air-gapped rollback reverting the latest `.graphlode/skills/` Git commit and deactivating its SQL guard immediately without Graphlode remote access).
* **Standalone Local Web Workbench (Executive, Onboarding & Compliance Exports Only):**
  * **Screen A — Board PoC / PoV Executive Scorecard:** 90-day `EHR` per client contract, preventable SLA breach hours, repeat L1 $\rightarrow$ L3 escalation waste, and un-gated OOS / QBR Goodwill value.
  * **Screen B — Mandatory Onboarding "Extracted Contract Ruleset Sign-Off":** Side-by-side view of extracted MSA exclusions, active/expired SOW waivers, and fenced CRM chatter promises awaiting SDM `[Sign Off & Activate Ruleset]` (`DRAFT_UNVERIFIED -> SDM_SIGNED_OFF`).
  * **Screen C — QBR Goodwill & Regulatory Evidence Exporter:** 1-click PDF/JSON packs for quarterly client renewal defenses, **ASD Essential Eight / APRA `CRS 230.0`**, and **`KSA NCA ECC` / `UAE NESA`** audits.

---

### 3.4 Layer 4 (`EGM`) & Layer 5 (`Harness²` 2-Layer Sub-50ms Compiler)
* **Elephant-Goldfish Governance (`EGM`):** Long-context *Elephant* proposes candidate runbook/routing/ledger actions; zero-context antagonistic *Goldfish* critics receive *only* raw ticket text, literal signed-off rules/chatter citations, and the `SAVEPOINT` diff—enforcing `<5%` false-positive SDM rejections.
* **Bounded 2-Layer `Harness²` Propose–Probe–Compose Loop:**
  1. **Propose:** Translates an SDM override into a candidate Markdown skill (`.graphlode/skills/tenants/<id>/...`) + parameterized SQL/Python guard.
  2. **Probe (`30–50ms`):** Replays **50–100 historical `work_events`** inside one `psycopg3` `SAVEPOINT` batch, computing **behavioral contrasts** (flagging if the candidate rule would have altered any previously SDM-approved historical ticket).
  3. **Compose:** Commits non-regressing diffs cleanly to the local `.graphlode/skills/` Git repo.

---

## 4. OVHcloud Dual-Node Private `vRack` & Dual-Mode Production Sovereignty

### 4.1 OVHcloud Build, PoC & Hosted Sovereign Enclave Architecture
To achieve sub-second interactive Board demos and `<4-hour` 90-day PoV batch replays without burning 24/7 dedicated GPU idle costs—or exposing data to US CLOUD Act hyperscalers—Graphlode runs a **Dual-Node Private `vRack` Topology** on **OVHcloud** (Sydney `SYD` for ANZ; EU/regional enclave or customer-hosted VM for GCC):

```text
┌───────────────────────────────────────────────────────────────────────────────┐
│                   OVHCLOUD ISOLATED PRIVATE vRACK (VLAN / WireGuard)          │
│                                                                               │
│  ┌─────────────────────────────────────┐    Private mTLS RPC    ┌───────────┐ │
│  │ NODE 1: 24/7 CORE VPS               │◄──────────────────────►│ NODE 2:   │ │
│  │ • PostgreSQL 17 + AGE + pgvector    │   (Zero Public Egress) │ ON-DEMAND │ │
│  │ • Headless Odoo 19 (physics)        │                        │ CLOUD GPU │ │
│  │ • graphlode.ledger + sandbox        │                        │ (L4/L40S) │ │
│  │ • FastAPI Workbench & Iframe Server │                        │ • vLLM    │ │
│  │ • Layer-8 External-Odoo/Halo Adapter│                        │ • QLoRA   │ │
│  └─────────────────────────────────────┘                        └───────────┘ │
└───────────────────────────────────────────────────────────────────────────────┘
```

* **Node 1 (24/7 OVH VPS):** Always-on state machine, database, ingestion workers, `<50ms` SQL `SAVEPOINT` probes, and web/iframe UI.
* **Node 2 (On-Demand OVH Public Cloud GPU — `L4` 24GB / `L40S` 48GB):** Booted programmatically via API for `<4-hour` 90-day ticket/MSA PoV ingestion batches (70–120+ tok/s via `vLLM`), live executive PoC sessions, and Sprint-3 `DFSDT` QLoRA training.
* **Customer Production VPC Equivalent:** Mirrors directly onto either a single customer VPC node (`g6.xlarge` / `L4` class, ~A$450–A$750/mo) in **Mode A (`network: none` Air-Gap)** or **Mode B (MSP-Owned PrivateLink Regional Frontier Endpoint -> Local QLoRA Student Distillation)**.

---

## 5. Core Algorithmic Moat: Search-Augmented Meta-Cognitive Trace Distillation (`DFSDT`)

### 5.1 Imitating the Sovereign Search Posterior (Eliminating Format Collapse & Survivor Bias)
Logit-based KL distillation ($D_{\text{KL}}(P_T \parallel P_S)$) transfers teacher uncertainty across plausible contract interpretations into smaller models, causing **Format Collapse** on strict JSON/SQL/Cypher payloads. Standard golden-path SFT discards failed attempts, creating **Survivor Bias** when custom fields, clearance gates, or expired waivers fire.

Graphlode treats **Teacher Model + `Harness²` Explorer + `EGM` Goldfish Critics + `graphlode.sandbox` (`graphlode.ledger` + `graphlode.physics`)** as a non-differentiable Search Oracle (DFSDT), training 8B–14B/32B open-weight QLoRA students via token-weighted Cross-Entropy Loss:

$$P_{\text{Student}}(y \mid x) \approx \arg\max_{y'} \left[ P_{\text{Teacher}}(y' \mid x) \times \text{Value}(y') \right], \quad \mathcal{L}_{\text{SFT}}(\theta) = -\sum_{t=1}^{T} w_t \log P_{\theta}(y_t \mid x, y_{<t})$$

### 5.2 Negative Knowledge Linearization & The Four System 2 Control Tokens
Rejected `SAVEPOINT` branches are linearized chronologically into causal recovery sequences $S = [x, t_1, a_1, o_{\text{fail}}, t_{\text{corr}}, t_2, a_2, o_{\text{success}}, y]$ instrumented with four specialized tokens:

| Control Token | Operational Mechanism | Role in Preventing Local Model Failure |
| :--- | :--- | :--- |
| **`<SYNTAX>`** | Maps external IDs (`ext_odoo_ticket_id`, `halo_ticket_id`), `work_calendar_code` (`KSA_SUN_THU` vs. `ANZ_MON_FRI`), canonical `agreement_id`, `capacity_allocations` clearance tags, and `Apache AGE` edge IDs prior to JSON emission. | Decouples cross-PSA semantic resolution from strict RPC/SQL serialization (prevents Format Collapse). |
| **`<ERROR_ANALYSIS>`** | Wraps deterministic `graphlode.ledger` / Odoo ORM exceptions (`WaiverExpiredError`, `ClearanceMismatchError`, `RulesetUnsignedError`) and *Goldfish* critiques with elevated token loss weights $w_t = 2.5$. | Cures long-context feedback blindness so repairs target the exact violated constraint. |
| **`<VERIFY>`** | Distilled latent *Goldfish* critic predicting `SUCCESS` vs. `CHECK_REQUIRED`. | Clears routine P1–P4 runbook/in-scope events locally while routing OOS drafts and low-confidence edge cases through full *Goldfish* audit + SDM review. |
| **`<BACKTRACK>`** | Explicit path-discarding operator ($t_{\text{corr}}$) issuing `ROLLBACK TO SAVEPOINT` inside `graphlode.sandbox`. | Internalizes $P(\text{Fix} \mid \text{Error}, \text{Canonical\_Schema})$ before any payload enters the Transactional Outbox. |

#### Example Dual-Constraint Linearized Trace (External Customer Odoo MSP Tenant — GCC / ANZ)
```text
[QUERY] Triage External-Odoo Ticket #HD-90412 (Source: odoo_ext, Tenant: tenant_me_014 "Gulf FinTech Co", Priority: P3, Timestamp: Friday 2026-11-20T14:30+04:00 [UAE], Assigned: eng_12, Request: "Deploy site-to-site IPsec tunnel for new Abu Dhabi branch firewall", 3.5 hrs estimated).
<SYNTAX>
  Tenant Scope: tenant_me_014 (currency="AED", calendar="UAE_MON_FRI_FRI_PRAYER", required_clearances=["NESA_CLEARED"])
  Agreement: agr_881 ("Managed Enterprise AYCE", ruleset_status="SDM_SIGNED_OFF")
  Graph Context: AGE Edge #7102 (MSA §5.1: New branch network turn-ups excluded from AYCE) + AGE Edge #7390 (External-Odoo mail.message chatter promise by Account Director 2026-07-10: "Include branch VPN setups free during 60-day onboarding", valid_from=2026-07-10, valid_to=2026-09-10).
  Candidate Plan: Assign eng_12; post 3.5h to COVERED_AYCE_DELIVERY citing Chatter Edge #7390.
</SYNTAX>
[ACTION] POST /rpc/v1/sandbox/dry_run {tenant_id: "tenant_me_014", commit: false, engineer_id: "eng_12", bucket: "COVERED_AYCE_DELIVERY", hours: 3.5, provenance_edge: 7390}
[OBSERVATION] Composite Savepoint Rejection: (1) ClearanceMismatchError: eng_12 held_clearances={} missing required 'NESA_CLEARED'; (2) WaiverExpiredError: Chatter Edge #7390 valid_to (2026-09-10) expired 71 days prior to service_timestamp (2026-11-20).
<ERROR_ANALYSIS>
  Violated Invariant 1: capacity_allocations clearance check failed for eng_12; re-route to NESA-cleared L2 engineer eng_04 (shift_minutes_free=320).
  Violated Invariant 2: Bi-temporal chatter waiver #7390 expired; MSA §5.1 (Edge #7102) governs. Under P3 Churn-Safe Default, stage 3.5h x 650 AED/hr = 2,275.00 AED to VARIATION_DRAFT_OR_APPROVED (internal SDM draft) + attach Runbook RB-FORTI-IPSEC-09.
</ERROR_ANALYSIS>
<VERIFY> CHECK_REQUIRED </VERIFY>
<BACKTRACK> Rolling back savepoint sp_01. Re-routing to eng_04 and staging SDM Draft Variation citing MSA §5.1 + expired chatter proof #7390. </BACKTRACK>
<SYNTAX>
  Tenant Scope: tenant_me_014 | Engineer: eng_04 ("NESA_CLEARED") | Runbook: RB-FORTI-IPSEC-09
  Ledger Posting: Debit VARIATION_DRAFT_OR_APPROVED 3.5h (2,275.00 AED), Credit ENGINEER_CAPACITY_SOURCE 3.5h | Citation: Edge #7102
</SYNTAX>
[ACTION] POST /rpc/v1/sandbox/dry_run {tenant_id: "tenant_me_014", commit: false, engineer_id: "eng_04", bucket: "VARIATION_DRAFT_OR_APPROVED", hours: 3.5, economic_value: 2275.00, provenance_edge: 7102, runbook_id: "RB-FORTI-IPSEC-09"}
[OBSERVATION] Savepoint dry_run OK (<0.8ms). Conservation balanced (3.5h == 3.5h); Goldfish Critic verified MSA §5.1 exclusion & chatter expiry. Staged to External-Odoo embedded SDM tab.
<VERIFY> SUCCESS </VERIFY>
```

---

## 6. Two-Tier Federated Distillery & Compounding Under Air-Gapped (`network: none`) Constraints

1. **Stage A — Central Graphlode Foundry (OVH R&D GPU Cluster — Zero Client Data Required):**
   - Solves the **`network: none` Air-Gap Compounding Paradox**: even if 100% of defense/banking MSSPs keep outbound telemetry disabled, Stage A compounds continuously via **synthetic multi-tenant chaos generation** over the canonical `graphlode.physics` + `graphlode.ledger` schema (simulating thousands of ANZ/GCC/UK contract archetypes, workweek calendars, clearance errors, and bi-temporal chatter waivers), augmented by strictly opt-in Zero-PII structural repair ASTs from commercial MSPs.
   - Ships a pre-trained 8B–14B/32B open-weight model that runs zero-shot `<SYNTAX> -> <ERROR_ANALYSIS> -> <VERIFY> -> <BACKTRACK>` recovery on Day 1 regardless of whether the MSP runs External Odoo, HaloPSA, or ConnectWise.
2. **Stage B — In-Perimeter Practice Distillery (70/30 Replay Mix):**
   - High-volume practices (`150+` tenants, `1,000–5,000+` weekly events) fine-tune practice-owned QLoRA adapters asynchronously inside their own sovereign enclave (70% single-pass `<VERIFY: SUCCESS>` routines to neutralize the $2.2\times$ negative-trace token length; 30% multi-hop `<BACKTRACK>` recovery traces).

---

## 7. `630-Hour` Engineering Verification & Benchmark Gates (Dec 8, 2026 – Jan 20, 2027)

| Sprint Gate | Window & Budget | Engineering & Verification Acceptance Criteria |
| :--- | :--- | :--- |
| **Gate 1: OVH Dual-Adapter PoC** | Days 1–12 (`~180 hrs`, Dec 8–19) | • OVH VPS Core (`PG17` + `AGE` + `pgvector` + Headless Odoo 19 `graphlode.physics` + 6-table `graphlode.ledger`) talking over private `vRack` to OVH GPU (`vLLM`).<br>• `pytest` + `Hypothesis` property suite passing 100% on RLS tenant isolation, GiST temporal non-overlap, double-entry `conservation_ledger` balance, and `<50ms` 50-ticket `SAVEPOINT` probes.<br>• Side-by-side synthetic PoC demo (`5 AU` + `5 GCC` tenants across `adapter_odoo_external` & `adapter_halopsa`) + `graphlode_scrub.py` delivered to AU & ME Boards by Dec 19–20. |
| **Gate 2: Holiday Real-Data Shadow PoVs** | Days 13–29 (`~255 hrs`, Dec 20–Jan 5) | • `<4-hour` ingestion of 90-day External-Odoo tickets, timesheets, fenced `mail.message` chatter, and Top-10–15 MSAs/SOWs for ME and AU MSPs.<br>• Mandatory *Extracted Contract Ruleset Sign-Off* validated by SDM; `<5%` *Goldfish* false-positive scope flags measured on real historical tickets.<br>• Audited Q1 Executive Margin, Capacity & Renewal Goodwill Scorecards presented to both Boards. |
| **Gate 3: `DFSDT` QLoRA Benchmark & YC Pack** | Days 30–44 (`~195 hrs`, Jan 6–20) | • 8B–14B `DFSDT` QLoRA fine-tuned on OVH `L40S` GPU over real Sprint-2 `SAVEPOINT` recovery traces, outperforming stock zero-shot local models on multi-constraint `<BACKTRACK>` recovery and benchmarked for latency/TCO against a private regional frontier LLM baseline.<br>• Embedded operator tab active in shadow-live pilot; `1–2` signed paid pilots / binding annual LOIs + 2-minute YC Spring 2027 demo recorded. |