"""Failing-first v0.1.4 regression suite for DEFECT-2026-012 through DEFECT-2026-015."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import psycopg
import pytest

from graphlode.adapters.archive_bundle import ArchiveBundleAdapter, ArchiveSecurityError
from graphlode.adapters.chatter import ChatterSanitizer
from graphlode.adapters.ingestion import IngestionCoordinator
from graphlode.adapters.models import (
    CanonicalAgreement,
    CanonicalEngineer,
    CanonicalIngestionBundle,
    CanonicalTenant,
    CanonicalTimesheetEntry,
    CanonicalWorkEvent,
    ControlStaffRosterItem,
)
from graphlode.adapters.msa_parser import BilingualMsaParser
from graphlode.adapters.odoo_rpc import ExternalOdooAdapter, OdooRpcClient, OdooRpcError
from graphlode.sandbox.engine import ConnectionCheckoutPool, SandboxEngine
from graphlode.sandbox.models import DryRunRequest, LedgerEntrySpec
from tests.conftest import DbEndpoints

SCRUB_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "graphlode_scrub.py"


def test_defect_2026_012_s_sections_inline_structured_codes_and_cued_s_refs() -> None:
    """DEFECT-2026-012: S1-S4 recovery, inline structured fallback, prefix guards & cued S refs."""
    parser = BilingualMsaParser()

    # Case 1: S1-S5 numbered contract sections (plus embedded SLA severity lines inside S5)
    s_msa = (
        "Master Support Contract | ORG_0000000001\n"
        "Effective from 2025-03-01 through 2025-06-01.\n\n"
        "S1 Core Monitoring. Baseline alerting and patching belong inside the fixed fee.\n\n"
        "S2 Project Work. Infrastructure migrations need a signed change order.\n\n"
        "S3 Billing Adjustments. Written manager credits move hours out of client invoices.\n\n"
        "S4 Site Controls. Pause sensitive tasks unless assigned staff carry mandatory vetting.\n\n"
        "S5 Escalation Desk. Priority alerts after dark trigger rapid triage callbacks.\n"
        "S1 Critical: 15 minute response.\n"
        "S2 High: 1 hour response.\n"
        "S3 Medium: 4 hour response.\n"
        "S4 Low: next business day.\n"
    )
    cl_s, _ = parser.parse_text(
        raw_text=s_msa,
        tenant_id="synth_t1",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SYNTH-1",
        attachment_ref="contracts/synth_s.txt",
        timezone_iana="Australia/Sydney",
        default_valid_from=datetime(2025, 3, 1, tzinfo=UTC),
        default_valid_to=datetime(2025, 6, 1, tzinfo=UTC),
    )
    assert [c.clause_code for c in cl_s] == ["S1", "S2", "S3", "S4", "S5"]
    assert "Core Monitoring" in cl_s[0].sanitized_text
    assert "S1 Critical" in cl_s[4].sanitized_text

    # Guard: SLA severity table & P/L/Q/E & isolated S3 must NOT become clause headers
    sla_only = (
        "Clause 1 Scope of Services\n"
        "Baseline managed services included.\n"
        "S3 Bucket retention policies are managed under backup procedures.\n\n"
        "Clause 2 SLA Response Targets\n"
        "P1: Critical incidents responded in 15 minutes.\n"
        "L1: First-line service desk.\n"
        "Q1: Quarterly review.\n"
        "E1: Escalation tier one.\n"
        "S1 Critical: 15 minute target.\n"
        "S1 Outage: 15 minute target.\n"
        "S2 High: 1 hour target.\n"
        "S3 Medium: 4 hour target.\n"
        "S4 Low: next business day.\n"
    )
    cl_sla, _ = parser.parse_text(
        raw_text=sla_only,
        tenant_id="synth_t1",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SYNTH-1",
        attachment_ref="contracts/sla.txt",
        timezone_iana="Australia/Sydney",
        default_valid_from=datetime(2025, 3, 1, tzinfo=UTC),
        default_valid_to=datetime(2025, 6, 1, tzinfo=UTC),
    )
    assert [c.clause_code for c in cl_sla] == ["1", "2"]

    # Case 2: Inline structured clause codes inside prose paragraphs (incl. line-wrap + comma)
    inline_sow = (
        "Statement of Work | ORG_0000000002\n"
        "Effective from 2025-03-01 through 2025-06-01.\n\n"
        "Operational baseline. Governing baseline duties follow ACME-MGD-01 across "
        "business days.\n\n"
        "Supplemental engineering. Extra deployment effort falls under ACME-VAR-02 at standard "
        "rates.\n\n"
        "Account concessions. Pursuant to ACME-ADJ-03, discretionary fee relief stays "
        "informational.\n\n"
        "Compliance pause. Pursuant to\n"
        "ACME-SEC-04, unverified ticket records remain paused pending sign-off.\n"
    )
    cl_in, _ = parser.parse_text(
        raw_text=inline_sow,
        tenant_id="synth_t2",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SYNTH-2",
        attachment_ref="contracts/synth_inline.txt",
        timezone_iana="Australia/Sydney",
        default_valid_from=datetime(2025, 3, 1, tzinfo=UTC),
        default_valid_to=datetime(2025, 6, 1, tzinfo=UTC),
    )
    assert [c.clause_code for c in cl_in] == [
        "ACME-MGD-01",
        "ACME-VAR-02",
        "ACME-ADJ-03",
        "ACME-SEC-04",
    ]

    # Summary cross-reference + bilingual EN/AR + scrubbed ORG_<10HEX> prefix + wrapped col-0 code
    bilingual_inline = (
        "Summary: This schedule references ORG_A1B2C3D4E5-MGD-01, ORG_A1B2C3D4E5-VAR-02, "
        "and ORG_A1B2C3D4E5-SEC-04. Compliance aligns with NIST-CSF-01, CIS-BENCH-02, "
        "AWS-IAM-03, PCI-DSS-04, and SOC-TYPE-02.\n\n"
        "Baseline duties follow ORG_A1B2C3D4E5-MGD-01 during business hours.\n\n"
        "Extra migrations fall under ORG_A1B2C3D4E5-VAR-02 (unless adjusted separately).\n\n"
        "Pursuant to\n"
        "ORG_A1B2C3D4E5-SEC-04 Unverified work pauses pending clearance.\n\n"
        "الخدمات الأساسية تخضع لبند ORG_A1B2C3D4E5-MGD-01 خلال ساعات العمل.\n\n"
        "الأعمال الإضافية تخضع لبند ORG_A1B2C3D4E5-VAR-02 بأسعار الساعة.\n"
    )
    cl_bi, _ = parser.parse_text(
        raw_text=bilingual_inline,
        tenant_id="synth_t2",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SYNTH-2",
        attachment_ref="contracts/synth_bilingual.txt",
        timezone_iana="Australia/Sydney",
        default_valid_from=datetime(2025, 3, 1, tzinfo=UTC),
        default_valid_to=datetime(2025, 6, 1, tzinfo=UTC),
    )
    bi_by_code = {c.clause_code: c for c in cl_bi}
    assert list(bi_by_code.keys()) == [
        "ORG_A1B2C3D4E5-MGD-01",
        "ORG_A1B2C3D4E5-VAR-02",
        "ORG_A1B2C3D4E5-SEC-04",
    ]
    assert bi_by_code["ORG_A1B2C3D4E5-MGD-01"].language == "bilingual"
    assert "Summary:" not in bi_by_code["ORG_A1B2C3D4E5-MGD-01"].sanitized_text
    assert "Baseline duties" in bi_by_code["ORG_A1B2C3D4E5-MGD-01"].sanitized_text
    assert "الخدمات الأساسية" in bi_by_code["ORG_A1B2C3D4E5-MGD-01"].sanitized_text

    # Technical/compliance codes alone must NOT be promoted into clauses
    tech_doc = (
        "Security controls follow NIST-CSF-01 and CIS-CTRL-02 across AWS-IAM-03, "
        "PCI-DSS-04, and SOC-TYPE-02 environments.\n"
    )
    cl_tech, _ = parser.parse_text(
        raw_text=tech_doc,
        tenant_id="synth_t2",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SYNTH-2",
        attachment_ref="contracts/tech.txt",
        timezone_iana="Australia/Sydney",
        default_valid_from=datetime(2025, 3, 1, tzinfo=UTC),
        default_valid_to=datetime(2025, 6, 1, tzinfo=UTC),
    )
    assert [c.clause_code for c in cl_tech] == ["1.0"]

    # Case 3: Cued chatter reference to S3 vs. severity-noun & P/L/Q/E rejections
    san = ChatterSanitizer()
    note_s3 = san.parse_message(
        tenant_id="synth_t1",
        external_system="archive_bundle",
        external_message_ref="mail.message:cued_s3",
        external_source_model="helpdesk.ticket",
        raw_body_html="<p>Goodwill waiver granted per S3 from 2025-04-01 to 2025-04-30.</p>",
        author_partner_ref="9901",
        internal_staff_partner_to_emp={"9901": "mgr_synth"},
        service_timestamp=datetime(2025, 4, 15, 10, 0, tzinfo=UTC),
        timezone_iana="Australia/Sydney",
        external_event_ref="helpdesk.ticket:7001",
        external_agreement_ref="AGR-SYNTH-1",
    )
    assert note_s3.entity_kind == "waiver"
    assert note_s3.waived_clause_ref == "AGR-SYNTH-1:clause:S3"

    for bad_ref_body in (
        "<p>Goodwill waiver granted per S1 outage response.</p>",
        "<p>Goodwill waiver granted under S2 incident handling.</p>",
        "<p>Goodwill waiver granted see S3 severity matrix.</p>",
        "<p>Goodwill waiver granted per S4 ticket queue.</p>",
        "<p>Goodwill waiver granted per S1 incidents.</p>",
        "<p>Goodwill waiver granted under S2 outages.</p>",
        "<p>Goodwill waiver granted per S1: critical outage.</p>",
        "<p>Goodwill waiver granted per S1:critical outage.</p>",
        "<p>Goodwill waiver granted per S1 \u2014 critical outage.</p>",
        "<p>Goodwill waiver granted per S1 - P1 critical.</p>",
        "<p>Goodwill waiver granted per S1/P1 critical.</p>",
        "<p>Goodwill waiver granted per S1 / P1 critical.</p>",
        "<p>Goodwill waiver granted per S1 (P1) critical.</p>",
        "<p>Goodwill waiver granted per S1 (Critical) outage.</p>",
        "<p>Goodwill waiver granted per S1<br/>Critical outage.</p>",
        "<p>Goodwill waiver granted per S1: Sev1 response.</p>",
        "<p>Goodwill waiver granted per S1.1 outage response.</p>",
        "<p>Goodwill waiver granted per P1 policy.</p>",
        "<p>Goodwill waiver granted under L2 review.</p>",
        "<p>Goodwill waiver granted see Q1 notes.</p>",
        "<p>Goodwill waiver granted per E1 path.</p>",
        "<p>Goodwill waiver granted per NIST-CSF-01.</p>",
    ):
        n_bad = san.parse_message(
            tenant_id="synth_t1",
            external_system="archive_bundle",
            external_message_ref="mail.message:bad_ref",
            external_source_model="helpdesk.ticket",
            raw_body_html=bad_ref_body,
            author_partner_ref="9901",
            internal_staff_partner_to_emp={"9901": "mgr_synth"},
            service_timestamp=datetime(2025, 4, 15, 10, 0, tzinfo=UTC),
            timezone_iana="Australia/Sydney",
            external_event_ref="helpdesk.ticket:7001",
            external_agreement_ref="AGR-SYNTH-1",
        )
        assert n_bad.entity_kind == "chatter_promise", bad_ref_body
        assert n_bad.waived_clause_ref is None, bad_ref_body

    # Goldfish H1/H2/M5/L2/N2 regressions:
    # M5.1: S1 - P1 / S1: Sev1 SLA tables must NOT trigger S1-S4 recovery
    sla_p_sev = (
        "Clause 1 SLA Matrix\n"
        "S1 - P1 Critical: 15 minute response target.\n"
        "S2 - P2 High: 1 hour response target.\n"
        "S3: Sev3 medium response.\n"
        "S4: Sev-4 low response.\n"
    )
    cl_p_sev, _ = parser.parse_text(
        raw_text=sla_p_sev,
        tenant_id="synth_t1",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SYNTH-1",
        attachment_ref="contracts/sla_p_sev.txt",
        timezone_iana="Australia/Sydney",
        default_valid_from=datetime(2025, 3, 1, tzinfo=UTC),
        default_valid_to=datetime(2025, 6, 1, tzinfo=UTC),
    )
    assert [c.clause_code for c in cl_p_sev] == ["1"]

    # M5.2: Explicit Clause 1 with paired uncued device codes MUST NOT be destroyed
    fw_doc = (
        "Clause 1: Managed Firewall Scope\n"
        "Managed firewall coverage includes devices FW-SYD-01 and FW-SYD-02.\n"
    )
    cl_fw, _ = parser.parse_text(
        raw_text=fw_doc,
        tenant_id="synth_t1",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SYNTH-1",
        attachment_ref="contracts/fw.txt",
        timezone_iana="Australia/Sydney",
        default_valid_from=datetime(2025, 3, 1, tzinfo=UTC),
        default_valid_to=datetime(2025, 6, 1, tzinfo=UTC),
    )
    assert [c.clause_code for c in cl_fw] == ["1"]

    # L2: Arabic tanwin "وفقاً لـ" single-code legal cue
    ar_tanwin = "تخضع الخدمات الأساسية وفقاً لـ SOLO-MGD-01 خلال ساعات العمل."
    cl_ar_t, _ = parser.parse_text(
        raw_text=ar_tanwin,
        tenant_id="synth_t1",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SYNTH-1",
        attachment_ref="contracts/ar_tanwin.txt",
        timezone_iana="Australia/Sydney",
        default_valid_from=datetime(2025, 3, 1, tzinfo=UTC),
        default_valid_to=datetime(2025, 6, 1, tzinfo=UTC),
    )
    assert [c.clause_code for c in cl_ar_t] == ["SOLO-MGD-01"]

    # N2: Bilingual 2-code summary header skipped when dedicated EN/AR paragraphs exist
    bi_2sum = (
        "Overview / ملخص: SOLO-MGD-01 and SOLO-VAR-02.\n\n"
        "Baseline duties follow SOLO-MGD-01.\n\n"
        "الخدمات الأساسية لبند SOLO-MGD-01.\n\n"
        "Extra work falls under SOLO-VAR-02.\n\n"
        "الأعمال الإضافية لبند SOLO-VAR-02.\n"
    )
    cl_bi2, _ = parser.parse_text(
        raw_text=bi_2sum,
        tenant_id="synth_t1",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SYNTH-1",
        attachment_ref="contracts/bi2.txt",
        timezone_iana="Australia/Sydney",
        default_valid_from=datetime(2025, 3, 1, tzinfo=UTC),
        default_valid_to=datetime(2025, 6, 1, tzinfo=UTC),
    )
    assert [c.clause_code for c in cl_bi2] == ["SOLO-MGD-01", "SOLO-VAR-02"]
    assert all("Overview" not in c.sanitized_text for c in cl_bi2)

    # Extreme/malformed clause dates in positive-UTC timezone must NOT crash parse_text
    extreme_dates_doc = (
        "Clause 1: Effective from 0001-01-01 to 2025-06-01.\nScope.\n\n"
        "Clause 2: Effective from 2025-02-30 to 2025-06-01.\nFallback.\n"
    )
    cl_ext, _ = parser.parse_text(
        raw_text=extreme_dates_doc,
        tenant_id="synth_t1",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SYNTH-1",
        attachment_ref="contracts/ext.txt",
        timezone_iana="Australia/Sydney",
        default_valid_from=datetime(2025, 3, 1, tzinfo=UTC),
        default_valid_to=datetime(2025, 6, 1, tzinfo=UTC),
    )
    assert [c.clause_code for c in cl_ext] == ["1", "2"]

    # H1 & H2: Algorithmic DoS bounds (< 0.35s on adversarial multi-code & reversed S2/S1 inputs)
    t_dos = time.perf_counter()
    dos_inline = "Items: " + " ".join(f"ACME-SEC-{i:04d}" for i in range(2000))
    cl_dos_in, _ = parser.parse_text(
        raw_text=dos_inline,
        tenant_id="synth_t2",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SYNTH-2",
        attachment_ref="contracts/dos_in.txt",
        timezone_iana="Australia/Sydney",
        default_valid_from=datetime(2025, 3, 1, tzinfo=UTC),
        default_valid_to=datetime(2025, 6, 1, tzinfo=UTC),
    )
    assert [c.clause_code for c in cl_dos_in] == ["1.0"]
    cl_dos_col0, _ = parser.parse_text(
        raw_text=" ".join(f"ACME-SEC-{i:04d}" for i in range(2000)),
        tenant_id="synth_t2",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SYNTH-2",
        attachment_ref="contracts/dos_col0.txt",
        timezone_iana="Australia/Sydney",
        default_valid_from=datetime(2025, 3, 1, tzinfo=UTC),
        default_valid_to=datetime(2025, 6, 1, tzinfo=UTC),
    )
    assert len(cl_dos_col0) == 1
    dos_s_rev = ("S2 Alpha\n" * 4000) + ("S1 Beta\n" * 4000)
    parser.parse_text(
        raw_text=dos_s_rev,
        tenant_id="synth_t2",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SYNTH-2",
        attachment_ref="contracts/dos_s.txt",
        timezone_iana="Australia/Sydney",
        default_valid_from=datetime(2025, 3, 1, tzinfo=UTC),
        default_valid_to=datetime(2025, 6, 1, tzinfo=UTC),
    )
    # Round-2 HIGH-1: multi-line repeated single code must deduplicate in O(K)
    dos_multi_ln = "x ACME-AA-1\n" + "\n".join(f"x ACME-AA-2 {i}" for i in range(10000))
    cl_dos_ml, _ = parser.parse_text(
        raw_text=dos_multi_ln,
        tenant_id="synth_t2",
        external_system="archive_bundle",
        external_agreement_ref="AGR-SYNTH-2",
        attachment_ref="contracts/dos_ml.txt",
        timezone_iana="Australia/Sydney",
        default_valid_from=datetime(2025, 3, 1, tzinfo=UTC),
        default_valid_to=datetime(2025, 6, 1, tzinfo=UTC),
    )
    assert [c.clause_code for c in cl_dos_ml] == ["ACME-AA-1", "ACME-AA-2"]
    assert (time.perf_counter() - t_dos) < 2.5


def test_defect_2026_013_single_date_lapsed_expiry_and_natural_language_waivers() -> None:
    """DEFECT-2026-013: single-date/lapsed expiry fail-closed + guarded NL internal waivers."""
    san = ChatterSanitizer()
    staff = {"9901": "mgr_synth"}
    svc_ts = datetime(2025, 4, 15, 10, 0, tzinfo=UTC)

    # 1. Reproducer cases
    expired_cases = [
        (
            "natural_waive_expired",
            "<p>Billing decision: waive labour fees on this callout. "
            "Concession expires 2025-03-10.</p>",
        ),
        (
            "exclude_invoice_expired",
            "<p>Do not bill this callout on next month's invoice. Valid until 2025-03-09.</p>",
        ),
        (
            "lapsed_notice",
            "<p>Prior Q1 concession expired last month; customer asked to reuse it here.</p>",
        ),
        (
            "control_literal_expired",
            "<p>Goodwill waiver granted for this callout. Concession expires 2025-03-10.</p>",
        ),
        (
            "arabic_expired",
            "<p>تنازل عن الرسوم لهذه التذكرة ينتهي في 2025-03-10.</p>",
        ),
    ]
    for label, html_body in expired_cases:
        note = san.parse_message(
            tenant_id="synth_t1",
            external_system="archive_bundle",
            external_message_ref=f"mail.message:{label}",
            external_source_model="helpdesk.ticket",
            raw_body_html=html_body,
            author_partner_ref="9901",
            internal_staff_partner_to_emp=staff,
            service_timestamp=svc_ts,
            timezone_iana="Australia/Sydney",
            external_event_ref="helpdesk.ticket:7001",
            external_agreement_ref="AGR-SYNTH-1",
            message_timestamp=svc_ts,
        )
        assert note.author_is_internal_staff is True, label
        assert note.entity_kind == "chatter_promise", label
        assert note.valid_to is not None, label
        assert note.valid_from < note.valid_to <= svc_ts, (label, note.valid_from, note.valid_to)

    # 2. Valid natural-language internal-staff waivers (EN + AR + hyphenated + retrospective)
    valid_cases = [
        (
            "hyphen_no_charge",
            "<p>Account director confirmed a no-charge concession for this incident.</p>",
            svc_ts,
        ),
        (
            "exclude_invoice_valid",
            "<p>Please exclude this ticket from client invoice as a courtesy credit. "
            "Valid until 2025-04-30.</p>",
            svc_ts + timedelta(days=1),  # retrospective next-day approval!
        ),
        (
            "same_day_expiry_retro",
            "<p>Waive after-hours charges on this callout. Valid through 2025-04-15.</p>",
            svc_ts + timedelta(days=1),
        ),
        (
            "superseding_future_expiry",
            "<p>Prior Q1 concession expired 2025-03-10; granting fresh goodwill waiver "
            "valid until 2025-04-30.</p>",
            svc_ts,
        ),
        (
            "arabic_goodwill",
            "<p>تمت الموافقة على عدم الفوترة مجاملة للعميل ساري حتى 2025-04-30.</p>",
            svc_ts,
        ),
    ]
    for label, html_body, msg_ts in valid_cases:
        note = san.parse_message(
            tenant_id="synth_t1",
            external_system="archive_bundle",
            external_message_ref=f"mail.message:{label}",
            external_source_model="helpdesk.ticket",
            raw_body_html=html_body,
            author_partner_ref="9901",
            internal_staff_partner_to_emp=staff,
            service_timestamp=svc_ts,
            timezone_iana="Australia/Sydney",
            external_event_ref="helpdesk.ticket:7001",
            external_agreement_ref="AGR-SYNTH-1",
            message_timestamp=msg_ts,
        )
        assert note.author_is_internal_staff is True, label
        assert note.entity_kind == "chatter_promise", label
        assert note.valid_to is not None, label
        assert note.valid_from <= svc_ts < note.valid_to, (label, note.valid_from, note.valid_to)

    # 3. Stale undated waiver posted 45 days before service expires naturally
    stale_undated = san.parse_message(
        tenant_id="synth_t1",
        external_system="archive_bundle",
        external_message_ref="mail.message:stale_undated",
        external_source_model="helpdesk.ticket",
        raw_body_html="<p>Account director confirmed a no-charge concession.</p>",
        author_partner_ref="9901",
        internal_staff_partner_to_emp=staff,
        service_timestamp=svc_ts,
        timezone_iana="Australia/Sydney",
        external_event_ref="helpdesk.ticket:7001",
        external_agreement_ref="AGR-SYNTH-1",
        message_timestamp=svc_ts - timedelta(days=45),
    )
    assert stale_undated.entity_kind == "chatter_promise"
    assert stale_undated.valid_to is not None and stale_undated.valid_to < svc_ts

    # 4. Negation / denial guards MUST stay chatter_message
    denied_bodies = [
        "<p>Fees are not waived on this callout.</p>",
        "<p>We are not waiving labour fees for this ticket.</p>",
        "<p>There is no waiver for after-hours deployment.</p>",
        "<p>Cannot waive fee on out-of-scope migrations.</p>",
        "<p>This note does not waive after-hours charges.</p>",
        "<p>Do not waive labour fees; bill client.</p>",
        "<p>Goodwill waiver denied by finance.</p>",
        "<p>Courtesy credit request declined.</p>",
        "<p>Concession request refused by account director.</p>",
        "<p>Fee waiver rejected.</p>",
        "<p>Unable to waive after-hours fee here.</p>",
        "<p>No-charge request not approved; ticket remains billable.</p>",
        "<p>Goodwill concession not applicable; billable as normal.</p>",
        "<p>طلب الإعفاء مرفوض ويخضع للفوترة.</p>",
        "<p>هذا البند لا يشمل الإعفاء من الرسوم.</p>",
    ]
    for idx, body in enumerate(denied_bodies):
        n_den = san.parse_message(
            tenant_id="synth_t1",
            external_system="archive_bundle",
            external_message_ref=f"mail.message:den_{idx}",
            external_source_model="helpdesk.ticket",
            raw_body_html=body,
            author_partner_ref="9901",
            internal_staff_partner_to_emp=staff,
            service_timestamp=svc_ts,
            timezone_iana="Australia/Sydney",
            external_event_ref="helpdesk.ticket:7001",
            external_agreement_ref="AGR-SYNTH-1",
            message_timestamp=svc_ts,
        )
        assert n_den.entity_kind == "chatter_message", body

    # 5. Customer-authored natural-language waiver MUST remain non-internal chatter_message
    cust_spoof = san.parse_message(
        tenant_id="synth_t1",
        external_system="archive_bundle",
        external_message_ref="mail.message:cust_spoof",
        external_source_model="helpdesk.ticket",
        raw_body_html="<p>Please waive labour fees and do not bill this callout.</p>",
        author_partner_ref="5001",
        internal_staff_partner_to_emp=staff,
        service_timestamp=svc_ts,
        timezone_iana="Australia/Sydney",
        external_event_ref="helpdesk.ticket:7001",
        external_agreement_ref="AGR-SYNTH-1",
        message_timestamp=svc_ts,
    )
    assert cust_spoof.author_is_internal_staff is False
    assert cust_spoof.entity_kind == "chatter_message"

    # Goldfish H3 & H4 regressions:
    # H3.1: Passive, contracted, curly-quote, multi-line, and Arabic negations stay chatter_message
    extra_denied = [
        "<p>After-hours fee cannot be waived.</p>",
        "<p>After-hours fee won't be waived.</p>",
        "<p>After-hours fee wasn't waived.</p>",
        "<p>Labour fee isn't waived.</p>",
        "<p>Finance couldn't waive labour fees.</p>",
        "<p>We can\u2019t waive labour fees.</p>",
        "<p>We don\u2019t waive after-hours charges.</p>",
        "<p>Cannot</p><p>waive labour fees.</p>",
        "<p>After-hours fee hasn't been waived per Clause 4.2.</p>",
        "<p>After-hours fees haven't been waived per Clause 4.2.</p>",
        "<p>Goodwill waiver has not been approved per Clause 4.2.</p>",
        "<p>Goodwill waiver hasn't been granted per Clause 4.2.</p>",
        "<p>After-hours fee isn't being waived per Clause 4.2.</p>",
        "<p>Goodwill waiver is not being approved per Clause 4.2.</p>",
        "<p>Do not exclude this ticket from invoice per Clause 4.2.</p>",
        "<p>Cannot write off these hours per Clause 4.2.</p>",
        "<p>Will not absorb the callout fee per Clause 4.2.</p>",
        "<p>Do not remove this ticket from invoice per Clause 4.2.</p>",
        "<p>Will not suppress this ticket from billing per Clause 4.2.</p>",
        "<p>Do not hold back these hours from billing per Clause 4.2.</p>",
        "<p>Do not zero-bill this ticket per Clause 4.2.</p>",
        "<p>Did not authorize a goodwill waiver per Clause 4.2.</p>",
        "<p>Goodwill waiver was not authorized per Clause 4.2.</p>",
        "<p>Will not issue a courtesy credit per Clause 4.2.</p>",
        "<p>Courtesy credit has not been issued per Clause 4.2.</p>",
        "<p>Cannot confirm a goodwill waiver per Clause 4.2.</p>",
        "<p>After-hours fee hadn't been waived per Clause 4.2.</p>",
        "<p>لم يتم الإعفاء من الرسوم لهذه التذكرة.</p>",
        "<p>لم يتم التنازل عن الرسوم لهذه التذكرة.</p>",
        "<p>لا يمكن التنازل عن الرسوم لهذه التذكرة.</p>",
        "<p>لم يتم إعفاء من الرسوم لهذه التذكرة.</p>",
        "<p>لا يوجد تنازل عن الرسوم لهذه التذكرة.</p>",
        "<p>لا إعفاء من الرسوم لهذه التذكرة.</p>",
        "<p>لم تتم الموافقة على الإعفاء من الرسوم.</p>",
        "<p>لا يمكن الإعفاء من الرسوم لهذه التذكرة.</p>",
        "<p>لن يتم تنازل عن الرسوم.</p>",
    ]
    for idx, body in enumerate(extra_denied):
        n_ed = san.parse_message(
            tenant_id="synth_t1",
            external_system="archive_bundle",
            external_message_ref=f"mail.message:extra_den_{idx}",
            external_source_model="helpdesk.ticket",
            raw_body_html=body,
            author_partner_ref="9901",
            internal_staff_partner_to_emp=staff,
            service_timestamp=svc_ts,
            timezone_iana="Australia/Sydney",
            external_event_ref="helpdesk.ticket:7001",
            external_agreement_ref="AGR-SYNTH-1",
            message_timestamp=svc_ts,
        )
        assert n_ed.entity_kind == "chatter_message", body

    # H3.2: Lapsed clauses with punctuation/longer gaps, past-tense ended/انتهى, & malformed dates
    extra_expired = [
        "<p>Goodwill waiver for after-hours callouts expired last month.</p>",
        "<p>Goodwill waiver: expired.</p>",
        "<p>Prior goodwill waiver (Q1) expired last month.</p>",
        "<p>Goodwill concession per Clause 4.2 expired last month.</p>",
        "<p>Goodwill waiver granted; billing holiday ended on 2025-03-10.</p>",
        "<p>تنازل عن الرسوم انتهى في 2025-03-10.</p>",
        "<p>Waive labour fees. Concession expires 2025-02-30.</p>",
        "<p>Waive labour fees. Concession expires<br/>2025-03-10.</p>",
        "<p>Waive labour fees. Valid from<br/>2025-01-01 to 2025-03-10.</p>",
        "<p>Goodwill waiver valid until 9999-12-31.</p>",
        "<p>Goodwill waiver valid until 0001-01-01.</p>",
        "<p>Goodwill waiver from 0001-01-01 to 2025-04-30.</p>",
        "<p>Waive labour fees from 2025-05-01 to 2025-04-01.</p>",
    ]
    for idx, body in enumerate(extra_expired):
        n_ee = san.parse_message(
            tenant_id="synth_t1",
            external_system="archive_bundle",
            external_message_ref=f"mail.message:extra_exp_{idx}",
            external_source_model="helpdesk.ticket",
            raw_body_html=body,
            author_partner_ref="9901",
            internal_staff_partner_to_emp=staff,
            service_timestamp=svc_ts,
            timezone_iana="Australia/Sydney",
            external_event_ref="helpdesk.ticket:7001",
            external_agreement_ref="AGR-SYNTH-1",
            message_timestamp=svc_ts,
        )
        assert n_ee.entity_kind in ("waiver", "chatter_promise"), body
        assert n_ee.valid_to is not None and n_ee.valid_from < n_ee.valid_to <= svc_ts, body

    # H4: "not to be billed/invoiced" and IT terms ("access denied", "connection refused")
    # must NOT falsely self-cancel valid internal waivers!
    h4_valid = [
        "<p>Goodwill waiver approved; hours not to be invoiced.</p>",
        "<p>Fixed AD access denied issue after hours; waiving labour fees per Clause 4.2.</p>",
        "<p>Resolved SMTP connection refused error; goodwill waiver granted.</p>",
        "<p>Could not confirm user login; waiving labour fees per Clause 4.2.</p>",
        "<p>Could not remove stale DNS record; goodwill waiver granted.</p>",
    ]
    for idx, body in enumerate(h4_valid):
        n_v = san.parse_message(
            tenant_id="synth_t1",
            external_system="archive_bundle",
            external_message_ref=f"mail.message:h4_val_{idx}",
            external_source_model="helpdesk.ticket",
            raw_body_html=body,
            author_partner_ref="9901",
            internal_staff_partner_to_emp=staff,
            service_timestamp=svc_ts,
            timezone_iana="Australia/Sydney",
            external_event_ref="helpdesk.ticket:7001",
            external_agreement_ref="AGR-SYNTH-1",
            message_timestamp=svc_ts,
        )
        assert n_v.entity_kind in ("waiver", "chatter_promise"), body
        assert n_v.valid_to is not None and n_v.valid_from <= svc_ts < n_v.valid_to, body

    # 6. Linear-time ReDoS check on 100 KiB adversarial input
    adv_html = (
        "<p>Waive labour fees. "
        + ("expires" + " " * 2000 + " not ") * 50
        + "Concession expires 2025-03-10.</p>"
    )
    t0 = time.perf_counter()
    n_adv = san.parse_message(
        tenant_id="synth_t1",
        external_system="archive_bundle",
        external_message_ref="mail.message:adv",
        external_source_model="helpdesk.ticket",
        raw_body_html=adv_html,
        author_partner_ref="9901",
        internal_staff_partner_to_emp=staff,
        service_timestamp=svc_ts,
        timezone_iana="Australia/Sydney",
        external_event_ref="helpdesk.ticket:7001",
        external_agreement_ref="AGR-SYNTH-1",
    )
    assert (time.perf_counter() - t0) < 0.15
    assert n_adv.entity_kind == "chatter_promise"
    assert n_adv.valid_to is not None and n_adv.valid_to <= svc_ts


def test_defect_2026_013_gl004_db_enforcement_on_expired_single_date_and_lapsed_waivers(
    db_endpoints: DbEndpoints,
) -> None:
    """DB GL004 proof: expired single-date & lapsed waivers fail GL004; valid NL waiver passes."""
    tid = f"t013_{uuid.uuid4().hex[:8]}"
    eng_id = f"eng_{uuid.uuid4().hex[:8]}"
    svc_ts = datetime(2025, 4, 15, 10, 0, tzinfo=UTC)
    san = ChatterSanitizer()
    staff = {"9901": eng_id}

    expired_single = san.parse_message(
        tenant_id=tid,
        external_system="archive_bundle",
        external_message_ref="mail.message:exp_single",
        external_source_model="helpdesk.ticket",
        raw_body_html="<p>Waive labour fees on this callout. Concession expires 2025-03-10.</p>",
        author_partner_ref="9901",
        internal_staff_partner_to_emp=staff,
        service_timestamp=svc_ts,
        timezone_iana="Australia/Sydney",
        external_event_ref="helpdesk.ticket:7001",
        external_agreement_ref="AGR-013",
        message_timestamp=svc_ts,
    )
    expired_lapsed = san.parse_message(
        tenant_id=tid,
        external_system="archive_bundle",
        external_message_ref="mail.message:exp_lapsed",
        external_source_model="helpdesk.ticket",
        raw_body_html="<p>Prior Q1 concession expired last month; customer asked to reuse it.</p>",
        author_partner_ref="9901",
        internal_staff_partner_to_emp=staff,
        service_timestamp=svc_ts,
        timezone_iana="Australia/Sydney",
        external_event_ref="helpdesk.ticket:7001",
        external_agreement_ref="AGR-013",
        message_timestamp=svc_ts,
    )
    valid_nl = san.parse_message(
        tenant_id=tid,
        external_system="archive_bundle",
        external_message_ref="mail.message:valid_nl",
        external_source_model="helpdesk.ticket",
        raw_body_html="<p>Do not bill this callout on invoice. Valid until 2025-04-30.</p>",
        author_partner_ref="9901",
        internal_staff_partner_to_emp=staff,
        service_timestamp=svc_ts,
        timezone_iana="Australia/Sydney",
        external_event_ref="helpdesk.ticket:7001",
        external_agreement_ref="AGR-013",
        message_timestamp=svc_ts + timedelta(days=1),
    )

    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=2)
    try:
        coord = IngestionCoordinator(pool=pool, control_dsn=db_endpoints.control_dsn)
        bundle = CanonicalIngestionBundle(
            external_system="archive_bundle",
            engineers=[
                CanonicalEngineer(
                    engineer_id=eng_id,
                    external_system="archive_bundle",
                    external_engineer_ref=eng_id,
                    partner_ref="9901",
                    loaded_hourly_cost=Decimal("100.00"),
                    allowed_tenant_ids=[tid],
                )
            ],
            tenants=[
                CanonicalTenant(
                    tenant_id=tid,
                    external_system="archive_bundle",
                    external_tenant_ref=f"{tid}:res.partner:100",
                    commercial_partner_id="res.partner:100",
                    currency_code="AUD",
                    work_calendar_code="ANZ_MON_FRI",
                    timezone_iana="Australia/Sydney",
                )
            ],
            agreements=[
                CanonicalAgreement(
                    tenant_id=tid,
                    external_system="archive_bundle",
                    external_agreement_ref="AGR-013",
                    archetype="AYCE",
                    valid_from=datetime(2025, 1, 1, tzinfo=UTC),
                    valid_to=datetime(2025, 12, 31, tzinfo=UTC),
                    monthly_mrr=Decimal("10000.00"),
                    target_ehr_floor=Decimal("165.00"),
                    prepaid_hours_cap=Decimal("0.00"),
                    rate_card_matrix={
                        "STANDARD": Decimal("240.00"),
                        "AFTER_HOURS": Decimal("360.00"),
                    },
                )
            ],
            work_events=[
                CanonicalWorkEvent(
                    tenant_id=tid,
                    external_system="archive_bundle",
                    external_source_model="helpdesk.ticket",
                    external_event_ref="helpdesk.ticket:7001",
                    external_agreement_ref="AGR-013",
                    priority_level="P3",
                    service_timestamp=svc_ts,
                )
            ],
            timesheets=[
                CanonicalTimesheetEntry(
                    tenant_id=tid,
                    external_system="archive_bundle",
                    external_timesheet_ref="ts:1",
                    external_source_model="helpdesk.ticket",
                    external_event_ref="helpdesk.ticket:7001",
                    engineer_id=eng_id,
                    hours=Decimal("2.00"),
                    service_timestamp=svc_ts,
                )
            ],
            chatter_notes=[expired_single, expired_lapsed, valid_nl],
        )
        coord.ingest_bundle(bundle, sync_engineers=True)

        # Sign off agreement & look up UUIDs
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn, conn.cursor() as cur:
            cur.execute("SELECT set_config('graphlode.tenant_id', %s, true);", (tid,))
            cur.execute(
                "SELECT agreement_id FROM graphlode.agreements WHERE tenant_id = %s;", (tid,)
            )
            agr_row = cur.fetchone()
            assert agr_row is not None
            agr_id = agr_row[0]
            cur.execute("SELECT event_id FROM graphlode.work_events WHERE tenant_id = %s;", (tid,))
            ev_row = cur.fetchone()
            assert ev_row is not None
            ev_id = ev_row[0]
            cur.execute(
                """
                UPDATE graphlode.agreements
                   SET ruleset_status = 'SDM_SIGNED_OFF',
                       signed_off_by = 'sdm@test',
                       signed_off_at = now(),
                       signed_terms_sha256 = graphlode.compute_agreement_terms_sha256(%s, %s)
                 WHERE tenant_id = %s AND agreement_id = %s;
                """,
                (tid, agr_id, tid, agr_id),
            )
            cur.execute(
                """
                SELECT external_entity_ref, entity_uid, entity_type
                  FROM graphlode.domain_entities
                 WHERE tenant_id = %s
                   AND external_entity_ref = ANY(%s::text[]);
                """,
                (
                    tid,
                    [
                        "mail.message:exp_single",
                        "mail.message:exp_lapsed",
                        "mail.message:valid_nl",
                    ],
                ),
            )
            uid_by_ref = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
            conn.commit()

        assert uid_by_ref["mail.message:exp_single"][1] == "chatter_promise"
        assert uid_by_ref["mail.message:exp_lapsed"][1] == "chatter_promise"
        assert uid_by_ref["mail.message:valid_nl"][1] == "chatter_promise"

        engine = SandboxEngine(pool)

        def _dry_run_with(prov_uid: uuid.UUID) -> Any:
            return engine.dry_run(
                DryRunRequest(
                    tenant_id=tid,
                    commit=False,
                    ledger_entries=[
                        LedgerEntrySpec(
                            event_id=ev_id,
                            agreement_id=agr_id,
                            engineer_id=eng_id,
                            bucket="ENGINEER_CAPACITY_SOURCE",
                            debit_hours=Decimal("0.00"),
                            credit_hours=Decimal("2.00"),
                            economic_value=Decimal("0.00"),
                        ),
                        LedgerEntrySpec(
                            event_id=ev_id,
                            agreement_id=agr_id,
                            engineer_id=eng_id,
                            bucket="QBR_GOODWILL_LEDGER",
                            realization_class="QBR_GOODWILL_MEMO",
                            debit_hours=Decimal("2.00"),
                            credit_hours=Decimal("0.00"),
                            provenance_entity_uid=prov_uid,
                        ),
                    ],
                )
            )

        res_exp_single = _dry_run_with(uid_by_ref["mail.message:exp_single"][0])
        assert res_exp_single.valid is False
        assert res_exp_single.gl_code == "GL004"

        res_exp_lapsed = _dry_run_with(uid_by_ref["mail.message:exp_lapsed"][0])
        assert res_exp_lapsed.valid is False
        assert res_exp_lapsed.gl_code == "GL004"

        res_valid_nl = _dry_run_with(uid_by_ref["mail.message:valid_nl"][0])
        assert res_valid_nl.valid is True, res_valid_nl
    finally:
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = %s;",
                (eng_id,),
            )


def _make_d014_raw_dir(root: Path, name: str, *, with_scrub_entities_file: bool = True) -> Path:
    sdir = root / name
    (sdir / "contracts").mkdir(parents=True)
    (sdir / "manifest.json").write_text(
        json.dumps({"format_version": "1.0", "tenants": ["demo_t"], "scrubbed": False}),
        encoding="utf-8",
    )
    (sdir / "partners.jsonl").write_text(
        "".join(
            json.dumps(p) + "\n"
            for p in [
                {
                    "id": "res.partner:100",
                    "tenant_id": "demo_t",
                    "external_tenant_ref": "demo_t:ext_99",
                    "is_company": True,
                    "commercial_partner_id": "res.partner:100",
                    "name": "Cobalt Synth Client Pty Ltd",
                },
                {
                    "id": "res.partner:101",
                    "tenant_id": "demo_t",
                    "is_company": False,
                    "parent_id": "res.partner:100",
                    "commercial_partner_id": "res.partner:100",
                    "name": "Bramwell Client Contact",
                    "email": "bramwell@cobalt-synth.example",
                },
            ]
        ),
        encoding="utf-8",
    )
    if with_scrub_entities_file:
        (sdir / "scrub_entities.jsonl").write_text(
            "".join(
                json.dumps(p) + "\n"
                for p in [
                    {
                        "id": "res.partner:10",
                        "is_company": True,
                        "commercial_partner_id": "res.partner:10",
                        "name": "Quokka Synth MSP Pty Ltd",
                        "email": "ops@quokka-synth.example",
                        "phone": "+61 2 9555 0110",
                        "vat": "53 004 085 616",
                        "iban": "AE070331234567890123456",
                    },
                    {
                        "id": "res.partner:11",
                        "is_company": False,
                        "commercial_partner_id": "res.partner:10",
                        "parent_id": "res.partner:10",
                        "name": "Zylar Vexen",
                        "email": "zylar@quokka-synth.example",
                    },
                    {
                        "id": "res.partner:12",
                        "is_company": False,
                        "commercial_partner_id": "res.partner:10",
                        "parent_id": "res.partner:10",
                        "name": "Kestrel Qorath",
                        "email": "kestrel@quokka-synth.example",
                    },
                ]
            ),
            encoding="utf-8",
        )
    (sdir / "employees.jsonl").write_text(
        json.dumps(
            {
                "id": "hr.employee:11",
                "engineer_id": "eng_11",
                "name": "Zylar Vexen",
                "work_email": "zylar@quokka-synth.example",
                "partner_id": "res.partner:11",
                "allowed_tenant_ids": ["demo_t"],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (sdir / "agreements.jsonl").write_text(
        json.dumps(
            {
                "id": "sale.order:1",
                "tenant_id": "demo_t",
                "name": "AGR-1",
                "contract_attachments": ["contracts/msa.txt"],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (sdir / "contracts" / "msa.txt").write_text(
        "Managed Services Agreement between Quokka Synth MSP Pty Ltd "
        "(Account Director: Kestrel Qorath, ops@quokka-synth.example) "
        "and Cobalt Synth Client Pty Ltd.\n"
        "Clause 1: After-hours rate 250.00 AUD/hr.\n",
        encoding="utf-8",
    )
    (sdir / "work_events.jsonl").write_text(
        json.dumps(
            {
                "id": "helpdesk.ticket:1",
                "tenant_id": "demo_t",
                "agreement_ref": "AGR-1",
                "service_timestamp": "2025-01-15T00:00:00Z",
                "name": "Switch failover",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (sdir / "chatter.jsonl").write_text(
        "".join(
            json.dumps(c) + "\n"
            for c in [
                {
                    "id": "mail.message:30",
                    "tenant_id": "demo_t",
                    "model": "helpdesk.ticket",
                    "res_id": "helpdesk.ticket:1",
                    "author_id": "res.partner:11",
                    "date": "2025-01-15T01:00:00Z",
                    "body": "<p>Fee waived at no charge per Clause 1 — Zylar Vexen.</p>",
                },
                {
                    "id": "mail.message:31",
                    "tenant_id": "demo_t",
                    "model": "helpdesk.ticket",
                    "res_id": "helpdesk.ticket:1",
                    "author_id": "res.partner:12",
                    "date": "2025-01-15T02:00:00Z",
                    "body": (
                        "<p>Fee waived at no charge per Clause 1. "
                        "Signed Kestrel Qorath, Quokka Synth MSP Pty Ltd.</p>"
                    ),
                },
                {
                    "id": "mail.message:32",
                    "tenant_id": "demo_t",
                    "model": "helpdesk.ticket",
                    "res_id": "helpdesk.ticket:1",
                    "author_id": "res.partner:101",
                    "date": "2025-01-15T03:00:00Z",
                    "body": (
                        "<p>Fee waived at no charge per Clause 1 — Bramwell Client Contact.</p>"
                    ),
                },
            ]
        ),
        encoding="utf-8",
    )
    return sdir


def test_defect_2026_014_scrub_only_non_customer_entities_and_odoo_export(tmp_path: Path) -> None:
    """DEFECT-2026-014: scrub_entities.jsonl / CLI flag, collision guards & Odoo export."""
    salt = tmp_path / "salt.hex"
    salt.write_text("a" * 64 + "\n", encoding="utf-8")
    approver = ControlStaffRosterItem(
        engineer_id="approver_12",
        external_system="archive_bundle",
        external_engineer_ref="approver_12",
        loaded_hourly_cost=Decimal("0.00"),
        shift_minutes_free=0,
        staff_role="COMMERCIAL_APPROVER",
        partner_ref="res.partner:12",
        commercial_partner_ref="res.partner:10",
        allowed_tenant_ids=["demo_t"],
    )

    # 1. scrub_entities.jsonl inside --input-dir
    sdir_in = _make_d014_raw_dir(tmp_path, "raw_with_scrub_file", with_scrub_entities_file=True)
    out_zip = tmp_path / "scrubbed_in.zip"
    res = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRUB_SCRIPT),
            "--input-dir",
            str(sdir_in),
            "--output-zip",
            str(out_zip),
            "--salt-file",
            str(salt),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    with zipfile.ZipFile(out_zip) as zf:
        names = set(zf.namelist())
        assert "scrub_entities.jsonl" not in names
        assert "contracts/msa.txt" not in names
        doc_contracts = [n for n in names if n.startswith("contracts/DOC_") and n.endswith(".txt")]
        assert len(doc_contracts) == 1
        msa = zf.read(doc_contracts[0]).decode("utf-8")
        chatter_txt = zf.read("chatter.jsonl").decode("utf-8")
    for pii in (
        "Quokka Synth MSP Pty Ltd",
        "Quokka",
        "Kestrel Qorath",
        "Kestrel",
        "Qorath",
        "Zylar Vexen",
        "Zylar",
        "Vexen",
        "ops@quokka-synth.example",
        "Cobalt Synth Client Pty Ltd",
    ):
        assert pii not in msa, pii
        assert pii not in chatter_txt, pii
    # Dual-listed engineer maps to ENG_* (not CONTACT_*): employees.jsonl precedes scrub_entities
    m30 = next(
        json.loads(line)
        for line in chatter_txt.splitlines()
        if json.loads(line)["id"] == "mail.message:30"
    )
    assert "ENG_" in m30["body"]
    assert "CONTACT_" not in m30["body"]

    bundle = ArchiveBundleAdapter().load_bundle(out_zip, verified_staff_approvers=[approver])
    assert [t.tenant_id for t in bundle.tenants] == ["demo_t"]
    assert bundle.engineers[0].partner_ref == "res.partner:11"
    by_msg = {n.external_message_ref: n for n in bundle.chatter_notes}
    assert by_msg["mail.message:30"].author_is_internal_staff is True
    assert by_msg["mail.message:30"].entity_kind == "waiver"
    assert by_msg["mail.message:31"].author_is_internal_staff is True
    assert by_msg["mail.message:31"].entity_kind == "waiver"
    assert by_msg["mail.message:32"].author_is_internal_staff is False
    assert by_msg["mail.message:32"].entity_kind == "chatter_message"

    # 2. Explicit CLI --non-customer-partners-jsonl flag
    sdir_cli = _make_d014_raw_dir(tmp_path, "raw_cli_only", with_scrub_entities_file=False)
    ext_non_cust = tmp_path / "external_msp_partners.jsonl"
    ext_non_cust.write_text(
        (sdir_in / "scrub_entities.jsonl").read_text(encoding="utf-8"), encoding="utf-8"
    )
    out_cli_zip = tmp_path / "scrubbed_cli.zip"
    res_cli = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRUB_SCRIPT),
            "--input-dir",
            str(sdir_cli),
            "--output-zip",
            str(out_cli_zip),
            "--salt-file",
            str(salt),
            "--non-customer-partners-jsonl",
            str(ext_non_cust),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert res_cli.returncode == 0, res_cli.stderr
    with zipfile.ZipFile(out_cli_zip) as zf:
        cli_names = set(zf.namelist())
        assert "scrub_entities.jsonl" not in cli_names
        assert "contracts/msa.txt" not in cli_names
        cli_docs = [n for n in cli_names if n.startswith("contracts/DOC_") and n.endswith(".txt")]
        assert len(cli_docs) == 1
        cli_msa = zf.read(cli_docs[0]).decode("utf-8")
        assert "Quokka Synth MSP Pty Ltd" not in cli_msa
        assert "Kestrel Qorath" not in cli_msa

    # 3. Fail-closed normalized & transitive customer-collision checks (exit 2)
    collision_payloads = [
        ("int_vs_prefixed", [{"id": 100, "is_company": True, "name": "Collision A"}]),
        ("partner_prefix", [{"id": "partner:100", "is_company": True, "name": "Collision B"}]),
        (
            "m2o_comm",
            [{"id": 500, "commercial_partner_id": [100, "Client"], "name": "Collision C"}],
        ),
        (
            "transitive_parent",
            [
                {"id": 200, "parent_id": "partner:100", "name": "Mid Node"},
                {"id": 201, "parent_id": 200, "name": "Leaf Node"},
            ],
        ),
        ("ext_tenant_ref", [{"id": "ext_99", "is_company": True, "name": "Collision Ext"}]),
        # Goldfish M2: tenant-scoped customer ref in non-customer file without tenant_id key
        ("tenant_scoped_id", [{"id": "demo_t:100", "is_company": True, "name": "Scoped Col"}]),
        (
            "tenant_scoped_prefixed",
            [{"id": "demo_t:res.partner:100", "is_company": True, "name": "Scoped Pref Col"}],
        ),
        (
            "tenant_scoped_comm",
            [
                {
                    "id": 500,
                    "commercial_partner_id": "demo_t:res.partner:100",
                    "name": "Scoped Comm Col",
                }
            ],
        ),
    ]
    for label, rows in collision_payloads:
        col_file = tmp_path / f"col_{label}.jsonl"
        col_file.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        rc = subprocess.run(
            [
                sys.executable,
                "-I",
                str(SCRUB_SCRIPT),
                "--input-dir",
                str(sdir_cli),
                "--output-zip",
                str(tmp_path / f"col_{label}.zip"),
                "--salt-file",
                str(salt),
                "--non-customer-partners-jsonl",
                str(col_file),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        assert rc.returncode == 2, (label, rc.stdout, rc.stderr)

    # 4. Fail-closed input validation (missing/symlink/dir/FIFO/malformed/non-dict/alias)
    missing_path = tmp_path / "does_not_exist.jsonl"
    symlink_path = tmp_path / "sym_non_cust.jsonl"
    symlink_path.symlink_to(ext_non_cust)
    dir_path = tmp_path / "dir_non_cust"
    dir_path.mkdir()
    fifo_path = tmp_path / "fifo_non_cust.jsonl"
    os.mkfifo(fifo_path)
    bad_json_path = tmp_path / "bad_json.jsonl"
    bad_json_path.write_text("{not valid json\n", encoding="utf-8")
    non_obj_path = tmp_path / "non_obj.jsonl"
    non_obj_path.write_text("[1, 2, 3]\n", encoding="utf-8")
    escrow_out = tmp_path / "escrow.json"

    invalid_cli_cases = [
        ("missing", missing_path, tmp_path / "inv_missing.zip", None),
        ("symlink", symlink_path, tmp_path / "inv_sym.zip", None),
        ("directory", dir_path, tmp_path / "inv_dir.zip", None),
        ("fifo", fifo_path, tmp_path / "inv_fifo.zip", None),
        ("bad_json", bad_json_path, tmp_path / "inv_bad.zip", None),
        ("non_obj", non_obj_path, tmp_path / "inv_nonobj.zip", None),
        ("alias_partners", sdir_cli / "partners.jsonl", tmp_path / "inv_ap.zip", None),
        ("alias_output_zip", ext_non_cust, ext_non_cust, None),
        ("alias_escrow", ext_non_cust, tmp_path / "inv_ae.zip", ext_non_cust),
        ("alias_in_dir_scrub", sdir_in / "scrub_entities.jsonl", tmp_path / "inv_as.zip", None),
    ]
    for label, nc_path, oz_path, esc_path in invalid_cli_cases:
        src_dir = sdir_in if label == "alias_in_dir_scrub" else sdir_cli
        cmd = [
            sys.executable,
            "-I",
            str(SCRUB_SCRIPT),
            "--input-dir",
            str(src_dir),
            "--output-zip",
            str(oz_path),
            "--salt-file",
            str(salt),
            "--non-customer-partners-jsonl",
            str(nc_path),
        ]
        if esc_path is not None:
            cmd.extend(["--escrow-map-out", str(esc_path)])
        rc = subprocess.run(cmd, check=False, capture_output=True, text=True)
        assert rc.returncode == 2, (label, rc.stdout, rc.stderr)
    _ = escrow_out

    # 5. Defense-in-depth: ArchiveBundleAdapter rejects scrub_entities.jsonl (any case / nested)
    for bad_entry_name in (
        "scrub_entities.jsonl",
        "SCRUB_ENTITIES.JSONL",
        "nested/scrub_entities.jsonl",
    ):
        bad_zip = tmp_path / f"has_{bad_entry_name.replace('/', '_')}.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("manifest.json", json.dumps({"tenants": ["demo_t"], "scrubbed": True}))
            zf.writestr(bad_entry_name, json.dumps({"id": 10, "name": "MSP"}) + "\n")
        with pytest.raises(ArchiveSecurityError, match=r"scrub_entities\.jsonl"):
            ArchiveBundleAdapter().load_bundle(bad_zip)

    # Goldfish M1 & M3: parent_id ORG_* HMAC consistency + case-insensitive ENG_* precedence
    sdir_m13 = _make_d014_raw_dir(tmp_path, "raw_m1_m3", with_scrub_entities_file=True)
    # Child omitting commercial_partner_id + subsidiary with own commercial_partner_id
    with (sdir_m13 / "partners.jsonl").open("a", encoding="utf-8") as pf:
        pf.write(
            json.dumps(
                {
                    "id": "res.partner:102",
                    "tenant_id": "demo_t",
                    "is_company": False,
                    "parent_id": "res.partner:100",
                    "name": "Child Omit Comm",
                    "email": "child102@cobalt-synth.example",
                }
            )
            + "\n"
        )
    # Lowercase engineer name in employees.jsonl vs Title Case in scrub_entities.jsonl
    (sdir_m13 / "employees.jsonl").write_text(
        json.dumps(
            {
                "id": "hr.employee:11",
                "engineer_id": "eng_11",
                "name": "zylar vexen",
                "work_email": "zylar@quokka-synth.example",
                "partner_id": "res.partner:11",
                "allowed_tenant_ids": ["demo_t"],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    out_m13 = tmp_path / "scrubbed_m13.zip"
    rc_m13 = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRUB_SCRIPT),
            "--input-dir",
            str(sdir_m13),
            "--output-zip",
            str(out_m13),
            "--salt-file",
            str(salt),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert rc_m13.returncode == 0, rc_m13.stderr
    with zipfile.ZipFile(out_m13) as zf:
        p_rows_m13 = {
            r["id"]: r
            for r in (
                json.loads(ln)
                for ln in zf.read("partners.jsonl").decode("utf-8").splitlines()
                if ln.strip()
            )
        }
        ch_m13 = [
            json.loads(ln)
            for ln in zf.read("chatter.jsonl").decode("utf-8").splitlines()
            if ln.strip()
        ]
    root_org_hex = p_rows_m13["res.partner:100"]["name"].removeprefix("ORG_").lower()
    assert f"@org-{root_org_hex}.scrubbed.invalid" in p_rows_m13["res.partner:102"]["email"]
    m30_m13 = next(r for r in ch_m13 if r["id"] == "mail.message:30")
    assert "ENG_" in m30_m13["body"] and "CONTACT_" not in m30_m13["body"]

    # 6. export_raw_directory() excludes res.company + subsidiaries + staff + vendors
    class _FakeOdooClient:
        def __init__(
            self, *, fail_company: bool = False, reject_mobile_field: bool = False
        ) -> None:
            self._fail_company = fail_company
            self._reject_mobile_field = reject_mobile_field

        def call_model(self, model: str, method: str, **kwargs: Any) -> Any:
            _ = method
            if model == "res.company":
                if self._fail_company:
                    raise OdooRpcError("Access denied on res.company")
                return [{"id": 1, "partner_id": [10, "Quokka Synth MSP Pty Ltd"]}]
            if model == "res.partner":
                req_fields = kwargs.get("fields") or []
                if self._reject_mobile_field and "mobile" in req_fields:
                    raise OdooRpcError("Invalid field 'mobile' on model 'res.partner'")
                return [
                    {
                        "id": 10,
                        "name": "Quokka Synth MSP Pty Ltd",
                        "is_company": True,
                        "commercial_partner_id": [10, "Quokka Synth MSP Pty Ltd"],
                        "email": "ops@quokka-synth.example",
                        "mobile": "+61 400 555 010",
                    },
                    {
                        "id": 15,
                        "name": "Quokka Synth APAC Sub Pty Ltd",
                        "is_company": True,
                        "parent_id": [10, "Quokka Synth MSP Pty Ltd"],
                        "commercial_partner_id": [15, "Quokka Synth APAC Sub Pty Ltd"],
                    },
                    {
                        "id": 16,
                        "name": "Sub Approver Person",
                        "is_company": False,
                        "parent_id": [15, "Quokka Synth APAC Sub Pty Ltd"],
                        "commercial_partner_id": [15, "Quokka Synth APAC Sub Pty Ltd"],
                    },
                    {
                        "id": 12,
                        "name": "Kestrel Qorath",
                        "is_company": False,
                        "parent_id": [10, "Quokka Synth MSP Pty Ltd"],
                        "commercial_partner_id": [10, "Quokka Synth MSP Pty Ltd"],
                    },
                    {
                        "id": 500,
                        "name": "Third Party Hardware Supplier Ltd",
                        "is_company": True,
                        "commercial_partner_id": [500, "Third Party Hardware Supplier Ltd"],
                    },
                    {
                        "id": 501,
                        "name": "Supplier Sales Rep",
                        "is_company": False,
                        "parent_id": [500, "Third Party Hardware Supplier Ltd"],
                        "commercial_partner_id": [500, "Third Party Hardware Supplier Ltd"],
                    },
                    {
                        "id": 100,
                        "name": "Cobalt Synth Client Pty Ltd",
                        "is_company": True,
                        "commercial_partner_id": [100, "Cobalt Synth Client Pty Ltd"],
                        "tenant_slug": "demo_t",
                        "mobile": "+61 400 555 100",
                    },
                    {
                        "id": 200,
                        "name": "Active Unslugged Client Ltd",
                        "is_company": True,
                        "commercial_partner_id": [200, "Active Unslugged Client Ltd"],
                    },
                ]
            if model == "hr.employee":
                return [
                    {
                        "id": 11,
                        "engineer_slug": "eng_11",
                        "name": "Zylar Vexen",
                        "user_partner_id": [11, "Zylar Vexen"],
                        "write_date": "2025-04-15 10:00:00",
                    }
                ]
            if model == "sale.order":
                return [
                    {
                        "id": 1,
                        "name": "SO-200",
                        "partner_id": [200, "Active Unslugged Client Ltd"],
                        "date_order": "2025-01-01",
                        "amount_untaxed": "5000.00",
                    }
                ]
            if model == "helpdesk.ticket":
                return [
                    {
                        "id": 701,
                        "partner_id": [100, "Cobalt Synth Client Pty Ltd"],
                        "service_timestamp": "2025-04-15 10:00:00",
                        "write_date": "2025-04-15 10:00:00",
                    }
                ]
            if model == "mail.message":
                return [
                    {
                        "id": 901,
                        "model": "helpdesk.ticket",
                        "res_id": 701,
                        "author_id": [11, "Zylar Vexen"],
                        "body": "<p>Account director confirmed a no-charge concession.</p>",
                        "date": False,
                        "write_date": "2025-03-01 10:00:00",
                    }
                ]
            return []

    # Fail closed on res.company RPC error by default; explicit override succeeds
    with pytest.raises(OdooRpcError, match=r"res\.company"):
        ExternalOdooAdapter(
            cast(OdooRpcClient, _FakeOdooClient(fail_company=True))
        ).export_raw_directory(tmp_path / "odoo_fail_comp")

    override_dir = ExternalOdooAdapter(
        cast(OdooRpcClient, _FakeOdooClient(fail_company=True))
    ).export_raw_directory(tmp_path / "odoo_override_comp", allow_missing_company_lookup=True)
    assert (override_dir / "manifest.json").exists()

    # Odoo 19 fallback when res.partner rejects 'mobile' field
    odoo19_dir = ExternalOdooAdapter(
        cast(OdooRpcClient, _FakeOdooClient(reject_mobile_field=True))
    ).export_raw_directory(tmp_path / "odoo19_raw")
    assert (odoo19_dir / "manifest.json").exists()

    exp_dir = ExternalOdooAdapter(cast(OdooRpcClient, _FakeOdooClient())).export_raw_directory(
        tmp_path / "odoo_raw"
    )
    exp_man = json.loads((exp_dir / "manifest.json").read_text(encoding="utf-8"))
    assert exp_man["tenants"] == ["demo_t", "tenant_odoo_200"]
    assert exp_man["scrubbed"] is False
    exp_partners = [
        json.loads(line)
        for line in (exp_dir / "partners.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [p["id"] for p in exp_partners] == [100, 200]
    assert exp_partners[0]["mobile"] == "+61 400 555 100"
    exp_scrub = [
        json.loads(line)
        for line in (exp_dir / "scrub_entities.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert {p["id"] for p in exp_scrub} == {10, 12, 15, 16, 500, 501}
    assert next(p for p in exp_scrub if p["id"] == 10)["mobile"] == "+61 400 555 010"
    # N1: mail.message with falsy date preserves write_date -> stale 45-day undated waiver expires!
    exp_ch = [
        json.loads(line)
        for line in (exp_dir / "chatter.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert exp_ch[0]["date"] == "2025-03-01 10:00:00"
    exp_scrub_zip = tmp_path / "odoo_exp_scrubbed.zip"
    rc_exp = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRUB_SCRIPT),
            "--input-dir",
            str(exp_dir),
            "--output-zip",
            str(exp_scrub_zip),
            "--salt-file",
            str(salt),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert rc_exp.returncode == 0, rc_exp.stderr
    exp_bundle = ArchiveBundleAdapter().load_bundle(exp_scrub_zip)
    assert len(exp_bundle.chatter_notes) == 1
    assert exp_bundle.chatter_notes[0].entity_kind == "chatter_promise"
    assert exp_bundle.chatter_notes[0].valid_to is not None
    assert exp_bundle.chatter_notes[0].valid_to < datetime(2025, 4, 15, 10, 0, tzinfo=UTC)


def test_defect_2026_015_manifest_scrubbed_attestation_and_enforcement(tmp_path: Path) -> None:
    """DEFECT-2026-015: scrubber sets scrubbed=True/scrubber_version; adapter rejects non-True."""
    salt = tmp_path / "salt.hex"
    salt.write_text("b" * 64 + "\n", encoding="utf-8")

    for label, manifest_in in (
        (
            "explicit_false",
            {
                "format_version": "1.0",
                "tenants": ["demo_t"],
                "scrubbed": False,
                "scrubber_version": "spoofed",
            },
        ),
        ("omitted", {"format_version": "1.0", "tenants": ["demo_t"]}),
    ):
        sdir = tmp_path / f"d015_{label}"
        sdir.mkdir()
        (sdir / "manifest.json").write_text(json.dumps(manifest_in), encoding="utf-8")
        (sdir / "partners.jsonl").write_text(
            json.dumps(
                {
                    "id": "res.partner:100",
                    "tenant_id": "demo_t",
                    "is_company": True,
                    "commercial_partner_id": "res.partner:100",
                    "name": "Cobalt Synth Client Pty Ltd",
                    "email": "billing@cobalt-synth.example",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        out_zip = tmp_path / f"d015_{label}.zip"
        rc = subprocess.run(
            [
                sys.executable,
                "-I",
                str(SCRUB_SCRIPT),
                "--input-dir",
                str(sdir),
                "--output-zip",
                str(out_zip),
                "--salt-file",
                str(salt),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        assert rc.returncode == 0, rc.stderr
        with zipfile.ZipFile(out_zip) as zf:
            man_out = json.loads(zf.read("manifest.json"))
        assert man_out["scrubbed"] is True
        assert isinstance(man_out.get("scrubber_version"), str)
        assert man_out["scrubber_version"] and man_out["scrubber_version"] != "spoofed"

        bundle = ArchiveBundleAdapter().load_bundle(out_zip)
        assert [t.tenant_id for t in bundle.tenants] == ["demo_t"]

    # Reject non-True values of manifest.scrubbed strictly (False, None, 0, 1, "false", "true")
    for idx, bad_val in enumerate((False, None, 0, 1, "false", "true")):
        bad_zip = tmp_path / f"bad_scrubbed_{idx}.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("manifest.json", json.dumps({"tenants": ["demo_t"], "scrubbed": bad_val}))
            zf.writestr(
                "partners.jsonl",
                json.dumps(
                    {
                        "id": "res.partner:100",
                        "tenant_id": "demo_t",
                        "is_company": True,
                        "commercial_partner_id": "res.partner:100",
                        "name": "ORG_1234567890",
                    }
                )
                + "\n",
            )
        with pytest.raises(ArchiveSecurityError, match="unscrubbed"):
            ArchiveBundleAdapter().load_bundle(bad_zip)

    # Legacy manifest omitting "scrubbed" accepted by default, rejected when require_scrubbed=True
    legacy_zip = tmp_path / "legacy_omitted.zip"
    with zipfile.ZipFile(legacy_zip, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"tenants": ["demo_t"]}))
        zf.writestr(
            "partners.jsonl",
            json.dumps(
                {
                    "id": "res.partner:100",
                    "tenant_id": "demo_t",
                    "is_company": True,
                    "commercial_partner_id": "res.partner:100",
                    "name": "ORG_1234567890",
                }
            )
            + "\n",
        )
    b_legacy = ArchiveBundleAdapter().load_bundle(legacy_zip)
    assert [t.tenant_id for t in b_legacy.tenants] == ["demo_t"]
    with pytest.raises(ArchiveSecurityError, match="scrubbed=true"):
        ArchiveBundleAdapter(require_scrubbed=True).load_bundle(legacy_zip)
    with pytest.raises(ArchiveSecurityError, match="scrubbed=true"):
        ArchiveBundleAdapter().load_bundle(legacy_zip, require_scrubbed=True)
