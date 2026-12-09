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
                    '<p>Confirmed by Tariq Al-Harbi '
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


@settings(max_examples=80)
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
        assert "contracts/msa_sa.txt" in names

        for entry_name in names:
            content = zf.read(entry_name).decode("utf-8")
            for needle in needles:
                assert needle not in content, f"Leaked {needle!r} in {entry_name}"

        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["contract_files"] == ["contracts/msa_sa.txt"]

        agr_row = json.loads(zf.read("agreements.jsonl").decode("utf-8").strip())
        assert agr_row["contract_attachments"] == ["contracts/msa_sa.txt"]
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
        msa_txt = zf.read("contracts/msa_sa.txt").decode("utf-8")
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
