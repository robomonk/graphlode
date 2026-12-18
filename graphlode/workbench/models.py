"""Strict Pydantic v2 request, response, scorecard, onboarding, and triage Workbench contracts."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from graphlode.adapters.models import (
    AgreementArchetype,
    ClauseRole,
    IngestionDiagnostic,
    PrepaidResetCadence,
    PriorityLevel,
    StudioMappingSpec,
)
from graphlode.runtime.models import (
    TriageQueueItem,
    UtcDatetime,
)

SopPredicateStatus = Literal["DRAFT", "SDM_SIGNED_OFF", "REVOKED"]
SopPredicateEffect = Literal[
    "FORBID_BUCKET",
    "REQUIRE_BUCKET",
    "REQUIRE_WAIVER_ENTITY",
    "REQUIRE_REALIZATION_CLASS",
    "CAP_DEBIT_HOURS",
]
SopBucket = Literal[
    "COVERED_AYCE_DELIVERY",
    "PREPAID_BLOCK_BURNDOWN",
    "VARIATION_DRAFT_OR_APPROVED",
    "QBR_GOODWILL_LEDGER",
]

_ALLOWED_SOP_OPS: frozenset[str] = frozenset(
    {
        "and",
        "or",
        "not",
        "field_eq",
        "field_ne",
        "field_in",
        "num_gt",
        "num_gte",
        "num_lt",
        "num_lte",
        "field_missing_or_empty",
        "field_truthy",
        "engineer_has_tag",
        "within_maintenance_window_hours",
        "ts_diff_hours",
        "field_cmp_field",
        "array_any_match",
        "coalesce_field",
    }
)
_ALLOWED_SOP_SOURCES: frozenset[str] = frozenset(
    {
        "custom_fields",
        "work_event",
        "work_events",
        "agreement",
        "agreements",
        "engineer",
        "engineers",
        "ledger",
        "entry",
    }
)
_SOP_SOURCE_KEY_ALLOWLISTS: dict[str, frozenset[str]] = {
    "work_event": frozenset(
        {
            "priority_level",
            "urgency_tier",
            "escalation_tier",
            "urgency_protocol",
            "external_source_model",
            "net_hours",
            "debit_hours",
            "service_timestamp",
            "rate_tier",
            "ci_asset_refs",
        }
    ),
    "work_events": frozenset(
        {
            "priority_level",
            "urgency_tier",
            "escalation_tier",
            "urgency_protocol",
            "external_source_model",
            "net_hours",
            "debit_hours",
            "service_timestamp",
            "rate_tier",
            "ci_asset_refs",
        }
    ),
    "agreement": frozenset(
        {
            "commercial_archetype",
            "archetype",
            "external_agreement_ref",
            "prepaid_hours_cap",
            "prepaid_reset_cadence",
            "ruleset_status",
        }
    ),
    "agreements": frozenset(
        {
            "commercial_archetype",
            "archetype",
            "external_agreement_ref",
            "prepaid_hours_cap",
            "prepaid_reset_cadence",
            "ruleset_status",
        }
    ),
    "engineer": frozenset(
        {
            "engineer_id",
            "skill_tags",
            "held_clearances",
            "loaded_hourly_cost",
        }
    ),
    "engineers": frozenset(
        {
            "engineer_id",
            "skill_tags",
            "held_clearances",
            "loaded_hourly_cost",
        }
    ),
    "ledger": frozenset({"bucket", "realization_class", "debit_hours"}),
    "entry": frozenset({"bucket", "realization_class", "debit_hours"}),
}
_SOP_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_SOP_TAG_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_SOP_NUM_RE = re.compile(r"^-?[0-9]{1,18}(?:\.[0-9]{1,6})?$")
_SOP_POS_HOURS_RE = re.compile(r"^[0-9]{1,6}(?:\.[0-9]{1,4})?$")
_SOP_CAP_HOURS_RE = re.compile(r"^[0-9]{1,8}(?:\.[0-9]{1,2})?$")
_ALLOWED_SOP_BUCKETS: frozenset[str] = frozenset(
    {
        "COVERED_AYCE_DELIVERY",
        "PREPAID_BLOCK_BURNDOWN",
        "VARIATION_DRAFT_OR_APPROVED",
        "QBR_GOODWILL_LEDGER",
    }
)
_ALLOWED_REALIZATION_CLASSES: frozenset[str] = frozenset(
    {
        "HARD_EXTERNAL_CASH",
        "INTERCEPTED_SALARIED_HOURS",
        "QBR_GOODWILL_MEMO",
    }
)
_ALLOWED_ROUTING_VALUES: frozenset[str] = frozenset(
    {
        "HARD_EXTERNAL_CASH",
        "INTERCEPTED_SALARIED_HOURS",
        "ANY",
    }
)


def validate_sop_condition_ast_py(node: Any, *, depth: int = 0) -> int:
    """Fail-closed recursive Python validator mirroring SQL graphlode.validate_sop_condition_ast."""
    if depth > 16:
        raise ValueError("condition_ast exceeds maximum nesting depth of 16")
    if not isinstance(node, dict):
        raise ValueError("condition_ast node must be a JSON object")

    op = str(node.get("op") or "").strip()
    if op not in _ALLOWED_SOP_OPS:
        raise ValueError(f"Unsupported condition_ast operator: {op!r}")

    if op in {"and", "or"}:
        args = node.get("args")
        if not isinstance(args, list) or len(args) < 1 or len(args) > 64:
            raise ValueError(f"Operator {op!r} requires non-empty args array (1..64)")
        total = 1
        for child in args:
            total += validate_sop_condition_ast_py(child, depth=depth + 1)
            if total > 128:
                raise ValueError("condition_ast exceeds maximum node budget of 128")
        return total

    if op == "not":
        if "arg" in node:
            child = node["arg"]
        elif isinstance(node.get("args"), list) and len(node["args"]) == 1:
            child = node["args"][0]
        else:
            raise ValueError("Operator 'not' requires 'arg' object or single-element 'args'")
        total = 1 + validate_sop_condition_ast_py(child, depth=depth + 1)
        if total > 128:
            raise ValueError("condition_ast exceeds maximum node budget of 128")
        return total

    if op in {
        "field_eq",
        "field_ne",
        "field_in",
        "num_gt",
        "num_gte",
        "num_lt",
        "num_lte",
        "field_missing_or_empty",
        "field_truthy",
    }:
        raw_src = node.get("source")
        if raw_src is None or (isinstance(raw_src, str) and not raw_src.strip()):
            src = "custom_fields"
        elif isinstance(raw_src, str):
            src = raw_src.strip()
        else:
            raise ValueError(f"Unsupported condition_ast source: {raw_src!r}")
        raw_key = node.get("key")
        key = raw_key.strip() if isinstance(raw_key, str) else ""
        if src not in _ALLOWED_SOP_SOURCES:
            raise ValueError(f"Unsupported condition_ast source: {src!r}")
        if not _SOP_KEY_RE.fullmatch(key):
            raise ValueError(f"Invalid condition_ast field key: {key!r}")
        allowed_keys = _SOP_SOURCE_KEY_ALLOWLISTS.get(src)
        if allowed_keys is not None and key not in allowed_keys:
            raise ValueError(f"Unsupported key {key!r} for condition_ast source {src!r}")
        if op in {"field_eq", "field_ne"}:
            if "value" not in node:
                raise ValueError(f"Operator {op!r} requires a 'value' scalar")
            val = node["value"]
            if isinstance(val, (dict, list)):
                raise ValueError(f"Operator {op!r} 'value' must be a scalar or null")
        elif op == "field_in":
            arr = node.get("values") if "values" in node else node.get("value")
            if not isinstance(arr, list) or len(arr) < 1 or len(arr) > 64:
                raise ValueError("Operator 'field_in' requires non-empty array (1..64)")
            for item in arr:
                if isinstance(item, (dict, list)):
                    raise ValueError("Operator 'field_in' elements must be scalars")
        elif op in {"num_gt", "num_gte", "num_lt", "num_lte"}:
            if (
                "value" not in node
                or node["value"] is None
                or isinstance(node["value"], (bool, dict, list))
            ):
                raise ValueError(f"Operator {op!r} requires finite numeric 'value'")
            raw_num = str(node["value"]).strip()
            if not _SOP_NUM_RE.fullmatch(raw_num):
                raise ValueError(
                    f"Operator {op!r} requires finite numeric 'value', got {raw_num!r}"
                )
        return 1

    if op == "engineer_has_tag":
        raw_tag = node.get("tag") if node.get("tag") is not None else node.get("value")
        if isinstance(raw_tag, (bool, dict, list)):
            raise ValueError("Operator 'engineer_has_tag' requires scalar tag string")
        tag = str(raw_tag or "").strip()
        if not _SOP_TAG_RE.fullmatch(tag):
            raise ValueError(f"Operator 'engineer_has_tag' requires valid tag, got {tag!r}")
        return 1

    if op == "within_maintenance_window_hours":
        raw_h = node.get("hours")
        if raw_h is None:
            raw_h = node.get("window_hours")
        if raw_h is None:
            raw_h = node.get("value")
        if isinstance(raw_h, (bool, dict, list)) or raw_h is None:
            raise ValueError("within_maintenance_window_hours requires positive numeric hours")
        h_str = str(raw_h).strip()
        if not _SOP_POS_HOURS_RE.fullmatch(h_str) or Decimal(h_str) <= Decimal("0"):
            raise ValueError(
                f"within_maintenance_window_hours requires positive numeric hours, got {h_str!r}"
            )
        if "key" in node and node["key"] is not None:
            k_str = str(node["key"]).strip()
            if k_str and not _SOP_KEY_RE.fullmatch(k_str):
                raise ValueError(f"Invalid maintenance window key: {k_str!r}")
        if "direction" in node and node["direction"] is not None:
            d_str = str(node["direction"]).strip()
            if d_str not in {"after", "around"}:
                raise ValueError(f"Invalid maintenance window direction: {d_str!r}")
        return 1

    if op == "ts_diff_hours":
        k_str = str(node.get("key") or "").strip()
        if not _SOP_KEY_RE.fullmatch(k_str):
            raise ValueError(f"ts_diff_hours requires valid key, got {k_str!r}")
        raw_h = node.get("max_hours") if node.get("max_hours") is not None else node.get("hours")
        if (
            raw_h is None
            or isinstance(raw_h, (bool, dict, list))
            or not _SOP_POS_HOURS_RE.fullmatch(str(raw_h).strip())
            or Decimal(str(raw_h).strip()) <= Decimal("0")
        ):
            raise ValueError("ts_diff_hours requires positive finite numeric max_hours/hours")
        d_str = str(node.get("direction") or "").strip() or "after"
        if d_str not in {"after", "before", "abs"}:
            raise ValueError(f"Invalid ts_diff_hours direction: {d_str!r}")
        return 1

    if op == "field_cmp_field":
        cmp_op = str(node.get("cmp") or "").strip()
        if cmp_op not in {"eq", "ne", "gt", "gte", "lt", "lte"}:
            raise ValueError(f"field_cmp_field requires valid cmp, got {cmp_op!r}")
        for side in ("left_key", "right_key"):
            k_str = str(node.get(side) or "").strip()
            if not _SOP_KEY_RE.fullmatch(k_str):
                raise ValueError(f"Invalid field_cmp_field {side}: {k_str!r}")
        return 1

    if op == "array_any_match":
        k_str = str(node.get("key") or "").strip()
        if not _SOP_KEY_RE.fullmatch(k_str):
            raise ValueError(f"Invalid array_any_match key: {k_str!r}")
        mode_str = str(node.get("match_mode") or "").strip() or "exact"
        if mode_str not in {"exact", "prefix"}:
            raise ValueError(f"Invalid array_any_match match_mode: {mode_str!r}")
        arr = node.get("values")
        if arr is None and "prefix" in node:
            arr = [node.get("prefix")]
        if not isinstance(arr, list) or len(arr) < 1 or len(arr) > 64:
            raise ValueError("array_any_match requires non-empty values array (1..64) or prefix")
        return 1

    if op == "coalesce_field":
        keys = node.get("keys")
        if not isinstance(keys, list) or len(keys) < 1 or len(keys) > 8:
            raise ValueError("coalesce_field requires non-empty keys array (1..8)")
        for item in keys:
            if not isinstance(item, str) or not _SOP_KEY_RE.fullmatch(item):
                raise ValueError("coalesce_field keys entries must be valid key strings")
        if "value" not in node and "values" not in node:
            raise ValueError("coalesce_field requires scalar value or values array")
        return 1

    raise ValueError(f"Unsupported condition_ast operator: {op!r}")


class _StrictModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def _validate_non_empty_actor(value: str) -> str:
    if not value.strip():
        raise ValueError("actor must be non-empty")
    return value


WorkbenchOperatorRole = Literal["SDM_ADMIN", "AUDITOR"]


class WorkbenchSessionLoginRequest(_StrictModel):
    token: str | None = Field(default=None, min_length=1)
    username: str | None = Field(default=None, min_length=1, max_length=128)
    password: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _require_credentials(self) -> WorkbenchSessionLoginRequest:
        if self.token is None and (self.username is None or self.password is None):
            raise ValueError("Provide either token or username + password")
        return self


class WorkbenchSessionResponse(_StrictModel):
    authenticated: bool
    auth_required: bool
    actor: str = "sdm"
    role: WorkbenchOperatorRole = "SDM_ADMIN"
    expires_at: UtcDatetime | None = None


class TenantDirectoryItem(_StrictModel):
    tenant_id: str
    external_system: str
    external_tenant_ref: str
    currency_code: str
    work_calendar_code: str
    timezone_iana: str
    created_at: UtcDatetime
    unsigned_agreements_count: int = 0
    open_triage_count: int = 0
    pending_outbox_count: int = 0
    active_diagnostics_count: int = 0


class TenantDirectoryResponse(_StrictModel):
    tenants: list[TenantDirectoryItem] = Field(default_factory=list)


class ChainIntegrityProof(_StrictModel):
    valid: bool
    checked_rows: int
    first_broken_seq: int | None = None
    expected_hash: str | None = None
    actual_hash: str | None = None
    tail_tenant_seq: int = 0
    tail_row_hash: str | None = None


class AgreementEhrSummary(_StrictModel):
    agreement_id: UUID
    external_agreement_ref: str
    archetype: AgreementArchetype
    ruleset_status: Literal["DRAFT_UNVERIFIED", "SDM_SIGNED_OFF"]
    valid_from: UtcDatetime | None = None
    valid_to: UtcDatetime | None = None
    overlap_days: Decimal
    monthly_mrr: Decimal
    prorated_mrr: Decimal
    target_ehr_floor: Decimal
    covered_ayce_hours: Decimal
    qbr_goodwill_hours: Decimal
    absorbed_hours: Decimal
    actual_ehr: Decimal | None = None
    below_target_ehr_floor: bool = False
    prepaid_hours_cap: Decimal
    net_prepaid_burndown_hours: Decimal
    variation_hard_cash_hours: Decimal
    variation_hard_cash_value: Decimal
    intercepted_salaried_hours: Decimal
    intercepted_salaried_value: Decimal
    qbr_goodwill_value: Decimal


class ScorecardLineItem(_StrictModel):
    event_id: UUID
    agreement_id: UUID
    external_agreement_ref: str
    external_source_model: str
    external_event_ref: str
    priority_level: PriorityLevel
    service_timestamp: UtcDatetime
    bucket: Literal[
        "VARIATION_DRAFT_OR_APPROVED",
        "QBR_GOODWILL_LEDGER",
        "COVERED_AYCE_DELIVERY",
        "PREPAID_BLOCK_BURNDOWN",
    ]
    realization_class: Literal[
        "HARD_EXTERNAL_CASH",
        "INTERCEPTED_SALARIED_HOURS",
        "QBR_GOODWILL_MEMO",
    ]
    net_hours: Decimal
    net_economic_value: Decimal
    provenance_entity_uid: UUID | None = None
    provenance_entity_type: str | None = None
    provenance_ref_label: str | None = None
    provenance_excerpt: str = ""


class ScorecardQuery(_StrictModel):
    tenant_id: str
    period_start: UtcDatetime | None = None
    period_end: UtcDatetime | None = None
    monthly_charter_fee: Decimal = Field(default=Decimal("5000.00"), ge=Decimal("0.00"))

    @model_validator(mode="after")
    def _validate_period_order(self) -> ScorecardQuery:
        if (
            self.period_start is not None
            and self.period_end is not None
            and self.period_end <= self.period_start
        ):
            raise ValueError("period_end must be strictly greater than period_start")
        return self


class DualColumnScorecardResponse(_StrictModel):
    tenant_id: str
    currency_code: str
    timezone_iana: str
    period_start: UtcDatetime
    period_end: UtcDatetime
    window_days: Decimal
    monthly_charter_fee: Decimal
    prorated_charter_fee: Decimal
    column_a_hard_external_cash: Decimal
    column_a_hard_cash_hours: Decimal
    pure_cash_fee_multiple: Decimal | None = None
    column_b1_intercepted_salaried_value: Decimal
    column_b1_intercepted_salaried_hours: Decimal
    column_b2_qbr_goodwill_value: Decimal
    column_b2_qbr_goodwill_hours: Decimal
    column_b_total_non_cash_value: Decimal
    auditable_3x_guarantee_value: Decimal
    auditable_3x_guarantee_multiple: Decimal | None = None
    meets_3x_guarantee: bool | None = None
    covered_ayce_net_hours: Decimal
    prepaid_burndown_net_hours: Decimal
    covered_delivery_salaried_memo_value: Decimal = Decimal("0.00")
    covered_delivery_salaried_memo_hours: Decimal = Decimal("0.00")
    agreements: list[AgreementEhrSummary] = Field(default_factory=list)
    column_a_items: list[ScorecardLineItem] = Field(default_factory=list)
    column_b1_items: list[ScorecardLineItem] = Field(default_factory=list)
    column_b2_items: list[ScorecardLineItem] = Field(default_factory=list)
    covered_delivery_salaried_items: list[ScorecardLineItem] = Field(default_factory=list)
    chain_proof: ChainIntegrityProof
    generated_at: UtcDatetime
    latency_us: int


class QbrAuditPackResponse(_StrictModel):
    schema_version: str = "1.0"
    manifest_sha256: str
    scorecard: DualColumnScorecardResponse


class OnboardingAgreementSummary(_StrictModel):
    agreement_id: UUID
    external_system: str
    external_agreement_ref: str
    archetype: AgreementArchetype
    valid_from: UtcDatetime | None = None
    valid_to: UtcDatetime | None = None
    monthly_mrr: Decimal
    target_ehr_floor: Decimal
    prepaid_hours_cap: Decimal
    rate_card_matrix: dict[str, Decimal]
    rate_schedule: list[dict[str, Any]] = Field(default_factory=list)
    realization_routing: dict[str, str] = Field(default_factory=dict)
    prepaid_reset_cadence: PrepaidResetCadence = "MONTHLY"
    b1_value_covered_delivery: bool = False
    b1_covered_salaried_rate: Decimal | None = None
    ruleset_status: Literal["DRAFT_UNVERIFIED", "SDM_SIGNED_OFF"]
    signed_off_by: str | None = None
    signed_off_at: UtcDatetime | None = None
    signed_terms_sha256: str | None = None
    clause_count: int = 0


class OnboardingClauseSummary(_StrictModel):
    entity_uid: UUID
    external_entity_ref: str
    external_agreement_ref: str | None = None
    clause_code: str
    clause_category: str
    clause_role: ClauseRole | None = None
    language: str
    sanitized_text: str
    rate_overrides: dict[str, Decimal] = Field(default_factory=dict)
    valid_window: str


class SopPredicateSummary(_StrictModel):
    predicate_id: UUID
    tenant_id: str
    agreement_id: UUID | None = None
    sop_rule_code: str
    status: SopPredicateStatus
    source_doc_sha256: str
    signed_doc_sha256: str | None = None
    signed_off_by: str | None = None
    signed_off_at: UtcDatetime | None = None
    applies_to_buckets: list[SopBucket]
    condition_ast: dict[str, Any]
    effect: SopPredicateEffect
    effect_params: dict[str, Any] = Field(default_factory=dict)
    remediation_hint: str
    created_at: UtcDatetime
    updated_at: UtcDatetime


class SopPredicateUpsertRequest(_StrictModel):
    tenant_id: str | None = None
    agreement_id: UUID | None = None
    sop_rule_code: str = Field(pattern=r"^[A-Za-z0-9_.:-]{3,96}$")
    source_doc_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    applies_to_buckets: list[SopBucket] = Field(min_length=1, max_length=4)
    condition_ast: dict[str, Any]
    effect: SopPredicateEffect
    effect_params: dict[str, Any] = Field(default_factory=dict)
    remediation_hint: str = Field(min_length=1, max_length=1000)

    @field_validator("remediation_hint")
    @classmethod
    def _clean_hint(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("remediation_hint must be non-empty")
        return clean

    @field_validator("applies_to_buckets")
    @classmethod
    def _dedup_buckets(cls, value: list[SopBucket]) -> list[SopBucket]:
        seen: list[SopBucket] = []
        for b in value:
            if b not in seen:
                seen.append(b)
        return seen

    @field_validator("condition_ast")
    @classmethod
    def _check_ast(cls, value: dict[str, Any]) -> dict[str, Any]:
        validate_sop_condition_ast_py(value, depth=0)
        return value

    @model_validator(mode="after")
    def _validate_effect_params(self) -> SopPredicateUpsertRequest:
        ep = self.effect_params
        if self.effect == "REQUIRE_BUCKET":
            raw_req_b = (
                ep.get("required_bucket")
                if ep.get("required_bucket") is not None
                else ep.get("bucket")
            )
            req_b = str(raw_req_b or "").strip()
            if req_b not in _ALLOWED_SOP_BUCKETS:
                raise ValueError("REQUIRE_BUCKET requires valid effect_params.required_bucket")
            if self.applies_to_buckets == [req_b]:
                raise ValueError(
                    "Tautological REQUIRE_BUCKET predicate: applies_to_buckets contains only "
                    "required_bucket; scope applies_to_buckets to forbidden/competing buckets"
                )
        elif self.effect == "REQUIRE_REALIZATION_CLASS":
            raw_req_rc = (
                ep.get("required_realization_class")
                if ep.get("required_realization_class") is not None
                else ep.get("realization_class")
            )
            req_rc = str(raw_req_rc or "").strip()
            if req_rc not in _ALLOWED_REALIZATION_CLASSES:
                raise ValueError(
                    "REQUIRE_REALIZATION_CLASS requires valid "
                    "effect_params.required_realization_class"
                )
        elif self.effect == "CAP_DEBIT_HOURS":
            raw_cap = ep.get("max_debit_hours")
            if raw_cap is None:
                raw_cap = ep.get("max_hours")
            if isinstance(raw_cap, bool) or raw_cap is None:
                raise ValueError(
                    "CAP_DEBIT_HOURS requires non-negative numeric effect_params.max_debit_hours"
                )
            cap_str = str(raw_cap).strip()
            if not _SOP_CAP_HOURS_RE.fullmatch(cap_str):
                raise ValueError(
                    "CAP_DEBIT_HOURS requires non-negative numeric effect_params.max_debit_hours"
                )
        return self


class SopPredicateApproveRequest(_StrictModel):
    tenant_id: str | None = None
    actor: str = Field(default="sdm", min_length=1)
    notes: str = ""

    @field_validator("actor")
    @classmethod
    def _check_actor(cls, value: str) -> str:
        return _validate_non_empty_actor(value)


class SopPredicateRevokeRequest(_StrictModel):
    tenant_id: str | None = None
    actor: str = Field(default="sdm", min_length=1)
    reason: str = ""

    @field_validator("actor")
    @classmethod
    def _check_actor(cls, value: str) -> str:
        return _validate_non_empty_actor(value)


class SopPredicateListResponse(_StrictModel):
    tenant_id: str
    predicates: list[SopPredicateSummary] = Field(default_factory=list)
    latency_us: int


class SopPredicateMutationResponse(_StrictModel):
    predicate: SopPredicateSummary
    created: bool = False
    demoted_to_draft: bool = False
    already_in_target_status: bool = False
    audit_entity_uid: UUID | None = None
    impact_probe: dict[str, Any] | None = None
    latency_us: int


class OnboardingWaiverSummary(_StrictModel):
    entity_uid: UUID
    entity_type: str
    external_entity_ref: str
    external_agreement_ref: str | None = None
    external_event_ref: str | None = None
    author_is_internal_staff: bool
    sanitized_text: str
    valid_window: str


class OnboardingRunbookSummary(_StrictModel):
    entity_uid: UUID
    external_runbook_ref: str
    title: str
    applicable_ci_refs: list[str] = Field(default_factory=list)
    priority_levels: list[str] = Field(default_factory=list)
    embedding_model: str


class OnboardingStateResponse(_StrictModel):
    tenant_id: str
    currency_code: str
    work_calendar_code: str
    timezone_iana: str
    required_clearances: list[str] = Field(default_factory=list)
    agreements: list[OnboardingAgreementSummary] = Field(default_factory=list)
    clauses: list[OnboardingClauseSummary] = Field(default_factory=list)
    waivers: list[OnboardingWaiverSummary] = Field(default_factory=list)
    studio_mappings: list[StudioMappingSpec] = Field(default_factory=list)
    runbooks: list[OnboardingRunbookSummary] = Field(default_factory=list)
    sop_predicates: list[SopPredicateSummary] = Field(default_factory=list)
    diagnostics: list[IngestionDiagnostic] = Field(default_factory=list)
    latency_us: int


class ContractRiderUploadRequest(_StrictModel):
    agreement_id: UUID
    rider_slug: str = Field(default="rider_01", pattern=r"^[a-z0-9_-]{1,48}$")
    raw_text: str = Field(default="", max_length=524288)
    override_matching_clause_codes: bool = False
    supersede_clause_uids: list[UUID] = Field(default_factory=list, max_length=100)
    clear_pdf_diagnostics: bool = True
    attachment_ref: str | None = None

    @model_validator(mode="after")
    def _validate_rider_payload(self) -> ContractRiderUploadRequest:
        if len(self.raw_text.encode("utf-8")) > 524288:
            raise ValueError("raw_text exceeds 512 KiB UTF-8 byte ceiling")
        if not self.raw_text.strip() and not self.supersede_clause_uids:
            raise ValueError(
                "Either non-empty raw_text or non-empty supersede_clause_uids is required"
            )
        return self


class ContractRiderUploadResponse(_StrictModel):
    tenant_id: str
    agreement_id: UUID
    rider_slug: str
    clauses_extracted: int
    clauses_superseded: int = 0
    diagnostics_cleared: int
    sign_off_demoted: bool = False
    latency_us: int


class DiagnosticDismissRequest(_StrictModel):
    codes: list[str] | None = None
    attachment_ref: str | None = None


class DiagnosticDismissResponse(_StrictModel):
    tenant_id: str
    diagnostics_cleared: int
    remaining_count: int


class AgreementSignOffRequest(_StrictModel):
    actor: str = Field(default="sdm", min_length=1)
    notes: str = ""

    @field_validator("actor")
    @classmethod
    def _check_actor(cls, value: str) -> str:
        return _validate_non_empty_actor(value)


class AgreementSignOffResponse(_StrictModel):
    tenant_id: str
    agreement_id: UUID
    external_agreement_ref: str
    ruleset_status: Literal["SDM_SIGNED_OFF"]
    already_signed_off: bool
    signed_off_by: str
    signed_off_at: UtcDatetime
    signed_terms_sha256: str | None = None
    latency_us: int


_ALLOWED_RATE_CARD_TIERS: frozenset[str] = frozenset(
    {"STANDARD", "AFTER_HOURS", "WEEKEND_HOLIDAY", "FRIDAY_PRAYER_WINDOW"}
)


class AgreementTermsUpdateRequest(_StrictModel):
    """Screen B agreement commercial terms & rate-card verification/edit payload."""

    archetype: AgreementArchetype | None = None
    rate_card_matrix: dict[str, Decimal] | None = None
    prepaid_hours_cap: Decimal | None = Field(
        default=None,
        ge=Decimal("0.00"),
        le=Decimal("99999999.99"),
        allow_inf_nan=False,
    )
    monthly_mrr: Decimal | None = Field(
        default=None,
        ge=Decimal("0.00"),
        le=Decimal("999999999999.99"),
        allow_inf_nan=False,
    )
    target_ehr_floor: Decimal | None = Field(
        default=None,
        gt=Decimal("0.00"),
        le=Decimal("99999999.99"),
        allow_inf_nan=False,
    )
    rate_schedule: list[dict[str, Any]] | None = None
    realization_routing: dict[str, str] | None = None
    prepaid_reset_cadence: PrepaidResetCadence | None = None
    b1_value_covered_delivery: bool | None = None
    b1_covered_salaried_rate: Decimal | None = Field(
        default=None,
        gt=Decimal("0.00"),
        le=Decimal("99999999.99"),
        allow_inf_nan=False,
    )
    clear_b1_covered_salaried_rate: bool = False

    @field_validator("prepaid_hours_cap", "monthly_mrr")
    @classmethod
    def _quantize_nonneg_dec(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        if not value.is_finite():
            raise ValueError("Decimal value must be finite")
        return value.quantize(Decimal("0.01"))

    @field_validator("target_ehr_floor", "b1_covered_salaried_rate")
    @classmethod
    def _quantize_pos_ehr_floor(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        if not value.is_finite():
            raise ValueError("Rate/floor value must be finite")
        q_val = value.quantize(Decimal("0.01"))
        if q_val <= Decimal("0.00"):
            raise ValueError("Rate/floor value must be > 0.00 after 2-decimal quantization")
        return q_val

    @field_validator("rate_schedule")
    @classmethod
    def _validate_rate_schedule(
        cls, value: list[dict[str, Any]] | None
    ) -> list[dict[str, Any]] | None:
        if value is None:
            return None
        if len(value) > 64:
            raise ValueError("rate_schedule exceeds maximum of 64 entries")
        cleaned: list[dict[str, Any]] = []
        for idx, entry in enumerate(value):
            if not isinstance(entry, dict):
                raise ValueError(f"rate_schedule[{idx}] must be a JSON object")
            eff_from = entry.get("effective_from")
            eff_to = entry.get("effective_to")
            dt_from: datetime | None = None
            dt_to: datetime | None = None
            if eff_from is not None and str(eff_from).strip():
                try:
                    dt_from = datetime.fromisoformat(str(eff_from).strip().replace("Z", "+00:00"))
                except ValueError as exc:
                    raise ValueError(
                        f"rate_schedule[{idx}].effective_from must be ISO-8601 datetime"
                    ) from exc
                if dt_from.tzinfo is None:
                    raise ValueError(f"rate_schedule[{idx}].effective_from must be timezone-aware")
            if eff_to is not None and str(eff_to).strip():
                try:
                    dt_to = datetime.fromisoformat(str(eff_to).strip().replace("Z", "+00:00"))
                except ValueError as exc:
                    raise ValueError(
                        f"rate_schedule[{idx}].effective_to must be ISO-8601 datetime"
                    ) from exc
                if dt_to.tzinfo is None:
                    raise ValueError(f"rate_schedule[{idx}].effective_to must be timezone-aware")
            if dt_from is not None and dt_to is not None and dt_to <= dt_from:
                raise ValueError(f"rate_schedule[{idx}].effective_to must be > effective_from")
            rc_mat = entry.get("rate_card_matrix")
            if rc_mat is not None:
                if not isinstance(rc_mat, dict) or not rc_mat:
                    raise ValueError(
                        f"rate_schedule[{idx}].rate_card_matrix must be a non-empty object"
                    )
                for tk, tv in rc_mat.items():
                    if tk not in _ALLOWED_RATE_CARD_TIERS:
                        raise ValueError(f"Unsupported rate_schedule tier key: {tk!r}")
                    if isinstance(tv, (bool, dict, list)) or tv is None:
                        raise ValueError(f"rate_schedule[{idx}] tier {tk!r} must be numeric > 0")
                    try:
                        dv = Decimal(str(tv))
                    except InvalidOperation as exc:
                        raise ValueError(
                            f"rate_schedule[{idx}] tier {tk!r} must be a valid decimal"
                        ) from exc
                    if not dv.is_finite() or dv <= Decimal("0.00"):
                        raise ValueError(f"rate_schedule[{idx}] tier {tk!r} must be > 0")
            for num_k in ("rate", "salaried_hourly_rate", "salaried_rate"):
                raw_num = entry.get(num_k)
                if raw_num is not None:
                    if isinstance(raw_num, (bool, dict, list)):
                        raise ValueError(f"rate_schedule[{idx}].{num_k} must be numeric > 0")
                    try:
                        dv = Decimal(str(raw_num))
                    except InvalidOperation as exc:
                        raise ValueError(
                            f"rate_schedule[{idx}].{num_k} must be a valid decimal"
                        ) from exc
                    if not dv.is_finite() or dv <= Decimal("0.00"):
                        raise ValueError(f"rate_schedule[{idx}].{num_k} must be > 0")
            cleaned.append(dict(entry))
        return cleaned

    @field_validator("realization_routing")
    @classmethod
    def _validate_realization_routing(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        if value is None:
            return None
        if len(value) > 32:
            raise ValueError("realization_routing exceeds maximum of 32 tag entries")
        cleaned: dict[str, str] = {}
        for k, v in value.items():
            tag = str(k).strip()
            target_rc = str(v).strip()
            if not _SOP_TAG_RE.fullmatch(tag):
                raise ValueError(f"Invalid realization_routing tag key: {tag!r}")
            if target_rc not in _ALLOWED_ROUTING_VALUES:
                raise ValueError(
                    f"Unsupported realization_routing value for {tag!r}: {target_rc!r}"
                )
            cleaned[tag] = target_rc
        return cleaned

    @field_validator("rate_card_matrix")
    @classmethod
    def _validate_rate_card(cls, value: dict[str, Decimal] | None) -> dict[str, Decimal] | None:
        if value is None:
            return None
        if not value:
            raise ValueError("rate_card_matrix must be non-empty when supplied")
        cleaned: dict[str, Decimal] = {}
        for k, raw_v in value.items():
            if k not in _ALLOWED_RATE_CARD_TIERS:
                raise ValueError(f"Unsupported rate_card_matrix tier key: {k!r}")
            if not raw_v.is_finite() or raw_v <= Decimal("0.00") or raw_v > Decimal("99999999.99"):
                raise ValueError(f"Rate value for {k!r} must be finite and within (0, 99999999.99]")
            q_val = raw_v.quantize(Decimal("0.01"))
            if q_val <= Decimal("0.00"):
                raise ValueError(
                    f"Rate value for {k!r} must be > 0.00 after 2-decimal quantization"
                )
            cleaned[k] = q_val
        if "STANDARD" not in cleaned:
            raise ValueError("rate_card_matrix must include a 'STANDARD' tier key")
        return cleaned

    @model_validator(mode="after")
    def _require_at_least_one_field(self) -> AgreementTermsUpdateRequest:
        if (
            self.archetype is None
            and self.rate_card_matrix is None
            and self.prepaid_hours_cap is None
            and self.monthly_mrr is None
            and self.target_ehr_floor is None
            and self.rate_schedule is None
            and self.realization_routing is None
            and self.prepaid_reset_cadence is None
            and self.b1_value_covered_delivery is None
            and self.b1_covered_salaried_rate is None
            and not self.clear_b1_covered_salaried_rate
        ):
            raise ValueError("At least one agreement term field must be provided")
        return self


class AgreementTermsUpdateResponse(_StrictModel):
    tenant_id: str
    agreement_id: UUID
    external_agreement_ref: str
    archetype: AgreementArchetype
    monthly_mrr: Decimal
    target_ehr_floor: Decimal
    prepaid_hours_cap: Decimal
    rate_card_matrix: dict[str, Decimal]
    rate_schedule: list[dict[str, Any]] = Field(default_factory=list)
    realization_routing: dict[str, str] = Field(default_factory=dict)
    prepaid_reset_cadence: PrepaidResetCadence = "MONTHLY"
    b1_value_covered_delivery: bool = False
    b1_covered_salaried_rate: Decimal | None = None
    ruleset_status: Literal["DRAFT_UNVERIFIED", "SDM_SIGNED_OFF"]
    terms_changed: bool
    sign_off_demoted: bool
    current_terms_sha256: str
    latency_us: int


class VolumeSpikeStatus(_StrictModel):
    timezone_iana: str
    anchor_local_date: str
    baseline_days_available: int
    baseline_mean_daily: float
    baseline_stddev_daily: float
    spike_threshold_count: int
    today_ticket_count: int
    sla_review_paused_spike: bool


class UndoableRuleSummary(_StrictModel):
    rule_entity_uid: UUID
    rule_slug: str
    target_bucket: str
    target_realization_class: str | None = None
    promoted_at: UtcDatetime
    actor: str
    active_batch_count: int
    pending_outbox_count: int
    dispatched_outbox_count: int
    min_seconds_until_dispatch: int | None = None


class TriageWorkbenchStateResponse(_StrictModel):
    tenant_id: str
    currency_code: str
    spike_status: VolumeSpikeStatus
    undoable_rules: list[UndoableRuleSummary] = Field(default_factory=list)
    triage_items: list[TriageQueueItem] = Field(default_factory=list)
    pending_outbox_total: int = 0
    dead_letter_outbox_total: int = 0
    latency_us: int


class BatchTriageResolveRequest(_StrictModel):
    triage_ids: list[UUID] = Field(min_length=1, max_length=50)
    action: Literal["APPROVE", "REJECT"]
    actor: str = Field(default="sdm", min_length=1)
    notes: str = ""

    @field_validator("actor")
    @classmethod
    def _check_actor(cls, value: str) -> str:
        return _validate_non_empty_actor(value)


class BatchTriageResolveItemResult(_StrictModel):
    triage_id: UUID
    http_status: int
    resolved_status: str | None = None
    already_resolved: bool = False
    resolved_tx_batch_id: UUID | None = None
    resolved_rule_entity_uid: UUID | None = None
    error_detail: str | None = None


class BatchTriageResolveResponse(_StrictModel):
    tenant_id: str
    requested_count: int
    succeeded_count: int
    failed_count: int
    results: list[BatchTriageResolveItemResult] = Field(default_factory=list)
    latency_us: int


class ProcessDiscoveryRequest(_StrictModel):
    min_cluster_support: int = Field(default=2, ge=1, le=25)
    max_proposals: int = Field(default=10, ge=1, le=10)
    sample_size: int = Field(default=50, ge=1, le=100)


class DiscoveredRuleOutcome(_StrictModel):
    rule_slug: str
    source_kind: Literal["SETTLED_TICKET_CLUSTER", "UNCOVERED_CONTRACT_CLAUSE"]
    support_count: int
    staged: bool
    triage_id: UUID | None = None
    rejection_reason: str | None = None
    tickets_matched_count: int = 0
    previously_approved_broken: int = 0
    delta_hard_cash: Decimal = Decimal("0.00")


class ProcessDiscoveryResponse(_StrictModel):
    tenant_id: str
    candidates_evaluated: int
    staged_count: int
    rejected_count: int
    outcomes: list[DiscoveredRuleOutcome] = Field(default_factory=list)
    latency_us: int


class WorkbenchUndoRequest(_StrictModel):
    actor: str = Field(default="sdm", min_length=1)
    reason: str = "sdm_workbench_60s_undo"
    acting_engineer_id: str | None = None
    rule_entity_uid: UUID | None = None

    @field_validator("actor")
    @classmethod
    def _check_actor(cls, value: str) -> str:
        return _validate_non_empty_actor(value)
