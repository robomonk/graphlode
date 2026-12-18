# Graphlode Repository SITEMAP

Maintained automatically during Elephant-Goldfish Model (`EGM`) drafting and drift reviews.

## 1. Active Engineering, Operations & Scope Governance (`v4.4` / `v0.2.1`)
- [README.md](./README.md) — Day-1 Quickstart (`archive-pov` & `private-vlan`), architecture overview, `GL001`–`GL010` constraint matrix, domain glossary, and dual-versioning guide.
- [AGENTS.md](./AGENTS.md) — Immutable repository engineering laws (`v4.4`): `<25` (`7 / 24`) hash-pinned permissive SBOM with codified narrow `psycopg*` (`LGPL-3.0-only`) carve-out, ratified `7` `graphlode` + `7` `graphlode_ops` tables, PostgreSQL `SAVEPOINT`, `FORCE RLS`, parameterized AGE isolation, `private-vlan`/`archive-pov` profiles, and `mail.mt_note` non-leakage.
- [docs/PRODUCT_INVARIANTS.md](./docs/PRODUCT_INVARIANTS.md) — Frozen Elephant scope, YAGNI cut-list, ratified `7` core tables + `GL001`–`GL010`, and `ESC-02` covered-delivery memo segregation.
- [docs/OPERATIONS.md](./docs/OPERATIONS.md) — Production install (`docker-compose.private-vlan.override.yml.example`), RBAC/session auth, upgrades (`graphlode-migrate`), atomic `--snapshot`/`--restore` DR runbook, secret rotation, `worker-vlan`, dead-letter triage, Zero-SSH tenant offboarding, and Customer Shared-Responsibility (`CUEC`) matrix.
- [docs/milestone_report_master_memory_v0_2_0.md](./docs/milestone_report_master_memory_v0_2_0.md) — Active `v0.2.1` Elephant Master Handoff Memory covering shipped `v0.1.4` -> `v0.2.0` -> `v0.2.1` and locked `v0.2.2` UI / `v0.3.0` DFSDT QLoRA + Opt-In MCP Sidecar / `v0.3.x`+ SOC 2 roadmap commitments.
- [docs/milestone_report_master_memory_v0_1_3.md](./docs/milestone_report_master_memory_v0_1_3.md) — Historical `v0.1.3` Master Handoff Memory (`219d500`, `12` SQL migrations, `107/107` tests @ `90.08%`).
- [docs/milestone_report_master_memory_v0_1_0.md](./docs/milestone_report_master_memory_v0_1_0.md) — Historical `v0.1.0` Milestone Report (`69d4b81`, Modules `01–05`).
- [docs/multi_enclave_foundry_proving_ground.md](./docs/multi_enclave_foundry_proving_ground.md) — Active Four-Enclave Clean-Room Operational Architecture (`Enclaves A/B/C/D`), Double-Blind Buyer PoV Protocol, Open-Weight Distillation & 5-Arm Ablation Proving Ground.
- [docs/designs/SITEMAP.md](./docs/designs/SITEMAP.md) — EGM technical design specifications (`01`–`10`):
  - [docs/designs/01_substrate_and_ledger.md](./docs/designs/01_substrate_and_ledger.md) (+ [concepts brief](./docs/designs/01_substrate_and_ledger_concepts_brief.md)) — Sovereign PostgreSQL 17 Substrate & Double-Entry Conservation Ledger (amended in `v0.2.1` by Spec `10`).
  - [docs/designs/02_savepoint_sandbox_and_undo.md](./docs/designs/02_savepoint_sandbox_and_undo.md) (+ [concepts brief](./docs/designs/02_savepoint_sandbox_and_undo_concepts_brief.md)) — Speculative Savepoint Sandbox, Cumulative 50-Ticket Probe, 60-Second Undo & `mail.mt_note` Outbox (amended in `v0.2.1` by Spec `10`).
  - [docs/designs/03_odoo_adapter_and_scrubber.md](./docs/designs/03_odoo_adapter_and_scrubber.md) (+ [concepts brief](./docs/designs/03_odoo_adapter_and_scrubber_concepts_brief.md)) — External-Odoo & Archive Adapters, Bilingual MSA Parser, `graphlode_scrub.py` & 300-Ticket Planted-Oracle Parity (amended in `v0.2.1` by Spec `10`).
  - [docs/designs/04_runtime_egm_and_fast_cards.md](./docs/designs/04_runtime_egm_and_fast_cards.md) (+ [concepts brief](./docs/designs/04_runtime_egm_and_fast_cards_concepts_brief.md)) — Sub-150ms P1/P2 Fast Runbook Cards, Zero-Lock Elephant-Goldfish Runtime, 2-Layer `Harness²` Compiler & `triage_queue` (amended in `v0.2.1` by Spec `10`).
  - [docs/designs/05_workbench_and_dual_scorecard.md](./docs/designs/05_workbench_and_dual_scorecard.md) (+ [concepts brief](./docs/designs/05_workbench_and_dual_scorecard_concepts_brief.md)) — Local SDM Workbench, Dual-Column ROI/QBR Scorecard, Zero-SSH Onboarding & Process Auto-Discovery (amended in `v0.2.1` by Spec `10`).
  - [docs/designs/06_v0_1_1_redteam_hardening.md](./docs/designs/06_v0_1_1_redteam_hardening.md) — `v0.1.1` Enclave C Red-Team Hardening & Board-Gate Remediation (`DEFECT-2026-001`..`004`).
  - [docs/designs/07_v0_1_2_immediate_trigger_and_scrubber_hotfix.md](./docs/designs/07_v0_1_2_immediate_trigger_and_scrubber_hotfix.md) — `v0.1.2` Immediate-Constraint Volatility & HTML Chatter Scrubber Hotfix (`DEFECT-2026-005`..`006`).
  - [docs/designs/08_v0_1_3_enclave_c_intake_hardening.md](./docs/designs/08_v0_1_3_enclave_c_intake_hardening.md) — `v0.1.3` Enclave C Intake & Black-Box Settlement Hardening (`DEFECT-2026-007`..`011`).
  - [docs/designs/09_v0_1_4_enclave_c_parser_waiver_scrubber_hardening.md](./docs/designs/09_v0_1_4_enclave_c_parser_waiver_scrubber_hardening.md) — `v0.1.4` Enclave C Parser, Waiver, Scrubber & Manifest Hardening (`DEFECT-2026-012`..`015`).
  - [docs/designs/10_v0_2_0_sop_savepoint_and_commercial_engine.md](./docs/designs/10_v0_2_0_sop_savepoint_and_commercial_engine.md) — `v0.2.0` Declarative SOP-SAVEPOINT (`tenant_sop_predicates`, `GL010`) & Commercial Engine (`DEFECT-2026-016`..`017`) + `v0.2.1` Security, Concurrency, SQL Modularization (`sql/functions/`), RBAC, `worker-vlan`, and `private-vlan` TLS Hardening.

## 2. Canonical Empirical Validation Artifacts & Strategic Roadmap (`founder/` — v4.2 / v4.4)
- [founder/roadmap.md](./founder/roadmap.md) — Re-baselined `v0.1.4` -> `v0.2.1` -> `v0.4.0` Product, Sovereignty & Commercial Roadmap (`v0.2.2` Workbench UI Polish, Sprint 2 real-data PoVs, `v0.3.0` DFSDT QLoRA + Opt-In MCP Sidecar, `v0.3.x`/`v0.4.0` Enterprise OIDC/SOC 2 Type I & HaloPSA).
- [founder/CONTEXT.md](./founder/CONTEXT.md) & [founder/idea.md](./founder/idea.md) — Scrubbed v4.2 business context and product definition.
- [founder/board.md](./founder/board.md) & `founder/board/{brief.md, monopoly.md, offers.md, product.md}` — Post-empirical Board evaluation (`7.7/10`, `8/8/7`, 7-gate checklist).
- [founder/competitors.md](./founder/competitors.md) & [founder/competitors.csv](./founder/competitors.csv) — Bottom-up GCC/ANZ/UK External-Odoo vs. HaloPSA market verification & competitor teardown.
- [founder/customer.json](./founder/customer.json), [founder/pitch.md](./founder/pitch.md), [founder/pitch-v1.md](./founder/pitch-v1.md) — Phase-1A External-Odoo + CISO buyer personas and Charter pitch.
- [founder/panel/results.md](./founder/panel/results.md) (mirrored at [founder/results.md](./founder/results.md)) — 100-buyer v4.2 panel (`98/100` buy; `20/20` CISOs), plus archived 20-buyer v4.1 baseline ([founder/results_quick20_v4_1.md](./founder/results_quick20_v4_1.md)).
- [founder/pricing.md](./founder/pricing.md) & [founder/pricing-curve.md](./founder/pricing-curve.md) — 100-buyer Van Westendorp (`A$2,008.50–A$7,510.79`) & `A$5,000/mo` BYO-VPC revenue optimization.
- [founder/offer.md](./founder/offer.md) — *The Sovereign Zero-Trust AYCE Margin & SLA Recovery Charter*.
- [founder/cfo.md](./founder/cfo.md), [founder/cfo-sources.md](./founder/cfo-sources.md), [founder/numbers.json](./founder/numbers.json) — Bottom-up unit economics (`76.5%` contribution, `7`-MSP break-even, `A$112,124` Month-6 trough).

## 3. Historical Snapshots (`docs/archive/v4_0/` — Do Not Reference in Active Specs)
- `docs/archive/v4_0/graphlode_master_context_technical_moat_v4_0.md`
- `docs/archive/v4_0/graphlode_sovereign_technical_stack_methodology_specification_v4_0.md`
- `docs/archive/v4_0/idea_v4_0.md`
- `docs/archive/v4_0/brief_v4_0.md`
