# Graphlode Design Specification — Module 09: `v0.1.4` Enclave C Parser, Waiver, Scrubber & Manifest Hardening

* **Document:** `docs/designs/09_v0_1_4_enclave_c_parser_waiver_scrubber_hardening.md`
* **Status:** Approved (Historical `v0.1.4` milestone — amended in `v0.2.0`/`v0.2.1` by [10_v0_2_0_sop_savepoint_and_commercial_engine.md](./10_v0_2_0_sop_savepoint_and_commercial_engine.md))
* **Date:** 2026-12-11
* **Author:** rsabawi
* **Baseline:** `v0.1.3` (`219d500`, `sql/migrations/` `0001`–`0012`, `5 / 24` runtime SBOM pins, `6` `graphlode` core tables + `3` `graphlode_ops` operational tables, closed `GL001`–`GL009`, `>= 90.00%` combined branch coverage)
* **Targets Closed:** Enclave C Law 2 Defect Tickets `DEFECT-2026-012`, `DEFECT-2026-013`, `DEFECT-2026-014`, and `DEFECT-2026-015`

---

## 1. Executive Summary & Preserved Invariants

Enclave C black-box parser, `GL004` boundary, scrubber, and archive-intake audits against certified `v0.1.3` (`sha256: f77542c6c14d93c189355ebf11a0ed76ab1ba66c93a8a5934403d076f13af3e4`) surfaced four defects (`DEFECT-2026-012` through `DEFECT-2026-015`). This specification closes all four in `v0.1.4` with **zero SQL schema changes**, **zero new runtime packages**, and **zero regressions** across all 12 certification gates:

| Frozen Invariant | `v0.1.3` Baseline | `v0.1.4` Target |
| :--- | :--- | :--- |
| Runtime SBOM (`pyproject.toml` `==`-pinned permissive packages) | `5 / 24` (`psycopg[binary]`, `pydantic`, `fastapi`, `uvicorn`, `pypdf`) | **`5 / 24`** (`0` new packages; `0` compilers/`git`; `0` fixable HIGH/CRITICAL CVEs) |
| Schema & migrations (`graphlode` / `graphlode_ops`) | `0001`–`0012`, `6 + 3` tables, `FORCE RLS`, `GL001`–`GL009` | **Unchanged** (`0` new migrations or tables) |
| Jump-box scrubber (`python3 -I scripts/graphlode_scrub.py`) | 100% stdlib, `0` `graphlode.*` imports, `0` Gate 5 PII survivors | **Preserved** (+ scrub-only non-customer entities & `manifest.scrubbed = true`) |
| 12-Gate Archive Backward Compatibility | Accepts legacy manifests omitting `"scrubbed"` | **Preserved** (`require_scrubbed: bool = False` default; rejects non-`True` `"scrubbed"`) |
| Combined pytest branch coverage (`branch = true`) | `>= 90.00%` | **`>= 90.00%`** |

---

## 2. Defect-by-Defect Technical Design

### 2.1 `DEFECT-2026-012` — Scoped `S1`–`S4` Section Recovery, Inline Structured Clauses & Cued `S[1-9]` Refs

* **Files:** `graphlode/adapters/msa_parser.py`, `graphlode/adapters/chatter.py`
* **Remediation:**
  1. **Shared Guard Constants:** Export `_STRUCT_CLAUSE_BODY` and expanded `_NON_CLAUSE_PREFIX_GUARD` (adding `NIST|CIS|AWS|PCI|SOC|CVE|CWE|RFC|FIPS|IEEE|OWASP|AZURE|GCP` alongside existing ticket/document prefixes) from `msa_parser.py` and import them in `chatter.py`.
  2. **Scoped `S1`–`S9` Section-Sequence Recovery (`msa_parser.py`):**
     - Preserve the `P[0-4]|L[1-4]|S[0-4]|Q[1-4]|E[1-5]` exclusion inside `_CLAUSE_HEADER_RE` so `P1: Critical incidents...`, `L1`, `Q1`, and `E1` never become clauses.
     - Add linear-time `_S_SECTION_HEADER_RE` and `_S_SEVERITY_HEADING_RE` (rejecting severity-table lines such as `S1 Critical`, `S1 Outage`, `S2 High`, `S3 Medium`, `S4 Low`, `S1 Severity 1`).
     - Recover non-severity line-start `S1`..`S9` (and `S<n>.<sub...>`) headings ONLY when the document contains an ascending multi-section progression starting at `S1` (`S1` followed later by `S2`) across distinct paragraphs, merging recovered headings with `_CLAUSE_HEADER_RE` matches by offset (deduplicating identical offsets such as `S5`).
  3. **Fallback-Only Inline Structured Clause Segmentation (`msa_parser.py`):**
     - Trigger inline structured-code paragraph extraction ONLY when standard line-start segmentation (after `S1`–`S9` recovery) yields `<= 1` segment OR all line-start matches are `struct_code` and paragraph inspection reveals strictly more distinct declared structured codes.
     - Accept structured codes (`_NON_CLAUSE_PREFIX_GUARD` + `_STRUCT_CLAUSE_BODY`, excluding `external_agreement_ref`) that either follow an explicit EN/AR legal/governing cue (allowing line-wrap whitespace, e.g. `Pursuant to\nACME-SEC-04,`) or belong to a consistent document prefix appearing with `>= 2` distinct codes.
     - Resolve cross-references and bilingual EN+AR sections deterministically: classify paragraphs by language; assign single-code defining paragraphs first, skip multi-code summary/cross-reference paragraphs whose codes already have same-language defining paragraphs, and merge repeated defining paragraphs for the same code (e.g. EN + AR) into a single `CanonicalContractClause` without `.2` duplication.
  4. **Cued `S[1-9]` Chatter References (`chatter.py`):**
     - In `_CLAUSE_REF_CUED_RE`, allow `per|under|see` followed by `S[1-9][0-9]?` (optional sub-section suffix) ONLY when NOT followed by severity nouns (`incident|outage|severity|priority|ticket|alert|sla|response|critical|urgent|high|medium|low|major|minor`), keeping `P[0-4]`, `L[1-4]`, `S0`, `Q[1-4]`, and `E[1-5]` excluded.

---

### 2.2 `DEFECT-2026-013` — Fail-Closed Single-Date/Lapsed Expiry & Natural-Language Internal-Staff Waivers (`GL004`/`GL005`)

* **Files:** `graphlode/adapters/chatter.py`, `graphlode/adapters/archive_bundle.py`, `graphlode/adapters/odoo_rpc.py`
* **Remediation:**
  1. **Message Timestamp Plumbing:** Add optional `message_timestamp: datetime | None = None` to `ChatterSanitizer.parse_message(...)` and forward `crow.get("date") or crow.get("write_date")` from `ArchiveBundleAdapter.load_bundle()` and `mrec.get("date") or mrec.get("write_date")` from `ExternalOdooAdapter.fetch_tenant_delta()`.
  2. **Bounded Linear-Time Expiry & Lapsed-Status Parsing:**
     - Convert `service_timestamp` and `message_timestamp or service_timestamp` to `ZoneInfo(timezone_iana)` local dates (`svc_local_date`, `msg_local_date`).
     - Match two-date spans (`_WAIVER_DATES_RE`) and single-date expiry cues (`_WAIVER_SINGLE_EXPIRY_RE` with disjoint bounded separators `(?:[ \t]{0,8}:[ \t]{0,8}|[ \t]{1,8})(\d{4}-\d{2}-\d{2})` and EN/AR keywords) cleanly in $O(N)$ time, guarding `date.fromisoformat` against invalid calendar dates.
     - Resolve `valid_window` deterministically without breaking retrospective approvals and without producing invalid `tstzrange` bounds:
       * Latest valid single-date expiry `exp_date` vs. two-date span end: if `exp_date >= svc_local_date`, anchor `anchor_local_date_window(min(svc_local_date, msg_local_date, exp_date), exp_date, timezone_iana)`; if `exp_date < svc_local_date`, anchor `anchor_local_date_window(min(msg_local_date, exp_date), exp_date, timezone_iana)` so `valid_to <= service_timestamp` fails `GL004`.
       * Explicit lapsed/expired statement (`_LAPSED_WAIVER_RE` / `_LAPSED_STATUS_RE`) with no superseding future expiry (`>= svc_local_date`), or inverted two-date span (`e_date < s_date`): fail closed using `anchor_local_date_window(svc_local_date - 1d, svc_local_date - 1d, timezone_iana)` so `valid_to <= service_timestamp` triggers `GL004`. If an explicit superseding future expiry date (`>= svc_local_date`) is present in the same note, honor it.
       * Undated valid waiver: `valid_from = min(service_timestamp, msg_ts)` and `valid_to = valid_from + timedelta(days=self._default_waiver_days)`.
  3. **Safe Natural-Language Internal-Staff Waiver Detection (Strictly `is_internal_staff == True`):**
     - Fold hyphens/dashes to spaces, strip Arabic harakat, and collapse whitespace (`_normalize_waiver_text`).
     - Enforce linear-time EN/AR negation/denial guard (`_WAIVER_NEGATION_RE`) FIRST so rejections (`not waived`, `not waiving`, `no waiver`, `cannot waive`, `does not waive`, `do not waive`, `waiver denied`, `declined`, `refused`, `rejected`, `unable to waive`, `remains billable`, `billable as normal`, `مرفوض`, `لا يشمل الإعفاء`) NEVER become `waiver` or `chatter_promise`.
     - Match normalized EN/AR commercial-concession patterns (waiving fees/labour/hours/after-hours/callout charges, excluding/omitting/not billing on invoice, goodwill/courtesy/no-charge concessions, Arabic equivalents `مجاملة`/`عدم الفوترة`/`تنازل عن الرسوم`, plus lapsed concession notices yielding expired windows).

---

### 2.3 `DEFECT-2026-014` — Scrub-Only Non-Customer Entities & `export_raw_directory()` MSP/Vendor Exclusion

* **Files:** `scripts/graphlode_scrub.py`, `graphlode/adapters/odoo_rpc.py`, `graphlode/adapters/archive_bundle.py`, `tests/adapters/test_odoo_rpc_archive_and_ingestion.py`
* **Remediation:**
  1. **Stdlib Scrub-Only Input (`scripts/graphlode_scrub.py`):**
     - Accept optional `scrub_entities.jsonl` inside `--input-dir` and/or explicit CLI `--non-customer-partners-jsonl <path>`.
     - Validate every scrub-only input file strictly (fail closed, exit 2): reject missing path, symlinks (`is_symlink()` + `O_NOFOLLOW`), non-regular files (`stat.S_ISREG`), malformed or non-object JSONL lines, and path aliasing (`os.path.samefile` / resolved equality) with `--output-zip`, `--escrow-map-out`, `partners.jsonl`, or the other scrub-only input.
     - Implement stdlib `_normalize_partner_ref()` mirroring `graphlode/adapters/models.py:22-38` and perform a **normalized transitive customer-collision check** across `id`, `commercial_partner_id`, `parent_id`, transitive parent chains, and customer `external_tenant_ref`; fail closed (exit 2) on ANY overlap with `partners.jsonl`.
     - Index entities in strict precedence order: (1) customer `partners.jsonl`, (2) `employees.jsonl` (`ENG_*` first-writer-wins), (3) scrub-only non-customer partners (`ORG_*`/`CONTACT_*`, emails, phones, mobiles, VATs, IBANs).
     - Omit `scrub_entities.jsonl` from the emitted `.zip` archive.
  2. **Defense-in-Depth (`graphlode/adapters/archive_bundle.py`):**
     - Keep `GL004` customer-partner isolation 100% fail-closed (no untrusted in-zip bypass flags).
     - Reject any uploaded `.zip` containing `scrub_entities.jsonl` (root or nested) with `ArchiveSecurityError`.
  3. **Fix `ExternalOdooAdapter.export_raw_directory()` (`graphlode/adapters/odoo_rpc.py`):**
     - Query `res.company` (`fields=["id", "partner_id"]`) and **fail closed** on `OdooRpcError` unless explicit `allow_missing_company_lookup=True` is passed.
     - Transitively exclude MSP `res.company` roots, subsidiary `parent_id` descendants, and MSP staff contacts from `root_id_to_tid` and `partners.jsonl`.
     - Exclude non-tenant third-party vendor `res.partner` roots (no `tenant_slug`, not selected via `tenant_ids`, and zero `sale.order`/`helpdesk.ticket`/`project.task` records) from `root_id_to_tid` and `partners.jsonl`.
     - Emit all excluded MSP, internal-staff, and non-tenant vendor `res.partner` rows into `scrub_entities.jsonl` alongside `partners.jsonl`.

---

### 2.4 `DEFECT-2026-015` — `manifest.scrubbed` / `scrubber_version` Attestation & Archive Enforcement

* **Files:** `scripts/graphlode_scrub.py`, `graphlode/adapters/odoo_rpc.py`, `graphlode/adapters/archive_bundle.py`
* **Remediation:**
  1. Define `SCRUBBER_VERSION = "0.1.4"` in `scripts/graphlode_scrub.py`; unconditionally overwrite `scrubbed_manifest["scrubbed"] = True` and `scrubbed_manifest["scrubber_version"] = SCRUBBER_VERSION` before serializing `manifest.json` into `--output-zip` (also rejecting non-dict `manifest.json` with exit 2).
  2. Emit `"scrubbed": False` in `ExternalOdooAdapter.export_raw_directory()`'s `manifest.json`.
  3. In `ArchiveBundleAdapter` (`__init__` + `load_bundle`), add opt-in `require_scrubbed: bool = False` (default `False` preserving 12-gate compatibility with legacy manifests omitting `"scrubbed"`), while unconditionally rejecting `"scrubbed" in manifest_obj and manifest_obj["scrubbed"] is not True` with `ArchiveSecurityError` (catching `False`, `None`, `0`, `1`, `"false"`, `"true"`).

---

## 3. Explicit File Write Allowlist

| Action | File Path | Purpose |
| :--- | :--- | :--- |
| Create | `docs/designs/09_v0_1_4_enclave_c_parser_waiver_scrubber_hardening.md` | This EGM design specification |
| Create | `tests/adapters/test_v0_1_4_parser_waiver_scrubber_hardening.py` | Failing-first regression & security tests for `DEFECT-2026-012`..`015` (including DB `GL004` proof & Goldfish audit regressions) |
| Modify | `SITEMAP.md` | Register `09_v0_1_4_*` |
| Modify | `docs/designs/SITEMAP.md` | Register `09_v0_1_4_*` (`Approved`) |
| Modify | `pyproject.toml` | Bump version `0.1.3` -> `0.1.4` (`5 / 24` runtime pins unchanged) |
| Modify | `graphlode/__init__.py` | Bump `__version__ = "0.1.4"` |
| Modify | `graphlode/sandbox/api.py` | Bump FastAPI `version="0.1.4"` |
| Modify | `graphlode/adapters/msa_parser.py` | `DEFECT-2026-012` $O(N)$ `S1`–`S9` progression recovery, bounded inline structured fallback, expanded prefix guard & extreme-date safety |
| Modify | `graphlode/adapters/chatter.py` | `DEFECT-2026-012` cued `S[1-9]` refs & severity guards; `DEFECT-2026-013` `message_timestamp`, multiline single-date/lapsed expiry (`GL004`) & scoped EN/AR NL waivers/negations |
| Modify | `graphlode/adapters/archive_bundle.py` | `DEFECT-2026-013` `message_timestamp` plumbing; `DEFECT-2026-014` case-insensitive `scrub_entities.jsonl` rejection; `DEFECT-2026-015` strict `manifest.scrubbed` check + opt-in `require_scrubbed` |
| Modify | `graphlode/adapters/odoo_rpc.py` | `DEFECT-2026-013` `message_timestamp` & `write_date` fallback; `DEFECT-2026-014` fail-closed `res.company` + vendor exclusion -> `scrub_entities.jsonl` + Odoo 16–19 `mobile` handling; `DEFECT-2026-015` `"scrubbed": False` |
| Modify | `scripts/graphlode_scrub.py` | `DEFECT-2026-014` strict `O_NOFOLLOW`/`O_NONBLOCK`/`S_ISREG` `scrub_entities.jsonl` / `--non-customer-partners-jsonl`, tenant-scoped transitive customer collision check, case-insensitive `ENG_*` precedence, `parent_id` `ORG_*` consistency & zip stripping; `DEFECT-2026-015` `SCRUBBER_VERSION` & `manifest.scrubbed = True` |
| Modify | `tests/adapters/test_odoo_rpc_archive_and_ingestion.py` | Verify raw unscrubbed export rejection and run `graphlode_scrub.py` between `export_raw_directory()` and `ArchiveBundleAdapter.load_bundle()` |
| Modify | `tests/db/test_v0_1_1_economic_integrity.py` | Update version assertion `0.1.3` -> `0.1.4` |
