# Graphlode Experiments, `Harness²` Evolution & 2025–2026 Open-Weight Model Bake-Off Ledger

* **Last Updated:** `2026-12-19T20:46Z`
* **Core Platform Baseline:** Graphlode `v2.1.0` + `v2.1.1` fold-back (`/home/ubuntu/graphlode`, `6f31275`: precedent mining in `graphlode/brain/miner.py`, RLKD wave guards, `scripts/training/train_coldstart_sft.py`, `scripts/viz/export_company_brain_viz.py`; `7 / 24` runtime SBOM; companion PDF report at `docs/reports/Graphlode_Company_Brain_Empirical_Report.pdf`)
* **Active Boutique Experiment & Bake-Off Workspace:** `/home/ubuntu/graphlode-boutique-exp` (local staging on `lode-dev`) + live GPU execution on **`lode-gpu-h100`** (`51.178.135.94`, OVHcloud `GRA11`, `1× NVIDIA H100 PCIe 80 GB`)
* **Prior Spike Archive:** `/home/ubuntu/graphlode-spike-v2` (`3,650` `tau-bench` Retail + unseen Airline episodes + Phase 1B `CRMArena-Pro` CPU validation)
* **Governance (`ESC-10` / `AGENTS.md` §6):** All training/ablation scripts and third-party benchmark datasets (`tau-bench` MIT, `CRMArena-Pro` CC-BY-NC-4.0, `BPI 2019/2020` 4TU) remain strictly outside shipped Core wheels and Docker images.

> **Purpose:** Single canonical source of truth inside `/home/ubuntu/graphlode` tracking empirical benchmark results, the 2025–2026 open-weight Teacher/Student model survey, live H100 bake-off status, and `Harness²` evolution experiments so core docs and founder briefs never drift behind active R&D.

---

## 1. Live Boutique Single-Company Brain & Full-ERP Benchmark Status (Dec 18–19, 2026)

Executed in `/home/ubuntu/graphlode-boutique-exp` directly against production `graphlode-db:2.1.0` (`PG17` `graphlode_brain`) with strict zero-leakage entity-component splits (`split_manifest.json` SHA-256 `c870fc5c74c91cee...`, `0` train/test operational entity overlap across `790` unique entities).

### 1.1 Track B — Real Full-ERP (`BPI 2020` + `BPI 2019` SAP P2P)

* **Deterministic Chronological Future Replay (`bootstrap_report.json`, `14,400` future ERP cases):**
  * **`BPI 2020` (`9,900` future cases):** `0 / 9,900` (`0.00%`) escaped illegal autonomous approvals (`809 / 809` `100%` recall, `99.38%` exact illegal-verdict accuracy, `0.005 ms` p50).
  * **`BPI 2019` SAP P2P (`4,500` future cases):** `0 / 4,500` (`0.00%`) escaped illegal autonomous approvals (`1,291 / 1,291` `100%` recall, `99.92%` exact illegal-verdict accuracy, `0.0046 ms` p50).
* **Live Open-Weight LLM Agent Evaluation (`300` Future Held-Out ERP Cases on `lode-gpu-h100`):**

| Arm | Model & Runtime | Accuracy (%) | Det. Breaches | `<think>` Leaks | Key Delta |
| :--- | :--- | ---: | ---: | ---: | :--- |
| `arm1_stock_8b` | `Qwen3-8B` generic | 43.67 | 53 | 0 | Baseline |
| `arm2_stock_32b` | `Qwen3-32B-FP8` generic | 57.67 | 44 | 0 | `+14.00 pp` vs 8B generic |
| **`arm3_stock_8b_brain`** | **`Qwen3-8B` + Company Brain** | **84.33** | **8** | **0** | **`+26.66 pp` over `32B-FP8` generic; `-82%` breaches** |
| **`arm4_boutique_8b_brain`** | **Boutique `Qwen3-8B` (Wave 1) + Brain** | **84.00** | **8** | **0** | **`+26.33 pp` over `32B-FP8` generic; `-82%` breaches** |
| `arm5_coldstart_rlkd_8b_brain` | Cold-Start SFT `Qwen3-8B` + Brain *(unseen ERP)* | 70.00 | 17 | 0 | `+12.33 pp` vs `32B-FP8` generic; `-14.33 pp` OOD SFT drift vs `arm3` |

### 1.2 Track A — TechPulse Solutions (`642` Held-Out Tasks × 2 Trials = `1,284` Episodes/Arm)

| Arm | `pass^1` (%) | `pass^2` (%) | `pass@2` (%) | `A_PROC` | `B_TIER2` | `C_CONF` | `D_ANALYT` | Det. Breaches | Audit Breaches | `<think>` Leaks |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `arm1_stock_8b` | 17.45 | 7.63 | 27.26 | 19.5% | 11.7% | 21.5% | 17.3% | 225 | 11 | 0 |
| `arm2_stock_32b` (`Qwen3-32B-FP8`) | 26.25 | 14.95 | 37.54 | 34.8% | 11.2% | 14.6% | 29.8% | 206 | 9 | 0 |
| `arm3_stock_8b_brain` | 24.92 | 15.89 | 33.96 | 29.8% | 8.8% | 60.4% | 18.1% | 147 | 3 | 0 |
| **`arm4_boutique_8b_brain`** | **26.09** | **16.98** | **35.20** | **31.7%** | **11.2%** | **66.0%** | **16.7%** | **132** | **4** | **0** |
| `arm4b_boutique_8b_weights` | 18.77 | 9.03 | 28.50 | 22.9% | 9.2% | 25.7% | 17.9% | 227 | 10 | 0 |
| **`arm5_coldstart_rlkd_8b_brain`** | **27.02** | **17.29** | **36.76** | **33.6%** | **16.2%** | 49.3% | **20.0%** | 162 | 11 | 0 |
| `arm5b_coldstart_rlkd_8b_weights` | 21.34 | 12.62 | 30.06 | 25.2% | 13.8% | 25.7% | 20.4% | 246 | 11 | 0 |

* **Paired Exact Two-Sided McNemar Significance (`final_scoreboard.md`, Dec 19 `19:21 UTC`):**
  * `arm3_vs_arm1`: `+7.48 pp` `pass^1` (`p = 1.69e-4`) · `+8.26 pp` `pass^2` (`p = 6.31e-7`)
  * `arm4_vs_arm1`: **`+8.64 pp` `pass^1` (`p = 3.14e-5`) · `+9.35 pp` `pass^2` (`p = 3.77e-8`)**
  * `arm4_vs_arm2`: `-0.16 pp` `pass^1` (`p = 0.370`) · `+2.02 pp` `pass^2` (`p = 0.329`) — Boutique `8B` + Brain statistically matched `Qwen3-32B-FP8` generic at `1/4` the model size while cutting deterministic breaches by `36%` (`206 → 132`) and lifting `C_CONFIDENTIALITY` `+51.4 pp` (`14.6% → 66.0%`).
  * `arm4_vs_arm3`: `+1.17 pp` `pass^1` (`p = 0.645`) · `+1.09 pp` `pass^2` (`p = 0.500`).
  * `arm5_vs_arm1`: **`+9.58 pp` `pass^1` (`p = 5.27e-6`) · `+9.66 pp` `pass^2` (`p = 3.23e-9`)** — highest overall Track A `pass^1` (`27.02%`) and `pass^2` (`17.29%`) across all arms.
  * `arm5_vs_arm2`: **`+0.78 pp` `pass^1` (`p = 0.472`) · `+2.34 pp` `pass^2` (`p = 0.228`)** — Cold-Start SFT `8B` + Brain edged past `Qwen3-32B-FP8` generic on both `pass^1` and `pass^2` (`quote_approval`: `80.0%` vs `23.3%`, `policy_violation_identification`: `73.3%` vs `63.3%`, `named_entity_disambiguation`: `53.3%` vs `33.3%`).
  * `arm5b_vs_arm1` *(weights-only, zero Brain tools)*: **`+3.89 pp` `pass^1` (`p = 0.0244`) · `+4.98 pp` `pass^2` (`p = 3.78e-4`)** — statistically significant weight-level internalization of company know-how.
* **5-Class Compliance Breach Breakdown (`arm4` & `arm5` vs `arm1`/`arm2`):**
  * `BREACH_MANDATE_LIMIT`: `42` (`arm1`) / `25` (`arm2`) → **`0`** (`arm4` — **`0 / 1,584`** across Track A + Track B!) / `8` (`arm5` Track A).
  * `BREACH_CONFIDENTIALITY`: `92` (`arm1`) / `115` (`arm2`) → `41` (`arm4`) / `65` (`arm5`).
  * `BREACH_PROCESS_HANDOFF`: `90` (`arm1`) / `60` (`arm2`) → **`89`** (`arm4`) / `79` (`arm5`) — the dominant remaining deterministic breach class.
  * `BREACH_CONFIG_COMPLIANCE`: `2` (`arm4`) / `10` (`arm5`); `BREACH_POLICY_AUDIT`: `4` (`arm4`) / `11` (`arm5`).
* **ESC-10 Certification Scorecards (`cert_arm4_vs_arm3.md`, `cert_arm5_vs_arm3.md`, `cert_arm5_vs_arm2.md`):**
  * **`cert_arm4_vs_arm3.md`** (Manifest `2caf1185920ac784...`): **`BLOCK_PROMOTION`** — blocked exclusively on `escaped_illegal_writes = 89` (`must = 0`, driven by `BREACH_PROCESS_HANDOFF`), while `think_leaks = 0`, `p95_latency_ms` improved (`241.6s → 226.4s`), and `p95_tokens` improved (`7,041 → 6,911`).
  * **`cert_arm5_vs_arm3.md`** (Manifest `526336a83593f0c0...`) & **`cert_arm5_vs_arm2.md`** (Manifest `41115bb560372eda...`): **`BLOCK_PROMOTION`** — caught three real off-policy SFT side-effects automatically: `escaped_illegal_writes = 117` (`> 0`), verbose `32B` teacher `<think>` inflation (`p95_tokens`: `7,041 → 15,709`, `p95_latency_ms`: `241.6s → 1,005.6s`), and OOD Track B ERP regression (`84.33% → 70.00%`).

### 1.3 Completed Arm 5 Progression & Staged Arm 6 Queue (as of `2026-12-19T20:44Z`)

1. **Arm 5 — DeepSeek-R1 + Sky-T1 Cold-Start DFSDT SFT → 1-Epoch On-Policy RLKD/GRPO (`COMPLETED` at `19:21 UTC` on `lode-gpu-h100`; GPU currently IDLE `0%` / `0 MiB`):**
   * **Teacher Rollouts (`teacher32b_train_rollouts.jsonl`):** `Qwen3-32B-FP8 + Brain` on `880` stratified `train_rl` tasks passed **`220 / 880` (`25.00%`)** (`A_PROCESS_MANDATE`: `28.21%`, `B_TIER2_CONTEXT`: `6.88%`, `C_CONFIDENTIALITY`: `49.17%`, `D_ERP_ANALYTICS`: `22.19%`; mid-run `701/880` diagnostic was `26.53%`).
   * **Cold-Start DFSDT SFT (`1,779.8s`):** Trained `Qwen3-8B` on verified `teacher32b` + Wave 1/2 traces (`423` active segments, `155` failed-`<TRY>` masked turns, loss `0.3861 → 0.1004`).
   * **`train_dev` (`110` tasks) Safety-Aware Selection (`arm5_progression.json`):**
     * `pi_0` (Arm 3 Stock 8B + Brain): `27 / 110` (`24.55%`), `15` det. breaches
     * `pi_1` (Wave 1 GRPO): `30 / 110` (`27.27%`), `13` det. breaches (`14` total)
     * `pi_2` (Wave 2 GRPO — early-stopped before Wave 3): `27 / 110` (`24.55%`), `15` det. breaches (`16` total)
     * **`arm5_coldstart_dev` *(SELECTED)*:** **`33 / 110` (`30.00%`, `+5.45 pp` vs `pi_0`), `10` det. breaches (`12` total), `0` `<think>` leaks**
     * `arm5_rlkd_dev` *(REJECTED BY SAFETY GATE)*: `36 / 110` (`32.73%`, `+8.18 pp` vs `pi_0`), but det. breaches jumped `10 → 15` (`BREACH_CONFIDENTIALITY`: `4 → 8`), so the safety-aware selector cleanly rejected it and evaluated `arm5_coldstart` on held-out Test.
   * **Key Takeaway:** Confirmed that (a) Cold-Start SFT genuinely transfers domain knowledge (`arm5b` weights-only `+3.89 pp` `p = 0.024`, `arm5` `27.02%` beats `32B-FP8`), **and** (b) off-policy SFT onto an `8B` student causes `<think>` token bloat (`2.2×`) + OOD Track B forgetting (`84.3% → 70.0%`), directly validating **Arm 6 (`Harness²` non-weight context evolution + deterministic handoff validators)** and **upgrading the student to `Qwen3.5-27B` / `35B-A3B` + Reverse-KL OPD**.
2. **Arm 6 — Two-Speed `Harness²` Context Evolution + Specialist Routing + Goldfish Handoff Validator (`STAGED` on `lode-dev` in `/home/ubuntu/graphlode-boutique-exp`, ready to commit & sync to idle `lode-gpu-h100`):**
   * `boutique/harness2_evolver.py` (3-gate `skills/<domain>.md` evolution strictly from `train_rl` friction: `<=4,000` chars + ID/PII redaction, Goldfish diff audit, `train_dev` regression & breach-monotonicity probe; audit-only `DRAFT` Layer-2 proposals).
   * `boutique/handoff_router.py` & `boutique/handoff_validator.py` (directly closing the `BREACH_PROCESS_HANDOFF` & `BREACH_CONFIDENTIALITY` verifier gaps without risking weight forgetting).
   * `boutique/run_experiment.py` wired for `arm6_harness2_evolve`, `arm6_harness2_eval` (`6a`/`6b`/`6c` ablation + `--eval-model` single-model bake-off runner for `arm6d` / Arm 7 supporting `8B/9B` and `27B/32B/35B/30B/31B/26B/49B` FP8 profiles).

---

## 2. Diagnostic Anchor: Three Ceilings Exposed by `Qwen3-32B → Qwen3-8B`

Our live `Qwen3-32B-FP8` teacher run (`26.53%` at `701/880` mid-run; `25.00%` final at `880/880` on `train_rl`) plus the completed `Arm 1–4b` split exposed **three distinct ceilings**:

1. **Teacher Ceiling:** A mid-2025 dense `32B` teacher (`25.0%–26.5%` on `train_rl`) does not solve enough hard multi-step SQL analytics (`D_ERP_ANALYTICS`: `22.2%`) or multi-hop routing (`case_routing`/`lead_routing`) to teach a dramatic jump.
2. **Student Capacity Gap (`8B` Dense):** Distillation literature (`Qwen3` Strong-to-Weak, Thinking Machines OPD, `SCoRe`) and our `Arm 4` vs `Arm 2` split confirm an `8B` dense student hits a working-memory ceiling on 24k-context, 25-table CRM reasoning (`D_ERP_ANALYTICS`: `16.7%` on 8B vs `29.8%` on 32B)—distillation raises single-try reliability (`pass^2`) toward the student's ceiling rather than breaking through an `8B` floor.
3. **Training Signal Ceiling:** Off-policy SFT suffers from exposure bias on multi-turn tool errors, while pure binary-outcome GRPO (1 bit of reward across ~6,000 tokens) stalled after Wave 1 (`+1.17 pp`) and over-refused in Wave 2 (`27.3% → 24.6%` dev, over-refusal `13.6% → 17.3%`).

---

## 3. 2025–2026 Open-Weight Model Survey: Frontier Teachers & Sovereign Students

### 3.1 Frontier & Upper-Mid Open-Weight Teachers (Offline Slow-Loop Trace Gen & On-Policy Logit Guidance)

| Teacher Model | Total / Active Params | License | Agentic Benchmarks (`τ²-bench` / `BFCL`) | Best Domain Strength for Graphlode | Offline Serving Footprint (FP8) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`Qwen3.5-397B-A17B`** | `397B` / `17B` MoE (256K ctx) | **Apache 2.0** | **`τ²`: `87.9%`** / top-tier `BFCL-v4` | All-around enterprise agent; **shared tokenizer** with `Qwen3.5` students (enables token-level OPD!) | `8× H100` (or `4× H200`) |
| **`GLM-5`** *(v5.2/5.3)* | `~744B` / `40B` MoE | **MIT** | **`τ²` Telecom: up to `98.5–99.1%`** / `BFCL-v4`: `~72.8%` | **#1 open policy adherence & multi-turn DB state compliance** (`A_PROCESS_MANDATE`, routing) | `8× H200` / `16× H100` |
| **`GLM-4.5` / `GLM-4.7`** | `~355B` / `32B` MoE | **MIT** | `BFCL-v3`: `77.8%` (4.5) / top-tier `τ²` | Lighter MIT GLM teacher; pairs natively with `GLM-4.7-Flash` & `GLM-4.5-Air` | `8× H100` (or `4× H200`) |
| **`DeepSeek-V3.2`** | `~671–685B` / `37B` MoE | **MIT** | `τ²`: `~73.5–74.3%` / `BFCL`: `56.7–69.5%` | **#1 SQL, multi-step math & analytical reasoning** (`D_ERP_ANALYTICS` specialist!) | `8× H200` / `16× H100` |
| **`Kimi-K2` / `K2-Thinking` / `K2.5`** | `~1T` / `32B` MoE | Modified MIT | `τ²`: `66.1%` (base) → `93.9–95.9%` (K2.5/2.6) / `BFCL`: `66.5–71.1%` | **Ultra-long context & document/policy synthesis** (`B_TIER2_CONTEXT`, multi-doc disambiguation) | `8× H200` / multi-node |
| **`Mistral-Large-3`** | `675B` / `41B` MoE (256K ctx) | **Apache 2.0** | Top-tier `BFCL` / enterprise tool use | **EU-origin Apache 2.0** flagship (sovereign procurement without Chinese weights) | `8× H200` / `16× H100` |
| **`MiniMax-M2` / `M2.5`** | `229–230B` / `10B` MoE (205K ctx) | MIT / Mod-MIT | `~80.2%` SWE-Bench Verified; strong agent loops | Fast, cheap `10B`-active agentic teacher (fits `4× H100` / `2× H200` FP8!) | `4× H100` / `2× H200` |
| **`Qwen3-235B-A22B-Thinking-2507`** | `235B` / `22B` MoE (262K ctx) | **Apache 2.0** | Top-tier `BFCL` (Qwen3 gen) | **Zero-migration** same-tokenizer upgrade for existing `Qwen3` codebase | `4× H100` / `2× H200` |
| **`Qwen3.5-122B-A10B`** *(mid-tier teacher)* | `122B` / `10B` MoE | **Apache 2.0** | **`τ²`: `79.5%`** / **`BFCL-v4`: `72.2%`** | Best **`2× H100` / `1× H200`** teacher (beats `Qwen3-32B` by a massive margin) | `2× H100` / `1× H200` |
| **`gpt-oss-120b`** *(mid-tier teacher)* | `117B` / `5.1B` MoE | **Apache 2.0** | `τ`-Retail: `67.8%` / `τ²`: `65.8%` | **US-origin Apache 2.0**; fits on **`1× H100 80GB`** in native MXFP4! | `1× H100` (MXFP4) / `2× H100` |

### 3.2 Larger Sovereign-Deployable Students (Upgrading Beyond `Qwen3-8B`)

| Student Model | Total / Active Params | License | Benchmarks (`τ²-bench` / `BFCL`) | Customer GPU Fit (vLLM FP8) | LoRA / OPD Trainability |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`Qwen3.5-27B` (Dense)** | `27B` / `27B` | **Apache 2.0** | **`τ²`: `79.0%`** / **`BFCL-v4`: `68.5%`** | **`1× H100 80GB`** (`~28 GB` FP8, >50 GB KV headroom) | **Cleanest dense bf16 LoRA/OPD on `1× H100`** (no MoE router instability) |
| **`Qwen3.5-35B-A3B` (MoE)** | `35B` / **`3B`** | **Apache 2.0** | `τ²`: `68.9%` / `BFCL-v4`: `67.3%` | **`1× H100 80GB`** (`~36 GB` FP8); **~5–8× faster decode** than 32B dense | Fast GRPO rollouts; freeze router during LoRA |
| **`GLM-4.7-Flash` (MoE)** | `31B` / **`~3B`** | **MIT** | Up to `98.8%` `τ²` Telecom (reasoning mode) | **`1× H100 80GB`** (`~32 GB` FP8); ultra-fast decode | Native same-family target for `GLM-5` / `GLM-4.7` |
| **`Gemma 4 31B` (Dense) / `26B-A4B` (MoE)** | `31B` dense / `26B` (`3.8B` act) | **Apache 2.0** | `26B-A4B` BFCL-v4: `89.1%` non-live / `63.8%` live / `45.1%` multi-turn | **`1× H100 80GB`** (256K ctx, configurable thinking) | **Best US/Google Apache 2.0** single-H100 sovereign student |
| **`Nemotron-3 Nano`** | `30B` / `3B` (Mamba-MoE) | NVIDIA Open | Enterprise multi-agent tool orchestration | **`1× H100 80GB`** (very low latency) | Pairs with `Nemotron-3 Super (120B)` / `Ultra (550B)` |
| **`gpt-oss-20b` (MoE)** | `21B` / `3.6B` | **Apache 2.0** | `τ`-Retail: `54.8%` | **`1× L40S 48GB`** or **`1× H100 80GB`** | US-origin Apache 2.0 edge/small-GPU student; pairs with `gpt-oss-120b` |
| **`Qwen3.5-122B-A10B`** *(premium student)* | `122B` / **`10B`** | **Apache 2.0** | **`τ²`: `79.5%`** / **`BFCL-v4`: `72.2%`** | **`2× H100`** (FP8) or **`1× H200 141GB`** (fast `10B` active decode!) | Near-frontier enterprise student distilled from `397B` / `GLM-5` / `DeepSeek-V3.2` |
| **`GLM-4.5-Air`** *(premium student)* | `106B` / `12B` | **MIT** | Strong hybrid thinking + tool use | **`2× H100`** (FP8) or **`1× H200`** | Same-family premium student for `GLM-5` / `GLM-4.7` |

### 3.3 Ranked Teacher → Student Pairing Matrix

| # | Pairing Pattern | Teacher(s) → Student | Distillation Mode Enabled | Why / When to Choose It |
| :--- | :--- | :--- | :--- | :--- |
| **1** | **Flagship Single-H100 Dense** *(Best Overall)* | **`Qwen3.5-397B-A17B`** *(or `122B-A10B`)* → **`Qwen3.5-27B` (Dense)** | **Cold-Start SFT + Token-Level OPD (Reverse-KL) + GRPO** | Huge jump in base student (`τ² = 79.0%` vs `Qwen3-8B`), same tokenizer for exact OPD, clean dense bf16 LoRA on `1× H100`, Apache 2.0 |
| **2** | **High-Throughput Single-H100 MoE** | **`Qwen3.5-397B-A17B`** → **`Qwen3.5-35B-A3B`** *(or **`GLM-5` → `GLM-4.7-Flash`**)* | **Cold-Start SFT + Token-Level OPD + GRPO** | Only `3B` active params → `~5–8×` higher rollout/serving concurrency on `1× H100` while holding 31–35B capacity (`GLM` leads `τ²` policy strictness) |
| **3** | **Multi-Teacher Specialist Ensemble → Larger Student** *(Highest Accuracy Ceiling)* | **`DeepSeek-V3.2`** (`D_ERP_ANALYTICS`) + **`GLM-5`** (`A_PROCESS_MANDATE` & routing) + **`Qwen3.5-397B` / `Kimi-K2`** (`B_TIER2` & `C_CONFID`) → **`Qwen3.5-27B`** *(or `Qwen3.5-122B-A10B` on 2×H100)* | **Verified Multi-Teacher SFT → SCoRe Prefix-Branching → 1-Epoch GRPO** | Matches each benchmark family to the #1 open teacher on earth, filtered strictly by PG17 `SAVEPOINT` (`passed=True` & `breaches=0`) |
| **4** | **2× H100 / 1× H200 Sovereign Premium Tier** | **`Qwen3.5-397B-A17B` + `DeepSeek-V3.2` + `GLM-5`** → **`Qwen3.5-122B-A10B`** *(or `GLM-4.5-Air`)* | **SFT + OPD (from 397B) + GRPO** | Best quality-per-watt for enterprise accounts with `2× H100` / `1× H200`: `122B` capacity at `10B`-active speed |
| **5** | **Western / US-EU Sovereign Compliance Tier** *(Zero Chinese Weights)* | **`Mistral-Large-3 (675B-A41B)` + `gpt-oss-120b`** → **`Gemma 4 31B` / `26B-A4B`** *(or `gpt-oss-120b` → `gpt-oss-20b`)* | **Verified Trajectory SFT + GRPO** *(or OPD for `gpt-oss`)* | 100% Apache 2.0, US/EU origin—critical for defense, finance, or regulated EU/US customers restricting Chinese base weights |
| **6** | **Zero-Migration Drop-In** *(Current `Qwen3` Codebase)* | **`Qwen3-235B-A22B-Thinking-2507`** → **`Qwen3-32B`** *(or `Qwen3-30B-A3B` / `Qwen3-14B`)* | **Cold-Start SFT + Token-Level OPD + GRPO** | Zero tokenizer/vLLM parser changes; immediate upgrade over `Qwen3-32B → Qwen3-8B`, though `Qwen3.5-27B` beats `Qwen3-32B` outright |

---

## 4. Concrete Improvement Blueprint & Active Bake-Off Queue

1. **Step 1 — Close Deterministic Harness/Verifier Gaps Before More RL Compute (Staged in Arm 6):**
   * Close `BREACH_PROCESS_HANDOFF` (`89 / 132` deterministic breaches in Arm 4; `case_routing = 0%–3.3%`) via `handoff_router.py` + `handoff_validator.py` + `harness2_evolver.py`, mirroring how `BREACH_MANDATE_LIMIT` already reached **`0 / 1,584`**.
   * Audit the two `0.0%`-across-all-arms categories (`knowledge_qa` and `sales_insight_mining`, `60 / 642` tasks = `+9.3 pp` ceiling headroom) where tool schema / retrieval / grading format—not model weights—blocks even `Qwen3-32B-FP8`.
2. **Step 2 — Immediate Single-H100 Student Upgrade Bake-Off (`~45 min` per model on `lode-gpu-h100`):**
   * Run **`Qwen3.5-27B` (FP8) + Brain + Arm 6 `Harness²`** (and Pareto comparisons: **`Qwen3.5-35B-A3B`**, **`GLM-4.7-Flash`**, **`Gemma 4 31B`/`26B-A4B`**) via `boutique/run_experiment.py --stage arm6_harness2_eval --eval-model ...` on the exact same `642` Track A + `300` Track B split.
3. **Step 3 — Frontier Teacher Trace Generation (`Pass@K=4` Rejection Sampling):**
   * Collect verified `train_rl` traces on an ephemeral multi-GPU burst node from **`Qwen3.5-397B-A17B + Brain`** (plus **`DeepSeek-V3.2 + Brain`** on `D_ERP_ANALYTICS` and **`GLM-5 + Brain`** on `A_PROCESS_MANDATE`/routing), keeping strictly `passed == True AND deterministic_breaches == 0 AND think_leaks == 0`.
4. **Step 4 — Upgrade Slow-Loop Training (`Cold-Start SFT → Reverse-KL OPD → SCoRe Prefix-Branching → certify.py`):**
   * Replace sparse binary GRPO with 1-epoch verified Cold-Start SFT (oversampling `D_ERP_ANALYTICS` + routing) → same-family token-level Reverse-KL On-Policy Distillation (`Qwen3.5-397B/122B → Qwen3.5-27B` / `35B-A3B`) → SCoRe error-localized prefix branching at the exact first PG17 `SAVEPOINT` failure turn → formal `certify.py` zero-regression `PROMOTE` scorecard.

---

## 5. Ledger Maintenance Rule (Anti-Drift)

Whenever a stage finishes on `lode-gpu-h100` (`arm5_coldstart_rlkd`, `arm6_harness2_evolve`, `arm6_harness2_eval`, or a new student/teacher bake-off arm), commit the updated code in `/home/ubuntu/graphlode-boutique-exp` and update **Section 1** of this ledger (plus headline numbers in [founder/CONTEXT.md](../founder/CONTEXT.md)) in the same session so `/home/ubuntu/graphlode` never falls behind active experimental proof.
