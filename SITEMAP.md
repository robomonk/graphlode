# Graphlode Repository SITEMAP

Maintained automatically during Elephant-Goldfish Model (`EGM`) drafting and drift reviews.

## 1. Active Engineering & Scope Governance (v4.3)
- `AGENTS.md` — Immutable repository engineering, SBOM (`<25` permissive deps), PostgreSQL `SAVEPOINT`, RLS, network profile, and `mail.mt_note` non-leakage laws.
- `docs/PRODUCT_INVARIANTS.md` — Frozen Sprint-1 Elephant scope, YAGNI cut-list, and v4.3 commercial/UX invariants.
- `docs/milestone_report_master_memory_v0_1_3.md` — Active `v0.1.3` Elephant Master Handoff Memory (`219d500`, `12` SQL migrations, `107/107` tests @ `90.08%` branch coverage, `DEFECT-2026-001`..`011` closed, plus locked `v0.1.4` UI / `v0.2.0` leak-proof QLoRA + opt-in MCP sidecar / `v0.3.0` SOC 2 Type I roadmap commitments).
- `docs/milestone_report_master_memory_v0_1_0.md` — Historical `v0.1.0` Milestone Report & Master Handoff Memory (`69d4b81`, Modules `01–05`).
- `docs/multi_enclave_foundry_proving_ground.md` — Active Four-Enclave Clean-Room Operational Architecture (`Enclaves A/B/C/D`), Double-Blind Buyer PoV Protocol, Open-Weight Distillation & 5-Arm Ablation Proving Ground.
- `docs/designs/` — EGM technical design specifications:
  - `docs/designs/01_substrate_and_ledger_concepts_brief.md` — Phase-1 EGM Brainstorm Concepts Brief (RFC Draft v0.1) for PostgreSQL 17 + Apache AGE + pgvector + 6-table `graphlode.ledger`.
  - `docs/designs/01_substrate_and_ledger.md` — Approved & Implemented (`d2f661a..08e624f`) Sovereign PostgreSQL 17 Substrate & Double-Entry Conservation Ledger.
  - `docs/designs/02_savepoint_sandbox_and_undo_concepts_brief.md` — Phase-2 EGM Brainstorm Concepts Brief (Draft v0.1) for Savepoint Sandbox, Behavioral-Contrast Probe, 60-Second Undo & `mail.mt_note` Outbox.
  - `docs/designs/02_savepoint_sandbox_and_undo.md` — Approved & Implemented (`cb08e80..7fa0bcb`) EGM Specification for Speculative Savepoint Sandbox, Cumulative 50-Ticket Probe, 60-Second Undo & `mail.mt_note` Outbox.
  - `docs/designs/03_odoo_adapter_and_scrubber_concepts_brief.md` — Phase-3 EGM Brainstorm Concepts Brief for External-Odoo & Archive Adapters, Bilingual MSA Parser, PII Scrubber & Planted-Oracle Parity.
  - `docs/designs/03_odoo_adapter_and_scrubber.md` — Approved & Implemented (`2573dd9..9a87fcb`) EGM Specification for Hexagonal External-Odoo & Archive Adapters, Bilingual MSA Parser, `graphlode_scrub.py` & 300-Ticket Planted-Oracle Parity.
  - `docs/designs/04_runtime_egm_and_fast_cards_concepts_brief.md` — Phase-4 EGM Brainstorm Concepts Brief for Sub-150ms P1/P2 Fast Runbook Cards, Runtime Elephant-Goldfish Loop & 2-Layer `Harness²` Compiler.
  - `docs/designs/04_runtime_egm_and_fast_cards.md` — Approved & Implemented (`70ad09d..531357e`) EGM Specification for Sub-150ms Chat-Free P1/P2 Fast Runbook Cards, Zero-Lock Elephant-Goldfish Runtime, 2-Layer `Harness²` Compiler & `graphlode_ops.triage_queue`.
  - `docs/designs/05_workbench_and_dual_scorecard_concepts_brief.md` — Phase-5 EGM Brainstorm Concepts Brief for Local SDM Workbench, Dual-Column ROI/QBR Scorecard, Zero-SSH Onboarding & Process Auto-Discovery.
  - `docs/designs/05_workbench_and_dual_scorecard.md` — Approved & Implemented (`8c21b9b..69d4b81`) EGM Specification for Local SDM Workbench, Dual-Column ROI/QBR Scorecard, Zero-SSH Onboarding & Process Auto-Discovery (`5 / 24` SBOM preserved).
  - `docs/designs/06_v0_1_1_redteam_hardening.md` — Approved & Implemented (`v0.1.1`) EGM Specification for Enclave C Red-Team Hardening & Board-Gate Remediation (`DEFECT-2026-001`..`004` + `13 / 14` CISO/CFO advisories; `sql/migrations/` `0001`–`0010`; `5 / 24` SBOM, `6 + 3` tables, `FORCE RLS`, and `GL001`–`GL009` preserved).
  - `docs/designs/07_v0_1_2_immediate_trigger_and_scrubber_hotfix.md` — Approved & Implemented (`v0.1.2`) Surgical Certification Hotfix Specification closing `DEFECT-2026-005` (`0011_immediate_trigger_volatility.sql` `VOLATILE` conservation trigger + `<2`-leg `GL001` guard under `SET CONSTRAINTS ALL IMMEDIATE`) and `DEFECT-2026-006` (punctuation-safe ABN/domestic landline lookarounds + HTML `<br>`/`</p>`/`--` signature-block harvesting in stdlib `scripts/graphlode_scrub.py`; `sql/migrations/` `0001`–`0011`).
  - `docs/designs/08_v0_1_3_enclave_c_intake_hardening.md` — Approved & Implemented (`v0.1.3`, `219d500`) Enclave C Intake & Black-Box Settlement Hardening Specification closing `DEFECT-2026-007` through `DEFECT-2026-011` (`0012_staff_authority_and_approvers.sql`, `0` new tables, `5 / 24` runtime SBOM preserved).
  - `docs/designs/09_v0_1_4_enclave_c_parser_waiver_scrubber_hardening.md` — Approved & Implemented (`v0.1.4`) Enclave C Parser, Waiver, Scrubber & Manifest Hardening Specification closing `DEFECT-2026-012` through `DEFECT-2026-015` (`0` new migrations/tables, `5 / 24` runtime SBOM preserved, `112/112` tests @ `90.15%` branch coverage).
  - `sql/migrations/0013_tenant_sop_predicates.sql` — Implemented (`v0.2.0`) `DEFECT-2026-016` (temporal `rate_schedule`, boundary shift splitting across rate-schedule and explicitly linked superseding signed agreements, `engagement:salaried`/`subcontractor` realization routing, `clause_role` enforcement), `DEFECT-2026-017` (active verified internal waiver precedence in `GL004`, monthly vs `AGREEMENT_TERM` `PREPAID_BLOCK` pool exhaustion, opt-in Column `B1` covered-delivery salaried valuation with `B2` goodwill strictly excluded from `3x`), and Migration `0013` Declarative SOP-SAVEPOINT Engine (`graphlode.tenant_sop_predicates` with `FORCE RLS`, `DRAFT -> SDM_SIGNED_OFF -> REVOKED` hash-bound lifecycle, closed PL/pgSQL AST interpreter with zero dynamic `EXECUTE`, sub-millisecond `GL010` `SopPolicyViolationError`, `/rpc/v1/onboarding/sop_predicates*`, Screen B SOP approval UI, and `/rpc/v1/context/retrieve`; `5 / 24` runtime SBOM preserved).

## 2. Canonical Empirical Validation Artifacts & Strategic Roadmap (`founder/` — v4.2 / v4.3)
- `founder/roadmap.md` — Active `v0.1.3` -> `v0.3.0+` Product, Sovereignty & Commercial Roadmap (Option A `v0.1.4` Workbench UI polish, Sprint 2 real-data PoVs, `v0.2.0` leak-proof customer-hosted `DFSDT` QLoRA + opt-in MCP sidecar plugin bus, `v0.3.0` SOC 2 Type I / ISO 27001 technical closures & Phase-1B HaloPSA expansion).
- `founder/CONTEXT.md` & `founder/idea.md` — Scrubbed v4.2 business context and product definition.
- `founder/board.md` & `founder/board/{brief.md, monopoly.md, offers.md, product.md}` — Post-empirical Board evaluation (`7.7/10`, `8/8/7`, 7-gate checklist).
- `founder/competitors.md` & `founder/competitors.csv` — Bottom-up GCC/ANZ/UK External-Odoo vs. HaloPSA market verification & competitor teardown.
- `founder/customer.json`, `founder/pitch.md`, `founder/pitch-v1.md` — Phase-1A External-Odoo + CISO buyer personas and Charter pitch.
- `founder/panel/results.md` (mirrored at `founder/results.md`), `founder/panel/{panel.json, personas.json, results.json, briefs/}` — 100-buyer v4.2 panel (`98/100` buy; `20/20` CISOs), plus archived 20-buyer v4.1 baseline (`founder/results_quick20_v4_1.md`).
- `founder/pricing.md` & `founder/pricing-curve.md` — 100-buyer Van Westendorp (`A$2,008.50–A$7,510.79`) & `A$5,000/mo` BYO-VPC revenue optimization.
- `founder/offer.md` — *The Sovereign Zero-Trust AYCE Margin & SLA Recovery Charter*.
- `founder/cfo.md`, `founder/cfo-sources.md`, `founder/numbers.json` — Bottom-up unit economics (`76.5%` contribution, `7`-MSP break-even, `A$112,124` Month-6 trough).

## 3. Historical Snapshots (`docs/archive/v4_0/` — Do Not Reference in Active Specs)
- `docs/archive/v4_0/graphlode_master_context_technical_moat_v4_0.md`
- `docs/archive/v4_0/graphlode_sovereign_technical_stack_methodology_specification_v4_0.md`
- `docs/archive/v4_0/idea_v4_0.md`
- `docs/archive/v4_0/brief_v4_0.md`