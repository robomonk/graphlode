# Board Brief — Graphlode (`v2.2.0` Sovereign Whole-Company Action & Control Layer for Midmarket Regulated Manufacturing)

*Prepared neutrally from `founder/idea.md` for independent evaluation by the three-member board (`Offers`, `Monopoly`, `Product`). Verified engineering and benchmark facts are strictly separated from unproven commercial assumptions.*

---

## 1. The Business Idea in Plain English

- **Name & Entity:** **Graphlode** (operated by **Huginn Pty Ltd**, registered in Australia; `A\$47/1yr` ASIC Business Name).
- **One-Sentence Pitch:** Graphlode installs inside a regulated manufacturer's own environment to compile scattered ERP transactions, quality records, engineering changes, procurement approvals, emails, and SOPs into a 100% sovereign Whole-Company Action & Control Layer—enforcing every cross-department handoff, mandate, and AI action with `<0.02 ms` database verification and `0.00 MB` cloud data egress.
- **Core Product Thesis:** Language models are treated as interchangeable open-weight components; **the Company Brain and deterministic control plane are the product**. Instead of sending proprietary BOMs, defense drawings, batch records, or customer contracts to multi-tenant cloud LLM APIs—or deploying read-only RAG/search tools that cannot safely verify ERP/QMS actions—Graphlode deploys inside the manufacturer's air-gapped or private-VPC environment (`7 / 24` hash-pinned permissive runtime packages, `0.00 MB` cloud egress).

---

## 2. Target Customer & Whole-Company Scope

- **Focused Initial Beachhead:** **Midmarket Regulated Manufacturing** (`50–1,000` employees, `A\$30M–A\$500M` annual revenue), starting in **Australia & New Zealand (ANZ)**:
  1. **`TGA` / `GMP` Pharmaceuticals, Biologics, Veterinary & Nutraceutical Manufacturers** (`PIC/S` GMP Annex 11 computerized-system & batch-release validation);
  2. **`ISO 13485` Medical Device & Diagnostics Manufacturers** (design history, `ECO` engineering changes, `CAPA` & non-conformance traceability);
  3. **`DISP` Defense, Aerospace & Maritime Supply-Chain Manufacturers** (strict onshore data sovereignty, technical-drawing & ITAR/EAR confidentiality where cloud LLM egress is disallowed; supports both US-origin `Gemma 4` and `Qwen 3.5` open-weight backbones);
  4. **Regulated Specialty Chemicals, Food/Agri-Processing & `AS/NZS ISO 9001` Precision Industrial Manufacturers** (CoA verification, hazardous-goods compliance, multi-tier supplier & procurement controls).
  - Planned expansion after ANZ proof: UK/EU (`MHRA`, `EMA`, `ISO 13485`, `NIS2`) and GCC sovereign industrial manufacturing.
- **Whole-Company Scope (Explicitly Not Capped at 1–3 Workflows):**
  - The founder explicitly requires Graphlode to operate as a **whole-company brain** across all operational departments and employee handoffs (`<= 256` active governed workflows & `Harness²` domain skills per tenant, zero per-workflow pricing tax):
    - **Engineering** (`BOM` revisions, `ECO` sign-off chains, specification documents)
    - **Quality & Regulatory** (`CAPA` routing, deviations, quarantine/batch release holds, supplier corrective actions)
    - **Production & Shop Floor** (`MRP` exceptions, work-center handoffs, batch travelers)
    - **Procurement & Supply Chain** (`PO` approval mandates, `3-way match` tolerances, approved vendor lists)
    - **Inventory & Warehouse** (lot/serial quarantine, `RMA` dispositions)
    - **Finance** (`AP` invoice clearance, credit/rebate waivers)
    - **Commercial Sales** (technical quote configurations, volume/margin mandates, contract terms)
    - **Field Service** and **External Customer/Distributor/Supplier Portals** (1-hop ownership & public-catalog guard preventing cross-customer or internal-spec leaks).
- **Buying Committee:**
  - **COO / Operations or Plant Director** (economic buyer owning throughput, rework, and exception review minutes);
    - **Head of Quality & Regulatory (`QA/RA`) + CISO / Head of IT Security** (compliance, validation, and data-sovereignty veto holders);
  - **CTO / Head of ERP & Business Systems** (owning Odoo, Pronto Xi, SAP Business One / S/4HANA, NetSuite, Epicor Kinetic, Microsoft Dynamics 365 F&O/BC, IFS, or QAD).

---

## 3. Product Architecture & Offer / Pricing Stack (AUD Ex-Tax Baseline)

### 3.1 How the Shipped `v2.2.0` System Works
1. **Two-Tier Hybrid Graph in Single `PostgreSQL 17` (`graphlode_brain` — `8` Pure-Relational `FORCE RLS` Tables):**
   - *Tier 1 (Deterministic Graph, Process Maps, Rules & Versioned Skills):* `nodes`, `edges`, whole-company `process_maps` (`HANDOFF_ROUTING`, `APPROVAL_CHAIN`, `STAGE_WORKFLOW` auto-discovered across arbitrary `node_type`s), closed-AST `mined_rules` (`<0.02 ms` `SAVEPOINT` verification, zero dynamic SQL `EXECUTE`), versioned `domain_skills` (`PRIMARY KEY (tenant_id, skill_id, version)`, 20-column `GL010` approved immutability, zero-downtime `v1 -> v2` supersession, `autonomy_tier`, nullable `lora_adapter_id`), and SHA-256 hash-chained `audit_trail`.
   - *Tier 2 (Bounded GIN `tsvector` Evidence Store):* `evidence_docs` (SOPs, QMS notes, tickets, emails, contracts) anchored to Tier-1 entities with fail-closed `is_internal_only DEFAULT TRUE` until human-confirmed.
2. **Customer Validation Workbench (`Screen D`):** Before any mined rule, handoff map, or `Harness²` domain skill activates (`DRAFT -> CUSTOMER_APPROVED`), customer Ops/QA admins inspect verbatim provenance, rolled-back historical `SAVEPOINT` backtests (auto-flagging `PROSE_VS_DATA_CONFLICT`, `HIGH_HISTORICAL_DRIFT`, and `FIELD_CONTRADICTION`), side-by-side `v1 -> v2` skill diffs, and automatic `POLICY_DRIFT_DETECTED` warnings (which auto-downgrade `BOUNDED_AUTO_EXECUTE -> ASSISTED_APPROVAL` whenever underlying rules or process maps change).
3. **4-Stage Server-Side `HardGateway` & Cryptographic `/route` Handoff Tokens:** Strips private model `<think>`/`<thought>` traces fail-closed (rendering employee/auditor explanations strictly from deterministic `SAVEPOINT` diffs and Tier-1 provenance), blocks cross-party/confidential entity leaks (NFKD, homoglyph, leetspeak, obfuscated email, typo-distance-1), blocks `SAVEPOINT` approval contradictions, and enforces HMAC-SHA256 `/route` tokens on governed employee/queue handoffs, stage transitions, and approval chains.
4. **Post-`Screen D` Day-1 Historical Bootstrap `Rollout OPD` & Single-24GB-GPU Multi-LoRA:** After `Screen D` human rule sign-off, `synthesize_historical_tasks.py` builds zero-entity-overlap (`80/20`) multi-hop (`6–15`-hop DFSDT) operational tasks from the customer's approved graph. A same-tokenizer frontier open-weight teacher (`Qwen3.5-397B-A17B` / `122B-A10B` / `27B`, verified by `cross_tokenizer_guard.py`) gated by the offline Compiled Validator (`SAVEPOINT` + `HardGateway` + `route_token` + Zero-Context Goldfish Validator) distills specialist **`Qwen3.5-9B` Multi-LoRA adapters** (`lora_ops_sql_analytics`, `lora_process_approvals`, etc.) via `Rollout OPD` (`~A\$25–A\$45` one-time isolated burst). In production, `DynamicDomainSkillRouter` hot-swaps LoRA adapters per request in `<1 ms` (`vLLM --enable-lora`) on **`1× 24 GB` GPU (`NVIDIA L4`)**, avoiding 24/7 multi-GPU / `80 GB` hardware costs.
5. **Graduated Autonomy & Human-Correction Trajectory Factory:** Every workflow is certified via `certify.py` into `SHADOW_OBSERVE`, `ASSISTED_APPROVAL`, or `BOUNDED_AUTO_EXECUTE` (`0` escapes, `0` think leaks, `>= 85%` `pass^2`, `<= 10%` false-hold rate). Operator overrides on false holds (`POST /rpc/v1/brain/corrections`) are verified through `SAVEPOINT` + `HardGateway` and stored in `TrajectorySink` inside the customer's enclave to fuel quarterly evolution.

### 3.2 Commercial Offer & Pricing
1. **14-Day Zero-Network `archive-pov` Whole-Company Sovereign Diagnostic — `A\$7,500`** (`100%` credited to Month 1):
   - Runs offline (`Docker network_mode: "none"`, zero live ERP write credentials) on exported ERP/QMS/SOP/ticket/email archives: CPU-only whole-company mining (`Days 1–4`), `Screen D` human conflict sign-off (`Days 5–7`), and Day-1 Bootstrap `Qwen3.5-9B` Multi-LoRA compilation + `certify.py` Graduated-Autonomy Tier scorecard across all discovered workflows (`Days 8–14`).
   - *Guarantee:* `100%` refund of `A\$7,500` if Graphlode fails within 14 days to uncover verifiable policy-vs-practice or data-schema contradictions and deliver the signed Whole-Company Diagnostic & Graduated-Autonomy Certification Scorecard.
2. **Core Whole-Company Platform Subscription (BYO-VPC / On-Prem Software) — `A\$5,000/month`** (`A\$60,000/yr` single-site manufacturer; `A\$9,500–A\$15,000/mo` multi-plant enterprise; unlimited workflows `<= 256`).
3. **Optional Dedicated Single-Tenant `24 GB` Sovereign GPU Enclave Add-On — `+A\$1,500/month`** (dedicated single-tenant OVHcloud Sydney / EU `1× NVIDIA L4 24 GB` enclave).
4. **Quarterly Workflow Certification, `Harness²` Evolution & Model-Upgrade Assurance (Managed Service) — `A\$7,500/quarter`** (`A\$2,500/mo` equivalent; quarterly 3-gate `Harness²` context evolution, refreshed Multi-LoRA `Rollout OPD` from `HUMAN_CORRECTION` trajectories, and zero-regression certification across open-weight base-model upgrades to promote workflows up the Graduated-Autonomy ladder).

---

## 4. Go-To-Market & Constraints

- **Founder & Stage:** Solo technical founder based in Australia; pre-revenue (`0` paying customers, `0` signed LOIs), targeting **YC Spring 2027** (early February 2027).
- **Planned Distribution Channels:**
  1. Direct founder-led outbound to ANZ regulated manufacturing COOs, Heads of Quality (`QA/RA`), and CTOs/ERP Heads sourced from public regulatory directories (`TGA` ARTG manufacturing license holders, `ISO 13485` AusMedtech / MTAA directories, `DISP` defense-industry clusters across VIC, NSW, SA, QLD);
  2. Referral partnerships with ANZ midmarket ERP/QMS systems integrators (Odoo, Pronto Xi, NetSuite, SAP Business One, Epicor) and `TGA`/`ISO 13485`/`DISP` compliance consultants using the offline `A\$7,500` 14-Day Diagnostic as a non-disruptive assessment.

---

## 5. Verified Facts vs. Unproven Assumptions

### 5.1 Verified Facts (Codebase & Reconciled Empirical Benchmarks)
- **Shipped Platform (`v2.2.0`):** Built and pushed (`221` automated tests passing, `90.85%` branch coverage, `7 / 24` hash-pinned permissive runtime packages, `0` HIGH/CRITICAL CVEs, `archive-pov` `network_mode: "none"` & `private-vlan` Docker profiles verified).
- **Study A (`12` Arms, `19,008` Bundle Episodes, 15-Test Holm-Bonferroni Confirmatory Family on `Gemma-4-26B-A4B-it` & `Qwen3.5-27B-FP8`):**
  - Remediated Two-Tier Brain vs. conventional RAG+RBAC (`E vs B`): **`-15.38 pp` escaped task safety violations (`35.04% -> 19.66%`, `p_Holm = 7.23e-5`)**.
  - Remediated Two-Tier Brain vs. static written rules (`E vs C`): **`+6.84 pp` legitimate non-privacy `pass^2` (`41.58% -> 48.42%`, `p_Holm = 0.0098`)**.
  - `Harness²` Domain Skills + Hard Gateway (`Stack G`, Validator OFF): **`100.0%` SAP P2P procurement accuracy (`BPI 2019`, `0` escapes, 1-sided 95% UCB `2.95%`)** on `Gemma-4-26B` active and `100.0%` (`0` escapes, `0` false holds) on the `100` SAP cases in the `300`-case Locked Confirmation subset (while pre-registered `b_ref_g` scored `46.5%` with `67` conservative holds on BPI 2020 expenses—confirming SAP control rather than autonomous expense readiness, and motivating `v2.2.0`'s false-hold tracking & `/corrections` loop). On `Qwen3.5-27B` (`Rob-G`), skills lifted BPI 2020 `+69.5 pp` (`93.5%`) and SAP P2P `+70.0 pp` (`99.0%`, `0` escapes).
  - Caveat from Study A: On open-ended multi-turn B2B CRM tasks (`CRMArena-Pro` Track A), absolute twice-in-a-row reliability (`pass^2`) reached `48.75%–50.20%` with `53–60` residual episode breaches (retry-induced unrouted prose handoffs `+29` on v2.1 `Arm G` were subsequently fixed in `v2.2.0`), meaning **human supervision (`ASSISTED_APPROVAL`) remains mandatory on complex unstructured workflows**.
- **Study B (`16` Arms, Exploratory `2×2` Teacher–Student Matrix & `Rollout OPD`):**
  - `Qwen3.5-27B -> Qwen3.5-9B` `SFT-Initialized Rollout OPD` (`q27_q9_opd`): lifted `pass^2` from **`36.04% -> 45.79%`** (`+9.75 pp`), achieved **`98.0%` BPI 2020 & `100.0%` SAP P2P (`0` escapes)** at **`35.2s` controlled `p50`**, fitting on `1× 24 GB` GPU. (`Gemma-4-12B OPD` scored `42.72%` at `119.1s` p50, below zero-training `12B` `45.64%`; cross-family trajectory SFT degraded to `24.8%–26.5%`).
- **Study C (`10,425` Valid Cloud Episodes across 4 First-Party Cloud Frontier Models):**
  - Cloud models with `generic`/`rag_rbac` tools outperformed single-backbone local models on `Family D` SQL analytics (`73%–81%` vs. `63%`), had comparable privacy breach rates on `GPT`/`Claude` (`11.1%–13.9%`) and higher on `Kimi` (`38.9%–48.6%`), **but** allowed **`6–24` escaped false ERP approvals** (vs. **`0`** on Sovereign `Stack G`), cost **`16.2×–186.8×` more in pure unit compute** vs. `\$0.00465`/breach-free task, and sent **`63–680 MB / 1,000 tasks`** off-premise (`0.00 MB` on Sovereign). *(Study C did not test a cloud model behind Graphlode's control stack.)*
- **Foundational `tau-bench` (`3,650` eps) & `CRMArena-Pro` (`660` tasks) & `BPI` Offline Replay (`14,400` future cases):** `0 / 1,940` escaped illegal DB writes on `tau-bench`, `0 / 14,400` escaped rule-defined illegal ERP approvals in offline replay (`0.005 ms` p50), and `11.07s` CPU-only front-door ingestion/conflict detection.

### 5.2 Unproven Assumptions & Open Risks
1. **Zero Commercial Validation Today:** `0` paying customers, `0` signed LOIs, `0` completed Diagnostics on a real ANZ manufacturer's messy production ERP + QMS exports (`CRMArena-Pro` is simulated B2B CRM; `BPI 2019` SAP P2P and `BPI 2020` are real European enterprise event logs).
2. **Whole-Company Data Ingestion Friction Across Legacy Manufacturing ERPs/QMS:** Only `ExternalOdooAdapter`, generic `ArchiveBundleAdapter` (ZIP/CSV/JSON/PDF/MD), and `POST /rpc/v1/brain/ingest` exist today; real ANZ midmarket manufacturers run heterogeneous legacy stacks (Pronto Xi, SAP B1/S/4, Epicor, NetSuite, Dynamics, paper/SharePoint/MasterControl QMS) where exporting & mapping whole-company entities within a 14-day `A\$7,500` diagnostic by a solo founder is untested.
3. **Computerized System Validation (`CSV` / `PIC/S` GMP Annex 11 / `ISO 13485` Software Validation) & Pre-Audit Security Posture:** No `SOC 2 Type I/II`, `ISO 27001`, `DISP` membership, or independent `CREST` penetration test yet, and regulated `TGA`/`ISO 13485` QA teams often require formal IQ/OQ/PQ validation documentation before allowing software into GxP-adjacent workflows.
4. **Market Size, CAC & Sales Cycle Length Unknown:** Exact serviceable count of ANZ regulated manufacturers (`50–1,000` staff) with AI/automation budget, cold outbound conversion rates, and multi-stakeholder (`COO + QA/RA + CISO + ERP Head`) procurement cycle times are unmeasured.
5. **Multi-LoRA Analytics Uplift & Multi-Seed Bootstrap OPD on Real Plant Data:** Skill-bound Multi-LoRA routing (`v2.2.0`) and post-`Screen D` Frontier-to-`9B` Historical Bootstrap OPD are engineered and unit/integration-tested, but closing the `63% -> 75%+` SQL analytics gap via a specialist `lora_ops_sql_analytics` adapter on real manufacturing schemas has not yet been benchmarked prospectively.
