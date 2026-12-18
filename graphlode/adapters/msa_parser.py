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
_SCRUB_TOKEN_RE = re.compile(
    r"\b(?:ORG|CONTACT|ENG|EMAIL|PHONE|TAX|IBAN|GOVID|REF|CUSTOM|CI|HOST|DOC)_[0-9A-F]{10,16}\b"
)

_STRUCT_CLAUSE_BODY = r"(?:ORG_[0-9A-F]{10,16}|[A-Z]{2,8})-[A-Z]{2,12}-[0-9]{1,4}"
_NON_CLAUSE_PREFIX_GUARD = (
    r"(?!(?:AGR|SO|TKT|TASK|INC|CHG|PRB|REQ|WO|PO|INV|REF|MSG|TS|CR|SR|ISO|"
    r"NIST|CIS|AWS|PCI|SOC|CVE|CWE|RFC|FIPS|IEEE|OWASP|AZURE|GCP)-)"
)

_CLAUSE_HEADER_RE = re.compile(
    rf"^[ \t]*(?:"
    rf"(?:(?i:Clause|Section|Article|Schedule)|البند|المادة|الملحق)[ \t]+"
    rf"(?P<kw_code>[A-Za-z]?[0-9]{{1,4}}(?:\.[0-9A-Za-z]{{1,8}}){{0,6}}|{_STRUCT_CLAUSE_BODY})"
    rf"(?![A-Za-z0-9-])[^\n]*"
    rf"|(?i:Annex)[ \t]+(?P<annex_code>[A-Z](?:\.[0-9]{{1,3}}){{0,4}}|"
    rf"[0-9]{{1,3}}(?:\.[0-9A-Za-z]{{1,4}}){{0,4}})"
    rf"(?=[ \t]*(?:[.:\u2013\u2014-][ \t]*\S|[ \t]+[A-Z\u0600-\u06FF]))[^\n]*"
    rf"|{_NON_CLAUSE_PREFIX_GUARD}(?P<struct_code>{_STRUCT_CLAUSE_BODY})"
    rf"(?![A-Za-z0-9-])(?=[ \t]*(?:[.:\u2013\u2014-][ \t]*\S|[ \t]+[A-Z\u0600-\u06FF]))[^\n]*"
    rf"|(?!(?:P[0-4]|L[1-4]|S[0-4]|Q[1-4]|E[1-5])(?![.][0-9]))"
    rf"(?P<short_code>[A-Z][0-9]{{1,2}}(?:\.[0-9A-Za-z]{{1,6}}){{0,4}})"
    rf"(?=[ \t]*(?:[.:\u2013\u2014-][ \t]*\S|[ \t]+[A-Z\u0600-\u06FF]))[^\n]*"
    rf")",
    flags=re.MULTILINE,
)

_S_SECTION_HEADER_RE = re.compile(
    r"^[ \t]*(?P<s_code>S(?P<s_num>[1-9][0-9]?)(?:\.[0-9A-Za-z]{1,6}){0,4})"
    r"(?=[ \t]*(?:[.:\u2013\u2014-][ \t]*\S|[ \t]+[A-Z\u0600-\u06FF]))"
    r"(?P<s_rest>[^\n]*)",
    flags=re.MULTILINE,
)

_S_SEVERITY_HEADING_RE = re.compile(
    r"^[ \t]*[.:\u2013\u2014-]?[ \t]*(?i:"
    r"p[0-4](?:\b|[.:;\u2013\u2014-])"
    r"|(?:sev(?:erity)?|priority|prio)(?:[ \t-]*[1-4]\b|[ \t]+"
    r"(?:critical|urgent|high|medium|normal|low|major|minor)\b)"
    r"|(?:critical|urgent|emergency|catastrophic|high|medium|moderate|normal|"
    r"low|minor|major|cosmetic|informational)"
    r"(?:[ \t]+(?:severity|priority|incident|outage|alert|issue|ticket|event|"
    r"response|sla|fault|disruption)s?)?"
    r"|(?:outage|incident|severity|priority|response[ \t]+time)"
    r")(?:\b|[.:;\u2013\u2014-]|$)"
)

_INLINE_STRUCT_CODE_RE = re.compile(
    rf"(?<![A-Za-z0-9_-]){_NON_CLAUSE_PREFIX_GUARD}"
    rf"(?P<code>{_STRUCT_CLAUSE_BODY})(?![A-Za-z0-9-])"
)

_INLINE_LEGAL_CUE_RE = re.compile(
    r"(?i)(?:\b(?:pursuant[ \t]+to|under|per|follow(?:s|ing)?|governed[ \t]+by|"
    r"subject[ \t]+to|defined[ \t]+(?:in|under|by)|specified[ \t]+(?:in|under)|"
    r"set[ \t]+(?:out|forth)[ \t]+in|referenced[ \t]+in|in[ \t]+accordance[ \t]+with|"
    r"clause|section|article|schedule|provision|rule|code|terms[ \t]+of)|"
    r"(?:بموجب|وفق(?:\u0627\u064b|\u064b\u0627|\u0627)?[ \t]+ل(?:ـ)?|"
    r"وفق|حسب|تحت|لبند|البند|المادة|الملحق|الفقرة))"
    r"[\s:()\-\u2013\u2014]{1,16}$"
)

_DATE_WINDOW_RE = re.compile(
    r"(?i)(?:from|effective|valid\s+from|من)\s+(\d{4}-\d{2}-\d{2})\s+"
    r"(?:to|through|until|إلى|حتى)\s+(\d{4}-\d{2}-\d{2})"
)

_RATE_TIER_RE = re.compile(
    r"\b(STANDARD|AFTER_HOURS|WEEKEND_HOLIDAY|FRIDAY_PRAYER_WINDOW)\b"
    r"[\s:=$-]*(?:[A-Z]{3}\s*)?(\d+(?:\.\d{1,2})?)"
)

_AMOUNT_PAT = (
    r"(?<![0-9,.])(?:[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]{1,2})?"
    r"|[0-9]{1,6}(?:\.[0-9]{1,2})?)(?![0-9]|,[0-9]|\.[0-9])"
)
_CURR_PAT = r"(?:AUD|NZD|AED|SAR|QAR|BHD|KWD|OMR|USD|EUR|GBP|A\$|NZ\$|US\$|\$|ريال|درهم)"
_CURR_AMOUNT_PAT = (
    rf"(?:{_CURR_PAT}[ \t]*(?P<amt_pre>{_AMOUNT_PAT})"
    rf"|(?P<amt_post>{_AMOUNT_PAT})[ \t]*{_CURR_PAT})"
)
_HOURLY_SUFFIX_PAT = (
    r"(?:[ \t]*/[ \t]*(?i:hr|hour)s?(?![A-Za-z])"
    r"|[ \t]+(?i:per[ \t]+hour|hourly)(?![A-Za-z])"
    r"|[ \t]+(?:للساعة|في[ \t]+الساعة))"
)
_TIER_LABEL_PAT = (
    r"(?P<tier>"
    r"(?i:friday[ \t]+prayer(?:[ \t]+window)?"
    r"|weekend(?:[ \t]*/[ \t]*holiday)?"
    r"|public[ \t]+holiday"
    r"|after[- \t]+hours?"
    r"|out[- \t]+of[- \t]+hours?"
    r"|standard"
    r"|business[ \t]+hours?"
    r"|normal[ \t]+hours?)"
    r"|صلاة[ \t]+الجمعة"
    r"|(?:عطلة[ \t]+)?نهاية[ \t]+الأسبوع"
    r"|خارج[ \t]+(?:ساعات|أوقات)[ \t]+العمل"
    r"|القياسي|ساعات[ \t]+العمل[ \t]+الرسمية|ساعات[ \t]+العمل[ \t]+العادية|الساعات[ \t]+العادية"
    r")"
)
_TIER_SEARCH_RE = re.compile(_TIER_LABEL_PAT)
_NON_RATE_QUALIFIER_RE = re.compile(
    r"(?i)\b(?:cap|capped|retainer|penalty|penalties|credit|credits|maximum|minimum|"
    r"annual|annum|monthly|month|fixed|damages|fine|fines|covered|included|outside)\b"
)
_RATE_PASS1_RE = re.compile(
    rf"{_CURR_AMOUNT_PAT}{_HOURLY_SUFFIX_PAT}"
    rf"[ \t]*(?:\([ \t]*|(?i:for|during|in)[ \t]+)?{_TIER_LABEL_PAT}"
)
_RATE_PASS2_RE = re.compile(
    rf"{_TIER_LABEL_PAT}(?P<gap>[^.,;()\n]{{0,32}}?){_CURR_AMOUNT_PAT}{_HOURLY_SUFFIX_PAT}"
)
_RATE_PASS3_RE = re.compile(
    r"(?P<prefix>(?i:hourly[ \t]+(?:rate|fee|billing[ \t]+rate|charge)|rate[ \t]+per[ \t]+hour)"
    r"|سعر[ \t]+الساعة|الأجر[ \t]+للساعة)"
    rf"(?P<conn>[ \t]*(?:(?i:of|is|at)[ \t]+)?[:=-]?[ \t]*){_CURR_AMOUNT_PAT}"
)


def _canonicalize_tier_label(raw_tier: str) -> str:
    t = raw_tier.strip().casefold()
    if "friday" in t or "صلاة" in t:
        return "FRIDAY_PRAYER_WINDOW"
    if "weekend" in t or "holiday" in t or "نهاية" in t:
        return "WEEKEND_HOLIDAY"
    if "after" in t or "out" in t or "خارج" in t:
        return "AFTER_HOURS"
    return "STANDARD"


def _same_fragment_before(text: str, pos: int, max_chars: int = 28) -> str:
    start = max(0, pos - max_chars)
    chunk = text[start:pos]
    for sep in (".", ";", "\n"):
        idx = chunk.rfind(sep)
        if idx != -1:
            chunk = chunk[idx + 1 :]
    return chunk


def _same_fragment_after(text: str, pos: int, max_chars: int = 28) -> str:
    chunk = text[pos : pos + max_chars]
    for sep in (".", ";", "\n"):
        idx = chunk.find(sep)
        if idx != -1:
            chunk = chunk[:idx]
    return chunk


def _parse_positive_amount(raw_amt: str) -> Decimal | None:
    try:
        val = Decimal(raw_amt.replace(",", "")).quantize(Decimal("0.01"))
    except Exception:
        return None
    if not val.is_finite() or val <= Decimal("0.00"):
        return None
    return val


_HAS_DIGIT_RE = re.compile(r"\d")
_ARABIC_LETTER_RE = re.compile(
    r"[\u0600-\u065F\u066E-\u06D3\u06FA-\u06FF\uFB50-\uFDFF\uFE70-\uFEFF]"
)
_NON_LAM_PRES_RE = re.compile(r"[\uFB50-\uFDFF\uFE70-\uFEF4\uFEFD-\uFEFF]")
_ARABIC_RANGE_RE = re.compile(r"[\u0600-\u06FF]")
_LATIN_LETTER_RE = re.compile(r"[A-Za-z]")


def _extract_rate_overrides(seg_text: str) -> dict[str, Decimal]:
    if not _HAS_DIGIT_RE.search(seg_text):
        return {}
    rate_overrides: dict[str, Decimal] = {}
    claimed_spans: list[tuple[int, int]] = []

    def _is_claimed(span: tuple[int, int]) -> bool:
        s0, e0 = span
        return any(not (e0 <= cs or s0 >= ce) for cs, ce in claimed_spans)

    def _amt_group(m: re.Match[str]) -> tuple[str | None, tuple[int, int]]:
        if m.group("amt_pre") is not None:
            return m.group("amt_pre"), m.span("amt_pre")
        return m.group("amt_post"), m.span("amt_post")

    # Pass 0: Exact enum tokens (STANDARD AUD 245.00, etc.)
    for m0 in _RATE_TIER_RE.finditer(seg_text):
        amt = _parse_positive_amount(m0.group(2))
        if amt is None:
            continue
        rate_overrides[m0.group(1)] = amt
        claimed_spans.append(m0.span(2))

    # Pass 1: Amount + explicit hourly suffix + tight tier label
    for m1 in _RATE_PASS1_RE.finditer(seg_text):
        raw_amt, a_span = _amt_group(m1)
        if raw_amt is None or _is_claimed(a_span):
            continue
        if _NON_RATE_QUALIFIER_RE.search(_same_fragment_before(seg_text, m1.start(), 28)):
            continue
        amt = _parse_positive_amount(raw_amt)
        if amt is None:
            continue
        tier = _canonicalize_tier_label(m1.group("tier"))
        rate_overrides.setdefault(tier, amt)
        claimed_spans.append(a_span)

    # Pass 2: Tier label + tight bounded gap + amount + explicit hourly suffix
    for m2 in _RATE_PASS2_RE.finditer(seg_text):
        raw_amt, a_span = _amt_group(m2)
        if raw_amt is None or _is_claimed(a_span):
            continue
        gap = m2.group("gap")
        if _TIER_SEARCH_RE.search(gap) or _NON_RATE_QUALIFIER_RE.search(gap):
            continue
        if _NON_RATE_QUALIFIER_RE.search(_same_fragment_before(seg_text, m2.start(), 24)):
            continue
        amt = _parse_positive_amount(raw_amt)
        if amt is None:
            continue
        tier = _canonicalize_tier_label(m2.group("tier"))
        rate_overrides.setdefault(tier, amt)
        claimed_spans.append(a_span)

    # Pass 3: Explicit rate-phrase hourly prefix + currency-qualified amount
    for m3 in _RATE_PASS3_RE.finditer(seg_text):
        raw_amt, a_span = _amt_group(m3)
        if raw_amt is None or _is_claimed(a_span):
            continue
        before_28 = _same_fragment_before(seg_text, m3.start(), 28)
        after_28 = _same_fragment_after(seg_text, m3.end(), 28)
        if _NON_RATE_QUALIFIER_RE.search(before_28) or _NON_RATE_QUALIFIER_RE.search(after_28):
            continue
        amt = _parse_positive_amount(raw_amt)
        if amt is None:
            continue
        before_40 = _same_fragment_before(seg_text, m3.start(), 40)
        tier_matches = list(_TIER_SEARCH_RE.finditer(before_40))
        tier = (
            _canonicalize_tier_label(tier_matches[-1].group("tier")) if tier_matches else "STANDARD"
        )
        rate_overrides.setdefault(tier, amt)
        claimed_spans.append(a_span)

    return rate_overrides


def _extract_clause_header_code(match: re.Match[str]) -> str:
    if match.group("kw_code") is not None:
        return match.group("kw_code")
    if match.group("annex_code") is not None:
        return f"Annex {match.group('annex_code')}"
    if match.group("struct_code") is not None:
        return match.group("struct_code")
    short_code = match.group("short_code")
    assert short_code is not None
    return short_code


def _recover_s_section_headers(
    normalized: str,
    base_matches: list[re.Match[str]],
) -> list[tuple[int, str, bool]]:
    """Recover S1..S9 headings when an ascending S1->S2 non-severity progression exists."""
    merged: dict[int, tuple[str, bool]] = {
        m.start(): (_extract_clause_header_code(m), m.group("struct_code") is not None)
        for m in base_matches
    }
    s_candidates = [
        m
        for m in _S_SECTION_HEADER_RE.finditer(normalized)
        if _S_SEVERITY_HEADING_RE.match(m.group("s_rest")) is None
    ]
    top_s1 = [m for m in s_candidates if m.group("s_code") == "S1" and m.group("s_num") == "1"]
    top_s2 = [m for m in s_candidates if m.group("s_code") == "S2" and m.group("s_num") == "2"]
    has_ascending_progression = False
    if top_s1 and top_s2:
        m1 = top_s1[0]
        m2 = top_s2[-1]
        if m1.start() < m2.start():
            between = normalized[m1.end() : m2.start()]
            if "\n\n" in between or between.strip() != "" or len(m1.group("s_rest").strip()) >= 25:
                has_ascending_progression = True
    if has_ascending_progression:
        for sm in s_candidates:
            merged.setdefault(sm.start(), (sm.group("s_code"), False))
    return [(pos, code, is_struct) for pos, (code, is_struct) in sorted(merged.items())]


def _extract_inline_structured_segments(
    normalized: str,
    external_agreement_ref: str,
    *,
    max_total_chars: int = 4_000_000,
) -> list[tuple[str, str]]:
    """Fallback paragraph segmentation for prose SOWs declaring inline structured clause codes."""
    paras = [p.strip() for p in re.split(r"\n[ \t]*\n+", normalized) if p.strip()]
    if len(paras) == 1 and "\n" in normalized:
        lines = [ln.strip() for ln in normalized.splitlines() if ln.strip()]
        if len(lines) > 1:
            paras = lines

    prefix_codes: dict[str, set[str]] = {}
    prefix_para_indices: dict[str, set[int]] = {}
    cued_codes: set[str] = set()
    raw_matches_per_para: list[list[str]] = []

    for p_idx, para in enumerate(paras):
        seen_in_para: list[str] = []
        seen_set: set[str] = set()
        for m in _INLINE_STRUCT_CODE_RE.finditer(para):
            code = m.group("code")
            if code == external_agreement_ref:
                continue
            prefix = code.split("-", 1)[0]
            prefix_codes.setdefault(prefix, set()).add(code)
            prefix_para_indices.setdefault(prefix, set()).add(p_idx)
            ctx_before = para[max(0, m.start() - 48) : m.start()]
            if _INLINE_LEGAL_CUE_RE.search(ctx_before) is not None:
                cued_codes.add(code)
            if code not in seen_set:
                seen_set.add(code)
                seen_in_para.append(code)
        raw_matches_per_para.append(seen_in_para)

    valid_codes = {
        code
        for pfx, codes in prefix_codes.items()
        for code in codes
        if code in cued_codes or (len(codes) >= 2 and len(prefix_para_indices.get(pfx, set())) >= 2)
    }
    if not valid_codes:
        return []

    para_codes: list[list[str]] = [
        [c for c in p_codes if c in valid_codes] for p_codes in raw_matches_per_para
    ]
    para_langs: list[ClauseLanguage] = [_classify_clause_language(p) for p in paras]

    dedicated_codes: set[str] = set()
    dedicated_by_code_lang: set[tuple[str, ClauseLanguage]] = set()
    assigned_paras: dict[str, list[int]] = {}

    for idx, p_codes in enumerate(para_codes):
        if len(p_codes) == 1:
            code = p_codes[0]
            dedicated_codes.add(code)
            dedicated_by_code_lang.add((code, para_langs[idx]))
            assigned_paras.setdefault(code, []).append(idx)

    for idx, p_codes in enumerate(para_codes):
        if len(p_codes) < 2 or len(p_codes) > 4:
            continue
        p_lang = para_langs[idx]
        if all((c, p_lang) in dedicated_by_code_lang for c in p_codes):
            continue
        if all(c in dedicated_codes for c in p_codes) and (
            len(p_codes) >= 3 or p_lang == "bilingual"
        ):
            continue
        for c in p_codes:
            if (c, p_lang) in dedicated_by_code_lang:
                continue
            if c in dedicated_codes and (len(p_codes) >= 3 or p_lang == "bilingual"):
                continue
            assigned_paras.setdefault(c, []).append(idx)

    ordered_codes = sorted(assigned_paras.keys(), key=lambda c: min(assigned_paras[c]))
    segments: list[tuple[str, str]] = []
    emitted_chars = 0
    for code in ordered_codes:
        unique_indices = sorted(set(assigned_paras[code]))
        chunks: list[str] = []
        seen_chunks: set[str] = set()
        for idx in unique_indices:
            p_txt = paras[idx]
            if p_txt not in seen_chunks:
                seen_chunks.add(p_txt)
                chunks.append(p_txt)
        if chunks:
            joined = "\n\n".join(chunks)
            if emitted_chars + len(joined) > max_total_chars:
                break
            emitted_chars += len(joined)
            segments.append((code, joined))
    return segments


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
        total_ar = len(_ARABIC_LETTER_RE.findall(raw_line))
        non_lam_pres = len(_NON_LAM_PRES_RE.findall(raw_line)) if total_ar > 0 else 0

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
    try:
        start_utc = start_local.astimezone(UTC)
    except OverflowError:
        start_utc = datetime.min.replace(tzinfo=UTC)
    if end_date is None or end_date >= date.max:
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
    ar_count = len(_ARABIC_RANGE_RE.findall(stripped))
    lat_count = len(_LATIN_LETTER_RE.findall(stripped))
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
        "scope of managed services",
        "scope of services",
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

        headers = _recover_s_section_headers(
            normalized,
            list(_CLAUSE_HEADER_RE.finditer(normalized)),
        )
        segments: list[tuple[str, str]] = []
        only_struct_or_none = (not headers) or all(is_struct for _, _, is_struct in headers)
        if only_struct_or_none:
            inline_segs = _extract_inline_structured_segments(
                normalized,
                external_agreement_ref,
                max_total_chars=self._max_extracted_chars * 2,
            )
            header_codes = {code for _, code, _ in headers}
            if inline_segs and (not headers or len(inline_segs) > len(header_codes)):
                segments = inline_segs

        if not segments:
            if not headers:
                segments.append(("1.0", normalized))
            else:
                for idx, (seg_start, code, _) in enumerate(headers):
                    seg_end = headers[idx + 1][0] if (idx + 1) < len(headers) else len(normalized)
                    seg_text = normalized[seg_start:seg_end].strip()
                    if seg_text:
                        segments.append((code, seg_text))

        clauses: list[CanonicalContractClause] = []
        seen_codes: dict[str, int] = {}
        for raw_code, seg_text in segments:
            occurrence = seen_codes.get(raw_code, 0) + 1
            seen_codes[raw_code] = occurrence
            clause_code = raw_code if occurrence == 1 else f"{raw_code}.{occurrence}"

            rate_overrides = _extract_rate_overrides(seg_text)

            valid_from = default_valid_from
            valid_to = default_valid_to
            win_match = _DATE_WINDOW_RE.search(seg_text)
            if win_match:
                try:
                    s_date = date.fromisoformat(win_match.group(1))
                    e_date = date.fromisoformat(win_match.group(2))
                    if e_date >= s_date:
                        valid_from, valid_to = anchor_local_date_window(
                            s_date,
                            e_date,
                            timezone_iana,
                        )
                except (ValueError, OverflowError):
                    pass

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
