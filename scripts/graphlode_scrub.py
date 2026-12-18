#!/usr/bin/env python3
"""Standalone Python 3.12 stdlib-only customer jump-box PII scrubber CLI (graphlode_scrub.py).

Zero top-level third-party imports and zero graphlode.* imports. Applies allowlist-inverted
HMAC-SHA256 pseudonymization anchored on commercial_partner_id across structured JSON/JSONL,
HTML chatter, custom x_* Odoo Studio fields, and bilingual EN/AR contracts while preserving
relational/temporal joins, operational picklists, and contract clause structure.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import html
import io
import json
import math
import os
import re
import secrets
import stat
import sys
import unicodedata
import urllib.parse
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SCRUBBER_VERSION = "0.2.1"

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
_SCRUB_ONLY_ROOT_FILES = frozenset({"scrub_entities.jsonl"})
_PARTNER_PREFIX_RE = re.compile(r"^(?:res\.partner|partner):", flags=re.IGNORECASE)

_MODEL_TO_JSONL: dict[str, tuple[str, ...]] = {
    "res.partner": ("partners.jsonl",),
    "hr.employee": ("employees.jsonl",),
    "sale.order": ("agreements.jsonl",),
    "helpdesk.ticket": ("work_events.jsonl",),
    "project.task": ("work_events.jsonl",),
    "account.analytic.line": ("timesheets.jsonl",),
    "mail.message": ("chatter.jsonl",),
}

_CANONICAL_FILE_KEYS: dict[str, frozenset[str]] = {
    "manifest.json": frozenset(
        {
            "format_version",
            "exported_at",
            "tenants",
            "contract_files",
            "scrubbed",
            "scrubber_version",
        }
    ),
    "partners.jsonl": frozenset(
        {
            "id",
            "tenant_id",
            "tenant_slug",
            "external_tenant_ref",
            "name",
            "display_name",
            "commercial_company_name",
            "parent_name",
            "is_company",
            "commercial_partner_id",
            "parent_id",
            "email",
            "phone",
            "mobile",
            "vat",
            "iban",
            "street",
            "street2",
            "city",
            "zip",
            "country_code",
            "currency_code",
            "currency_id",
            "work_calendar_code",
            "timezone_iana",
            "tz",
            "holiday_dates",
            "regulatory_profile",
            "required_clearances",
            "write_date",
        }
    ),
    "employees.jsonl": frozenset(
        {
            "id",
            "engineer_id",
            "engineer_slug",
            "external_engineer_ref",
            "name",
            "active",
            "hourly_cost",
            "loaded_hourly_cost",
            "partner_id",
            "user_partner_id",
            "work_contact_id",
            "work_email",
            "email",
            "mobile_phone",
            "work_phone",
            "phone",
            "held_clearances",
            "skill_tags",
            "shift_minutes_free",
            "allowed_tenant_ids",
            "write_date",
        }
    ),
    "agreements.jsonl": frozenset(
        {
            "id",
            "tenant_id",
            "partner_id",
            "name",
            "agreement_ref",
            "external_agreement_ref",
            "client_order_ref",
            "note",
            "terms",
            "archetype",
            "date_start",
            "date_order",
            "valid_from",
            "date_end",
            "validity_date",
            "valid_to",
            "monthly_mrr",
            "amount_untaxed",
            "target_ehr_floor",
            "prepaid_hours_cap",
            "rate_card_matrix",
            "rate_schedule",
            "realization_routing",
            "prepaid_reset_cadence",
            "b1_value_covered_delivery",
            "b1_covered_salaried_rate",
            "supersedes_agreement_id",
            "contract_attachments",
            "write_date",
        }
    ),
    "work_events.jsonl": frozenset(
        {
            "id",
            "tenant_id",
            "partner_id",
            "source_model",
            "external_source_model",
            "external_event_ref",
            "agreement_ref",
            "external_agreement_ref",
            "sale_order_id",
            "name",
            "subject",
            "description",
            "priority",
            "priority_level",
            "escalation_tier",
            "service_timestamp",
            "create_date",
            "authoritative_sla_due_at",
            "sla_deadline",
            "date_deadline",
            "ci_asset_refs",
            "custom_fields",
            "shift_start_ts",
            "shift_end_ts",
            "write_date",
        }
    ),
    "timesheets.jsonl": frozenset(
        {
            "id",
            "tenant_id",
            "partner_id",
            "source_model",
            "external_source_model",
            "external_timesheet_ref",
            "event_ref",
            "external_event_ref",
            "helpdesk_ticket_id",
            "task_id",
            "employee_id",
            "engineer_id",
            "name",
            "description",
            "hours",
            "unit_amount",
            "service_timestamp",
            "date",
            "write_date",
        }
    ),
    "chatter.jsonl": frozenset(
        {
            "id",
            "tenant_id",
            "model",
            "external_source_model",
            "external_message_ref",
            "res_id",
            "event_ref",
            "external_event_ref",
            "agreement_ref",
            "external_agreement_ref",
            "author_id",
            "partner_id",
            "author_name",
            "author_employee_ref",
            "author_is_internal_staff",
            "email_from",
            "reply_to",
            "record_name",
            "subject",
            "body",
            "sanitized_text",
            "subtype_xmlid",
            "partner_ids",
            "recipient_partner_ids",
            "service_timestamp",
            "date",
            "valid_from",
            "valid_to",
            "write_date",
        }
    ),
    "studio_mappings.jsonl": frozenset(
        {
            "tenant_id",
            "source_model",
            "field_aliases",
            "value_maps",
            "defaults",
        }
    ),
}

_STRUCTURAL_REF_KEYS_BY_FILE: dict[str, frozenset[str]] = {
    "agreements.jsonl": frozenset(
        {"name", "agreement_ref", "external_agreement_ref", "client_order_ref"}
    ),
    "work_events.jsonl": frozenset(
        {"external_event_ref", "agreement_ref", "external_agreement_ref"}
    ),
    "timesheets.jsonl": frozenset({"external_timesheet_ref", "event_ref", "external_event_ref"}),
    "chatter.jsonl": frozenset(
        {
            "external_message_ref",
            "res_id",
            "event_ref",
            "external_event_ref",
            "agreement_ref",
            "external_agreement_ref",
        }
    ),
}

_STRUCTURAL_SKIP_KEYS = frozenset(
    {
        "id",
        "parent_id",
        "commercial_partner_id",
        "partner_id",
        "user_partner_id",
        "work_contact_id",
        "sale_order_id",
        "helpdesk_ticket_id",
        "task_id",
        "tenant_id",
        "tenant_slug",
        "agreement_id",
        "agreement_ref",
        "external_agreement_ref",
        "client_order_ref",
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
        "partner_ids",
        "recipient_partner_ids",
        "subtype_xmlid",
        "is_company",
        "active",
        "archetype",
        "country_code",
        "currency_code",
        "currency_id",
        "work_calendar_code",
        "timezone_iana",
        "tz",
        "holiday_dates",
        "regulatory_profile",
        "required_clearances",
        "held_clearances",
        "skill_tags",
        "allowed_tenant_ids",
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
        "scrubbed",
        "scrubber_version",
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
        "shift_start_ts",
        "shift_end_ts",
        "monthly_mrr",
        "amount_untaxed",
        "target_ehr_floor",
        "prepaid_hours_cap",
        "prepaid_reset_cadence",
        "b1_value_covered_delivery",
        "b1_covered_salaried_rate",
        "supersedes_agreement_id",
        "hours",
        "unit_amount",
        "hourly_cost",
        "loaded_hourly_cost",
        "shift_minutes_free",
        "rate_card_matrix",
        "field_aliases",
    }
)

_STEM_STOPWORDS = frozenset(
    {
        "active",
        "directory",
        "clause",
        "section",
        "article",
        "schedule",
        "item",
        "scope",
        "included",
        "excluded",
        "exclusion",
        "coverage",
        "standard",
        "after",
        "hours",
        "weekend",
        "holiday",
        "friday",
        "prayer",
        "window",
        "critical",
        "high",
        "medium",
        "low",
        "urgent",
        "normal",
        "minor",
        "major",
        "variation",
        "waiver",
        "support",
        "service",
        "services",
        "managed",
        "delivery",
        "manager",
        "engineer",
        "agreement",
        "contract",
        "retainer",
        "prepaid",
        "block",
        "security",
        "global",
        "group",
        "systems",
        "solutions",
        "holdings",
        "financial",
        "company",
        "enterprise",
        "enterprises",
        "logistics",
        "technologies",
        "technology",
        "consulting",
        "international",
        "trading",
        "partners",
        "associates",
        "ventures",
        "capital",
        "digital",
        "cloud",
        "network",
        "networks",
        "telecom",
        "communications",
        "firewall",
        "server",
        "router",
        "switch",
        "ticket",
        "incident",
        "request",
        "change",
        "project",
        "task",
        "billing",
        "invoice",
        "notices",
        "notice",
        "rate",
        "card",
        "tier",
        "floor",
        "monthly",
        "annual",
        "team",
        "client",
        "customer",
        "desk",
        "admin",
        "portal",
        "sydney",
        "melbourne",
        "brisbane",
        "perth",
        "auckland",
        "wellington",
        "dubai",
        "riyadh",
        "jeddah",
        "doha",
        "manama",
        "muscat",
        "kuwait",
        "australia",
        "zealand",
        "emirates",
        "arabia",
        "البند",
        "المادة",
        "الملحق",
        "خارج",
        "النطاق",
        "مشمول",
        "مشمولة",
        "ساعة",
        "ساعات",
        "استثناء",
        "الأساسي",
        "الاساسي",
        "إضافية",
        "اضافية",
        "رسوم",
        "أعمال",
        "اعمال",
        "الترحيل",
        "شركة",
        "مؤسسة",
        "مجموعة",
        "للخدمات",
        "للتجارة",
        "للتقنية",
        "القابضة",
        "الدولية",
        "العالمية",
        "المحدودة",
    }
)

_NAME_PARTICLE_STOPWORDS = frozenset(
    {
        "al",
        "el",
        "bin",
        "ibn",
        "binti",
        "bint",
        "abu",
        "umm",
        "van",
        "von",
        "der",
        "den",
        "del",
        "della",
        "the",
        "and",
        "for",
        "from",
        "with",
        "بن",
        "بنت",
        "أبو",
        "ابو",
        "أم",
        "ام",
        "آل",
        "ال",
    }
)

_AR_BOUNDARY_STOPWORDS = frozenset(
    {
        "من",
        "في",
        "على",
        "إلى",
        "الى",
        "عن",
        "مع",
        "لدى",
        "لصالح",
        "بإشراف",
        "باشراف",
        "تحت",
        "خلال",
        "حول",
        "قبل",
        "بعد",
        "عند",
        "بين",
        "ضد",
        "أو",
        "او",
        "ثم",
        "بل",
        "لكن",
        "حتى",
        "إلا",
        "الا",
        "تعتبر",
        "يعتبر",
        "تكون",
        "يكون",
        "تخضع",
        "يخضع",
        "تشمل",
        "يشمل",
        "تتضمن",
        "يتضمن",
        "يجب",
        "يلتزم",
        "تلتزم",
        "تم",
        "تتم",
        "يتم",
        "خارج",
        "النطاق",
        "مشمول",
        "مشمولة",
        "استثناء",
        "البند",
        "المادة",
        "الملحق",
        "الأساسي",
        "الاساسي",
        "إضافية",
        "اضافية",
        "رسوم",
        "ساعة",
        "ساعات",
        "أعمال",
        "اعمال",
        "الترحيل",
        "شركة",
        "مؤسسة",
        "مجموعة",
        "بخصوص",
        "بشأن",
        "وفق",
        "وفقا",
        "بموجب",
        "حسب",
    }
)

_AR_CORP_SUFFIX_WORDS = frozenset(
    {
        "للخدمات",
        "للتجارة",
        "للتقنية",
        "القابضة",
        "الدولية",
        "العالمية",
        "المحدودة",
        "اللوجستية",
        "التقنية",
        "المالية",
        "العقارية",
        "الصناعية",
    }
)

_LEGAL_OR_DESCRIPTOR_SUFFIX_RE = re.compile(
    r"(?i)\s+(?:pty\.?\s+ltd\.?|proprietary\s+limited|limited|ltd\.?|fz-llc|fzco|fze|"
    r"llc|l\.l\.c\.?|pjsc|p\.j\.s\.c\.?|psc|inc\.?|incorporated|corp\.?|corporation|plc|gmbh|"
    r"financial\s+holdings|holdings|logistics|technologies|technology|consulting|"
    r"international|trading|solutions|systems|services|enterprises|enterprise|"
    r"communications|networks|ش\.ذ\.م\.م|ذ\.م\.م|ش\.م\.ع|ش\.م\.م|"
    r"للخدمات(?:\s+اللوجستية|\s+التقنية)?|للتجارة(?:\s+العامة)?|للتقنية|"
    r"القابضة|الدولية|العالمية|المحدودة)\s*$"
)
_AR_CORP_PREFIX_RE = re.compile(r"^\s*(?:شركة|مؤسسة|مجموعة)\s+")

_PII_KEY_DENYLIST_RE = re.compile(
    r"(?i)(?:^|_)(?:name|contact|phone|mobile|tel|fax|email|mail|note|notes|"
    r"comment|comments|desc|description|body|summary|subject|addr|address|"
    r"street|city|national|iqama|tfn|abn|acn|trn|crn|vat|tax|iban|bank|"
    r"secret|passphrase|password|token|key|user|author|partner|requester|"
    r"caller|sponsor|owner|manager|approver|poc|lead|vip)(?:$|_)"
)

_DECLARED_ENUM_ORDINARY_OPS_NOUNS = frozenset(
    {
        "beacon",
        "sensor",
        "thermal",
        "bay",
        "gateway",
        "bridge",
        "relay",
        "probe",
        "signal",
        "pulse",
        "cluster",
        "node",
        "rack",
        "blade",
        "core",
        "edge",
        "grid",
        "proxy",
        "cache",
        "queue",
        "stream",
        "tunnel",
        "fiber",
        "fibre",
        "radio",
        "optic",
        "backup",
        "mirror",
        "power",
        "cold",
        "chiller",
        "boiler",
        "pump",
        "valve",
        "meter",
        "gauge",
        "panel",
        "board",
        "tray",
        "shelf",
        "slot",
        "cage",
        "room",
        "hall",
        "ward",
        "clinic",
        "store",
        "kiosk",
        "lane",
        "ramp",
        "gate",
        "door",
        "lift",
        "alarm",
        "alert",
        "port",
        "hub",
        "link",
        "mesh",
        "dock",
        "depot",
        "plant",
        "fleet",
    }
)
_OPS_MAILBOX_SUFFIX_WORDS = frozenset({"desk", "support", "team", "ops"})
_AR_HARAKAT_RE = re.compile(r"[\u064B-\u065F\u0670]")
_CAMEL_SPLIT_RE = re.compile(
    r"(?<=[a-z\u00DF-\u00FF])(?=[A-Z\u00C0-\u00DE])|(?<=[A-Z\u00C0-\u00DE])(?=[A-Z\u00C0-\u00DE][a-z\u00DF-\u00FF])"
)
_NON_LETTER_SPLIT_RE = re.compile(r"(?:[^\w]|[\d_])+", flags=re.UNICODE)
_COMPACT_LETTER_STRIP_RE = re.compile(r"[^A-Za-z\u00C0-\u024F\u0600-\u06FF]+")


def _normalize_auth_text(raw: str) -> str:
    norm = normalize_bilingual_text(raw)
    norm = norm.replace("\u2019", "'").replace("\u2018", "'").replace("\u02bc", "'")
    norm = _AR_HARAKAT_RE.sub("", norm)
    return _HORIZ_SPACE_RE.sub(" ", norm).strip()


def _split_boundary_tokens(raw: str) -> list[str]:
    norm = _normalize_auth_text(_decode_non_markup_entities(raw.translate(_ZERO_WIDTH_TABLE)))
    if not norm:
        return []
    camel_split = _CAMEL_SPLIT_RE.sub(" ", norm)
    return [tok.casefold() for tok in _NON_LETTER_SPLIT_RE.split(camel_split) if tok]


def _is_ops_mailbox_display_name(raw_name: str) -> bool:
    words = [w.strip(".,،؛:&()[]{}\"'").casefold() for w in raw_name.split() if w.strip()]
    return bool(words) and words[-1] in _OPS_MAILBOX_SUFFIX_WORDS


_SAFE_OPERATIONAL_LITERALS = frozenset(
    {
        "0",
        "1",
        "2",
        "3",
        "4",
        "5",
        "p0",
        "p1",
        "p2",
        "p3",
        "p4",
        "l1",
        "l2",
        "l3",
        "l4",
        "sev0",
        "sev1",
        "sev2",
        "sev3",
        "sev4",
        "sev-0",
        "sev-1",
        "sev-2",
        "sev-3",
        "sev-4",
        "0_low",
        "1_low",
        "1_normal",
        "2_normal",
        "2_medium",
        "2_high",
        "3_normal",
        "3_high",
        "3_urgent",
        "4_critical",
        "critical",
        "urgent",
        "high",
        "medium",
        "normal",
        "low",
        "minor",
        "major",
        "ayce",
        "prepaid_block",
        "retainer",
        "tm",
        "standard",
        "after_hours",
        "weekend_holiday",
        "friday_prayer_window",
        "anz_mon_fri",
        "uae_mon_fri_fri_prayer",
        "ksa_sun_thu",
        "aud",
        "nzd",
        "aed",
        "sar",
        "qar",
        "bhd",
        "kwd",
        "omr",
        "usd",
        "eur",
        "gbp",
        "disp",
        "irap",
        "agsva_nv1",
        "agsva_nv2",
        "nca_cleared",
        "adhics",
        "nesa",
        "sama",
        "open",
        "new",
        "in_progress",
        "pending",
        "on_hold",
        "resolved",
        "closed",
        "cancelled",
        "draft",
        "active",
        "approved",
        "true",
        "false",
    }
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
_ZERO_WIDTH_TABLE = str.maketrans(
    {
        "\u200b": None,
        "\u200c": None,
        "\u200d": None,
        "\ufeff": None,
        "\u00ad": None,
    }
)
_NBSP_SPACE_TABLE = str.maketrans(
    {
        "\u00a0": " ",
        "\u2007": " ",
        "\u202f": " ",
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

_HTML_ENTITY_RE = re.compile(r"&(?:#\d+|#[xX][0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]{1,31});")
_PROTECTED_HTML_ENTITIES = frozenset(
    {
        "&lt;",
        "&gt;",
        "&amp;",
        "&quot;",
        "&apos;",
        "&#39;",
        "&#x27;",
        "&#60;",
        "&#x3c;",
        "&#62;",
        "&#x3e;",
        "&#38;",
        "&#x26;",
        "&#34;",
        "&#x22;",
    }
)

_ISO_DATE_OR_TS_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)?\b"
)
_ISO_FULL_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)?$"
)
_CI_TAG_FULL_RE = re.compile(r"^ci:[a-z0-9._:-]{1,48}$")
_LOW_CARD_LOWER_CODE_RE = re.compile(r"^[a-z0-9][a-z0-9_/-]{0,23}$")
_LOW_CARD_UPPER_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_/-]{1,15}$")
_FIVE_CONSEC_DIGITS_RE = re.compile(r"\d{5,}")
_MINTED_TOKEN_FULL_RE = re.compile(
    r"^(?:ORG|CONTACT|ENG|EMAIL|PHONE|TAX|IBAN|GOVID|REF|CUSTOM|CI|HOST|DOC)_[0-9A-F]{10,16}$"
)
_OPAQUE_STRUCTURAL_REF_RE = re.compile(r"^[A-Z0-9_.:/-]{1,64}$|^[a-z0-9_.:/-]{1,64}$")
_SAFE_SLUG_OPAQUE_RE = re.compile(r"^(?:tenant|eng)_(?:odoo_)?[0-9a-z_]{1,32}$")
_INLINE_FORMAT_TAG_RE = re.compile(
    r"(?i)</?(?:span|b|strong|i|em|u|s|del|ins|mark|small|big|sub|sup|font|wbr)(?:\s+[^<>]*)?>"
)

_CLAUSE_KEEP_RE = re.compile(
    r"(?i)\b(?:Clause|Section|Article|Schedule|Item)\s+[0-9]+(?:\.[0-9A-Za-z]+)*\b"
    r"|(?:البند|المادة|الملحق)\s+[0-9]+(?:\.[0-9A-Za-z]+)*"
)
_CURR_CODES = r"(?:AUD|NZD|AED|SAR|QAR|BHD|KWD|OMR|USD|EUR|GBP)"
_CURRENCY_PREFIX_RE = re.compile(
    rf"(?:(?<![A-Za-z0-9]){_CURR_CODES}|NZ\$|A\$|\$)\s*\d[\d,]*(?:\.\d{{1,3}})?\b"
)
_CURRENCY_SUFFIX_RE = re.compile(rf"\b\d[\d,]*(?:\.\d{{1,3}})?\s*{_CURR_CODES}\b")

_MAILTO_RE = re.compile(r"(?i)mailto:([^\s\"'<>?]+)")
_TEL_RE = re.compile(r"(?i)tel:([+\d][\d\s().-]{5,22})")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24}")
_PCT_EMAIL_RE = re.compile(r"(?i)[A-Za-z0-9._+-]+%40[A-Za-z0-9.-]+(?:\.|%2e)[A-Za-z]{2,24}")
_OBF_EMAIL_RE = re.compile(
    r"(?i)\b[A-Za-z0-9._%+-]+[ \t]*(?:\[[ \t]*at[ \t]*\]|\([ \t]*at[ \t]*\)|\{[ \t]*at[ \t]*\})"
    r"[ \t]*[A-Za-z0-9.-]+(?:[ \t]*(?:\.|(?:\[[ \t]*dot[ \t]*\]"
    r"|\([ \t]*dot[ \t]*\)|\{[ \t]*dot[ \t]*\}))"
    r"[ \t]*[A-Za-z]{2,24})+\b"
)
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]{4}){3,7}(?:[ -]?[A-Z0-9]{1,4})?\b")
_NUM_LEFT_BOUND = r"(?<![0-9A-Za-z_])(?<!\d[.:/])(?<![0-9A-Za-z]-)"
_NUM_RIGHT_BOUND = r"(?![0-9A-Za-z_])(?![.:/]\d)(?!-[0-9A-Za-z])"
_UAE_EID_RE = re.compile(rf"{_NUM_LEFT_BOUND}784[ -]?\d{{4}}[ -]?\d{{7}}[ -]?\d{_NUM_RIGHT_BOUND}")
_VAT15_RE = re.compile(r"(?<!\d)(?:\d{15}|\d{3}[ -]\d{4}[ -]\d{4}[ -]\d{4})(?!\d)")
_LABELLED_GOVID_RE = re.compile(
    r"(?i)\b(TFN|ACN|ARBN|IRD|IQAMA|KSA[ \t]+ID|NATIONAL[ \t]+ID|EMIRATES[ \t]+ID|"
    r"CRN|CR|TRN|PASSPORT|BSB|ACCOUNT[ \t]+NO\.?)\b"
    r"([ \t]*(?:no\.?|number|#|:|-)?[ \t]*)"
    r"([A-Z]{0,3}[0-9][0-9 .-]{4,18}[0-9A-Z])\b"
)
_PHONE_RE = re.compile(
    rf"(?:(?<!\w)\+[1-9]\d{{0,2}}(?:[ .-]*\(?\d+\)?){{2,6}}{_NUM_RIGHT_BOUND}"
    rf"|\b0(?:4\d{{2}}|2[012789]\d?|5\d)(?:[ .-]?\d){{6,8}}{_NUM_RIGHT_BOUND}"
    rf"|{_NUM_LEFT_BOUND}(?:\(0[2378]\)[ \t]*|0[2378][ .-]?)\d{{4}}[ .-]?\d{{4}}{_NUM_RIGHT_BOUND}"
    rf"|\b1[38]00[ .-]?\d{{3}}[ .-]?\d{{3}}{_NUM_RIGHT_BOUND}"
    rf"|{_NUM_LEFT_BOUND}13[ .-]\d{{2}}[ .-]\d{{2}}{_NUM_RIGHT_BOUND}"
    rf"|{_NUM_LEFT_BOUND}(?:\(0[234679]\)[ \t]*|0[234679][ .-])"
    rf"\d{{3}}[ .-]?\d{{4}}{_NUM_RIGHT_BOUND}"
    rf"|\b0(?:800|508)[ .-]?\d{{3}}[ .-]?\d{{3,4}}{_NUM_RIGHT_BOUND}"
    rf"|{_NUM_LEFT_BOUND}800[ .-]\d{{4,7}}{_NUM_RIGHT_BOUND}"
    rf"|{_NUM_LEFT_BOUND}(?:\(01[1-7]\)[ \t]*|01[1-7][ .-]?)\d{{3}}[ .-]?\d{{4}}{_NUM_RIGHT_BOUND}"
    rf"|\b9200[ .-]?\d{{5}}{_NUM_RIGHT_BOUND})"
)
_ABN11_RE = re.compile(rf"{_NUM_LEFT_BOUND}\d{{2}}(?:[ .-]?\d{{3}}){{3}}{_NUM_RIGHT_BOUND}")
_KSA_ID10_RE = re.compile(rf"{_NUM_LEFT_BOUND}[127]\d{{9}}{_NUM_RIGHT_BOUND}")
_NZ_IRD_RE = re.compile(rf"{_NUM_LEFT_BOUND}\d{{2,3}}[-.]\d{{3}}[-.]\d{{3}}{_NUM_RIGHT_BOUND}")
_AU_SPACED9_RE = re.compile(rf"{_NUM_LEFT_BOUND}\d{{3}}[ .-]\d{{3}}[ .-]\d{{3}}{_NUM_RIGHT_BOUND}")
_URL_OR_FQDN_RE = re.compile(
    r"(?i)\b(?:https?://|www\.)(?![A-Za-z0-9.-]*\.scrubbed\.invalid\b)"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*"
    r"\.[A-Za-z]{2,24}(?::\d{1,5})?(?:/[^\s\"'<>)]*)?"
)

_HTML_BLOCK_BREAK_RE = re.compile(
    r"(?i)<\s*/?\s*(?:br|p|div|li|tr|td|th|h[1-6]|hr|blockquote|section|article|header|footer)\b[^<>]*>"
)
_HTML_INLINE_TAG_RE = re.compile(r"(?i)</?[a-z][a-z0-9:-]*(?:\s+[^<>]*)?>")
_HONORIFIC_PREFIX_RE = re.compile(r"^(?:Dr|Mr|Mrs|Ms|Mx|Prof|Eng|Sir)\.?\s+")
_AR_HONORIFIC_PREFIX_RE = re.compile(
    r"^(?:السيد|السيدة|الأستاذ|الأستاذة|الاستاذ|الاستاذة|المهندس|المهندسة|الدكتور|الدكتورة)\s+"
)
_ROLE_TITLE_WORDS = frozenset(
    {
        "manager",
        "director",
        "engineer",
        "specialist",
        "analyst",
        "administrator",
        "admin",
        "consultant",
        "coordinator",
        "officer",
        "lead",
        "head",
        "chief",
        "president",
        "vp",
        "supervisor",
        "technician",
        "architect",
        "developer",
        "operator",
        "dispatcher",
        "desk",
        "team",
        "department",
        "dept",
        "support",
        "operations",
        "ops",
        "facilities",
        "billing",
        "accounts",
        "payable",
        "receivable",
        "finance",
        "helpdesk",
        "noc",
        "soc",
        "customer",
        "client",
        "delivery",
        "infrastructure",
        "network",
        "cloud",
        "staff",
        "management",
        "care",
        "portal",
        "automated",
        "notification",
        "notifications",
        "senior",
        "junior",
        "principal",
        "associate",
        "executive",
        "assistant",
        "regional",
        "national",
        "technical",
        "it",
        "ict",
        "msp",
        "sla",
        "sdm",
        "cfo",
        "ciso",
        "cto",
        "ceo",
        "coo",
    }
)
_EN_NAME_TOKEN_PAT = r"[A-Z](?:[a-z]*'[A-Z])?[a-z]{1,}(?:-[A-Z][a-z]{1,})?"
_EN_NAME_LINE_RE = re.compile(rf"^{_EN_NAME_TOKEN_PAT}(?: +{_EN_NAME_TOKEN_PAT}){{0,3}}$")
_EN_SIGNOFF_LINE_RE = re.compile(
    r"(?i)(?:^|[.!?]\s+)(?:kind\s+regards|best\s+regards|warm(?:est)?\s+regards|regards|"
    r"best\s+wishes|all\s+the\s+best|best|sincerely|yours\s+(?:sincerely|faithfully|truly)|"
    r"many\s+thanks|thanks(?:\s+again|\s+so\s+much|\s+a\s+lot)?|thank\s+you|cheers|"
    r"respectfully|cordially)[,!.:-]*$|^(?:--|\u2014|\u2013|___+)$"
)
_AR_SIGNOFF_LINE_RE = re.compile(
    r"^(?:مع\s+تحيات|مع\s+خالص\s+التحية|مع\s+فائق\s+الاحترام|"
    r"وتفضلوا\s+بقبول\s+فائق\s+الاحترام|تحياتي|شكراً(?:\s+جزيلاً)?|شكرا(?:\s+جزيلا)?)$"
)
_SIG_TITLE_SPLIT_RE = re.compile(r"(?:[,|]|\s+[-\u2013\u2014/]\s+)")

_EMAIL_HEADER_DISPLAY_RE = re.compile(r'^\s*"?([^"<>@]{3,80}?)"?\s*<[^<>@]+@[^<>@]+>')
_EN_SALUTATION_OR_SIGNOFF_RE = re.compile(
    r"(?:(?<=\b)|(?<=^))(?:[Kk]ind[ \t]+regards|[Bb]est[ \t]+regards|[Ww]arm(?:est)?[ \t]+regards|"
    r"[Rr]egards|[Bb]est[ \t]+wishes|[Bb]est|[Ss]incerely|[Mm]any[ \t]+thanks|"
    r"[Tt]hank[ \t]+you|[Tt]hanks|[Cc]heers|[Dd]ear|[Hh]i|[Hh]ello|[Aa]ttn|"
    r"[Aa]ttention|[Ss]igned[ \t]+by|[Aa]pproved[ \t]+by|[Rr]equested[ \t]+by|"
    r"[Ss]ent[ \t]+by|[Ss]ite[ \t]+contact|--|—)"
    r"[,:]?[ \t]+"
    r"(?:(?:Dr|Mr|Mrs|Ms|Mx|Prof|Eng|Sir)\.?[ \t]+)?"
    rf"({_EN_NAME_TOKEN_PAT}(?:[ \t]+{_EN_NAME_TOKEN_PAT}){{0,2}})"
)
_AR_PERSON_CUE_RE = re.compile(
    r"(?:السيد|السيدة|الأستاذ|الأستاذة|الاستاذ|الاستاذة|"
    r"المهندس|المهندسة|الدكتور|الدكتورة|مع[ \t]+تحيات)"
    r"[ \t]+([\u0600-\u06FF]{2,}(?:[ \t]+[\u0600-\u06FF]{2,}){0,3})"
)
_AR_CORP_CUE_RE = re.compile(
    r"((?:شركة|مؤسسة|مجموعة)[ \t]+[\u0600-\u06FF]{2,}(?:[ \t]+[\u0600-\u06FF]{2,}){0,4})"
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
    return (0xFB50 <= cp <= 0xFDFF) or (0xFE70 <= cp <= 0xFEF4) or (0xFEFD <= cp <= 0xFEFF)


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


def _decode_non_markup_entities(raw: str) -> str:
    def _rep(m: re.Match[str]) -> str:
        ent = m.group(0)
        if ent.casefold() in _PROTECTED_HTML_ENTITIES:
            return ent
        decoded = html.unescape(ent)
        if decoded in {"<", ">", "&", '"', "'"}:
            return ent
        return decoded

    return _HTML_ENTITY_RE.sub(_rep, raw).translate(_NBSP_SPACE_TABLE)


def _html_to_logical_text(raw: str) -> str:
    unent = _decode_non_markup_entities(raw.translate(_ZERO_WIDTH_TABLE))
    with_breaks = _HTML_BLOCK_BREAK_RE.sub("\n", unent)
    stripped = _HTML_INLINE_TAG_RE.sub("", with_breaks)
    return normalize_bilingual_text(stripped)


def _is_role_or_stopword_phrase(phrase: str) -> bool:
    parts = [p.strip(".'\"") for p in re.split(r"[\s-]+", phrase) if p.strip(".'\"")]
    if not parts:
        return True
    return all(
        (p.casefold() in _ROLE_TITLE_WORDS or p.casefold() in _STEM_STOPWORDS) for p in parts
    )


def _iter_nested_strings(value: Any) -> list[str]:
    out: list[str] = []
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, Mapping):
        for sub_v in value.values():
            out.extend(_iter_nested_strings(sub_v))
    elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        for item in value:
            out.extend(_iter_nested_strings(item))
    return out


def _hmac_token(salt: bytes, domain_tag: str) -> str:
    return hmac.new(salt, domain_tag.encode("utf-8"), hashlib.sha256).hexdigest()[:16].upper()


def _normalize_compact_id(raw: str) -> str:
    digits = raw.translate(_ARABIC_DIGITS_TABLE)
    return re.sub(r"[\s().-]+", "", digits).upper()


def _is_all_stopwords(phrase: str) -> bool:
    words = [w.strip(".,،؛:&()[]{}\"'") for w in phrase.split() if w.strip(".,،؛:&()[]{}\"'")]
    if not words:
        return True
    return all(w.casefold() in _STEM_STOPWORDS for w in words)


def _extract_company_stems(full_name: str) -> list[str]:
    norm = normalize_bilingual_text(full_name).strip()
    if not norm:
        return []
    candidates: list[str] = [norm]
    seen = {norm}

    def _maybe_add(candidate: str) -> None:
        cleaned = candidate.strip(" ,.-،؛:")
        is_upper_acronym = len(cleaned) == 3 and cleaned.isupper() and cleaned.isalpha()
        if (len(cleaned) < 4 and not is_upper_acronym) or cleaned in seen:
            return
        if _is_all_stopwords(cleaned) or cleaned.casefold() in _SAFE_OPERATIONAL_LITERALS:
            return
        seen.add(cleaned)
        candidates.append(cleaned)

    cur = norm
    while True:
        stripped = _LEGAL_OR_DESCRIPTOR_SUFFIX_RE.sub("", cur).strip(" ,.-،؛:")
        if not stripped or stripped == cur:
            break
        cur = stripped
        _maybe_add(cur)

    for item in list(candidates):
        ar_stripped = _AR_CORP_PREFIX_RE.sub("", item).strip(" ,.-،؛:")
        if ar_stripped and ar_stripped != item:
            _maybe_add(ar_stripped)

    return candidates


def _extract_person_tokens(full_name: str) -> list[str]:
    norm = normalize_bilingual_text(full_name).strip()
    if not norm:
        return []
    tokens: list[str] = []
    for raw_word in re.split(r"[\s,،؛:/()]+", norm):
        word = raw_word.strip(".'\"-")
        if not word:
            continue
        subparts = [word]
        if "-" in word:
            subparts.extend(p for p in word.split("-") if p)
        for part in subparts:
            cf = part.casefold()
            if cf in _STEM_STOPWORDS or cf in _NAME_PARTICLE_STOPWORDS:
                continue
            has_ar = any(_is_arabic_letter(ord(c)) for c in part)
            min_len = 3 if has_ar else 4
            if len(part) >= min_len and not part.isdigit():
                tokens.append(part)
    return tokens


def _is_ar_stopword(word: str) -> bool:
    cleaned = word.strip(".,،؛:!؟()[]{}\"'")
    if not cleaned:
        return True
    if cleaned in _AR_BOUNDARY_STOPWORDS:
        return True
    return bool(
        cleaned.startswith("و") and len(cleaned) > 3 and cleaned[1:] in _AR_BOUNDARY_STOPWORDS
    )


def _compile_alias_regex(alias: str) -> re.Pattern[str]:
    parts = [re.escape(p) for p in alias.split() if p]
    body = r"\s+".join(parts)
    flags = 0 if (len(alias) == 3 and alias.isupper() and alias.isalpha()) else re.IGNORECASE
    return re.compile(
        rf"(?<![A-Za-z0-9_\u0600-\u06FF]){body}(?![A-Za-z0-9_\u0600-\u06FF])",
        flags=flags,
    )


def _is_valid_iana_tz(val: str) -> bool:
    if "/" not in val or " " in val or len(val) > 48:
        return False
    try:
        ZoneInfo(val)
        return True
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return False


class _JumpBoxScrubber:
    """Two-pass commercial_partner_id-consistent HMAC-SHA256 scrubber."""

    def __init__(self, salt: bytes) -> None:
        self._salt = salt
        self._nonce = secrets.token_hex(16)
        self._sentinel_split_re = re.compile(rf"(__GL_(?:KEEP|TOK)_{self._nonce}_\d+__)")
        self.escrow_reverse_map: dict[str, str] = {}
        self._alias_map: dict[str, str] = {}
        self._alias_map_casefolded: set[str] = set()
        self._compiled_aliases: list[tuple[re.Pattern[str], str]] = []
        self._partner_tokens: dict[str, dict[str, str]] = {}
        self._employee_tokens: dict[str, dict[str, str]] = {}
        self._harvested_substrings: set[str] = set()
        self._auth_full_names: set[str] = set()
        self._auth_compact_full_names: set[str] = set()
        self._auth_exact_company_stems: set[str] = set()
        self._auth_person_tokens: set[str] = set()
        self._auth_distinctive_company_stems: set[str] = set()
        self._auth_structured_identifiers: set[str] = set()
        self._structural_ref_map: dict[str, str] = {}
        self._slug_rewrite_map: dict[str, str] = {}
        self._mapped_studio_keys: set[tuple[str, str]] = set()
        self._mapped_studio_enum_values: dict[tuple[str, str], set[str]] = {}
        self._safe_low_card_code_cols: set[tuple[str, str]] = set()

    def _record_token(self, token: str, raw_original: str) -> str:
        if raw_original and token not in self.escrow_reverse_map:
            self.escrow_reverse_map[token] = raw_original
        return token

    def _add_alias(self, surface: str, replacement: str, *, track_substring: bool = True) -> None:
        cleaned = surface.strip()
        if len(cleaned) < 3:
            return
        if track_substring and len(cleaned) >= 4:
            self._harvested_substrings.add(cleaned.casefold())
            compact = re.sub(r"[\s_-]+", "", cleaned.casefold())
            if len(compact) >= 4:
                self._harvested_substrings.add(compact)
        variants = {
            cleaned,
            normalize_bilingual_text(cleaned),
            html.escape(cleaned, quote=False),
            html.escape(cleaned, quote=True),
        }
        for var in variants:
            v_clean = var.strip()
            v_cf = v_clean.casefold()
            if len(v_clean) >= 3 and v_cf not in self._alias_map_casefolded:
                self._alias_map[v_clean] = replacement
                self._alias_map_casefolded.add(v_cf)

    def _index_auth_structured_id(self, raw_id: str) -> None:
        cleaned = raw_id.strip()
        if not cleaned:
            return
        cf = cleaned.casefold()
        if len(cf) >= 5:
            self._auth_structured_identifiers.add(cf)
        compact = _normalize_compact_id(cleaned).casefold()
        if len(compact) >= 5:
            self._auth_structured_identifiers.add(compact)

    def _index_auth_person(self, raw_name: str) -> None:
        norm = _normalize_auth_text(raw_name)
        if not norm:
            return
        toks = _split_boundary_tokens(norm)
        if len(toks) >= 2:
            self._auth_full_names.add(" ".join(toks))
            compact = "".join(toks)
            if len(compact) >= 6:
                self._auth_compact_full_names.add(compact)
        for ptok in _extract_person_tokens(norm):
            cf = ptok.casefold()
            self._auth_person_tokens.add(cf)
            if "'" in cf or "-" in cf:
                no_sep = cf.replace("'", "").replace("-", "")
                has_ar_no_sep = any(_is_arabic_letter(ord(c)) for c in no_sep)
                if (
                    len(no_sep) >= (3 if has_ar_no_sep else 4)
                    and no_sep not in _STEM_STOPWORDS
                    and no_sep not in _NAME_PARTICLE_STOPWORDS
                ):
                    self._auth_person_tokens.add(no_sep)
                for sub in re.split(r"['-]+", cf):
                    has_ar = any(_is_arabic_letter(ord(c)) for c in sub)
                    if (
                        len(sub) >= (3 if has_ar else 4)
                        and sub not in _STEM_STOPWORDS
                        and sub not in _NAME_PARTICLE_STOPWORDS
                    ):
                        self._auth_person_tokens.add(sub)
            for sub in _split_boundary_tokens(ptok):
                has_ar = any(_is_arabic_letter(ord(c)) for c in sub)
                if (
                    len(sub) >= (3 if has_ar else 4)
                    and sub not in _STEM_STOPWORDS
                    and sub not in _NAME_PARTICLE_STOPWORDS
                ):
                    self._auth_person_tokens.add(sub)

    def _index_auth_company(self, raw_name: str) -> None:
        norm = _normalize_auth_text(raw_name)
        if not norm:
            return
        stems = _extract_company_stems(norm)
        if not stems:
            return
        raw_words = [w for w in norm.split() if w]
        is_literal_single_word = len(raw_words) == 1
        for stem in stems:
            s_norm = _normalize_auth_text(stem)
            if not s_norm:
                continue
            self._auth_exact_company_stems.add(s_norm.casefold())
            s_toks = _split_boundary_tokens(s_norm)
            if len(s_toks) >= 2:
                self._auth_full_names.add(" ".join(s_toks))
                compact = "".join(s_toks)
                if len(compact) >= 6:
                    self._auth_compact_full_names.add(compact)
            elif len(s_toks) == 1:
                tok = s_toks[0]
                has_ar = any(_is_arabic_letter(ord(c)) for c in tok)
                if (
                    len(tok) >= (3 if has_ar else 4)
                    and tok not in _STEM_STOPWORDS
                    and (is_literal_single_word or tok not in _DECLARED_ENUM_ORDINARY_OPS_NOUNS)
                ):
                    self._auth_distinctive_company_stems.add(tok)

        shortest = _normalize_auth_text(stems[-1])
        if shortest:
            if "-" in shortest or "'" in shortest:
                compact_sh = _COMPACT_LETTER_STRIP_RE.sub("", shortest).casefold()
                if len(compact_sh) >= 6 and compact_sh not in _DECLARED_ENUM_ORDINARY_OPS_NOUNS:
                    self._auth_compact_full_names.add(compact_sh)
            for part in _split_boundary_tokens(shortest):
                has_ar = any(_is_arabic_letter(ord(c)) for c in part)
                if (
                    len(part) >= (3 if has_ar else 4)
                    and part not in _STEM_STOPWORDS
                    and part not in _NAME_PARTICLE_STOPWORDS
                    and (is_literal_single_word or part not in _DECLARED_ENUM_ORDINARY_OPS_NOUNS)
                ):
                    self._auth_distinctive_company_stems.add(part)

    def _register_person_name(
        self,
        raw_name: str,
        person_tok: str,
        *,
        authoritative: bool = False,
    ) -> None:
        cleaned = raw_name.strip()
        if not cleaned:
            return
        self._record_token(person_tok, cleaned)
        self._add_alias(cleaned, person_tok)
        for ptok in _extract_person_tokens(cleaned):
            self._add_alias(ptok, person_tok)
        if authoritative:
            self._index_auth_person(cleaned)

    def _register_company_name(
        self,
        raw_name: str,
        org_tok: str,
        *,
        authoritative: bool = False,
    ) -> None:
        cleaned = raw_name.strip()
        if not cleaned:
            return
        self._record_token(org_tok, cleaned)
        for stem in _extract_company_stems(cleaned):
            self._add_alias(stem, org_tok)
        if authoritative:
            self._index_auth_company(cleaned)

    def _harvest_conversational_names(self, raw_text: str) -> None:
        if not raw_text:
            return
        norm = _html_to_logical_text(raw_text)

        for m in _EN_SALUTATION_OR_SIGNOFF_RE.finditer(norm):
            cand = m.group(1).strip()
            words = [w for w in cand.split() if w.casefold() not in _STEM_STOPWORDS]
            if not words:
                continue
            phrase = " ".join(words)
            if len(phrase) >= 4 and not _is_role_or_stopword_phrase(phrase):
                existing = self._alias_map.get(phrase)
                ptok = (
                    existing or f"CONTACT_{_hmac_token(self._salt, f'person:{phrase.casefold()}')}"
                )
                self._register_person_name(phrase, ptok)

        lines = norm.split("\n")
        for idx, line in enumerate(lines):
            stripped_ln = line.strip()
            if not stripped_ln:
                continue
            if _EN_SIGNOFF_LINE_RE.search(stripped_ln):
                for nxt in lines[idx + 1 : idx + 4]:
                    nxt_clean = nxt.strip()
                    if not nxt_clean:
                        continue
                    head_seg = _SIG_TITLE_SPLIT_RE.split(nxt_clean, maxsplit=1)[0].strip(" .,-:")
                    head_seg = _HONORIFIC_PREFIX_RE.sub("", head_seg).strip()
                    if (
                        len(head_seg) >= 4
                        and _EN_NAME_LINE_RE.fullmatch(head_seg)
                        and not _is_role_or_stopword_phrase(head_seg)
                    ):
                        existing = self._alias_map.get(head_seg)
                        ptok = existing or (
                            f"CONTACT_{_hmac_token(self._salt, f'person:{head_seg.casefold()}')}"
                        )
                        self._register_person_name(head_seg, ptok)
                    break

            ar_cue_cand = stripped_ln.strip(".,،؛:!؟- ")
            if _AR_SIGNOFF_LINE_RE.fullmatch(ar_cue_cand):
                for nxt in lines[idx + 1 : idx + 4]:
                    nxt_clean = nxt.strip()
                    if not nxt_clean:
                        continue
                    head_ar = _SIG_TITLE_SPLIT_RE.split(nxt_clean, maxsplit=1)[0].strip()
                    head_ar = _AR_HONORIFIC_PREFIX_RE.sub("", head_ar).strip()
                    kept_sig: list[str] = []
                    for w in head_ar.split()[:4]:
                        w_clean = w.strip(".,،؛:!؟()[]{}\"'")
                        if (
                            not w_clean
                            or not any(_is_arabic_letter(ord(ch)) for ch in w_clean)
                            or _is_ar_stopword(w_clean)
                            or w_clean in _AR_CORP_SUFFIX_WORDS
                        ):
                            break
                        kept_sig.append(w_clean)
                    if kept_sig:
                        ar_phrase = " ".join(kept_sig)
                        existing = self._alias_map.get(ar_phrase)
                        ptok = existing or (
                            f"CONTACT_{_hmac_token(self._salt, f'person:{ar_phrase}')}"
                        )
                        self._register_person_name(ar_phrase, ptok)
                    break

        for m in _AR_PERSON_CUE_RE.finditer(norm):
            tail_words = m.group(1).split()
            kept: list[str] = []
            for w in tail_words:
                w_clean = w.strip(".,،؛:!؟()[]{}\"'")
                if not w_clean or _is_ar_stopword(w_clean) or w_clean in _AR_CORP_SUFFIX_WORDS:
                    break
                kept.append(w_clean)
            if kept:
                phrase = " ".join(kept)
                existing = self._alias_map.get(phrase)
                ptok = existing or f"CONTACT_{_hmac_token(self._salt, f'person:{phrase}')}"
                self._register_person_name(phrase, ptok)

        for m in _AR_CORP_CUE_RE.finditer(norm):
            words = m.group(1).split()
            if len(words) < 2:
                continue
            kept_corp = [words[0]]
            for w in words[1:]:
                w_clean = w.strip(".,،؛:!؟()[]{}\"'")
                if not w_clean or _is_ar_stopword(w_clean):
                    break
                kept_corp.append(w_clean)
                if w_clean in _AR_CORP_SUFFIX_WORDS:
                    break
            if len(kept_corp) >= 2:
                corp_phrase = " ".join(kept_corp)
                if not _is_all_stopwords(corp_phrase):
                    existing = self._alias_map.get(corp_phrase)
                    otok = existing or f"ORG_{_hmac_token(self._salt, f'org_phrase:{corp_phrase}')}"
                    self._register_company_name(corp_phrase, otok)

    def _should_tokenize_structural_ref(self, ref_val: str) -> bool:
        cleaned = ref_val.strip()
        if not cleaned or _MINTED_TOKEN_FULL_RE.fullmatch(cleaned):
            return False
        if cleaned.isdigit():
            return False
        cf = cleaned.casefold()
        for sub in self._harvested_substrings:
            if len(sub) >= 4 and sub in cf:
                return True
        if any(_is_arabic_letter(ord(c)) for c in cleaned):
            return True
        if " " in cleaned or "@" in cleaned:
            return True
        if re.search(r"[A-Z][a-z]{2,}", cleaned):
            return True
        return not bool(_OPAQUE_STRUCTURAL_REF_RE.fullmatch(cleaned))

    def _index_partner_group(
        self,
        partners: Sequence[Mapping[str, Any]],
        *,
        record_partner_tokens: bool,
    ) -> None:
        parent_map: dict[str, str] = {}
        comm_map: dict[str, str] = {}
        canonical_raw_by_norm: dict[str, str] = {}
        for idx, prow in enumerate(partners):
            raw_id = prow.get("id")
            pid_key = (
                _normalize_partner_ref(raw_id)
                or (str(raw_id).strip() if raw_id not in (None, False, "") else "")
                or f"_anon_{idx}"
            )
            if raw_id not in (None, False, "") and not isinstance(raw_id, (list, tuple)):
                canonical_raw_by_norm.setdefault(pid_key, str(raw_id))
            raw_comm = prow.get("commercial_partner_id")
            comm_norm = _normalize_partner_ref(raw_comm)
            if comm_norm is not None:
                comm_map[pid_key] = comm_norm
                if raw_comm not in (None, False, "") and not isinstance(raw_comm, (list, tuple)):
                    canonical_raw_by_norm.setdefault(comm_norm, str(raw_comm))
            raw_parent = prow.get("parent_id")
            parent_norm = _normalize_partner_ref(raw_parent)
            if parent_norm is not None:
                parent_map[pid_key] = parent_norm
                if raw_parent not in (None, False, "") and not isinstance(
                    raw_parent, (list, tuple)
                ):
                    canonical_raw_by_norm.setdefault(parent_norm, str(raw_parent))

        def _resolve_root_comm(pid_key: str) -> str:
            visited: set[str] = set()
            cur = comm_map.get(pid_key, pid_key)
            while cur in parent_map and cur not in visited:
                visited.add(cur)
                nxt = comm_map.get(parent_map[cur], parent_map[cur])
                if nxt == cur:
                    break
                cur = nxt
            return comm_map.get(cur, cur)

        for idx, prow in enumerate(partners):
            raw_id = prow.get("id")
            pid = str(raw_id) if raw_id not in (None, False, "") else f"_anon_{idx}"
            pid_key = _normalize_partner_ref(raw_id) or pid
            root_comm = _resolve_root_comm(pid_key)
            # Preserve exact v0.1.3 raw-ID HMAC consistency across parent/subsidiary hierarchies
            hmac_comm_basis = (
                canonical_raw_by_norm.get(root_comm, root_comm)
                if record_partner_tokens
                else root_comm
            )
            org_hex = _hmac_token(self._salt, f"org:{hmac_comm_basis}")
            org_tok = f"ORG_{org_hex}"
            org_domain = f"org-{org_hex.lower()}.scrubbed.invalid"
            is_comp = bool(prow.get("is_company", False))

            raw_name = str(prow.get("name") or "").strip()
            if is_comp:
                name_tok = self._record_token(org_tok, raw_name)
                email_tok = f"billing@{org_domain}" if prow.get("email") else ""
                self._register_company_name(raw_name, org_tok, authoritative=True)
            else:
                c_hex = _hmac_token(self._salt, f"contact:{hmac_comm_basis}:{pid}")
                name_tok = self._record_token(f"CONTACT_{c_hex}", raw_name)
                email_tok = f"contact-{c_hex.lower()}@{org_domain}" if prow.get("email") else ""
                self._register_person_name(raw_name, name_tok, authoritative=True)

            for comp_field in ("commercial_company_name", "parent_name"):
                cval = str(prow.get(comp_field) or "").strip()
                if cval:
                    self._register_company_name(cval, org_tok, authoritative=True)
            for m2o_field in ("commercial_partner_id", "parent_id"):
                m2o_val = prow.get(m2o_field)
                if (
                    isinstance(m2o_val, (list, tuple))
                    and len(m2o_val) >= 2
                    and isinstance(m2o_val[1], str)
                    and m2o_val[1].strip()
                ):
                    self._register_company_name(m2o_val[1].strip(), org_tok, authoritative=True)

            raw_email = str(prow.get("email") or "").strip()
            if raw_email:
                self._record_token(email_tok, raw_email)
                self._add_alias(raw_email, email_tok)
                self._index_auth_structured_id(raw_email)

            raw_phone = str(prow.get("phone") or "").strip()
            phone_tok = ""
            if raw_phone:
                norm_ph = _normalize_compact_id(raw_phone)
                phone_tok = self._record_token(
                    f"PHONE_{_hmac_token(self._salt, f'phone:{norm_ph}')}",
                    raw_phone,
                )
                self._add_alias(raw_phone, phone_tok, track_substring=False)
                self._add_alias(norm_ph, phone_tok, track_substring=False)
                self._index_auth_structured_id(raw_phone)

            raw_mobile = str(prow.get("mobile") or "").strip()
            mobile_tok = ""
            if raw_mobile:
                norm_mob = _normalize_compact_id(raw_mobile)
                mobile_tok = self._record_token(
                    f"PHONE_{_hmac_token(self._salt, f'phone:{norm_mob}')}",
                    raw_mobile,
                )
                self._add_alias(raw_mobile, mobile_tok, track_substring=False)
                self._add_alias(norm_mob, mobile_tok, track_substring=False)
                self._index_auth_structured_id(raw_mobile)

            raw_vat = str(prow.get("vat") or "").strip()
            vat_tok = ""
            if raw_vat:
                norm_vat = _normalize_compact_id(raw_vat)
                vat_tok = self._record_token(
                    f"TAX_{_hmac_token(self._salt, f'tax:{norm_vat}')}",
                    raw_vat,
                )
                self._add_alias(raw_vat, vat_tok, track_substring=False)
                self._add_alias(norm_vat, vat_tok, track_substring=False)
                self._index_auth_structured_id(raw_vat)

            raw_iban = str(prow.get("iban") or "").strip()
            iban_tok = ""
            if raw_iban:
                norm_ib = _normalize_compact_id(raw_iban)
                iban_tok = self._record_token(
                    f"IBAN_{_hmac_token(self._salt, f'iban:{norm_ib}')}",
                    raw_iban,
                )
                self._add_alias(raw_iban, iban_tok, track_substring=False)
                self._add_alias(norm_ib, iban_tok, track_substring=False)
                self._index_auth_structured_id(raw_iban)

            if record_partner_tokens:
                tok_dict: dict[str, str] = {
                    "name": name_tok,
                    "email": email_tok,
                    "phone": phone_tok,
                    "vat": vat_tok,
                    "iban": iban_tok,
                }
                if "display_name" in prow:
                    tok_dict["display_name"] = name_tok
                if "commercial_company_name" in prow:
                    tok_dict["commercial_company_name"] = (
                        org_tok if prow.get("commercial_company_name") else ""
                    )
                if "parent_name" in prow:
                    tok_dict["parent_name"] = org_tok if prow.get("parent_name") else ""
                if "mobile" in prow:
                    tok_dict["mobile"] = mobile_tok
                self._partner_tokens[pid] = tok_dict

    def index_entities(
        self,
        partners: Sequence[Mapping[str, Any]],
        employees: Sequence[Mapping[str, Any]],
        non_customer_partners: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        self._index_partner_group(partners, record_partner_tokens=True)

        for erow in employees:
            eid = str(erow["id"])
            e_hex = _hmac_token(self._salt, f"emp:{eid}")
            raw_name = str(erow.get("name") or "").strip()
            eng_tok = self._record_token(f"ENG_{e_hex}", raw_name)
            self._register_person_name(raw_name, eng_tok, authoritative=True)

            raw_email = str(erow.get("email") or erow.get("work_email") or "").strip()
            email_tok = ""
            if raw_email:
                email_tok = self._record_token(
                    f"eng-{e_hex.lower()}@msp.scrubbed.invalid",
                    raw_email,
                )
                self._add_alias(raw_email, email_tok)
            for ef in ("email", "work_email"):
                ev = str(erow.get(ef) or "").strip()
                if ev:
                    self._index_auth_structured_id(ev)

            raw_phone = str(erow.get("phone") or erow.get("work_phone") or "").strip()
            phone_tok = ""
            if raw_phone:
                norm_ph = _normalize_compact_id(raw_phone)
                phone_tok = self._record_token(
                    f"PHONE_{_hmac_token(self._salt, f'phone:{norm_ph}')}",
                    raw_phone,
                )
                self._add_alias(raw_phone, phone_tok, track_substring=False)
                self._add_alias(norm_ph, phone_tok, track_substring=False)
            for pf in ("phone", "work_phone"):
                pv = str(erow.get(pf) or "").strip()
                if pv:
                    self._index_auth_structured_id(pv)

            raw_mob = str(erow.get("mobile_phone") or "").strip()
            mob_tok = ""
            if raw_mob:
                norm_m = _normalize_compact_id(raw_mob)
                mob_tok = self._record_token(
                    f"PHONE_{_hmac_token(self._salt, f'phone:{norm_m}')}",
                    raw_mob,
                )
                self._add_alias(raw_mob, mob_tok, track_substring=False)
                self._add_alias(norm_m, mob_tok, track_substring=False)
                self._index_auth_structured_id(raw_mob)

            emp_dict: dict[str, str] = {
                "name": eng_tok,
                "email": email_tok,
                "phone": phone_tok,
            }
            if "work_email" in erow:
                emp_dict["work_email"] = email_tok if erow.get("work_email") else ""
            if "work_phone" in erow:
                emp_dict["work_phone"] = phone_tok if erow.get("work_phone") else ""
            if "mobile_phone" in erow:
                emp_dict["mobile_phone"] = mob_tok
            self._employee_tokens[eid] = emp_dict

        # Index scrub-only non-customer partners AFTER employees so dual-listed
        # engineers consistently map to ENG_* (first-writer-wins in _add_alias).
        if non_customer_partners:
            self._index_partner_group(non_customer_partners, record_partner_tokens=False)

        self._rebuild_compiled_aliases()

    def _rebuild_compiled_aliases(self) -> None:
        ordered_aliases = sorted(
            self._alias_map.items(),
            key=lambda kv: (-len(kv[0]), kv[0]),
        )
        self._compiled_aliases = [
            (_compile_alias_regex(surface), token) for surface, token in ordered_aliases
        ]

    def harvest_bundle_context(
        self,
        *,
        jsonl_rows_by_file: Mapping[str, Sequence[Mapping[str, Any]]],
        contract_texts: Mapping[str, str],
    ) -> None:
        """Pass-1 cross-file harvesting of Studio mappings, headers, salutations, and REF_ joins."""
        # 1. Optional studio_mappings.jsonl bidirectional field_aliases + value_maps
        for mrow in jsonl_rows_by_file.get("studio_mappings.jsonl", ()):
            src_model = str(mrow.get("source_model") or "").strip()
            target_files = _MODEL_TO_JSONL.get(src_model, ())
            f_aliases = mrow.get("field_aliases")
            v_maps = mrow.get("value_maps")
            canonical_to_x: dict[str, list[str]] = {}
            if isinstance(f_aliases, Mapping):
                for raw_k, raw_v in f_aliases.items():
                    k_str = str(raw_k).strip()
                    v_str = str(raw_v).strip() if isinstance(raw_v, str) else ""
                    if k_str.startswith("x_"):
                        for tf in target_files:
                            self._mapped_studio_keys.add((tf, k_str))
                        if v_str:
                            canonical_to_x.setdefault(v_str, []).append(k_str)
                    if v_str.startswith("x_"):
                        for tf in target_files:
                            self._mapped_studio_keys.add((tf, v_str))
                        if k_str:
                            canonical_to_x.setdefault(k_str, []).append(v_str)
            if isinstance(v_maps, Mapping):
                for vm_key, vm_dict in v_maps.items():
                    if not isinstance(vm_dict, Mapping):
                        continue
                    allowed_vals = {str(raw_enum) for raw_enum in vm_dict}
                    x_candidates = list(canonical_to_x.get(str(vm_key), []))
                    if str(vm_key).startswith("x_"):
                        x_candidates.append(str(vm_key))
                    for xk in x_candidates:
                        for tf in target_files:
                            self._mapped_studio_enum_values.setdefault((tf, xk), set()).update(
                                allowed_vals
                            )

        # 2. Structured chatter headers & conversational salutation/sign-off/Arabic cues
        for crow in jsonl_rows_by_file.get("chatter.jsonl", ()):
            a_name = str(crow.get("author_name") or "").strip()
            if a_name and not _is_all_stopwords(a_name):
                existing = self._alias_map.get(a_name)
                ptok = (
                    existing or f"CONTACT_{_hmac_token(self._salt, f'person:{a_name.casefold()}')}"
                )
                self._register_person_name(
                    a_name,
                    ptok,
                    authoritative=not _is_ops_mailbox_display_name(a_name),
                )
            for hdr_field in ("email_from", "reply_to"):
                hdr_val = str(crow.get(hdr_field) or "").strip()
                if hdr_val:
                    m_disp = _EMAIL_HEADER_DISPLAY_RE.match(hdr_val)
                    if m_disp:
                        dname = m_disp.group(1).strip()
                        if dname and "@" not in dname and not _is_all_stopwords(dname):
                            existing = self._alias_map.get(dname)
                            ptok = existing or (
                                f"CONTACT_{_hmac_token(self._salt, f'person:{dname.casefold()}')}"
                            )
                            self._register_person_name(
                                dname,
                                ptok,
                                authoritative=not _is_ops_mailbox_display_name(dname),
                            )

        for fname, rows in jsonl_rows_by_file.items():
            if fname == "studio_mappings.jsonl":
                continue
            for row in rows:
                for s_val in _iter_nested_strings(row):
                    self._harvest_conversational_names(s_val)

        for ctext in contract_texts.values():
            self._harvest_conversational_names(ctext)

        # 3. Structural reference join map (REF_<HMAC10>) across agreements/events/chatter
        for fname, ref_keys in _STRUCTURAL_REF_KEYS_BY_FILE.items():
            for row in jsonl_rows_by_file.get(fname, ()):
                for rk in ref_keys:
                    rval = row.get(rk)
                    if isinstance(rval, str) and rval.strip():
                        raw_ref = rval.strip()
                        if (
                            raw_ref not in self._structural_ref_map
                            and self._should_tokenize_structural_ref(raw_ref)
                        ):
                            ref_tok = self._record_token(
                                f"REF_{_hmac_token(self._salt, f'ref:{raw_ref}')}",
                                raw_ref,
                            )
                            self._structural_ref_map[raw_ref] = ref_tok
                            self._add_alias(raw_ref, ref_tok, track_substring=False)

        self._rebuild_compiled_aliases()

        # 3b. Pseudonymize non-opaque tenant/engineer slugs that embed harvested PII (C-B08)
        def _maybe_rewrite_slug(raw_slug: Any, *, prefix: str) -> None:
            if not isinstance(raw_slug, str):
                return
            cleaned = raw_slug.strip()
            if not cleaned or cleaned in self._slug_rewrite_map:
                return
            cf = cleaned.casefold()
            has_pii_substr = any(len(sub) >= 4 and sub in cf for sub in self._harvested_substrings)
            if has_pii_substr or "@" in cleaned or any(_is_arabic_letter(ord(c)) for c in cleaned):
                tok = f"{prefix}_{_hmac_token(self._salt, f'slug:{prefix}:{cleaned}').lower()}"
                self._record_token(tok, cleaned)
                self._slug_rewrite_map[cleaned] = tok

        for row in jsonl_rows_by_file.get("partners.jsonl", ()):
            _maybe_rewrite_slug(row.get("tenant_id"), prefix="tenant")
            _maybe_rewrite_slug(row.get("tenant_slug"), prefix="tenant")
        for row in jsonl_rows_by_file.get("employees.jsonl", ()):
            _maybe_rewrite_slug(row.get("engineer_id"), prefix="eng")
            _maybe_rewrite_slug(row.get("engineer_slug"), prefix="eng")

        # 4. Pass-1 low-cardinality code gate for unmapped non-denylisted x_* columns
        for fname, rows in jsonl_rows_by_file.items():
            allowed_keys = _CANONICAL_FILE_KEYS.get(fname, frozenset())
            col_values: dict[str, list[str]] = {}
            col_invalid: set[str] = set()
            for row in rows:
                for k, v in row.items():
                    if k in allowed_keys or (fname, k) in self._mapped_studio_keys:
                        continue
                    if _PII_KEY_DENYLIST_RE.search(k):
                        col_invalid.add(k)
                        continue
                    if v is None or isinstance(v, (bool, int, float)):
                        continue
                    if isinstance(v, str):
                        s_val = v.strip()
                        if s_val:
                            col_values.setdefault(k, []).append(s_val)
                    else:
                        col_invalid.add(k)

            for k, vals in col_values.items():
                if k in col_invalid or not vals:
                    continue
                distinct = set(vals)
                if len(distinct) > 16:
                    continue
                if len(vals) > 16 and len(distinct) >= len(vals):
                    continue
                all_code_safe = True
                for dv in distinct:
                    if self._is_closed_operational_scalar_str(dv):
                        continue
                    if _FIVE_CONSEC_DIGITS_RE.search(dv):
                        all_code_safe = False
                        break
                    is_lower_code = bool(
                        _LOW_CARD_LOWER_CODE_RE.fullmatch(dv)
                        and any(ch in "_/-0123456789" for ch in dv)
                    )
                    is_upper_code = bool(_LOW_CARD_UPPER_CODE_RE.fullmatch(dv))
                    if not (is_lower_code or is_upper_code):
                        all_code_safe = False
                        break
                    if self._contains_harvested_or_pii(dv):
                        all_code_safe = False
                        break
                if all_code_safe:
                    self._safe_low_card_code_cols.add((fname, k))

    def _contains_harvested_or_pii(self, val: str) -> bool:
        cf = val.casefold()
        for sub in self._harvested_substrings:
            if len(sub) >= 4 and sub in cf:
                return True
        return self.scrub_free_text(val) != val

    def _has_pii_regex_match(self, val: str) -> bool:
        if not val:
            return False
        decoded = _decode_non_markup_entities(val.translate(_ZERO_WIDTH_TABLE))
        scrubbed = self._scrub_text_core(
            val,
            apply_aliases=False,
            protect_currency_and_clauses=False,
            record_escrow=False,
        )
        return scrubbed != decoded

    def _contains_authoritative_pii_for_declared_enum(self, val: str) -> bool:
        if not val:
            return False
        decoded = _decode_non_markup_entities(val.translate(_ZERO_WIDTH_TABLE))
        norm = _normalize_auth_text(decoded)
        if not norm:
            return False
        norm_cf = norm.casefold()
        if norm_cf in self._auth_exact_company_stems or norm_cf in self._auth_full_names:
            return True

        toks = _split_boundary_tokens(decoded)
        for tok in toks:
            if tok in self._auth_person_tokens or tok in self._auth_distinctive_company_stems:
                return True

        t_len = len(toks)
        for n_sz in (2, 3, 4):
            if t_len < n_sz:
                continue
            for idx in range(t_len - n_sz + 1):
                span = toks[idx : idx + n_sz]
                if " ".join(span) in self._auth_full_names:
                    return True
                if "".join(span) in self._auth_compact_full_names:
                    return True

        compact_letters = _COMPACT_LETTER_STRIP_RE.sub("", norm).casefold()
        if len(compact_letters) >= 6:
            for c_full in self._auth_compact_full_names:
                if c_full in compact_letters:
                    return True

        compact_id = _normalize_compact_id(decoded).casefold()
        for auth_id in self._auth_structured_identifiers:
            if auth_id in norm_cf or (compact_id and auth_id in compact_id):
                return True

        return self._has_pii_regex_match(val)

    def _scrub_studio_mapping_container(
        self,
        x_key: str,
        value: Any,
        *,
        is_pii_key: bool,
    ) -> Any:
        if value is None or isinstance(value, (bool, int, float)):
            return value
        if isinstance(value, str):
            if is_pii_key:
                if self._is_closed_operational_scalar_str(value.strip()):
                    return value
                return self._mint_custom_token(x_key, value)
            if self._contains_authoritative_pii_for_declared_enum(value):
                return self._mint_custom_token(x_key, value)
            return value
        if isinstance(value, list):
            return [
                self._scrub_studio_mapping_container(x_key, it, is_pii_key=is_pii_key)
                for it in value
            ]
        if isinstance(value, dict):
            return {
                str(k): self._scrub_studio_mapping_container(
                    f"{x_key}_{k}",
                    v,
                    is_pii_key=is_pii_key or bool(_PII_KEY_DENYLIST_RE.search(str(k))),
                )
                for k, v in value.items()
            }
        return self._mint_custom_token(x_key, str(value))

    def _scrub_studio_mapping_record(self, record: Mapping[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        canonical_to_x: dict[str, str] = {}
        f_aliases = record.get("field_aliases")
        if isinstance(f_aliases, Mapping):
            for raw_k, raw_v in f_aliases.items():
                k_str = str(raw_k).strip()
                v_str = str(raw_v).strip() if isinstance(raw_v, str) else ""
                if k_str.startswith("x_") and v_str:
                    canonical_to_x.setdefault(v_str, k_str)
                elif v_str.startswith("x_") and k_str:
                    canonical_to_x.setdefault(k_str, v_str)

        for k, v in record.items():
            if k == "value_maps" and isinstance(v, Mapping):
                scrubbed_vmaps: dict[str, Any] = {}
                for vm_key, vm_dict in v.items():
                    vm_k_str = str(vm_key)
                    if not isinstance(vm_dict, Mapping):
                        scrubbed_vmaps[vm_k_str] = vm_dict
                        continue
                    x_key = (
                        vm_k_str
                        if vm_k_str.startswith("x_")
                        else canonical_to_x.get(vm_k_str, vm_k_str)
                    )
                    is_pii_key = bool(_PII_KEY_DENYLIST_RE.search(x_key))
                    new_map: dict[str, Any] = {}
                    for raw_ek, raw_ev in vm_dict.items():
                        ek_str = str(raw_ek)
                        if is_pii_key or self._contains_authoritative_pii_for_declared_enum(ek_str):
                            new_ek = self._mint_custom_token(x_key, ek_str)
                        else:
                            new_ek = ek_str
                        if isinstance(raw_ev, str) and raw_ev == ek_str:
                            new_ev: Any = new_ek
                        else:
                            new_ev = self._scrub_studio_mapping_container(
                                x_key,
                                raw_ev,
                                is_pii_key=is_pii_key,
                            )
                        new_map[new_ek] = new_ev
                    scrubbed_vmaps[vm_k_str] = new_map
                out[k] = scrubbed_vmaps
            elif k == "defaults" and isinstance(v, Mapping):
                scrubbed_defs: dict[str, Any] = {}
                for dk, dv in v.items():
                    dk_str = str(dk)
                    x_key = (
                        dk_str if dk_str.startswith("x_") else canonical_to_x.get(dk_str, dk_str)
                    )
                    scrubbed_defs[dk_str] = self._scrub_studio_mapping_container(
                        x_key,
                        dv,
                        is_pii_key=bool(_PII_KEY_DENYLIST_RE.search(x_key)),
                    )
                out[k] = scrubbed_defs
            elif k not in _CANONICAL_FILE_KEYS["studio_mappings.jsonl"]:
                out[k] = self._scrub_custom_field_value("studio_mappings.jsonl", k, v)
            else:
                out[k] = self._scrub_json_value(k, v)
        return out

    def _is_closed_operational_scalar_str(self, s_val: str) -> bool:
        if not s_val:
            return True
        if _MINTED_TOKEN_FULL_RE.fullmatch(s_val):
            return True
        if _ISO_FULL_RE.fullmatch(s_val):
            return True
        if _CI_TAG_FULL_RE.fullmatch(s_val) and not self._contains_harvested_or_pii(s_val):
            return True
        if s_val.casefold() in _SAFE_OPERATIONAL_LITERALS:
            return True
        return _is_valid_iana_tz(s_val)

    def _mint_custom_token(self, key: str, raw_val: Any) -> str:
        raw_str = str(raw_val)
        if not raw_str.strip():
            return ""
        tok = f"CUSTOM_{_hmac_token(self._salt, f'custom:{key}:{raw_str}')}"
        return self._record_token(tok, raw_str)

    def _scrub_custom_field_value(self, filename: str, key: str, value: Any) -> Any:
        if value is None or isinstance(value, bool):
            return value

        # Mapped Studio fields preserve declared value_maps enum keys and scrub safe scalars
        if (filename, key) in self._mapped_studio_keys:
            if _PII_KEY_DENYLIST_RE.search(key):
                return self._mint_custom_token(key, value)
            if isinstance(value, str):
                allowed_enums = self._mapped_studio_enum_values.get((filename, key), set())
                if (
                    value in allowed_enums
                    and not self._contains_authoritative_pii_for_declared_enum(value)
                ):
                    return value
                if self._is_closed_operational_scalar_str(value.strip()):
                    return value
                return self._mint_custom_token(key, value)
            if isinstance(value, (int, float)):
                digits_only = re.sub(r"[^0-9]", "", str(abs(value)))
                return value if len(digits_only) <= 5 else self._mint_custom_token(key, value)
            if isinstance(value, list):
                return [self._scrub_custom_field_value(filename, key, it) for it in value]
            return self._mint_custom_token(key, json.dumps(value, sort_keys=True))

        # Gate 1: PII / secret key-name denylist -> unconditional CUSTOM_<HMAC10>
        if _PII_KEY_DENYLIST_RE.search(key):
            if isinstance(value, list):
                return [self._mint_custom_token(key, it) for it in value]
            if isinstance(value, dict):
                return {
                    sub_k: self._mint_custom_token(f"{key}.{sub_k}", sub_v)
                    for sub_k, sub_v in value.items()
                }
            return self._mint_custom_token(key, value)

        # Gate 2: Closed zero-PII operational scalar & Pass-1 low-cardinality code gate
        if isinstance(value, (int, float)):
            digits_only = re.sub(r"[^0-9]", "", str(abs(value)))
            return value if len(digits_only) <= 5 else self._mint_custom_token(key, value)
        if isinstance(value, str):
            s_val = value.strip()
            if self._is_closed_operational_scalar_str(s_val):
                return value
            if (
                filename,
                key,
            ) in self._safe_low_card_code_cols and not self._contains_harvested_or_pii(s_val):
                return value
            return self._mint_custom_token(key, value)
        if isinstance(value, list):
            return [self._scrub_custom_field_value(filename, key, it) for it in value]
        if isinstance(value, dict):
            return {
                sub_k: self._scrub_custom_field_value(filename, f"{key}_{sub_k}", sub_v)
                for sub_k, sub_v in value.items()
            }
        return self._mint_custom_token(key, value)

    def scrub_free_text(self, text: str) -> str:
        return self._scrub_text_core(
            text,
            apply_aliases=True,
            protect_currency_and_clauses=True,
            record_escrow=True,
        )

    def _scrub_text_core(
        self,
        text: str,
        *,
        apply_aliases: bool,
        protect_currency_and_clauses: bool,
        record_escrow: bool,
    ) -> str:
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
            if record_escrow:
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

        # Pre-pass: strip zero-width chars, inline formatting tags splitting tokens, and entities
        working = _decode_non_markup_entities(text.translate(_ZERO_WIDTH_TABLE))
        if "<" in working and ">" in working:
            working = _INLINE_FORMAT_TAG_RE.sub("", working)

        # Step 1: Protect ISO-8601 dates/timestamps, and (for free text) clauses & currency amounts
        working = _ISO_DATE_OR_TS_RE.sub(lambda m: _mint_keep(m.group(0)), working)
        if protect_currency_and_clauses:
            working = _transform_non_sentinels(
                working,
                lambda chunk: _CLAUSE_KEEP_RE.sub(lambda m: _mint_keep(m.group(0)), chunk),
            )
            working = _transform_non_sentinels(
                working,
                lambda chunk: _CURRENCY_PREFIX_RE.sub(lambda m: _mint_keep(m.group(0)), chunk),
            )
            working = _transform_non_sentinels(
                working,
                lambda chunk: _CURRENCY_SUFFIX_RE.sub(lambda m: _mint_keep(m.group(0)), chunk),
            )

        # Step 2: Scrub mailto:/tel: URIs and longest-first entity/contact/employee/ref aliases
        def _scrub_mailto(chunk: str) -> str:
            def _rep(m: re.Match[str]) -> str:
                addr = urllib.parse.unquote(html.unescape(m.group(1))).strip()
                mapped = self._alias_map.get(addr) if apply_aliases else None
                if mapped is None:
                    mapped = f"EMAIL_{_hmac_token(self._salt, f'email:{addr.casefold()}')}"
                return f"mailto:{_mint_tok(mapped, addr)}"

            return _MAILTO_RE.sub(_rep, chunk)

        def _scrub_tel(chunk: str) -> str:
            def _rep(m: re.Match[str]) -> str:
                ph = m.group(1).strip()
                norm_ph = _normalize_compact_id(ph)
                mapped = (self._alias_map.get(norm_ph) if apply_aliases else None) or (
                    f"PHONE_{_hmac_token(self._salt, f'phone:{norm_ph}')}"
                )
                return f"tel:{_mint_tok(mapped, ph)}"

            return _TEL_RE.sub(_rep, chunk)

        working = _transform_non_sentinels(working, _scrub_mailto)
        working = _transform_non_sentinels(working, _scrub_tel)

        if apply_aliases:

            def _apply_alias_pattern(pat: re.Pattern[str], tok: str, src_text: str) -> str:
                def _sub_chunk(chunk: str) -> str:
                    return pat.sub(lambda m: _mint_tok(tok, m.group(0)), chunk)

                return _transform_non_sentinels(src_text, _sub_chunk)

            for pat, tok in self._compiled_aliases:
                working = _apply_alias_pattern(pat, tok, working)

        # Step 3: Single-pass ordered non-overlapping span collector for residual PII (C-M16)
        _SWEEP_SPECS: tuple[tuple[re.Pattern[str], str, str, bool, bool, int], ...] = (
            (_EMAIL_RE, "EMAIL", "email", True, False, 0),
            (_PCT_EMAIL_RE, "EMAIL", "email", True, True, 0),
            (_OBF_EMAIL_RE, "EMAIL", "email", True, False, 0),
            (_URL_OR_FQDN_RE, "HOST", "host", True, False, 0),
            (_IBAN_RE, "IBAN", "iban", False, False, 0),
            (_UAE_EID_RE, "GOVID", "govid", False, False, 0),
            (_VAT15_RE, "TAX", "tax", False, False, 0),
            (_PHONE_RE, "PHONE", "phone", False, False, 6),
            (_ABN11_RE, "TAX", "tax", False, False, 0),
            (_KSA_ID10_RE, "GOVID", "govid", False, False, 0),
            (_NZ_IRD_RE, "GOVID", "govid", False, False, 0),
            (_AU_SPACED9_RE, "GOVID", "govid", False, False, 0),
        )

        def _sweep_all_pii_single_pass(chunk: str) -> str:
            digit_norm = chunk.translate(_ARABIC_DIGITS_TABLE)
            # Collect (priority, start, end, prefix, tag_prefix, casefold_only, unquote_first)
            candidates: list[tuple[int, int, int, str, str, bool, bool]] = []

            for m in _LABELLED_GOVID_RE.finditer(digit_norm):
                id_s, id_e = m.span(3)
                label_cf = m.group(1).strip().upper()
                id_digits = sum(ch.isdigit() for ch in digit_norm[id_s:id_e])
                if label_cf == "BSB":
                    if id_digits != 6:
                        continue
                elif label_cf == "PASSPORT" or label_cf.startswith("ACCOUNT"):
                    if not (6 <= id_digits <= 15):
                        continue
                elif not (8 <= id_digits <= 15):
                    continue
                prefix = "TAX" if label_cf == "TRN" else "GOVID"
                tag_p = "tax" if label_cf == "TRN" else "govid"
                candidates.append((6, id_s, id_e, prefix, tag_p, False, False))

            for prio, (pat, prefix, tag_p, cf_only, unq, min_d) in enumerate(_SWEEP_SPECS):
                eff_prio = prio if prio < 6 else prio + 1
                for m in pat.finditer(digit_norm):
                    s_idx, e_idx = m.span()
                    if min_d > 0:
                        d_cnt = sum(ch.isdigit() for ch in digit_norm[s_idx:e_idx])
                        if d_cnt < min_d:
                            continue
                    candidates.append((eff_prio, s_idx, e_idx, prefix, tag_p, cf_only, unq))

            if not candidates:
                return chunk

            # Accept highest-priority non-overlapping spans (priority asc, start asc, length desc)
            candidates.sort(key=lambda item: (item[0], item[1], -(item[2] - item[1])))
            accepted: list[tuple[int, int, str, str, bool, bool]] = []
            for _prio, s_idx, e_idx, prefix, tag_p, cf_only, unq in candidates:
                if any(not (e_idx <= a_s or s_idx >= a_e) for a_s, a_e, *_ in accepted):
                    continue
                accepted.append((s_idx, e_idx, prefix, tag_p, cf_only, unq))

            accepted.sort(key=lambda item: item[0])
            rebuilt: list[str] = []
            cursor = 0
            for s_idx, e_idx, prefix, tag_p, cf_only, unq in accepted:
                rebuilt.append(chunk[cursor:s_idx])
                orig_slice = chunk[s_idx:e_idx]
                basis = urllib.parse.unquote(orig_slice) if unq else orig_slice
                key_mat = basis.casefold() if cf_only else _normalize_compact_id(basis)
                minted = f"{prefix}_{_hmac_token(self._salt, f'{tag_p}:{key_mat}')}"
                rebuilt.append(_mint_tok(minted, orig_slice))
                cursor = e_idx
            rebuilt.append(chunk[cursor:])
            return "".join(rebuilt)

        working = _transform_non_sentinels(working, _sweep_all_pii_single_pass)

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

    def _scrub_ci_asset_refs(self, value: Any) -> Any:
        if not isinstance(value, list):
            return value
        cleaned: list[str] = []
        for item in value:
            s_val = str(item).strip()
            if not s_val:
                continue
            if self._contains_harvested_or_pii(s_val):
                tok = f"CI_{_hmac_token(self._salt, f'ci:{s_val.casefold()}')}"
                cleaned.append(self._record_token(tok, s_val))
            else:
                cleaned.append(s_val)
        return cleaned

    def _scrub_rate_schedule(self, value: Any) -> Any:
        if not isinstance(value, list):
            return []
        safe_entries: list[dict[str, Any]] = []
        for entry in value:
            if not isinstance(entry, Mapping):
                continue
            clean_entry: dict[str, Any] = {}
            for ek, ev in entry.items():
                if ek in {
                    "rate",
                    "hourly_rate",
                    "multiplier",
                    "salaried_hourly_rate",
                    "salaried_rate",
                }:
                    if isinstance(ev, (int, float)) and not isinstance(ev, bool):
                        clean_entry[ek] = ev if math.isfinite(ev) else None
                    elif isinstance(ev, str) and re.fullmatch(r"-?\d+(?:\.\d+)?", ev.strip()):
                        clean_entry[ek] = ev.strip()
                    else:
                        clean_entry[ek] = self._scrub_custom_field_value(
                            "agreements.jsonl", f"rate_schedule_{ek}", ev
                        )
                elif ek in {"effective_from", "effective_to"}:
                    if ev is None:
                        clean_entry[ek] = None
                    elif isinstance(ev, str) and re.fullmatch(
                        r"\d{4}-\d{2}-\d{2}"
                        r"(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?",
                        ev.strip(),
                    ):
                        clean_entry[ek] = ev.strip()
                    else:
                        clean_entry[ek] = self._scrub_custom_field_value(
                            "agreements.jsonl", f"rate_schedule_{ek}", ev
                        )
                elif ek == "rate_tier":
                    clean_entry[ek] = (
                        self.scrub_free_text(ev)
                        if isinstance(ev, str)
                        else self._scrub_json_value(None, ev)
                    )
                elif ek == "rate_card_matrix":
                    if isinstance(ev, Mapping):
                        clean_matrix: dict[str, Any] = {}
                        for mk, mv in ev.items():
                            clean_mk = self.scrub_free_text(str(mk))
                            if isinstance(mv, (int, float)) and not isinstance(mv, bool):
                                clean_matrix[clean_mk] = mv if math.isfinite(mv) else None
                            elif isinstance(mv, str) and re.fullmatch(
                                r"-?\d+(?:\.\d+)?", mv.strip()
                            ):
                                clean_matrix[clean_mk] = mv.strip()
                            else:
                                clean_matrix[clean_mk] = self._scrub_json_value(None, mv)
                        clean_entry[ek] = clean_matrix
                    else:
                        clean_entry[ek] = self._scrub_json_value(None, ev)
                else:
                    clean_entry[ek] = self._scrub_custom_field_value(
                        "agreements.jsonl", f"rate_schedule_{ek}", ev
                    )
            safe_entries.append(clean_entry)
        return safe_entries

    def _scrub_realization_routing(self, value: Any) -> Any:
        if not isinstance(value, Mapping):
            return {}
        out_r: dict[str, str] = {}
        for rk, rv in value.items():
            rk_s = str(rk).strip()
            rv_s = str(rv).strip()
            if self._contains_harvested_or_pii(rk_s):
                rk_s = self._mint_custom_token("realization_routing_key", rk_s)
            if self._contains_harvested_or_pii(rv_s):
                rv_s = self._mint_custom_token("realization_routing_val", rv_s)
            out_r[rk_s] = rv_s
        return out_r

    def scrub_record(
        self,
        filename: str,
        record: Mapping[str, Any],
        *,
        pdf_rewrite_map: Mapping[str, str],
    ) -> dict[str, Any]:
        if filename == "studio_mappings.jsonl":
            rec_out = self._scrub_studio_mapping_record(record)
            tid_val = rec_out.get("tenant_id")
            if isinstance(tid_val, str) and tid_val in self._slug_rewrite_map:
                rec_out["tenant_id"] = self._slug_rewrite_map[tid_val]
            return rec_out
        out: dict[str, Any] = {}
        rec_id = str(record.get("id", ""))
        p_toks = self._partner_tokens.get(rec_id) if filename == "partners.jsonl" else None
        e_toks = self._employee_tokens.get(rec_id) if filename == "employees.jsonl" else None
        allowed_keys = _CANONICAL_FILE_KEYS.get(filename, frozenset())
        ref_keys = _STRUCTURAL_REF_KEYS_BY_FILE.get(filename, frozenset())

        for k, v in record.items():
            if p_toks is not None and k in p_toks:
                out[k] = p_toks[k]
            elif (
                filename == "partners.jsonl"
                and k in {"street", "street2", "city", "zip"}
                and isinstance(v, str)
            ):
                out[k] = self._mint_custom_token(k, v) if v.strip() else ""
            elif e_toks is not None and k in e_toks:
                out[k] = e_toks[k]
            elif k in {"tenant_id", "tenant_slug", "engineer_id", "engineer_slug"} and isinstance(
                v, str
            ):
                out[k] = self._slug_rewrite_map.get(v.strip(), v)
            elif k in {"tenants", "allowed_tenant_ids"} and isinstance(v, list):
                out[k] = [
                    self._slug_rewrite_map.get(str(it).strip(), it) if isinstance(it, str) else it
                    for it in v
                ]
            elif k == "ci_asset_refs":
                out[k] = self._scrub_ci_asset_refs(v)
            elif filename == "agreements.jsonl" and k == "rate_schedule":
                out[k] = self._scrub_rate_schedule(v)
            elif filename == "agreements.jsonl" and k == "realization_routing":
                out[k] = self._scrub_realization_routing(v)
            elif (
                filename == "work_events.jsonl" and k == "custom_fields" and isinstance(v, Mapping)
            ):
                out[k] = {
                    str(ck): self._scrub_custom_field_value(filename, str(ck), cv)
                    for ck, cv in v.items()
                }
            elif k in {"contract_attachments", "contract_files"} and isinstance(v, list):
                out[k] = [pdf_rewrite_map.get(str(item), str(item)) for item in v]
            elif k in ref_keys and isinstance(v, str) and v.strip() in self._structural_ref_map:
                out[k] = self._structural_ref_map[v.strip()]
            elif k not in allowed_keys:
                out[k] = self._scrub_custom_field_value(filename, k, v)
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


def _normalize_partner_ref(raw: Any, tenant_id: str | None = None) -> str | None:
    """Mirror graphlode/adapters/models.py normalize_partner_ref deterministically in stdlib."""
    if raw is None or raw is False:
        return None
    if isinstance(raw, (list, tuple)):
        if not raw:
            return None
        raw = raw[0]
    cleaned = str(raw).strip()
    if not cleaned:
        return None
    if tenant_id:
        prefix = f"{tenant_id}:"
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :].strip()
    cleaned = _PARTNER_PREFIX_RE.sub("", cleaned).strip()
    return cleaned or None


def _paths_alias(path_a: Path, path_b: Path) -> bool:
    if path_a.resolve(strict=False) == path_b.resolve(strict=False):
        return True
    try:
        if path_a.exists() and path_b.exists():
            return os.path.samefile(path_a, path_b)
    except OSError:
        return False
    return False


def _load_strict_jsonl_file(path: Path, *, label: str) -> list[dict[str, Any]]:
    if path.is_symlink():
        raise ValueError(f"{label} ({path}) must not be a symbolic link")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError(f"{label} ({path}) cannot be opened: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{label} ({path}) must be a regular file")
    except BaseException:
        os.close(fd)
        raise

    rows: list[dict[str, Any]] = []
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        for line_no, raw_line in enumerate(handle, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Malformed JSON at {label}:{line_no}: {exc}") from exc
            if not isinstance(parsed, dict):
                raise ValueError(f"Expected JSON object at {label}:{line_no}")
            rows.append(parsed)
    return rows


def _extract_row_partner_norms(
    row: Mapping[str, Any],
    known_tenant_ids: Sequence[str] | set[str] = (),
) -> set[str]:
    row_tid = str(row.get("tenant_id") or row.get("tenant_slug") or "").strip() or None
    tids_to_strip: set[str] = set(known_tenant_ids)
    if row_tid is not None:
        tids_to_strip.add(row_tid)
    refs: set[str] = set()
    for field in ("id", "commercial_partner_id", "parent_id", "external_tenant_ref"):
        val = row.get(field)
        n_plain = _normalize_partner_ref(val, None)
        if n_plain is not None:
            refs.add(n_plain)
        for tid in tids_to_strip:
            n_scoped = _normalize_partner_ref(val, tid)
            if n_scoped is not None:
                refs.add(n_scoped)
    return refs


def _assert_no_customer_partner_collision(
    customer_partners: Sequence[Mapping[str, Any]],
    non_customer_partners: Sequence[Mapping[str, Any]],
) -> None:
    if not non_customer_partners or not customer_partners:
        return
    customer_tids: set[str] = set()
    for crow in customer_partners:
        for tkey in ("tenant_id", "tenant_slug"):
            tval = str(crow.get(tkey) or "").strip()
            if tval:
                customer_tids.add(tval)

    customer_refs: set[str] = set()
    parent_edges: dict[str, set[str]] = {}

    def _add_edges(rows: Sequence[Mapping[str, Any]]) -> None:
        for row in rows:
            row_tid = str(row.get("tenant_id") or row.get("tenant_slug") or "").strip() or None
            tids_scope = set(customer_tids)
            if row_tid is not None:
                tids_scope.add(row_tid)
            id_norms: set[str] = set()
            n_id = _normalize_partner_ref(row.get("id"), None)
            if n_id is not None:
                id_norms.add(n_id)
            for tid in tids_scope:
                n_sc = _normalize_partner_ref(row.get("id"), tid)
                if n_sc is not None:
                    id_norms.add(n_sc)
            targets: set[str] = set()
            for field in ("parent_id", "commercial_partner_id"):
                n_t = _normalize_partner_ref(row.get(field), None)
                if n_t is not None:
                    targets.add(n_t)
                for tid in tids_scope:
                    n_ts = _normalize_partner_ref(row.get(field), tid)
                    if n_ts is not None:
                        targets.add(n_ts)
            for src in id_norms:
                parent_edges.setdefault(src, set()).update(targets)

    for crow in customer_partners:
        customer_refs.update(_extract_row_partner_norms(crow, customer_tids))
    _add_edges(customer_partners)
    _add_edges(non_customer_partners)

    for idx, nrow in enumerate(non_customer_partners, start=1):
        seeds = _extract_row_partner_norms(nrow, customer_tids)
        visited: set[str] = set()
        stack = list(seeds)
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            if cur in customer_refs:
                raise ValueError(
                    f"Non-customer scrub entity row #{idx} collides with customer partner "
                    f"reference {cur!r}"
                )
            for nxt in parent_edges.get(cur, ()):
                if nxt not in visited:
                    stack.append(nxt)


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
            if rel not in _ALLOWED_ROOT_FILES and rel not in _SCRUB_ONLY_ROOT_FILES:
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


def _decode_validated_hex_salt(raw_hex: str, source_label: str) -> bytes:
    if len(raw_hex) < 32 or len(raw_hex) % 2 != 0 or not re.fullmatch(r"[0-9A-Fa-f]+", raw_hex):
        raise ValueError(
            f"{source_label} must be an even-length hexadecimal secret of "
            ">= 32 hex chars (>= 128 bits)"
        )
    decoded = bytes.fromhex(raw_hex)
    if len(decoded) < 16:
        raise ValueError(f"{source_label} decoded to fewer than 16 bytes")
    return decoded


def _resolve_salt(salt_file: Path | None, *, require_salt: bool = False) -> bytes:
    has_env_salt = "GRAPHLODE_SCRUB_SALT" in os.environ
    has_env_pepper = "GRAPHLODE_SCRUB_PEPPER" in os.environ
    env_salt = os.environ.get("GRAPHLODE_SCRUB_SALT", "").strip()
    env_pepper = os.environ.get("GRAPHLODE_SCRUB_PEPPER", "").strip()

    if has_env_salt and has_env_pepper and env_salt.casefold() != env_pepper.casefold():
        raise ValueError(
            "Conflicting GRAPHLODE_SCRUB_SALT and GRAPHLODE_SCRUB_PEPPER environment variables"
        )

    if salt_file is not None:
        raw_hex = salt_file.read_text(encoding="utf-8").strip()
        return _decode_validated_hex_salt(raw_hex, f"--salt-file ({salt_file})")

    if has_env_salt:
        return _decode_validated_hex_salt(env_salt, "GRAPHLODE_SCRUB_SALT")

    if has_env_pepper:
        return _decode_validated_hex_salt(env_pepper, "GRAPHLODE_SCRUB_PEPPER")

    if require_salt:
        raise ValueError(
            "--require-salt requires --salt-file, GRAPHLODE_SCRUB_SALT, or GRAPHLODE_SCRUB_PEPPER"
        )

    print(
        "NOTE: No explicit salt supplied; generated ephemeral 256-bit random salt.",
        file=sys.stderr,
    )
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
        "--require-salt",
        action="store_true",
        help="Fail closed (exit code 2) when no explicit salt file or env var is provided",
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
    parser.add_argument(
        "--non-customer-partners-jsonl",
        type=Path,
        default=None,
        help=(
            "Optional scrub-only JSONL of non-customer MSP/vendor res.partner records "
            "(indexed for PII scrubbing and omitted from the emitted .zip)"
        ),
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    input_dir: Path = args.input_dir
    output_zip: Path = args.output_zip
    if not input_dir.is_dir() or input_dir.is_symlink():
        print(f"ERROR: --input-dir {input_dir} is missing or a symlink", file=sys.stderr)
        return 2

    if args.escrow_map_out is not None and _paths_alias(args.escrow_map_out, output_zip):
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
        salt = _resolve_salt(args.salt_file, require_salt=bool(args.require_salt))
        scrubber = _JumpBoxScrubber(salt)

        jsonl_rows_by_file: dict[str, list[dict[str, Any]]] = {}
        non_customer_partners: list[dict[str, Any]] = []
        raw_contracts: dict[str, str] = {}
        pdf_rewrite_map: dict[str, str] = {}
        partners_path = input_dir / "partners.jsonl"
        in_dir_scrub_entities_path: Path | None = None

        for fpath in files:
            rel = fpath.relative_to(input_dir).as_posix()
            if rel in _SCRUB_ONLY_ROOT_FILES:
                if _paths_alias(fpath, output_zip):
                    raise ValueError(f"{rel} must not alias --output-zip")
                if args.escrow_map_out is not None and _paths_alias(fpath, args.escrow_map_out):
                    raise ValueError(f"{rel} must not alias --escrow-map-out")
                if partners_path.exists() and _paths_alias(fpath, partners_path):
                    raise ValueError(f"{rel} must not alias partners.jsonl")
                in_dir_scrub_entities_path = fpath
                non_customer_partners.extend(_load_strict_jsonl_file(fpath, label=rel))
            elif rel.endswith(".jsonl"):
                jsonl_rows_by_file[rel] = _load_jsonl_file(fpath)
            elif rel.startswith("contracts/") and rel.lower().endswith(".pdf"):
                doc_tok = f"DOC_{_hmac_token(salt, f'doc:{rel}')}"
                txt_rel = f"contracts/{doc_tok}.txt"
                scrubber._record_token(doc_tok, rel)
                pdf_rewrite_map[rel] = txt_rel
                raw_contracts[txt_rel] = _convert_pdf_to_normalized_text(fpath.read_bytes(), rel)
            elif rel.startswith("contracts/") and rel.lower().endswith((".txt", ".md")):
                ext = ".md" if rel.lower().endswith(".md") else ".txt"
                doc_tok = f"DOC_{_hmac_token(salt, f'doc:{rel}')}"
                anon_rel = f"contracts/{doc_tok}{ext}"
                scrubber._record_token(doc_tok, rel)
                pdf_rewrite_map[rel] = anon_rel
                raw_contracts[anon_rel] = normalize_bilingual_text(
                    fpath.read_text(encoding="utf-8")
                )

        if args.non_customer_partners_jsonl is not None:
            cli_nc_path: Path = args.non_customer_partners_jsonl
            if _paths_alias(cli_nc_path, output_zip):
                raise ValueError("--non-customer-partners-jsonl must not alias --output-zip")
            if args.escrow_map_out is not None and _paths_alias(cli_nc_path, args.escrow_map_out):
                raise ValueError("--non-customer-partners-jsonl must not alias --escrow-map-out")
            if partners_path.exists() and _paths_alias(cli_nc_path, partners_path):
                raise ValueError("--non-customer-partners-jsonl must not alias partners.jsonl")
            if in_dir_scrub_entities_path is not None and _paths_alias(
                cli_nc_path, in_dir_scrub_entities_path
            ):
                raise ValueError(
                    "--non-customer-partners-jsonl must not alias input_dir/scrub_entities.jsonl"
                )
            non_customer_partners.extend(
                _load_strict_jsonl_file(cli_nc_path, label="--non-customer-partners-jsonl")
            )

        customer_partners = jsonl_rows_by_file.get("partners.jsonl", ())
        _assert_no_customer_partner_collision(customer_partners, non_customer_partners)

        scrubber.index_entities(
            customer_partners,
            jsonl_rows_by_file.get("employees.jsonl", ()),
            non_customer_partners=non_customer_partners,
        )
        scrubber.harvest_bundle_context(
            jsonl_rows_by_file=jsonl_rows_by_file,
            contract_texts=raw_contracts,
        )

        converted_contracts = {
            c_rel: scrubber.scrub_free_text(c_txt) + "\n" for c_rel, c_txt in raw_contracts.items()
        }

        zip_entries: dict[str, bytes] = {}
        for fpath in files:
            rel = fpath.relative_to(input_dir).as_posix()
            if rel.startswith("contracts/") or rel in _SCRUB_ONLY_ROOT_FILES:
                continue
            if rel == "manifest.json":
                manifest_obj = json.loads(fpath.read_text(encoding="utf-8"))
                if not isinstance(manifest_obj, dict):
                    raise ValueError("manifest.json must contain a JSON object")
                scrubbed_manifest = scrubber.scrub_record(
                    rel,
                    manifest_obj,
                    pdf_rewrite_map=pdf_rewrite_map,
                )
                scrubbed_manifest["scrubbed"] = True
                scrubbed_manifest["scrubber_version"] = SCRUBBER_VERSION
                zip_entries[rel] = (
                    json.dumps(scrubbed_manifest, indent=2, sort_keys=True) + "\n"
                ).encode("utf-8")
            elif rel.endswith(".jsonl"):
                rows = jsonl_rows_by_file.get(rel, [])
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

        def _atomic_write_regular_file(target: Path, data: bytes, *, mode: int) -> None:
            if target.is_symlink():
                raise ValueError(f"Refusing to overwrite symlink output path: {target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = target.parent / f".{target.name}.{secrets.token_hex(8)}.tmp"
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(tmp_path, flags, mode)
            try:
                os.fchmod(fd, mode)
                view = memoryview(data)
                written = 0
                while written < len(view):
                    n = os.write(fd, view[written:])
                    if n <= 0:
                        raise OSError(f"Short write to {tmp_path}")
                    written += n
                os.fsync(fd)
            except BaseException:
                os.close(fd)
                with contextlib.suppress(OSError):
                    tmp_path.unlink(missing_ok=True)
                raise
            os.close(fd)
            os.replace(tmp_path, target)

        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for entry_name in sorted(zip_entries.keys()):
                zf.writestr(entry_name, zip_entries[entry_name])
        _atomic_write_regular_file(output_zip, zip_buf.getvalue(), mode=0o644)

        if args.escrow_map_out is not None:
            escrow_file: Path = args.escrow_map_out
            escrow_bytes = (
                json.dumps(scrubber.escrow_reverse_map, indent=2, sort_keys=True) + "\n"
            ).encode("utf-8")
            _atomic_write_regular_file(escrow_file, escrow_bytes, mode=0o600)
    except Exception as exc:
        print(f"ERROR: Scrubber failed: {exc}", file=sys.stderr)
        return 2

    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
