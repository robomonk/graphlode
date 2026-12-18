"""Failing-first Phase 3 tests for standalone stdlib scripts/graphlode_scrub.py."""

from __future__ import annotations

import ast
import importlib.util
import json
import stat
import subprocess
import sys
import zipfile
from pathlib import Path
from types import ModuleType

from hypothesis import given, settings
from hypothesis import strategies as st

from graphlode.adapters.msa_parser import (
    normalize_bilingual_text as parser_normalize_bilingual_text,
)
from tests.adapters.test_sync_cursors_parser_and_chatter import (
    build_bilingual_test_pdf,
    to_visual_arabic_phrase,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRUB_SCRIPT = REPO_ROOT / "scripts" / "graphlode_scrub.py"


def _load_scrubber_module() -> ModuleType:
    if not SCRUB_SCRIPT.exists():
        raise FileNotFoundError(f"Missing {SCRUB_SCRIPT}")
    spec = importlib.util.spec_from_file_location("graphlode_scrub", SCRUB_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["graphlode_scrub"] = mod
    spec.loader.exec_module(mod)
    return mod


def _seed_raw_export_dir(raw_dir: Path, *, include_pdf: bool = False) -> set[str]:
    """Create a synthetic raw export directory and return planted PII needles."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    contracts_dir = raw_dir / "contracts"
    contracts_dir.mkdir(parents=True, exist_ok=True)

    needles = {
        "Al-Futtaim & Co Financial Holdings PJSC",
        "Al-Futtaim & Co",
        "Al-Futtaim &amp; Co",
        "Faisal Al-Qahtani",
        "faisal.qahtani@alfuttaim-fin.sa",
        "Layla Al-Mansoor",
        "layla.mansoor@alfuttaim-sub.sa",
        "Tariq Al-Harbi",
        "tariq.harbi@msp-ops.sa",
        "unindexed.exec@shadow-corp.ae",
        "+966 50 987 6543",
        "050-123-4567",
        "0412 345 678",
        "51 824 753 556",
        "51 824 753 557",  # 1-digit ABN checksum typo MUST still scrub (IZO-03)
        "300123456700003",
        "٣٠٠٩٨٧٦٥٤٣٠٠٠٠٣",  # Arabic-Indic 15-digit VAT TRN
        "SA03 8000 0000 6080 1016 7519",
        "SA04 8000 0000 6080 1016 7519",  # 1-digit IBAN checksum typo MUST still scrub
    }

    (raw_dir / "employees.jsonl").write_text(
        json.dumps(
            {
                "id": 12,
                "engineer_id": "eng_sa_12",
                "name": "Tariq Al-Harbi",
                "email": "tariq.harbi@msp-ops.sa",
                "phone": "+966 50 987 6543",
                "partner_id": 9012,
                "hourly_cost": 115.0,
                "held_clearances": ["NCA_CLEARED"],
            }
        )
        + "\n",
        encoding="utf-8",
    )

    partners = [
        # Root commercial parent C = 500
        {
            "id": 500,
            "commercial_partner_id": 500,
            "parent_id": None,
            "is_company": True,
            "tenant_id": "tenant_sa_001",
            "name": "Al-Futtaim & Co Financial Holdings PJSC",
            "email": "billing@alfuttaim-fin.sa",
            "phone": "050-123-4567",
            "vat": "300123456700003",
            "iban": "SA03 8000 0000 6080 1016 7519",
            "currency_code": "SAR",
            "work_calendar_code": "KSA_SUN_THU",
            "timezone_iana": "Asia/Riyadh",
            "required_clearances": ["NCA_CLEARED"],
        },
        # Child subsidiary company under C = 500 -> MUST share identical ORG_<HEX>!
        {
            "id": 501,
            "commercial_partner_id": 500,
            "parent_id": 500,
            "is_company": True,
            "tenant_id": "tenant_sa_001",
            "name": "Support Pty Ltd",  # Short/stopword stem "Support" MUST NOT corrupt MSA text!
            "email": "ops@alfuttaim-sub.sa",
            "phone": "0412 345 678",
            "vat": "51 824 753 556",
            "iban": "",
            "currency_code": "SAR",
            "work_calendar_code": "KSA_SUN_THU",
            "timezone_iana": "Asia/Riyadh",
            "required_clearances": ["NCA_CLEARED"],
        },
        # Child contact person under C = 500 -> CONTACT_<HEX> + @org-<hex>.scrubbed.invalid
        {
            "id": 502,
            "commercial_partner_id": 500,
            "parent_id": 501,
            "is_company": False,
            "tenant_id": "tenant_sa_001",
            "name": "Faisal Al-Qahtani",
            "email": "faisal.qahtani@alfuttaim-fin.sa",
            "phone": "050-123-4567",
            "vat": "",
            "iban": "",
            "currency_code": "SAR",
            "work_calendar_code": "KSA_SUN_THU",
            "timezone_iana": "Asia/Riyadh",
            "required_clearances": [],
        },
        {
            "id": 503,
            "commercial_partner_id": 500,
            "parent_id": 500,
            "is_company": False,
            "tenant_id": "tenant_sa_001",
            "name": "Layla Al-Mansoor",
            "email": "layla.mansoor@alfuttaim-sub.sa",
            "phone": "",
            "vat": "",
            "iban": "",
            "currency_code": "SAR",
            "work_calendar_code": "KSA_SUN_THU",
            "timezone_iana": "Asia/Riyadh",
            "required_clearances": [],
        },
    ]
    (raw_dir / "partners.jsonl").write_text(
        "\n".join(json.dumps(p) for p in partners) + "\n",
        encoding="utf-8",
    )

    att_file = "contracts/msa_sa.pdf" if include_pdf else "contracts/msa_sa.txt"
    (raw_dir / "agreements.jsonl").write_text(
        json.dumps(
            {
                "id": 300,
                "tenant_id": "tenant_sa_001",
                "name": "AGR-SA-300",
                "archetype": "AYCE",
                "date_start": "2026-01-01",
                "date_end": "2026-12-31",
                "monthly_mrr": "15000.00",
                "target_ehr_floor": "185.00",
                "prepaid_hours_cap": "20.00",
                "rate_card_matrix": {"STANDARD": "250.00", "AFTER_HOURS": "375.00"},
                "contract_attachments": [att_file],
                "x_studio_account_note": (
                    "Escalation contact Layla Al-Mansoor or unindexed.exec@shadow-corp.ae "
                    "ABN typo 51 824 753 557 IBAN typo SA04 8000 0000 6080 1016 7519"
                ),
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (raw_dir / "work_events.jsonl").write_text(
        json.dumps(
            {
                "id": 401,
                "tenant_id": "tenant_sa_001",
                "source_model": "helpdesk.ticket",
                "agreement_ref": "AGR-SA-300",
                "priority_level": "P2",
                "service_timestamp": "2026-06-15T10:00:00Z",
                "authoritative_sla_due_at": "2026-06-15T14:00:00Z",
                "description": (
                    "Ticket opened by Faisal Al-Qahtani for Al-Futtaim & Co; "
                    "literal attacker sentinel __GL_KEEP_0__ and __GL_TOK_0__ present; "
                    "Arabic VAT ٣٠٠٩٨٧٦٥٤٣٠٠٠٠٣"
                ),
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (raw_dir / "timesheets.jsonl").write_text(
        json.dumps(
            {
                "id": 601,
                "tenant_id": "tenant_sa_001",
                "source_model": "helpdesk.ticket",
                "event_ref": "401",
                "employee_id": 12,
                "hours": "2.50",
                "service_timestamp": "2026-06-15T10:00:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (raw_dir / "chatter.jsonl").write_text(
        json.dumps(
            {
                "id": 901,
                "tenant_id": "tenant_sa_001",
                "model": "helpdesk.ticket",
                "res_id": "401",
                "agreement_ref": "AGR-SA-300",
                "author_id": 9012,
                "email_from": '"Tariq Al-Harbi" <tariq.harbi@msp-ops.sa>',
                "reply_to": "faisal.qahtani@alfuttaim-fin.sa",
                "record_name": "Al-Futtaim &amp; Co VPN Cutover",
                "subject": "Re: Al-Futtaim & Co migration",
                "body": (
                    "<p>Confirmed by Tariq Al-Harbi "
                    '(<a href="mailto:tariq.harbi@msp-ops.sa">mail</a>, '
                    '<a href="tel:+966509876543">call</a>): Clause 4.2 fee waived from '
                    "2026-06-01 to 2026-06-30 saving 350.00 SAR, 120.50 QAR, BHD 45.00, "
                    "KWD 80.00, 99.00 OMR, NZ$ 210.00, A$ 220.00, EUR 90.00, GBP 75.00.</p>"
                ),
                "date": "2026-06-15T10:15:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    vis_ar = (
        f"{to_visual_arabic_phrase('ترحيل المخطط خارج النطاق')} "
        f"4.2 {to_visual_arabic_phrase('البند')}"
    )
    clause_lines = [
        (
            "Clause 1.1 Included Coverage: Standard Support services "
            "for Al-Futtaim & Co Financial Holdings PJSC."
        ),
        (
            "Clause 3.1 Rate Card: STANDARD 250.00 SAR, AFTER_HOURS 375.00 SAR "
            "effective 2026-01-01 to 2026-12-31."
        ),
        vis_ar,
    ]
    if include_pdf:
        pdf_bytes = build_bilingual_test_pdf([clause_lines])
        (raw_dir / att_file).write_bytes(pdf_bytes)
    else:
        (raw_dir / att_file).write_text("\n".join(clause_lines) + "\n", encoding="utf-8")

    (raw_dir / "manifest.json").write_text(
        json.dumps(
            {
                "format_version": "1.0",
                "exported_at": "2026-06-16T00:00:00Z",
                "tenants": ["tenant_sa_001"],
                "contract_files": [att_file],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return needles


def test_graphlode_scrub_ast_zero_graphlode_imports_and_isolated_minus_i_subprocess(
    tmp_path: Path,
) -> None:
    assert SCRUB_SCRIPT.exists(), f"Expected {SCRUB_SCRIPT} to exist"
    source = SCRUB_SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(SCRUB_SCRIPT))

    stdlib_names = sys.stdlib_module_names
    # 1. Zero graphlode.* imports ANYWHERE in the AST; zero non-stdlib top-level imports
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_pkg = alias.name.split(".")[0]
                assert root_pkg != "graphlode", "graphlode.* import forbidden in graphlode_scrub.py"
        elif isinstance(node, ast.ImportFrom) and node.module:
            root_pkg = node.module.split(".")[0]
            assert root_pkg != "graphlode", "graphlode.* import forbidden in graphlode_scrub.py"

    for top_node in tree.body:
        if isinstance(top_node, ast.Import):
            for alias in top_node.names:
                root_pkg = alias.name.split(".")[0]
                assert root_pkg in stdlib_names, f"Non-stdlib top-level import: {alias.name}"
        elif isinstance(top_node, ast.ImportFrom) and top_node.module:
            root_pkg = top_node.module.split(".")[0]
            assert root_pkg in stdlib_names, f"Non-stdlib top-level from-import: {top_node.module}"

    # 2. python3 -I --help and full python3 -I directory-to-zip scrub execution
    help_proc = subprocess.run(
        [sys.executable, "-I", str(SCRUB_SCRIPT), "--help"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert help_proc.returncode == 0
    assert "--allow-pdf-text-convert" in help_proc.stdout

    raw_dir = tmp_path / "raw_txt"
    needles = _seed_raw_export_dir(raw_dir, include_pdf=False)
    out_zip = tmp_path / "scrubbed_isolated.zip"
    escrow_path = tmp_path / "escrow.json"

    run_proc = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRUB_SCRIPT),
            "--input-dir",
            str(raw_dir),
            "--output-zip",
            str(out_zip),
            "--escrow-map-out",
            str(escrow_path),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert run_proc.returncode == 0, run_proc.stderr
    assert out_zip.exists()
    assert escrow_path.exists()
    assert stat.S_IMODE(escrow_path.stat().st_mode) == 0o600

    with zipfile.ZipFile(out_zip, "r") as zf:
        for name in zf.namelist():
            text = zf.read(name).decode("utf-8")
            for needle in needles:
                assert needle not in text, f"Raw PII {needle!r} leaked in {name}"


@settings(max_examples=80, deadline=None)
@given(
    raw=st.text(
        alphabet=st.sampled_from(
            list(
                "Clause 4.2 SAR 350.00 2026-06-01 البند خارج النطاق "
                "\ufefb\ufe8d\ufe8f\ufe95\ufea5\ufec9\ufedd\ufee1\ufee5"
                "٠١٢٣٤٥٦٧٨٩۰۱۲۳\u0640\u202e\u202c()\n"
            )
        ),
        min_size=0,
        max_size=90,
    )
)
def test_hypothesis_scrubber_and_msa_parser_normalize_bilingual_text_parity(raw: str) -> None:
    scrub_mod = _load_scrubber_module()
    assert scrub_mod.normalize_bilingual_text(raw) == parser_normalize_bilingual_text(raw)


def test_graphlode_scrub_allowlist_fail_closed_pdf_rewrite_hierarchy_and_date_currency_fidelity(
    tmp_path: Path,
) -> None:
    scrub_mod = _load_scrubber_module()

    # 1. Fail-closed exit 2 on unexpected .docx file
    bad_docx_dir = tmp_path / "raw_docx"
    _seed_raw_export_dir(bad_docx_dir, include_pdf=False)
    (bad_docx_dir / "contracts" / "annex.docx").write_bytes(b"PK-fake-docx")
    no_zip_1 = tmp_path / "no1.zip"
    rc_docx = scrub_mod.main(["--input-dir", str(bad_docx_dir), "--output-zip", str(no_zip_1)])
    assert rc_docx == 2
    assert not no_zip_1.exists()

    # 2. Fail-closed exit 2 on raw .pdf without --allow-pdf-text-convert
    raw_pdf_dir = tmp_path / "raw_pdf"
    needles = _seed_raw_export_dir(raw_pdf_dir, include_pdf=True)
    no_zip_2 = tmp_path / "no2.zip"
    rc_pdf_blocked = scrub_mod.main(
        ["--input-dir", str(raw_pdf_dir), "--output-zip", str(no_zip_2)]
    )
    assert rc_pdf_blocked == 2
    assert not no_zip_2.exists()

    # 3. --allow-pdf-text-convert converts .pdf -> scrubbed .txt and rewrites refs
    salt_file = tmp_path / "salt.hex"
    salt_file.write_text("a1" * 32 + "\n", encoding="utf-8")
    ok_zip = tmp_path / "scrubbed_pdf.zip"
    rc_ok = scrub_mod.main(
        [
            "--input-dir",
            str(raw_pdf_dir),
            "--output-zip",
            str(ok_zip),
            "--salt-file",
            str(salt_file),
            "--allow-pdf-text-convert",
        ]
    )
    assert rc_ok == 0
    assert ok_zip.exists()

    with zipfile.ZipFile(ok_zip, "r") as zf:
        names = set(zf.namelist())
        assert "contracts/msa_sa.pdf" not in names
        assert "contracts/msa_sa.txt" not in names
        doc_contracts = [n for n in names if n.startswith("contracts/DOC_") and n.endswith(".txt")]
        assert len(doc_contracts) == 1
        doc_rel = doc_contracts[0]

        for entry_name in names:
            content = zf.read(entry_name).decode("utf-8")
            for needle in needles:
                assert needle not in content, f"Leaked {needle!r} in {entry_name}"

        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["contract_files"] == [doc_rel]

        agr_row = json.loads(zf.read("agreements.jsonl").decode("utf-8").strip())
        assert agr_row["contract_attachments"] == [doc_rel]
        assert agr_row["date_start"] == "2026-01-01"
        assert agr_row["date_end"] == "2026-12-31"
        assert agr_row["monthly_mrr"] == "15000.00"

        # Parent company (id=500) and child subsidiary company (id=501) share identical ORG_<HEX>
        partner_rows = [
            json.loads(line)
            for line in zf.read("partners.jsonl").decode("utf-8").splitlines()
            if line.strip()
        ]
        by_id = {p["id"]: p for p in partner_rows}
        org_tok = by_id[500]["name"]
        assert org_tok.startswith("ORG_")
        assert by_id[501]["name"] == org_tok
        assert by_id[502]["name"].startswith("CONTACT_")
        assert by_id[502]["name"] != by_id[503]["name"]
        assert by_id[502]["email"].endswith(".scrubbed.invalid")

        # Contract text preserved "Standard Support" (stopword stem guard!) and dates/amounts,
        # and mentions the exact same ORG_<HEX> token as partners.jsonl!
        msa_txt = zf.read(doc_rel).decode("utf-8")
        assert "Standard Support services" in msa_txt
        assert org_tok in msa_txt
        assert "250.00 SAR" in msa_txt
        assert "2026-01-01" in msa_txt
        assert "البند 4.2" in msa_txt

        # Chatter preserved waiver dates and all multi-currency amounts bit-for-bit
        chatter_row = json.loads(zf.read("chatter.jsonl").decode("utf-8").strip())
        body = chatter_row["body"]
        for preserved in (
            "2026-06-01",
            "2026-06-30",
            "350.00 SAR",
            "120.50 QAR",
            "BHD 45.00",
            "KWD 80.00",
            "99.00 OMR",
            "NZ$ 210.00",
            "A$ 220.00",
            "EUR 90.00",
            "GBP 75.00",
        ):
            assert preserved in body
        assert org_tok in chatter_row["record_name"]


def test_v0_1_1_defect_2026_002_zero_of_34_canaries_day1_x_studio_and_salt_hardening(
    tmp_path: Path,
) -> None:
    """Failing-first 34-canary suite, day-1 x_* preservation, REF_ joins, and salt guards."""
    import html as std_html
    import os
    import unicodedata
    import urllib.parse

    from graphlode.adapters.archive_bundle import ArchiveBundleAdapter
    from graphlode.adapters.msa_parser import BilingualMsaParser

    raw_dir = tmp_path / "raw_enclave_c"
    (raw_dir / "contracts").mkdir(parents=True, exist_ok=True)

    # 34 distinct synthetic canary classes (zero overlap with operational literals)
    canaries_34: list[tuple[str, str]] = [
        ("company_full", "Zephyrine Quokka Logistics Pty Ltd"),
        ("company_stem", "Zephyrine Quokka"),
        ("contact_full", "Thaddeus Wimbleton"),
        ("contact_surname", "Wimbleton"),
        ("structural_ref_name", "MSA-ThaddeusWimbleton-2026"),
        ("emp_full_uae", "Noura Al-Mansoori"),
        ("emp_landline_e164", "+971 4 312 8899"),
        ("au_landline_parens", "(02) 9555 0199"),
        ("au_landline_spaced", "02 9555 0188"),
        ("au_1300_service", "1300 655 506"),
        ("au_1800_service", "1800 441 992"),
        ("au_13_short", "13 24 68"),
        ("nz_landline", "(09) 355 0144"),
        ("nz_0800_service", "0800 772 991"),
        ("nz_0508_service", "0508 441 882"),
        ("uae_landline", "04 345 6789"),
        ("uae_800_service", "800 554433"),
        ("ksa_landline", "011 456 7890"),
        ("ksa_9200_service", "9200 12345"),
        ("au_tfn_labelled", "876 543 210"),
        ("au_acn_labelled", "123 456 782"),
        ("nz_ird_number", "49-091-850"),
        ("uae_emirates_id", "784-1988-1234567-1"),
        ("ksa_national_id", "1098765432"),
        ("ksa_iqama_id", "2345678901"),
        ("ksa_cr_10digit", "7012345678"),
        ("html_dec_email", "hidden.person@entity-dummy.example"),
        ("html_hex_email", "hex.person@entity-dummy.example"),
        ("pct_encoded_email", "url.person@entity-dummy.example"),
        ("bracket_obf_email", "obf.person"),
        ("signoff_person", "Peregrine Fossbrook"),
        ("salutation_person", "Calliope Sterling-Vance"),
        ("arabic_person_phrase", "طلال القحطاني"),
        ("arabic_company_phrase", "الصقر الذهبي"),
        ("custom_secret_value", "CANARY-Xq7"),
        ("custom_site_contact", "Marisol Oyelaran-Quist"),
    ]
    assert len(canaries_34) >= 34

    (raw_dir / "manifest.json").write_text(
        json.dumps(
            {
                "format_version": "1.0",
                "exported_at": "2026-11-03T00:00:00Z",
                "tenants": ["demo_t"],
                "contract_files": ["contracts/msa_demo.txt"],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    (raw_dir / "employees.jsonl").write_text(
        json.dumps(
            {
                "id": 1,
                "engineer_id": "eng_demo_01",
                "name": "Noura Al-Mansoori",
                "email": "noura.mansoori@msp-dummy.example",
                "phone": "+971 4 312 8899",
                "hourly_cost": "120.00",
                "held_clearances": ["DISP"],
            }
        )
        + "\n",
        encoding="utf-8",
    )

    partners_rows = [
        {
            "id": 1,
            "is_company": True,
            "commercial_partner_id": 1,
            "tenant_id": "demo_t",
            "name": "Zephyrine Quokka Logistics Pty Ltd",
            "currency_code": "AUD",
            "work_calendar_code": "ANZ_MON_FRI",
            "timezone_iana": "Australia/Sydney",
            "required_clearances": ["DISP"],
            "x_client_secret_notes": "vault passphrase: CANARY-Xq7",
            "x_studio_site_contact": "Site contact Marisol Oyelaran-Quist",
        },
        {
            "id": 2,
            "is_company": False,
            "parent_id": 1,
            "commercial_partner_id": 1,
            "tenant_id": "demo_t",
            "name": "Thaddeus Wimbleton",
            "email": "thaddeus.wimbleton@zq-dummy.example",
        },
    ]
    (raw_dir / "partners.jsonl").write_text(
        "\n".join(json.dumps(r) for r in partners_rows) + "\n",
        encoding="utf-8",
    )

    # Note: agreements.jsonl uses "name" as structural agreement_ref in ArchiveBundleAdapter!
    (raw_dir / "agreements.jsonl").write_text(
        json.dumps(
            {
                "id": 9,
                "tenant_id": "demo_t",
                "partner_id": 1,
                "name": "MSA-ThaddeusWimbleton-2026",
                "external_agreement_ref": "MSA-ThaddeusWimbleton-2026",
                "note": "Managed services for Zephyrine Quokka; CR 7012345678",
                "archetype": "AYCE",
                "date_start": "2026-01-01",
                "date_end": "2026-12-31",
                "monthly_mrr": "9000.00",
                "target_ehr_floor": "165.00",
                "prepaid_hours_cap": "0.00",
                "rate_card_matrix": {"STANDARD": "240.00", "AFTER_HOURS": "360.00"},
                "contract_attachments": ["contracts/msa_demo.txt"],
            }
        )
        + "\n",
        encoding="utf-8",
    )

    # Multiple work_events rows WITHOUT studio_mappings.jsonl to verify day-1 x_* preservation!
    events_rows = [
        {
            "id": 7,
            "tenant_id": "demo_t",
            "partner_id": 1,
            "source_model": "helpdesk.ticket",
            "agreement_ref": "MSA-ThaddeusWimbleton-2026",
            "priority_level": "P2",
            "service_timestamp": "2026-11-03T01:00:00Z",
            "name": (
                "CR-1042: call (02) 9555 0199 or 02 9555 0188 or 1300 655 506 or "
                "1800 441 992 or 13 24 68; NZ (09) 355 0144 / 0800 772 991 / 0508 441 882; "
                "TFN 876 543 210; ACN 123 456 782; IRD 49-091-850; re: Wimbleton"
            ),
            "description": (
                "Emirates ID 784-1988-1234567-1; KSA ID 1098765432; Iqama 2345678901; "
                "Riyadh 011 456 7890 / 9200 12345; UAE toll-free 800 554433; "
                "responder Noura Al-Mansoori — +971 4 312 8899"
            ),
            "x_studio_priority": "Critical",
            "x_studio_tier": "2_high",
            "x_studio_sla_due": "2026-11-03T05:00:00Z",
            "x_studio_ci": "ci:fw-01",
            "x_studio_requester_notes": "Private desk note for Thaddeus Wimbleton",
        },
        {
            "id": 8,
            "tenant_id": "demo_t",
            "partner_id": 1,
            "source_model": "helpdesk.ticket",
            "agreement_ref": "MSA-ThaddeusWimbleton-2026",
            "priority_level": "P3",
            "service_timestamp": "2026-11-03T02:00:00Z",
            "name": "Standard firewall check under Clause 4.2 and Clause 13.1",
            "description": "Routine health check",
            "x_studio_priority": "High",
            "x_studio_tier": "3_normal",
            "x_studio_sla_due": "2026-11-03T08:00:00Z",
            "x_studio_ci": "ci:fw-02",
            "x_studio_requester_notes": "Unstructured English sentence outside scalar grammar",
        },
    ]
    (raw_dir / "work_events.jsonl").write_text(
        "\n".join(json.dumps(r) for r in events_rows) + "\n",
        encoding="utf-8",
    )

    (raw_dir / "timesheets.jsonl").write_text(
        json.dumps(
            {
                "id": 601,
                "tenant_id": "demo_t",
                "source_model": "helpdesk.ticket",
                "event_ref": "7",
                "employee_id": 1,
                "hours": "1.50",
                "service_timestamp": "2026-11-03T01:30:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    (raw_dir / "chatter.jsonl").write_text(
        json.dumps(
            {
                "id": 5,
                "tenant_id": "demo_t",
                "model": "helpdesk.ticket",
                "res_id": "7",
                "agreement_ref": "MSA-ThaddeusWimbleton-2026",
                "author_id": 9001,
                "body": (
                    "<p>Dear Calliope Sterling-Vance, mail "
                    "hidden.person&#64;entity-dummy.example or "
                    "hex.person&#x40;entity-dummy.example or "
                    "url.person%40entity-dummy.example or "
                    "obf.person[at]entity-dummy[dot]example or "
                    "zw\u200b.person@entity-dummy.example, "
                    "Dubai 04 345 6789 &amp; Clause 4.2 &lt;internal&gt;. "
                    "تم التنسيق مع المهندس طلال القحطاني من شركة الصقر الذهبي للخدمات. "
                    "Regards, Peregrine Fossbrook</p>"
                ),
                "date": "2026-11-03T01:45:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    (raw_dir / "contracts" / "msa_demo.txt").write_text(
        "\n".join(
            [
                "Clause 4.2 Scope Exclusion: Out-of-scope firewall cutovers for Zephyrine Quokka "
                "under MSA-ThaddeusWimbleton-2026 are billed at STANDARD 240.00 AUD.",
                "Clause 13.1 Notices: Send legal notices regarding "
                "Zephyrine Quokka Logistics Pty Ltd.",
                "البند 4.2 استثناء النطاق: أعمال الترحيل لصالح شركة الصقر الذهبي للخدمات "
                "بإشراف المهندس طلال القحطاني تعتبر خارج النطاق الأساسي وتخضع لرسوم إضافية.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # 1. Advisory #4: Fail-closed salt validation (rc == 2, zero output written)
    bad_short_salt = tmp_path / "short_salt.hex"
    bad_short_salt.write_text("deadbeef\n", encoding="utf-8")
    bad_nonhex_salt = tmp_path / "nonhex_salt.hex"
    bad_nonhex_salt.write_text("z" * 64 + "\n", encoding="utf-8")
    empty_salt = tmp_path / "empty_salt.hex"
    empty_salt.write_text("   \n", encoding="utf-8")

    for idx, bad_sf in enumerate((bad_short_salt, bad_nonhex_salt, empty_salt)):
        bad_out = tmp_path / f"bad_out_{idx}.zip"
        proc_bad = subprocess.run(
            [
                sys.executable,
                "-I",
                str(SCRUB_SCRIPT),
                "--input-dir",
                str(raw_dir),
                "--output-zip",
                str(bad_out),
                "--salt-file",
                str(bad_sf),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        assert proc_bad.returncode == 2
        assert not bad_out.exists()

    # --require-salt without any salt env/file fails closed (rc == 2)
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"GRAPHLODE_SCRUB_SALT", "GRAPHLODE_SCRUB_PEPPER"}
    }
    req_out = tmp_path / "req_missing.zip"
    proc_req = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRUB_SCRIPT),
            "--input-dir",
            str(raw_dir),
            "--output-zip",
            str(req_out),
            "--require-salt",
        ],
        env=clean_env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc_req.returncode == 2
    assert not req_out.exists()

    # Conflicting GRAPHLODE_SCRUB_SALT and GRAPHLODE_SCRUB_PEPPER fails closed (rc == 2)
    conflict_out = tmp_path / "conflict.zip"
    proc_conflict = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRUB_SCRIPT),
            "--input-dir",
            str(raw_dir),
            "--output-zip",
            str(conflict_out),
        ],
        env={
            **clean_env,
            "GRAPHLODE_SCRUB_SALT": "aa" * 32,
            "GRAPHLODE_SCRUB_PEPPER": "bb" * 32,
        },
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc_conflict.returncode == 2
    assert not conflict_out.exists()

    # 2. Valid 64-hex-char salt via GRAPHLODE_SCRUB_PEPPER == GRAPHLODE_SCRUB_SALT
    valid_hex = "c3" * 32
    out_pepper_zip = tmp_path / "out_pepper.zip"
    out_salt_zip = tmp_path / "out_salt.zip"

    for env_key, target_zip in (
        ("GRAPHLODE_SCRUB_PEPPER", out_pepper_zip),
        ("GRAPHLODE_SCRUB_SALT", out_salt_zip),
    ):
        proc_ok = subprocess.run(
            [
                sys.executable,
                "-I",
                str(SCRUB_SCRIPT),
                "--input-dir",
                str(raw_dir),
                "--output-zip",
                str(target_zip),
                "--require-salt",
            ],
            env={**clean_env, env_key: valid_hex},
            check=False,
            capture_output=True,
            text=True,
        )
        assert proc_ok.returncode == 0, proc_ok.stderr
        assert target_zip.exists()

    # Deterministic token parity between SALT and PEPPER
    with (
        zipfile.ZipFile(out_pepper_zip, "r") as z_pep,
        zipfile.ZipFile(out_salt_zip, "r") as z_slt,
    ):
        assert sorted(z_pep.namelist()) == sorted(z_slt.namelist())
        for member in z_pep.namelist():
            assert z_pep.read(member) == z_slt.read(member)

    # 3. Scan uncompressed bytes + JSON + HTML-unescaped + URL-unquoted + NFKC for 0 / 34 survivors!
    with zipfile.ZipFile(out_pepper_zip, "r") as zf:
        for member in zf.namelist():
            raw_bytes = zf.read(member)
            utf8_txt = raw_bytes.decode("utf-8")
            views = [
                ("raw_bytes", raw_bytes.decode("latin-1")),
                ("utf8", utf8_txt),
                ("html_unescaped", std_html.unescape(utf8_txt)),
                ("url_unquoted", urllib.parse.unquote(utf8_txt)),
                ("nfkc", unicodedata.normalize("NFKC", std_html.unescape(utf8_txt))),
            ]
            if member.endswith(".jsonl"):
                decoded_json = "\n".join(
                    json.dumps(json.loads(ln), ensure_ascii=False)
                    for ln in utf8_txt.splitlines()
                    if ln.strip()
                )
                views.append(("json_decoded", decoded_json))
            elif member.endswith(".json"):
                views.append(("json_decoded", json.dumps(json.loads(utf8_txt), ensure_ascii=False)))

            for label, canary in canaries_34:
                for view_name, view_txt in views:
                    assert canary.casefold() not in view_txt.casefold(), (
                        f"Canary {label} ({canary!r}) survived in {member} [{view_name}]"
                    )

        # 4. Verify day-1 operational x_* preservation & default-deny CUSTOM_<HEX> on PII/secret x_*
        p_out = [
            json.loads(ln)
            for ln in zf.read("partners.jsonl").decode("utf-8").splitlines()
            if ln.strip()
        ]
        assert p_out[0]["x_client_secret_notes"].startswith("CUSTOM_")
        assert p_out[0]["x_studio_site_contact"].startswith("CUSTOM_")
        assert p_out[0]["name"].startswith("ORG_")

        ag_out = json.loads(zf.read("agreements.jsonl").decode("utf-8").strip())
        assert ag_out["name"].startswith("REF_")
        assert ag_out["external_agreement_ref"] == ag_out["name"]
        assert p_out[0]["name"] in ag_out["note"]

        ev_out = [
            json.loads(ln)
            for ln in zf.read("work_events.jsonl").decode("utf-8").splitlines()
            if ln.strip()
        ]
        assert ev_out[0]["agreement_ref"] == ag_out["name"]
        assert ev_out[0]["x_studio_priority"] == "Critical"
        assert ev_out[0]["x_studio_tier"] == "2_high"
        assert ev_out[0]["x_studio_sla_due"] == "2026-11-03T05:00:00Z"
        assert ev_out[0]["x_studio_ci"] == "ci:fw-01"
        assert ev_out[0]["x_studio_requester_notes"].startswith("CUSTOM_")
        assert "CR-1042" in ev_out[0]["name"]

        assert ev_out[1]["x_studio_priority"] == "High"
        assert ev_out[1]["x_studio_tier"] == "3_normal"
        assert "Clause 4.2" in ev_out[1]["name"]
        assert "Clause 13.1" in ev_out[1]["name"]

        ch_out = json.loads(zf.read("chatter.jsonl").decode("utf-8").strip())
        assert ch_out["agreement_ref"] == ag_out["name"]
        assert "&lt;internal&gt;" in ch_out["body"]
        assert "Clause 4.2" in ch_out["body"]

        doc_contracts = [
            n for n in zf.namelist() if n.startswith("contracts/DOC_") and n.endswith(".txt")
        ]
        assert len(doc_contracts) == 1
        assert "contracts/msa_demo.txt" not in zf.namelist()
        msa_out = zf.read(doc_contracts[0]).decode("utf-8")
        assert "Clause 4.2" in msa_out
        assert "Clause 13.1" in msa_out
        assert "البند 4.2" in msa_out

    # 5. ArchiveBundleAdapter loads scrubbed zip cleanly with 0 join errors & Arabic preserved!
    adapter = ArchiveBundleAdapter()
    bundle = adapter.load_bundle(out_pepper_zip, expected_tenant_id="demo_t")
    assert len(bundle.agreements) == 1
    assert len(bundle.work_events) == 2
    assert (
        bundle.work_events[0].external_agreement_ref == bundle.agreements[0].external_agreement_ref
    )
    ar_clauses = [c for c in bundle.clauses if c.language == "ar"]
    assert len(ar_clauses) == 1
    assert ar_clauses[0].clause_code.startswith("4.2")
    assert ar_clauses[0].clause_category == "scope_exclusion"
    _ = BilingualMsaParser


def test_v0_1_2_defect_2026_006_html_chatter_abn_landline_and_signature_blocks(
    tmp_path: Path,
) -> None:
    """Reproduce DEFECT-2026-006: ABN/AU landline before period & HTML <br> signatures."""
    import html as std_html
    import unicodedata
    import urllib.parse

    raw_dir = tmp_path / "raw_defect_006"
    (raw_dir / "contracts").mkdir(parents=True, exist_ok=True)
    (raw_dir / "manifest.json").write_text('{"format_version": "1.0"}\n', encoding="utf-8")
    (raw_dir / "partners.jsonl").write_text(
        json.dumps(
            {
                "id": 1,
                "is_company": True,
                "commercial_partner_id": 1,
                "tenant_id": "demo_t",
                "name": "Demo Co Pty Ltd",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (raw_dir / "work_events.jsonl").write_text(
        json.dumps(
            {
                "id": 7,
                "tenant_id": "demo_t",
                "partner_id": 1,
                "source_model": "helpdesk.ticket",
                "priority_level": "P2",
                "service_timestamp": "2026-11-03T01:00:00Z",
                "name": "Firewall check under Clause 4.2 and Clause 13.1 for CR-1042",
                "x_studio_priority": "Critical",
                "x_studio_ci": "ci:fw-01",
            }
        )
        + "\n"
        + json.dumps(
            {
                "id": 8,
                "tenant_id": "demo_t",
                "partner_id": 1,
                "source_model": "helpdesk.ticket",
                "priority_level": "P3",
                "service_timestamp": "2026-11-03T02:00:00Z",
                "name": "Routine check AUD 240.00 on 10.13.24.68",
                "x_studio_priority": "High",
                "x_studio_ci": "ci:fw-02",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    chatter_rows = [
        # Row 5: Exact DEFECT-2026-006 minimal synthetic reproducer verbatim
        {
            "id": 5,
            "tenant_id": "demo_t",
            "model": "helpdesk.ticket",
            "res_id": 7,
            "body": (
                "<p>Sydney office 02 9555 0188. Remit; ABN 33 102 417 032.</p>"
                "<p>Regards,<br>Peregrine Fossbrook<br>Facilities Manager</p>"
            ),
        },
        # Row 6: HTML signature & entity edge cases (<br/>, </p><p>, --, &nbsp;, <strong>, AR)
        {
            "id": 6,
            "tenant_id": "demo_t",
            "model": "helpdesk.ticket",
            "res_id": 8,
            "body": (
                "<p>Melbourne desk 03&nbsp;9555&nbsp;0177. "
                "Tax ABN:&nbsp;51&nbsp;824&nbsp;753&nbsp;556. "
                "See Clause 4.2 &amp; البند 4.2 (AUD 240.00).</p>"
                "<p>Kind regards,</p><p><strong>Saffron O'Connor-Thornewick</strong></p>"
                "<div>--<br/>Dr. Cassian Vane-Holloway, Senior Network Engineer</div>"
                "<p>مع تحيات،<br>خالد الدوسري</p>"
                "<p>Thanks,<br />Service Delivery Manager</p>"
            ),
        },
    ]
    (raw_dir / "chatter.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in chatter_rows) + "\n",
        encoding="utf-8",
    )

    salt_file = tmp_path / "salt.hex"
    salt_file.write_text(("a7" * 32) + "\n", encoding="utf-8")
    out_zip = tmp_path / "out.zip"

    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRUB_SCRIPT),
            "--input-dir",
            str(raw_dir),
            "--output-zip",
            str(out_zip),
            "--salt-file",
            str(salt_file),
            "--require-salt",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr

    must_vanish = [
        "02 9555 0188",
        "9555 0188",
        "0188",
        "33 102 417 032",
        "417 032",
        "Peregrine",
        "Fossbrook",
        "03 9555 0177",
        "0177",
        "51 824 753 556",
        "753 556",
        "Saffron",
        "O'Connor",
        "Thornewick",
        "Cassian",
        "Vane-Holloway",
        "خالد",
        "الدوسري",
    ]

    with zipfile.ZipFile(out_zip, "r") as zf:
        chatter_bytes = zf.read("chatter.jsonl")
        # Exact DEFECT-2026-006 probe assertion:
        assert [s for s in (b"0188", b"417 032", b"Fossbrook") if s in chatter_bytes] == []

        chatter_txt = chatter_bytes.decode("utf-8")
        views = [
            chatter_txt,
            std_html.unescape(chatter_txt),
            urllib.parse.unquote(chatter_txt),
            unicodedata.normalize("NFKC", std_html.unescape(chatter_txt)),
            "\n".join(
                json.dumps(json.loads(ln), ensure_ascii=False)
                for ln in chatter_txt.splitlines()
                if ln.strip()
            ),
        ]
        for secret_sub in must_vanish:
            for v_txt in views:
                assert secret_sub.casefold() not in v_txt.casefold(), (
                    f"Canary {secret_sub!r} survived in HTML chatter: {v_txt}"
                )

        ch_parsed = [json.loads(ln) for ln in chatter_txt.splitlines() if ln.strip()]
        # Role / title lines & clause/currency/IPv4 literals MUST be preserved!
        assert "Facilities Manager" in ch_parsed[0]["body"]
        assert "CONTACT_" in ch_parsed[0]["body"]
        assert "PHONE_" in ch_parsed[0]["body"]
        assert "TAX_" in ch_parsed[0]["body"]
        assert "Service Delivery Manager" in ch_parsed[1]["body"]
        assert "Clause 4.2" in ch_parsed[1]["body"]
        assert "البند 4.2" in ch_parsed[1]["body"]
        assert "AUD 240.00" in ch_parsed[1]["body"]

        ev_parsed = [
            json.loads(ln)
            for ln in zf.read("work_events.jsonl").decode("utf-8").splitlines()
            if ln.strip()
        ]
        assert ev_parsed[0]["x_studio_priority"] == "Critical"
        assert ev_parsed[0]["x_studio_ci"] == "ci:fw-01"
        assert "Clause 4.2" in ev_parsed[0]["name"]
        assert "Clause 13.1" in ev_parsed[0]["name"]
        assert "CR-1042" in ev_parsed[0]["name"]
        assert "10.13.24.68" in ev_parsed[1]["name"]
        assert "AUD 240.00" in ev_parsed[1]["name"]


def test_defect_2026_008_declared_enum_preservation_and_whole_zip_pii_hygiene(
    tmp_path: Path,
) -> None:
    """DEFECT-2026-008: preserve clean declared enums while catching PII everywhere in out.zip."""
    import html as std_html
    import unicodedata
    import urllib.parse

    raw_dir = tmp_path / "raw_008"
    (raw_dir / "contracts").mkdir(parents=True)
    (raw_dir / "manifest.json").write_text(
        json.dumps({"tenants": ["demo_t"], "scrubbed": False}),
        encoding="utf-8",
    )
    partners = [
        {
            "id": "res.partner:1",
            "tenant_id": "demo_t",
            "is_company": True,
            "commercial_partner_id": "res.partner:1",
            "name": "Beacon Services Pty Ltd",
            "email": "billing@beacon-ops.invalid",
            "phone": "0412 345 678",
        },
        {
            "id": "res.partner:2",
            "tenant_id": "demo_t",
            "is_company": True,
            "commercial_partner_id": "res.partner:1",
            "name": "Acme Pty Ltd",
        },
        {
            "id": "res.partner:3",
            "tenant_id": "demo_t",
            "is_company": True,
            "commercial_partner_id": "res.partner:1",
            "name": "Al-Futtaim Trading LLC",
        },
        {
            "id": "res.partner:4",
            "tenant_id": "demo_t",
            "is_company": True,
            "commercial_partner_id": "res.partner:1",
            "name": "Zephyrine Quokka Logistics Pty Ltd",
        },
        {
            "id": "res.partner:5",
            "tenant_id": "demo_t",
            "is_company": True,
            "commercial_partner_id": "res.partner:1",
            "name": "Apex",  # Literal single-word company MUST NOT be exempted
        },
        {
            "id": "res.partner:6",
            "tenant_id": "demo_t",
            "is_company": False,
            "commercial_partner_id": "res.partner:1",
            "name": "Saffron O'Connor",
        },
        {
            "id": "res.partner:7",
            "tenant_id": "demo_t",
            "is_company": False,
            "commercial_partner_id": "res.partner:1",
            "name": "Lukas Müller",
        },
        {
            "id": "res.partner:8",
            "tenant_id": "demo_t",
            "is_company": False,
            "commercial_partner_id": "res.partner:1",
            "name": "Tariq Al-Mansoor",
        },
    ]
    (raw_dir / "partners.jsonl").write_text(
        "\n".join(json.dumps(p, ensure_ascii=False) for p in partners) + "\n",
        encoding="utf-8",
    )
    (raw_dir / "employees.jsonl").write_text(
        json.dumps(
            {
                "id": "hr.employee:10",
                "engineer_id": "eng_10",
                "name": "John Smith",
                "work_email": "john.smith@msp-demo.invalid",
                "work_phone": "02 9555 0199",
                "mobile_phone": "0411 222 333",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (raw_dir / "chatter.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "id": "mail.message:1",
                        "tenant_id": "demo_t",
                        "model": "helpdesk.ticket",
                        "res_id": "helpdesk.ticket:1",
                        "author_name": "Thermal Bay Desk",
                        "date": "2025-01-15T00:00:00Z",
                        "body": (
                            "<p>Hi Thermal Bay Desk, Beacon Services Pty Ltd asked about sensor 2. "
                            "Regards,<br>Eleanor Vance</p>"
                        ),
                    }
                )
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (raw_dir / "studio_mappings.jsonl").write_text(
        json.dumps(
            {
                "tenant_id": "demo_t",
                "source_model": "helpdesk.ticket",
                "field_aliases": {
                    "x_studio_severity": "x_studio_severity",
                    "x_studio_priority": "x_studio_priority",
                    "x_studio_pii_enum": "x_studio_pii_enum",
                },
                "value_maps": {
                    "x_studio_severity": {
                        "Beacon offline": "Beacon offline",
                        "Normal window": "Normal window",
                    },
                    "x_studio_priority": {
                        "Thermal bay urgent": "Thermal bay urgent",
                        "Normal window": "Normal window",
                    },
                    "x_studio_pii_enum": {
                        "Acme_Urgent": "Acme_Urgent",
                        "JohnSmith-P1": "JohnSmith-P1",
                        "johnsmithp1": "johnsmithp1",
                        "BeaconServices-P1": "BeaconServices-P1",
                        "Beacon": "Beacon",
                        "Al-Futtaim-P1": "Al-Futtaim-P1",
                        "AlFuttaim-P1": "AlFuttaim-P1",
                        "O'Connor-P1": "O'Connor-P1",
                        "Müller-P1": "Müller-P1",
                        "Zephyrine_P1": "Zephyrine_P1",
                        "Apex-VIP": "Apex-VIP",
                        "AUD 1098765432": "AUD 1098765432",
                        "almansoor-p1": "almansoor-p1",
                        "ALMANSOOR_URGENT": "ALMANSOOR_URGENT",
                    },
                },
                "defaults": {
                    "x_studio_default_list": ["John Smith", "Normal window"],
                },
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    ev_rows = [
        {
            "id": "helpdesk.ticket:1",
            "tenant_id": "demo_t",
            "service_timestamp": "2025-01-15T00:00:00Z",
            "x_studio_severity": "Beacon offline",
            "x_studio_priority": "Thermal bay urgent",
            "x_studio_pii_enum": "Acme_Urgent",
        },
        {
            "id": "helpdesk.ticket:2",
            "tenant_id": "demo_t",
            "service_timestamp": "2025-01-15T00:00:00Z",
            "x_studio_severity": "Normal window",
            "x_studio_priority": "Normal window",
            "x_studio_pii_enum": "JohnSmith-P1",
        },
        {
            "id": "helpdesk.ticket:3",
            "tenant_id": "demo_t",
            "service_timestamp": "2025-01-15T00:00:00Z",
            "x_studio_pii_enum": "johnsmithp1",
        },
        {
            "id": "helpdesk.ticket:4",
            "tenant_id": "demo_t",
            "service_timestamp": "2025-01-15T00:00:00Z",
            "x_studio_pii_enum": "BeaconServices-P1",
        },
        {
            "id": "helpdesk.ticket:5",
            "tenant_id": "demo_t",
            "service_timestamp": "2025-01-15T00:00:00Z",
            "x_studio_pii_enum": "Beacon",
        },
        {
            "id": "helpdesk.ticket:6",
            "tenant_id": "demo_t",
            "service_timestamp": "2025-01-15T00:00:00Z",
            "x_studio_pii_enum": "Al-Futtaim-P1",
        },
        {
            "id": "helpdesk.ticket:7",
            "tenant_id": "demo_t",
            "service_timestamp": "2025-01-15T00:00:00Z",
            "x_studio_pii_enum": "AlFuttaim-P1",
        },
        {
            "id": "helpdesk.ticket:8",
            "tenant_id": "demo_t",
            "service_timestamp": "2025-01-15T00:00:00Z",
            "x_studio_pii_enum": "O'Connor-P1",
        },
        {
            "id": "helpdesk.ticket:9",
            "tenant_id": "demo_t",
            "service_timestamp": "2025-01-15T00:00:00Z",
            "x_studio_pii_enum": "Müller-P1",
        },
        {
            "id": "helpdesk.ticket:10",
            "tenant_id": "demo_t",
            "service_timestamp": "2025-01-15T00:00:00Z",
            "x_studio_pii_enum": "Zephyrine_P1",
        },
        {
            "id": "helpdesk.ticket:11",
            "tenant_id": "demo_t",
            "service_timestamp": "2025-01-15T00:00:00Z",
            "x_studio_pii_enum": "Apex-VIP",
        },
        {
            "id": "helpdesk.ticket:12",
            "tenant_id": "demo_t",
            "service_timestamp": "2025-01-15T00:00:00Z",
            "x_studio_pii_enum": "AUD 1098765432",
        },
        {
            "id": "helpdesk.ticket:13",
            "tenant_id": "demo_t",
            "service_timestamp": "2025-01-15T00:00:00Z",
            "x_studio_pii_enum": "almansoor-p1",
        },
        {
            "id": "helpdesk.ticket:14",
            "tenant_id": "demo_t",
            "service_timestamp": "2025-01-15T00:00:00Z",
            "x_studio_pii_enum": "ALMANSOOR_URGENT",
        },
    ]
    (raw_dir / "work_events.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in ev_rows) + "\n",
        encoding="utf-8",
    )

    salt_file = tmp_path / "salt_008.hex"
    salt_file.write_text(("b4" * 32) + "\n", encoding="utf-8")
    out_zip = tmp_path / "out_008.zip"

    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRUB_SCRIPT),
            "--input-dir",
            str(raw_dir),
            "--output-zip",
            str(out_zip),
            "--salt-file",
            str(salt_file),
            "--require-salt",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr

    with zipfile.ZipFile(out_zip, "r") as zf:
        events = [
            json.loads(ln)
            for ln in zf.read("work_events.jsonl").decode("utf-8").splitlines()
            if ln.strip()
        ]
        # 1. Clean declared operational picklists MUST survive verbatim!
        assert events[0]["x_studio_severity"] == "Beacon offline"
        assert events[0]["x_studio_priority"] == "Thermal bay urgent"
        assert events[1]["x_studio_severity"] == "Normal window"
        assert events[1]["x_studio_priority"] == "Normal window"

        # 2. Every PII-bearing declared enum MUST be hashed to CUSTOM_<HEX10>
        for idx in range(len(events)):
            assert events[idx]["x_studio_pii_enum"].startswith("CUSTOM_"), (
                f"PII enum on ticket {idx + 1} leaked: {events[idx]['x_studio_pii_enum']!r}"
            )

        # 3. Free-text Board Gate 5 non-regression in chatter.jsonl
        chatter_txt = zf.read("chatter.jsonl").decode("utf-8")
        assert "Beacon Services" not in chatter_txt
        assert "Eleanor" not in chatter_txt
        assert "Vance" not in chatter_txt
        assert "ORG_" in chatter_txt
        assert "CONTACT_" in chatter_txt

        # 4. Whole-zip scan (INCLUDING studio_mappings.jsonl!) MUST have 0 PII canary survivors
        all_zip_txt = "\n".join(zf.read(name).decode("utf-8") for name in zf.namelist())
        decoded_views = [
            all_zip_txt,
            std_html.unescape(all_zip_txt),
            urllib.parse.unquote(all_zip_txt),
            unicodedata.normalize("NFKC", std_html.unescape(all_zip_txt)),
        ]
        must_vanish_everywhere = [
            "Acme_Urgent",
            "JohnSmith",
            "johnsmithp1",
            "John Smith",
            "BeaconServices",
            "Al-Futtaim",
            "AlFuttaim",
            "O'Connor",
            "Müller",
            "Zephyrine",
            "Apex-VIP",
            "1098765432",
            "Eleanor",
            "Vance",
            "almansoor",
            "Al-Mansoor",
        ]
        for needle in must_vanish_everywhere:
            for view in decoded_views:
                assert needle.casefold() not in view.casefold(), (
                    f"Canary {needle!r} survived in scrubbed zip!"
                )

        # 5. studio_mappings.jsonl preserves clean enums while hashing rejected enums identically
        smap_row = json.loads(zf.read("studio_mappings.jsonl").decode("utf-8").splitlines()[0])
        assert "Beacon offline" in smap_row["value_maps"]["x_studio_severity"]
        assert "Thermal bay urgent" in smap_row["value_maps"]["x_studio_priority"]
        assert events[0]["x_studio_pii_enum"] in smap_row["value_maps"]["x_studio_pii_enum"]
        assert smap_row["defaults"]["x_studio_default_list"][0].startswith("CUSTOM_")
        assert smap_row["defaults"]["x_studio_default_list"][1] == "Normal window"
