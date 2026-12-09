"""Zero-dependency html.parser chatter sanitizer and author_id internal-staff waiver gate."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from html.parser import HTMLParser

from graphlode.adapters.models import CanonicalChatterNote, ChatterEntityKind
from graphlode.adapters.msa_parser import anchor_local_date_window, normalize_bilingual_text

_SUPPRESSED_TAGS = frozenset({"script", "style", "template", "noscript"})
_BLOCK_TAGS = frozenset({"p", "br", "li", "div", "tr", "blockquote", "h1", "h2", "h3", "h4"})

_WAIVER_KEYWORDS = (
    "fee waived",
    "fees waived",
    "waive after-hours",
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

_CLAUSE_REF_RE = re.compile(
    r"(?i)(?:Clause|Section|Article|Schedule|البند|المادة|الملحق)\s+([0-9]+(?:\.[0-9A-Za-z]+)*)\b"
)

_WAIVER_DATES_RE = re.compile(
    r"(?i)(?:from|effective|valid|between|من)\s+(\d{4}-\d{2}-\d{2})\s+"
    r"(?:to|through|until|and|إلى|حتى)\s+(\d{4}-\d{2}-\d{2})"
)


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

        lowered = sanitized.casefold()
        if is_internal_staff and any(kw in lowered for kw in _WAIVER_KEYWORDS):
            date_match = _WAIVER_DATES_RE.search(sanitized)
            if date_match:
                s_date = date.fromisoformat(date_match.group(1))
                e_date = date.fromisoformat(date_match.group(2))
                if e_date >= s_date:
                    valid_from, valid_to = anchor_local_date_window(
                        s_date,
                        e_date,
                        timezone_iana,
                    )
                else:
                    valid_to = service_timestamp + timedelta(days=self._default_waiver_days)
            else:
                valid_to = service_timestamp + timedelta(days=self._default_waiver_days)

            clause_match = _CLAUSE_REF_RE.search(sanitized)
            if clause_match and external_agreement_ref:
                clause_code = clause_match.group(1)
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
