"""Zero-dependency html.parser chatter sanitizer and author_id internal-staff waiver gate."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

from graphlode.adapters.models import CanonicalChatterNote, ChatterEntityKind
from graphlode.adapters.msa_parser import (
    _NON_CLAUSE_PREFIX_GUARD,
    _STRUCT_CLAUSE_BODY,
    anchor_local_date_window,
    normalize_bilingual_text,
)

_SUPPRESSED_TAGS = frozenset({"script", "style", "template", "noscript"})
_BLOCK_TAGS = frozenset({"p", "br", "li", "div", "tr", "blockquote", "h1", "h2", "h3", "h4"})

_WAIVER_KEYWORDS = (
    "fee waived",
    "fees waived",
    "waive after hours",
    "waive fee",
    "waived at no charge",
    "no charge",
    "goodwill waiver",
    "complimentary waiver",
    "إعفاء من الرسوم",
    "اعفاء من الرسوم",
    "بدون رسوم",
    "إعفاء رسوم",
    "استثناء من البند",
)

_HARAKAT_RE = re.compile(r"[\u064b-\u065f\u0670]")
_APOSTROPHE_FOLD_TABLE = str.maketrans({"\u2018": "'", "\u2019": "'", "\u02bc": "'"})
_DASH_FOLD_RE = re.compile(r"[-\u2013\u2014]+")
_COLLAPSE_WS_RE = re.compile(r"\s+")

_NEG_AUX = (
    r"(?:not|never|cannot|can't|can[ ]+not|won't|will[ ]+not|wouldn't|would[ ]+not|"
    r"couldn't|could[ ]+not|shouldn't|should[ ]+not|does[ ]+not|doesn't|"
    r"do[ ]+not|don't|did[ ]+not|didn't|isn't|is[ ]+not|aren't|are[ ]+not|"
    r"wasn't|was[ ]+not|weren't|were[ ]+not|hasn't|has[ ]+not|haven't|have[ ]+not|"
    r"hadn't|had[ ]+not|unable[ ]+to|decline[ds]?[ ]+to|refuse[ds]?[ ]+to)"
)

_WAIVER_NEGATION_RE = re.compile(
    rf"(?:\b(?:"
    rf"{_NEG_AUX}[ ]+(?:yet[ ]+)?(?:(?:be|been|being)[ ]+)?(?:"
    rf"waiv(?:e[ds]?|ing)|grant(?:ed|ing)?|approv(?:e[ds]?|ing)|"
    rf"extend(?:ed|ing)?|honor(?:ed|ing)?|honour(?:ed|ing)?|"
    rf"exclud(?:e[ds]?|ing)|omit(?:s|ted|ting)?|write[ ]+off|written[ ]+off|"
    rf"absorb(?:ed|ing)?|zero[ ]+bill(?:ed|ing)?)"
    rf"|{_NEG_AUX}[ ]+(?:yet[ ]+)?(?:(?:be|been|being)[ ]+)?"
    rf"(?:remov(?:e[ds]?|ing)|suppress(?:ed|ing)?|hold(?:ing)?[ ]+back|keep(?:ing)?[ ]+off)"
    rf"(?:[ ][a-z0-9']+){{0,4}}[ ](?:invoice|invoices|invoicing|billing|bill)"
    rf"|{_NEG_AUX}[ ]+(?:yet[ ]+)?(?:(?:be|been|being)[ ]+)?"
    rf"(?:authoriz(?:e[ds]?|ing)|authoris(?:e[ds]?|ing)|issue[ds]?|confirm(?:ed|ing)?)"
    rf"(?:[ ][a-z0-9']+){{0,3}}[ ]"
    rf"(?:waiver|concession|goodwill|courtesy[ ]+credit|fee[ ]+relief|no[ ]+charge)"
    rf"|not[ ]+(?:a[ ]+(?:waiver|concession|courtesy|goodwill|credit)"
    rf"|waived|waiving|approved|authorized|authorised|eligible|applicable|"
    rf"complimentary|free|no[ ]+charge)"
    rf"|no[ ]+(?:waiver|concession|goodwill|fee[ ]+relief|credit)"
    rf"|(?:waiver|concession|credit|request|goodwill|exception|relief|discount|adjustment|exemption)"
    rf"(?:[ ]+[a-z0-9']+){{0,3}}"
    rf"(?:[ ]+(?:is|are|was|were|has[ ]+been|have[ ]+been|had[ ]+been))?[ ]+"
    rf"(?:denied|declined|refused|rejected|revoked|cancelled|canceled|withdrawn)"
    rf"|(?:waiver|concession|credit|request|goodwill|exception|relief|discount|adjustment|exemption)"
    rf"(?:[ ]+[a-z0-9']+){{0,3}}[ ]+{_NEG_AUX}[ ]+(?:yet[ ]+)?(?:(?:be|been|being)[ ]+)?"
    rf"(?:approved|authorized|authorised|issued|confirmed|granted)"
    rf"|(?:denied|declined|refused|rejected|revoked|withdrew|withdrawn)"
    rf"[ ]+(?:(?:the|this|any|a)[ ]+)?"
    rf"(?:waiver|concession|credit|request|goodwill|exception|relief|discount|adjustment|exemption)"
    rf"|(?:remains?|stays?|still|fully|is|are)[ ]+billable"
    rf"|(?:bill(?:able|ed)?|charg(?:e[ds]?|eable))[ ]+as[ ]+(?:normal|usual|standard)"
    rf"|(?:must|will|has[ ]+to|have[ ]+to|is[ ]+to|are[ ]+to)[ ]+be[ ]+(?:billed|invoiced|charged)"
    rf")\b"
    rf"|^[ ]*(?:denied|declined|refused|rejected)[.! ]*$"
    rf"|(?:مرفوض(?:ة)?|لا[ ]+يشمل[ ]+(?:ال)?[إا]عفاء|لا[ ]+(?:يوجد[ ]+)?(?:ال)?(?:[إا]عفاء|تنازل)|"
    rf"غير[ ]+مشمول[ ]+بال[إا]عفاء|يخضع[ ]+للفوترة|تخضع[ ]+للفوترة|"
    rf"رفض[ ]+(?:طلب[ ]+)?(?:ال)?(?:[إا]عفاء|تنازل)|"
    rf"لا[ ]+يمكن[ ]+(?:ال)?(?:[إا]عفاء|تنازل|استبعاد)|"
    rf"(?:لم|لا|لن)[ ]+(?:يتم|تتم)[ ]+(?:الموافقة[ ]+على[ ]+)?(?:ال)?(?:[إا]عفاء|تنازل|استبعاد)|"
    rf"عدم[ ]+(?:ال)?(?:[إا]عفاء|تنازل)))"
)

_WAIVER_NL_RE = re.compile(
    r"(?:\b(?:"
    r"waiv(?:e[ds]?|ing)(?:[ ][a-z0-9']+){0,3}[ ]"
    r"(?:fee|fees|labour|labor|hour|hours|charge|charges|cost|costs|callout|callouts|"
    r"overtime|after[ ]+hours|weekend|variation|billing|invoice)"
    r"|(?:fee|fees|labour|labor|hour|hours|charge|charges|callout|overtime|"
    r"after[ ]+hours|variation)(?:[ ][a-z0-9']+){0,2}[ ]"
    r"(?:(?:is|are|has[ ]+been|have[ ]+been|will[ ]+be)[ ]+)?waived"
    r"|(?:do[ ]+not|don't|not[ ]+to[ ]+be)[ ]+(?:bill(?:ed)?|invoic(?:e|ed)|charg(?:e|ed))"
    r"|(?:exclud(?:e[ds]?|ing)|omit(?:s|ted|ting)?|remov(?:e[ds]?|ing)|"
    r"hold(?:ing)?[ ]+back|suppress(?:ed|ing)?|keep(?:ing)?[ ]+off)"
    r"(?:[ ][a-z0-9']+){0,4}[ ](?:invoice|invoices|invoicing|billing|bill)"
    r"|non[ ]+billable|unbillable|write[ ]+off|written[ ]+off|zero[ ]+bill(?:ed|ing)?"
    r"|absorb(?:ed|ing)?[ ]+(?:the[ ]+)?(?:cost|hours|fee|fees|callout)"
    r"|(?:goodwill|courtesy|complimentary|discretionary|commercial|fee|billing|no[ ]+charge)"
    r"[ ]+(?:waiver|concession|credit|relief|adjustment|absorption|exception|gesture)"
    r"|(?:grant(?:ed|ing)?|approv(?:e[ds]?|ing)|confirm(?:ed|ing)?|"
    r"authoriz(?:e[ds]?|ing)|authoris(?:e[ds]?|ing)|issue[ds]?|extend(?:ed|ing)?)"
    r"(?:[ ][a-z0-9']+){0,3}[ ]"
    r"(?:waiver|concession|goodwill|courtesy[ ]+credit|fee[ ]+relief|no[ ]+charge)"
    r"|fee[ ]+relief|complimentary[ ]+(?:support|callout|service|work)"
    r"|at[ ]+no[ ]+(?:cost|charge|fee)|free[ ]+of[ ]+charge|charge[ ]+free"
    r")\b"
    r"|(?:مجاملة|عدم[ ]+الفوترة|لا[ ]+يفوتر|لا[ ]+تتم[ ]+الفوترة|بدون[ ]+مقابل|"
    r"مجان(?:\u0627\u064b|\u064b\u0627|\u0627)?|"
    r"تنازل[ ]+عن[ ]+الرسوم|ال[إا]عفاء[ ]+من[ ]+الرسوم|استبعاد[ ]+من[ ]+الفاتورة|"
    r"خصم[ ]+حسن[ ]+نية|رصيد[ ]+مجاملة))"
)

_LAPSED_WAIVER_RE = re.compile(
    r"(?:\b(?:waiver|concession|credit|goodwill|relief|exemption|approval|exception)"
    r"(?:[: ]+|[^.!?\n]{1,56}?[ ])(?:(?:has|had|is|was)[ ]+)?"
    r"(?:expired|lapsed|ended|terminated|no[ ]+longer[ ]+valid)\b"
    r"|\b(?:expired|lapsed|outdated|superseded)[ ]"
    r"(?:waiver|concession|goodwill|credit|approval|exemption)\b"
    r"|(?:انتهت[ ]+صلاحية|منتهي[ ]+الصلاحية|انتهى[ ]+ال[إا]عفاء|انتهى[ ]+التنازل))"
)

_LAPSED_STATUS_RE = re.compile(
    r"(?:\b(?:already|previously|has|had|is|was|now)[ ]+(?:expired|lapsed)\b"
    r"|\b(?:expired|lapsed)[ ]+(?:last|yesterday|previously|earlier|in[ ]+|on[ ]+)\b"
    r"|\bno[ ]+longer[ ]+valid\b)"
)

_CLAUSE_REF_KW_RE = re.compile(
    rf"(?:(?i:Clause|Section|Article|Schedule)|البند|المادة|الملحق)[ \t]+"
    rf"(?P<kw_code>[A-Za-z]?[0-9]{{1,4}}(?:\.[0-9A-Za-z]{{1,8}}){{0,6}}|{_STRUCT_CLAUSE_BODY})"
    rf"(?![A-Za-z0-9-])"
    rf"|(?i:Annex)[ \t]+(?P<annex_code>[A-Z](?:\.[0-9]{{1,3}}){{0,4}}|"
    rf"[0-9]{{1,3}}(?:\.[0-9A-Za-z]{{1,4}}){{0,4}})(?![A-Za-z0-9-])"
)
_CLAUSE_REF_CUED_RE = re.compile(
    rf"(?i:\b(?:per|under|see)[ \t]+)(?:"
    rf"{_NON_CLAUSE_PREFIX_GUARD}(?P<cued_struct>{_STRUCT_CLAUSE_BODY})(?![A-Za-z0-9-])"
    rf"|(?P<cued_s>S[1-9][0-9]?(?:\.[0-9A-Za-z]{{1,6}}){{0,4}})(?![A-Za-z0-9-]|\.[0-9A-Za-z])"
    rf"(?![ \t\n]*(?:[:,/(\u2013\u2014-][ \t]*|[ \t\n]+)(?i:p[0-4]|sev(?:erity)?[ \t-]*[1-4]|"
    rf"incidents?|outages?|severit(?:y|ies)|priorit(?:y|ies)|"
    rf"tickets?|alerts?|slas?|responses?|critical|urgent|high|medium|low|major|minor)\b)"
    rf"|(?!S[0-9])(?!(?:P[0-4]|L[1-4]|Q[1-4]|E[1-5])(?![.][0-9]))"
    rf"(?P<cued_short>[A-Z][0-9]{{1,2}}(?:\.[0-9A-Za-z]{{1,6}}){{0,4}})(?![A-Za-z0-9-])"
    rf")"
)
_CLAUSE_REF_BARE_STRUCT_RE = re.compile(
    rf"\b{_NON_CLAUSE_PREFIX_GUARD}(?P<bare_code>{_STRUCT_CLAUSE_BODY})(?![A-Za-z0-9-])"
)


def _normalize_waiver_text(text: str) -> str:
    folded = text.translate(_APOSTROPHE_FOLD_TABLE)
    folded = _HARAKAT_RE.sub("", folded)
    folded = _DASH_FOLD_RE.sub(" ", folded)
    folded = _COLLAPSE_WS_RE.sub(" ", folded).strip()
    return folded.casefold()


def _parse_iso_date_safe(raw: str) -> date | None:
    try:
        parsed = date.fromisoformat(raw)
    except ValueError:
        return None
    if parsed <= date.min or parsed >= date.max:
        return None
    return parsed


def _extract_clause_ref(
    sanitized: str,
    *,
    external_agreement_ref: str | None,
    external_event_ref: str | None,
) -> str | None:
    excluded = {r for r in (external_agreement_ref, external_event_ref) if r}
    kw_match = _CLAUSE_REF_KW_RE.search(sanitized)
    if kw_match is not None:
        if kw_match.group("annex_code") is not None:
            return f"Annex {kw_match.group('annex_code')}"
        return kw_match.group("kw_code")
    for cued_m in _CLAUSE_REF_CUED_RE.finditer(sanitized):
        cand = cued_m.group("cued_struct") or cued_m.group("cued_s") or cued_m.group("cued_short")
        if cand and cand not in excluded:
            return cand
    for bare_m in _CLAUSE_REF_BARE_STRUCT_RE.finditer(sanitized):
        cand = bare_m.group("bare_code")
        if cand and cand not in excluded:
            return cand
    return None


_WAIVER_DATES_RE = re.compile(
    r"(?i)(?:(?:valid|effective)[ \t]+from|from|effective|valid|between|من)[ \t]{1,8}"
    r"(\d{4}-\d{2}-\d{2})[ \t]{1,8}"
    r"(?:to|through|until|and|إلى|حتى)[ \t]{1,8}(\d{4}-\d{2}-\d{2})"
)

_WAIVER_SINGLE_EXPIRY_RE = re.compile(
    r"(?i)(?:\b(?:expir(?:e[sd]?|y|ation)(?:[ \t]{1,4}(?:on|date))?"
    r"|laps(?:e[sd]?)(?:[ \t]{1,4}on)?"
    r"|(?:valid|effective)[ \t]{1,4}(?:through|until|till|to)"
    r"|end(?:s|ed)?(?:[ \t]{1,4}on)?)"
    r"|(?<!\w)(?:ينتهي(?:[ \t]{1,4}في)?|تنتهي[ \t]{1,4}صلاحيته(?:[ \t]{1,4}في)?|"
    r"انتهى(?:[ \t]{1,4}في)?|انتهت(?:[ \t]{1,4}صلاحيته)?(?:[ \t]{1,4}في)?|"
    r"ساري[ \t]{1,4}حتى|صالح[ \t]{1,4}حتى))"
    r"(?:[ \t]{0,8}:[ \t]{0,8}|[ \t]{1,8})(\d{4}-\d{2}-\d{2})"
)


def _resolve_waiver_window(
    *,
    sanitized: str,
    normalized_waiver: str,
    service_timestamp: datetime,
    message_timestamp: datetime | None,
    timezone_iana: str,
    default_waiver_days: int,
) -> tuple[datetime, datetime | None]:
    svc_utc = (
        service_timestamp.astimezone(UTC)
        if service_timestamp.tzinfo is not None
        else service_timestamp.replace(tzinfo=UTC)
    )
    msg_utc = (
        (
            message_timestamp.astimezone(UTC)
            if message_timestamp.tzinfo is not None
            else message_timestamp.replace(tzinfo=UTC)
        )
        if message_timestamp is not None
        else svc_utc
    )
    tz = ZoneInfo(timezone_iana)
    svc_local_date = svc_utc.astimezone(tz).date()
    msg_local_date = msg_utc.astimezone(tz).date()
    prev_local_day = svc_local_date - timedelta(days=1)

    date_scan_text = _COLLAPSE_WS_RE.sub(" ", _HARAKAT_RE.sub("", sanitized))

    valid_spans: list[tuple[date, date]] = []
    has_invalid_or_inverted_date = False
    for m_span in _WAIVER_DATES_RE.finditer(date_scan_text):
        s_date = _parse_iso_date_safe(m_span.group(1))
        e_date = _parse_iso_date_safe(m_span.group(2))
        if s_date is None or e_date is None:
            has_invalid_or_inverted_date = True
            continue
        if e_date >= s_date:
            valid_spans.append((s_date, e_date))
        else:
            has_invalid_or_inverted_date = True

    single_exp_dates: list[date] = []
    for m_exp in _WAIVER_SINGLE_EXPIRY_RE.finditer(date_scan_text):
        parsed_exp = _parse_iso_date_safe(m_exp.group(1))
        if parsed_exp is not None:
            single_exp_dates.append(parsed_exp)
        else:
            has_invalid_or_inverted_date = True

    best_span = max(valid_spans, key=lambda pair: (pair[1], pair[0])) if valid_spans else None
    best_exp = max(single_exp_dates) if single_exp_dates else None

    if best_span is not None and (best_exp is None or best_span[1] >= best_exp):
        return anchor_local_date_window(best_span[0], best_span[1], timezone_iana)

    if best_exp is not None:
        if best_exp >= svc_local_date:
            start_date = min(svc_local_date, msg_local_date, best_exp)
        else:
            start_date = min(msg_local_date, best_exp)
        return anchor_local_date_window(start_date, best_exp, timezone_iana)

    if (
        has_invalid_or_inverted_date
        or _LAPSED_WAIVER_RE.search(normalized_waiver) is not None
        or _LAPSED_STATUS_RE.search(normalized_waiver) is not None
    ):
        return anchor_local_date_window(prev_local_day, prev_local_day, timezone_iana)

    valid_from = min(svc_utc, msg_utc)
    return valid_from, valid_from + timedelta(days=default_waiver_days)


class _SafeHtmlStripper(HTMLParser):
    """Stdlib HTMLParser stripping script/style/template subtrees, comments, and markup."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._suppressed_depth = 0
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        _ = attrs
        lower = tag.lower()
        if lower in _SUPPRESSED_TAGS:
            self._suppressed_depth += 1
        elif self._suppressed_depth == 0 and lower in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in _SUPPRESSED_TAGS and self._suppressed_depth > 0:
            self._suppressed_depth -= 1
        elif self._suppressed_depth == 0 and lower in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        _ = attrs
        lower = tag.lower()
        if self._suppressed_depth == 0 and lower in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._suppressed_depth == 0:
            self._chunks.append(data)

    def handle_comment(self, data: str) -> None:
        _ = data

    def get_text(self) -> str:
        raw = "".join(self._chunks)
        return normalize_bilingual_text(raw)


def strip_untrusted_html(raw_html: str) -> str:
    """Strip scripts, styles, comments, and HTML tags from untrusted chatter bodies."""
    if not raw_html:
        return ""
    stripper = _SafeHtmlStripper()
    stripper.feed(raw_html)
    stripper.close()
    return stripper.get_text()


class ChatterSanitizer:
    """Sanitizes mail.message bodies and enforces the author_id Internal-Staff Waiver Gate."""

    def __init__(self, *, default_waiver_days: int = 30) -> None:
        if default_waiver_days < 1:
            raise ValueError("default_waiver_days must be >= 1")
        self._default_waiver_days = default_waiver_days

    def parse_message(
        self,
        *,
        tenant_id: str,
        external_system: str,
        external_message_ref: str,
        external_source_model: str,
        raw_body_html: str,
        author_partner_ref: str | None,
        internal_staff_partner_to_emp: Mapping[str, str],
        service_timestamp: datetime,
        timezone_iana: str,
        external_event_ref: str | None = None,
        external_agreement_ref: str | None = None,
        write_date: datetime | None = None,
        message_timestamp: datetime | None = None,
    ) -> CanonicalChatterNote:
        sanitized = strip_untrusted_html(raw_body_html)
        emp_ref = (
            internal_staff_partner_to_emp.get(author_partner_ref)
            if author_partner_ref is not None
            else None
        )
        is_internal_staff = emp_ref is not None

        entity_kind: ChatterEntityKind = "chatter_message"
        waived_clause_ref: str | None = None
        valid_from = service_timestamp
        valid_to: datetime | None = None

        normalized_waiver = _normalize_waiver_text(sanitized)
        has_waiver_signal = (
            any(kw in normalized_waiver for kw in _WAIVER_KEYWORDS)
            or _WAIVER_NL_RE.search(normalized_waiver) is not None
            or _LAPSED_WAIVER_RE.search(normalized_waiver) is not None
        )
        is_denied = _WAIVER_NEGATION_RE.search(normalized_waiver) is not None

        if is_internal_staff and has_waiver_signal and not is_denied:
            valid_from, valid_to = _resolve_waiver_window(
                sanitized=sanitized,
                normalized_waiver=normalized_waiver,
                service_timestamp=service_timestamp,
                message_timestamp=message_timestamp,
                timezone_iana=timezone_iana,
                default_waiver_days=self._default_waiver_days,
            )

            clause_code = _extract_clause_ref(
                sanitized,
                external_agreement_ref=external_agreement_ref,
                external_event_ref=external_event_ref,
            )
            if clause_code and external_agreement_ref:
                entity_kind = "waiver"
                waived_clause_ref = f"{external_agreement_ref}:clause:{clause_code}"
            else:
                entity_kind = "chatter_promise"

        digest_input = (
            f"{entity_kind}|{is_internal_staff}|{emp_ref or ''}|"
            f"{waived_clause_ref or ''}|{valid_from.isoformat()}|"
            f"{valid_to.isoformat() if valid_to else 'infinity'}|{sanitized}"
        )
        content_sha = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()

        return CanonicalChatterNote(
            tenant_id=tenant_id,
            external_system=external_system,
            external_message_ref=external_message_ref,
            external_source_model=external_source_model,
            external_event_ref=external_event_ref,
            external_agreement_ref=external_agreement_ref,
            waived_clause_ref=waived_clause_ref,
            author_is_internal_staff=is_internal_staff,
            author_employee_ref=emp_ref,
            entity_kind=entity_kind,
            valid_from=valid_from,
            valid_to=valid_to,
            sanitized_text=sanitized,
            content_sha256=content_sha,
            write_date=write_date,
        )
