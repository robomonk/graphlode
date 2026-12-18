# Graphlode Repository SITEMAP

Maintained automatically during Elephant-Goldfish Model (`EGM`) drafting and drift reviews.

## 1. Active Engineering, Operations & Scope Governance (`v5.0` / `v2.0` Company Brain + Frozen `v0.2.1`)
- [README.md](./README.md) — Day-1 Quickstart (`archive-pov` & `private-vlan`), architecture overview, `GL001`–`GL010` constraint matrix, domain glossary, and dual-versioning guide.
- [AGENTS.md](./AGENTS.md) — Immutable repository engineering laws (`v5.0`): `<25` (`7 / 24`) hash-pinned permissive SBOM with codified narrow `psycopg*` (`LGPL-3.0-only`) carve-out, additive `graphlode_brain` Two-Tier Hybrid Graph (`ESC-08`), Customer Validation Sign-Off Gate (`ESC-09`), Two-Speed Learning & Quarterly Certification Gate (`ESC-10`), Opt-In Connector Sidecars (`ESC-11`), `FORCE RLS`, parameterized AGE isolation, `private-vlan`/`archive-pov` profiles, and `mail.mt_note` non-leakage.
- [docs/PRODUCT_INVARIANTS.md](./docs/PRODUCT_INVARIANTS.md) — Active `v5.0` Elephant scope, YAGNI freeze, Two-Loop commercial invariants, and ratified Module `01`–`11` lineage.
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
  - [docs/designs/11_v2_0_company_brain_platform.md](./docs/designs/11_v2_0_company_brain_platform.md) — `v2.0` Sovereign Company Brain Platform (`v5.0` / `ESC-08`–`ESC-11`): additive `graphlode_brain` Two-Tier Hybrid Graph, Front-Door Process & Policy Miner (4 conflict/quality detectors), Customer Validation Workbench (`Screen D`), Connector #1 (Odoo 19), `strip_thinking_for_user()`, and Quarterly Model Certification Harness.

## 2. Canonical Empirical Validation Artifacts & Strategic Roadmap (`founder/` — `v5.0` Company Brain Pivot)
- [founder/CONTEXT.md](./founder/CONTEXT.md) — `v5.0` Sovereign Executable Company Brain strategy, Two-Loop Fast/Slow model, `tau-bench` (`3,650` eps) + `CRMArena-Pro` (`660` blind tasks) empirical evidence.
- [founder/roadmap.md](./founder/roadmap.md) — `v5.0` Sequenced Execution Roadmap (Phase 1B complete -> `v2.0` Core Platform -> 14-Day Paid Diagnostics -> Core + Quarterly Model Evolution Upsell).
- [founder/idea.md](./founder/idea.md), [founder/offer.md](./founder/offer.md), [founder/pricing.md](./founder/pricing.md), [founder/cfo.md](./founder/cfo.md), [founder/business-plan.md](./founder/business-plan.md), [founder/one-pager.md](./founder/one-pager.md), [founder/board.md](./founder/board.md), [founder/competitors.md](./founder/competitors.md), [founder/launch.md](./founder/launch.md), [founder/marketing.md](./founder/marketing.md), [founder/ops.md](./founder/ops.md) — Active `v5.0` commercial & board validation pack.

## 3. Historical Snapshots (`docs/archive/` — Do Not Reference in Active Specs)
- `docs/archive/v4_2_founder/` — Archived pre-pivot `v4.2` MSP/External-Odoo-only founder pack (`100`-buyer panel, AYCE billing charter).
- `docs/archive/v4_0/graphlode_master_context_technical_moat_v4_0.md`
- `docs/archive/v4_0/graphlode_sovereign_technical_stack_methodology_specification_v4_0.md`
- `docs/archive/v4_0/idea_v4_0.md`
- `docs/archive/v4_0/brief_v4_0.md`
