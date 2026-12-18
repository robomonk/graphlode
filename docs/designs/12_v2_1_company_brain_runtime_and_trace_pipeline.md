# Design Spec 12 — `v2.1.0` Company Brain Runtime, Multi-Level SOP Trace Tags & Offline Slow-Loop Training Pipeline

- **Status:** Implemented & Verified (`v2.1.0`, additive on top of ratified `v2.0.0` Spec `11`)
- **Governing Laws:** `AGENTS.md` (`v5.0`, `ESC-01`–`ESC-11`), `docs/PRODUCT_INVARIANTS.md` (`v5.0`)
- **SBOM & Schema Impact:** `0` new runtime packages (`7 / 24` hash-pinned ceiling preserved); `0` new SQL migrations (`0001`–`0015` + `7` `sql/functions/` modules unchanged); all training/ablation runners live strictly outside `packages = ["graphlode"]` and shipped customer Docker images (`ESC-10`).

---

## 1. Purpose & Gaps Closed from `graphlode-spike-v2`

`v2.0.0` shipped the additive Two-Tier Hybrid Graph (`graphlode_brain`), Front-Door Process & Policy Miner, closed-AST `<5 ms` PostgreSQL `SAVEPOINT` evaluator, Screen D Customer Validation Workbench, zero-I/O `odoo_projector.py`, and offline `scripts/evals/certify.py`. Three operational seams remained between the `graphlode-spike-v2` research findings and the production platform:

1. **Multi-Level SOP Trace Tags & Governed Runtime Execution (`graphlode/brain/runtime.py`, `api.py`, `models.py`):**
   - Mined `process_maps` were stored and signable in `v2.0.0`, but lacked live execution RPCs (`POST /rpc/v1/brain/route`, `POST /rpc/v1/brain/recommend`, `POST /rpc/v1/brain/mine_and_backtest`).
   - `SAVEPOINT` verifications did not yet stamp structured **Multi-Level SOP Trace Tags** (`LEVEL_1_POLICY_DOC`, `LEVEL_2_EMPIRICAL_RECONCILED`, `LEVEL_3_PROCESS_HANDOFF`) into `TrajectorySink` JSONL traces for downstream Slow-Loop distillation and certification.
   - Parent-opportunity unstructured exception evidence (e.g., emails or call transcripts attached via `FOR_OPPORTUNITY` / agreement edges) was not yet surfaced automatically during governed recommendation flows.
2. **Offline Slow-Loop Student Training & Reproducible Ablation Suite (`scripts/training/`, `scripts/evals/`):**
   - The `AM-Distill` 3-gate hygiene filter, failed-`<TRY>` `-100` SFT loss masking, `DFSDT` vs. Golden SFT dataset builder, deterministic `GRPO` sequential milestone reward + Schulman `k3` KL trainer, and full 16-arm GPU spike reproduction harness remained isolated in `~/graphlode-spike-v2`.
   - `v2.1.0` migrates all of these strictly into `scripts/training/` and `scripts/evals/` (excluded from the shipped Core wheel & Docker images per `ESC-10`) and bridges production `TrajectorySink` rows directly into `hygiene_filter.py` and `build_datasets.py`.
3. **Product Pivot UX & Automatic Odoo Projection (`graphlode/adapters/ingestion.py`, `graphlode/workbench/`):**
   - `IngestionCoordinator.ingest_bundle()` now automatically invokes `ingest_odoo_bundle_into_brain()` (`project_to_brain: bool = True` default) so every ingested Odoo / Archive bundle populates `graphlode_brain` out of the box.
   - Local Workbench pivots primary branding, navigation, and Directory CTAs to **Graphlode Company Brain** (`Screen D` first; legacy `v0.2.1` MSP screens preserved backward-compatibly under `Legacy:` tabs) and adds standalone printable **Sovereign Process Diagnostic Report** exports (`GET /workbench/tenants/{tenant_id}/brain/diagnostic_report.{html,md}` with zero-JS `QBR_EXPORT_HTML_CSP` / sandboxed CSP).

---

## 2. Multi-Level SOP Trace-Tag Contract

Every `POST /rpc/v1/brain/verify` and `POST /rpc/v1/brain/recommend` call computes a deterministic `BrainTraceTags` payload (`graphlode/brain/models.py`):

| SOP Level Tag | Meaning & Provenance Source |
| :--- | :--- |
| `LEVEL_1_POLICY_DOC` | Policy predicates mined directly from formal policy/KB/contract documents (`tiered_cap`, `approval_gate`, `waiver_policy`, `access_scope_check`, `collection_requires`, `collection_forbids_pair`, `collection_qty_cap`). |
| `LEVEL_2_EMPIRICAL_RECONCILED` | Rules carrying `PROSE_VS_DATA_CONFLICT` reconciliation or `HIGH_HISTORICAL_DRIFT` empirical adjustment verified through historical `SAVEPOINT` backtesting. |
| `LEVEL_3_PROCESS_HANDOFF` | Operational routing and transition rules mined from ERP/CRM handoff logs (`STAGE_WORKFLOW`, `HANDOFF_ROUTING`, `APPROVAL_CHAIN`, `workflow_stage_check`). |

- Each `BrainTraceTags` object carries `rule_tags`, `violation_codes`, `sop_levels`, `process_id`, `candidate_action`, `waiver_applied`, `think_stripped`, and `policy_fingerprint_sha256` (a 64-hex SHA-256 hash over the active sorted `(rule_id, status, updated_at)` snapshot).
- When `record_trajectory=True` (default on `/rpc/v1/brain/recommend`, opt-in on `/rpc/v1/brain/verify`), `record_brain_trajectory()` persists a `TrajectoryRecord` via existing `TrajectorySink` (`graphlode/sandbox/trajectory.py`) with `trace_tags` embedded inside `proposed_action` and `savepoint_error` while **never** writing private `<think>` text into user-facing outputs (`strip_thinking_for_user()` fail-closed).

---

## 3. Company Brain Runtime APIs (`graphlode/brain/runtime.py`, `api.py`)

All routes below authenticate with `X-Graphlode-Internal-Token` (strictly isolated from `GRAPHLODE_INGEST_SIDECAR_TOKEN`, which remains scoped exclusively to `POST /rpc/v1/brain/ingest`):

1. **`POST /rpc/v1/brain/mine_and_backtest`:** Triggers `mine_and_backtest_company_brain()` on demand (`run_backtest`, `include_draft_in_backtest`) strictly into `DRAFT` (`GL010`).
2. **`POST /rpc/v1/brain/route`:** Executes mined `process_maps` (`mode`: `"stage"`, `"lead"`, or `"case"`; `include_draft=False` fail-closed default) to return deterministic recommended stage/owner/queue, `confidence`, `sop_levels=["LEVEL_3_PROCESS_HANDOFF"]`, and audit provenance.
3. **`POST /rpc/v1/brain/recommend`:** Runs the full governed Company Brain loop:
   - Fetches bounded Tier-2 evidence via `retrieve_evidence_docs()` + parent-opportunity unstructured waiver candidates via `find_unstructured_waiver_evidence()` (traversing `FOR_OPPORTUNITY` / `WORK_EVENT_FOR_AGREEMENT` edges, fail-closed `is_internal_only` scoping);
   - Optionally queries `VllmInferenceClient.chat_text()` (stripping `<think>` / `reasoning_content` via `strip_thinking_for_user()`);
   - Executes live `<5 ms` rolled-back `verify_payload_savepoint()` on `candidate_payload`;
   - Optionally runs `route_from_process_map()` if `route_mode` is provided;
   - Emits `BrainTraceTags` and logs a `TrajectoryRecord` to `TrajectorySink` when configured.

---

## 4. Offline Slow-Loop Student Training & Ablation Suite (`scripts/`)

Strictly excluded from `pyproject.toml` `[tool.hatch.build.targets.wheel]` and `docker/app/Dockerfile` (`ESC-10`):

- **`scripts/training/hygiene_filter.py`:** `AM-Distill` 3-gate quality filter supporting both `tau-bench` trajectories and production `TrajectorySink` JSONL via `convert_brain_trajectories_to_training_rows()` (Gate 1: verified pass & clean termination; Gate 2: loop/degeneracy & length ceilings; Gate 3: per-`rule_tag` balanced sampling).
- **`scripts/training/sft_masking.py`:** ChatML assistant-turn loss masking with failed-`<TRY>` `-100` masking + `Qwen3` per-user-turn `<think>`-preserving segmentation.
- **`scripts/training/build_datasets.py`:** Disjoint Arm 3a (Golden SFT) vs. Arm 3b (`DFSDT` Recovery Distillation preserving `rule_tags` & `sop_levels`) builder with strict `split == "train"` leakage guard.
- **`scripts/training/grpo_core.py` & `train_grpo.py` / `train_qlora.py`:** Deterministic sequential milestone RLKD scoring (`retail`, `airline`, `company_brain`), anti-reward-hacking dominance, group advantage normalization, Schulman `k3` KL penalty, and `--dry-run-cpu` verification.
- **`scripts/evals/run_cpu_ablations.py`:** End-to-end CPU ablation suite proving prose-vs-data reconciliation, waiver authority governance, fail-closed privacy (`is_internal_only`), `DRAFT` vs. `CUSTOMER_APPROVED` enforcement, live `route_from_process_map()` execution, Odoo auto-projection, and the complete trace-tag → student-training pipeline against external `CRMArena-Pro` fixtures (never bundled in repo/Docker).
- **`scripts/evals/run_gpu_spike_ablations.py`:** Reproducible `--plan-only` (default) / `--execute` GPU harness staging all `16` prior `tau-bench` GPU spike arms (`3,650` episodes) plus post-training `scripts/evals/certify.py` zero-regression gating when GPU hardware is attached.
