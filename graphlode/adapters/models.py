"""Strict PSA-agnostic Pydantic v2 ingestion, cursor, parser, and FastAPI RPC contracts."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from graphlode.sandbox.outbox import validate_tenant_slug

StaffRole = Literal["ENGINEER", "COMMERCIAL_APPROVER"]
ALLOWED_CONTROL_EMPLOYEE_FIELDS: frozenset[str] = frozenset(
    {"loaded_hourly_cost", "hourly_cost", "skill_tags"}
)
_PARTNER_PREFIX_RE = re.compile(r"^(?:res\.partner|partner):", flags=re.IGNORECASE)


def normalize_partner_ref(raw: Any, tenant_id: str | None = None) -> str | None:
    """Mirror SQL graphlode.normalize_partner_ref(TEXT, TEXT) deterministically in Python."""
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


def resolve_positive_hourly_cost(
    rec: dict[str, Any],
    default_cost: Decimal,
) -> Decimal:
    """Resolve positive finite hourly cost from loaded_hourly_cost then hourly_cost."""
    for field_name in ("loaded_hourly_cost", "hourly_cost"):
        raw = rec.get(field_name)
        if raw in (None, False, ""):
            continue
        try:
            val = Decimal(str(raw))
        except Exception as exc:
            raise ValueError(f"Invalid decimal for {field_name}: {raw!r}") from exc
        if not val.is_finite():
            raise ValueError(f"Non-finite decimal for {field_name}: {raw!r}")
        q_val = val.quantize(Decimal("0.01"))
        if q_val > Decimal("0.00"):
            return q_val
    return default_cost.quantize(Decimal("0.01"))


WorkCalendarCode = Literal["ANZ_MON_FRI", "UAE_MON_FRI_FRI_PRAYER", "KSA_SUN_THU"]
AgreementArchetype = Literal["AYCE", "PREPAID_BLOCK", "RETAINER", "TM"]
PrepaidResetCadence = Literal["MONTHLY", "AGREEMENT_TERM"]
ClauseRole = Literal[
    "COVERED_SCOPE",
    "BILLABLE_VARIATION",
    "PREPAID_POOL",
    "GOODWILL_WAIVER",
    "ANY",
]
WorkEventSourceModel = Literal["helpdesk.ticket", "project.task"]
PriorityLevel = Literal["P1", "P2", "P3", "P4"]
EscalationTier = Literal["L1", "L2", "L3"]

_CORE_WORK_EVENT_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "tenant_id",
        "external_system",
        "external_source_model",
        "source_model",
        "external_event_ref",
        "external_agreement_ref",
        "agreement_ref",
        "sale_order_id",
        "partner_id",
        "name",
        "priority",
        "priority_level",
        "escalation_tier",
        "create_date",
        "service_timestamp",
        "authoritative_sla_due_at",
        "sla_deadline",
        "date_deadline",
        "ci_asset_refs",
        "shift_start_ts",
        "shift_end_ts",
        "custom_fields",
        "write_date",
    }
)

_KNOWN_SOP_CUSTOM_KEYS: frozenset[str] = frozenset(
    {
        "work_scope",
        "vendor_fault_unconfirmed",
        "evidence_hold",
        "change_approval_ref",
        "change_approved",
        "maintenance_window_ts",
        "maintenance_window_start_ts",
        "maintenance_window_end_ts",
        "urgency_tier",
        "root_cause",
        "scope_flag",
        "approval_status",
        "ticket_category",
    }
)


def extract_work_event_custom_fields(
    rec: dict[str, Any],
    mapping: StudioMappingSpec | None = None,
) -> dict[str, Any]:
    """Extract custom_fields dict from a raw/mapped work_event record for GL010 SOP predicates."""
    out: dict[str, Any] = {}
    raw_cf = rec.get("custom_fields")
    if isinstance(raw_cf, dict):
        for k, v in raw_cf.items():
            key_str = str(k).strip()
            if key_str and v is not None:
                out[key_str] = v

    mapped_targets: set[str] = set()
    if mapping is not None:
        mapped_targets.update(mapping.field_aliases.keys())
        mapped_targets.update(mapping.value_maps.keys())
        mapped_targets.update(mapping.defaults.keys())

    for k, v in rec.items():
        key_str = str(k).strip()
        if not key_str or key_str in _CORE_WORK_EVENT_KEYS or v is None:
            continue
        if (
            key_str.startswith("x_")
            or key_str in _KNOWN_SOP_CUSTOM_KEYS
            or key_str in mapped_targets
        ):
            out.setdefault(key_str, v)
    return out


ClauseCategory = Literal[
    "scope_exclusion",
    "included_coverage",
    "rate_card",
    "sla_terms",
    "general",
]
ClauseLanguage = Literal["en", "ar", "bilingual"]
ChatterEntityKind = Literal["chatter_message", "waiver", "chatter_promise"]
IngestionDiagnosticCode = Literal[
    "unreadable_scanned_pdf",
    "partial_scanned_pdf_pages",
    "encrypted_or_corrupt_pdf",
    "attachment_too_large",
    "unlinked_work_event",
    "unknown_engineer_ref",
    "agreement_sign_off_demoted",
]


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Datetime value must be timezone-aware")
    return dt.astimezone(UTC)


def _normalize_optional_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return _normalize_utc(dt)


class _StrictAdapterModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CanonicalEngineer(_StrictAdapterModel):
    """Practice-wide engineer roster record synced via graphlode_control."""

    engineer_id: str
    external_system: str = "odoo_ext"
    external_engineer_ref: str
    partner_ref: str | None = None
    held_clearances: list[str] = Field(default_factory=list)
    skill_tags: list[str] = Field(default_factory=list)
    shift_minutes_free: int = Field(default=480, ge=0)
    loaded_hourly_cost: Decimal = Field(gt=Decimal("0.00"))
    allowed_tenant_ids: list[str] | None = None
    write_date: datetime | None = None

    @field_validator("write_date")
    @classmethod
    def _validate_write_date(cls, value: datetime | None) -> datetime | None:
        return _normalize_optional_utc(value)


class CanonicalTenant(_StrictAdapterModel):
    """Root commercial customer account mapped to graphlode.tenants."""

    tenant_id: str
    external_system: str = "odoo_ext"
    external_tenant_ref: str
    commercial_partner_id: str
    currency_code: str
    work_calendar_code: WorkCalendarCode
    timezone_iana: str
    holiday_dates: list[date] = Field(default_factory=list)
    regulatory_profile: list[str] = Field(default_factory=list)
    required_clearances: list[str] = Field(default_factory=list)


class CanonicalAgreement(_StrictAdapterModel):
    """Contract or subscription record mapped to graphlode.agreements."""

    tenant_id: str
    external_system: str = "odoo_ext"
    external_agreement_ref: str
    archetype: AgreementArchetype
    valid_from: datetime
    valid_to: datetime | None = None
    monthly_mrr: Decimal = Field(ge=Decimal("0.00"))
    target_ehr_floor: Decimal = Field(gt=Decimal("0.00"))
    prepaid_hours_cap: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))
    rate_card_matrix: dict[str, Decimal]
    rate_schedule: list[dict[str, Any]] = Field(default_factory=list)
    realization_routing: dict[str, str] = Field(default_factory=dict)
    prepaid_reset_cadence: PrepaidResetCadence = "MONTHLY"
    b1_value_covered_delivery: bool = False
    b1_covered_salaried_rate: Decimal | None = Field(default=None, gt=Decimal("0.00"))
    supersedes_agreement_id: UUID | None = None
    contract_attachments: list[str] = Field(default_factory=list)
    write_date: datetime | None = None

    @field_validator("valid_from")
    @classmethod
    def _validate_valid_from(cls, value: datetime) -> datetime:
        return _normalize_utc(value)

    @field_validator("valid_to", "write_date")
    @classmethod
    def _validate_opt_dt(cls, value: datetime | None) -> datetime | None:
        return _normalize_optional_utc(value)

    @model_validator(mode="after")
    def _check_window(self) -> CanonicalAgreement:
        if self.valid_to is not None and self.valid_to <= self.valid_from:
            raise ValueError("valid_to must be strictly greater than valid_from")
        return self


class CanonicalWorkEvent(_StrictAdapterModel):
    """Support ticket or project task mapped to graphlode.work_events."""

    tenant_id: str
    external_system: str = "odoo_ext"
    external_source_model: WorkEventSourceModel
    external_event_ref: str
    external_agreement_ref: str | None = None
    priority_level: PriorityLevel
    service_timestamp: datetime
    authoritative_sla_due_at: datetime | None = None
    escalation_tier: EscalationTier = "L1"
    ci_asset_refs: list[str] = Field(default_factory=list)
    custom_fields: dict[str, Any] = Field(default_factory=dict)
    shift_start_ts: datetime | None = None
    shift_end_ts: datetime | None = None
    write_date: datetime | None = None

    @field_validator("service_timestamp")
    @classmethod
    def _validate_service_ts(cls, value: datetime) -> datetime:
        return _normalize_utc(value)

    @field_validator("authoritative_sla_due_at", "shift_start_ts", "shift_end_ts", "write_date")
    @classmethod
    def _validate_opt_dt(cls, value: datetime | None) -> datetime | None:
        return _normalize_optional_utc(value)

    @model_validator(mode="after")
    def _check_shift_order(self) -> CanonicalWorkEvent:
        if (
            self.shift_start_ts is not None
            and self.shift_end_ts is not None
            and self.shift_end_ts <= self.shift_start_ts
        ):
            raise ValueError("shift_end_ts must be strictly greater than shift_start_ts")
        return self


class CanonicalTimesheetEntry(_StrictAdapterModel):
    """Positive-hour timesheet line mapped to domain_entities (entity_type='timesheet_entry')."""

    tenant_id: str
    external_system: str = "odoo_ext"
    external_timesheet_ref: str
    external_source_model: WorkEventSourceModel
    external_event_ref: str
    engineer_id: str
    hours: Decimal = Field(gt=Decimal("0.00"))
    service_timestamp: datetime
    write_date: datetime | None = None

    @field_validator("service_timestamp")
    @classmethod
    def _validate_service_ts(cls, value: datetime) -> datetime:
        return _normalize_utc(value)

    @field_validator("write_date")
    @classmethod
    def _validate_opt_dt(cls, value: datetime | None) -> datetime | None:
        return _normalize_optional_utc(value)


class CanonicalContractClause(_StrictAdapterModel):
    """Extracted bilingual MSA/SOW clause mapped to domain_entities & :ContractClause."""

    tenant_id: str
    external_system: str = "odoo_ext"
    external_clause_ref: str
    external_agreement_ref: str
    clause_code: str
    clause_category: ClauseCategory
    language: ClauseLanguage
    valid_from: datetime
    valid_to: datetime | None = None
    sanitized_text: str
    rate_overrides: dict[str, Decimal] = Field(default_factory=dict)
    clause_role: ClauseRole | None = None
    clause_origin: Literal["upstream", "workbench_rider"] = "upstream"
    rider_slug: str | None = None
    overridden_upstream_sha256: str | None = None

    @field_validator("valid_from")
    @classmethod
    def _validate_valid_from(cls, value: datetime) -> datetime:
        return _normalize_utc(value)

    @field_validator("valid_to")
    @classmethod
    def _validate_valid_to(cls, value: datetime | None) -> datetime | None:
        return _normalize_optional_utc(value)

    @model_validator(mode="after")
    def _check_window(self) -> CanonicalContractClause:
        if self.valid_to is not None and self.valid_to <= self.valid_from:
            raise ValueError("valid_to must be strictly greater than valid_from")
        return self


class CanonicalChatterNote(_StrictAdapterModel):
    """Sanitized mail.message classified as chatter_message, waiver, or chatter_promise."""

    tenant_id: str
    external_system: str = "odoo_ext"
    external_message_ref: str
    external_source_model: str
    external_event_ref: str | None = None
    external_agreement_ref: str | None = None
    waived_clause_ref: str | None = None
    author_is_internal_staff: bool = False
    author_employee_ref: str | None = None
    entity_kind: ChatterEntityKind = "chatter_message"
    valid_from: datetime
    valid_to: datetime | None = None
    sanitized_text: str
    content_sha256: str
    write_date: datetime | None = None

    @field_validator("valid_from")
    @classmethod
    def _validate_valid_from(cls, value: datetime) -> datetime:
        return _normalize_utc(value)

    @field_validator("valid_to", "write_date")
    @classmethod
    def _validate_opt_dt(cls, value: datetime | None) -> datetime | None:
        return _normalize_optional_utc(value)

    @model_validator(mode="after")
    def _check_window(self) -> CanonicalChatterNote:
        if self.valid_to is not None and self.valid_to <= self.valid_from:
            raise ValueError("valid_to must be strictly greater than valid_from")
        return self


class StudioMappingSpec(_StrictAdapterModel):
    """Declarative x_studio_* field alias, picklist value map, and default specification."""

    source_model: str = Field(min_length=1)
    field_aliases: dict[str, str] = Field(default_factory=dict)
    value_maps: dict[str, dict[str, Any]] = Field(default_factory=dict)
    defaults: dict[str, Any] = Field(default_factory=dict)


class ControlEmployeeMappingSpec(_StrictAdapterModel):
    """Control-plane-only non-security hr.employee field mapping (cost & skill_tags only)."""

    field_aliases: dict[str, str] = Field(default_factory=dict)
    value_maps: dict[str, dict[str, Any]] = Field(default_factory=dict)
    defaults: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _enforce_non_security_allowlist(self) -> ControlEmployeeMappingSpec:
        for bucket_name, mapping in (
            ("field_aliases", self.field_aliases),
            ("value_maps", self.value_maps),
            ("defaults", self.defaults),
        ):
            for key in mapping:
                if key not in ALLOWED_CONTROL_EMPLOYEE_FIELDS:
                    raise ValueError(
                        f"ControlEmployeeMappingSpec.{bucket_name} forbids security/unsupported "
                        f"target field {key!r}; allowed: {sorted(ALLOWED_CONTROL_EMPLOYEE_FIELDS)}"
                    )
        return self

    def to_studio_mapping_spec(self) -> StudioMappingSpec:
        return StudioMappingSpec(
            source_model="hr.employee",
            field_aliases=dict(self.field_aliases),
            value_maps={k: dict(v) for k, v in self.value_maps.items()},
            defaults=dict(self.defaults),
        )


class SyncCursorRecord(_StrictAdapterModel):
    """Per-tenant incremental sync cursor row stored in graphlode_ops.sync_cursors."""

    tenant_id: str
    external_system: str
    source_model: str
    last_write_date: datetime
    last_external_id: str
    synced_count: int = Field(default=0, ge=0)
    updated_at: datetime | None = None

    @field_validator("last_write_date")
    @classmethod
    def _validate_last_wd(cls, value: datetime) -> datetime:
        return _normalize_utc(value)

    @field_validator("updated_at")
    @classmethod
    def _validate_updated_at(cls, value: datetime | None) -> datetime | None:
        return _normalize_optional_utc(value)


class IngestionDiagnostic(_StrictAdapterModel):
    """Non-fatal structured diagnostic emitted during PDF parsing or record linkage."""

    code: IngestionDiagnosticCode
    message: str
    tenant_id: str | None = None
    attachment_ref: str | None = None
    external_record_ref: str | None = None


class CanonicalIngestionBundle(_StrictAdapterModel):
    """Lock-free Stage-1 normalized ingestion payload ready for Stage-2 persistence."""

    external_system: Literal["odoo_ext", "archive_bundle"] = "odoo_ext"
    engineers: list[CanonicalEngineer] = Field(default_factory=list)
    tenants: list[CanonicalTenant] = Field(default_factory=list)
    agreements: list[CanonicalAgreement] = Field(default_factory=list)
    work_events: list[CanonicalWorkEvent] = Field(default_factory=list)
    timesheets: list[CanonicalTimesheetEntry] = Field(default_factory=list)
    clauses: list[CanonicalContractClause] = Field(default_factory=list)
    chatter_notes: list[CanonicalChatterNote] = Field(default_factory=list)
    studio_mappings: dict[tuple[str, str], StudioMappingSpec] = Field(default_factory=dict)
    cursors: list[SyncCursorRecord] = Field(default_factory=list)
    diagnostics: list[IngestionDiagnostic] = Field(default_factory=list)


class ArchiveIngestRequest(_StrictAdapterModel):
    """POST /rpc/v1/ingest/archive request body (tenant_id validated via GL007)."""

    archive_relpath: str = Field(min_length=1)
    tenant_id: str | None = None
    sync_engineers: bool = True
    refresh_hourly_costs: bool = False
    unlink_after_ingest: bool = False
    employee_mapping: ControlEmployeeMappingSpec | None = None


class ArchiveIngestResponse(_StrictAdapterModel):
    """POST /rpc/v1/ingest/archive summary response."""

    archive_relpath: str
    engineers_synced: int = 0
    tenants_synced: int
    agreements_upserted: int
    work_events_upserted: int
    timesheets_upserted: int
    clauses_extracted: int
    clauses_superseded: int = 0
    agreements_demoted: int = 0
    waivers_extracted: int
    chatter_messages_upserted: int
    diagnostics: list[IngestionDiagnostic] = Field(default_factory=list)


class OdooSyncRequest(_StrictAdapterModel):
    """POST /rpc/v1/ingest/odoo/sync incremental External-Odoo sync request."""

    tenant_id: str
    sync_engineers: bool = True
    refresh_hourly_costs: bool = False
    page_size: int = Field(default=200, ge=1, le=1000)


class OdooSyncResponse(_StrictAdapterModel):
    """POST /rpc/v1/ingest/odoo/sync summary response."""

    tenant_id: str
    engineers_synced: int = 0
    agreements_upserted: int
    work_events_upserted: int
    timesheets_upserted: int
    clauses_extracted: int
    clauses_superseded: int = 0
    agreements_demoted: int = 0
    waivers_extracted: int
    chatter_messages_upserted: int
    cursors: list[SyncCursorRecord] = Field(default_factory=list)
    diagnostics: list[IngestionDiagnostic] = Field(default_factory=list)


class StudioMappingUpsertRequest(_StrictAdapterModel):
    """PUT /rpc/v1/ingest/studio_mapping declarative field-mapping upsert request."""

    tenant_id: str
    mapping: StudioMappingSpec


class StudioMappingUpsertResponse(_StrictAdapterModel):
    """PUT /rpc/v1/ingest/studio_mapping response."""

    tenant_id: str
    source_model: str
    entity_uid: UUID
    superseded_entity_uid: UUID | None = None
    unchanged: bool = False


class SyncCursorsResponse(_StrictAdapterModel):
    """GET /rpc/v1/ingest/cursors watermark response."""

    tenant_id: str
    cursors: list[SyncCursorRecord] = Field(default_factory=list)


class EngineerCostUpdateItem(_StrictAdapterModel):
    """Single control-plane engineer loaded_hourly_cost (and optional skill_tags) update."""

    engineer_id: str = Field(min_length=1, max_length=128)
    loaded_hourly_cost: Decimal = Field(
        gt=Decimal("0.00"),
        le=Decimal("99999999.99"),
        allow_inf_nan=False,
    )
    skill_tags: list[str] | None = None

    @field_validator("engineer_id")
    @classmethod
    def _strip_eng_id(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("engineer_id must be non-empty")
        return clean

    @field_validator("loaded_hourly_cost")
    @classmethod
    def _quantize_cost(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("loaded_hourly_cost must be finite")
        q_val = value.quantize(Decimal("0.01"))
        if q_val <= Decimal("0.00"):
            raise ValueError("loaded_hourly_cost must be > 0.00 after 2-decimal quantization")
        return q_val


class EngineerCostBatchUpdateRequest(_StrictAdapterModel):
    """PUT /rpc/v1/ingest/control/engineers/costs atomic batch request."""

    items: list[EngineerCostUpdateItem] = Field(min_length=1, max_length=200)


class EngineerCostBatchUpdateResponse(_StrictAdapterModel):
    """PUT /rpc/v1/ingest/control/engineers/costs batch response."""

    updated_count: int
    updated_engineer_ids: list[str] = Field(default_factory=list)


class StaffApproverRegistrationSpec(_StrictAdapterModel):
    """Verified non-engineer MSP COMMERCIAL_APPROVER staff registration for GL004."""

    approver_id: str = Field(min_length=1, max_length=128)
    external_system: str = Field(default="archive_bundle", pattern=r"^[a-z][a-z0-9_]{1,31}$")
    partner_ref: str = Field(min_length=1, max_length=128)
    commercial_partner_ref: str = Field(min_length=1, max_length=128)
    allowed_tenant_ids: list[str] | None = None

    @field_validator("approver_id")
    @classmethod
    def _clean_approver_id(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("approver_id must be non-empty")
        return clean

    @field_validator("partner_ref", "commercial_partner_ref")
    @classmethod
    def _clean_partner_ref(cls, value: str) -> str:
        clean = value.strip()
        if normalize_partner_ref(clean) is None:
            raise ValueError("partner_ref and commercial_partner_ref must contain a non-empty ID")
        return clean

    @field_validator("allowed_tenant_ids")
    @classmethod
    def _validate_allowed_tids(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [validate_tenant_slug(t) for t in value]


class StaffApproverBatchRequest(_StrictAdapterModel):
    """PUT /rpc/v1/ingest/control/staff_approvers batch registration request."""

    approvers: list[StaffApproverRegistrationSpec] = Field(min_length=1, max_length=200)


class StaffApproverBatchResponse(_StrictAdapterModel):
    """PUT /rpc/v1/ingest/control/staff_approvers response."""

    registered_count: int
    approver_ids: list[str] = Field(default_factory=list)


class ControlStaffRosterItem(_StrictAdapterModel):
    """Practice-wide capacity_allocations roster entry (ENGINEER or COMMERCIAL_APPROVER)."""

    engineer_id: str
    staff_role: StaffRole
    external_system: str
    external_engineer_ref: str
    partner_ref: str | None = None
    commercial_partner_ref: str | None = None
    loaded_hourly_cost: Decimal
    shift_minutes_free: int
    held_clearances: list[str] = Field(default_factory=list)
    skill_tags: list[str] = Field(default_factory=list)
    allowed_tenant_ids: list[str] | None = None


class ControlStaffRosterResponse(_StrictAdapterModel):
    """GET /rpc/v1/ingest/control/staff response."""

    items: list[ControlStaffRosterItem] = Field(default_factory=list)
