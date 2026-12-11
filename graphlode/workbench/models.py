"""Strict Pydantic v2 request, response, scorecard, onboarding, and triage Workbench contracts."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from graphlode.adapters.models import (
    AgreementArchetype,
    IngestionDiagnostic,
    PriorityLevel,
    StudioMappingSpec,
)
from graphlode.runtime.models import (
    TriageQueueItem,
    UtcDatetime,
)


class _StrictModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def _validate_non_empty_actor(value: str) -> str:
    if not value.strip():
        raise ValueError("actor must be non-empty")
    return value


class WorkbenchSessionLoginRequest(_StrictModel):
    token: str = Field(min_length=1)


class WorkbenchSessionResponse(_StrictModel):
    authenticated: bool
    auth_required: bool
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
    bucket: Literal["VARIATION_DRAFT_OR_APPROVED", "QBR_GOODWILL_LEDGER"]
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
    agreements: list[AgreementEhrSummary] = Field(default_factory=list)
    column_a_items: list[ScorecardLineItem] = Field(default_factory=list)
    column_b1_items: list[ScorecardLineItem] = Field(default_factory=list)
    column_b2_items: list[ScorecardLineItem] = Field(default_factory=list)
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
    language: str
    sanitized_text: str
    rate_overrides: dict[str, Decimal] = Field(default_factory=dict)
    valid_window: str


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

    @field_validator("prepaid_hours_cap", "monthly_mrr")
    @classmethod
    def _quantize_nonneg_dec(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        if not value.is_finite():
            raise ValueError("Decimal value must be finite")
        return value.quantize(Decimal("0.01"))

    @field_validator("target_ehr_floor")
    @classmethod
    def _quantize_pos_ehr_floor(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        if not value.is_finite():
            raise ValueError("target_ehr_floor must be finite")
        q_val = value.quantize(Decimal("0.01"))
        if q_val <= Decimal("0.00"):
            raise ValueError("target_ehr_floor must be > 0.00 after 2-decimal quantization")
        return q_val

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
