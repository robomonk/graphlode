"""Lam-Alef-safe pre-NFKC visual-order Arabic normalizer and bilingual MSA/SOW parser."""

from __future__ import annotations

import io
import re
import unicodedata
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pypdf

from graphlode.adapters.models import (
    CanonicalContractClause,
    ClauseCategory,
    ClauseLanguage,
    IngestionDiagnostic,
)

_BIDI_AND_TATWEEL_TABLE = str.maketrans(
    {
        "\u0640": None,  # Arabic Tatweel
        "\u200e": None,  # LRM
        "\u200f": None,  # RLM
        "\u202a": None,  # LRE
        "\u202b": None,  # RLE
        "\u202c": None,  # PDF
        "\u202d": None,  # LRO
        "\u202e": None,  # RLO
        "\u2066": None,  # LRI
        "\u2067": None,  # RLI
        "\u2068": None,  # FSI
        "\u2069": None,  # PDI
    }
)

_ARABIC_DIGITS_TABLE = str.maketrans(
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹",
    "01234567890123456789",
)

_BRACKET_MIRROR_TABLE = str.maketrans("()[]{}", ")(][}{")

_LTR_ISLAND_RE = re.compile(
    r"[A-Za-z0-9$%+][A-Za-z0-9$%+.,:/_-]*(?: +[A-Za-z0-9$%+][A-Za-z0-9$%+.,:/_-]*)*"
)
_HORIZ_SPACE_RE = re.compile(r"[ \t]+")
_SCRUB_TOKEN_RE = re.compile(r"\b(?:ORG|CONTACT|ENG|EMAIL|PHONE|TAX|IBAN)_[0-9A-F]{10}\b")

_CLAUSE_HEADER_RE = re.compile(
    r"(?im)^\s*(?:Clause|Section|Article|Schedule|البند|المادة|الملحق)\s+"
    r"([0-9]+(?:\.[0-9A-Za-z]+)*)\b[:.\s-]*"
)

_DATE_WINDOW_RE = re.compile(
    r"(?i)(?:from|effective|valid\s+from|من)\s+(\d{4}-\d{2}-\d{2})\s+"
    r"(?:to|through|until|إلى|حتى)\s+(\d{4}-\d{2}-\d{2})"
)

_RATE_TIER_RE = re.compile(
    r"\b(STANDARD|AFTER_HOURS|WEEKEND_HOLIDAY|FRIDAY_PRAYER_WINDOW)\b"
    r"[\s:=$-]*(?:[A-Z]{3}\s*)?(\d+(?:\.\d{1,2})?)"
)


def _is_arabic_letter(cp: int) -> bool:
    return (
        (0x0600 <= cp <= 0x065F)
        or (0x066E <= cp <= 0x06D3)
        or (0x06FA <= cp <= 0x06FF)
        or (0xFB50 <= cp <= 0xFDFF)
        or (0xFE70 <= cp <= 0xFEFF)
    )


def _is_non_lam_alef_presentation_form(cp: int) -> bool:
    # Exclude U+FEF5..U+FEFC Lam-Alef ligatures which can appear in logical-order Arabic PDFs.
    return (
        (0xFB50 <= cp <= 0xFDFF)
        or (0xFE70 <= cp <= 0xFEF4)
        or (0xFEFD <= cp <= 0xFEFF)
    )


def _reverse_visual_rtl_line(line: str) -> str:
    mirrored = line[::-1].translate(_BRACKET_MIRROR_TABLE)
    return _LTR_ISLAND_RE.sub(lambda m: m.group(0)[::-1], mirrored)


def normalize_bilingual_text(raw_text: str) -> str:
    """Normalize visual-order Arabic Presentation Forms (pre-NFKC), NFKC, bidi, and digits."""
    if not raw_text:
        return ""
    unified = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    out_lines: list[str] = []
    for raw_line in unified.split("\n"):
        total_ar = 0
        non_lam_pres = 0
        for ch in raw_line:
            cp = ord(ch)
            if _is_arabic_letter(cp):
                total_ar += 1
                if _is_non_lam_alef_presentation_form(cp):
                    non_lam_pres += 1

        working = (
            _reverse_visual_rtl_line(raw_line)
            if total_ar > 0 and (non_lam_pres / total_ar) >= 0.5
            else raw_line
        )
        working = unicodedata.normalize("NFKC", working)
        working = working.translate(_BIDI_AND_TATWEEL_TABLE)
        working = working.translate(_ARABIC_DIGITS_TABLE)
        working = _HORIZ_SPACE_RE.sub(" ", working).strip()
        out_lines.append(working)
    return "\n".join(out_lines).strip()


def anchor_local_date_window(
    start_date: date,
    end_date: date | None,
    timezone_iana: str,
) -> tuple[datetime, datetime | None]:
    """Anchor bare YYYY-MM-DD bounds to ZoneInfo(timezone_iana) local midnight in UTC."""
    tz = ZoneInfo(timezone_iana)
    start_local = datetime(start_date.year, start_date.month, start_date.day, 0, 0, tzinfo=tz)
    start_utc = start_local.astimezone(UTC)
    if end_date is None:
        return start_utc, None
    exclusive_day = end_date + timedelta(days=1)
    end_local = datetime(
        exclusive_day.year,
        exclusive_day.month,
        exclusive_day.day,
        0,
        0,
        tzinfo=tz,
    )
    return start_utc, end_local.astimezone(UTC)


def _classify_clause_language(clause_text: str) -> ClauseLanguage:
    stripped = _SCRUB_TOKEN_RE.sub("", clause_text)
    ar_count = 0
    lat_count = 0
    for ch in stripped:
        cp = ord(ch)
        if 0x0600 <= cp <= 0x06FF:
            ar_count += 1
        elif ("A" <= ch <= "Z") or ("a" <= ch <= "z"):
            lat_count += 1
    total = ar_count + lat_count
    if total == 0 or ar_count == 0:
        return "en"
    if lat_count == 0:
        return "ar"
    ar_ratio = ar_count / total
    if ar_ratio >= 0.80:
        return "ar"
    if ar_ratio <= 0.20:
        return "en"
    return "bilingual"


def _classify_clause_category(
    clause_text: str,
    rate_overrides: dict[str, Decimal],
) -> ClauseCategory:
    lowered = clause_text.casefold()
    exclusion_markers = (
        "out of scope",
        "exclusion",
        "excluded",
        "not included",
        "not covered",
        "خارج النطاق",
        "الاستثناء",
        "الاستثناءات",
        "غير مشمول",
        "لا يشمل",
    )
    if any(marker in lowered for marker in exclusion_markers):
        return "scope_exclusion"

    rate_markers = ("rate card", "hourly rate", "جدول الأسعار", "سعر الساعة")
    if rate_overrides or any(marker in lowered for marker in rate_markers):
        return "rate_card"

    sla_markers = (
        "sla",
        "response within",
        "response time",
        "uptime",
        "اتفاقية مستوى الخدمة",
        "وقت الاستجابة",
    )
    if any(marker in lowered for marker in sla_markers):
        return "sla_terms"

    coverage_markers = (
        "included coverage",
        "covered services",
        "in scope",
        "included in ayce",
        "النطاق المشمول",
        "الخدمات المشمولة",
        "يشمل الدعم",
    )
    if any(marker in lowered for marker in coverage_markers):
        return "included_coverage"

    return "general"


class BilingualMsaParser:
    """Bilingual (EN/AR) pypdf 7.3.1 and plain-text MSA/SOW contract clause extractor."""

    def __init__(
        self,
        *,
        max_pdf_pages: int = 200,
        max_extracted_chars: int = 2_000_000,
    ) -> None:
        if max_pdf_pages < 1:
            raise ValueError("max_pdf_pages must be >= 1")
        if max_extracted_chars < 64:
            raise ValueError("max_extracted_chars must be >= 64")
        self._max_pdf_pages = max_pdf_pages
        self._max_extracted_chars = max_extracted_chars

    def parse_pdf_bytes(
        self,
        *,
        pdf_bytes: bytes,
        tenant_id: str,
        external_system: str,
        external_agreement_ref: str,
        attachment_ref: str,
        timezone_iana: str,
        default_valid_from: datetime,
        default_valid_to: datetime | None,
    ) -> tuple[list[CanonicalContractClause], list[IngestionDiagnostic]]:
        diagnostics: list[IngestionDiagnostic] = []
        try:
            reader = pypdf.PdfReader(io.BytesIO(pdf_bytes), strict=False)
            if reader.is_encrypted:
                diagnostics.append(
                    IngestionDiagnostic(
                        code="encrypted_or_corrupt_pdf",
                        message="PDF attachment is password-encrypted",
                        tenant_id=tenant_id,
                        attachment_ref=attachment_ref,
                    )
                )
                return [], diagnostics
            total_pages = min(len(reader.pages), self._max_pdf_pages)
            page_texts: list[str] = []
            blank_page_indices: list[int] = []
            accumulated_chars = 0

            for idx in range(total_pages):
                extracted = reader.pages[idx].extract_text(extraction_mode="layout") or ""
                if not extracted.strip():
                    blank_page_indices.append(idx + 1)
                else:
                    remaining = self._max_extracted_chars - accumulated_chars
                    if remaining <= 0:
                        break
                    clipped = extracted[:remaining]
                    page_texts.append(clipped)
                    accumulated_chars += len(clipped)
        except Exception as exc:
            diagnostics.append(
                IngestionDiagnostic(
                    code="encrypted_or_corrupt_pdf",
                    message=f"Corrupt or unreadable PDF stream: {type(exc).__name__}",
                    tenant_id=tenant_id,
                    attachment_ref=attachment_ref,
                )
            )
            return [], diagnostics

        joined_raw = "\n".join(page_texts)
        non_ws_count = sum(1 for ch in joined_raw if not ch.isspace())
        if non_ws_count < 32:
            diagnostics.append(
                IngestionDiagnostic(
                    code="unreadable_scanned_pdf",
                    message=(
                        f"Extracted fewer than 32 non-whitespace characters ({non_ws_count}) "
                        "from PDF attachment"
                    ),
                    tenant_id=tenant_id,
                    attachment_ref=attachment_ref,
                )
            )
            return [], diagnostics

        if total_pages > 1 and blank_page_indices:
            diagnostics.append(
                IngestionDiagnostic(
                    code="partial_scanned_pdf_pages",
                    message=f"Zero-text pages detected inside PDF: {blank_page_indices}",
                    tenant_id=tenant_id,
                    attachment_ref=attachment_ref,
                )
            )

        clauses, text_diags = self.parse_text(
            raw_text=joined_raw,
            tenant_id=tenant_id,
            external_system=external_system,
            external_agreement_ref=external_agreement_ref,
            attachment_ref=attachment_ref,
            timezone_iana=timezone_iana,
            default_valid_from=default_valid_from,
            default_valid_to=default_valid_to,
        )
        return clauses, diagnostics + text_diags

    def parse_text(
        self,
        *,
        raw_text: str,
        tenant_id: str,
        external_system: str,
        external_agreement_ref: str,
        attachment_ref: str,
        timezone_iana: str,
        default_valid_from: datetime,
        default_valid_to: datetime | None,
    ) -> tuple[list[CanonicalContractClause], list[IngestionDiagnostic]]:
        _ = attachment_ref
        normalized = normalize_bilingual_text(raw_text[: self._max_extracted_chars])
        if not normalized:
            return [], []

        matches = list(_CLAUSE_HEADER_RE.finditer(normalized))
        segments: list[tuple[str, str]] = []
        if not matches:
            segments.append(("1.0", normalized))
        else:
            for idx, match in enumerate(matches):
                code = match.group(1)
                seg_start = match.start()
                seg_end = matches[idx + 1].start() if (idx + 1) < len(matches) else len(normalized)
                seg_text = normalized[seg_start:seg_end].strip()
                if seg_text:
                    segments.append((code, seg_text))

        clauses: list[CanonicalContractClause] = []
        seen_codes: dict[str, int] = {}
        for raw_code, seg_text in segments:
            occurrence = seen_codes.get(raw_code, 0) + 1
            seen_codes[raw_code] = occurrence
            clause_code = raw_code if occurrence == 1 else f"{raw_code}.{occurrence}"

            rate_overrides: dict[str, Decimal] = {}
            for rate_match in _RATE_TIER_RE.finditer(seg_text):
                tier_name = rate_match.group(1)
                rate_overrides[tier_name] = Decimal(rate_match.group(2)).quantize(Decimal("0.01"))

            valid_from = default_valid_from
            valid_to = default_valid_to
            win_match = _DATE_WINDOW_RE.search(seg_text)
            if win_match:
                s_date = date.fromisoformat(win_match.group(1))
                e_date = date.fromisoformat(win_match.group(2))
                if e_date >= s_date:
                    valid_from, valid_to = anchor_local_date_window(
                        s_date,
                        e_date,
                        timezone_iana,
                    )

            category = _classify_clause_category(seg_text, rate_overrides)
            language = _classify_clause_language(seg_text)
            clauses.append(
                CanonicalContractClause(
                    tenant_id=tenant_id,
                    external_system=external_system,
                    external_clause_ref=f"{external_agreement_ref}:clause:{clause_code}",
                    external_agreement_ref=external_agreement_ref,
                    clause_code=clause_code,
                    clause_category=category,
                    language=language,
                    valid_from=valid_from,
                    valid_to=valid_to,
                    sanitized_text=seg_text,
                    rate_overrides=rate_overrides,
                )
            )
        return clauses, []
