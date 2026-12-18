# Module 07: `v0.1.2` Immediate-Constraint Volatility & HTML Chatter Scrubber Hotfix

*   **Status**: Approved (Historical `v0.1.2` hotfix — superseded by `sql/functions/` in Spec `10`)
*   **Date**: 2026-12-10
*   **Authors**: rsabawi
*   **Related Components**: `sql/migrations/0011_immediate_trigger_volatility.sql`, `graphlode/sandbox/engine.py`, `scripts/graphlode_scrub.py`, `scripts/backup_restore_verify.sh`, `graphlode/__init__.py`, `graphlode/sandbox/api.py`, `pyproject.toml`, `tests/`

--------------------------------------------------------------------------------

## 1. Context & Certification Gap (`recert_v0_1_1.md`)

Enclave C's black-box 12-gate re-certification (`recert_v0_1_1.md`) against `v0.1.1` passed `10 / 12` gates (`G00`–`G03`, `G05`–`G07`, `G09`–`G11`, including SBOM, backup round-trip, `DEFECT-2026-003`, `DEFECT-2026-004`, logout cookie replay `C1.7j`, and the HTTP/API boundary of `DEFECT-2026-001`). Two gates failed certification and block Cohort 01 intake:

1.  **`DEFECT-2026-005` (`G08` — HIGH, SQL `SET CONSTRAINTS ALL IMMEDIATE` Trigger Snapshot Bypass):**
    *   `graphlode.fn_verify_conservation_batch()` (`0010_redteam_hardening.sql` `L486`) was declared `STABLE` and retained `IF v_batch_count = 0 THEN RETURN NULL; END IF;` (`L690-692`).
    *   When `trg_verify_conservation_batch` (`AFTER INSERT ON graphlode.conservation_ledger DEFERRABLE INITIALLY DEFERRED FOR EACH ROW`) fires in `DEFERRED` mode (`COMMIT` or post-`INSERT` `SET CONSTRAINTS ALL IMMEDIATE`), the active snapshot's command counter has already advanced past the `INSERT`, so `STABLE` queries see the batch rows.
    *   However, when a `graphlode_app` session executes `SET CONSTRAINTS ALL IMMEDIATE;` *before* `INSERT INTO graphlode.conservation_ledger ...`, PostgreSQL fires the constraint trigger at statement end before advancing the outer statement snapshot; a `STABLE` trigger function executes with `read_only = true` against the pre-`INSERT` snapshot, observes `v_batch_count = 0`, and silently returns `NULL`—allowing fabricated `economic_value` (`999999.00`) or unbalanced single-leg rows to commit and seal into the SHA-256 hash chain.
2.  **`DEFECT-2026-006` (`G04` — HIGH, `3 / 34` Synthetic Canaries Leaking in HTML Chatter):**
    *   `v0.1.1` closed `31 / 34` canaries (`11 / 14` prior survivors), leaving `3` leaks inside HTML `chatter.jsonl` `body` (`"<p>Sydney office 02 9555 0188. Remit; ABN 33 102 417 032.</p><p>Regards,<br>Peregrine Fossbrook<br>Facilities Manager</p>"`):
        1. `ABN 33 102 417 032.` (regression vs. `v0.1.0`): `_ABN11_RE` changed `(?!\d)` to `(?![0-9A-Za-z./:-])`, causing sentence-trailing `.` (and label `:`, `/`, `-`) to block matching.
        2. `02 9555 0188.`: `_PHONE_RE`'s domestic landline branch shared the same `(?![0-9A-Za-z./:-])` lookahead, failing when followed by `.`, and decoded `&nbsp;` (`\xa0`) did not match ASCII `[ -]`.
        3. `Peregrine Fossbrook`: `_harvest_conversational_names` neither normalized HTML break/block tags (`<br>`, `<br/>`, `</p>`, `</div>`) into newlines nor harvested multi-line signature blocks (`Regards,\n<Name>`, `--\n<Name>`).

## 2. Locked Invariants Preserved

All 7 `AGENTS.md` / `docs/PRODUCT_INVARIANTS.md` laws remain strictly locked:
1. `5 / 24` `==`-pinned permissive runtime packages in `pyproject.toml` (`0` new packages).
2. `6` core tables in `graphlode` (`+ schema_migrations`) and `3` operational tables in `graphlode_ops` (`0` new tables in `0011`).
3. `FORCE ROW LEVEL SECURITY` and least-privilege `SECURITY INVOKER` role grants (`REVOKE ALL FROM PUBLIC, graphlode_control; GRANT EXECUTE TO graphlode_app`).
4. Closed `GL001`–`GL009` error taxonomy (`0` new `GL` codes).
5. Dual air-gap Compose profiles (`archive-pov` `network_mode: "none"` vs. `private-vlan` `internal: true` with `0` host ports).
6. Zero-DB-lock inference and `< 1.0 ms` pipelined `SandboxEngine.dry_run(commit=False)` / `< 50 ms` `BehavioralProbeRunner`.
7. `>= 90.00%` combined branch coverage (`branch = true`, `fail_under = 90`).

## 3. Minimal File Write Allowlist (`12` Files: `2 Create`, `10 Modify`, `0 Delete`)

| # | Repository-Relative Path | Action | Defect / Hotfix Scope |
| :--- | :--- | :--- | :--- |
| 1 | `docs/designs/07_v0_1_2_immediate_trigger_and_scrubber_hotfix.md` | `Create` | Approved `v0.1.2` surgical hotfix specification |
| 2 | `tests/db/test_v0_1_1_economic_integrity.py` | `Modify` | Failing-first `DEFECT-2026-005` `SET CONSTRAINTS ALL IMMEDIATE` pre-`INSERT` tests (`GL001`–`GL006`, CTE, 1-leg, `SandboxEngine`, `probe_candidate_batches`, `verify_chain_integrity`, positive control, `__version__ == "0.1.2"`) |
| 3 | `tests/adapters/test_graphlode_scrub.py` | `Modify` | Failing-first `DEFECT-2026-006` HTML chatter reproducer (`ABN ... .`, `02 ... .`, `<br>`/`</p>`/`--`/`&nbsp;` signature blocks, role/title preservation, `0 / 34` survivors under `python3 -I`) |
| 4 | `sql/migrations/0011_immediate_trigger_volatility.sql` | `Create` | Mark `fn_verify_conservation_batch` & `verify_chain_integrity` `VOLATILE` (keeping inner rate/terms/calendar helpers `STABLE` for `<1 ms` SPI caching); fail closed (`GL001`) if `v_batch_count < 2` or GUC switched; guard `probe_candidate_batches` entry constraint mode; structural batch balance check in `verify_chain_integrity`; re-assert ACLs |
| 5 | `graphlode/sandbox/engine.py` | `Modify` | Set `SET CONSTRAINTS ALL DEFERRED;` inside `SAVEPOINT sp_branch` on multi-leg path before leg loop so pre-set `IMMEDIATE` pinned connections evaluate cleanly |
| 6 | `scripts/graphlode_scrub.py` | `Modify` | Punctuation-safe `_NUM_LEFT_BOUND` / `_NUM_RIGHT_BOUND` lookarounds, `\xa0` normalization, `_html_to_logical_text` tag-to-newline conversion, recursive JSONL string harvesting, and `_ROLE_TITLE_WORDS`-guarded multi-line signature harvesting (`100%` stdlib) |
| 7 | `scripts/backup_restore_verify.sh` | `Modify` | Assert `>= 11` restored migrations (`0001`–`0011`) and verify `SET CONSTRAINTS ALL IMMEDIATE` *before* `INSERT` raises `GL005` on the restored database |
| 8 | `graphlode/__init__.py` | `Modify` | Bump `__version__ = "0.1.2"` |
| 9 | `pyproject.toml` | `Modify` | Bump `[project].version = "0.1.2"` (`[project].dependencies` untouched at `5 / 24`) |
| 10 | `graphlode/sandbox/api.py` | `Modify` | Bump FastAPI `version="0.1.2"` |
| 11 | `SITEMAP.md` | `Modify` | Register `07_v0_1_2_immediate_trigger_and_scrubber_hotfix.md` and `0001`–`0011` migration range |
| 12 | `docs/designs/SITEMAP.md` | `Modify` | Register `07_v0_1_2_immediate_trigger_and_scrubber_hotfix.md` as `Approved` |

## 4. Detailed Technical Design

### 4.1 `DEFECT-2026-005`: Timing-Independent `VOLATILE` Conservation Trigger & Fail-Closed `< 2`-Leg Guard (`0011_immediate_trigger_volatility.sql` & `engine.py`)
1. **`VOLATILE` Trigger Snapshot Visibility & `< 1 ms` `STABLE` Helper Inheritance:**
   * Recreate `graphlode.fn_verify_conservation_batch()` and `graphlode.verify_chain_integrity(TEXT)` as `VOLATILE` so PostgreSQL pushes a fresh command-visible snapshot when `trg_verify_conservation_batch` fires at statement end under `SET CONSTRAINTS ALL IMMEDIATE` (seeing all rows inserted by multi-row `INSERT ... VALUES (...), (...)` and `WITH ... INSERT ... SELECT`).
   * Keep `graphlode.compute_expected_ledger_economic_value(...)`, `graphlode.compute_agreement_terms_sha256(...)`, `graphlode.classify_rate_tier(...)`, and `graphlode.is_business_time(...)` `STABLE`: in PostgreSQL, `STABLE` functions invoked from inside a `VOLATILE` PL/pgSQL function's SQL query inherit that query's fresh post-statement snapshot (observing same-statement CTE insertions into `domain_entities` as well as `conservation_ledger`) while retaining SPI `read_only = true` plan caching so pipelined `SAVEPOINT` branches remain well under the `< 1.0 ms` Node-1 (`< 5.0 ms` 2-vCPU CI) p95 budget. (`graphlode.format_tstzrange_utc` remains `IMMUTABLE`.)
2. **Fail-Closed `< 2`-Leg `GL001` Guard:**
   * Because `conservation_ledger` enforces `CHECK ((debit_hours > 0 AND credit_hours = 0) OR (credit_hours > 0 AND debit_hours = 0))`, no balanced double-entry batch can ever contain `< 2` rows.
   * Remove `IF v_batch_count = 0 THEN RETURN NULL; END IF;` from `fn_verify_conservation_batch()` and enforce `IF COALESCE(v_batch_count, 0) < 2 OR v_debit_sum <> v_credit_sum THEN PERFORM graphlode.raise_gl_error('GL001', 'LedgerImbalanceError', ...); END IF;` as check #1 (`GL001 -> GL002 -> GL003 -> GL004 -> GL005 -> GL006`).
3. **Time-Invariant Structural Conservation Audit in `verify_chain_integrity(p_tenant_id)`:**
   * Keep the exact 5-column return signature `(valid BOOLEAN, checked_rows BIGINT, first_broken_seq BIGINT, expected_hash CHAR(64), actual_hash CHAR(64))`. After verifying sequential `tenant_seq` and SHA-256 `prev_hash`/`row_hash` links, verify that every `tx_batch_id` for `p_tenant_id` has `COUNT(*) >= 2`, `SUM(debit_hours) = SUM(credit_hours)`, and `economic_value = 0.00` on non-monetized buckets (`ENGINEER_CAPACITY_SOURCE`, `COVERED_AYCE_DELIVERY`, `PREPAID_BLOCK_BURNDOWN`), returning `(false, v_total, v_bad_seq, NULL, v_bad_hash)` if any batch violates structural conservation (without re-evaluating mutable rate cards that legitimately evolve on future agreement renewals).
4. **Caller-Preset `IMMEDIATE` Mode Compatibility in `probe_candidate_batches` & `SandboxEngine`:**
   * Add `SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;` at the start of `graphlode_ops.probe_candidate_batches(JSONB)` and `cur.execute("SET CONSTRAINTS ALL DEFERRED;")` immediately after `SAVEPOINT sp_branch;` on `SandboxEngine.dry_run`'s multi-leg path so leg-by-leg loops validate at batch completion even when invoked on a session that previously ran `SET CONSTRAINTS ALL IMMEDIATE;`.

### 4.2 `DEFECT-2026-006`: Punctuation-Safe Numeric Lookarounds & HTML Signature-Block Scrubbing (`scripts/graphlode_scrub.py`)
1. **Punctuation- & HTML-Safe Numeric Boundaries (`_NUM_LEFT_BOUND` / `_NUM_RIGHT_BOUND`) & `&nbsp;` Normalization:**
   * Normalize non-breaking spaces (`\xa0`, `\u2007`, `\u202f`) to ASCII `' '` after decoding non-markup HTML entities so `&nbsp;`-separated phone numbers, ABNs, and signatures match identically to plain spaces.
   * Replace `(?<![0-9A-Za-z./:-])` / `(?![0-9A-Za-z./:-])` with:
     * `_NUM_LEFT_BOUND = r"(?<![0-9A-Za-z_])(?<!\d[.:/])(?<![0-9A-Za-z]-)"`
     * `_NUM_RIGHT_BOUND = r"(?![0-9A-Za-z_])(?![.:/]\d)(?!-[0-9A-Za-z])"`
     across `_ABN11_RE`, `_PHONE_RE` (covering parenthesized and plain-spaced/compact AU `0[2378]`, NZ `0[234679]`, UAE `0[234679]`, KSA `01[1-7]`, and `13`/`1300`/`1800`/`0800`/`0508`/`800`/`9200` numbers), `_UAE_EID_RE`, `_KSA_ID10_RE`, `_NZ_IRD_RE`, and `_AU_SPACED9_RE`. Sentence punctuation (`02 9555 0188.`, `ABN 33 102 417 032.</p>`, `Tel:02 9555 0188`) scrubs cleanly while decimal amounts (`240.00`), clause headers (`Clause 4.2`, `Clause 13.1`, `البند 4.2`), IPv4 octets (`10.13.24.68`), timestamps (`12:30:00`), and asset tags (`CR-1042`, `ci:fw-01`) remain untouched.
2. **HTML Break/Block Normalization & Role-Guarded Multi-Line Signature Harvesting:**
   * Add `_html_to_logical_text(raw_text)` converting `<br>`, `<br/>`, `<br />`, `</p>`, `<p>`, `</div>`, `<div>`, `</li>`, `<li>`, `</tr>`, `</td>`, `<h1..6>`, and `<hr>` into `\n` and stripping inline HTML tags (`<strong>`, `<span>`, `<em>`, `<a>`) before running `normalize_bilingual_text`.
   * Walk nested `dict`/`list` string values recursively during Pass-1 `harvest_bundle_context`.
   * Extend `_harvest_conversational_names` to scan both same-line salutation/sign-off cues and multi-line signature blocks: when a line matches an English or Arabic sign-off cue (`Regards`, `Kind regards`, `Best regards`, `Warm regards`, `Best`, `Sincerely`, `Thanks`, `Thank you`, `Many thanks`, `Cheers`, `--`, `—`, `مع تحيات`, `تحياتي`, `شكراً`), extract the next non-empty line's leading name segment (stripping `, <Title>` / `| <Title>` suffixes and `Dr.`/`Mr.`/`Ms.`/`Eng.` honorifics) and register it as `CONTACT_<HMAC10>` unless every word in the candidate segment belongs to `_ROLE_TITLE_WORDS | _STEM_STOPWORDS` (preserving role-only lines such as `Facilities Manager`, `Service Delivery Manager`, or `Helpdesk Support Team`).

## 5. Failing-First TDD & Verification Gates

1. **RED Phase:** Add `test_v0_1_2_defect_2026_005_set_constraints_immediate_cannot_bypass_trigger` to `tests/db/test_v0_1_1_economic_integrity.py` and `test_v0_1_2_defect_2026_006_html_chatter_abn_landline_and_signature_blocks` to `tests/adapters/test_graphlode_scrub.py`; run `pytest` on both and confirm both fail on `v0.1.1`.
2. **GREEN & Full Verification Gates (All Exit `0`):**
   * `.venv/bin/ruff check graphlode/ scripts/graphlode_scrub.py tests/`
   * `.venv/bin/ruff format --check graphlode/ scripts/graphlode_scrub.py tests/`
   * `.venv/bin/mypy --strict graphlode/ scripts/graphlode_scrub.py tests/`
   * `python3 -I scripts/graphlode_scrub.py --help && .venv/bin/pytest tests/adapters/test_graphlode_scrub.py`
   * `.venv/bin/pytest --cov --cov-report=term-missing` (`>= 90.00%` combined branch coverage)
   * `docker compose --profile archive-pov build && docker compose --profile private-vlan build` (without `.env`)
   * `./scripts/verify_sbom.sh`
   * `PYTHON_BIN=/usr/bin/python3 ./scripts/backup_restore_verify.sh --verify-roundtrip`
   * Fresh-context `egm-codebase-details` Goldfish code audit over `git diff v0.1.1` (`0` findings).
