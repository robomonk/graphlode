# ruff: noqa: RUF001
"""Failing-first Phase 1 tests for 0007_sync_cursors, parser, chatter gate, and studio mapper."""

from __future__ import annotations

import io
import json
import math
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import uuid4

import psycopg
import pypdf
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
)

from graphlode.adapters import (
    ArchiveIngestRequest,
    ArchiveIngestResponse,
    BilingualMsaParser,
    CanonicalAgreement,
    CanonicalChatterNote,
    CanonicalContractClause,
    CanonicalEngineer,
    CanonicalIngestionBundle,
    CanonicalTenant,
    CanonicalTimesheetEntry,
    CanonicalWorkEvent,
    ChatterSanitizer,
    DeterministicHashEmbeddingProvider,
    IngestionDiagnostic,
    OdooSyncRequest,
    OdooSyncResponse,
    StudioFieldMapper,
    StudioMappingSpec,
    StudioMappingUpsertRequest,
    StudioMappingUpsertResponse,
    SyncCursorRecord,
    SyncCursorsResponse,
    normalize_bilingual_text,
    strip_untrusted_html,
)
from graphlode.adapters.msa_parser import anchor_local_date_window
from graphlode.adapters.studio_mapper import load_tenant_mappings
from graphlode.db.errors import TenantContextError, map_psycopg_error
from tests.conftest import DbEndpoints, seed_tenant, set_tenant

# Minimal mapping from canonical Arabic letters to contextual Presentation Forms-B glyphs
# so tests can synthesize legacy visual-order LTR Arabic PDF streams deterministically.
_AR_TO_PRES_B: dict[str, str] = {
    "ا": "\ufe8d",
    "أ": "\ufe83",
    "إ": "\ufe87",
    "ب": "\ufe8f",
    "ت": "\ufe95",
    "ث": "\ufe99",
    "ج": "\ufe9d",
    "ح": "\ufea1",
    "خ": "\ufea5",
    "د": "\ufea9",
    "ذ": "\ufeab",
    "ر": "\ufead",
    "ز": "\ufeaf",
    "س": "\ufeb1",
    "ش": "\ufeb5",
    "ص": "\ufeb9",
    "ض": "\ufebd",
    "ط": "\ufec1",
    "ظ": "\ufec5",
    "ع": "\ufec9",
    "غ": "\ufecd",
    "ف": "\ufed1",
    "ق": "\ufed5",
    "ك": "\ufed9",
    "ل": "\ufedd",
    "م": "\ufee1",
    "ن": "\ufee5",
    "ه": "\ufee9",
    "ة": "\ufe93",
    "و": "\ufeed",
    "ي": "\ufef1",
    "ى": "\ufeef",
}


def to_visual_arabic_phrase(logical_arabic: str) -> str:
    """Convert a logical RTL Arabic phrase into a visual-order Presentation Forms-B string."""
    mapped = "".join(_AR_TO_PRES_B.get(ch, ch) for ch in logical_arabic)
    return mapped[::-1]


def build_bilingual_test_pdf(
    pages: list[list[str]],
    *,
    encrypt_password: str | None = None,
) -> bytes:
    """Synthesize a pure-pypdf /Type0 /Identity-H + /ToUnicode CMap PDF with Unicode lines."""
    writer = pypdf.PdfWriter()

    used_codepoints: set[int] = {0x0020}
    for page_lines in pages:
        for line in page_lines:
            for ch in line:
                cp = ord(ch)
                if cp <= 0xFFFF:
                    used_codepoints.add(cp)

    sorted_cps = sorted(used_codepoints)
    bfchar_lines: list[str] = []
    for i in range(0, len(sorted_cps), 100):
        chunk = sorted_cps[i : i + 100]
        bfchar_lines.append(f"{len(chunk)} beginbfchar")
        for cp in chunk:
            bfchar_lines.append(f"<{cp:04X}> <{cp:04X}>")
        bfchar_lines.append("endbfchar")

    cmap_body = (
        "/CIDInit /ProcSet findresource begin\n"
        "12 dict begin\n"
        "begincmap\n"
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
        "/CMapName /Adobe-Identity-UCS def\n"
        "/CMapType 2 def\n"
        "1 begincodespacerange\n"
        "<0000> <FFFF>\n"
        "endcodespacerange\n"
        + "\n".join(bfchar_lines)
        + "\nendcmap\n"
        "CMapName currentdict /CMap defineresource pop\n"
        "end\n"
        "end\n"
    )
    cmap_stream = DecodedStreamObject()
    cmap_stream.set_data(cmap_body.encode("ascii"))
    cmap_ref = writer._add_object(cmap_stream)

    descendant_font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/CIDFontType2"),
            NameObject("/BaseFont"): NameObject("/GraphlodeTestUnicode"),
            NameObject("/CIDSystemInfo"): DictionaryObject(
                {
                    NameObject("/Registry"): pypdf.generic.TextStringObject("Adobe"),
                    NameObject("/Ordering"): pypdf.generic.TextStringObject("Identity"),
                    NameObject("/Supplement"): NumberObject(0),
                }
            ),
            NameObject("/DW"): NumberObject(1000),
        }
    )
    desc_ref = writer._add_object(descendant_font)

    type0_font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type0"),
            NameObject("/BaseFont"): NameObject("/GraphlodeTestUnicode"),
            NameObject("/Encoding"): NameObject("/Identity-H"),
            NameObject("/DescendantFonts"): ArrayObject([desc_ref]),
            NameObject("/ToUnicode"): cmap_ref,
        }
    )
    font_ref = writer._add_object(type0_font)

    for page_lines in pages:
        page = writer.add_blank_page(width=595, height=842)
        page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
            }
        )
        if page_lines:
            ops: list[str] = ["BT", "/F1 11 Tf", "40 790 Td"]
            for idx, line in enumerate(page_lines):
                if idx > 0:
                    ops.append("0 -16 Td")
                hex_str = "".join(f"{ord(ch):04X}" for ch in line if ord(ch) <= 0xFFFF)
                ops.append(f"<{hex_str}> Tj")
            ops.append("ET")
            content_stream = DecodedStreamObject()
            content_stream.set_data("\n".join(ops).encode("ascii"))
            page[NameObject("/Contents")] = writer._add_object(content_stream)

    if encrypt_password:
        writer.encrypt(encrypt_password)

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_0007_sync_cursors_six_table_invariant_rls_gl007_acls_and_deprovision(
    db_endpoints: DbEndpoints,
    migrator_conn: psycopg.Connection[Any],
) -> None:
    # 1. Verify schema `graphlode` retains strictly 6 core tables (+ schema_migrations)
    with migrator_conn.cursor() as mcur:
        mcur.execute(
            """
            SELECT tablename
              FROM pg_catalog.pg_tables
             WHERE schemaname = 'graphlode'
             ORDER BY tablename;
            """
        )
        graphlode_tables = [r[0] for r in mcur.fetchall()]
        assert graphlode_tables == [
            "agreements",
            "capacity_allocations",
            "conservation_ledger",
            "domain_entities",
            "schema_migrations",
            "tenant_sop_predicates",
            "tenants",
            "work_events",
        ]

        mcur.execute(
            """
            SELECT c.relrowsecurity, c.relforcerowsecurity
              FROM pg_catalog.pg_class c
              JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'graphlode_ops'
               AND c.relname = 'sync_cursors';
            """
        )
        assert mcur.fetchone() == (True, True)

    tid_a = "tenant_sc_alpha"
    tid_b = "tenant_sc_bravo"

    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                # Unset GUC -> 0 rows visible; INSERT fails with GL007
                cur.execute("SELECT count(*) FROM graphlode_ops.sync_cursors;")
                assert cur.fetchone() == (0,)

                cur.execute("SAVEPOINT sp_unset_sc;")
                with pytest.raises(psycopg.Error) as exc_unset:
                    cur.execute(
                        """
                        INSERT INTO graphlode_ops.sync_cursors (
                            tenant_id, external_system, source_model,
                            last_write_date, last_external_id, synced_count
                        ) VALUES (
                            'tenant_sc_alpha', 'odoo_ext', 'helpdesk.ticket',
                            '2026-06-15T10:20:30Z', '105', 3
                        );
                        """
                    )
                assert isinstance(map_psycopg_error(exc_unset.value), TenantContextError)
                cur.execute("ROLLBACK TO SAVEPOINT sp_unset_sc; RELEASE SAVEPOINT sp_unset_sc;")

                seed_tenant(cur, tenant_id=tid_a)
                cur.execute(
                    """
                    INSERT INTO graphlode_ops.sync_cursors (
                        tenant_id, external_system, source_model,
                        last_write_date, last_external_id, synced_count
                    ) VALUES (
                        %s, 'odoo_ext', 'helpdesk.ticket',
                        '2026-06-15T10:20:30Z', '105', 3
                    );
                    """,
                    (tid_a,),
                )
                cur.execute(
                    """
                    UPDATE graphlode_ops.sync_cursors
                       SET last_external_id = '109', synced_count = 7
                     WHERE tenant_id = %s AND source_model = 'helpdesk.ticket';
                    """,
                    (tid_a,),
                )

                # DELETE denied for graphlode_app
                cur.execute("SAVEPOINT sp_del_sc;")
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    cur.execute("DELETE FROM graphlode_ops.sync_cursors;")
                cur.execute("ROLLBACK TO SAVEPOINT sp_del_sc; RELEASE SAVEPOINT sp_del_sc;")

                # Tenant B sees 0 rows from Tenant A and can insert its own cursor
                seed_tenant(cur, tenant_id=tid_b, external_system="archive_bundle")
                cur.execute("SELECT count(*) FROM graphlode_ops.sync_cursors;")
                assert cur.fetchone() == (0,)
                cur.execute(
                    """
                    INSERT INTO graphlode_ops.sync_cursors (
                        tenant_id, external_system, source_model,
                        last_write_date, last_external_id, synced_count
                    ) VALUES (
                        %s, 'archive_bundle', 'sale.order',
                        '2026-06-15T11:00:00Z', '88', 2
                    );
                    """,
                    (tid_b,),
                )
            aconn.commit()

        # graphlode_control holds ZERO privileges on graphlode_ops.sync_cursors
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=False) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SAVEPOINT sp_ctrl_sc;")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                ccur.execute("SELECT count(*) FROM graphlode_ops.sync_cursors;")
            ccur.execute("ROLLBACK TO SAVEPOINT sp_ctrl_sc; RELEASE SAVEPOINT sp_ctrl_sc;")

            # deprovision_tenant_graph purges tid_a's sync_cursors while preserving tid_b
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid_a,))
            cconn.commit()

        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as vconn,
            vconn.cursor() as vcur,
        ):
            set_tenant(vcur, tid_b)
            vcur.execute(
                "SELECT source_model, last_external_id, synced_count "
                "FROM graphlode_ops.sync_cursors;"
            )
            assert vcur.fetchall() == [("sale.order", "88", 2)]
    finally:
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            for tid in (tid_a, tid_b):
                ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))


def test_canonical_models_utc_normalization_window_validation_and_slug_passthrough() -> None:
    riyadh_tz = timezone(timedelta(hours=3))
    dt_start = datetime(2026, 6, 1, 0, 0, tzinfo=riyadh_tz)
    dt_end = datetime(2026, 7, 1, 0, 0, tzinfo=riyadh_tz)

    eng = CanonicalEngineer(
        engineer_id="eng_1",
        external_engineer_ref="10",
        loaded_hourly_cost=Decimal("95.00"),
        write_date=dt_start,
    )
    assert eng.write_date == datetime(2026, 5, 31, 21, 0, tzinfo=UTC)

    tenant = CanonicalTenant(
        tenant_id="tenant_sa_001",
        external_tenant_ref="500",
        commercial_partner_id="500",
        currency_code="SAR",
        work_calendar_code="KSA_SUN_THU",
        timezone_iana="Asia/Riyadh",
    )
    agr = CanonicalAgreement(
        tenant_id=tenant.tenant_id,
        external_agreement_ref="SO-100",
        archetype="AYCE",
        valid_from=dt_start,
        valid_to=dt_end,
        monthly_mrr=Decimal("12000.00"),
        target_ehr_floor=Decimal("180.00"),
        rate_card_matrix={"STANDARD": Decimal("250.00")},
        contract_attachments=["contracts/msa.pdf"],
    )
    assert agr.valid_from.tzinfo == UTC
    assert agr.valid_to is not None and agr.valid_to.tzinfo == UTC

    with pytest.raises(ValidationError):
        CanonicalAgreement(
            tenant_id="tenant_sa_001",
            external_agreement_ref="SO-BAD",
            archetype="AYCE",
            valid_from=dt_end,
            valid_to=dt_start,
            monthly_mrr=Decimal("1000.00"),
            target_ehr_floor=Decimal("150.00"),
            rate_card_matrix={"STANDARD": Decimal("200.00")},
        )

    # Naive datetime rejected
    with pytest.raises(ValidationError):
        CanonicalWorkEvent(
            tenant_id="tenant_sa_001",
            external_source_model="helpdesk.ticket",
            external_event_ref="1",
            priority_level="P3",
            service_timestamp=datetime(2026, 6, 1, 10, 0),
        )

    evt = CanonicalWorkEvent(
        tenant_id="tenant_sa_001",
        external_source_model="helpdesk.ticket",
        external_event_ref="1",
        external_agreement_ref="SO-100",
        priority_level="P2",
        service_timestamp=dt_start,
        authoritative_sla_due_at=dt_end,
    )
    ts = CanonicalTimesheetEntry(
        tenant_id="tenant_sa_001",
        external_timesheet_ref="ts-1",
        external_source_model="helpdesk.ticket",
        external_event_ref="1",
        engineer_id="eng_1",
        hours=Decimal("1.50"),
        service_timestamp=dt_start,
    )
    clause = CanonicalContractClause(
        tenant_id="tenant_sa_001",
        external_clause_ref="SO-100:clause:4.2",
        external_agreement_ref="SO-100",
        clause_code="4.2",
        clause_category="scope_exclusion",
        language="ar",
        valid_from=dt_start,
        valid_to=None,
        sanitized_text="البند 4.2 خارج النطاق",
    )
    note = CanonicalChatterNote(
        tenant_id="tenant_sa_001",
        external_message_ref="msg-1",
        external_source_model="helpdesk.ticket",
        valid_from=dt_start,
        valid_to=dt_end,
        sanitized_text="note",
        content_sha256="a" * 64,
    )
    cur_rec = SyncCursorRecord(
        tenant_id="tenant_sa_001",
        external_system="odoo_ext",
        source_model="helpdesk.ticket",
        last_write_date=dt_start,
        last_external_id="42",
        synced_count=5,
    )
    diag = IngestionDiagnostic(
        code="unreadable_scanned_pdf",
        message="No text extracted",
        tenant_id="tenant_sa_001",
        attachment_ref="contracts/scan.pdf",
    )
    spec = StudioMappingSpec(
        source_model="helpdesk.ticket",
        field_aliases={"priority_level": "x_p"},
    )
    bundle = CanonicalIngestionBundle(
        engineers=[eng],
        tenants=[tenant],
        agreements=[agr],
        work_events=[evt],
        timesheets=[ts],
        clauses=[clause],
        chatter_notes=[note],
        studio_mappings={("tenant_sa_001", "helpdesk.ticket"): spec},
        cursors=[cur_rec],
        diagnostics=[diag],
    )
    assert len(bundle.agreements) == 1

    # Request models intentionally allow malformed tenant_id strings through Pydantic
    # so validate_tenant_slug raises TenantContextError (GL007 -> HTTP 400 rather than 422).
    bad_req = ArchiveIngestRequest(archive_relpath="bundle.zip", tenant_id="../BAD-SLUG")
    assert bad_req.tenant_id == "../BAD-SLUG"
    odoo_req = OdooSyncRequest(tenant_id="BAD SLUG")
    assert odoo_req.tenant_id == "BAD SLUG"
    map_req = StudioMappingUpsertRequest(tenant_id="BAD!", mapping=spec)
    assert map_req.tenant_id == "BAD!"

    uid = uuid4()
    _ = ArchiveIngestResponse(
        archive_relpath="bundle.zip",
        tenants_synced=1,
        agreements_upserted=1,
        work_events_upserted=1,
        timesheets_upserted=1,
        clauses_extracted=1,
        waivers_extracted=0,
        chatter_messages_upserted=1,
    )
    _ = OdooSyncResponse(
        tenant_id="tenant_sa_001",
        agreements_upserted=1,
        work_events_upserted=1,
        timesheets_upserted=1,
        clauses_extracted=1,
        waivers_extracted=0,
        chatter_messages_upserted=1,
        cursors=[cur_rec],
    )
    _ = StudioMappingUpsertResponse(
        tenant_id="tenant_sa_001",
        source_model="helpdesk.ticket",
        entity_uid=uid,
    )
    _ = SyncCursorsResponse(tenant_id="tenant_sa_001", cursors=[cur_rec])


def test_deterministic_hash_embedding_provider_l2_norm_and_zero_norm_fallback() -> None:
    with pytest.raises(ValueError, match="dimension"):
        DeterministicHashEmbeddingProvider(dimension=0)

    provider = DeterministicHashEmbeddingProvider(dimension=1024)
    assert provider.dimension == 1024
    assert provider.embed_texts([]) == []

    vecs = provider.embed_texts(
        [
            "Clause 4.2 Out of Scope: Active Directory schema migration",
            "البند 4.2 خارج النطاق: ترحيل المخطط",
            "   ",
        ]
    )
    assert len(vecs) == 3
    for v in vecs[:2]:
        assert len(v) == 1024
        norm = math.sqrt(sum(x * x for x in v))
        assert math.isclose(norm, 1.0, rel_tol=1e-6)

    # Repeat call is deterministic
    assert provider.embed_texts(["Clause 4.2 Out of Scope: Active Directory schema migration"])[
        0
    ] == vecs[0]

    # Empty / whitespace input falls back to unit basis vector [1.0, 0.0, ...]
    assert vecs[2][0] == 1.0
    assert all(x == 0.0 for x in vecs[2][1:])


def test_normalize_bilingual_text_visual_arabic_reversal_lam_alef_safety_and_digits() -> None:
    # 1. Visual-order Presentation Forms-B line (>= 50% non-Lam-Alef Presentation Form glyphs)
    # Logical target: "البند 4.2 خارج النطاق من 2026-06-01 بمبلغ 350.00 SAR"
    visual_line = (
        f"SAR 350.00 {to_visual_arabic_phrase('بمبلغ')} "
        f"2026-06-01 {to_visual_arabic_phrase('خارج النطاق من')} "
        f"4.2 {to_visual_arabic_phrase('البند')}"
    )
    normalized = normalize_bilingual_text(visual_line)
    assert "البند" in normalized
    assert "خارج النطاق" in normalized
    assert "4.2" in normalized
    assert "2026-06-01" in normalized
    assert "350.00" in normalized
    assert normalized.index("البند") < normalized.index("خارج النطاق")

    # 2. Logical-order Arabic line containing a Lam-Alef ligature (\ufefb = "لا") + Tatweel + bidi
    # MUST NOT be reversed because non-Lam-Alef Presentation Forms are 0% (< 50%).
    logical_with_lam_alef = "\u202eالبند ٤.٣ \ufefb يشـ\u0640مل الدعم الأساسي بمبلغ ٣٥٠.٠٠\u202c"
    norm_logical = normalize_bilingual_text(logical_with_lam_alef)
    assert norm_logical == "البند 4.3 لا يشمل الدعم الأساسي بمبلغ 350.00"


def test_bilingual_msa_parser_type0_pdf_text_token_neutral_language_and_diagnostics() -> None:
    start_utc, end_utc = anchor_local_date_window(
        datetime(2026, 6, 1).date(),
        datetime(2026, 6, 30).date(),
        "Asia/Riyadh",
    )
    assert start_utc == datetime(2026, 5, 31, 21, 0, tzinfo=UTC)
    assert end_utc == datetime(2026, 6, 30, 21, 0, tzinfo=UTC)

    open_start, open_end = anchor_local_date_window(
        datetime(2026, 1, 1).date(),
        None,
        "Australia/Sydney",
    )
    assert open_start == datetime(2025, 12, 31, 13, 0, tzinfo=UTC)
    assert open_end is None

    parser = BilingualMsaParser(max_pdf_pages=5, max_extracted_chars=50_000)

    visual_ar_excl = (
        f"{to_visual_arabic_phrase('ترحيل المخطط خارج النطاق')} "
        f"4.2 {to_visual_arabic_phrase('البند')}"
    )
    pdf_bytes = build_bilingual_test_pdf(
        [
            [
                "Clause 1.1 Included Coverage: 24x7 L1-L3 endpoint monitoring and patching.",
                "Clause 2.1 SLA Terms: P1 response within 15 minutes.",
                "Clause 3.1 Rate Card: STANDARD 220.00 SAR, AFTER_HOURS 330.00 SAR.",
                visual_ar_excl,
            ],
            [],  # Second page intentionally blank -> triggers partial_scanned_pdf_pages
        ]
    )

    clauses, diags = parser.parse_pdf_bytes(
        pdf_bytes=pdf_bytes,
        tenant_id="tenant_sa_003",
        external_system="odoo_ext",
        external_agreement_ref="AGR-SA-01",
        attachment_ref="contracts/msa_sa.pdf",
        timezone_iana="Asia/Riyadh",
        default_valid_from=start_utc,
        default_valid_to=end_utc,
    )
    assert any(d.code == "partial_scanned_pdf_pages" for d in diags)
    by_code = {c.clause_code: c for c in clauses}
    assert "1.1" in by_code and by_code["1.1"].clause_category == "included_coverage"
    assert "2.1" in by_code and by_code["2.1"].clause_category == "sla_terms"
    assert "3.1" in by_code and by_code["3.1"].clause_category == "rate_card"
    assert by_code["3.1"].rate_overrides.get("STANDARD") == Decimal("220.00")
    assert by_code["3.1"].rate_overrides.get("AFTER_HOURS") == Decimal("330.00")
    assert "4.2" in by_code
    assert by_code["4.2"].external_clause_ref == "AGR-SA-01:clause:4.2"
    assert by_code["4.2"].clause_category == "scope_exclusion"
    assert by_code["4.2"].language == "ar"

    # Scrubbed Arabic text containing ORG_<HEX> token still classifies as language == "ar"
    scrubbed_ar_text = (
        "البند 4.2 خارج النطاق: ترحيل خوادم الشركة ORG_A1B2C3D4E5 غير مشمول في العقد الأساسي."
    )
    txt_clauses, txt_diags = parser.parse_text(
        raw_text=scrubbed_ar_text,
        tenant_id="tenant_sa_003",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SA-01",
        attachment_ref="contracts/msa_sa.txt",
        timezone_iana="Asia/Riyadh",
        default_valid_from=start_utc,
        default_valid_to=end_utc,
    )
    assert txt_diags == []
    assert len(txt_clauses) == 1
    assert txt_clauses[0].external_clause_ref == "AGR-SA-01:clause:4.2"
    assert txt_clauses[0].language == "ar"

    # Mixed bilingual clause with explicit date window, duplicate code, and unheaded fallback
    with pytest.raises(ValueError, match="max_pdf_pages"):
        BilingualMsaParser(max_pdf_pages=0)
    with pytest.raises(ValueError, match="max_extracted_chars"):
        BilingualMsaParser(max_extracted_chars=10)
    assert normalize_bilingual_text("") == ""
    assert parser.parse_text(
        raw_text="   ",
        tenant_id="tenant_sa_003",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SA-01",
        attachment_ref="contracts/empty.txt",
        timezone_iana="Asia/Riyadh",
        default_valid_from=start_utc,
        default_valid_to=end_utc,
    ) == ([], [])
    unheaded, _ = parser.parse_text(
        raw_text="General terms without numbered heading.",
        tenant_id="tenant_sa_003",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SA-01",
        attachment_ref="contracts/unheaded.txt",
        timezone_iana="Asia/Riyadh",
        default_valid_from=start_utc,
        default_valid_to=end_utc,
    )
    assert len(unheaded) == 1 and unheaded[0].clause_code == "1.0"
    assert unheaded[0].clause_category == "general"

    dup_bilingual, _ = parser.parse_text(
        raw_text=(
            "Clause 5.1 General governance note valid from 2026-06-05 to 2026-06-20.\n"
            "Clause 5.1 استثناء إضافي Additional bilingual rider terms."
        ),
        tenant_id="tenant_sa_003",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SA-01",
        attachment_ref="contracts/dup.txt",
        timezone_iana="Asia/Riyadh",
        default_valid_from=start_utc,
        default_valid_to=end_utc,
    )
    assert [c.clause_code for c in dup_bilingual] == ["5.1", "5.1.2"]
    assert dup_bilingual[0].valid_from == datetime(2026, 6, 4, 21, 0, tzinfo=UTC)
    assert dup_bilingual[1].language == "bilingual"

    # Scanned blank PDF -> unreadable_scanned_pdf
    blank_pdf = build_bilingual_test_pdf([[]])
    empty_clauses, empty_diags = parser.parse_pdf_bytes(
        pdf_bytes=blank_pdf,
        tenant_id="tenant_sa_003",
        external_system="odoo_ext",
        external_agreement_ref="AGR-SA-01",
        attachment_ref="contracts/blank.pdf",
        timezone_iana="Asia/Riyadh",
        default_valid_from=start_utc,
        default_valid_to=end_utc,
    )
    assert empty_clauses == []
    assert [d.code for d in empty_diags] == ["unreadable_scanned_pdf"]

    # Encrypted & corrupt PDFs -> encrypted_or_corrupt_pdf
    enc_pdf = build_bilingual_test_pdf([["Clause 1.1 General terms here."]], encrypt_password="pw")
    enc_clauses, enc_diags = parser.parse_pdf_bytes(
        pdf_bytes=enc_pdf,
        tenant_id="tenant_sa_003",
        external_system="odoo_ext",
        external_agreement_ref="AGR-SA-01",
        attachment_ref="contracts/locked.pdf",
        timezone_iana="Asia/Riyadh",
        default_valid_from=start_utc,
        default_valid_to=end_utc,
    )
    assert enc_clauses == []
    assert [d.code for d in enc_diags] == ["encrypted_or_corrupt_pdf"]

    bad_clauses, bad_diags = parser.parse_pdf_bytes(
        pdf_bytes=b"%PDF-not-a-valid-stream",
        tenant_id="tenant_sa_003",
        external_system="odoo_ext",
        external_agreement_ref="AGR-SA-01",
        attachment_ref="contracts/corrupt.pdf",
        timezone_iana="Asia/Riyadh",
        default_valid_from=start_utc,
        default_valid_to=end_utc,
    )
    assert bad_clauses == []
    assert [d.code for d in bad_diags] == ["encrypted_or_corrupt_pdf"]


@settings(max_examples=60)
@given(
    inner=st.text(
        alphabet=st.sampled_from(list("abcXYZ123 <>&'\"/!-\nالبند")),
        min_size=0,
        max_size=60,
    )
)
def test_hypothesis_strip_untrusted_html_removes_scripts_styles_and_tags(inner: str) -> None:
    payload = (
        f"<div><!-- secret --><script>alert({inner!r})</script>"
        f"<style>.x{{color:red}}</style><p>Safe: {inner}</p><br/><li>Item</li></div>"
    )
    cleaned = strip_untrusted_html(payload)
    assert "<script" not in cleaned.lower()
    assert "<style" not in cleaned.lower()
    assert "<!--" not in cleaned
    assert "alert(" not in cleaned


def test_chatter_sanitizer_author_id_internal_staff_waiver_gate() -> None:
    sanitizer = ChatterSanitizer()
    svc_ts = datetime(2026, 6, 15, 14, 0, tzinfo=UTC)
    staff_map = {"partner:9001": "emp:12"}

    # 1. External client trying to spoof a fee waiver -> stays chatter_message
    spoof = sanitizer.parse_message(
        tenant_id="tenant_sa_003",
        external_system="odoo_ext",
        external_message_ref="msg-101",
        external_source_model="helpdesk.ticket",
        raw_body_html=(
            "<script>steal()</script><p>Per our call, Clause 4.2 fee waived at no charge "
            "from 2026-06-01 to 2026-06-30!</p>"
        ),
        author_partner_ref="partner:501",
        internal_staff_partner_to_emp=staff_map,
        service_timestamp=svc_ts,
        timezone_iana="Asia/Riyadh",
        external_event_ref="tkt-1",
        external_agreement_ref="AGR-SA-01",
    )
    assert spoof.entity_kind == "chatter_message"
    assert spoof.author_is_internal_staff is False
    assert spoof.author_employee_ref is None
    assert spoof.waived_clause_ref is None
    assert "steal" not in spoof.sanitized_text

    # 2. Verified internal Account Manager waiving Clause 4.2 for 2026-06-01..2026-06-30 in Riyadh
    waiver = sanitizer.parse_message(
        tenant_id="tenant_sa_003",
        external_system="odoo_ext",
        external_message_ref="msg-102",
        external_source_model="helpdesk.ticket",
        raw_body_html=(
            "<p>Approved by AM: Clause 4.2 after-hours fee waived "
            "from 2026-06-01 to 2026-06-30.</p>"
        ),
        author_partner_ref="partner:9001",
        internal_staff_partner_to_emp=staff_map,
        service_timestamp=svc_ts,
        timezone_iana="Asia/Riyadh",
        external_event_ref="tkt-1",
        external_agreement_ref="AGR-SA-01",
    )
    assert waiver.entity_kind == "waiver"
    assert waiver.author_is_internal_staff is True
    assert waiver.author_employee_ref == "emp:12"
    assert waiver.waived_clause_ref == "AGR-SA-01:clause:4.2"
    assert waiver.valid_from == datetime(2026, 5, 31, 21, 0, tzinfo=UTC)
    assert waiver.valid_to == datetime(2026, 6, 30, 21, 0, tzinfo=UTC)

    # 3. Verified internal staff goodwill promise in Arabic without explicit clause code -> 30d
    promise = sanitizer.parse_message(
        tenant_id="tenant_sa_003",
        external_system="odoo_ext",
        external_message_ref="msg-103",
        external_source_model="helpdesk.ticket",
        raw_body_html="<p>تمت الموافقة على إعفاء من الرسوم لهذه التذكرة بدون رسوم.</p>",
        author_partner_ref="partner:9001",
        internal_staff_partner_to_emp=staff_map,
        service_timestamp=svc_ts,
        timezone_iana="Asia/Riyadh",
        external_event_ref="tkt-1",
        external_agreement_ref="AGR-SA-01",
    )
    assert promise.entity_kind == "chatter_promise"
    assert promise.waived_clause_ref is None
    assert promise.valid_from == svc_ts
    assert promise.valid_to == svc_ts + timedelta(days=30)

    # 4. Verified internal staff posting normal technical diagnostic -> chatter_message
    tech = sanitizer.parse_message(
        tenant_id="tenant_sa_003",
        external_system="odoo_ext",
        external_message_ref="msg-104",
        external_source_model="helpdesk.ticket",
        raw_body_html="<p>Restarted core switch interface Gi0/1 and verified BGP adjacency.</p>",
        author_partner_ref="partner:9001",
        internal_staff_partner_to_emp=staff_map,
        service_timestamp=svc_ts,
        timezone_iana="Asia/Riyadh",
    )
    assert tech.entity_kind == "chatter_message"
    assert tech.author_is_internal_staff is True
    assert strip_untrusted_html("") == ""
    with pytest.raises(ValueError, match="default_waiver_days"):
        ChatterSanitizer(default_waiver_days=0)


def test_studio_field_mapper_record_translation_and_db_loader(
    app_conn: psycopg.Connection[Any],
) -> None:
    spec = StudioMappingSpec(
        source_model="helpdesk.ticket",
        field_aliases={
            "priority_level": "x_studio_sev",
            "escalation_tier": "x_studio_tier",
            "ci_asset_refs": "x_studio_assets",
        },
        value_maps={
            "priority_level": {"Urgent - Sev1": "P1", "Low": "P4"},
            "escalation_tier": {"Tier-3 Core": "L3"},
        },
        defaults={"escalation_tier": "L1"},
    )
    raw = {
        "id": 42,
        "x_studio_sev": "Urgent - Sev1",
        "x_studio_tier": False,  # Odoo False for empty Char/Selection -> falls back to default
        "x_studio_assets": ["fw-dubai-01", "ad-dc-02"],
    }
    mapped = StudioFieldMapper.apply_record_mapping(raw, spec)
    assert mapped["priority_level"] == "P1"
    assert mapped["escalation_tier"] == "L1"
    assert mapped["ci_asset_refs"] == ["fw-dubai-01", "ad-dc-02"]
    assert StudioFieldMapper.apply_record_mapping(raw, None) == raw

    tid = "tenant_studio_p1"
    with app_conn.cursor() as cur:
        seed_tenant(cur, tenant_id=tid)
        # Insert superseded v1 and active v2 mapping rows
        cur.execute(
            """
            INSERT INTO graphlode.domain_entities (
                tenant_id, external_system, external_entity_ref, entity_type,
                schema_version, canonical_payload, valid_window, tx_superseded_at
            ) VALUES (
                %s, 'graphlode_local', 'helpdesk.ticket', 'x_studio_mapping',
                '1.0.0', %s::jsonb, '[-infinity,infinity)'::tstzrange, now()
            );
            """,
            (
                tid,
                json.dumps(
                    {
                        "source_model": "helpdesk.ticket",
                        "field_aliases": {"priority_level": "x_old"},
                        "value_maps": {},
                        "defaults": {},
                    }
                ),
            ),
        )
        cur.execute(
            """
            INSERT INTO graphlode.domain_entities (
                tenant_id, external_system, external_entity_ref, entity_type,
                schema_version, canonical_payload, valid_window
            ) VALUES (
                %s, 'graphlode_local', 'helpdesk.ticket', 'x_studio_mapping',
                '1.0.0', %s::jsonb, '[-infinity,infinity)'::tstzrange
            );
            """,
            (tid, spec.model_dump_json()),
        )

    loaded = load_tenant_mappings(app_conn, tid)
    assert list(loaded.keys()) == ["helpdesk.ticket"]
    assert loaded["helpdesk.ticket"].field_aliases["priority_level"] == "x_studio_sev"
