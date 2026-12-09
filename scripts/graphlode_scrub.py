#!/usr/bin/env python3
"""Standalone Python 3.12 stdlib-only customer jump-box PII scrubber CLI (graphlode_scrub.py).

Zero top-level third-party imports and zero graphlode.* imports. Applies allowlist-inverted
HMAC-SHA256 pseudonymization anchored on commercial_partner_id across structured JSON/JSONL,
HTML chatter, and bilingual EN/AR contracts while preserving relational/temporal joins.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import html
import io
import json
import os
import re
import secrets
import sys
import unicodedata
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

_ALLOWED_ROOT_FILES = frozenset(
    {
        "manifest.json",
        "employees.jsonl",
        "partners.jsonl",
        "agreements.jsonl",
        "work_events.jsonl",
        "timesheets.jsonl",
        "chatter.jsonl",
        "studio_mappings.jsonl",
    }
)

_STRUCTURAL_SKIP_KEYS = frozenset(
    {
        "id",
        "parent_id",
        "commercial_partner_id",
        "partner_id",
        "tenant_id",
        "tenant_slug",
        "agreement_id",
        "agreement_ref",
        "external_agreement_ref",
        "event_id",
        "event_ref",
        "external_event_ref",
        "employee_id",
        "engineer_id",
        "engineer_slug",
        "external_engineer_ref",
        "external_timesheet_ref",
        "external_message_ref",
        "external_entity_ref",
        "external_tenant_ref",
        "external_clause_ref",
        "external_system",
        "source_model",
        "external_source_model",
        "model",
        "res_id",
        "author_id",
        "author_employee_ref",
        "author_is_internal_staff",
        "is_company",
        "active",
        "archetype",
        "currency_code",
        "work_calendar_code",
        "timezone_iana",
        "tz",
        "holiday_dates",
        "regulatory_profile",
        "required_clearances",
        "held_clearances",
        "skill_tags",
        "allowed_tenant_ids",
        "ci_asset_refs",
        "priority",
        "priority_level",
        "escalation_tier",
        "clause_code",
        "clause_category",
        "language",
        "waived_clause_ref",
        "contract_attachments",
        "contract_files",
        "tenants",
        "format_version",
        "exported_at",
        "date",
        "date_start",
        "date_end",
        "date_order",
        "validity_date",
        "create_date",
        "write_date",
        "valid_from",
        "valid_to",
        "service_timestamp",
        "authoritative_sla_due_at",
        "sla_deadline",
        "date_deadline",
        "monthly_mrr",
        "target_ehr_floor",
        "prepaid_hours_cap",
        "hours",
        "unit_amount",
        "hourly_cost",
        "loaded_hourly_cost",
        "shift_minutes_free",
        "rate_card_matrix",
        "field_aliases",
        "value_maps",
        "defaults",
    }
)

_STEM_STOPWORDS = frozenset(
    {
        "standard",
        "support",
        "service",
        "services",
        "managed",
        "security",
        "global",
        "group",
        "systems",
        "solutions",
        "holdings",
        "financial",
        "company",
        "enterprise",
        "clause",
        "section",
        "schedule",
        "article",
        "agreement",
        "waiver",
        "contract",
        "scope",
    }
)

_LEGAL_SUFFIX_RE = re.compile(
    r"(?i)\s+(?:pty\.?\s+ltd\.?|limited|ltd\.?|fz-llc|llc|pjsc|psc|inc\.?|corp\.?|"
    r"financial\s+holdings|holdings|ش\.ذ\.م\.م|ذ\.م\.م|ش\.م\.ع)\s*$"
)

_BIDI_AND_TATWEEL_TABLE = str.maketrans(
    {
        "\u0640": None,
        "\u200e": None,
        "\u200f": None,
        "\u202a": None,
        "\u202b": None,
        "\u202c": None,
        "\u202d": None,
        "\u202e": None,
        "\u2066": None,
        "\u2067": None,
        "\u2068": None,
        "\u2069": None,
    }
)
_ARABIC_DIGITS_TABLE = str.maketrans(
    "\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669"
    "\u06f0\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9",
    "01234567890123456789",
)
_BRACKET_MIRROR_TABLE = str.maketrans("()[]{}", ")(][}{")
_LTR_ISLAND_RE = re.compile(
    r"[A-Za-z0-9$%+][A-Za-z0-9$%+.,:/_-]*(?: +[A-Za-z0-9$%+][A-Za-z0-9$%+.,:/_-]*)*"
)
_HORIZ_SPACE_RE = re.compile(r"[ \t]+")

_ISO_DATE_OR_TS_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)?\b"
)
_CURR_CODES = r"(?:AUD|NZD|AED|SAR|QAR|BHD|KWD|OMR|USD|EUR|GBP)"
_CURRENCY_PREFIX_RE = re.compile(
    rf"(?:(?<![A-Za-z0-9]){_CURR_CODES}|NZ\$|A\$|\$)\s*\d[\d,]*(?:\.\d{{1,3}})?\b"
)
_CURRENCY_SUFFIX_RE = re.compile(
    rf"\b\d[\d,]*(?:\.\d{{1,3}})?\s*{_CURR_CODES}\b"
)

_MAILTO_RE = re.compile(r"(?i)mailto:([^\s\"'<>?]+)")
_TEL_RE = re.compile(r"(?i)tel:([+\d][\d\s().-]{5,22})")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24}")
_IBAN_RE = re.compile(
    r"\b[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]{4}){3,7}(?:[ -]?[A-Z0-9]{1,4})?\b"
)
_VAT15_RE = re.compile(
    r"(?<!\d)(?:\d{15}|\d{3}[ -]\d{4}[ -]\d{4}[ -]\d{4})(?!\d)"
)
_ABN11_RE = re.compile(r"(?<!\d)\d{2}(?:[ -]?\d{3}){3}(?!\d)")
_PHONE_RE = re.compile(
    r"(?:(?<!\w)\+(?:61|64|971|966)(?:[ -]?\d){7,11}(?!\d)"
    r"|\b0(?:4\d{2}|5\d)(?:[ -]?\d){6,8}\b)"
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


def _hmac_token(salt: bytes, domain_tag: str) -> str:
    return hmac.new(salt, domain_tag.encode("utf-8"), hashlib.sha256).hexdigest()[:10].upper()


def _normalize_compact_id(raw: str) -> str:
    digits = raw.translate(_ARABIC_DIGITS_TABLE)
    return re.sub(r"[\s().-]+", "", digits).upper()


def _extract_company_stems(full_name: str) -> list[str]:
    norm = normalize_bilingual_text(full_name).strip()
    if not norm:
        return []
    candidates: list[str] = [norm]
    cur = norm
    while True:
        stripped = _LEGAL_SUFFIX_RE.sub("", cur).strip(" ,.-")
        if not stripped or stripped == cur:
            break
        cur = stripped
        if len(cur) >= 4:
            words = cur.split()
            if len(words) > 1 or cur.casefold() not in _STEM_STOPWORDS:
                candidates.append(cur)
    return candidates


def _compile_alias_regex(alias: str) -> re.Pattern[str]:
    parts = [re.escape(p) for p in alias.split() if p]
    body = r"\s+".join(parts)
    return re.compile(
        rf"(?<![A-Za-z0-9_\u0600-\u06FF]){body}(?![A-Za-z0-9_\u0600-\u06FF])",
        flags=re.IGNORECASE,
    )


class _JumpBoxScrubber:
    """Two-pass commercial_partner_id-consistent HMAC-SHA256 scrubber."""

    def __init__(self, salt: bytes) -> None:
        self._salt = salt
        self._nonce = secrets.token_hex(16)
        self._sentinel_split_re = re.compile(
            rf"(__GL_(?:KEEP|TOK)_{self._nonce}_\d+__)"
        )
        self.escrow_reverse_map: dict[str, str] = {}
        self._alias_map: dict[str, str] = {}
        self._compiled_aliases: list[tuple[re.Pattern[str], str]] = []
        self._partner_tokens: dict[str, dict[str, str]] = {}
        self._employee_tokens: dict[str, dict[str, str]] = {}

    def _record_token(self, token: str, raw_original: str) -> str:
        if raw_original and token not in self.escrow_reverse_map:
            self.escrow_reverse_map[token] = raw_original
        return token

    def _add_alias(self, surface: str, replacement: str) -> None:
        cleaned = surface.strip()
        if len(cleaned) < 3:
            return
        variants = {
            cleaned,
            normalize_bilingual_text(cleaned),
            html.escape(cleaned, quote=False),
            html.escape(cleaned, quote=True),
        }
        for var in variants:
            v_clean = var.strip()
            if len(v_clean) >= 3 and v_clean not in self._alias_map:
                self._alias_map[v_clean] = replacement

    def index_entities(
        self,
        partners: Sequence[Mapping[str, Any]],
        employees: Sequence[Mapping[str, Any]],
    ) -> None:
        parent_map: dict[str, str] = {}
        comm_map: dict[str, str] = {}
        for prow in partners:
            pid = str(prow["id"])
            if prow.get("commercial_partner_id") not in (None, False, ""):
                comm_map[pid] = str(prow["commercial_partner_id"])
            if prow.get("parent_id") not in (None, False, ""):
                parent_map[pid] = str(prow["parent_id"])

        def _resolve_root_comm(pid: str) -> str:
            visited: set[str] = set()
            cur = comm_map.get(pid, pid)
            while cur in parent_map and cur not in visited:
                visited.add(cur)
                nxt = comm_map.get(parent_map[cur], parent_map[cur])
                if nxt == cur:
                    break
                cur = nxt
            return comm_map.get(cur, cur)

        for prow in partners:
            pid = str(prow["id"])
            root_comm = _resolve_root_comm(pid)
            org_hex = _hmac_token(self._salt, f"org:{root_comm}")
            org_tok = f"ORG_{org_hex}"
            org_domain = f"org-{org_hex.lower()}.scrubbed.invalid"
            is_comp = bool(prow.get("is_company", False))

            raw_name = str(prow.get("name") or "").strip()
            if is_comp:
                name_tok = self._record_token(org_tok, raw_name)
                email_tok = f"billing@{org_domain}" if prow.get("email") else ""
                for stem in _extract_company_stems(raw_name):
                    self._add_alias(stem, org_tok)
            else:
                c_hex = _hmac_token(self._salt, f"contact:{root_comm}:{pid}")
                name_tok = self._record_token(f"CONTACT_{c_hex}", raw_name)
                email_tok = (
                    f"contact-{c_hex.lower()}@{org_domain}" if prow.get("email") else ""
                )
                if raw_name:
                    self._add_alias(raw_name, name_tok)

            raw_email = str(prow.get("email") or "").strip()
            if raw_email:
                self._record_token(email_tok, raw_email)
                self._add_alias(raw_email, email_tok)

            raw_phone = str(prow.get("phone") or "").strip()
            phone_tok = ""
            if raw_phone:
                norm_ph = _normalize_compact_id(raw_phone)
                phone_tok = self._record_token(
                    f"PHONE_{_hmac_token(self._salt, f'phone:{norm_ph}')}",
                    raw_phone,
                )
                self._add_alias(raw_phone, phone_tok)
                self._add_alias(norm_ph, phone_tok)

            raw_vat = str(prow.get("vat") or "").strip()
            vat_tok = ""
            if raw_vat:
                norm_vat = _normalize_compact_id(raw_vat)
                vat_tok = self._record_token(
                    f"TAX_{_hmac_token(self._salt, f'tax:{norm_vat}')}",
                    raw_vat,
                )
                self._add_alias(raw_vat, vat_tok)
                self._add_alias(norm_vat, vat_tok)

            raw_iban = str(prow.get("iban") or "").strip()
            iban_tok = ""
            if raw_iban:
                norm_ib = _normalize_compact_id(raw_iban)
                iban_tok = self._record_token(
                    f"IBAN_{_hmac_token(self._salt, f'iban:{norm_ib}')}",
                    raw_iban,
                )
                self._add_alias(raw_iban, iban_tok)
                self._add_alias(norm_ib, iban_tok)

            self._partner_tokens[pid] = {
                "name": name_tok,
                "email": email_tok,
                "phone": phone_tok,
                "vat": vat_tok,
                "iban": iban_tok,
            }

        for erow in employees:
            eid = str(erow["id"])
            e_hex = _hmac_token(self._salt, f"emp:{eid}")
            eng_tok = self._record_token(f"ENG_{e_hex}", str(erow.get("name") or ""))
            raw_name = str(erow.get("name") or "").strip()
            if raw_name:
                self._add_alias(raw_name, eng_tok)

            raw_email = str(erow.get("email") or "").strip()
            email_tok = ""
            if raw_email:
                email_tok = self._record_token(
                    f"eng-{e_hex.lower()}@msp.scrubbed.invalid",
                    raw_email,
                )
                self._add_alias(raw_email, email_tok)

            raw_phone = str(erow.get("phone") or "").strip()
            phone_tok = ""
            if raw_phone:
                norm_ph = _normalize_compact_id(raw_phone)
                phone_tok = self._record_token(
                    f"PHONE_{_hmac_token(self._salt, f'phone:{norm_ph}')}",
                    raw_phone,
                )
                self._add_alias(raw_phone, phone_tok)
                self._add_alias(norm_ph, phone_tok)

            self._employee_tokens[eid] = {
                "name": eng_tok,
                "email": email_tok,
                "phone": phone_tok,
            }

        ordered_aliases = sorted(
            self._alias_map.items(),
            key=lambda kv: (-len(kv[0]), kv[0]),
        )
        self._compiled_aliases = [
            (_compile_alias_regex(surface), token) for surface, token in ordered_aliases
        ]

    def scrub_free_text(self, text: str) -> str:
        if not text:
            return text

        sentinels: dict[str, str] = {}
        seq = 0

        def _mint_keep(val: str) -> str:
            nonlocal seq
            key = f"__GL_KEEP_{self._nonce}_{seq}__"
            seq += 1
            sentinels[key] = val
            return key

        def _mint_tok(token: str, raw_orig: str) -> str:
            nonlocal seq
            self._record_token(token, raw_orig)
            key = f"__GL_TOK_{self._nonce}_{seq}__"
            seq += 1
            sentinels[key] = token
            return key

        def _transform_non_sentinels(
            src: str,
            fn: Callable[[str], str],
        ) -> str:
            parts = self._sentinel_split_re.split(src)
            out: list[str] = []
            for idx, part in enumerate(parts):
                if idx % 2 == 1:
                    out.append(part)
                elif part:
                    out.append(fn(part))
            return "".join(out)

        # Step 1: Protect ISO-8601 timestamps/dates and multi-currency decimal amounts
        working = _ISO_DATE_OR_TS_RE.sub(lambda m: _mint_keep(m.group(0)), text)
        working = _transform_non_sentinels(
            working,
            lambda chunk: _CURRENCY_PREFIX_RE.sub(lambda m: _mint_keep(m.group(0)), chunk),
        )
        working = _transform_non_sentinels(
            working,
            lambda chunk: _CURRENCY_SUFFIX_RE.sub(lambda m: _mint_keep(m.group(0)), chunk),
        )

        # Step 2: Scrub mailto:/tel: URIs and longest-first entity/contact/employee aliases
        def _scrub_mailto(chunk: str) -> str:
            def _rep(m: re.Match[str]) -> str:
                addr = html.unescape(m.group(1)).strip()
                mapped = self._alias_map.get(addr)
                if mapped is None:
                    mapped = f"EMAIL_{_hmac_token(self._salt, f'email:{addr.casefold()}')}"
                return f"mailto:{_mint_tok(mapped, addr)}"

            return _MAILTO_RE.sub(_rep, chunk)

        def _scrub_tel(chunk: str) -> str:
            def _rep(m: re.Match[str]) -> str:
                ph = m.group(1).strip()
                norm_ph = _normalize_compact_id(ph)
                mapped = self._alias_map.get(norm_ph) or (
                    f"PHONE_{_hmac_token(self._salt, f'phone:{norm_ph}')}"
                )
                return f"tel:{_mint_tok(mapped, ph)}"

            return _TEL_RE.sub(_rep, chunk)

        working = _transform_non_sentinels(working, _scrub_mailto)
        working = _transform_non_sentinels(working, _scrub_tel)

        def _apply_alias_pattern(pat: re.Pattern[str], tok: str, src_text: str) -> str:
            def _sub_chunk(chunk: str) -> str:
                return pat.sub(lambda m: _mint_tok(tok, m.group(0)), chunk)

            return _transform_non_sentinels(src_text, _sub_chunk)

        for pat, tok in self._compiled_aliases:
            working = _apply_alias_pattern(pat, tok, working)

        # Step 3: Arabic-Indic-normalized residual PII sweeps without Mod-97/89 checksum skipping
        def _sweep_pattern(
            chunk: str,
            pattern: re.Pattern[str],
            prefix: str,
            tag_prefix: str,
            casefold_only: bool = False,
        ) -> str:
            digit_norm = chunk.translate(_ARABIC_DIGITS_TABLE)
            matches = list(pattern.finditer(digit_norm))
            if not matches:
                return chunk
            rebuilt: list[str] = []
            cursor = 0
            for m in matches:
                s_idx, e_idx = m.span()
                rebuilt.append(chunk[cursor:s_idx])
                orig_slice = chunk[s_idx:e_idx]
                key_mat = (
                    orig_slice.casefold()
                    if casefold_only
                    else _normalize_compact_id(orig_slice)
                )
                minted = f"{prefix}_{_hmac_token(self._salt, f'{tag_prefix}:{key_mat}')}"
                rebuilt.append(_mint_tok(minted, orig_slice))
                cursor = e_idx
            rebuilt.append(chunk[cursor:])
            return "".join(rebuilt)

        working = _transform_non_sentinels(
            working,
            lambda c: _sweep_pattern(c, _EMAIL_RE, "EMAIL", "email", casefold_only=True),
        )
        working = _transform_non_sentinels(
            working,
            lambda c: _sweep_pattern(c, _IBAN_RE, "IBAN", "iban"),
        )
        working = _transform_non_sentinels(
            working,
            lambda c: _sweep_pattern(c, _VAT15_RE, "TAX", "tax"),
        )
        working = _transform_non_sentinels(
            working,
            lambda c: _sweep_pattern(c, _ABN11_RE, "TAX", "tax"),
        )
        working = _transform_non_sentinels(
            working,
            lambda c: _sweep_pattern(c, _PHONE_RE, "PHONE", "phone"),
        )

        # Step 4: Single-pass sentinel restoration
        return self._sentinel_split_re.sub(
            lambda m: sentinels.get(m.group(0), m.group(0)),
            working,
        )

    def _scrub_json_value(self, key: str | None, value: Any) -> Any:
        if key in _STRUCTURAL_SKIP_KEYS:
            return value
        if isinstance(value, str):
            return self.scrub_free_text(value)
        if isinstance(value, list):
            return [self._scrub_json_value(None, item) for item in value]
        if isinstance(value, dict):
            return {k: self._scrub_json_value(k, v) for k, v in value.items()}
        return value

    def scrub_record(
        self,
        filename: str,
        record: Mapping[str, Any],
        *,
        pdf_rewrite_map: Mapping[str, str],
    ) -> dict[str, Any]:
        out: dict[str, Any] = {}
        rec_id = str(record.get("id", ""))
        p_toks = self._partner_tokens.get(rec_id) if filename == "partners.jsonl" else None
        e_toks = self._employee_tokens.get(rec_id) if filename == "employees.jsonl" else None

        for k, v in record.items():
            if p_toks is not None and k in p_toks:
                out[k] = p_toks[k]
            elif e_toks is not None and k in e_toks:
                out[k] = e_toks[k]
            elif k in {"contract_attachments", "contract_files"} and isinstance(v, list):
                out[k] = [pdf_rewrite_map.get(str(item), str(item)) for item in v]
            else:
                out[k] = self._scrub_json_value(k, v)
        return out


def _convert_pdf_to_normalized_text(pdf_bytes: bytes, rel_path: str) -> str:
    try:
        import pypdf
    except ImportError as exc:  # pragma: no cover - environment without pypdf
        raise RuntimeError(
            "--allow-pdf-text-convert requires pypdf==7.3.1 to be installed"
        ) from exc

    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes), strict=False)
    if reader.is_encrypted:
        raise RuntimeError(f"Encrypted PDF cannot be scrubbed safely: {rel_path}")
    pages: list[str] = []
    for page in reader.pages:
        extracted = page.extract_text(extraction_mode="layout") or ""
        if extracted.strip():
            pages.append(extracted)
    return normalize_bilingual_text("\n".join(pages))


def _load_jsonl_file(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if stripped:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                rows.append(parsed)
    return rows


def _validate_input_allowlist(
    input_dir: Path,
    *,
    allow_pdf_convert: bool,
) -> tuple[list[Path], list[str]]:
    all_files: list[Path] = []
    violations: list[str] = []

    for candidate in sorted(input_dir.rglob("*")):
        rel = candidate.relative_to(input_dir).as_posix()
        if candidate.is_symlink():
            violations.append(f"{rel} (symbolic link prohibited)")
            continue
        if candidate.is_dir():
            if rel != "contracts":
                violations.append(f"{rel}/ (unexpected directory)")
            continue
        all_files.append(candidate)
        if "/" not in rel:
            if rel not in _ALLOWED_ROOT_FILES:
                violations.append(f"{rel} (unallowlisted root file)")
        elif rel.startswith("contracts/") and rel.count("/") == 1:
            lower = rel.lower()
            if lower.endswith((".txt", ".md")):
                continue
            if lower.endswith(".pdf"):
                if not allow_pdf_convert:
                    violations.append(
                        f"{rel} (binary .pdf requires "
                        "--allow-pdf-text-convert or pre-extracted .txt)"
                    )
            else:
                violations.append(f"{rel} (unallowlisted contract attachment format)")
        else:
            violations.append(f"{rel} (nested path outside allowlist)")

    return all_files, violations


def _resolve_salt(salt_file: Path | None) -> bytes:
    if salt_file is not None:
        raw_hex = salt_file.read_text(encoding="utf-8").strip()
    else:
        raw_hex = os.environ.get("GRAPHLODE_SCRUB_SALT", "").strip()
    if raw_hex:
        try:
            decoded = bytes.fromhex(raw_hex)
        except ValueError:
            decoded = hashlib.sha256(raw_hex.encode("utf-8")).digest()
        if len(decoded) < 16:
            decoded = hashlib.sha256(decoded).digest()
        return decoded
    return secrets.token_bytes(32)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="graphlode_scrub.py",
        description=(
            "Standalone Python 3.12 stdlib-only customer jump-box PII scrubber "
            "with commercial_partner_id HMAC-SHA256 consistency."
        ),
    )
    parser.add_argument(
        "--input-dir",
        type=Path,
        required=True,
        help="Raw customer export directory containing manifest.json, *.jsonl, and contracts/",
    )
    parser.add_argument(
        "--output-zip",
        type=Path,
        required=True,
        help="Destination path for scrubbed PoV .zip archive",
    )
    parser.add_argument(
        "--salt-file",
        type=Path,
        default=None,
        help="Optional 256-bit hex secret key file for deterministic HMAC-SHA256 tokens",
    )
    parser.add_argument(
        "--allow-pdf-text-convert",
        action="store_true",
        help="Lazily convert contracts/*.pdf via pypdf into scrubbed contracts/<stem>.txt",
    )
    parser.add_argument(
        "--escrow-map-out",
        type=Path,
        default=None,
        help="Optional local jump-box path (mode 0600, outside .zip) for reverse token map",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    input_dir: Path = args.input_dir
    output_zip: Path = args.output_zip
    if not input_dir.is_dir() or input_dir.is_symlink():
        print(f"ERROR: --input-dir {input_dir} is missing or a symlink", file=sys.stderr)
        return 2

    if args.escrow_map_out is not None and args.escrow_map_out.resolve(
        strict=False
    ) == output_zip.resolve(strict=False):
        print("ERROR: --escrow-map-out must not point to --output-zip", file=sys.stderr)
        return 2

    files, violations = _validate_input_allowlist(
        input_dir,
        allow_pdf_convert=bool(args.allow_pdf_text_convert),
    )
    if violations:
        print(
            "ERROR: Input directory failed fail-closed allowlist validation:",
            file=sys.stderr,
        )
        for item in violations:
            print(f"  - {item}", file=sys.stderr)
        return 2

    try:
        salt = _resolve_salt(args.salt_file)
        scrubber = _JumpBoxScrubber(salt)
        partners = _load_jsonl_file(input_dir / "partners.jsonl")
        employees = _load_jsonl_file(input_dir / "employees.jsonl")
        scrubber.index_entities(partners, employees)

        pdf_rewrite_map: dict[str, str] = {}
        converted_contracts: dict[str, str] = {}
        for fpath in files:
            rel = fpath.relative_to(input_dir).as_posix()
            if rel.startswith("contracts/") and rel.lower().endswith(".pdf"):
                txt_rel = f"contracts/{fpath.stem}.txt"
                pdf_rewrite_map[rel] = txt_rel
                extracted = _convert_pdf_to_normalized_text(fpath.read_bytes(), rel)
                converted_contracts[txt_rel] = scrubber.scrub_free_text(extracted) + "\n"
            elif rel.startswith("contracts/") and rel.lower().endswith((".txt", ".md")):
                norm_txt = normalize_bilingual_text(fpath.read_text(encoding="utf-8"))
                converted_contracts[rel] = scrubber.scrub_free_text(norm_txt) + "\n"

        zip_entries: dict[str, bytes] = {}
        for fpath in files:
            rel = fpath.relative_to(input_dir).as_posix()
            if rel.startswith("contracts/"):
                continue
            if rel == "manifest.json":
                manifest_obj = json.loads(fpath.read_text(encoding="utf-8"))
                scrubbed_manifest = scrubber.scrub_record(
                    rel,
                    manifest_obj,
                    pdf_rewrite_map=pdf_rewrite_map,
                )
                zip_entries[rel] = (
                    json.dumps(scrubbed_manifest, indent=2, sort_keys=True) + "\n"
                ).encode("utf-8")
            elif rel.endswith(".jsonl"):
                rows = _load_jsonl_file(fpath)
                scrubbed_lines = [
                    json.dumps(
                        scrubber.scrub_record(rel, row, pdf_rewrite_map=pdf_rewrite_map),
                        sort_keys=True,
                    )
                    for row in rows
                ]
                payload_txt = ("\n".join(scrubbed_lines) + "\n") if scrubbed_lines else ""
                zip_entries[rel] = payload_txt.encode("utf-8")

        for c_rel, c_text in sorted(converted_contracts.items()):
            zip_entries[c_rel] = c_text.encode("utf-8")

        output_zip.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for entry_name in sorted(zip_entries.keys()):
                zf.writestr(entry_name, zip_entries[entry_name])

        if args.escrow_map_out is not None:
            escrow_file: Path = args.escrow_map_out
            escrow_file.parent.mkdir(parents=True, exist_ok=True)
            escrow_bytes = (
                json.dumps(scrubber.escrow_reverse_map, indent=2, sort_keys=True) + "\n"
            ).encode("utf-8")
            fd = os.open(
                escrow_file,
                os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                0o600,
            )
            try:
                os.fchmod(fd, 0o600)
                os.write(fd, escrow_bytes)
            finally:
                os.close(fd)
    except Exception as exc:
        print(f"ERROR: Scrubber failed: {exc}", file=sys.stderr)
        return 2

    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
