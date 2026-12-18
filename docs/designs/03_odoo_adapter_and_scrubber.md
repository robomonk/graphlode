# 03: Hexagonal External-Odoo & Archive Adapters, Bilingual MSA Parser, PII Scrubber & Planted-Oracle Parity (`03_odoo_adapter_and_scrubber`)

*   **Author:** rsabawi
*   **Status:** Approved *(Amended by Specs `06`–`10` for `v0.2.1`: `graphlode_scrub.py` `0.2.1`, chunked `mail.message` polling, cached `fields_get` introspection, AGE stored procedures)*
*   **Date:** 2026-12-09

--------------------------------------------------------------------------------

## Overview

`03_odoo_adapter_and_scrubber` defines Graphlode's untrusted customer data-ingestion, contract-extraction, outbound internal-note transport, customer jump-box pseudonymization, and synthetic differential-parity boundary atop Module `01` ([01_substrate_and_ledger.md](./01_substrate_and_ledger.md)) and Module `02` ([02_savepoint_sandbox_and_undo.md](./02_savepoint_sandbox_and_undo.md)).

Module `03` adds a single permissive top-level runtime dependency (`pypdf==7.3.1` [`BSD-3-Clause`], zero mandatory transitive runtime packages on Python 3.12). This addition brings the shipped container Software Bill of Materials (`SBOM`) from `4 / 24` to `5 / 24` top-level `==`-pinned runtime packages (`4` permissive `MIT`/`BSD-3-Clause` packages plus Module `01`'s allowlisted `LGPL-3.0-only` `psycopg[binary]==3.3.9` driver under [AGENTS.md](../../AGENTS.md) §1). Module `03` delivers five capabilities without installing customer-side `ir.ui.view` XML modules on External-Odoo instances or browser extensions on technician endpoints ([founder/offer.md](../../founder/offer.md) §2):

*   **Live External-Odoo Adapter & Outbox Transport (`adapter_odoo_external`, `private-vlan`):** `ExternalOdooAdapter` polls External Odoo (`19+` `/json/2/<model>/<method>` Bearer authentication and `16–18` `/jsonrpc` `execute_kw`) over Python standard-library `http.client` + `ssl` (`16 MiB` response cap, zero automatic HTTP redirects, DNS-rebinding IP pinning with IPv6 transition unwrapping, optional enterprise Certificate Authority [`CA`] bundle, and explicit Server-Side Request Forgery [`SSRF`] origin allowlist). It ingests `hr.employee`, `res.partner`, `sale.order` contracts/subscriptions, `ir.attachment` contract files, `helpdesk.ticket`, `project.task`, `account.analytic.line`, and `mail.message` using a clock-free half-open 1-second `write_date` cursor (`[T, T + 1s)`). `ExternalOdooRpcTransport(OutboxTransport)` plugs into Module `02`'s `OutboxWorker` to post internal-only `mail.message` chatter notes (`subtype_xmlid = 'mail.mt_note'`, `partner_ids = []`).
*   **Air-Gapped Archive Bundle Adapter (`adapter_archive_bundle`, `archive-pov`):** `ArchiveBundleAdapter` ingests offline Proof-of-Value (`PoV`) `.zip` bundles under Docker `network_mode: "none"` ([founder/board.md](../../founder/board.md) Gate #4; [founder/offer.md](../../founder/offer.md) Bonus 2). It enforces `O_NOFOLLOW` descriptor checks, path-traversal (`zip-slip`) rejection, symbolic-link rejection, single-entry byte limits (`32 MiB`), aggregate unpacked-byte caps (`256 MiB`), and streamed decompression-ratio (`20:1`) defenses.
*   **Zero-SSH `x_studio_*` Field Mapper, Bilingual (English/Arabic) MSA/SOW Extractor & Chatter Sanitizer:** `StudioFieldMapper` translates customer Odoo Studio fields (`x_studio_*`) via declarative `graphlode.domain_entities` rows (`entity_type = 'x_studio_mapping'`). `BilingualMsaParser` extracts English and Right-to-Left (`RTL`) Arabic Master Services Agreement (`MSA`) and Statement of Work (`SOW`) clauses from PDF and plain-text attachments. `ChatterSanitizer` strips HTML scripts and tags from `mail.message` bodies via standard-library `html.parser` and restricts fee waivers to verified internal staff `author_id` records. `IngestionCoordinator` wires bi-temporal provenance edges in `ag_<tenant_id>` via `$1` (`p_params`) on `graphlode.exec_cypher` using a closed 5-label ASCII vertex dictionary.
*   **Standalone Standard-Library Customer PII Scrubber (`scripts/graphlode_scrub.py`):** `graphlode_scrub.py` runs as a zero-top-level-third-party-import Python 3.12 CLI on a customer jump-box prior to archive export. It applies Keyed-Hash Message Authentication Code (`HMAC-SHA256`) pseudonymization anchored on `commercial_partner_id` across structured JSON/JSONL records, chatter text, and contract text under an explicit input-file allowlist and structural-key skip-allowlist. Relational, parent-subsidiary, and temporal joins survive intact while raw Personally Identifiable Information (`PII`) stays inside the customer enclave.
*   **Planted-Oracle 10-Tenant / 300-Ticket Differential Parity Simulator (`tests/simulation/world_gen.py`):** `world_gen.py` builds a deterministic synthetic world (`5` Australia/New Zealand [`ANZ`] + `5` Gulf Cooperation Council [`GCC`: United Arab Emirates (`UAE`) and Kingdom of Saudi Arabia (`KSA`)] client tenants, `300` tickets with planted scope, clearance, prepaid-cap, and waiver outcomes). The suite verifies canonical semantic and financial parity between live External-Odoo RPC ingestion (`rpc_*`) and `graphlode_scrub.py`-scrubbed `.zip` ingestion (`arc_*`) while emitting multi-branch Depth-First Search Decision Tree (`DFSDT`) `.jsonl` trajectories through Module `02`'s `SandboxEngine`.

## The Problem

Module `01` provides a four-role PostgreSQL 17 substrate (`graphlode_migrator`, `graphlode_owner`, `graphlode_control`, `graphlode_app`), per-tenant Row-Level Security (`RLS`), per-tenant `Apache AGE` graphs, and a six-table conservation ledger enforcing SQLSTATE invariants `GL001`–`GL008`:

*   `GL001` (`LedgerImbalanceError`): every `tx_batch_id` must balance total debit hours (`COVERED_AYCE_DELIVERY`, `PREPAID_BLOCK_BURNDOWN`, `VARIATION_DRAFT_OR_APPROVED`, `QBR_GOODWILL_LEDGER`) against total credit hours (`ENGINEER_CAPACITY_SOURCE`).
*   `GL002` (`RulesetUnsignedError`): variation or goodwill billing requires an agreement with `ruleset_status = 'SDM_SIGNED_OFF'`.
*   `GL003` (`ClearanceMismatchError`): assigned engineers must hold every clearance in `tenants.required_clearances` and be listed in `allowed_tenant_ids` when restricted.
*   `GL004` (`WaiverExpiredError`) and `GL005` (`EntitlementMismatchError`): cited waivers, contract clauses, agreements, and rates must validly cover `work_events.service_timestamp`.
*   `GL006` (`BlockHoursExhaustedError`): net prepaid hours (`SUM(debit_hours - credit_hours)`) cannot exceed `agreements.prepaid_hours_cap`.
*   `GL007` (`TenantContextError`): every tenant-scoped query must bind a valid `graphlode.tenant_id` slug (`^[a-z0-9_]{3,48}$`).
*   `GL008` (`CypherInjectionError`): `graphlode.exec_cypher` and fixed AGE stored procedures reject non-object `$1` parameters, SQL function escapes, destructive verbs, and dollar-quote injection attempts.

Module `02` adds `<1 ms` in-connection `SAVEPOINT` candidate evaluation (supporting `<BACKTRACK>` recovery from failed candidate branches), `<50 ms` 50-ticket historical probes, `.graphlode/skills/<tenant_id>/<rule_slug>.md` rule projections, `[60-Second Undo Last Rule]` (grace-window outbox cancellation plus offsetting double-entry credit-reversal batches), and a `GL009` (`PublicChatterLeakError`)-enforced internal-only `mail.mt_note` outbox queue (`graphlode_ops.outbox_queue`). Before planned Module `04` (`04_runtime_egm_and_fast_cards.md`, the Elephant-Goldfish Model [`EGM`] agent runtime) or planned Module `05` (`05_workbench_and_dual_scorecard.md`, the Service Delivery Manager [`SDM`] Workbench) can evaluate Managed Service Provider (`MSP`) and Managed Security Service Provider (`MSSP`) workloads, six edge-ingestion hazards must be solved:

1.  **Untrusted External-Odoo protocol split, microsecond `write_date` truncation, schema drift, and SSRF exposure:** Customer External-Odoo instances span Odoo `16–18` (`/jsonrpc` `object.execute_kw`) and Odoo `19+` (`/json/2/<model>/<method>` Bearer API keys). PostgreSQL-backed Odoo stores `write_date` at microsecond precision (`2026-06-15 10:20:30.456789`) but serializes wire strings at 1-second precision (`"2026-06-15 10:20:30"`), causing `write_date > T` or `write_date = T` filters to loop or drop records. Customers also store Service Level Agreement (`SLA`) tiers, asset tags, and billing archetypes (`AYCE` [All-You-Can-Eat], `PREPAID_BLOCK`, `RETAINER`, `TM` [Time and Materials]) in tenant-specific `x_studio_*` fields. Because 75% of Odoo upgrade complaints stem from broken custom modules ([founder/offer.md](../../founder/offer.md) §1 Obstacle #5), Graphlode cannot install customer-side Odoo addons or require remote shell access inside air-gapped Virtual Private Clouds (`VPCs`) ([docs/PRODUCT_INVARIANTS.md](../PRODUCT_INVARIANTS.md) §3). Adding HTTP client frameworks (`requests` / `certifi` [`MPL-2.0`]), leaving IPv4-mapped IPv6 literals (`::ffff:169.254.169.254`) unwrapped, or following HTTP `3xx` redirects exposes internal VLAN services and cloud metadata endpoints to SSRF, DNS rebinding, or credential forwarding.
2.  **Privilege boundary, SLA clock competition, composite Foreign Key (`FK`) immutability, and sign-off overwrite hazards:** In Module `01`'s four-role model, `graphlode_app` lacks `INSERT`/`UPDATE` privileges on `graphlode.capacity_allocations`, while `graphlode_control` lacks access to tenant-scoped tables and `graphlode_ops`. Odoo `hr.employee.hourly_cost` defaults to `0.0`, which violates `capacity_allocations.loaded_hourly_cost > 0` unless guarded. Holding a PostgreSQL transaction open across External-Odoo pagination or PDF parsing stalls per-tenant locks, while recomputing SLA deadlines locally conflicts with External Odoo's contractual SLA timer ([docs/PRODUCT_INVARIANTS.md](../PRODUCT_INVARIANTS.md) §2.5). Updating `graphlode.agreements` without overlap checks either trips `EXCLUDE USING gist` (`SQLSTATE '23P01'`) or resets `ruleset_status = 'SDM_SIGNED_OFF'` back to `'DRAFT_UNVERIFIED'`, and overwriting `work_events.agreement_id` after ledger or outbox rows reference `(tenant_id, event_id, agreement_id)` triggers `SQLSTATE '23503'`.
3.  **Bilingual (English/Arabic) PDF extraction, visual RTL glyph ordering, and `AGPLv3` parser traps:** Across GCC (`UAE NESA` [UAE National Electronic Security Authority], `KSA NCA ECC` [Saudi National Cybersecurity Authority Essential Cybersecurity Controls]) and ANZ (`DISP` [Defence Industry Security Program], `APRA CPS 230` [Australian Prudential Regulation Authority Prudential Standard CPS 230]) cohorts, AYCE exclusions, Monthly Recurring Revenue (`MRR`) terms, Effective Hourly Rate (`EHR`) floors, and rate cards live inside English and bilingual Arabic/English MSA PDFs, SOW riders, and Account Manager notes inside HTML `mail.message` threads ([founder/board.md](../../founder/board.md) §1 Risk #1). PDF engines such as `PyMuPDF` (`fitz`) carry `AGPLv3` licensing prohibited by [AGENTS.md](../../AGENTS.md) §1. Pure-Python `pypdf` extracts legacy visual-order Arabic PDFs in Left-to-Right (`LTR`) glyph order using Arabic Presentation Forms-A/B (`U+FB50–U+FDFF`, `U+FE70–U+FEFF`), whereas logical-order Arabic PDFs can still emit isolated `Lam-Alef` ligatures (`U+FEF5–U+FEFC`). Applying Unicode `NFKC` normalization before line-level visual-order detection erases the Presentation Form signal, while triggering line reversal on a lone `Lam-Alef` ligature scrambles logical-order Arabic text.
4.  **Malicious archive bombs, external client waiver spoofing, and `Apache AGE` shadow-vertex drift:** Offline `archive-pov` diagnostics ingest customer-supplied `.zip` files and `mail.message` threads containing replies from external end-clients. Without `O_NOFOLLOW` descriptor checks and streamed byte caps, a malformed `.zip` can traverse parent directories (`../`), dereference symlinks, or exhaust memory via high-ratio zip bombs. Unsanitized HTML chatter can inject `<script>` payloads, and checking `create_uid` (the Odoo mailgateway bot user) instead of `mail.message.author_id` lets an external end-client self-authorize fee waivers by emailing *"fee waived"* into a ticket. In `Apache AGE v1.7.0`, each vertex label is a separate physical table without multi-label vertices; merging an entity as `:ContractClause` or `:Waiver` in one query and `:DomainEntity` in another creates disconnected shadow vertices.
5.  **Cross-border PoV PII leakage and broken parent-subsidiary joins during scrubbing:** Under Saudi Personal Data Protection Law (`KSA PDPL`), UAE standards (`UAE NESA` and `ADHICS` [Abu Dhabi Healthcare Information and Cyber Security Standard]), ANZ `DISP`, and European General Data Protection Regulation (`GDPR`), Chief Information Security Officers (`CISOs`) prohibit exporting unredacted client names, emails, phones, tax numbers, non-allowlisted `.docx`/`.png` files, or raw binary PDFs outside sovereign enclaves for a 7-day diagnostic ([founder/offer.md](../../founder/offer.md) §1 Obstacle #3). Scrubbing only a small field blacklist leaks `email_from`, `reply_to`, `record_name`, and custom `x_studio_*` strings; random redaction breaks `commercial_partner_id` parent-subsidiary joins; short stripped company stems (`"Support"`) corrupt MSA keywords; and unspaced ASCII-only regexes miss space-grouped IBANs (`SA03 8000 ...`), domestic phone numbers, and Arabic-Indic digits (`٠–٩`).
6.  **No ground-truth oracle proving live RPC vs. scrubbed archive parity before real-data Shadow PoVs:** Without a deterministic multi-tenant simulator containing planted edge cases (`GL001`–`GL009`, ANZ/UAE/KSA holiday and prayer-window rate tiers, and multi-branch `<BACKTRACK>` recoveries into `HARD_EXTERNAL_CASH`, `INTERCEPTED_SALARIED_HOURS`, and `QBR_GOODWILL_MEMO` realization classes), parser or scrubber regressions remain hidden until live customer onboarding.

## Goals

*   **Six-Table `graphlode` Invariant & `5 / 24` Permissive Runtime SBOM:** Keep schema `graphlode` at six tables by placing `sync_cursors` in `graphlode_ops` (`0007_sync_cursors.sql` with `FORCE ROW LEVEL SECURITY` and `deprovision_tenant_graph` cleanup). Pin solely `pypdf==7.3.1` (`BSD-3-Clause`) to reach `5 / 24` runtime packages (`0` fixable `HIGH`/`CRITICAL` Common Vulnerabilities and Exposures [`CVEs`]).
*   **Four-Role Privilege Separation, Overlap-Safe Upserts, Local-Midnight Anchoring & External SLA Authority:** Sync `hr.employee` -> `capacity_allocations` exclusively via `graphlode_control` (with positive `default_loaded_hourly_cost` fallback and locked-rate preservation) and all tenant tables via `graphlode_app` in `<= 100`-record micro-batches with zero database locks held across external I/O. Anchor bare `YYYY-MM-DD` contract and waiver dates to `ZoneInfo(tenant.timezone_iana)` local midnight, preserve `SDM_SIGNED_OFF` sign-offs on renewal updates while defaulting new agreements to `DRAFT_UNVERIFIED`, preserve `work_events.agreement_id` when ledger/outbox rows exist, and copy Odoo's `authoritative_sla_due_at` verbatim.
*   **Hard-Locked `ExternalOdooRpcTransport` & Clock-Free Half-Open `OdooRpcClient`:** Poll and post over stdlib `http.client` + `ssl` (`16 MiB` response cap, zero HTTP `3xx` redirects, IPv6-unwrapped DNS-rebinding IP pinning with preserved `Host` headers and clean TLS error socket teardown, optional `GRAPHLODE_ODOO_CA_BUNDLE`, and explicit origin allowlist). Paginate via a clock-free half-open `[T, T + 1s)` cursor starting fresh polls at `page_last_id = 0` so intra-second updates on lower-ID rows are never missed, and post internal notes with `assert_internal_chatter_safe`, `subtype_xmlid = 'mail.mt_note'`, `partner_ids = []`, follower-suppression context flags, and retry deduplication.
*   **Hardened Archive Ingestion, Zero-SSH `x_studio_*` Mapping, `Lam-Alef`-Safe Bilingual Parser & Bijective AGE Wiring:** Enforce `O_NOFOLLOW` descriptor opening, zip-slip, symlink, byte-cap, and `20:1` compression-ratio guards; translate customer `x_studio_*` fields declaratively; normalize visual-order Arabic (`>= 50%` non-`Lam-Alef` Presentation Form line threshold) and English PDF/text clauses; gate chatter waivers to verified internal `mail.message.author_id` staff; and wire `ag_<tenant_id>` provenance via single-key `{entity_uid: $uid}` `MERGE` using a closed 5-constant ASCII vertex-label dictionary.
*   **Allowlist-Inverted `commercial_partner_id`-Consistent Scrubber (`scripts/graphlode_scrub.py`):** Ship a zero-top-level-third-party-import Python 3.12 script enforcing an input-file allowlist, scrubbing every non-structural JSON string field, embedding 128-bit per-run nonces in date/currency and alias sentinels, guarding stripped company stems against short words and contract stopwords, matching spaced/unspaced and Arabic-Indic PII formats without checksum skipping, and failing closed on raw `.pdf` files unless `--allow-pdf-text-convert` converts them to scrubbed `.txt` and rewrites `contract_attachments`.
*   **10-Tenant / 300-Ticket Planted-Oracle Differential Parity & `DFSDT` Trace Verification:** Verify zero planted raw PII substrings in scrubbed bundles, canonical semantic and financial parity between live External-Odoo RPC ingestion (`rpc_*`, `external_system = 'odoo_ext'`) and scrubbed archive ingestion (`arc_*`, `external_system = 'archive_bundle'`) across `5 ANZ` + `5 GCC` synthetic tenants, and lossless multi-branch `DFSDT` `.jsonl` trajectory logging through `SandboxEngine`.

## Non-Goals

*   Implementing `adapter_halopsa`, ConnectWise, Autotask, or ServiceNow adapters (frozen to Phase 1B after warm External-Odoo PoV conversion per [docs/PRODUCT_INVARIANTS.md](../PRODUCT_INVARIANTS.md) §2.1, while keeping internal `Canonical*` Pydantic models Professional Services Automation [`PSA`]-agnostic).
*   Installing customer-side Odoo modules, `ir.ui.view` XML customizations, webhook callbacks inside customer Odoo instances, or technician browser extensions ([AGENTS.md](../../AGENTS.md) §3; [docs/PRODUCT_INVARIANTS.md](../PRODUCT_INVARIANTS.md) §2.3).
*   Bundling Optical Character Recognition (`OCR`) binaries (`tesseract`) or `AGPLv3` PDF rendering engines (`PyMuPDF`) inside `graphlode-app:latest` (text-layer PDFs are parsed via `pypdf==7.3.1`; scanned image PDFs and locked PDFs emit structured `unreadable_scanned_pdf`, `partial_scanned_pdf_pages`, or `encrypted_or_corrupt_pdf` diagnostics for Module `05` SDM Workbench review).
*   Wiring live `vLLM` / `BAAI/bge-m3` neural inference or *Elephant*/*Goldfish* Large Language Model (`LLM`) prompt loops (owned by planned `04_runtime_egm_and_fast_cards.md`; Module `03` defines the pluggable `EmbeddingProvider` protocol with a deterministic `1024`-dimensional hashing implementation for offline and CI execution).
*   Building HTML/HTMX screens for the visual `x_studio_*` mapper or Quarterly Business Review (`QBR`) Dual-Column Scorecard (owned by planned `05_workbench_and_dual_scorecard.md`; Module `03` provides the Python services and composable FastAPI `/rpc/v1/ingest/*` router consumed by Module `05`).

## Open Questions

None.

## Critical User Journeys (CUJs)

### CUJ 1: `private-vlan` Incremental External-Odoo Sync, `x_studio_*` Mapping & Internal `mail.mt_note` Writeback

*   **Given**: An External-Odoo 19 MSSP (`https://odoo.vlan.internal`, listed in `GRAPHLODE_ODOO_ALLOWED_ORIGINS` and signed by the customer's internal Root CA in `GRAPHLODE_ODOO_CA_BUNDLE`) operates inside `private-vlan` (`db-vlan` + `sandbox-vlan`). Tenant `tenant_ae_001` (`UAE_MON_FRI_FRI_PRAYER`, `Asia/Dubai`) maps custom fields `x_studio_contract_archetype`, `x_studio_security_clearance`, and `x_studio_ci_tags` via an active `graphlode.domain_entities` row (`entity_type = 'x_studio_mapping'`). Agreement `AGR-AE-10` was previously approved by the SDM (`ruleset_status = 'SDM_SIGNED_OFF'`) and had its `date_end` extended by 12 months in External Odoo, while a new contract `AGR-AE-11`, three new `helpdesk.ticket` records (with `sla_deadline` populated by Odoo, including two updated in the same UTC second with lower and higher Odoo IDs), and `account.analytic.line` timesheets were created.
*   **When**: `IngestionCoordinator` runs practice-wide `hr.employee` roster sync (`graphlode_control`) followed by per-tenant incremental sync (`graphlode_app`), and `OutboxWorker.drain_tenant_batch('tenant_ae_001')` drains a due `PENDING` internal note via `ExternalOdooRpcTransport`.
*   **Then**:
    1. `IngestionCoordinator` syncs `hr.employee` into `graphlode.capacity_allocations` via `graphlode_control` without holding a database transaction across HTTP calls, applies `default_loaded_hourly_cost` (`95.00`) when Odoo `hourly_cost <= 0`, and preserves existing positive `loaded_hourly_cost` values and `allowed_tenant_ids` restrictions.
    2. `OdooRpcClient` drains the stored boundary second `[T, T + 1s)` from `page_last_id = 0` (`order="id asc"`) before stepping to `write_date >= T + 1s`, capturing same-second updates regardless of microsecond/ID ordering without consulting Graphlode's local wall clock.
    3. `AGR-AE-10`'s widened `valid_window` updates in place (`valid_window && %s::tstzrange FOR UPDATE`) while preserving `ruleset_status = 'SDM_SIGNED_OFF'`, whereas newly discovered `AGR-AE-11` inserts with `ruleset_status = 'DRAFT_UNVERIFIED'` (`GL002` active until SDM sign-off).
    4. The three tickets insert into `graphlode.work_events` with translated `x_studio_*` values and External Odoo's verbatim `authoritative_sla_due_at`, timesheet lines insert into `graphlode.domain_entities` (`entity_type = 'timesheet_entry'`) linked via `(:WorkEvent)-[:CITES_PROVENANCE]->(:DomainEntity)`, and `graphlode_ops.sync_cursors` advances to `(last_write_date, last_external_id)`.
    5. `ExternalOdooRpcTransport` re-verifies `assert_internal_chatter_safe`, dials the DNS-validated IP for `odoo.vlan.internal` via `_PinnedHTTPSConnection` (preserving `Host: odoo.vlan.internal` and TLS `server_hostname='odoo.vlan.internal'`), posts `POST /json/2/helpdesk.ticket/message_post` with HTML-escaped `[graphlode-outbox:<outbox_id>]` body, `subtype_xmlid = 'mail.mt_note'`, `partner_ids = []`, and `context = {"mail_create_nosubscribe": True, "mail_post_autofollow": False}`, and records `"odoo_msg:<id>"` in `graphlode_ops.outbox_queue.external_receipt_ref`.

### CUJ 2: Customer Jump-Box PII Scrubbing (`graphlode_scrub.py`) & Air-Gapped `archive-pov` Ingestion

*   **Given**: A KSA MSSP CISO approves a 7-day disconnected PoV (`network_mode: "none"` on `db-archive` + `sandbox-archive`) under `KSA PDPL` ([founder/offer.md](../../founder/offer.md) Bonus 2). The customer jump-box holds `./raw_export` (exported via `ExternalOdooAdapter.export_raw_directory` or a standard Odoo JSONL dump) containing `res.partner` hierarchies (parent company `Al-Futtaim Financial Holdings` [`commercial_partner_id = 500`] plus two child contact records [`id = 501, 502`] mentioning executive names, `email_from` headers, domestic `050-123-4567` and `+966` phone numbers, Arabic-Indic digits, 15-digit Saudi Value-Added Tax Registration Numbers [`VAT TRNs`], and space-grouped `SA` International Bank Account Numbers [`IBANs`]), HTML `mail.message` threads, and bilingual English/Arabic contract attachments.
*   **When**: The operator runs `python3 -I scripts/graphlode_scrub.py --input-dir ./raw_export --output-zip ./pov_scrubbed.zip` on a Python 3.12 jump-box (first with a raw `.pdf` or `.docx` present to verify fail-closed protection, then with `--allow-pdf-text-convert`), stages `pov_scrubbed.zip` under `.graphlode/runtime/staging_archives/`, and posts to `POST /rpc/v1/ingest/archive` inside `archive-pov`.
*   **Then**:
    1. When any unallowlisted file (`.docx`, `.png`) or raw `.pdf` (without `--allow-pdf-text-convert`) is present in `./raw_export`, `graphlode_scrub.py` exits with status `2` without writing `./pov_scrubbed.zip` and prints every offending file path.
    2. With `--allow-pdf-text-convert`, `graphlode_scrub.py` converts `contracts/*.pdf` to scrubbed `contracts/<stem>.txt`, rewrites `contract_attachments` references in `agreements.jsonl` and `manifest.json` from `.pdf` to `.txt`, protects ISO-8601 dates and prefixed/suffixed currency amounts (`SAR`, `AED`, `AUD`, `NZD`, `QAR`, `BHD`, `KWD`, `OMR`, `USD`, `EUR`, `GBP`) with per-run 128-bit nonced `__GL_KEEP_<nonce>_<idx>__` sentinels, wraps `longest-first` `commercial_partner_id` alias replacements in `__GL_TOK_<nonce>_<idx>__` sentinels, and scrubs all non-structural JSON fields plus residual emails, phones, Australian Business Numbers (`ABNs`), VAT TRNs, and IBANs.
    3. `ArchiveBundleAdapter` opens `pov_scrubbed.zip` with `os.O_RDONLY | os.O_NOFOLLOW`, validates regular-file mode, archive entry paths, symlinks, byte caps, and the `20:1` streamed compression-ratio cap, and persists entities under `external_system = 'archive_bundle'` into `graphlode` and `ag_<tenant_id>`.

### CUJ 3: Bilingual (EN/AR) PDF MSA/SOW Clause & Internal-Author Chatter-Waiver Graph Wiring

*   **Given**: Tenant `tenant_sa_003` (`KSA_SUN_THU`, `Asia/Riyadh`, `UTC+03:00`) has an English/Arabic MSA PDF (containing visual-order Arabic Presentation Forms-B exclusion lines for Active Directory schema migrations alongside English rate-card tables) and a `mail.message` chatter thread containing `<script>alert(1)</script>`, an external client reply (`author_id` under the client's `commercial_partner_id`) requesting a free waiver, and a verified internal Account Manager (`author_id` matching an internal `hr.employee` partner) note waiving `Clause 4.2` after-hours P3 migration fees from `2026-06-01` through `2026-06-30`.
*   **When**: `BilingualMsaParser`, `ChatterSanitizer`, and `IngestionCoordinator` process the PDF and `mail.message` batch and persist provenance entities as `graphlode_app`.
*   **Then**:
    1. `normalize_bilingual_text` detects `>= 50%` non-`Lam-Alef` Presentation Form glyphs on the visual-order Arabic exclusion lines, reverses contiguous RTL phrase spans while keeping embedded LTR numbers and dates intact, and applies `NFKC` and Arabic-Indic digit normalization so canonical Arabic (`U+0600–U+06FF`) and English clauses extract via `pypdf==7.3.1` with extension-agnostic `external_clause_ref = '<agreement_ref>:clause:4.2'`.
    2. `ChatterSanitizer` strips HTML tags and `<script>` blocks via `html.parser`, stores the external client reply as `entity_type = 'chatter_message'`, and mints `entity_type = 'waiver'` for the verified internal Account Manager note anchored to `Asia/Riyadh` local midnight (`valid_window = '[2026-05-31T21:00:00Z,2026-06-30T21:00:00Z)'`, `waived_clause_ref = '<agreement_ref>:clause:4.2'`) alongside `1024`-dimensional vectors from `EmbeddingProvider`.
    3. `IngestionCoordinator` acquires `pg_advisory_xact_lock(hashtextextended('tenant_sa_003', 0))`, resolves vertex labels exclusively through `ENTITY_TYPE_TO_AGE_VLABEL`, and merges `(:Agreement {agreement_id: $agr_id})-[:GOVERNS]->(:ContractClause {entity_uid: $c_uid})` and `(:Waiver {entity_uid: $w_uid})-[:WAIVES]->(:ContractClause {entity_uid: $c_uid})` via `$1` (`p_params`) on `graphlode.exec_cypher`, recording `id(v)` in `domain_entities.age_element_id`.

### CUJ 4: 10-Tenant / 300-Ticket Planted-Oracle Differential Parity & Multi-Branch `DFSDT` Trajectory Emission

*   **Given**: `tests/simulation/world_gen.py` runs with fixed seed `20261208`, generating `5 ANZ` (`AUD`/`NZD`, `ANZ_MON_FRI`, `DISP`/`APRA_CPS_230`) and `5 GCC` (`AED`/`SAR`, `UAE_MON_FRI_FRI_PRAYER`/`KSA_SUN_THU`, `NESA_CLEARED`/`NCA_CLEARED`) tenants, `12` engineers across clearance tiers, bilingual EN/AR `/Type0` `/Identity-H` PDF contracts, internal vs. external chatter messages, and `300` work events covering planted `GL001`–`GL009` boundary conditions.
*   **When**: Pipeline A ingests the synthetic world through `OdooDualProtocolStubServer` (`19` `/json/2` + `16–18` `/jsonrpc`) via `ExternalOdooAdapter` (`external_system = 'odoo_ext'`, `slug_prefix = 'rpc_'`), while Pipeline B scrubs the raw export via `scripts/graphlode_scrub.py --allow-pdf-text-convert` into `scrubbed_world.zip` and ingests it via `ArchiveBundleAdapter` (`external_system = 'archive_bundle'`, `slug_prefix = 'arc_'`) in the same PostgreSQL test database, and the oracle evaluator replays all `300` planted candidate/recovery episodes through Module `02`'s `SandboxEngine`.
*   **Then**:
    1. Full-archive PII scanning confirms `0` planted raw synthetic names, emails, phone numbers, ABNs, VAT TRNs, or IBANs appear anywhere in `scrubbed_world.zip`.
    2. Comparing `rpc_<tenant>` vs. `arc_<tenant>` across all `10` tenants and `300` tickets, both pipelines match `OracleExpectation` 100% and match each other on all canonical semantic and financial outputs (`archetype`, `clause_code`, `clause_category`, `language`, `valid_window`, waiver windows, rate-tier classifications, `GL001`–`GL009` outcomes, net bucket hours, `realization_class` sums, `verify_chain_integrity == True`, and deterministic `TrajectoryRecord` sequences), excluding pipeline-namespaced slugs/UUIDs, tenant-salted `row_hash` hex strings, and raw `DeterministicHashEmbeddingProvider` float vectors on clauses whose raw company names were pseudonymized to `ORG_<HEX>`.
    3. Multi-attempt episodes (where Attempt 1 hits a planted `GL003`, `GL004`, or `GL006` rejection and Attempt 2 `<BACKTRACK>`s to the oracle's valid split, engineer, or clause allocation) emit lossless `TrajectoryRecord` `.jsonl` files ready for Module `04` and Sprint 3 `DFSDT` compilation.

## Technical Plan (Architecture)

### 1. Hexagonal Adapter Topology & `5 / 24` Runtime SBOM Boundary

Module `03` introduces package `graphlode.adapters` inside `graphlode-app:latest` (`python:3.12-slim-bookworm`, `UID 10001`), adding one top-level runtime dependency (`pypdf==7.3.1`, `BSD-3-Clause`, zero mandatory transitive runtime packages on Python 3.12) to reach **`5 / 24` pinned runtime SBOM packages**. Both `ExternalOdooAdapter` (`private-vlan`, `external_system = "odoo_ext"`) and `ArchiveBundleAdapter` (`archive-pov`, `external_system = "archive_bundle"`) normalize untrusted external inputs into PSA-agnostic `Canonical*` Pydantic v2 models (`ConfigDict(frozen=True, extra="forbid")`) in Stage 1 before opening any PostgreSQL connection in Stage 2.

```text
+---------------------------------------------------------------------------------------+
| UNTRUSTED CUSTOMER EDGE (Zero Odoo XML Views, Zero Technician Browser Extensions)     |
|                                                                                       |
|  Jump-Box CLI (Python 3.12 stdlib-only)       Live Customer External Odoo (16-18 / 19)|
|  scripts/graphlode_scrub.py                   - /json/2/<model>/<method> (Bearer)     |
|  - File allowlist + key skip-allowlist        - /jsonrpc object.execute_kw            |
|  - HMAC-SHA256 commercial_partner_id tokens   - Origin allowlist, IPv6-unwrapped IP   |
|  - 128-bit nonced date/amount/alias sentinels   pinning, Host preserve, 0 redirects   |
|  - Fail-closed on .pdf (--allow-pdf-...)      - Outbound mail.mt_note (partner_ids=[])|
+---------------------+-----------------------------------------------+-----------------+
                      | scrubbed / local .zip                         | HTTPS / TLSv1.2+
                      v                                               v
+-----------------------------------------+   +-----------------------------------------+
| Profile A: archive-pov                  |   | Profile B: private-vlan                 |
| (db-archive + sandbox-archive, UDS IPC) |   | (db-vlan + sandbox-vlan; internal=true) |
| - ArchiveBundleAdapter (O_NOFOLLOW,     |   | - ExternalOdooAdapter (clock-free       |
|   <=20:1 ratio, staging_archives/ caps, |   |   [T, T+1s) cursor, page_last_id=0,     |
|   external_system='archive_bundle')     |   |   external_system='odoo_ext', 16 MiB)   |
| - LocalSpoolTransport (notes.jsonl)     |   | - ExternalOdooRpcTransport (GL009 guard)|
+---------------------+-------------------+   +-----------------------+-----------------+
                      |                                               |
                      +-----------------------+-----------------------+
                                              v
              +---------------------------------------------------------------+
              | PSA-Agnostic Ingestion & Extraction Core (graphlode.adapters) |
              | - StudioFieldMapper      (entity_type='x_studio_mapping')     |
              | - BilingualMsaParser     (Lam-Alef-safe RTL + pypdf 7.3.1)    |
              | - ChatterSanitizer       (html.parser + author_id staff gate) |
              | - EmbeddingProvider      (1024-dim BLAKE2b deterministic hash)|
              | - IngestionCoordinator   (Stage 1 lock-free -> Stage 2 <=100) |
              | - create_ingest_router() (/rpc/v1/ingest/* mounted on api.py) |
              +---------------+-------------------------------+---------------+
                              |                               |
     graphlode_control (short tx, 0 tenant RLS)      graphlode_app (LifoQueue pool,
     hr.employee -> capacity_allocations             SET LOCAL graphlode.tenant_id,
     (default cost 95.00; preserves locked rates)    advisory lock, lock_timeout='250ms')
                              |                               |
                              v                               v
+---------------------------------------------------------------------------------------+
| CONTAINER: graphlode-db:latest (PostgreSQL 17 + Apache AGE 1.7.0 + pgvector 0.8.0)    |
|                                                                                       |
|  Schema `graphlode` (STRICTLY 6 TABLES)       Schema `graphlode_ops` (0006 + 0007)    |
|  - tenants, agreements, work_events           - outbox_queue (FORCE RLS, GL009)       |
|  - capacity_allocations (4-role split)        - sync_cursors (FORCE RLS, GL007)       |
|  - domain_entities (clauses, waivers,         Per-Tenant Graph `ag_<tenant_id>`       |
|    timesheet_entry, chatter_message,          - Closed 5-label ENTITY_TYPE_TO_AGE     |
|    x_studio_mapping, rule_revision)             single-key MERGE ($1 p_params only)   |
|  - conservation_ledger (GL001-GL006, SHA-256)                                         |
+---------------------------------------------------------------------------------------+
```

### 2. Operational Schema `0007_sync_cursors.sql` & Four-Role Persistence Discipline

#### 2.1 `graphlode_ops.sync_cursors` DDL & Offboarding Integration (`sql/migrations/0007_sync_cursors.sql`)

To preserve schema `graphlode` at its six Module `01` core tables ([AGENTS.md](../../AGENTS.md) §2), per-tenant incremental watermarks reside in `graphlode_ops.sync_cursors`, owned by `graphlode_owner`:

| Column | Type | Constraints & Purpose |
| :--- | :--- | :--- |
| `tenant_id` | `TEXT` | `NOT NULL REFERENCES graphlode.tenants(tenant_id)`. |
| `external_system` | `TEXT` | `NOT NULL CHECK (external_system ~ '^[a-z][a-z0-9_]{1,31}$')` (`'odoo_ext'` or `'archive_bundle'`). |
| `source_model` | `TEXT` | `NOT NULL CHECK (pg_catalog.length(pg_catalog.btrim(source_model)) > 0)` (`'sale.order'`, `'helpdesk.ticket'`, `'project.task'`, `'account.analytic.line'`, `'mail.message'`, `'ir.attachment'`). |
| `last_write_date` | `TIMESTAMPTZ` | `NOT NULL` — high-water mark UTC `write_date` committed for `(tenant_id, external_system, source_model)`. |
| `last_external_id` | `TEXT` | `NOT NULL` — tie-breaking external record ID at `last_write_date` for mid-second micro-batch continuations. |
| `synced_count` | `BIGINT` | `NOT NULL DEFAULT 0 CHECK (synced_count >= 0)` — cumulative rows ingested for zero-SSH observability. |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT now()`. |

*   **Primary Key, `FORCE ROW LEVEL SECURITY` & `GL007` Guard:** `PRIMARY KEY (tenant_id, external_system, source_model)`. `ENABLE` + `FORCE ROW LEVEL SECURITY` defines `sync_cursors_tenant_sel`, `sync_cursors_tenant_ins`, `sync_cursors_tenant_upd` (`tenant_id = NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '')`), and `sync_cursors_owner_del` (`CURRENT_USER = 'graphlode_owner'` with matching `graphlode.tenant_id`). `trg_00_tenant_context` invokes `graphlode.trg_enforce_tenant_context()` (`GL007`). `graphlode_app` receives `SELECT, INSERT, UPDATE` only (`DELETE` revoked; `graphlode_control` holds zero privileges on `sync_cursors`).
*   **Offboarding Update (`graphlode.deprovision_tenant_graph`):** Under `SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions;` and `SET LOCAL ROLE graphlode_owner;`, `0007_sync_cursors.sql` replaces `SECURITY DEFINER` `graphlode.deprovision_tenant_graph(p_tenant_id TEXT)` to execute `DELETE FROM graphlode_ops.sync_cursors WHERE tenant_id = p_tenant_id;` immediately before `DELETE FROM graphlode_ops.outbox_queue WHERE tenant_id = p_tenant_id;`, and re-asserts `REVOKE ALL ON FUNCTION graphlode.deprovision_tenant_graph(TEXT) FROM PUBLIC, graphlode_app; GRANT EXECUTE ON FUNCTION graphlode.deprovision_tenant_graph(TEXT) TO graphlode_control;`.

#### 2.2 Four-Role Micro-Batch Routing, Local-Midnight Anchoring, FK Safety & Closed 5-Label AGE Bijection

`IngestionCoordinator` (`graphlode/adapters/ingestion.py`) separates external network and file I/O (Stage 1: zero open database connection) from bounded Stage-2 persistence micro-batches (`<= 100` records per committed transaction, `SET LOCAL lock_timeout = '250ms'; SET LOCAL statement_timeout = '2s'`, and `SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, 0));` per tenant micro-batch):

1.  **Practice-Wide `hr.employee` Roster Sync (`graphlode_control` Exclusively):**
    *   `IngestionCoordinator.sync_engineers` connects via `control_dsn` (`graphlode_control`) using an in-memory `(last_write_date, last_id)` watermark on `ExternalOdooAdapter` (avoiding `graphlode_control` table grants or host-file split-brain after `pg_restore`).
    *   When Odoo `hr.employee.hourly_cost` is missing or `<= 0`, `ExternalOdooAdapter` substitutes configurable `default_loaded_hourly_cost` (`Decimal("95.00")`) and maps archived `active == False` employees with `shift_minutes_free = 0`. Practice-wide `hr.employee` custom fields (`x_studio_clearances`, `x_studio_skills`) map via adapter configuration `employee_field_aliases: dict[str, str] | None`.
    *   Upserts `graphlode.capacity_allocations` via `ON CONFLICT (external_system, external_engineer_ref) DO UPDATE`, refreshing `held_clearances`, `skill_tags`, and `shift_minutes_free`, preserving existing per-tenant staffing limits via `allowed_tenant_ids = COALESCE(EXCLUDED.allowed_tenant_ids, graphlode.capacity_allocations.allowed_tenant_ids)`, and preserving existing positive `capacity_allocations.loaded_hourly_cost` unless `refresh_hourly_costs=True` is explicitly passed.
2.  **`tenants` Upsert & Tenant-Timezone Local-Midnight Date Anchoring (`graphlode_app`):**
    *   Upserts `graphlode.tenants` via `INSERT INTO graphlode.tenants (tenant_id, external_system, external_tenant_ref, currency_code, work_calendar_code, timezone_iana, holiday_dates, regulatory_profile, required_clearances) VALUES (...) ON CONFLICT (tenant_id) DO UPDATE SET currency_code = EXCLUDED.currency_code, work_calendar_code = EXCLUDED.work_calendar_code, timezone_iana = EXCLUDED.timezone_iana, holiday_dates = EXCLUDED.holiday_dates, regulatory_profile = EXCLUDED.regulatory_profile, required_clearances = EXCLUDED.required_clearances`.
    *   Bare `YYYY-MM-DD` contract, clause, and chatter-waiver start/end dates anchor to `ZoneInfo(tenant.timezone_iana)` local midnight (`[start 00:00:00 local, (end + 1 day) 00:00:00 local)` converted to UTC `TIMESTAMPTZ`), while open-ended Odoo contracts (`date_end in (False, None, "")`) map to `valid_to = None` (`'[valid_from,infinity)'::tstzrange`).
3.  **Overlap-Safe `agreements` Upsert Preserving `SDM_SIGNED_OFF` (`graphlode_app`):**
    *   Because `graphlode.agreements` enforces `EXCLUDE USING gist (tenant_id WITH =, external_system WITH =, external_agreement_ref WITH =, valid_window WITH &&)`, `IngestionCoordinator` queries `SELECT agreement_id, ruleset_status, signed_off_by, signed_off_at FROM graphlode.agreements WHERE tenant_id = %s AND external_system = %s AND external_agreement_ref = %s AND valid_window && %s::tstzrange FOR UPDATE;`:
        *   **`0` matches:** Inserts a new row with `ruleset_status = 'DRAFT_UNVERIFIED'`, `signed_off_by = NULL`, and `signed_off_at = NULL`.
        *   **`1` match:** Updates `valid_window`, `archetype`, `monthly_mrr`, `target_ehr_floor`, `prepaid_hours_cap`, and `rate_card_matrix` in place while leaving `ruleset_status`, `signed_off_by`, and `signed_off_at` untouched.
        *   **`>1` matches:** Raises `AgreementWindowConflictError`.
4.  **`work_events` Composite-FK Immutability, External SLA Authority & `timesheet_entry` Mapping (`graphlode_app`):**
    *   When an incoming ticket/task omits an explicit `external_agreement_ref` (`sale_order_id`), `IngestionCoordinator` resolves the tenant's single covering agreement at `service_timestamp`; if zero or multiple agreements cover `service_timestamp`, it records `IngestionDiagnostic(code="unlinked_work_event", ...)` and skips the unlinked event rather than failing the batch.
    *   `helpdesk.ticket` and `project.task` upsert into `graphlode.work_events` via `ON CONFLICT (tenant_id, external_system, external_source_model, external_event_ref) DO UPDATE`, copying External Odoo's `sla_deadline` / `date_deadline` verbatim into `authoritative_sla_due_at` and guarding `agreement_id` against post-settlement composite FK (`23503`) mutation:
        ```sql
        agreement_id = CASE
            WHEN EXISTS (
                SELECT 1 FROM graphlode.conservation_ledger cl
                 WHERE cl.tenant_id = graphlode.work_events.tenant_id
                   AND cl.event_id = graphlode.work_events.event_id
            ) OR EXISTS (
                SELECT 1 FROM graphlode_ops.outbox_queue oq
                 WHERE oq.tenant_id = graphlode.work_events.tenant_id
                   AND oq.event_id = graphlode.work_events.event_id
            ) THEN graphlode.work_events.agreement_id
            ELSE EXCLUDED.agreement_id
        END
        ```
    *   Each `account.analytic.line` with `unit_amount > 0` persists into `graphlode.domain_entities` (`entity_type = 'timesheet_entry'`, `external_system`, `external_entity_ref = external_timesheet_ref`, `valid_window = format('[%s,infinity)', service_timestamp)::tstzrange`) with `canonical_payload` storing `event_id`, `external_event_ref`, `agreement_id`, `engineer_id`, `hours`, `service_timestamp`, and `content_sha256`.
5.  **Persisted `canonical_payload["content_sha256"]` Bi-Temporal `domain_entities` Supersession:**
    *   Every `domain_entities` upsert (`contract_clause`, `waiver`, `chatter_promise`, `chatter_message`, `timesheet_entry`, `x_studio_mapping`) computes `content_sha256` over canonical JSON (`sort_keys=True`, excluding `"content_sha256"`) concatenated with normalized UTC ISO-8601 `(valid_from, valid_to)` bounds, persists `"content_sha256"` inside `canonical_payload`, and queries any active row (`tx_superseded_at IS NULL`) `FOR UPDATE`:
        *   Matching `canonical_payload->>'content_sha256'`: skips mutation idempotently and reuses `(entity_uid, age_element_id)`.
        *   Differing `content_sha256`: sets `tx_superseded_at = now()` on the prior active row, inserts a new active row (`entity_uid = uuid4()`), and wires `(:<vlabel> {entity_uid: $new_uid})-[:SUPERSEDES]->(:<vlabel> {entity_uid: $old_uid})`.
6.  **Closed 5-Label `Apache AGE` Vertex Bijection & Single-Key `MERGE` Wiring (`$1` `p_params` Only):**
    *   `IngestionCoordinator` resolves vertex labels strictly from the closed 5-constant ASCII dictionary `ENTITY_TYPE_TO_AGE_VLABEL: Final[dict[str, str]] = {"contract_clause": "ContractClause", "waiver": "Waiver", "chatter_promise": "ChatterPromise", "runbook": "Runbook"}` via `vlabel = ENTITY_TYPE_TO_AGE_VLABEL.get(entity_type, "DomainEntity")` (plus `Agreement`, `WorkEvent`, and `CIAsset` from Module `01`'s 14 pre-created labels). Raw `entity_type` strings are never interpolated into `p_cypher`:
        *   `MERGE (a:Agreement {agreement_id: $agr_id}) MERGE (c:ContractClause {entity_uid: $uid}) SET c.entity_type = $etype MERGE (a)-[:GOVERNS]->(c) RETURN id(c)`
        *   `MERGE (a:Agreement {agreement_id: $agr_id}) MERGE (w:WorkEvent {event_id: $ev_id}) MERGE (a)-[:GOVERNS]->(w) RETURN id(w)`
        *   `MERGE (w:WorkEvent {event_id: $ev_id}) MERGE (ci:CIAsset {ci_ref: $ci_ref}) MERGE (w)-[:AFFECTS_CI]->(ci) RETURN id(ci)`
        *   `MERGE (w:WorkEvent {event_id: $ev_id}) MERGE (d:<vlabel> {entity_uid: $uid}) SET d.entity_type = $etype MERGE (w)-[:CITES_PROVENANCE]->(d) RETURN id(d)`
        *   When `entity_type in ("waiver", "chatter_promise")` **and** `waived_clause_ref` resolves to a non-null `contract_clause` `entity_uid` `$c_uid`: `MERGE (wv:<vlabel> {entity_uid: $w_uid}) SET wv.entity_type = $etype MERGE (c:ContractClause {entity_uid: $c_uid}) MERGE (wv)-[:WAIVES]->(c) RETURN id(wv)` (when `waived_clause_ref` is `None`, only the `(:WorkEvent)-[:CITES_PROVENANCE]->(:<vlabel>)` edge is merged, never a null-key `:ContractClause`).
        *   On supersession: `MERGE (cur:<vlabel> {entity_uid: $new_uid}) SET cur.entity_type = $etype MERGE (prev:<vlabel> {entity_uid: $old_uid}) MERGE (cur)-[:SUPERSEDES]->(prev) RETURN id(cur)`.

### 3. Dual-Protocol `OdooRpcClient` (`19+` `/json/2` + `16–18` `/jsonrpc`) & `ExternalOdooRpcTransport`

#### 3.1 DNS-Pinned `HTTPConnection` Subclasses, IPv6 Unwrapping & Clock-Free `[T, T + 1s)` Cursor (`graphlode/adapters/odoo_rpc.py`)

`OdooRpcClient` uses Python standard-library `http.client`, `ssl`, `socket`, and `ipaddress` directly (zero SBOM cost, zero `urllib.request` proxy inheritance, zero automatic redirects):

*   **Origin Allowlist, IPv6 Transition Unwrapping & Enterprise CA Support:**
    *   Parses `base_url` at construction into `(scheme, host, port)`, verifies exact normalized `scheme://host[:port]` membership in `GRAPHLODE_ODOO_ALLOWED_ORIGINS`, rejects embedded userinfo/query/fragment components, and requires `scheme == "https"` unless that exact `http://host:port` origin is allowlisted.
    *   Validates Odoo identifiers prior to any RPC call (`model ~ '^[a-z][a-z0-9_.]*$'`, `method ~ '^[a-z][a-z0-9_]*$'`) and builds its `ssl.SSLContext` via `ssl.create_default_context(cafile=str(ca_bundle_path) if ca_bundle_path else None)` (`minimum_version = ssl.TLSVersion.TLSv1_2`), supporting internal enterprise Root CAs via optional `GRAPHLODE_ODOO_CA_BUNDLE`.
    *   Resolves `host` via injectable `addrinfo_resolver(host, port, 0, socket.SOCK_STREAM)` on every request. For each resolved IP, unwraps IPv6 transition representations (`ip.ipv4_mapped`, `ip.sixtofour`, and RFC 6052 NAT64 `64:ff9b::/96` trailing 32 bits) before blocking unspecified, link-local, multicast, and cloud-metadata blocks (`0.0.0.0/8`, `169.254.0.0/16`, `100.100.100.200/32`, `::/128`, `fe80::/10`, `fd00:ec2::254/128`, `ff00::/8`). Loopback addresses (`127.0.0.0/8`, `::1/128`) are blocked unless `host.lower() in {"127.0.0.1", "::1", "localhost"}` **and** that loopback origin is explicitly listed in `GRAPHLODE_ODOO_ALLOWED_ORIGINS` (so an allowlisted VLAN hostname cannot DNS-rebind to `127.0.0.1`).
*   **`_PinnedHTTPConnection` / `_PinnedHTTPSConnection` (`Host` Preservation & Clean TLS Teardown):**
    *   Subclasses `http.client.HTTPConnection(host, port, timeout=...)` and `http.client.HTTPSConnection(host, port, timeout=..., context=...)` overriding `connect()` to open `raw_sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)` while keeping `self.host = host` so `http.client` emits `Host: <host>[:<port>]` verbatim.
    *   In `_PinnedHTTPSConnection.connect()`, wraps `raw_sock` inside `try: self.sock = self._ssl_context.wrap_socket(raw_sock, server_hostname=self.host) except BaseException: raw_sock.close(); raise`, preventing unclosed socket warnings under `pytest -W error` when TLS hostname or certificate validation rejects a peer.
    *   Aborts immediately with `OdooOriginSecurityError` on any HTTP `300–399` status code and reads responses in `64 KiB` chunks up to `max_response_bytes = 16 * 1024 * 1024` (`16 MiB`), raising `OdooPayloadTooLargeError` if exceeded.
*   **Dual Odoo Wire Protocols & Metadata-First Attachment Reads:**
    *   `protocol = "json2"` (**Odoo 19+**): `POST /json/2/<model>/<method>` with `Authorization: Bearer <api_key>`, `Content-Type: application/json; charset=utf-8`, and optional `X-Odoo-Database: <db_name>`.
    *   `protocol = "jsonrpc"` (**Odoo 16–18**): `POST /jsonrpc` JSON-RPC 2.0 envelope calling `service: "object"`, `method: "execute_kw"`, `args: [db_name, uid, api_key, model, method, positional_args, keyword_args]`.
    *   `ExternalOdooAdapter` maps root companies (`res.partner` where `is_company = True` and `commercial_partner_id[0] == id`) to `CanonicalTenant`, `sale.order` contracts/subscriptions to `CanonicalAgreement`, `helpdesk.ticket` and `project.task` to `CanonicalWorkEvent`, `account.analytic.line` to `CanonicalTimesheetEntry`, and `mail.message` to `CanonicalChatterNote`, passing `context={"active_test": False}` on historical reads. For `ir.attachment` (`res_model = 'sale.order'`), it paginates lightweight metadata first (omitting Base64 `datas`) and fetches `datas` one attachment at a time only for `.pdf`/`.txt`/`.md` attachments with `file_size <= 10 * 1024 * 1024` (`10 MiB`, emitting `IngestionDiagnostic(code="attachment_too_large", ...)` above cap).
*   **Clock-Free Half-Open 1-Second `write_date` Cursor (`[T, T + 1s)`):**
    *   Given stored `(T, stored_last_id)` (where `T = last_write_date.astimezone(UTC).replace(microsecond=0)` and `T_next = T + timedelta(seconds=1)`):
        1. **Boundary-second `[T, T + 1s)` drain (`order="id asc"`):** At the start of a fresh incremental poll (`resume_mid_second=False`), sets `page_last_id = 0` so any record with `id < int(stored_last_id)` modified later inside the same UTC second `T` is re-fetched and upserted idempotently (honoring `page_last_id = int(stored_last_id)` only when `resume_mid_second=True` continues a mid-second micro-batch). Pages through `[["write_date", ">=", T_str], ["write_date", "<", T_next_str], ["id", ">", page_last_id]]` with `order="id asc"`, `limit=page_size` (default `200`), advancing `page_last_id` to each page's maximum `id` until an empty page is returned.
        2. **Forward step (`write_date >= T_next`):** Queries `[["write_date", ">=", T_next_str]]` with `order="write_date asc, id asc"`, `limit=page_size`. Whenever a non-empty page ends at second `tail_sec`, drains the remainder of `[tail_sec, tail_sec + 1s)` via rule (1) starting from the highest `id` already seen at `tail_sec`, then steps to `tail_sec + 1s` until Odoo returns empty—requiring zero comparison against Graphlode's wall clock.

#### 3.2 Follower-Safe, Idempotent `ExternalOdooRpcTransport` (`OutboxTransport`)

`ExternalOdooRpcTransport` (`graphlode/adapters/odoo_rpc.py`) plugs into Module `02`'s `OutboxWorker` and `create_sandbox_app`:

1.  Calls `assert_internal_chatter_safe(item)` pre-wire (raising `PublicChatterLeakError` [`GL009`] on any non-internal flag or recipient).
2.  Validates `item.target_model in {"helpdesk.ticket", "project.task", "sale.order"}` and `record_id = int(item.target_record_ref)`.
3.  Formats `marker = f"[graphlode-outbox:{item.outbox_id}]"` and an HTML-escaped `<p>...</p>` body (`html.escape(item.note_body_md, quote=True)`) ending with `marker`. When `item.attempt_count > 1`, queries `mail.message` (`[["model", "=", item.target_model], ["res_id", "=", record_id], ["body", "ilike", marker]]`, `limit=1`) first and returns the existing `"odoo_msg:<id>"` if already posted on a timed-out prior attempt.
4.  Calls `message_post` on `(item.target_model, [record_id])` with `body=safe_html_body`, `message_type="comment"`, `subtype_xmlid="mail.mt_note"`, `partner_ids=[]`, and `context={"mail_create_nosubscribe": True, "mail_post_autofollow": False}`. Rejects `isinstance(res, bool)` (`True` in Python satisfies `isinstance(True, int)`), unwraps `int` or single-element `[int]`, verifies `msg_id > 0`, and returns `f"odoo_msg:{msg_id}"`.

### 4. Hardened `ArchiveBundleAdapter`, Zero-SSH `x_studio_*` Mapper, Bilingual Parser & Chatter Sanitizer

#### 4.1 Hardened `.zip` Bundle Format & `O_NOFOLLOW` Stream Reader (`graphlode/adapters/archive_bundle.py`)

`ArchiveBundleAdapter` stamps `external_system = "archive_bundle"` and reads `.zip` bundles containing `manifest.json` (`format_version: "1.0"`, `exported_at`, `tenants: list[str]`, `contract_files: list[str]`), `employees.jsonl`, `partners.jsonl`, `agreements.jsonl` (each row carrying `contract_attachments: list[str]` pointing to `contracts/<file>`), `work_events.jsonl`, `timesheets.jsonl`, `chatter.jsonl`, optional `studio_mappings.jsonl`, and `contracts/*.{pdf,txt,md}` directly in memory without extracting files to disk:

*   **`O_NOFOLLOW` Descriptor Validation & Path Traversal Rejection:** `validate_staged_archive_path(archive_path, staging_root, *, tenant_id=None)` verifies `staging_root` containment (`staging_archives/<tenant_id>/` when `tenant_id` is set, or `staging_archives/` when `tenant_id=None`), opens the descriptor with `os.open(candidate, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))`, checks `stat.S_ISREG(os.fstat(fd).st_mode)` and `st_size <= 128 MiB`, and passes the open binary file object directly into `zipfile.ZipFile`. Rejects any `ZipInfo.filename` starting with `/` or `\`, containing `..` components, NUL bytes, or Windows drive prefixes, or carrying POSIX symlink mode bits (`((info.external_attr >> 16) & 0o170000) == 0o120000`).
*   **Streamed Decompression-Bomb Ceilings:** Enforces `max_entries = 5_000`, `max_single_entry_bytes = 32 MiB`, `max_total_unpacked_bytes = 256 MiB`, and `max_compression_ratio = 20.0`, reading `64 KiB` chunks via `zf.open(info, "r")` and raising `ArchiveSecurityError` the instant actual unpacked bytes exceed `max(1_048_576, info.compress_size * 20)`, `32 MiB` per entry, or `256 MiB` total.

#### 4.2 Declarative Zero-SSH `x_studio_*` Field Mapper (`graphlode/adapters/studio_mapper.py`)

Customer `x_studio_*` mappings persist per `(tenant_id, source_model)` in `graphlode.domain_entities` (`entity_type = 'x_studio_mapping'`, `external_system = 'graphlode_local'`, `external_entity_ref = source_model`, `valid_window = '[-infinity,infinity)'`):

*   `StudioMappingSpec` defines `source_model`, `field_aliases: dict[str, str]` (mapping canonical target fields such as `archetype`, `priority_level`, `escalation_tier`, `required_clearances`, `ci_asset_refs`, or `prepaid_hours_cap` to customer `x_studio_*` keys), `value_maps: dict[str, dict[str, Any]]` (translating picklist labels such as `"Gold Fixed Fee"` -> `"AYCE"`), and `defaults: dict[str, Any]`.
*   `PUT /rpc/v1/ingest/studio_mapping` supersedes changed active mappings via `content_sha256` diffing (`tx_superseded_at = now()`) and wires `(:DomainEntity)-[:SUPERSEDES]->(:DomainEntity)` in `ag_<tenant_id>`.

#### 4.3 `Lam-Alef`-Safe Pre-`NFKC` Visual-Order Arabic Normalizer & Bilingual MSA Parser (`graphlode/adapters/msa_parser.py`)

`BilingualMsaParser` parses raw `.pdf` bytes (`pypdf==7.3.1` `PdfReader(io.BytesIO(pdf_bytes), strict=False)`) and `.txt`/`.md` contracts through one shared pipeline:

1.  **PDF Page, Character & Diagnostic Guards:** Enforces `max_pdf_pages = 200` and `max_extracted_chars = 2_000_000`. Emits `IngestionDiagnostic(code="encrypted_or_corrupt_pdf", ...)` on encrypted or unreadable PDF streams, `IngestionDiagnostic(code="unreadable_scanned_pdf", ...)` when total extracted non-whitespace characters `< 32`, and `IngestionDiagnostic(code="partial_scanned_pdf_pages", ...)` when individual pages in a multi-page PDF yield zero non-whitespace text.
2.  **`Lam-Alef`-Safe Line-Level Visual-Order Reversal (`normalize_bilingual_text`):**
    *   Inspects each line **before** `unicodedata.normalize("NFKC", ...)`, counting non-`Lam-Alef` contextual Presentation Form glyphs (`U+FB50–U+FDFF`, `U+FE70–U+FEF4`, `U+FEFD–U+FEFF`, excluding `U+FEF5–U+FEFC` `Lam-Alef` ligatures) as a share of all Arabic letters on the line.
    *   Triggers visual-order line reversal only when non-`Lam-Alef` Presentation Form glyphs account for `>= 50%` of the line's Arabic letters (so logical-order Arabic PDFs containing `Lam-Alef` ligatures are never reversed). When triggered, reverses contiguous RTL phrase spans (including inter-word spaces and Arabic punctuation) as a unit while keeping embedded LTR islands (ASCII/Latin identifiers, ISO dates, decimal amounts, currency codes, and section numbers `4.2`) in LTR order.
    *   Applies `unicodedata.normalize("NFKC", line)`, strips Unicode bidirectional override controls (`U+202A–U+202E`, `U+2066–U+2069`) and Tatweel (`U+0640`), and normalizes Arabic-Indic (`U+0660–U+0669`) and Extended Arabic-Indic (`U+06F0–U+06F9`) digits to ASCII `0–9`.
3.  **Extension-Agnostic Clause Ref, Token-Neutral Language Ratio & Embedding:**
    *   Segments numbered and headed clauses across English (`Clause`, `Section`, `Article`, `Schedule`, `Exclusion`, `Out of Scope`, `Rate Card`, `After-Hours`) and canonical Arabic (`البند`, `المادة`, `الملحق`, `الاستثناءات`, `خارج النطاق`, `جدول الأسعار`, `خارج ساعات العمل`), assigning extension-agnostic `external_clause_ref = f"{external_agreement_ref}:clause:{clause_code}"` so `.pdf` and scrubbed `.txt` extractions mint identical identifiers.
    *   Strips minted scrubber tokens (`\b(?:ORG|CONTACT|ENG|EMAIL|PHONE|TAX|IBAN)_[0-9A-F]{10}\b`) in one regex line before computing Arabic-vs-Latin script character ratios (`"en"`, `"ar"`, or `"bilingual"`), ensuring scrubbed Arabic clauses never flip `"ar"` -> `"bilingual"` due to ASCII `ORG_<HEX>` tokens.
    *   Computes `1024`-dimensional L2-normalized signed `BLAKE2b` vectors via `DeterministicHashEmbeddingProvider` (falling back to unit basis vector `[1.0] + [0.0] * 1023` on empty/zero-norm inputs so `pgvector` cosine `<=>` never returns `NaN`).

#### 4.4 HTML Chatter Sanitizer & `author_id` Internal-Staff Waiver Gate (`graphlode/adapters/chatter.py`)

`ChatterSanitizer` processes untrusted `mail.message` records before Stage-2 persistence:

*   **Zero-Dependency HTML & Script Stripping:** Subclasses stdlib `html.parser.HTMLParser` (`convert_charrefs=True`), discarding `<script>`, `<style>`, `<template>`, and HTML comment blocks, converting block tags (`<p>`, `<br>`, `<li>`, `<div>`, `<tr>`) to newlines, stripping remaining tags, normalizing text via `normalize_bilingual_text`, and wrapping sanitized output in `{"untrusted_data": True, "content_sha256": ..., "sanitized_text": ...}`.
*   **`mail.message.author_id` Internal-Staff Waiver Authority Gate:**
    *   Stage-1 adapters resolve internal authorship strictly from `mail.message.author_id` (`res.partner` ID, never mailgateway `create_uid`) matched against verified internal `hr.employee` partner/contact IDs (`user_partner_id` / `work_contact_id` whose `res.users.share == False` and `commercial_partner_id != client_commercial_partner_id`), and `ArchiveBundleAdapter` cross-checks `author_employee_ref` against `employees.jsonl` (ignoring unverified `author_is_internal_staff` booleans if `author_employee_ref` is absent from the employee roster).
    *   **External client / portal authors:** Always emit `entity_kind = "chatter_message"` (`waived_clause_ref = None`), preventing client self-waiver spoofing under `GL004`.
    *   **Verified internal staff authors:** When sanitized text matches bilingual waiver/goodwill keywords (`"fee waived"`, `"waive after-hours"`, `"no charge"`, `"goodwill waiver"`, `"إعفاء من الرسوم"`, `"بدون رسوم"`, `"استثناء من البند"`):
        *   If the message cites an explicit clause number (`Clause <code>`, `Section <code>`, `البند <code>`, `المادة <code>`) and `external_agreement_ref` is known, emits `entity_kind = "waiver"` with `waived_clause_ref = f"{external_agreement_ref}:clause:{clause_code}"`.
        *   If no explicit clause number is cited, emits `entity_kind = "chatter_promise"` with `waived_clause_ref = None`.
        *   Explicit date ranges (`YYYY-MM-DD`..`YYYY-MM-DD`) anchor to `ZoneInfo(tenant.timezone_iana)` local midnight; undated single-ticket internal waivers default to `[service_timestamp, service_timestamp + timedelta(days=30))`.

### 5. Allowlist-Inverted Standard-Library Customer PII Scrubber (`scripts/graphlode_scrub.py`)

`scripts/graphlode_scrub.py` runs standalone under `python3 -I` on any Python 3.12 customer jump-box with **zero top-level third-party imports** and **zero `graphlode.*` imports anywhere in its AST**:

1.  **Strict Input-File Allowlist & Fail-Closed `.pdf` Policy:**
    *   Inspects every file under `--input-dir` first against the closed allowlist `{manifest.json, employees.jsonl, partners.jsonl, agreements.jsonl, work_events.jsonl, timesheets.jsonl, chatter.jsonl, studio_mappings.jsonl, contracts/*.txt, contracts/*.md}` (plus `contracts/*.pdf` solely when `--allow-pdf-text-convert` is passed). Any unexpected file (`.docx`, `.xlsx`, `.png`, `.eml`) or raw `.pdf` without `--allow-pdf-text-convert` causes `graphlode_scrub.py` to exit with code `2` listing every offending path without creating `--output-zip`.
    *   When `--allow-pdf-text-convert` is set, lazily imports `pypdf` (exiting `2` if missing; zero `GPL` `pdftotext` subprocess calls), extracts and normalizes text via `normalize_bilingual_text`, scrubs it via Pass 2, writes `contracts/<stem>.txt` into `--output-zip`, omits all raw `.pdf` bytes, and rewrites matching `.pdf` paths in `agreements.jsonl` (`contract_attachments`) and `manifest.json` (`contract_files`) to `contracts/<stem>.txt`.
2.  **Pass 1 (`HMAC-SHA256` `commercial_partner_id` Hierarchy & Stopword-Guarded Alias Index):**
    *   Loads a 256-bit hex secret (`--salt-file` or `GRAPHLODE_SCRUB_SALT`) or generates `secrets.token_hex(32)` plus a per-run 128-bit random sentinel nonce `nonce = secrets.token_hex(16)`.
    *   Resolves parent pointers in `partners.jsonl` to root `commercial_partner_id = C`, minting deterministic `ORG_<HMAC(salt, f"org:{C}")[:10].upper()>` (and `org-<hex>.scrubbed.invalid`), `CONTACT_<HMAC(salt, f"contact:{C}:{partner_id}")[:10].upper()>`, and `ENG_<HMAC(salt, f"emp:{emp_id}")[:10].upper()>`.
    *   Indexes normalized full legal names, commercial names, HTML-escaped variants (`html.escape(alias)`), contact names, emails, phones, tax IDs, IBANs, and stripped legal-suffix stems (`Pty Ltd`, `Limited`, `Ltd`, `LLC`, `Inc`, `PJSC`, `FZ-LLC`, `ش.ذ.م.م`, `ذ.م.م`) subject to a stem guard (`len(stem) >= 4` and lowercase single-word stem not in the contract-keyword stopword blocklist `{"standard", "support", "service", "services", "managed", "security", "global", "group", "systems", "solutions", "holdings", "clause", "section", "schedule", "agreement", "waiver"}`), sorted **`longest-first` (`len(alias) DESC, alias ASC`)**.
3.  **Pass 2 (Structural-Key Skip-Allowlist & Four-Step Nonced Sentinel Pipeline):**
    *   **JSON/JSONL Allowlist Inversion:** Preserves numeric/boolean values and string values only on explicit structural/enum/timestamp keys (`id`, `parent_id`, `commercial_partner_id`, `partner_id`, `agreement_id`, `event_id`, `employee_id`, `external_*`, `author_employee_ref`, `archetype`, `currency_code`, `work_calendar_code`, `timezone_iana`, `holiday_dates`, `regulatory_profile`, `required_clearances`, `held_clearances`, `skill_tags`, `priority_level`, `escalation_tier`, `clause_code`, `clause_category`, `language`, `waived_clause_ref`, `contract_attachments`, `source_model`, `format_version`, and ISO-8601 timestamp keys), running **every other string value** (including `email_from`, `reply_to`, `record_name`, `body`, `subject`, `description`, `clause_text`, and custom `x_studio_*` strings) through the four-step pipeline:
        1. **Step 1 (Nonced Date & Multi-Currency Amount Protection):** Masks ISO-8601 timestamps/dates and both currency-prefixed and currency-suffixed decimal amounts across `AUD`, `NZD`, `AED`, `SAR`, `QAR`, `BHD`, `KWD`, `OMR`, `USD`, `EUR`, `GBP`, `A$`, `NZ$`, and `$` with `__GL_KEEP_<nonce>_<idx>__`.
        2. **Step 2 (`Longest-First` Alias Replacement Wrapped in Nonced Token Sentinels):** Unescapes/matches HTML `mailto:`/`tel:` attributes and case-insensitive whitespace-flexible aliases with word/Arabic boundaries, wrapping every emitted pseudonym in `__GL_TOK_<nonce>_<idx>__` so Step 3 never double-hashes minted tokens.
        3. **Step 3 (Arabic-Indic-Normalized Format Sweeps Without Checksum Skipping):** Normalizes Arabic-Indic (`U+0660–U+0669`, `U+06F0–U+06F9`) digits on non-sentinel spans and sweeps residual emails, space/hyphen-grouped ISO-13616 IBANs, 15-digit GCC VAT TRNs, 11-digit Australian ABNs, and E.164 + domestic AU/NZ/GCC phone numbers (`+61`, `04xx`, `+64`, `+971`, `05x`, `+966`) by format without Mod-97/Mod-89 checksum gating (so 1-digit human typos are still scrubbed), replacing matches with `EMAIL_<HEX>`, `IBAN_<HEX>`, `TAX_<HEX>`, and `PHONE_<HEX>`.
        4. **Step 4 (Single-Pass Nonced Sentinel Restoration):** Restores `__GL_TOK_<nonce>_<idx>__` and `__GL_KEEP_<nonce>_<idx>__`.
    *   Optional `--escrow-map-out <path>` writes the local reverse dictionary (`0600` mode) strictly outside `--output-zip`.

### 6. Composable `/rpc/v1/ingest/*` FastAPI Surface & Planted-Oracle Simulator

#### 6.1 Composable FastAPI Ingestion Router & HTTP Error Mapping (`graphlode/adapters/api.py`)

`create_ingest_router(...) -> APIRouter` mounts under `/rpc/v1/ingest` alongside Module `02`'s `/rpc/v1/sandbox` router on `create_sandbox_app()` (reusing exported `build_internal_token_guard` and `constraint_error_json` from `graphlode.sandbox.api` and `validate_tenant_slug` from `graphlode.sandbox.outbox`):

*   **Endpoints:**
    *   `POST /rpc/v1/ingest/archive` (`ArchiveIngestRequest` -> `ArchiveIngestResponse`): Validates staged `.zip` path under `${GRAPHLODE_RUNTIME_DIR}/.graphlode/runtime/staging_archives/<tenant_id>/` (when `request.tenant_id` is provided, verifying every bundle record matches `request.tenant_id`) or `staging_archives/` (when `request.tenant_id` is `None` for multi-tenant PoV bootstrap archives), opens via `O_NOFOLLOW`, ingests via `ArchiveBundleAdapter` + `IngestionCoordinator`, optionally unlinks the staged `.zip` when `unlink_after_ingest=True`, and returns ingestion counts + `diagnostics`. `purge_tenant_runtime_artifacts` in `graphlode/sandbox/trajectory.py` erases `.graphlode/runtime/staging_archives/<tenant_id>/` on tenant offboarding.
    *   `POST /rpc/v1/ingest/odoo/sync` (`OdooSyncRequest` -> `OdooSyncResponse`): Runs optional `hr.employee` roster sync (`graphlode_control` when `sync_engineers=True`) and incremental per-tenant External-Odoo sync (`graphlode_app`), returning counts, updated `SyncCursorRecord` watermarks, and `diagnostics`.
    *   `PUT /rpc/v1/ingest/studio_mapping` (`StudioMappingUpsertRequest` -> `StudioMappingUpsertResponse`): Upserts or supersedes a tenant's declarative `x_studio_mapping` in `graphlode.domain_entities` + `ag_<tenant_id>`.
    *   `GET /rpc/v1/ingest/cursors` (query `tenant_id: str`, optional `external_system: str | None = None` -> `SyncCursorsResponse`): Returns per-tenant `graphlode_ops.sync_cursors` rows ordered by `(external_system, source_model)`.
*   **Deterministic HTTP Error Status Table:**
    *   `401 Unauthorized`: Missing or invalid `X-Graphlode-Internal-Token` header when internal token auth is configured.
    *   `400 Bad Request`: `GraphlodeConstraintError` (`GL007` invalid `tenant_id` slug, `GL008`, `GL009`), `ArchiveSecurityError` (path traversal, symlink, `O_NOFOLLOW` failure, byte/ratio cap), `OdooOriginSecurityError` (unallowlisted origin, blocked IP, HTTP `3xx` redirect), or tenant-mismatch inside a single-tenant staged archive.
    *   `409 Conflict`: `AgreementWindowConflictError` (`>1` overlapping historical agreements for the same `(tenant_id, external_system, external_agreement_ref)`).
    *   `502 Bad Gateway`: `OdooPayloadTooLargeError` (`> 16 MiB` upstream RPC response) or upstream External-Odoo HTTP `4xx`/`5xx` / malformed JSON-RPC error payload.
    *   `503 Service Unavailable`: `POST /rpc/v1/ingest/odoo/sync` invoked when `odoo_client is None` (e.g., `archive-pov` profile) or `sync_engineers=True` when `control_dsn is None`.

#### 6.2 10-Tenant / 300-Ticket Planted-Oracle Differential Parity Simulator (`tests/simulation/world_gen.py`)

`tests/simulation/world_gen.py` builds a seeded synthetic MSP/MSSP universe (`seed = 20261208`):

*   **`5 ANZ` + `5 GCC` Tenants & `12` Engineers:** Covers `AUD`/`NZD` (`ANZ_MON_FRI`, `Australia/Sydney`, `Pacific/Auckland`, `DISP`, `APRA_CPS_230`) and `AED`/`SAR` (`UAE_MON_FRI_FRI_PRAYER` Friday `12:00 <= local_time < 14:30` prayer window in `Asia/Dubai` per `0005_calendars_and_diagnostics.sql`; `KSA_SUN_THU` in `Asia/Riyadh`; `NESA_CLEARED`, `NCA_CLEARED`), `x_studio_*` schemas on 4 tenants, multi-level `commercial_partner_id` hierarchies with spaced/Arabic-Indic PII, and `/Type0` `/Identity-H` bilingual EN/AR PDF MSAs containing visual-order Arabic Presentation Forms-B exclusion lines.
*   **`300` Planted Work Events (`30` per tenant) & Side-by-Side Dual-Pipeline Parity:** Plants deterministic cohorts across `GL001`–`GL009` (covered AYCE delivery, prepaid block burndown hitting cumulative `GL006` exhaustion with `<BACKTRACK>` split recovery into `VARIATION_DRAFT_OR_APPROVED`, unsigned `DRAFT_UNVERIFIED` agreements hitting `GL002` until SDM sign-off, uncleared engineer assignment hitting `GL003` with `<BACKTRACK>` to a cleared engineer, active vs. expired internal `author_id` waivers [`GL004`] plus external client waiver-spoof attempts, out-of-window SOWs [`GL005`], and non-internal outbox rejection [`GL009`]). Pipeline A (`slug_prefix="rpc_"`, `external_system="odoo_ext"`, `allowed_tenant_ids` scoped to `rpc_*`) and Pipeline B (`slug_prefix="arc_"`, `external_system="archive_bundle"`, `allowed_tenant_ids` scoped to `arc_*`, scrubbed via `python3 -I scripts/graphlode_scrub.py --allow-pdf-text-convert`) execute in the same PostgreSQL test database and assert 100% match against `OracleExpectation` plus canonical semantic and financial equivalence across `rpc_<tenant>` and `arc_<tenant>`.

## Alternatives Considered

### Alternative A: Customer-Side Odoo Addon (`ir.ui.view` XML + Push Webhooks)

*   **Pros**: Pushes pre-normalized JSON events from Odoo on record save without cursor polling or `x_studio_*` translation tables.
*   **Cons**: Violates [AGENTS.md](../../AGENTS.md) §3 and [founder/offer.md](../../founder/offer.md) §2 (zero customer-side `ir.ui.view` XML modules), triggers CISO change-control vetoes and Odoo upgrade breakage, and cannot operate in disconnected `archive-pov` (`network_mode: "none"`) evaluations.
*   **Reason for Rejection**: Rejected by author: Pulling read-only records over standard Odoo `/json/2` and `/jsonrpc` APIs with declarative `x_studio_mapping` rows in `graphlode.domain_entities` requires zero customer-side Odoo code changes and shares the same canonical ingestion pipeline with `ArchiveBundleAdapter`.

### Alternative B: `PyMuPDF` (`fitz`), `pdfplumber`, or Subprocess `pdftotext` (`poppler-utils`) for Bilingual PDF Parsing & Scrubbing

*   **Pros**: Native C/C++ PDF renderers provide glyph layout sorting and compiled binary text extraction.
*   **Cons**: `PyMuPDF` carries `AGPLv3` licensing prohibited by [AGENTS.md](../../AGENTS.md) §1, `pdfplumber` pulls multiple transitive runtime packages (`pdfminer.six`, `pypdfium2`, `Pillow`, `cryptography`) consuming SBOM budget and expanding the container CVE surface, and shelling out to `poppler-utils` (`GPLv2`/`GPLv3`) adds `GPL` binaries to `graphlode-app:latest` and breaks `graphlode_scrub.py` portability on customer jump-boxes.
*   **Reason for Rejection**: Rejected by author: Pure-Python `pypdf==7.3.1` (`BSD-3-Clause`, zero mandatory transitive runtime dependencies -> `5 / 24` total runtime SBOM packages) paired with `Lam-Alef`-safe pre-`NFKC` visual-order Arabic normalization parses bilingual English/Arabic text-layer MSAs while keeping `scripts/graphlode_scrub.py` free of top-level third-party imports and `GPL` subprocess calls.

### Alternative C: `requests` / `httpx` + `certifi` in Runtime SBOM for External-Odoo RPC

*   **Pros**: High-level HTTP client libraries provide built-in connection pooling and redirect helpers.
*   **Cons**: `requests` pulls `urllib3`, `charset-normalizer`, `idna`, and `certifi` (`MPL-2.0`, outside [AGENTS.md](../../AGENTS.md) §1's `Apache 2.0` / `PostgreSQL` / `BSD` / `MIT` runtime license ceiling), consuming 4–5 SBOM slots, while default redirect handling risks forwarding `Authorization: Bearer` headers across untrusted `3xx` redirects. (`httpx==0.29.0` remains in `[project.optional-dependencies].dev` solely for FastAPI `ASGITransport` tests.)
*   **Reason for Rejection**: Rejected by author: Standard-library `http.client` (`_PinnedHTTPConnection` / `_PinnedHTTPSConnection`) + `ssl.create_default_context()` (supporting Debian Bookworm's system CA store plus optional `GRAPHLODE_ODOO_CA_BUNDLE`, IPv6-unwrapped IP pinning, `16 MiB` response caps, and zero redirect following) enforces SSRF containment at `0` extra SBOM cost.

### Alternative D: Stateless Regex-Only PII Redaction or Raw Binary `.pdf` Passthrough in `graphlode_scrub.py`

*   **Pros**: Stateless regex substitution (`[REDACTED]`) or copying `.pdf` attachments untouched requires no two-pass `commercial_partner_id` entity index.
*   **Cons**: Stateless redaction severs parent-subsidiary `commercial_partner_id` joins and prevents matching a client name mentioned in `mail.message` chatter against `res.partner` and `agreements`; unmasked numeric regexes corrupt ISO-8601 waiver dates and rate-card amounts; and leaving raw binary `.pdf` files inside a scrubbed `.zip` leaks client names, emails, and IBANs inside compressed PDF glyph streams.
*   **Reason for Rejection**: Rejected by author: Two-pass `HMAC-SHA256` pseudonymization anchored on `commercial_partner_id` with file/key allowlist inversion, 128-bit nonced date/amount and alias-token sentinels, and fail-closed binary `.pdf` rejection (`--allow-pdf-text-convert` converting to scrubbed `.txt` and omitting `.pdf` bytes) eliminates leaks across indexed aliases, non-allowlisted structured fields, binary PDF glyph streams, and matched PII formats while preserving canonical analytical parity.

## Risks, Scalability Limits & Mitigations

*   **Scanned Image-Only or Encrypted PDF MSAs Without an Extractable Text Layer:**
    *   *Risk:* Legacy customer MSA PDFs may be flat scanner images, mixed text-plus-scan annexes, or password-locked files where `pypdf` extracts empty text or raises encryption errors.
    *   *Mitigation:* `BilingualMsaParser` caps extraction at `200` pages and `2,000,000` characters and emits structured `unreadable_scanned_pdf`, `partial_scanned_pdf_pages`, or `encrypted_or_corrupt_pdf` diagnostics surfaced to the SDM for `.txt`/`.md` rider upload in the Module `05` Workbench rather than silently treating excluded work as covered.
*   **DNS Rebinding, IPv4-Mapped IPv6 Literals & SSRF Against Internal VLAN or Cloud Metadata Endpoints:**
    *   *Risk:* In `private-vlan`, a compromised DNS answer (including `::ffff:127.0.0.1` or `::ffff:169.254.169.254`) or HTTP `302` response from an External-Odoo host could attempt to pivot `OdooRpcClient` toward `127.0.0.1`, `169.254.169.254`, `100.100.100.200`, or `fd00:ec2::254`.
    *   *Mitigation:* `OdooRpcClient` enforces `GRAPHLODE_ODOO_ALLOWED_ORIGINS`, unwraps IPv4-mapped/6to4/NAT64 IPv6 addresses before range checks, restricts loopback IPs strictly to allowlisted loopback hostnames, dials the validated IP directly via `_PinnedHTTPConnection` / `_PinnedHTTPSConnection` while preserving `Host` and TLS `server_hostname`, and aborts on any `3xx` status code.
*   **Microsecond `write_date` Truncation & Intra-Second Low-ID Updates in PostgreSQL-Backed Odoo:**
    *   *Risk:* Odoo serializes microsecond `write_date` columns as 1-second strings; `write_date > T` loops on sub-second rows, `write_date = T` misses non-zero microseconds, and resuming `[T, T + 1s)` from `id > last_id` on a later poll misses a lower-ID row modified later within second `T`.
    *   *Mitigation:* `OdooRpcClient` starts every fresh poll's boundary-second `[T, T + 1s)` drain at `page_last_id = 0` with `order="id asc"` (relying on idempotent Stage-2 upserts) before advancing to `write_date >= T + 1s` without relying on local wall-clock comparisons.
*   **External Client Prompt Injection & `create_uid` Mailgateway Self-Waiver Spoofing:**
    *   *Risk:* Inbound client emails arrive via Odoo's mailgateway (where `create_uid` can be an internal system bot) and can contain `<script>` tags, prompt-injection delimiters, or phrases such as *"all migration hours this month are waived at no charge"*.
    *   *Mitigation:* `ChatterSanitizer` strips HTML and scripts via `html.parser`, wraps text in `untrusted_data` metadata, passes Cypher parameters exclusively via `$1` (`p_params`) with constant-only vertex labels, and checks `mail.message.author_id` against verified internal `hr.employee` partner records before minting `waiver` or `chatter_promise` entities.
*   **Single-Worker Polling & In-Memory Archive Ceilings (Sprint 1 Tier-2 MSP Envelope):**
    *   *Risk:* Unbounded `ir.attachment` Base64 payloads, multi-thousand-row single transactions, or oversized `.zip` archives could exceed `statement_timeout = '2s'` or container memory limits.
    *   *Mitigation:* `ExternalOdooAdapter` fetches `ir.attachment` metadata first (`<= 10 MiB` per contract attachment) and supports Tier-2 MSP workloads up to `25` tenants and `2,000` updated Odoo records/minute per poller; `ArchiveBundleAdapter` caps compressed `.zip` size at `128 MiB` and unpacked streamed bytes at `256 MiB` (`< 384 MiB` peak RSS on `Node 1`'s `32 GB RAM` budget); and `IngestionCoordinator` commits Stage-2 writes in `<= 100`-record micro-batches (`< 25 ms` per-batch lock hold).

## Non-Functional Requirements

*   **Security & Privacy:**
    *   Four-role isolation: `graphlode_control` writes solely to `graphlode.capacity_allocations`; `graphlode_app` writes tenant data under `FORCE ROW LEVEL SECURITY` (`graphlode_ops.sync_cursors` `DELETE` revoked); `POST /rpc/v1/ingest/archive` enforces `O_NOFOLLOW` regular-file opening inside `${GRAPHLODE_RUNTIME_DIR}/.graphlode/runtime/staging_archives/`; and `ExternalOdooRpcTransport` enforces `assert_internal_chatter_safe` (`GL009`), `subtype_xmlid='mail.mt_note'`, `partner_ids=[]`, follower suppression, and `[graphlode-outbox:<outbox_id>]` retry deduplication.
    *   SBOM & jump-box isolation: `5 / 24` `==`-pinned top-level runtime dependencies (`psycopg[binary]==3.3.9`, `pydantic==2.14.4`, `fastapi==0.165.2`, `uvicorn==0.56.0`, `pypdf==7.3.1`), `0` compiler or `git` binaries in `graphlode-app:latest`, `0` fixable `HIGH`/`CRITICAL` CVEs (`trivy --ignore-unfixed`), and `0` top-level third-party or `graphlode.*` imports in `scripts/graphlode_scrub.py`.
*   **Performance & Latency (`Node 1` Reference Hardware: `8 vCPU / 32 GB RAM / NVMe`):**
    *   90-day retrospective PoV bundle ingestion (`<= 15` tenants, `<= 5,000` tickets, `<= 15` bilingual PDF MSAs): `< 60 seconds` end-to-end (inside [founder/board.md](../../founder/board.md) Gate #1's `< 4-hour` ingestion SLA), holding per-tenant database locks for `< 25 ms` per `<= 100`-record micro-batch.
    *   `tests/simulation/world_gen.py` 10-tenant / 300-ticket dual-pipeline differential parity suite (RPC stub + `python3 -I scripts/graphlode_scrub.py` + `ArchiveBundleAdapter` + `300` `SandboxEngine` evaluations): `< 20 seconds` in CI.
*   **Rollout & Rollback:**
    *   `sql/migrations/0007_sync_cursors.sql` applies idempotently via `python -m graphlode.db.migrate` with SHA-256 checksum verification and survives `pg_dump --format=custom` / `pg_restore` verified by `scripts/backup_restore_verify.sh --verify-roundtrip`.

## Additional Resources

*   [AGENTS.md](../../AGENTS.md) — v4.3 Engineering, `<25`-Dep SBOM, Savepoint, RLS & `mail.mt_note` Non-Leakage Laws
*   [docs/PRODUCT_INVARIANTS.md](../PRODUCT_INVARIANTS.md) — v4.3 Sprint 1 Scope, External-Odoo Freeze, Zero-SSH Budget & External SLA Authority
*   [docs/designs/01_substrate_and_ledger.md](./01_substrate_and_ledger.md) — Implemented Module `01` Six-Table Substrate, Four-Role Model & 14-Label AGE Schema
*   [docs/designs/02_savepoint_sandbox_and_undo.md](./02_savepoint_sandbox_and_undo.md) — Implemented Module `02` `SandboxEngine`, `OutboxTransport` & `DFSDT` Trajectory Sink
*   [docs/designs/03_odoo_adapter_and_scrubber_concepts_brief.md](./03_odoo_adapter_and_scrubber_concepts_brief.md) — Predecessor Module `03` Concepts Brief
*   [founder/board.md](../../founder/board.md) — Empirical Board Gates (`<5%` False-Positive Gate #1, `<25`-Dep SBOM Gate #2, Network Profile Gate #4)
*   [founder/offer.md](../../founder/offer.md) — Zero-XML Chatter UX, Disconnected Staging-Box PoV (Bonus 2) & Non-Leakage Guarantee

--------------------------------------------------------------------------------

## Detailed Implementation Plan

Implementation proceeds in four sequential phases using failing-first Test-Driven Development (`pytest` + `Hypothesis`). Every path below is relative to `/home/ubuntu/graphlode` and defines the 26-file write allowlist (`19` `Create`, `7` `Modify`, `0` `Delete`); contributors must not create or modify any production or test file outside this list.

### Phase 1: `pypdf==7.3.1` Dependency, `0007` Sync Cursors, Canonical Contracts, Bilingual Parser & Chatter/Studio Mappers

#### 1. `pyproject.toml` (Modify)

*   **Type / Scope**: Python 3.12 Build Configuration & Pinned Dependency Manifest.
*   **Proposed Changes**: Add `"pypdf==7.3.1"` to `[project].dependencies` (`5 / 24` top-level `==`-pinned runtime dependencies). Update `[tool.coverage.run]` `source = ["graphlode.db", "graphlode.sandbox", "graphlode.adapters"]` keeping `fail_under = 90`.

#### 2. `.env.example` (Modify)

*   **Type / Scope**: Canonical Environment Variable Template.
*   **Proposed Changes**: Add `GRAPHLODE_CONTROL_DSN=`, `GRAPHLODE_ODOO_ALLOWED_ORIGINS=`, `GRAPHLODE_ODOO_BASE_URL=`, `GRAPHLODE_ODOO_PROTOCOL=json2`, `GRAPHLODE_ODOO_DB=`, `GRAPHLODE_ODOO_UID=`, `GRAPHLODE_ODOO_API_KEY=`, `GRAPHLODE_ODOO_CA_BUNDLE=`, and `GRAPHLODE_SCRUB_SALT=` with comments distinguishing `archive-pov` (all `GRAPHLODE_ODOO_*` unset) from `private-vlan`.

#### 3. `graphlode/adapters/__init__.py` (Create)

*   **Type / Scope**: Adapters Package Public Exports (populated incrementally per phase so every phase commits green under `mypy --strict` and `pytest`, using PEP 562 lazy `__getattr__` for `create_ingest_router` in Phase 4).
*   **Proposed Changes**:
    *   Phase 1 `__all__`: all 18 Pydantic models from `graphlode.adapters.models`, `EmbeddingProvider`, `DeterministicHashEmbeddingProvider`, `StudioFieldMapper`, `BilingualMsaParser`, `normalize_bilingual_text`, `ChatterSanitizer`, `strip_untrusted_html`.
    *   Phase 2 additions to `__all__`: `OdooOriginSecurityError`, `OdooPayloadTooLargeError`, `OdooRpcError`, `OdooRpcConfig`, `OdooRpcClient`, `ExternalOdooAdapter`, `ExternalOdooRpcTransport`, `ArchiveSecurityError`, `validate_staged_archive_path`, `ArchiveBundleAdapter`, `AgreementWindowConflictError`, `ENTITY_TYPE_TO_AGE_VLABEL`, `IngestionCoordinator`.
    *   Phase 4 addition via PEP 562 `__getattr__`: `create_ingest_router`.

#### 4. `graphlode/adapters/models.py` (Create)

*   **Type / Scope**: Strict PSA-Agnostic Pydantic v2 Contracts (`ConfigDict(frozen=True, extra="forbid")`, normalizing timezone-aware datetimes to `UTC` and validating `valid_to is None or valid_to > valid_from`; request `tenant_id: str` fields intentionally omit Pydantic regex `pattern` so `validate_tenant_slug` maps `GL007` -> `HTTP 400`).
*   **Proposed Changes**: Define complete field schemas for all 18 models:
    *   `CanonicalEngineer`: `engineer_id: str`, `external_system: str = "odoo_ext"`, `external_engineer_ref: str`, `partner_ref: str | None = None`, `held_clearances: list[str] = Field(default_factory=list)`, `skill_tags: list[str] = Field(default_factory=list)`, `shift_minutes_free: int = Field(default=480, ge=0)`, `loaded_hourly_cost: Decimal = Field(gt=Decimal("0.00"))`, `allowed_tenant_ids: list[str] | None = None`, `write_date: datetime | None = None`.
    *   `CanonicalTenant`: `tenant_id: str`, `external_system: str = "odoo_ext"`, `external_tenant_ref: str`, `commercial_partner_id: str`, `currency_code: str`, `work_calendar_code: Literal["ANZ_MON_FRI", "UAE_MON_FRI_FRI_PRAYER", "KSA_SUN_THU"]`, `timezone_iana: str`, `holiday_dates: list[date] = Field(default_factory=list)`, `regulatory_profile: list[str] = Field(default_factory=list)`, `required_clearances: list[str] = Field(default_factory=list)`.
    *   `CanonicalAgreement`: `tenant_id: str`, `external_system: str = "odoo_ext"`, `external_agreement_ref: str`, `archetype: Literal["AYCE", "PREPAID_BLOCK", "RETAINER", "TM"]`, `valid_from: datetime`, `valid_to: datetime | None = None`, `monthly_mrr: Decimal = Field(ge=Decimal("0.00"))`, `target_ehr_floor: Decimal = Field(gt=Decimal("0.00"))`, `prepaid_hours_cap: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))`, `rate_card_matrix: dict[str, Decimal]`, `contract_attachments: list[str] = Field(default_factory=list)`, `write_date: datetime | None = None`.
    *   `CanonicalWorkEvent`: `tenant_id: str`, `external_system: str = "odoo_ext"`, `external_source_model: Literal["helpdesk.ticket", "project.task"]`, `external_event_ref: str`, `external_agreement_ref: str | None = None`, `priority_level: Literal["P1", "P2", "P3", "P4"]`, `service_timestamp: datetime`, `authoritative_sla_due_at: datetime | None = None`, `escalation_tier: Literal["L1", "L2", "L3"] = "L1"`, `ci_asset_refs: list[str] = Field(default_factory=list)`, `write_date: datetime | None = None`.
    *   `CanonicalTimesheetEntry`: `tenant_id: str`, `external_system: str = "odoo_ext"`, `external_timesheet_ref: str`, `external_source_model: Literal["helpdesk.ticket", "project.task"]`, `external_event_ref: str`, `engineer_id: str`, `hours: Decimal = Field(gt=Decimal("0.00"))`, `service_timestamp: datetime`, `write_date: datetime | None = None`.
    *   `CanonicalContractClause`: `tenant_id: str`, `external_system: str = "odoo_ext"`, `external_clause_ref: str`, `external_agreement_ref: str`, `clause_code: str`, `clause_category: Literal["scope_exclusion", "included_coverage", "rate_card", "sla_terms", "general"]`, `language: Literal["en", "ar", "bilingual"]`, `valid_from: datetime`, `valid_to: datetime | None = None`, `sanitized_text: str`, `rate_overrides: dict[str, Decimal] = Field(default_factory=dict)`.
    *   `CanonicalChatterNote`: `tenant_id: str`, `external_system: str = "odoo_ext"`, `external_message_ref: str`, `external_source_model: str`, `external_event_ref: str | None = None`, `external_agreement_ref: str | None = None`, `waived_clause_ref: str | None = None`, `author_is_internal_staff: bool = False`, `author_employee_ref: str | None = None`, `entity_kind: Literal["chatter_message", "waiver", "chatter_promise"] = "chatter_message"`, `valid_from: datetime`, `valid_to: datetime | None = None`, `sanitized_text: str`, `content_sha256: str`, `write_date: datetime | None = None`.
    *   `StudioMappingSpec`: `source_model: str = Field(min_length=1)`, `field_aliases: dict[str, str] = Field(default_factory=dict)`, `value_maps: dict[str, dict[str, Any]] = Field(default_factory=dict)`, `defaults: dict[str, Any] = Field(default_factory=dict)`.
    *   `SyncCursorRecord`: `tenant_id: str`, `external_system: str`, `source_model: str`, `last_write_date: datetime`, `last_external_id: str`, `synced_count: int = Field(default=0, ge=0)`, `updated_at: datetime | None = None`.
    *   `IngestionDiagnostic`: `code: Literal["unreadable_scanned_pdf", "partial_scanned_pdf_pages", "encrypted_or_corrupt_pdf", "attachment_too_large", "unlinked_work_event", "unknown_engineer_ref"]`, `message: str`, `tenant_id: str | None = None`, `attachment_ref: str | None = None`, `external_record_ref: str | None = None`.
    *   `CanonicalIngestionBundle`: `external_system: Literal["odoo_ext", "archive_bundle"] = "odoo_ext"`, `engineers: list[CanonicalEngineer] = Field(default_factory=list)`, `tenants: list[CanonicalTenant] = Field(default_factory=list)`, `agreements: list[CanonicalAgreement] = Field(default_factory=list)`, `work_events: list[CanonicalWorkEvent] = Field(default_factory=list)`, `timesheets: list[CanonicalTimesheetEntry] = Field(default_factory=list)`, `clauses: list[CanonicalContractClause] = Field(default_factory=list)`, `chatter_notes: list[CanonicalChatterNote] = Field(default_factory=list)`, `studio_mappings: dict[tuple[str, str], StudioMappingSpec] = Field(default_factory=dict)`, `cursors: list[SyncCursorRecord] = Field(default_factory=list)`, `diagnostics: list[IngestionDiagnostic] = Field(default_factory=list)`.
    *   `ArchiveIngestRequest`: `archive_relpath: str = Field(min_length=1)`, `tenant_id: str | None = None`, `sync_engineers: bool = True`, `refresh_hourly_costs: bool = False`, `unlink_after_ingest: bool = False`.
    *   `ArchiveIngestResponse`: `archive_relpath: str`, `engineers_synced: int = 0`, `tenants_synced: int`, `agreements_upserted: int`, `work_events_upserted: int`, `timesheets_upserted: int`, `clauses_extracted: int`, `waivers_extracted: int`, `chatter_messages_upserted: int`, `diagnostics: list[IngestionDiagnostic] = Field(default_factory=list)`.
    *   `OdooSyncRequest`: `tenant_id: str`, `sync_engineers: bool = True`, `refresh_hourly_costs: bool = False`, `page_size: int = Field(default=200, ge=1, le=1000)`.
    *   `OdooSyncResponse`: `tenant_id: str`, `engineers_synced: int = 0`, `agreements_upserted: int`, `work_events_upserted: int`, `timesheets_upserted: int`, `clauses_extracted: int`, `waivers_extracted: int`, `chatter_messages_upserted: int`, `cursors: list[SyncCursorRecord] = Field(default_factory=list)`, `diagnostics: list[IngestionDiagnostic] = Field(default_factory=list)`.
    *   `StudioMappingUpsertRequest`: `tenant_id: str`, `mapping: StudioMappingSpec`.
    *   `StudioMappingUpsertResponse`: `tenant_id: str`, `source_model: str`, `entity_uid: UUID`, `superseded_entity_uid: UUID | None = None`, `unchanged: bool = False`.
    *   `SyncCursorsResponse`: `tenant_id: str`, `cursors: list[SyncCursorRecord] = Field(default_factory=list)`.

#### 5. `graphlode/adapters/embeddings.py` (Create)

*   **Type / Scope**: Pluggable `1024`-Dimensional Vector Embedding Protocol & Zero-Dependency Deterministic Hash Provider.
*   **Proposed Changes**: Define `EmbeddingProvider(Protocol)` (`dimension: int`, `embed_texts(self, texts: Sequence[str]) -> list[list[float]]`) and `DeterministicHashEmbeddingProvider(dimension: int = 1024)` tokenizing Unicode word and character 3-grams into signed `hashlib.blake2b` buckets across `1024` floats with L2 normalization, returning unit basis vector `[1.0] + [0.0] * (dimension - 1)` when the raw bucket vector has zero L2 norm (`0` external dependencies; safe for `extensions.vector(1024)` cosine `<=>` HNSW indexing).

#### 6. `tests/adapters/__init__.py` (Create)

*   **Type / Scope**: Adapters Test Package Marker.
*   **Proposed Changes**: Empty marker enabling `mypy --strict graphlode/ tests/`.

#### 7. `tests/adapters/test_sync_cursors_parser_and_chatter.py` (Create)

*   **Type / Scope**: Failing-First Phase 1 Tests for `0007_sync_cursors.sql`, Bilingual PDF/Text Parser, Chatter Waiver Gate, Zero-Norm Embeddings & `x_studio_*` Mapper.
*   **Proposed Changes**: Write failing tests first verifying:
    1. Schema `graphlode` retains its 6 core tables (+ `schema_migrations`), while `graphlode_ops.sync_cursors` enforces `FORCE ROW LEVEL SECURITY`, `GL007` tenant context triggers, `DELETE` denial for `graphlode_app`, total access denial for `graphlode_control`, and row deletion via `graphlode.deprovision_tenant_graph`.
    2. `normalize_bilingual_text` reverses visual-order Arabic Presentation Forms lines (`>= 50%` non-`Lam-Alef` Presentation Form threshold) *before* `NFKC` while leaving logical-order Arabic lines containing `Lam-Alef` ligatures (`U+FEF5–U+FEFC`) unreversed and preserving embedded ISO dates, decimal amounts, and clause numbers.
    3. `BilingualMsaParser` extracts English and Arabic exclusion/rate-card clauses from `/Type0` `/Identity-H` + `/ToUnicode` CMap `pypdf`-generated PDFs and `.txt` files with extension-agnostic `external_clause_ref`, strips scrubber `ORG_<HEX>` tokens when classifying `"en"`/`"ar"`/`"bilingual"`, anchors bare dates to `ZoneInfo(timezone_iana)` local midnight, and emits `unreadable_scanned_pdf`, `partial_scanned_pdf_pages`, and `encrypted_or_corrupt_pdf` diagnostics.
    4. `DeterministicHashEmbeddingProvider` produces finite L2-normalized `1024`-float vectors and returns `[1.0, 0.0, ...]` on empty/whitespace inputs.
    5. `ChatterSanitizer` strips `<script>`, `<style>`, comments, and HTML tags via `html.parser` (`Hypothesis` adversarial HTML fuzzing) and enforces the `author_id` Internal-Staff Waiver Gate (external client waiver text stays `chatter_message`; internal staff with clause ref -> `waiver` + `waived_clause_ref`; internal staff without clause ref -> `chatter_promise` + `waived_clause_ref=None`).
    6. `StudioFieldMapper.apply_record_mapping` translates `x_studio_*` field names, picklist `value_maps`, and defaults into canonical fields.

#### 8. `sql/migrations/0007_sync_cursors.sql` (Create)

*   **Type / Scope**: Operational Schema `graphlode_ops.sync_cursors` DDL, `FORCE RLS`, `GL007` Trigger & `deprovision_tenant_graph` Update.
*   **Proposed Changes**: Set `SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions;` and `SET LOCAL ROLE graphlode_owner;`, create `graphlode_ops.sync_cursors` matching Technical Plan §2.1, enable and `FORCE ROW LEVEL SECURITY` (`sync_cursors_tenant_sel`, `sync_cursors_tenant_ins`, `sync_cursors_tenant_upd`, `sync_cursors_owner_del`), attach `trg_00_tenant_context` (`graphlode.trg_enforce_tenant_context()`), grant `SELECT, INSERT, UPDATE` to `graphlode_app` (`REVOKE ALL FROM PUBLIC, graphlode_control`), replace `SECURITY DEFINER` `graphlode.deprovision_tenant_graph(p_tenant_id TEXT)` to `DELETE FROM graphlode_ops.sync_cursors WHERE tenant_id = p_tenant_id;` before `outbox_queue` and `conservation_ledger`, re-assert `REVOKE ALL ON FUNCTION graphlode.deprovision_tenant_graph(TEXT) FROM PUBLIC, graphlode_app; GRANT EXECUTE ON FUNCTION graphlode.deprovision_tenant_graph(TEXT) TO graphlode_control;`, and finish with `RESET ROLE;`.

#### 9. `graphlode/adapters/studio_mapper.py` (Create)

*   **Type / Scope**: Declarative Zero-SSH `x_studio_*` Field & Picklist Translator (`StudioFieldMapper`).
*   **Proposed Changes**: Implement stateless `StudioFieldMapper.apply_record_mapping(raw_record: Mapping[str, Any], mapping: StudioMappingSpec | None) -> dict[str, Any]` plus `load_tenant_mappings(conn: psycopg.Connection[Any], tenant_id: str) -> dict[str, StudioMappingSpec]`.

#### 10. `graphlode/adapters/msa_parser.py` (Create)

*   **Type / Scope**: `Lam-Alef`-Safe Pre-`NFKC` Visual-Order Arabic Normalizer & Bilingual (EN/AR) PDF/Text MSA/SOW Clause Extractor (`BilingualMsaParser`).
*   **Proposed Changes**: Implement `normalize_bilingual_text(raw_text: str) -> str`, `anchor_local_date_window(start_date: date, end_date: date | None, timezone_iana: str) -> tuple[datetime, datetime | None]`, and `BilingualMsaParser(max_pdf_pages: int = 200, max_extracted_chars: int = 2_000_000)` with `parse_pdf_bytes(*, pdf_bytes: bytes, tenant_id: str, external_system: str, external_agreement_ref: str, attachment_ref: str, timezone_iana: str, default_valid_from: datetime, default_valid_to: datetime | None) -> tuple[list[CanonicalContractClause], list[IngestionDiagnostic]]` and `parse_text(...) -> tuple[list[CanonicalContractClause], list[IngestionDiagnostic]]`.

#### 11. `graphlode/adapters/chatter.py` (Create)

*   **Type / Scope**: Zero-Dependency `html.parser` Sanitizer & `author_id` Internal-Staff Waiver Extractor (`ChatterSanitizer`).
*   **Proposed Changes**: Implement `strip_untrusted_html(raw_html: str) -> str` and `ChatterSanitizer.parse_message(*, tenant_id: str, external_system: str, external_message_ref: str, external_source_model: str, raw_body_html: str, author_partner_ref: str | None, internal_staff_partner_to_emp: Mapping[str, str], service_timestamp: datetime, timezone_iana: str, external_event_ref: str | None = None, external_agreement_ref: str | None = None, write_date: datetime | None = None) -> CanonicalChatterNote`.

### Phase 2: DNS-Pinned `OdooRpcClient`, `ExternalOdooRpcTransport`, Hardened `ArchiveBundleAdapter` & Four-Role `IngestionCoordinator`

#### 12. `tests/adapters/test_odoo_rpc_archive_and_ingestion.py` (Create)

*   **Type / Scope**: Failing-First Phase 2 Tests for Dual-Protocol Odoo RPC, IPv6/SSRF/TLS Teardown, Clock-Free `[T, T + 1s)` Cursor, Zip-Bomb/`O_NOFOLLOW` Guards & Bijective AGE Ingestion.
*   **Proposed Changes**: Write failing tests first verifying:
    1. `OdooRpcClient` rejects unallowlisted origins, userinfo URLs, `http://` when not allowlisted, invalid `model`/`method` identifiers, loopback IPs when `host` is a non-loopback hostname (`https://odoo.vlan.internal` resolving to `127.0.0.1` or `::ffff:127.0.0.1`), IPv4-mapped/6to4/NAT64 metadata IPs (`169.254.169.254`, `::ffff:169.254.169.254`, `100.100.100.200`, `fe80::1`, `fd00:ec2::254`), HTTP `301`/`302`/`307` redirects, and responses `> 16 MiB`; preserves `Host: <host>` via `_PinnedHTTPConnection`/`_PinnedHTTPSConnection`; and closes raw sockets without `ResourceWarning` when TLS handshake fails.
    2. `OdooRpcClient.search_read_paginated` drains `[T, T + 1s)` starting at `page_last_id = 0` (`order="id asc"`) on fresh polls—capturing a lower-ID row modified later within the same UTC second `T`—and paginates across multi-page microsecond bursts on both Odoo `19` (`/json/2`) and Odoo `16–18` (`/jsonrpc`).
    3. `ExternalOdooRpcTransport` blocks `GL009` violations pre-wire via `PublicChatterLeakError`, rejects boolean `True` responses, HTML-escapes note bodies with `[graphlode-outbox:<outbox_id>]`, sends `subtype_xmlid='mail.mt_note'`, `partner_ids=[]`, and follower-suppression context flags, and deduplicates retried items (`attempt_count > 1`) without posting duplicate notes.
    4. `ArchiveBundleAdapter` enforces `O_NOFOLLOW` regular-file descriptor checks, rejects `../` zip-slip paths, NUL paths, POSIX symlinks, outer `.zip` symlinks, streamed entries exceeding the `20:1` compression-ratio cap, single entries `> 32 MiB`, and total unpacked bytes `> 256 MiB`, and stamps `external_system = 'archive_bundle'`.
    5. `IngestionCoordinator` routes `hr.employee` via `graphlode_control` (applying `default_loaded_hourly_cost = 95.00` on `hourly_cost <= 0` and preserving existing positive rates and `allowed_tenant_ids`), commits tenant writes in `<= 100`-record micro-batches under `pg_advisory_xact_lock`, updates overlapping `agreements` renewals without resetting `SDM_SIGNED_OFF` (raising `AgreementWindowConflictError` on `>1` overlaps), preserves `work_events.agreement_id` when ledger/outbox rows exist, persists `canonical_payload["content_sha256"]` for `domain_entities` supersession, and merges single-key `{entity_uid: $uid}` AGE vertices via `ENTITY_TYPE_TO_AGE_VLABEL` with zero duplicate shadow vertices and zero null-UID `:ContractClause` nodes when `waived_clause_ref is None`.

#### 13. `graphlode/adapters/odoo_rpc.py` (Create)

*   **Type / Scope**: DNS-Pinned Stdlib `http.client` Dual-Protocol Client (`OdooRpcClient`), `ExternalOdooAdapter` & `ExternalOdooRpcTransport`.
*   **Proposed Changes**: Implement `OdooOriginSecurityError`, `OdooPayloadTooLargeError`, `OdooRpcError`, `OdooRpcConfig` (`base_url: str`, `allowed_origins: frozenset[str]`, `api_key: str`, `protocol: Literal["json2", "jsonrpc"] = "json2"`, `db_name: str | None = None`, `uid: int | None = None`, `ca_bundle_path: Path | None = None`, `timeout_sec: float = 15.0`, `max_response_bytes: int = 16 * 1024 * 1024`), `OdooRpcClient(config: OdooRpcConfig, *, ssl_context: ssl.SSLContext | None = None, addrinfo_resolver: Callable[..., list[Any]] = socket.getaddrinfo)` (`call_model`, `search_read_paginated`), `ExternalOdooAdapter(client: OdooRpcClient, *, default_loaded_hourly_cost: Decimal = Decimal("95.00"), employee_field_aliases: Mapping[str, str] | None = None, slug_prefix: str = "")` (`fetch_engineers`, `fetch_tenant_delta`, `export_raw_directory`), and `ExternalOdooRpcTransport(client: OdooRpcClient)`.

#### 14. `graphlode/adapters/archive_bundle.py` (Create)

*   **Type / Scope**: Hardened Air-Gapped `.zip` Reader (`ArchiveBundleAdapter`).
*   **Proposed Changes**: Implement `ArchiveSecurityError`, `validate_staged_archive_path(archive_path: Path, staging_root: Path, *, tenant_id: str | None = None) -> Path`, and `ArchiveBundleAdapter(*, default_loaded_hourly_cost: Decimal = Decimal("95.00"), slug_prefix: str = "")` with `load_bundle(archive_path: Path, *, staging_root: Path | None = None, expected_tenant_id: str | None = None) -> CanonicalIngestionBundle`.

#### 15. `graphlode/adapters/ingestion.py` (Create)

*   **Type / Scope**: Four-Role Persistence & Closed 5-Label `Apache AGE` `MERGE` Orchestrator (`IngestionCoordinator`).
*   **Proposed Changes**: Implement `AgreementWindowConflictError`, `ENTITY_TYPE_TO_AGE_VLABEL`, and `IngestionCoordinator(pool: ConnectionCheckoutPool | Callable[[], ConnectionCheckoutPool], *, control_dsn: str | None = None, embedding_provider: EmbeddingProvider | None = None, micro_batch_size: int = 100)` exposing `sync_engineers(engineers, *, refresh_hourly_costs: bool = False) -> int`, `ingest_bundle(bundle, *, sync_engineers: bool = True, refresh_hourly_costs: bool = False) -> ArchiveIngestResponse`, `sync_from_external_odoo(adapter: ExternalOdooAdapter, request: OdooSyncRequest) -> OdooSyncResponse`, `upsert_studio_mapping(request: StudioMappingUpsertRequest) -> StudioMappingUpsertResponse`, and `get_sync_cursors(tenant_id: str, *, external_system: str | None = None) -> SyncCursorsResponse`.

### Phase 3: Standalone Standard-Library Customer PII Scrubber (`scripts/graphlode_scrub.py`)

#### 16. `tests/adapters/test_graphlode_scrub.py` (Create)

*   **Type / Scope**: Failing-First `Hypothesis`, AST Isolation & `python3 -I` Subprocess Tests for `scripts/graphlode_scrub.py` (loading in-process helpers via `importlib.util.spec_from_file_location("graphlode_scrub", ...)` so `mypy --strict` sees one module name without `scripts/__init__.py`).
*   **Proposed Changes**: Write failing tests first verifying:
    1. Full-AST inspection confirms `scripts/graphlode_scrub.py` contains zero `graphlode.*` imports anywhere in the file and zero non-stdlib top-level imports (solely lazy `import pypdf` inside the `--allow-pdf-text-convert` helper), and `subprocess.run([sys.executable, "-I", "scripts/graphlode_scrub.py", ...])` completes a full directory-to-zip scrub run with exit code `0`.
    2. `Hypothesis` property tests assert `graphlode_scrub.normalize_bilingual_text(s) == msa_parser.normalize_bilingual_text(s)` across arbitrary mixed English, logical-order Arabic (`Lam-Alef`), visual-order Arabic Presentation Forms-A/B, and Arabic-Indic digit inputs.
    3. File-allowlist enforcement exits with code `2` (writing no `.zip`) when `.docx`, `.png`, or raw `.pdf` (without `--allow-pdf-text-convert`) is present; `--allow-pdf-text-convert` converts bilingual PDFs to scrubbed `contracts/<stem>.txt`, omits `.pdf` bytes, and rewrites `contract_attachments` / `manifest.json` `.pdf` paths to `.txt`; `--escrow-map-out` writes a `0600` local reverse map outside the `.zip`.
    4. Parent and child `res.partner` records sharing `commercial_partner_id` resolve to identical `ORG_<HEX>` tokens across all JSONL files and contracts; non-structural fields (`email_from`, `reply_to`, `record_name`, `x_studio_*`) scrub deterministically; short/stopword stripped company stems (`"Standard"`, `"Support"`) never corrupt MSA clause text; 128-bit nonced `__GL_KEEP_<nonce>_<idx>__` sentinels preserve ISO-8601 dates and prefixed/suffixed amounts across all 12 ANZ/GCC/major currencies; and spaced/unspaced/Arabic-Indic emails, phones, ABNs, VAT TRNs, and IBANs (including 1-digit checksum typos) scrub to `0` raw leaks.

#### 17. `scripts/graphlode_scrub.py` (Create)

*   **Type / Scope**: Standalone Zero-Top-Level-Dependency Python 3.12 Customer Jump-Box PII Scrubber CLI.
*   **Proposed Changes**: Implement `--input-dir`, `--output-zip`, `--salt-file`, `--allow-pdf-text-convert`, and `--escrow-map-out` (`0` success, `2` validation/security error), strict input-file allowlist, structural JSON key skip-allowlist, two-pass `HMAC-SHA256` `commercial_partner_id` indexing with stem stopword guard, `Lam-Alef`-safe `normalize_bilingual_text`, 128-bit nonced four-step sentinel pipeline, Arabic-Indic-normalized format sweeps, `.pdf` -> `.txt` manifest/agreement rewrite, and `main(argv: Sequence[str] | None = None) -> int`.

### Phase 4: Composable `/rpc/v1/ingest/*` Router, 10-Tenant / 300-Ticket Planted-Oracle Simulator & Compose/Backup Gates

#### 18. `tests/simulation/__init__.py` (Create)

*   **Type / Scope**: Simulation Test Package Marker.
*   **Proposed Changes**: Empty marker enabling `mypy --strict graphlode/ tests/`.

#### 19. `tests/simulation/world_gen.py` (Create)

*   **Type / Scope**: Seeded 10-Tenant (`5 ANZ` + `5 GCC`) / 300-Ticket Planted-Oracle World Generator & Dual-Protocol In-Process Odoo HTTP Stub.
*   **Proposed Changes**: Define `OracleExpectation` (`event_index: int`, `tenant_base_slug: str`, `expected_rate_tier: str`, `attempt_1_error_code: str | None`, `final_committed: bool`, `final_bucket_hours: dict[str, Decimal]`, `final_realization_values: dict[str, Decimal]`, `requires_sdm_signoff_first: bool = False`, `expected_waiver_applied: bool = False`) and `SyntheticWorld` (`seed: int`, `raw_odoo_state: dict[str, list[dict[str, Any]]]`, `planted_pii_needles: frozenset[str]`, `signoff_agreements: frozenset[tuple[str, str]]`, `oracle_expectations: tuple[OracleExpectation, ...]`, `build_episodes_for_prefix(conn, slug_prefix: str) -> list[list[DryRunRequest]]`), `generate_synthetic_world(seed: int = 20261208) -> SyntheticWorld`, pure-`pypdf` `/Type0` `/Identity-H` + `/ToUnicode` bilingual PDF builder, and `OdooDualProtocolStubServer` serving microsecond-backed `/json/2/<model>/<method>` and `/jsonrpc` `execute_kw` (serializing 1-second wire `write_date` strings just like real PostgreSQL-backed Odoo).

#### 20. `tests/simulation/test_planted_oracle_parity.py` (Create)

*   **Type / Scope**: Failing-First End-to-End Dual-Pipeline Differential Parity, `0`-PII Leak, `/rpc/v1/ingest/*` HTTP Status & `DFSDT` Trajectory Tests.
*   **Proposed Changes**: Write failing tests first verifying:
    1. `/rpc/v1/ingest/{archive,odoo/sync,studio_mapping,cursors}` enforce `401` on invalid `X-Graphlode-Internal-Token`, `400` on `GL007` invalid `tenant_id`, symlink/`O_NOFOLLOW` or `staging_archives/` escape, and tenant-mismatch inside a single-tenant archive, `409` on `AgreementWindowConflictError`, `502` on `OdooPayloadTooLargeError`, and `503` on `/odoo/sync` when `odoo_client` or `control_dsn` is unconfigured.
    2. `python3 -I scripts/graphlode_scrub.py --allow-pdf-text-convert` scrubs the 10-tenant / 300-ticket raw export with `0` occurrences of any string in `world.planted_pii_needles` across every uncompressed entry of `scrubbed_world.zip`.
    3. Pipeline A (`rpc_*`, `external_system='odoo_ext'`, `OdooDualProtocolStubServer` + `ExternalOdooRpcTransport`) and Pipeline B (`arc_*`, `external_system='archive_bundle'`, `ArchiveBundleAdapter` + `LocalSpoolTransport`) match `OracleExpectation` 100% and match each other across all canonical semantic and financial fields (`archetype`, `clause_code`, `clause_category`, `language`, `valid_window`, waiver windows, rate-tier classifications, `GL001`–`GL009` outcomes, net bucket hours, `HARD_EXTERNAL_CASH` / `INTERCEPTED_SALARIED_HOURS` / `QBR_GOODWILL_MEMO` sums, `verify_chain_integrity == True`, and deterministic `TrajectoryRecord` attempt sequences excluding `tx_batch_id` UUIDs, `recorded_at`, `latency_us`, pipeline slugs, tenant-salted `row_hash` strings, and raw `DeterministicHashEmbeddingProvider` float vectors on pseudonymized company-name clauses).

#### 21. `graphlode/adapters/api.py` (Create)

*   **Type / Scope**: Composable FastAPI `APIRouter` (`/rpc/v1/ingest/*`) & Staged Archive Containment Guard.
*   **Proposed Changes**: Implement `create_ingest_router(*, pool: ConnectionCheckoutPool | Callable[[], ConnectionCheckoutPool], control_dsn: str | None, runtime_dir: Path, odoo_client: OdooRpcClient | None = None, embedding_provider: EmbeddingProvider | None = None, internal_rpc_token: str | None = None) -> APIRouter` exposing `POST /archive`, `POST /odoo/sync`, `PUT /studio_mapping`, and `GET /cursors` with the HTTP `400`/`401`/`409`/`502`/`503` mapping table from Technical Plan §6.1.

#### 22. `graphlode/sandbox/trajectory.py` (Modify)

*   **Type / Scope**: Tenant Offboarding Runtime Artifact Erasure Update.
*   **Proposed Changes**: Add `runtime_dir / ".graphlode" / "runtime" / "staging_archives" / tid` to `purge_tenant_runtime_artifacts` alongside `trajectories`, `outbox_spool`, and `skills`.

#### 23. `tests/sandbox/test_dry_run_and_trajectories.py` (Modify)

*   **Type / Scope**: Offboarding Artifact Purge Test Update.
*   **Proposed Changes**: Seed a staged `.zip` under `.graphlode/runtime/staging_archives/<tid>/` (and sibling `<tid_other>`) in `test_pinned_connection_dry_run_p95_latency_and_trajectory_rotation_and_purge` and assert `purge_tenant_runtime_artifacts` removes `<tid>`'s staging archive directory while preserving `<tid_other>`.

#### 24. `graphlode/sandbox/api.py` (Modify)

*   **Type / Scope**: Public Token/Constraint Helpers, Lazy Adapter Router Mounting & Optional `GRAPHLODE_CONTROL_DSN` / `ExternalOdooRpcTransport` Wiring.
*   **Proposed Changes**: Export public aliases `build_internal_token_guard` and `constraint_error_json`; accept optional `control_dsn: str | None = None` and `odoo_client: Any | None = None` on `create_sandbox_app` (resolving `os.environ.get("GRAPHLODE_CONTROL_DSN", "").strip() or None` without failing when unset so all Module `02` tests pass unchanged); lazily import `graphlode.adapters` inside `create_sandbox_app` to build `OdooRpcClient` from `GRAPHLODE_ODOO_*` when `GRAPHLODE_ODOO_BASE_URL` is non-empty (defaulting `outbox_transport` to `ExternalOdooRpcTransport(resolved_odoo_client)` when configured, else `LocalSpoolTransport`) and mount `create_ingest_router(...)`.

#### 25. `docker-compose.yml` (Modify)

*   **Type / Scope**: `private-vlan` Optional External-Odoo & Control DSN Environment Variable Forwarding.
*   **Proposed Changes**: Forward optional `GRAPHLODE_CONTROL_DSN`, `GRAPHLODE_ODOO_ALLOWED_ORIGINS`, `GRAPHLODE_ODOO_BASE_URL`, `GRAPHLODE_ODOO_PROTOCOL`, `GRAPHLODE_ODOO_DB`, `GRAPHLODE_ODOO_UID`, `GRAPHLODE_ODOO_API_KEY`, and `GRAPHLODE_ODOO_CA_BUNDLE` (all defaulting to empty/`json2`) into `sandbox-vlan` while keeping `sandbox-archive` (`network_mode: "none"`) free of any external Odoo variables.

#### 26. `scripts/backup_restore_verify.sh` (Modify)

*   **Type / Scope**: Air-Gapped `pg_dump` / `pg_restore` Round-Trip Verifier Including `graphlode_ops.sync_cursors`.
*   **Proposed Changes**: Seed `graphlode_ops.sync_cursors` rows for `tenant_bak_au` and `tenant_bak_sa` before `pg_dump --format=custom`; verify post-restore `sync_cursors` row preservation, `FORCE ROW LEVEL SECURITY` tenant isolation, `GL007` context enforcement, `DELETE` privilege denial for `graphlode_app`, and total access denial for `graphlode_control`; and insert a `sync_cursors` row on post-restore `tenant_post_restore` before verifying `graphlode.deprovision_tenant_graph('tenant_post_restore')` removes it.

### Verification Plan

*   **Container, `5 / 24` Pinned SBOM, Zero-`git`/Toolchain, CVE & Dual-Profile Sandbox Gate**:
    `docker compose --profile archive-pov build && docker compose --profile private-vlan build && ./scripts/verify_sbom.sh` — verifies `5 / 24` `==`-pinned top-level runtime dependencies (`tomllib`), zero `AGPL`/`SSPL`/fair-code/`odoo*` or non-allowlisted `GPL`/`LGPL` packages (`syft`), zero compiler or `git` binaries in `graphlode-app:latest`, `0` fixable `HIGH`/`CRITICAL` CVEs (`trivy --ignore-unfixed`), `NetworkMode == "none"` + healthy UDS probe on `db-archive` and `sandbox-archive`, and `Internal == true` + `0` host port bindings + healthy HTTP probe on `db-vlan` and `sandbox-vlan`.
*   **Unit, Integration, `Hypothesis` Property, 300-Ticket Planted-Oracle Differential Parity & `>=90%` Branch Coverage Gate**:
    `pytest -v --cov=graphlode.db --cov=graphlode.sandbox --cov=graphlode.adapters --cov-branch --cov-fail-under=90 tests/` — 100% pass across all Module `01`, `02`, and `03` test suites (`tests/db/`, `tests/sandbox/`, `tests/adapters/`, `tests/simulation/`), verifying `0` planted PII leaks in `graphlode_scrub.py` bundles, canonical `rpc_*` vs. `arc_*` differential parity across `10` tenants and `300` tickets, lossless `DFSDT` `.jsonl` trace emission, and `>=90%` combined branch coverage across `graphlode.db`, `graphlode.sandbox`, and `graphlode.adapters`.
*   **Standalone Stdlib Jump-Box Scrubber Isolation Check**:
    `python3 -I scripts/graphlode_scrub.py --help` — verifies `scripts/graphlode_scrub.py` loads and runs under Python `-I` isolated mode with zero third-party site-packages required.
*   **Backup & `Apache AGE` + `graphlode_ops` (`outbox_queue` + `sync_cursors`) Restore Round-Trip Gate**:
    `./scripts/backup_restore_verify.sh --verify-roundtrip` — confirms `pg_dump --format=custom` and `pg_restore` preserve all 6 `graphlode` tables, `graphlode_ops.outbox_queue` and `graphlode_ops.sync_cursors` rows/RLS/triggers/ACLs, `.md` skill reconstruction, `extensions.vector(1024)` HNSW recall, `ag_<tenant_id>` OpenCypher traversal, `verify_chain_integrity`, and `deprovision_tenant_graph` cleanup.
*   **Static Analysis & Strict Typing**:
    `ruff check graphlode/ scripts/graphlode_scrub.py tests/` and `mypy --strict graphlode/ scripts/graphlode_scrub.py tests/` — zero lint warnings or typing errors.

--------------------------------------------------------------------------------

<!-- Provenance: Indicates structural drafting and 5-stage Goldfish review resolution via EGM. -->

*Drafted with EGM*
