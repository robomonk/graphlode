# Graphlode Design Specification — Module 08: `v0.1.3` Enclave C Intake & Black-Box Settlement Hardening

* **Document:** `docs/designs/08_v0_1_3_enclave_c_intake_hardening.md`
* **Status:** Approved (Historical `v0.1.3` milestone — amended in `v0.2.0`/`v0.2.1` by [10_v0_2_0_sop_savepoint_and_commercial_engine.md](./10_v0_2_0_sop_savepoint_and_commercial_engine.md))
* **Date:** 2026-12-11
* **Author:** rsabawi
* **Baseline:** `v0.1.2` (`f6ec96b`, `sql/migrations/` `0001`–`0011`, `5 / 24` runtime SBOM pins, `6` `graphlode` core tables + `3` `graphlode_ops` operational tables, closed `GL001`–`GL009`, `>= 90.00%` combined branch coverage)
* **Targets Closed:** Enclave C Black-Box PoV & Intake Defect Tickets `DEFECT-2026-007`, `DEFECT-2026-008`, `DEFECT-2026-009`, `DEFECT-2026-010`, and `DEFECT-2026-011`

---

## 1. Executive Summary & Frozen Repository Invariants

Enclave C black-box archive onboarding, jump-box scrubbing, MSA parsing, and Phase E4b Foundry harness integration testing against `v0.1.2` surfaced five intake and black-box operational defects (`DEFECT-2026-007` through `DEFECT-2026-011`). This specification closes all five defects in `v0.1.3` while strictly preserving every locked repository invariant from `AGENTS.md` and `docs/PRODUCT_INVARIANTS.md`:

| Frozen Invariant | `v0.1.2` Baseline | `v0.1.3` Target |
| :--- | :--- | :--- |
| Runtime SBOM (`pyproject.toml` `==`-pinned permissive packages) | `5 / 24` (`psycopg[binary]`, `pydantic`, `fastapi`, `uvicorn`, `pypdf`) | **`5 / 24`** (`0` new dependencies; `0` fixable HIGH/CRITICAL CVEs) |
| Core relational tables in schema `graphlode` | `6` (`+ schema_migrations`) | **`6`** (`0` new tables; additive columns + constraints/triggers on `capacity_allocations` & `tenants` in `0012`) |
| Operational tables in schema `graphlode_ops` | `3` (`outbox_queue`, `sync_cursors`, `triage_queue`) | **`3`** (`0` new tables) |
| PostgreSQL 4-role `FORCE ROW LEVEL SECURITY` | `graphlode_migrator`, `graphlode_owner`, `graphlode_control`, `graphlode_app` | **Preserved** (`capacity_allocations` write-locked strictly to `graphlode_control`/`graphlode_owner`) |
| Closed conservation/security error taxonomy | `GL001`–`GL009` | **Preserved** (`0` new `GL` codes) |
| Jump-box scrubber runtime isolation | 100% stdlib (`python3 -I scripts/graphlode_scrub.py`), `0` PII canary survivors | **Preserved** (`0` Gate 5 regressions across entire output `.zip`) |
| Combined pytest branch coverage (`branch = true`) | `>= 90.00%` | **`>= 90.00%`** |

---

## 2. Defect-by-Defect Technical Design

### 2.1 `DEFECT-2026-007` — Preserve Screen B `x_studio_mapping` on Archive Re-Ingest Without Cross-Tenant Leakage

#### Root Cause
In `v0.1.2`, `ArchiveBundleAdapter.load_bundle()` (`graphlode/adapters/archive_bundle.py:341-344, 790`) merges DB-saved `existing_studio_mappings` on top of in-zip `studio_mappings.jsonl` for parsing, but returns `studio_mappings=in_zip_studio_mappings`. `IngestionCoordinator.ingest_bundle()` (`graphlode/adapters/ingestion.py:933, 972-984`) then upserts every entry in `bundle.studio_mappings`, overwriting and superseding SDM-configured Screen B DB mappings with stale in-zip identity mappings.

#### Remediation & Cross-Tenant Non-Leakage Guard
1. Normalize `source_model` (`m.strip()`; security check `m.strip().casefold() == "hr.employee"`) everywhere `x_studio_mapping` is parsed, keyed, or persisted.
2. In `graphlode/adapters/archive_bundle.py`:
   - When reading `studio_mappings.jsonl`, strip `src_model = str(mrow["source_model"]).strip()`, skip any row whose `src_model.casefold() == "hr.employee"` **before** calling `bundle_tenant_set.add(m_tid)` (preventing tenant-ID leakage into engineers' `allowed_tenant_ids`), and construct/key `in_zip_studio_mappings[(m_tid, src_model)]` using stripped `src_model`.
   - Build `existing_map`, `effective_studio_mappings`, and `persisted_studio_mappings` strictly excluding `hr.employee`:
     ```python
     existing_map = {
         (tid, src.strip()): spec
         for (tid, src), spec in (existing_studio_mappings or {}).items()
         if src.strip().casefold() != "hr.employee"
     }
     effective_studio_mappings = {**in_zip_studio_mappings, **existing_map}
     persisted_studio_mappings = {
         k: v
         for k, v in in_zip_studio_mappings.items()
         if k not in existing_map and k[1].strip().casefold() != "hr.employee"
     }
     ```
   - Return `studio_mappings=persisted_studio_mappings` in `CanonicalIngestionBundle`.
3. In `IngestionCoordinator.ingest_bundle()` (`graphlode/adapters/ingestion.py:972-984`), independently reject `m_spec.source_model.strip().casefold() == "hr.employee"` before upserting `x_studio_mapping` rows (defense in depth).
4. **Critical Multi-Tenant Safety (`tenant_id=None`):** Unfiltered `effective_studio_mappings` MUST NEVER be returned inside `bundle.studio_mappings`. When `POST /rpc/v1/ingest/archive` runs with `tenant_id=None`, `graphlode/adapters/api.py:91-99` loads `existing_mappings` across all tenants from `graphlode_ops.list_tenant_directory()`. Filtering strictly to `k in in_zip_studio_mappings and k not in existing_map` guarantees unrelated DB tenants never enter `tenant_ids_ordered`, never acquire advisory locks, and never have their `x_studio_mapping` or `ingestion_diagnostic_report` rows modified or superseded.

---

### 2.2 `DEFECT-2026-008` — Preserve Declared `studio_mappings.jsonl` Enum Values in `scripts/graphlode_scrub.py` Without Weakening Board Gate 5

#### Root Cause
In `v0.1.2`, `_JumpBoxScrubber._add_alias()` inserts both single-word company stems (e.g., `"beacon"` from `"Beacon Services Pty Ltd"`) and heuristic conversational salutation harvests (`_harvest_conversational_names()` matching `"Hi Thermal Bay Desk,"` -> `"thermal bay"`, `"thermal"`) into `self._harvested_substrings` and `self._alias_map`. `_scrub_custom_field_value()` (`L1715`) gates declared `studio_mappings.jsonl` `value_maps` enums using `not self._contains_harvested_or_pii(value)`, hashing `"Beacon offline"` and `"Thermal bay urgent"` to `CUSTOM_<HMAC10>`. Separately, `"value_maps"` and `"defaults"` are currently in `_STRUCTURAL_SKIP_KEYS`, which would leak any rejected PII enum verbatim inside `out.zip/studio_mappings.jsonl`.

#### Remediation & Gate 5 Non-Regression Guard
**Free-text scrubbing (`self._alias_map`, `self._compiled_aliases`, `scrub_free_text()` Step 0 -> Step 1 -> Step 2 (`mailto:`/`tel:` -> `_compiled_aliases`) -> Step 3 -> Step 4, and unmapped `x_*` columns) remains 100% unchanged** (`0` Board Gate 5 regressions). The refinement is isolated strictly to declared `studio_mappings.jsonl` `value_maps` enum preservation in `_scrub_custom_field_value()` plus scrubbing `studio_mappings.jsonl` itself:

1. **Authoritative PII vs. Heuristic Conversational Separation:**
   - Normalize authoritative names and enum strings consistently with `normalize_bilingual_text(...)`, curly-apostrophe folding (`\u2019`/`\u02bc` -> `'`), and Arabic harakat stripping (`\u064B-\u065F\u0670`).
   - Pass explicit `authoritative: bool` to `_register_person_name()` and `_register_company_name()`:
     * `authoritative=True` strictly in `index_entities()` (`partners.jsonl` `name`, `commercial_company_name`, `parent_name`; `employees.jsonl` `name`) and structured `chatter.jsonl` headers (`author_name`, `email_from`, `reply_to`) **except** operational mailbox display names ending with `desk`/`support`/`team`/`ops`, which pass `authoritative=False` (still scrubbed in free text, but never poisoning declared operational picklists).
     * `authoritative=False` at **all 5** `_harvest_conversational_names()` call sites (`L1250`, `L1273`, `L1301`, `L1316`, `L1335`).
   - Authoritative PII sets populated ONLY when `authoritative=True`:
     * `_auth_full_names: set[str]` — normalized full names and multi-word company stems (`>= 2` tokens, space-joined lowercase) plus compact separator-stripped forms (`_auth_compact_full_names: set[str]`, `>= 6` chars, e.g., `"johnsmith"`, `"beaconservices"`, `"alfuttaim"`, `"oreilly"`).
     * `_auth_exact_company_stems: set[str]` — every normalized company stem (including `"beacon"` from `"Beacon Services Pty Ltd"`) used strictly for whole-enum equality rejection (so bare `"Beacon"` is rejected while `"Beacon offline"` is preserved).
     * `_auth_person_tokens: set[str]` — tokens from `_extract_person_tokens()` on structured contacts, employees, and non-mailbox chatter headers (`>= 4` Latin or `>= 3` Arabic chars, excluding `_STEM_STOPWORDS` and `_NAME_PARTICLE_STOPWORDS`). Apostrophe- and hyphen-bearing tokens (e.g., `"O'Connor"`, `"Al-Mansoor"`) are indexed as raw, separator-stripped (`"oconnor"`), and split parts of length `>= 4` Latin / `>= 3` Arabic (`"connor"`, `"mansoor"`).
     * `_auth_distinctive_company_stems: set[str]` — populated from:
       1. Literal single-word `partners.jsonl` company names (1 non-suffix token, e.g., `"Beacon"` or `"Acme"` with no corporate suffix) — **never exempted** by `_DECLARED_ENUM_ORDINARY_OPS_NOUNS`.
       2. Single-word stems derived by stripping corporate suffixes (`Pty Ltd`, `Services`, `LLC`, etc.) from multi-word company names, **exempting ONLY** `_DECLARED_ENUM_ORDINARY_OPS_NOUNS`.
       3. Hyphen/apostrophe company stems (`"Al-Futtaim"`, `"O'Reilly"`): index raw, separator-stripped compact form (`>= 6` chars into `_auth_compact_full_names` for non-ordinary-ops stems, e.g., `"alfuttaim"`, `"oreilly"`), and split sub-parts (`>= 4` Latin / `>= 3` Arabic excluding `_STEM_STOPWORDS`, `_NAME_PARTICLE_STOPWORDS`, and `_DECLARED_ENUM_ORDINARY_OPS_NOUNS`, e.g., `"futtaim"`, `"reilly"`).
       4. Individual distinctive non-stopword/non-ordinary-ops tokens (`>= 4` Latin / `>= 3` Arabic chars) from the shortest stripped multi-word company stem (so `"Zephyrine Quokka Logistics Pty Ltd"` populates `"zephyrine"` and `"quokka"`, catching `"Zephyrine_P1"` and `"Quokka_Urgent"`).
     * `_DECLARED_ENUM_ORDINARY_OPS_NOUNS` is pruned strictly to genuine IT/facility/hardware operational nouns (zero generic brand/geo words):
       `frozenset({"beacon", "sensor", "thermal", "bay", "gateway", "bridge", "relay", "probe", "signal", "pulse", "cluster", "node", "rack", "blade", "core", "edge", "grid", "proxy", "cache", "queue", "stream", "tunnel", "fiber", "fibre", "radio", "optic", "backup", "mirror", "power", "cold", "chiller", "boiler", "pump", "valve", "meter", "gauge", "panel", "board", "tray", "shelf", "slot", "cage", "room", "hall", "ward", "clinic", "store", "kiosk", "lane", "ramp", "gate", "door", "lift", "alarm", "alert", "port", "hub", "link", "mesh", "dock", "depot", "plant", "fleet"})`.
     * `_auth_structured_identifiers: set[str]` — raw casefolded and `_normalize_compact_id()` forms (`>= 5` normalized chars) of structured `email`, `phone`, `mobile`, `vat`, `iban` from `partners.jsonl` and `email`, `work_email`, `phone`, `work_phone`, `mobile_phone` from `employees.jsonl`.
2. **Unicode-Safe Non-Letter & CamelCase Boundary Matching (`_split_boundary_tokens()`):**
   - Normalize input enum text via `normalize_bilingual_text(_decode_non_markup_entities(val.translate(_ZERO_WIDTH_TABLE)))`, curly-apostrophe folding, and Arabic harakat stripping (`\u064B-\u065F\u0670`).
   - Split on camelCase / acronym boundaries (`(?<=[^\W\d_])(?=[A-Z][a-z])` / `(?<=[a-z\u00DF-\u00FF])(?=[A-Z\u00C0-\u00DE])`) and non-letter runs (`[^\w]|[\d_]` with `re.UNICODE`, keeping accented Latin letters intact so `"Müller-P1"` -> `["müller", "p"]`, `"O'Connor-P1"` -> `["o", "connor", "p"]`, `"Al-Futtaim-P1"` -> `["al", "futtaim", "p"]`).
   - Reject (`return True`) if ANY of the following holds:
     1. Normalized whole string equals an entry in `_auth_exact_company_stems` or `_auth_full_names`.
     2. Any boundary token matches `_auth_person_tokens` or `_auth_distinctive_company_stems`.
     3. Any adjacent token n-gram (`n = 2..4`, space-joined or concatenated) matches `_auth_full_names` or `_auth_compact_full_names`.
     4. Separator-stripped compact enum text (`re.sub(r"[^A-Za-z\u00C0-\u024F\u0600-\u06FF]+", "", norm).casefold()`) contains any `>= 6`-char entry in `_auth_compact_full_names` (catches `"johnsmithp1"`, `"beaconservicesp1"`, `"alfuttaim-p1"`, `"oreillyp1"`).
     5. Casefolded or `_normalize_compact_id()` form contains any entry in `_auth_structured_identifiers`.
     6. Side-effect-free PII regex sweep (`_has_pii_regex_match(val)`) detects any email, `mailto:`, `tel:`, obfuscated/percent-encoded email, IBAN, UAE EID, 15-digit VAT, labelled gov ID, ANZ/GCC phone/landline/service number, ABN, KSA ID, NZ IRD, or AU 9-digit TFN/ACN (running Step 0 decode/strip + `mailto:`/`tel:` + Step-3 regex sweeps **without** Step-1 `_CURRENCY_PREFIX_RE` sentinels and **without** mutating `self.escrow_reverse_map`).
3. **Whole-Zip Hygiene for `studio_mappings.jsonl` (`Gate 5`):**
   - In `scrub_record()` for `studio_mappings.jsonl`, recursively scrub `value_maps` and `defaults` (including nested `list`/`dict` containers valid under `StudioMappingSpec`) rather than copying them verbatim via `_STRUCTURAL_SKIP_KEYS`:
     * For every `(vm_key, vm_dict)` in `value_maps`, determine the associated `x_key` (via `field_aliases` or `vm_key` itself) and `is_pii_key = bool(_PII_KEY_DENYLIST_RE.search(x_key))`. For each `(raw_enum_k, raw_enum_v)`:
       - Key scrubbing: if `is_pii_key` OR `_contains_authoritative_pii_for_declared_enum(str(raw_enum_k))`, replace key with `_mint_custom_token(x_key, str(raw_enum_k))`.
       - Value scrubbing: if `isinstance(raw_enum_v, str)` and `raw_enum_v == str(raw_enum_k)` (identity map), mirror the scrubbed key; else recursively scrub strings/lists/dicts (for PII-denylisted `x_key`, hash any string unless `_is_closed_operational_scalar_str(s.strip())`; for non-denylisted `x_key`, hash any string matching `_contains_authoritative_pii_for_declared_enum(s)`).
     * For every `(dk, dv)` in `defaults`: recursively scrub strings/lists/dicts under the same `is_pii_key` + `_contains_authoritative_pii_for_declared_enum()` predicate.
   - Result: clean operational enums (`"Beacon offline"`, `"Thermal bay urgent"`, `"Sev-1 Critical"`) survive verbatim in both `work_events.jsonl` and `studio_mappings.jsonl`, while PII-bearing enums (`"Acme_Urgent"`, `"JohnSmith-P1"`, `"Al-Futtaim-P1"`, `"O'Connor-P1"`) are hashed identically in both files with **0 raw canary survivors anywhere in `out.zip`**.

---

### 2.3 `DEFECT-2026-009` — Control-Plane Non-Security `hr.employee` EHR Mapping & Verified Non-Engineer MSP Staff-Authority Roster (`GL004`)

#### Root Cause
1. `ArchiveBundleAdapter.load_bundle()` (`graphlode/adapters/archive_bundle.py:362-415`) never applies a `StudioFieldMapper` to `employees.jsonl`, silently defaulting missing/aliased costs (e.g., `x_studio_ehr`) to `Decimal("95.00")`. Neither `adapters/api.py` nor `workbench/api.py` exposes a control-plane surface to map or update engineer `loaded_hourly_cost`.
2. `ArchiveBundleAdapter` (`L694-710`) derives `internal_staff_partner_to_emp` exclusively from `employees.jsonl`, leaving no verified roster for non-engineer MSP commercial approvers (Practice Directors, Account Executives, Operations Managers) to pass `GL004` without fabricating billable engineer rows in `capacity_allocations`.

#### Remediation (Zero New Tables, Strict 4-Role `FORCE RLS`, `GL003`/`GL004`/`GL005` Preserved)

##### Part A: Control-Plane-Only Non-Security `hr.employee` Mapping & Engineer Cost Updates
1. **Strict Non-Security Allowlist (`ControlEmployeeMappingSpec` in `graphlode/adapters/models.py`):**
   - `ALLOWED_CONTROL_EMPLOYEE_FIELDS = frozenset({"loaded_hourly_cost", "hourly_cost", "skill_tags"})`.
   - `ControlEmployeeMappingSpec(_StrictAdapterModel)`:
     * `field_aliases: dict[str, str] = Field(default_factory=dict)`
     * `value_maps: dict[str, dict[str, Any]] = Field(default_factory=dict)`
     * `defaults: dict[str, Any] = Field(default_factory=dict)`
     * `@model_validator`: rejects any key in `field_aliases`, `value_maps`, or `defaults` outside `ALLOWED_CONTROL_EMPLOYEE_FIELDS` (blocking `held_clearances`, `partner_id`, `user_partner_id`, `work_contact_id`, `allowed_tenant_ids`, `shift_minutes_free`, `staff_role`, etc.).
     * Helper `.to_studio_mapping_spec() -> StudioMappingSpec`.
   - Apply `ControlEmployeeMappingSpec` validation inside `ExternalOdooAdapter.__init__(..., employee_field_aliases=...)` (`graphlode/adapters/odoo_rpc.py`).
2. **Fix `"0.00"` Truthiness & `loaded_hourly_cost` Parity (`archive_bundle.py` & `odoo_rpc.py`):**
   - In BOTH `ArchiveBundleAdapter.load_bundle()` (`archive_bundle.py:372`) and `ExternalOdooAdapter.fetch_engineers()` (`odoo_rpc.py:626`), resolve cost deterministically via `_resolve_positive_hourly_cost(rec, default_cost)`: check `rec.get("loaded_hourly_cost")` for a valid finite `Decimal > 0.00`, then `rec.get("hourly_cost")` for a valid finite `Decimal > 0.00`, else `default_cost`.
3. **Reject Tenant-Scoped & In-Zip `hr.employee` Mappings:**
   - `IngestionCoordinator.upsert_studio_mapping()` rejects `mapping.source_model.strip().casefold() == "hr.employee"` with `ValueError`.
   - `graphlode/adapters/api.py` catches `ValueError -> HTTP 400`, `LookupError -> HTTP 404`, `GraphlodeConstraintError -> constraint_error_json (400)`, and `psycopg.errors.UniqueViolation -> HTTP 409` across `put_studio_mapping`, `post_ingest_archive`, `post_odoo_sync`, and all `/control/*` endpoints (zero unhandled `500`s).
   - `ArchiveIngestRequest` adds optional `employee_mapping: ControlEmployeeMappingSpec | None = None`. In `POST /rpc/v1/ingest/archive`:
     * If `request.employee_mapping is not None` and `not request.sync_engineers`, return HTTP `400`.
     * If `request.employee_mapping is not None` and `not control_dsn`, return HTTP `503`.
     * Pass `control_employee_mapping=request.employee_mapping` into `archive_adapter.load_bundle(...)`.
4. **Direct Control-Plane Engineer Cost Endpoint (`graphlode/adapters/api.py` + `ingestion.py`):**
   - Models (`graphlode/adapters/models.py`):
     * `EngineerCostUpdateItem(_StrictAdapterModel)`: `engineer_id: str = Field(min_length=1, max_length=128)`, `loaded_hourly_cost: Decimal = Field(gt=Decimal("0.00"), le=Decimal("99999999.99"), allow_inf_nan=False)` (quantized to `0.01`), `skill_tags: list[str] | None = None`.
     * `EngineerCostBatchUpdateRequest(_StrictAdapterModel)`: `items: list[EngineerCostUpdateItem] = Field(min_length=1, max_length=200)`.
     * `EngineerCostBatchUpdateResponse(_StrictAdapterModel)`: `updated_count: int`, `updated_engineer_ids: list[str]`.
   - Route: `PUT /rpc/v1/ingest/control/engineers/costs` (`X-Graphlode-Internal-Token` + `control_dsn` required, else HTTP `503`).
   - Executes atomically in a single `control_dsn` (`graphlode_control`) transaction: locks each `engineer_id` `FOR UPDATE`; raises `LookupError` (`404`) if missing, raises `ValueError` (`400`) if `staff_role <> 'ENGINEER'`, updates `loaded_hourly_cost` (and `skill_tags` if supplied), and commits atomically.

##### Part B: Verified Non-Engineer MSP Staff-Authority Roster (`0012_staff_authority_and_approvers.sql`, `0` New Tables)
1. **Additive Schema Evolution & System-Scoped Symmetric Database Guards (`0012_staff_authority_and_approvers.sql`):**
   - `0` new tables (`6` `graphlode` + `3` `graphlode_ops` preserved).
   - Add `IMMUTABLE` SQL normalizer `graphlode.normalize_partner_ref(p_ref TEXT, p_tenant_id TEXT DEFAULT NULL) RETURNS TEXT`:
     * Trims whitespace; when `p_tenant_id` is non-empty and trimmed string starts with `p_tenant_id || ':'`, strips that prefix (handling `ArchiveBundleAdapter`'s `f"{tid}:{pid_str}"` `external_tenant_ref` format); strips any case-insensitive leading `'res.partner:'` or `'partner:'` prefix; trims again and returns `NULL` if empty.
     * Explicit ACLs: `REVOKE ALL ON FUNCTION graphlode.normalize_partner_ref(TEXT, TEXT) FROM PUBLIC; GRANT EXECUTE ON FUNCTION graphlode.normalize_partner_ref(TEXT, TEXT) TO graphlode_owner, graphlode_control, graphlode_app;`.
   - Add columns to `graphlode.capacity_allocations` (owned by `graphlode_owner`, `FORCE RLS` write-locked strictly to `graphlode_control` / `graphlode_owner`):
     * `staff_role TEXT NOT NULL DEFAULT 'ENGINEER' CHECK (staff_role IN ('ENGINEER', 'COMMERCIAL_APPROVER'))`
     * `partner_ref TEXT`
     * `commercial_partner_ref TEXT`
   - Add table check constraint `chk_commercial_approver_non_billable`:
     ```sql
     CHECK (
         staff_role <> 'COMMERCIAL_APPROVER'
         OR (
             shift_minutes_free = 0
             AND held_clearances = '{}'::text[]
             AND partner_ref IS NOT NULL
             AND graphlode.normalize_partner_ref(partner_ref, NULL) IS NOT NULL
             AND commercial_partner_ref IS NOT NULL
             AND graphlode.normalize_partner_ref(commercial_partner_ref, NULL) IS NOT NULL
         )
     )
     ```
   - Add expression partial unique index:
     ```sql
     CREATE UNIQUE INDEX IF NOT EXISTS uq_capacity_allocations_sys_partner_ref
         ON graphlode.capacity_allocations (
             external_system,
             graphlode.normalize_partner_ref(partner_ref, NULL)
         )
         WHERE partner_ref IS NOT NULL
           AND graphlode.normalize_partner_ref(partner_ref, NULL) IS NOT NULL;
     ```
   - **Symmetric `external_system`-Scoped Customer-Partner Separation Triggers (Both Ordering Directions):**
     * Both functions are `SECURITY DEFINER`, owned by `graphlode_owner`, `SET search_path = pg_catalog, graphlode`, `REVOKE ALL FROM PUBLIC, graphlode_app, graphlode_control`, and save/restore `graphlode.directory_lookup` both on return and inside `EXCEPTION WHEN OTHERS` before `RAISE;` (matching `0009`).
     * `trg_enforce_staff_approver_separation` (`BEFORE INSERT OR UPDATE ON graphlode.capacity_allocations`): whenever `NEW.partner_ref` or `NEW.commercial_partner_ref` normalizes non-null, checks `graphlode.tenants t WHERE t.external_system = NEW.external_system` and rejects with `GL004` (`WaiverExpiredError`, `reason = 'customer_tenant_partner_forbidden_in_staff_roster'`) if either matches `graphlode.normalize_partner_ref(t.external_tenant_ref, t.tenant_id)` or `graphlode.normalize_partner_ref(t.external_tenant_ref, NULL)`.
     * `trg_enforce_tenant_not_staff_partner` (`BEFORE INSERT OR UPDATE ON graphlode.tenants`, firing alphabetically after `trg_00_tenant_context` so `GL007` precedence is preserved): checks `graphlode.capacity_allocations ca WHERE ca.external_system = NEW.external_system` and rejects with `GL004` (`WaiverExpiredError`, `reason = 'customer_tenant_partner_forbidden_in_staff_roster'`) if the tenant's normalized `external_tenant_ref` matches `normalize_partner_ref(ca.partner_ref, NULL)` or `normalize_partner_ref(ca.commercial_partner_ref, NULL)`.
     * Scoping both triggers by `external_system` eliminates both cross-system `GL004` authority leaks and live Odoo `base.main_partner` (`id=1`) collisions with synthetic `archive_bundle` fixtures.
   - **Database-Boundary `GL003` Ineligibility of `COMMERCIAL_APPROVER` in `conservation_ledger`:**
     * Recreate `VOLATILE` `graphlode.fn_verify_conservation_batch()` carrying forward every `0010`/`0011` check (`v_batch_count < 2` `GL001`, `signed_terms_sha256` `GL002`, `GL004`, `GL005`, `GL006`).
     * Update **BOTH**:
       1. Outer single-pass `v_fail_gl003` aggregate: `ca.engineer_id IS NULL OR ca.staff_role <> 'ENGINEER' OR NOT (COALESCE(t.required_clearances, '{}') <@ COALESCE(ca.held_clearances, '{}'))`.
       2. Inner `IF v_fail_gl003 THEN FOR v_eng_rec` loop: `SELECT ca.held_clearances, ca.staff_role INTO v_held_clearances, v_staff_role ...`; check `IF NOT FOUND` -> `GL003`, then `ELSIF v_staff_role <> 'ENGINEER'` -> `GL003` (`'reason', 'non_engineer_staff_role_ineligible'`, `'staff_role', v_staff_role`), then `ELSIF NOT (v_req_clearances <@ COALESCE(v_held_clearances, '{}'))` -> `GL003`.
     * Even when `required_clearances = '{}'` and under `SET CONSTRAINTS ALL IMMEDIATE`, a `COMMERCIAL_APPROVER` can NEVER be used as `conservation_ledger.engineer_id`.
   - **50-Ticket Probe Protection (`graphlode_ops.probe_candidate_batches`):**
     * Recreate `graphlode_ops.probe_candidate_batches(JSONB)` (`VOLATILE`, `SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED`, owned by `graphlode_owner`, `REVOKE ALL FROM PUBLIC, graphlode_control; GRANT EXECUTE TO graphlode_app`) adding `AND ca.staff_role = 'ENGINEER'` to the `v_eff_eng` `SELECT`.
   - Update `graphlode/db/errors.py`: add accurate `_summary()` and `_remediation()` branches on `ClearanceMismatchError` (`reason == "non_engineer_staff_role_ineligible"`) and `WaiverExpiredError` (`reason == "customer_tenant_partner_forbidden_in_staff_roster"`).
2. **Control-Plane Staff-Approver Registration & Roster Endpoints (`graphlode/adapters/api.py` + `ingestion.py`):**
   - Exact Pydantic contracts (`graphlode/adapters/models.py`):
     * `StaffApproverRegistrationSpec(_StrictAdapterModel)`: `approver_id: str = Field(min_length=1, max_length=128)` (stripped), `external_system: str = Field(default="archive_bundle", pattern=r"^[a-z][a-z0-9_]{1,31}$")`, `partner_ref: str = Field(min_length=1, max_length=128)` (validated non-empty after `normalize_partner_ref`), `commercial_partner_ref: str = Field(min_length=1, max_length=128)` (validated non-empty after `normalize_partner_ref`), `allowed_tenant_ids: list[str] | None = None` (each validated via `validate_tenant_slug`).
     * `StaffApproverBatchRequest(_StrictAdapterModel)`: `approvers: list[StaffApproverRegistrationSpec] = Field(min_length=1, max_length=200)`.
     * `StaffApproverBatchResponse(_StrictAdapterModel)`: `registered_count: int`, `approver_ids: list[str]`.
     * `ControlStaffRosterItem(_StrictAdapterModel)`: `engineer_id: str`, `staff_role: Literal["ENGINEER", "COMMERCIAL_APPROVER"]`, `external_system: str`, `external_engineer_ref: str`, `partner_ref: str | None = None`, `commercial_partner_ref: str | None = None`, `loaded_hourly_cost: Decimal`, `shift_minutes_free: int`, `held_clearances: list[str]`, `skill_tags: list[str]`, `allowed_tenant_ids: list[str] | None = None`.
     * `ControlStaffRosterResponse(_StrictAdapterModel)`: `items: list[ControlStaffRosterItem]`.
   - Routes (`X-Graphlode-Internal-Token` + `control_dsn` required, else HTTP `503`):
     * `PUT /rpc/v1/ingest/control/staff_approvers`:
       1. Runs `external_system`-scoped customer-tenant pre-check via **`pool` (`graphlode_app`)** querying `SELECT tenant_id, external_system, external_tenant_ref FROM graphlode_ops.list_tenant_directory()` (NEVER via `graphlode_control`), raising `WaiverExpiredError` (`GL004`, `reason="customer_tenant_partner_forbidden_in_staff_roster"`) on collision so HTTP `400` responses match the DB trigger identically.
       2. Opens atomic transaction on **`control_dsn` (`graphlode_control`)**: checks `engineer_id` and `(external_system, external_engineer_ref)` (`f"approver:{approver_id}"`) for collision with `'ENGINEER'` rows (`ValueError` -> HTTP `400`), checks normalized `(external_system, partner_ref)` for collision with a different `engineer_id` (HTTP `409`), and upserts `ON CONFLICT (external_system, external_engineer_ref) DO UPDATE` with `staff_role = 'COMMERCIAL_APPROVER'`, `shift_minutes_free = 0`, `held_clearances = '{}'`, `skill_tags = '{}'`, `loaded_hourly_cost = 1.00`.
     * `GET /rpc/v1/ingest/control/staff`: optional query `?staff_role=ENGINEER|COMMERCIAL_APPROVER`; queries `graphlode.capacity_allocations` via `control_dsn` ordered by `staff_role, engineer_id`.
   - `IngestionCoordinator.sync_engineers()`:
     * Pre-checks `capacity_allocations` for `'COMMERCIAL_APPROVER'` collisions on `engineer_id`, `(external_system, external_engineer_ref)`, and normalized `(external_system, partner_ref)` (`ValueError` -> HTTP `400`).
     * Persists `staff_role = 'ENGINEER'` and `partner_ref = COALESCE(EXCLUDED.partner_ref, graphlode.capacity_allocations.partner_ref)`.
     * In `ingest_bundle()`, pre-checks `bundle.engineers` `partner_ref` against same-`external_system` `bundle.tenants` normalized `external_tenant_ref` before calling `sync_engineers()`.
   - `IngestionCoordinator._upsert_timesheet()` (`ingestion.py:1659`): add `AND staff_role = 'ENGINEER'` so timesheets citing a `COMMERCIAL_APPROVER` emit `unknown_engineer_ref`.
3. **Fail-Closed `GL004` Resolution in `ArchiveBundleAdapter` & `ExternalOdooAdapter`:**
   - Neither adapter ever trusts `chatter.jsonl.author_is_internal_staff` or `mail.message` boolean flags.
   - Shared Python helper `normalize_partner_ref(raw: Any, tenant_id: str | None = None) -> str | None` extracts m2o list `[id, name]` -> `str(id)`, strips whitespace, strips optional `<tenant_id>:` prefix, and strips optional case-insensitive `res.partner:` / `partner:` prefix.
   - `ArchiveBundleAdapter.load_bundle(..., control_employee_mapping: ControlEmployeeMappingSpec | None = None, verified_staff_approvers: Sequence[ControlStaffRosterItem] | None = None)`:
     1. Scans **all** `partner_rows` (including `is_company=False` child contacts!) **before** `employee_rows` to collect normalized `customer_partner_ids` and `customer_root_comm_ids`.
     2. Parses `employee_rows` applying only `control_employee_mapping.to_studio_mapping_spec()` (if provided), checking `partner_id`, `user_partner_id`, and `work_contact_id`; if normalized `partner_ref` is in `customer_partner_ids | customer_root_comm_ids`, strips `partner_ref` (`None`) and excludes that employee from BOTH `staff_partner_to_emp` and `emp_ref_to_partner`.
     3. Evaluates `verified_staff_approvers` per tenant `tid`: accepts an approver iff `staff_role == "COMMERCIAL_APPROVER"`, `external_system == "archive_bundle"`, neither normalized `partner_ref` nor normalized `commercial_partner_ref` is in `customer_partner_ids | customer_root_comm_ids`, and `allowed_tenant_ids is None or tid in allowed_tenant_ids`.
     4. Normalizes `crow.get("author_id")` via `normalize_partner_ref(...)` and resolves each chatter row's `author_is_internal_staff` strictly via per-tenant normalized staff maps (never `row["author_is_internal_staff"]`), populating `author_employee_ref` with the matched engineer ref or `approver_id`.
   - `ExternalOdooAdapter.fetch_tenant_delta(..., verified_staff_approvers: Sequence[ControlStaffRosterItem] | None = None)`:
     * Fetches customer child contacts (`[["commercial_partner_id", "=", partner_int_id]]`) and `res.partner` records (`fields=["id", "commercial_partner_id", "parent_id", "is_company"]`) for all `mail.message.author_id`s.
     * Excludes any partner whose normalized `id` or `commercial_partner_id` belongs to ANY customer root company in `partner_rows` or current tenant child contacts.
     * Filters `verified_staff_approvers` strictly to `external_system == "odoo_ext"`, `staff_role == "COMMERCIAL_APPROVER"`, and `allowed_tenant_ids is None or tid in allowed_tenant_ids`, AND fails closed for any approver whose live Odoo `author_partner.commercial_partner_id` does not equal `normalize_partner_ref(approver.commercial_partner_ref)`.
     * Builds a per-call staff map without mutating `self._staff_partner_to_emp` across tenants.
   - **Forwarding Persisted `COMMERCIAL_APPROVER` Rows in BOTH Ingestion Paths:**
     * `IngestionCoordinator.load_verified_staff_approvers(target_tids=..., external_system=...)` reads via `control_dsn` when configured, or iterates `target_tids` binding `graphlode.tenant_id` on `pool` when `control_dsn is None` (note: brand-new unseen tenants ingested with `tenant_id=None` require `control_dsn`).
     * `POST /rpc/v1/ingest/archive` (`graphlode/adapters/api.py`) loads `verified_staff_approvers` (`external_system="archive_bundle"`) and passes them into `archive_adapter.load_bundle(...)`.
     * `IngestionCoordinator.sync_from_external_odoo()` (`graphlode/adapters/ingestion.py:1809-1837`) calls `self.load_verified_staff_approvers(target_tids=[tid], external_system="odoo_ext")` prior to Stage-1 RPC fetches and forwards `verified_staff_approvers=...` into `adapter.fetch_tenant_delta(...)`.
4. **Exclusion from `cleared_responders` and EGM Engineer Snapshots:**
   - `graphlode/runtime/fast_cards.py`: add `staff_role = 'ENGINEER' AND` to `cleared_responders` SQL query.
   - `graphlode/runtime/egm_loop.py`: add `WHERE staff_role = 'ENGINEER'` to `_load_step_a_snapshot()`'s `capacity_allocations` query.

---

### 2.4 `DEFECT-2026-010` — `BilingualMsaParser` Alphanumeric Clause Codes, Linear-Time Hourly Rate Schedules & Screen B Terms Edit

#### Root Cause
1. `_CLAUSE_HEADER_RE` (`graphlode/adapters/msa_parser.py:53-56`) matches only `^(Clause|Section|Article|Schedule|البند|المادة|الملحق) <digit>...`, collapsing SOWs with shorthand (`A1`, `A2.1`, `R1`, `Annex A`) or structured alphanumeric (`ACME-SCOPE-01`, `ACME-EXCL-03`, or scrubbed `ORG_<10HEX>-EXCL-03`) headings into a single `"1.0"` clause.
2. `_RATE_TIER_RE` (`L63-66`) matches only literal enum keys (`STANDARD AUD 245.00`), missing natural-language hourly schedules (`AUD 245.00 per hour (standard)`, `after-hours rate of AUD 365.00/hr`, `hourly rate: AUD 245.00`, Arabic `للساعة`).
3. `_CLAUSE_REF_RE` (`graphlode/adapters/chatter.py:33-35`) matches only numeric clause references, missing `per ACME-EXCL-03`, `per ORG_<10HEX>-EXCL-03`, or `Clause A2`.
4. Screen B lacks a verification/edit surface to confirm or correct an agreement's `archetype`, `rate_card_matrix`, or `prepaid_hours_cap` when rates live only inside attachments.

#### Remediation
1. **Shared Structured Alphanumeric Code Pattern (Raw + Scrubbed `ORG_<10HEX>`):**
   - `_STRUCT_CLAUSE_BODY = r"(?:ORG_[0-9A-F]{10}|[A-Z]{2,8})-[A-Z]{2,12}-[0-9]{1,4}"` (fixed-length `ORG_[0-9A-F]{10}` ensures scrubbed `ACME-EXCL-03` -> `ORG_A1B2C3D4E5-EXCL-03` parses identically in both `BilingualMsaParser` and `ChatterSanitizer`, with zero ReDoS and zero false match on bare `ORG_<10HEX>`).
   - `_NON_CLAUSE_PREFIX_GUARD = r"(?!(?:AGR|SO|TKT|TASK|INC|CHG|PRB|REQ|WO|PO|INV|REF|MSG|TS|CR|SR|ISO)-)"`.
2. **Alphanumeric Clause Segmentation (`graphlode/adapters/msa_parser.py`):**
   - Replace `_CLAUSE_HEADER_RE` with a single-pass, linear-time `re.MULTILINE` pattern (no global `re.IGNORECASE`) with **named capture groups** and bounded dot-suffix repetitions (`{0,6}`):
     * **Branch 1 (`kw_code` — EN/AR keywords):**
       `(?:(?i:Clause|Section|Article|Schedule)|البند|المادة|الملحق)[ \t]+(?P<kw_code>[A-Za-z]?[0-9]{1,4}(?:\.[0-9A-Za-z]{1,8}){0,6}|(?:ORG_[0-9A-F]{10}|[A-Z]{2,8})-[A-Z]{2,12}-[0-9]{1,4})(?![A-Za-z0-9-])[^\n]*`
     * **Branch 2 (`annex_code` — Annex header):**
       `(?i:Annex)[ \t]+(?P<annex_code>[A-Z](?:\.[0-9]{1,3}){0,4}|[0-9]{1,3}(?:\.[0-9A-Za-z]{1,4}){0,4})(?=[ \t]*(?:[.:–—-][ \t]*\S|[ \t]+[A-Z\u0600-\u06FF]))[^\n]*` -> normalized `f"Annex {annex_code}"`
     * **Branch 3 (`struct_code` — Structured alphanumeric clause code):**
       `(?!(?:AGR|SO|TKT|TASK|INC|CHG|PRB|REQ|WO|PO|INV|REF|MSG|TS|CR|SR|ISO)-)(?P<struct_code>(?:ORG_[0-9A-F]{10}|[A-Z]{2,8})-[A-Z]{2,12}-[0-9]{1,4})(?![A-Za-z0-9-])(?=[ \t]*(?:[.:–—-][ \t]*\S|[ \t]+[A-Z\u0600-\u06FF]))[^\n]*`
     * **Branch 4 (`short_code` — Shorthand section code):**
       `(?!(?:P[0-4]|L[1-4]|S[0-4]|Q[1-4]|E[1-5])(?![.][0-9]))(?P<short_code>[A-Z][0-9]{1,2}(?:\.[0-9A-Za-z]{1,6}){0,4})(?=[ \t]*(?:[.:–—-][ \t]*\S|[ \t]+[A-Z\u0600-\u06FF]))[^\n]*`
3. **Priority-Ordered Alphanumeric Clause Ref Extraction (`graphlode/adapters/chatter.py`):**
   - Extract `waived_clause_ref` in deterministic priority order:
     1. Explicit keyword reference (`Clause|Section|Article|Schedule|Annex|البند|المادة|الملحق` + numeric, `Annex <X>`, shorthand, or `(?:ORG_[0-9A-F]{10}|[A-Z]{2,8})-[A-Z]{2,12}-[0-9]{1,4}`; formats `Annex <X>` as `f"Annex {code}"`).
     2. Cued shorthand/structured reference (`(?i:\b(?:per|under|see)\s+)` + `_NON_CLAUSE_PREFIX_GUARD` + structured code OR non-`P0-4`/`L1-4`/`S0-4`/`Q1-4`/`E1-5` shorthand code), iterating with `finditer()` and skipping any match equal to `external_agreement_ref` or `external_event_ref`.
     3. Bare structured code `\b` + `_NON_CLAUSE_PREFIX_GUARD` + `(?P<bare_code>(?:ORG_[0-9A-F]{10}|[A-Z]{2,8})-[A-Z]{2,12}-[0-9]{1,4})(?![A-Za-z0-9-])`, iterating with `finditer()` and skipping any token equal to `external_agreement_ref` or `external_event_ref`.
4. **Bounded Linear-Time Span-Claimed Hourly-Only Rate Extraction (`graphlode/adapters/msa_parser.py`):**
   - **Exact Amount Regex (no 10x truncation on `>= 4`-digit uncomma'd rates):**
     `(?:[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]{1,2})?|[0-9]{1,6}(?:\.[0-9]{1,2})?)(?![0-9,.])` (strip commas before `Decimal(...)`, enforce finite `> 0.00`); supported currencies: `AUD|NZD|AED|SAR|QAR|BHD|KWD|OMR|USD|EUR|GBP|A\$|NZ\$|US\$|\$|ريال|درهم`.
   - **Unconditional Non-Rate Qualifier Guard (`_NON_RATE_QUALIFIER_RE`):**
     `\b(?:cap|capped|retainer|penalty|penalties|credit|credits|maximum|minimum|annual|annum|monthly|month|fixed|damages|fine|fines|covered|included|outside)\b` — checked **unconditionally BEFORE tier assignment** on:
     * Preceding 28-char same-fragment (`[^.;\n]`) window in Pass 1 (`"SLA breach penalty of AUD 500.00 per hour (after hours)"` -> rejected!).
     * Gap window AND preceding 24-char same-fragment window in Pass 2.
     * Both preceding 28-char AND trailing 28-char same-fragment windows in Pass 3 (`"After-hours hourly rate: AUD 50,000.00 per annum"` / `"After-hours penalty hourly fee: AUD 500.00"` -> rejected!).
   - **Precedence & Claimed Spans (`claimed_amount_spans: list[tuple[int, int]]`):**
     * **Pass 0 (Exact enum `_RATE_TIER_RE`):** e.g., `STANDARD AUD 245.00` (existing v0.1.0–v0.1.2 behavior; claims span first).
     * **Pass 1 (Pattern A — Amount + Explicit Hourly Suffix + Tight Tier Label):**
       Currency+amount (or amount+currency) + hourly suffix (`/hr`, `/hour`, `per hour`, `hourly`, `للساعة`, `في الساعة`) + tight connector `[ \t]*(?:\([ \t]*|(?:for|during|in)[ \t]+)?` + tier label (with unconditional preceding non-rate qualifier check).
     * **Pass 2 (Pattern B — Tier Label + Tight Rate Connector + Amount + Explicit Hourly Suffix):**
       Gap strictly `[^.,;()\n]{0,32}`, skipping already-claimed spans and rejecting intermediate tier labels or non-rate qualifiers.
     * **Pass 3 (Pattern C — Explicit Rate-Phrase Hourly Prefix + Currency-Qualified Amount):**
       Explicit prefix `(?:hourly[ \t]+(?:rate|fee|billing[ \t]+rate|charge)|rate[ \t]+per[ \t]+hour|سعر[ \t]+الساعة|الأجر[ \t]+للساعة)[ \t]*(?:(?:of|is|at)[ \t]+)?[:=-]?[ \t]*` + currency+amount (or amount+currency), skipping already-claimed spans. Runs unconditional prefix+suffix non-rate qualifier check FIRST, then inspects up to 40 chars preceding the prefix on the same fragment (`[^.;\n]`) for a tier label (matching both `"after-hours hourly rate: AUD 365.00"` and `"After-hours support carries an hourly rate: AUD 365.00"`), defaulting to `"STANDARD"` only when no tier label appears. Never overwrites an already-extracted tier key.
   - Regression test verifies 100 KiB adversarial input completes in `< 50 ms`, `SAR 1200.00` parses as `1200.00` (not `120.00`), and retainers/caps/penalties/credits never enter `rate_overrides`.
5. **Screen B Agreement Terms & Rate-Card Edit Surface (`graphlode/workbench/*`):**
   - Route: `PUT /rpc/v1/workbench/tenants/{tenant_id}/agreements/{agreement_id}/terms` (same `_exec_rpc(mutating=True)` auth + CSRF guard as `studio_mapping` and `sign_off`).
   - Exact Pydantic contracts (`graphlode/workbench/models.py`):
     * `AgreementTermsUpdateRequest(_StrictModel)`:
       - `archetype: AgreementArchetype | None = None`
       - `rate_card_matrix: dict[str, Decimal] | None = None` — full replace when supplied; validator requires non-empty dict, keys subset of `{"STANDARD", "AFTER_HOURS", "WEEKEND_HOLIDAY", "FRIDAY_PRAYER_WINDOW"}`, `"STANDARD"` key present, every value finite (`allow_inf_nan=False`), `> Decimal("0.00")`, `<= Decimal("99999999.99")`, quantized to `Decimal("0.01")`.
       - `prepaid_hours_cap: Decimal | None = Field(default=None, ge=Decimal("0.00"), le=Decimal("99999999.99"), allow_inf_nan=False)` (quantized to `0.01`).
       - `monthly_mrr: Decimal | None = Field(default=None, ge=Decimal("0.00"), le=Decimal("999999999999.99"), allow_inf_nan=False)` (quantized to `0.01`).
       - `target_ehr_floor: Decimal | None = Field(default=None, gt=Decimal("0.00"), le=Decimal("99999999.99"), allow_inf_nan=False)` (quantized to `0.01`).
       - `@model_validator`: at least one field must be non-`None`.
     * `AgreementTermsUpdateResponse(_StrictModel)`: `tenant_id: str`, `agreement_id: UUID`, `external_agreement_ref: str`, `archetype: AgreementArchetype`, `monthly_mrr: Decimal`, `target_ehr_floor: Decimal`, `prepaid_hours_cap: Decimal`, `rate_card_matrix: dict[str, Decimal]`, `ruleset_status: Literal["DRAFT_UNVERIFIED", "SDM_SIGNED_OFF"]`, `terms_changed: bool`, `sign_off_demoted: bool`, `current_terms_sha256: str`, `latency_us: int`.
   - Service (`WorkbenchService.update_agreement_terms()` in `graphlode/workbench/service.py`):
     * Inside `with p_inst.connection()` under `FORCE RLS` + `pg_advisory_xact_lock(hashtextextended(tid, 0))`, locks target agreement row `FOR UPDATE`, snapshots `prior_sha = COALESCE(NULLIF(pg_catalog.btrim(signed_terms_sha256), ''), graphlode.compute_agreement_terms_sha256(%s, agreement_id))`, updates changed columns (`rate_card_matrix` serialized as sorted 2-decimal strings), recomputes `post_sha = graphlode.compute_agreement_terms_sha256(tid, agreement_id)`.
     * If `was_signed_off` and `post_sha != prior_sha`, demotes `ruleset_status = 'DRAFT_UNVERIFIED'`, clears `signed_off_by`/`signed_off_at`/`signed_terms_sha256`, sets `sign_off_demoted = True`.
     * Commits and **exits** `with p_inst.connection()` **before** calling `coord.merge_tenant_diagnostics(...)` (`agreement_sign_off_demoted`), preventing `pool_max_size=1` deadlock.
   - UI (`graphlode/workbench/templates.py` & `graphlode/workbench/static/workbench.js`):
     * Render compact Screen B "Verify / Edit Agreement Terms & Rate Card" form only when `state.agreements` is non-empty, with `_esc(...)`-escaped `data-archetype`, `data-mrr`, `data-ehr-floor`, `data-prepaid-cap`, `data-rate-card` attributes on `<option>` elements synced via `change` listener in `workbench.js`.
     * Omit blank optional inputs from the JSON body in `workbench.js`. Zero `action=`, `style=`, `on*=`, or inline `<script>` (100% `_StrictDomSecurityAuditor` & CSP `'self'` compliant).

---

### 2.5 `DEFECT-2026-011` — Black-Box RPC Contract to Stage `OPEN` `triage_queue` Items for `P3`/`P4` Events

#### Root Cause
In `v0.1.2`, `POST /rpc/v1/ingest/archive` creates `0` `triage_queue` rows, `POST /rpc/v1/runtime/fast_card` rejects `P3`/`P4` events, and `POST /rpc/v1/runtime/triage_event` ignores `defer_settlement=True` for `P3`/`P4` (`egm_loop.py:1535`), leaving external black-box harnesses with no official `/rpc/v1/*` path to stage unsettled `P3`/`P4` events into `triage_queue` for settlement via `POST /rpc/v1/runtime/triage_queue/{triage_id}/resolve`.

#### Remediation (Both Option 1 & Option 2 Backed by One Idempotent Helper)
1. **Exact Pydantic Contracts (`graphlode/runtime/models.py`):**
   - `TriageStageStatus = Literal["OPEN", "AUTO_COMMITTED", "APPROVED", "REJECTED", "SUPERSEDED", "AWAITING_TIMESHEETS", "ALREADY_SETTLED", "NEGATIVE_DRIFT"]`
   - `TriageQueueStageRequest(_StrictModel)` (`extra="forbid"`, rejecting caller-supplied `proposed_payload` or `candidate_dry_run_request`):
     * `tenant_id: str`
     * `event_ids: list[UUID] = Field(min_length=1, max_length=200)`
     * `reason: str = Field(default="external_triage_stage", min_length=1, max_length=256)` — `@field_validator` strips whitespace, rejects empty strings, and rejects ASCII control characters (`< 0x20` or `0x7f`).
   - `TriageQueueStageItem(_StrictModel)`: `event_id: UUID`, `triage_id: UUID | None = None`, `status: TriageStageStatus`, `created: bool`.
   - `TriageQueueStageResponse(_StrictModel)`: `tenant_id: str`, `items: list[TriageQueueStageItem]`, `latency_us: int`.
2. **Shared Server-Authoritative Staging Helper (`EgmRuntimeEngine.stage_triage_events()` in `graphlode/runtime/egm_loop.py`):**
   - Calls `tid = validate_tenant_slug(request.tenant_id)`.
   - Opens a single `FORCE RLS`-scoped transaction (`SET LOCAL lock_timeout = '250ms'`, `SET LOCAL statement_timeout = '2s'`, `set_config('graphlode.tenant_id', tid, true)`, `pg_advisory_xact_lock(hashtextextended(tid, 0))`).
   - Queries `SELECT event_id, agreement_id FROM graphlode.work_events WHERE tenant_id = %s AND event_id = ANY(%s::uuid[])` for **all** requested `event_ids` **before** any `INSERT`. If any requested `event_id` is absent (including cross-tenant UUIDs), rolls back with zero side effects and raises `LookupError` (HTTP `404`).
   - For each deduplicated `event_id` (preserving request order):
     * Calls `st_code, unsettled_map, sha16 = compute_unsettled_by_engineer(cur, tid, ev_id)`.
     * If `st_code != "UNSETTLED"` (`"AWAITING_TIMESHEETS"`, `"ALREADY_SETTLED"`, `"NEGATIVE_DRIFT"`): does NOT insert and appends `TriageQueueStageItem(event_id=ev_id, triage_id=None, status=st_code, created=False)`.
     * If `st_code == "UNSETTLED"`: executes `INSERT INTO graphlode_ops.triage_queue (...) VALUES (...) ON CONFLICT (tenant_id, idempotency_key) DO NOTHING RETURNING triage_id, status` with `idempotency_key = f"egm_check:{ev_id}:{sha16}"`, `episode_id = NULL`, and server-computed `proposed_payload` (`reason`, `unsettled_by_engineer`, `unsettled_sha16`, `candidate_dry_run_request: None`, `goldfish_verdict: None`, `last_gl_code: None`, `last_constraint_detail: None`).
     * On `DO NOTHING` conflict, queries `SELECT triage_id, status FROM graphlode_ops.triage_queue WHERE tenant_id = %s AND idempotency_key = %s` and returns `created=False`, guaranteeing existing `OPEN` rows and their `candidate_dry_run_request` are **never clobbered** and `conservation_ledger` is **never mutated**.
3. **Option 1 Endpoint (`POST /rpc/v1/runtime/triage_queue/stage` in `graphlode/runtime/api.py`):**
   - Mounted on the `X-Graphlode-Internal-Token`-guarded `/rpc/v1/runtime` router (never Workbench cookie auth).
   - Maps `LookupError -> 404`, `GraphlodeConstraintError -> constraint_error_json (400)`, `(ValidationError, ValueError) -> 400`.
4. **Option 2 Compatibility (`defer_settlement=True` on `POST /rpc/v1/runtime/triage_event` for `P3`/`P4`):**
   - In `_load_step_a_snapshot()`, immediately after `compute_unsettled_by_engineer()` (before heavy snapshot/AGE queries), when `defer_settlement is True` and `priority_level in ("P3", "P4")`, record the `early_state` / `unsettled_map` / `sha16` and **exit/rollback the read `with pool.connection()` block FIRST** (preventing `pool_max_size=1` deadlock):
     * If `st_code in ("AWAITING_TIMESHEETS", "ALREADY_SETTLED")`: return existing `EARLY_EXIT` response (`outcome=st_code`).
     * If `st_code == "UNSETTLED"`: call the `ON CONFLICT (tenant_id, idempotency_key) DO NOTHING` staging helper (`reason="deferred_p3_p4_triage"`) without invoking the planner or mutating `conservation_ledger`, returning `TriageEventResponse(tenant_id=tid, event_id=ev_id, outcome="ESCALATED_CHECK_REQUIRED", triage_id=triage_id, verify_verdict="CHECK_REQUIRED", latency_us=...)`.
     * If `st_code == "NEGATIVE_DRIFT"`: stage via `ON CONFLICT (tenant_id, idempotency_key) DO NOTHING` (`reason="negative_unsettled_drift"`) so existing `OPEN` rows are never clobbered, returning `outcome="ESCALATED_CHECK_REQUIRED"`, `triage_id=triage_id`, `verify_verdict="CHECK_REQUIRED"`.
   - When `defer_settlement` is `None` or `False` on `P3`/`P4`, existing auto-triage behavior is 100% preserved.
5. **Sibling `OPEN` Supersession & End-to-End Resolution Integrity (`graphlode/runtime/api.py`):**
   - Inside `_commit_explicit_settlement()` (`runtime/api.py:302-315`), after updating the resolved `triage_id` to `'APPROVED'`, ALSO supersede any remaining sibling `OPEN` rows for the same `(tenant_id, event_id)` (`AND triage_id <> %s`, setting `status = 'SUPERSEDED', updated_at = now(), resolved_at = now()`), matching `EgmRuntimeEngine._close_open_event_triage_rows()` so no duplicate/stale `OPEN` rows linger after settlement.
   - Resolving a staged `triage_id` via `POST /rpc/v1/runtime/triage_queue/{triage_id}/resolve` (`action="APPROVE"`, explicit `settlement_request`) enforces `forbid_commit_domain_entities=True`, `require_timesheets_on_commit=True`, `GL001`–`GL009`, and server-computed `economic_value`, producing `qbr_pack.json` with `scorecard.chain_proof.valid == True` (via `graphlode.verify_chain_integrity()`).

---

## 3. Explicit File Write Allowlist (`3 Create`, `30 Modify`, `0 Delete` = `33` Files)

| Action | File Path | Purpose |
| :--- | :--- | :--- |
| Create | `docs/designs/08_v0_1_3_enclave_c_intake_hardening.md` | This EGM specification |
| Create | `sql/migrations/0012_staff_authority_and_approvers.sql` | `normalize_partner_ref` (explicit ACLs), `capacity_allocations` `staff_role`/`partner_ref`/`commercial_partner_ref`, system-scoped symmetric customer-partner triggers on `capacity_allocations` & `tenants`, `GL003` `COMMERCIAL_APPROVER` ledger guard, and `probe_candidate_batches` `staff_role = 'ENGINEER'` filter (`0` new tables) |
| Create | `tests/adapters/test_v0_1_3_intake_hardening.py` | Failing-first regression tests for `DEFECT-2026-007`, `DEFECT-2026-009`, and `DEFECT-2026-010` |
| Modify | `SITEMAP.md` | Register `08_v0_1_3_enclave_c_intake_hardening.md` |
| Modify | `docs/designs/SITEMAP.md` | Register `08_v0_1_3_enclave_c_intake_hardening.md` (`Approved`) |
| Modify | `pyproject.toml` | Bump version `0.1.2` -> `0.1.3`; remove `graphlode/runtime/fast_cards.py` from `ruff format` exclude (`5 / 24` runtime pins unchanged) |
| Modify | `graphlode/__init__.py` | Bump `__version__ = "0.1.3"` |
| Modify | `graphlode/db/errors.py` | Tailored `explain()` summaries/remediations for `GL003` `non_engineer_staff_role_ineligible` & `GL004` `customer_tenant_partner_forbidden_in_staff_roster` |
| Modify | `graphlode/sandbox/api.py` | Bump FastAPI `version="0.1.3"` |
| Modify | `graphlode/adapters/__init__.py` | Export new `v0.1.3` control-plane models (`ControlEmployeeMappingSpec`, cost/staff-approver models) |
| Modify | `graphlode/adapters/models.py` | `ControlEmployeeMappingSpec`, `EngineerCost*`, `StaffApprover*`, `ControlStaffRoster*`, `ArchiveIngestRequest.employee_mapping` |
| Modify | `graphlode/adapters/archive_bundle.py` | `DEFECT-2026-007` stripped/filtered `studio_mappings` return; `DEFECT-2026-009` control-only `hr.employee` mapping, `"0.00"` cost fix, partner-first scan & normalized system-scoped per-tenant `GL004` resolution |
| Modify | `graphlode/adapters/odoo_rpc.py` | `DEFECT-2026-009` `ControlEmployeeMappingSpec` validation, `loaded_hourly_cost` resolution, child-contact & live `author_id.commercial_partner_id` check, per-call verified staff approvers |
| Modify | `graphlode/adapters/ingestion.py` | Reject `hr.employee` in `upsert_studio_mapping()` & `ingest_bundle()`; `sync_engineers()` `COMMERCIAL_APPROVER` collision guards & `partner_ref` preservation; `_upsert_timesheet()` `staff_role='ENGINEER'` filter; control-plane cost/staff-approver methods; forward `verified_staff_approvers` in `sync_from_external_odoo()` |
| Modify | `graphlode/adapters/api.py` | Pass `employee_mapping` & DB-loaded `verified_staff_approvers` into archive ingest; add `/rpc/v1/ingest/control/*` endpoints (`control_dsn` required); map `ValueError`/`LookupError`/`UniqueViolation` cleanly (`400`/`404`/`409`) |
| Modify | `graphlode/adapters/msa_parser.py` | `DEFECT-2026-010` named-group alphanumeric & scrubbed `ORG_<10HEX>` clause segmentation & span-claimed bounded linear-time hourly-only rate schedule extraction |
| Modify | `graphlode/adapters/chatter.py` | `DEFECT-2026-010` priority-ordered alphanumeric & scrubbed `ORG_<10HEX>` `waived_clause_ref` extraction excluding `AGR-`/`TKT-`/event/agreement refs |
| Modify | `scripts/graphlode_scrub.py` | `DEFECT-2026-008` authoritative-PII vs. conversational separation, hyphen/apostrophe/diacritic/Arabic-harakat normalization, Unicode camelCase/non-letter boundary matching, side-effect-free PII regex sweep, and recursive `studio_mappings.jsonl` `value_maps`/`defaults` scrubbing |
| Modify | `graphlode/runtime/__init__.py` | Export `TriageStageStatus`, `TriageQueueStageRequest`, `TriageQueueStageItem`, `TriageQueueStageResponse` |
| Modify | `graphlode/runtime/fast_cards.py` | `DEFECT-2026-009` `staff_role = 'ENGINEER'` filter in `cleared_responders` |
| Modify | `graphlode/runtime/models.py` | `DEFECT-2026-011` `TriageStageStatus`, `TriageQueueStageRequest`, `TriageQueueStageItem`, `TriageQueueStageResponse` |
| Modify | `graphlode/runtime/egm_loop.py` | `DEFECT-2026-009` `staff_role = 'ENGINEER'` snapshot filter; `DEFECT-2026-011` idempotent `stage_triage_events()` & `P3`/`P4` `defer_settlement=True` short-circuit (releasing read conn before write) returning `ESCALATED_CHECK_REQUIRED` |
| Modify | `graphlode/runtime/api.py` | `DEFECT-2026-011` `POST /rpc/v1/runtime/triage_queue/stage` internal-token endpoint & sibling `OPEN` supersession in `_commit_explicit_settlement()` |
| Modify | `graphlode/workbench/__init__.py` | Export `AgreementTermsUpdateRequest` & `AgreementTermsUpdateResponse` |
| Modify | `graphlode/workbench/models.py` | `DEFECT-2026-010` `AgreementTermsUpdateRequest` & `AgreementTermsUpdateResponse` |
| Modify | `graphlode/workbench/service.py` | `DEFECT-2026-010` `WorkbenchService.update_agreement_terms()` with `DEFECT-2026-003` fingerprint demotion & post-commit diagnostic merge |
| Modify | `graphlode/workbench/api.py` | `DEFECT-2026-010` `PUT /rpc/v1/workbench/tenants/{tenant_id}/agreements/{agreement_id}/terms` |
| Modify | `graphlode/workbench/templates.py` | `DEFECT-2026-010` Screen B agreement terms verification/edit form (strict CSP `'self'`, `_StrictDomSecurityAuditor` compliant) |
| Modify | `graphlode/workbench/static/workbench.js` | `DEFECT-2026-010` Screen B agreement terms form handler (omits blank optionals, syncs agreement selector) |
| Modify | `scripts/backup_restore_verify.sh` | Assert `>= 12` migrations pre-dump/post-restore + verify `0012` `COMMERCIAL_APPROVER` `GL003` (both `DEFERRED` and `IMMEDIATE`), customer-partner `GL004` rejection, `probe_candidate_batches` ACL & `COMMERCIAL_APPROVER` coexistence |
| Modify | `tests/adapters/test_graphlode_scrub.py` | Failing-first `DEFECT-2026-008` tests (ordinary-noun/conversational enum preservation, `Acme_Urgent`/`JohnSmith-P1`/`Al-Futtaim-P1`/`O'Connor-P1`/`Zephyrine_P1`/`johnsmithp1` rejection in both `work_events.jsonl` AND `studio_mappings.jsonl`, and Gate 5 free-text non-regression) |
| Modify | `tests/runtime/test_runtime_api_and_e2e_triage.py` | Failing-first `DEFECT-2026-011` tests (`triage_queue/stage`, `P3`/`P4` `defer_settlement=True`, `ON CONFLICT DO NOTHING` non-clobber, `extra="forbid"`, sibling `OPEN` supersession, `resolve` -> `qbr_pack.json` `chain_proof.valid`) |
| Modify | `tests/db/test_v0_1_1_economic_integrity.py` | Update version assertion `0.1.2` -> `0.1.3` |

---

## 4. Failing-First TDD & Verification Plan

1. **Zero-History Goldfish Critic Review:** Completed across Round-1 (`egm-design`, `egm-codebase-details`, `egm-implementation-readiness`) and Round-2 (`egm-design`, `egm-codebase-details`); all blocking, medium, and nit findings integrated into Revision 3 (`Approved`).
2. **Failing-First Tests First:** Write all reproduction and security-guard tests in `tests/adapters/test_v0_1_3_intake_hardening.py`, `tests/adapters/test_graphlode_scrub.py`, and `tests/runtime/test_runtime_api_and_e2e_triage.py`, and confirm every new test FAILS against `v0.1.2` for the exact expected reason before modifying any production `.sql` or `.py` file.
3. **Implementation Within Strict 33-File Allowlist:** Implement `0012_staff_authority_and_approvers.sql` and all Python/UI/script changes cleanly, bumping version to `0.1.3`.
4. **Full Verification Gates (All Must Exit `0`):**
   - `.venv/bin/ruff check graphlode/ scripts/graphlode_scrub.py tests/`
   - `.venv/bin/ruff format --check graphlode/ scripts/graphlode_scrub.py tests/`
   - `.venv/bin/mypy --strict graphlode/ scripts/graphlode_scrub.py tests/`
   - `python3 -I scripts/graphlode_scrub.py --help && .venv/bin/pytest tests/adapters/test_graphlode_scrub.py`
   - `.venv/bin/pytest --cov --cov-report=term-missing` (`>= 90.00%` combined branch coverage, `0` failures)
   - `test ! -e .env && docker compose --profile archive-pov build && docker compose --profile private-vlan build`
   - `./scripts/verify_sbom.sh`
   - `PYTHON_BIN=/usr/bin/python3 ./scripts/backup_restore_verify.sh --verify-roundtrip`
   - Fresh-context `egm-codebase-details` Goldfish code audit over `git diff v0.1.2` (`0` findings remaining).
5. **Clean Release Export:** Commit on `main`, tag `v0.1.3`, export `/tmp/graphlode-v0.1.3-release.tar.gz` via `git archive` + `.sha256` verification (`0` `.git/`, `.env`, `.graphlode/runtime/`, or `artifacts/` entries).
