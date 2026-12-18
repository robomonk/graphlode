"""Strict Pydantic v2 request, response, planner, critic, and triage-queue contracts."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from graphlode.sandbox.models import (
    BehavioralContrastReport,
    CandidateRuleSpec,
    DryRunRequest,
    RealizationClass,
)

TriageQueueKind = Literal[
    "P1_P2_DEFERRED_SETTLEMENT",
    "EGM_CHECK_REQUIRED",
    "HARNESS2_RULE_PROPOSAL",
]
TriageQueueStatus = Literal[
    "OPEN",
    "PROMOTING",
    "AUTO_COMMITTED",
    "APPROVED",
    "REJECTED",
    "SUPERSEDED",
]
TriageStageStatus = Literal[
    "OPEN",
    "AUTO_COMMITTED",
    "APPROVED",
    "REJECTED",
    "SUPERSEDED",
    "AWAITING_TIMESHEETS",
    "ALREADY_SETTLED",
    "NEGATIVE_DRIFT",
]
FastCardRetrievalMode = Literal["HNSW_VECTOR", "LEXICAL_CI_FALLBACK"]
TriageOutcome = Literal[
    "FAST_CARD_STAGED",
    "AWAITING_TIMESHEETS",
    "ALREADY_SETTLED",
    "COMMITTED",
    "ESCALATED_CHECK_REQUIRED",
]
SinkBucket = Literal[
    "COVERED_AYCE_DELIVERY",
    "PREPAID_BLOCK_BURNDOWN",
    "VARIATION_DRAFT_OR_APPROVED",
    "QBR_GOODWILL_LEDGER",
]


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return dt.astimezone(UTC)


UtcDatetime = Annotated[datetime, AfterValidator(_normalize_utc)]


class _StrictModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def _default_runbook_priorities() -> list[Literal["P1", "P2", "P3", "P4"]]:
    return ["P1", "P2"]


class RunbookUpsertSpec(_StrictModel):
    """Single customer operational runbook specification for P1/P2 Fast Runbook Cards."""

    external_runbook_ref: str = Field(min_length=1)
    external_system: str = "graphlode_local"
    title: str = Field(min_length=1)
    steps_md: str = Field(min_length=1)
    applicable_ci_refs: list[str] = Field(default_factory=list)
    priority_levels: list[Literal["P1", "P2", "P3", "P4"]] = Field(
        default_factory=_default_runbook_priorities
    )
    valid_from: UtcDatetime
    valid_to: UtcDatetime | None = None

    @model_validator(mode="after")
    def _validate_window(self) -> RunbookUpsertSpec:
        if self.valid_to is not None and self.valid_to <= self.valid_from:
            raise ValueError("valid_to must be strictly greater than valid_from")
        return self


class RunbookBatchUpsertRequest(_StrictModel):
    """Batch runbook seeding request over POST /rpc/v1/runtime/runbooks."""

    tenant_id: str
    runbooks: list[RunbookUpsertSpec] = Field(min_length=1, max_length=200)


class RunbookBatchUpsertResponse(_StrictModel):
    """Response summarizing runbook rows upserted vs. unchanged and vector basis used."""

    tenant_id: str
    upserted_count: int
    unchanged_count: int
    embedding_model_used: str


class MatchedRunbookSummary(_StrictModel):
    """Ranked operational runbook included in a P1/P2 Fast Runbook Card."""

    entity_uid: UUID
    external_runbook_ref: str
    title: str
    steps_md: str
    applicable_ci_refs: list[str]
    score: float


class ClearedResponderSummary(_StrictModel):
    """Cleared engineer available to respond to an incoming P1/P2 incident."""

    engineer_id: str
    shift_minutes_free: int
    held_clearances: list[str]
    skill_tags: list[str]


class FastCardRequest(_StrictModel):
    """Request to emit a sub-150ms P1/P2 Fast Runbook Card."""

    tenant_id: str
    event_id: UUID


class FastCardResponse(_StrictModel):
    """Response from FastCardService.generate_fast_card."""

    tenant_id: str
    event_id: UUID
    agreement_id: UUID
    priority_level: Literal["P1", "P2"]
    authoritative_sla_due_at: UtcDatetime | None
    retrieval_mode: FastCardRetrievalMode
    matched_runbooks: list[MatchedRunbookSummary]
    affected_ci_refs: list[str]
    cleared_responders: list[ClearedResponderSummary]
    outbox_id: UUID
    triage_id: UUID
    triage_status: TriageQueueStatus
    note_body_md: str
    latency_us: int


class ProposedSinkLegSpec(_StrictModel):
    """Minimal semantic sink allocation leg proposed by Elephant planner."""

    engineer_id: str | None = None
    bucket: SinkBucket
    realization_class: RealizationClass | None = None
    hours: Decimal = Field(gt=Decimal("0.00"))
    provenance_entity_uid: UUID | None = None


class ElephantProposal(_StrictModel):
    """Minimal semantic allocation proposal synthesized deterministically into DryRunRequest."""

    sink_legs: list[ProposedSinkLegSpec] = Field(min_length=1)
    matched_rule_entity_uid: UUID | None = None
    note_body_md: str = Field(min_length=1)
    syntax_grounding: str = ""
    error_analysis: str | None = None
    backtrack_decision: str | None = None


class GoldfishVerdict(_StrictModel):
    """Zero-history stateless Goldfish <VERIFY> audit verdict."""

    verdict: Literal["SUCCESS", "CHECK_REQUIRED"]
    cited_entity_uids: list[UUID] = Field(default_factory=list)
    rationale: str = Field(min_length=1)


class TriageEventRequest(_StrictModel):
    """Request to triage a single work_event via FastCardService or EgmRuntimeEngine."""

    tenant_id: str
    event_id: UUID
    defer_settlement: bool | None = None
    max_attempts: int = Field(default=3, ge=1, le=5)


class TriageEventResponse(_StrictModel):
    """Result of triaging a single work_event."""

    tenant_id: str
    event_id: UUID
    outcome: TriageOutcome
    episode_id: str | None = None
    attempts_used: int = 0
    tx_batch_id: UUID | None = None
    outbox_ids: list[UUID] = Field(default_factory=list)
    triage_id: UUID | None = None
    verify_verdict: Literal["SUCCESS", "CHECK_REQUIRED"] | None = None
    fast_card: FastCardResponse | None = None
    latency_us: int


class TriageBatchRequest(_StrictModel):
    """Bounded batch triage request across unsettled tenant work_events."""

    tenant_id: str
    limit: int = Field(default=20, ge=1, le=50)
    include_deferred_p1_p2: bool = False
    max_wall_time_sec: float = Field(default=25.0, gt=0.0, le=120.0)


class TriageBatchResponse(_StrictModel):
    """Summary of a bounded batch triage sweep."""

    tenant_id: str
    evaluated_count: int
    committed_count: int
    escalated_count: int
    fast_card_count: int
    skipped_count: int
    stopped_early: bool = False
    items: list[TriageEventResponse] = Field(default_factory=list)
    latency_us: int


class Harness2CompileRequest(_StrictModel):
    """Bounded 2-layer Harness2 rule compilation and 50-ticket probe request."""

    tenant_id: str
    rule: CandidateRuleSpec
    sample_size: int = Field(default=50, ge=1, le=100)


class Harness2CompileResponse(_StrictModel):
    """Result of running Harness2Compiler.compile_proposal."""

    tenant_id: str
    rule_slug: str
    revision_sha256: str
    staged: bool
    triage_id: UUID | None = None
    rejection_reason: str | None = None
    probe_report: BehavioralContrastReport
    goldfish_verdict: GoldfishVerdict | None = None
    latency_us: int


class TriageQueueItem(_StrictModel):
    """Row projection from graphlode_ops.triage_queue."""

    triage_id: UUID
    tenant_id: str
    queue_kind: TriageQueueKind
    status: TriageQueueStatus
    idempotency_key: str
    event_id: UUID | None = None
    agreement_id: UUID | None = None
    rule_slug: str | None = None
    episode_id: str | None = None
    proposed_payload: dict[str, Any]
    resolution_actor: str | None = None
    resolution_notes: str | None = None
    resolved_tx_batch_id: UUID | None = None
    resolved_rule_entity_uid: UUID | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime
    resolved_at: UtcDatetime | None = None


class TriageQueueListResponse(_StrictModel):
    """Tenant-scoped list of graphlode_ops.triage_queue rows."""

    tenant_id: str
    items: list[TriageQueueItem] = Field(default_factory=list)


class TriageResolveRequest(_StrictModel):
    """SDM Workbench resolution payload for an OPEN graphlode_ops.triage_queue row."""

    tenant_id: str
    action: Literal["APPROVE", "REJECT"]
    actor: str = Field(default="sdm", min_length=1)
    notes: str = ""
    settlement_request: DryRunRequest | None = None


class TriageResolveResponse(_StrictModel):
    """Result of compare-and-swap resolution on graphlode_ops.triage_queue."""

    triage_id: UUID
    tenant_id: str
    queue_kind: TriageQueueKind
    status: TriageQueueStatus
    already_resolved: bool = False
    resolved_tx_batch_id: UUID | None = None
    resolved_rule_entity_uid: UUID | None = None
    outbox_ids: list[UUID] = Field(default_factory=list)
    latency_us: int


class TriageQueueStageRequest(_StrictModel):
    """Server-authoritative request to stage OPEN triage_queue rows for unsettled work_events."""

    tenant_id: str
    event_ids: list[UUID] = Field(min_length=1, max_length=200)
    reason: str = Field(default="external_triage_stage", min_length=1, max_length=256)

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("reason must be non-empty")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
            raise ValueError("reason must not contain ASCII control characters")
        return cleaned


class TriageQueueStageItem(_StrictModel):
    """Per-event outcome from server-authoritative triage_queue staging."""

    event_id: UUID
    triage_id: UUID | None = None
    status: TriageStageStatus
    created: bool


class TriageQueueStageResponse(_StrictModel):
    """Response summarizing staged or reconciled triage_queue items."""

    tenant_id: str
    items: list[TriageQueueStageItem] = Field(default_factory=list)
    latency_us: int


class ContextRetrieveRequest(_StrictModel):
    """Request for /rpc/v1/context/retrieve grounded event, contract, waiver & SOP context."""

    tenant_id: str
    event_id: UUID | None = None
    agreement_id: UUID | None = None
    include_clauses: bool = True
    include_waivers: bool = True


class ContextSopPredicateSummary(_StrictModel):
    """Active SDM_SIGNED_OFF declarative SOP predicate summary returned to planners."""

    predicate_id: UUID
    agreement_id: UUID | None = None
    sop_rule_code: str
    status: Literal["SDM_SIGNED_OFF"] = "SDM_SIGNED_OFF"
    source_doc_sha256: str
    signed_doc_sha256: str | None = None
    applies_to_buckets: list[SinkBucket] = Field(default_factory=list)
    condition_ast: dict[str, Any]
    effect: str
    effect_params: dict[str, Any] = Field(default_factory=dict)
    remediation_hint: str


class ContextWorkEventSummary(_StrictModel):
    """Grounded work_event details including custom_fields and shift bounds."""

    event_id: UUID
    agreement_id: UUID
    external_source_model: str
    external_event_ref: str
    priority_level: str
    escalation_tier: str
    service_timestamp: UtcDatetime
    shift_start_ts: UtcDatetime | None = None
    shift_end_ts: UtcDatetime | None = None
    ci_asset_refs: list[str] = Field(default_factory=list)
    custom_fields: dict[str, Any] = Field(default_factory=dict)
    rate_tier: str


class ContextAgreementSummary(_StrictModel):
    """Grounded agreement commercial terms including rate_schedule & realization_routing."""

    agreement_id: UUID
    external_agreement_ref: str
    archetype: str
    ruleset_status: str
    valid_from: UtcDatetime | None = None
    valid_to: UtcDatetime | None = None
    rate_card_matrix: dict[str, Decimal] = Field(default_factory=dict)
    rate_schedule: list[dict[str, Any]] = Field(default_factory=list)
    realization_routing: dict[str, str] = Field(default_factory=dict)
    prepaid_hours_cap: Decimal
    prepaid_reset_cadence: str = "MONTHLY"
    b1_value_covered_delivery: bool = False
    b1_covered_salaried_rate: Decimal | None = None
    remaining_pool_hours: Decimal | None = None


class ContextClauseSummary(_StrictModel):
    """Grounded active contract_clause summary including optional clause_role."""

    entity_uid: UUID
    external_entity_ref: str | None = None
    external_agreement_ref: str | None = None
    clause_code: str
    clause_category: str
    clause_role: str | None = None
    sanitized_text: str
    rate_overrides: dict[str, Decimal] = Field(default_factory=dict)


class ContextWaiverSummary(_StrictModel):
    """Grounded active waiver or chatter_promise summary."""

    entity_uid: UUID
    entity_type: str
    external_entity_ref: str | None = None
    external_agreement_ref: str | None = None
    external_event_ref: str | None = None
    author_is_internal_staff: bool | None = None
    in_service_window: bool = True
    sanitized_text: str
    valid_window: str


class ContextRetrieveResponse(_StrictModel):
    """Response from /rpc/v1/context/retrieve aligning planner prompts with SQL SAVEPOINT rules."""

    tenant_id: str
    currency_code: str
    work_calendar_code: str
    timezone_iana: str
    required_clearances: list[str] = Field(default_factory=list)
    work_event: ContextWorkEventSummary | None = None
    agreements: list[ContextAgreementSummary] = Field(default_factory=list)
    clauses: list[ContextClauseSummary] = Field(default_factory=list)
    waivers: list[ContextWaiverSummary] = Field(default_factory=list)
    sop_predicates: list[ContextSopPredicateSummary] = Field(default_factory=list)
    latency_us: int
