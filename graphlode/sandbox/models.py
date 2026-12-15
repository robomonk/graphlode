"""Strict Pydantic v2 request, response, probe, undo, outbox, and trajectory contracts."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

LedgerBucket = Literal[
    "ENGINEER_CAPACITY_SOURCE",
    "COVERED_AYCE_DELIVERY",
    "PREPAID_BLOCK_BURNDOWN",
    "VARIATION_DRAFT_OR_APPROVED",
    "QBR_GOODWILL_LEDGER",
]

SinkBucket = Literal[
    "COVERED_AYCE_DELIVERY",
    "PREPAID_BLOCK_BURNDOWN",
    "VARIATION_DRAFT_OR_APPROVED",
    "QBR_GOODWILL_LEDGER",
]

RealizationClass = Literal[
    "HARD_EXTERNAL_CASH",
    "INTERCEPTED_SALARIED_HOURS",
    "QBR_GOODWILL_MEMO",
]


class _StrictModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LedgerEntrySpec(_StrictModel):
    """Single candidate conservation_ledger leg within a speculative or committed batch."""

    event_id: UUID
    agreement_id: UUID
    engineer_id: str
    bucket: LedgerBucket
    realization_class: RealizationClass | None = None
    debit_hours: Decimal = Decimal("0.00")
    credit_hours: Decimal = Decimal("0.00")
    economic_value: Decimal | None = None
    provenance_entity_uid: UUID | None = None

    @model_validator(mode="after")
    def _normalize_and_validate_economic_value(self) -> LedgerEntrySpec:
        val = self.economic_value
        if val is None and (
            self.bucket == "ENGINEER_CAPACITY_SOURCE"
            or (
                self.bucket in ("COVERED_AYCE_DELIVERY", "PREPAID_BLOCK_BURNDOWN")
                and self.realization_class is None
            )
        ):
            object.__setattr__(self, "economic_value", Decimal("0.00"))
            return self
        if val is not None:
            if val < Decimal("0.00"):
                raise ValueError("economic_value must be >= 0.00")
            exp = val.as_tuple().exponent
            if not isinstance(exp, int) or exp < -2:
                raise ValueError("economic_value must have at most 2 decimal places")
        return self


class DomainEntitySpec(_StrictModel):
    """Candidate domain_entities insertion inside a sandbox transaction."""

    entity_uid: UUID | None = None
    external_system: str | None = "graphlode_local"
    external_entity_ref: str | None = None
    entity_type: str
    schema_version: str = "1.0.0"
    canonical_payload: dict[str, Any] = Field(default_factory=dict)
    valid_window: str = "[-infinity,infinity)"
    age_element_id: int | None = None


class CypherCallSpec(_StrictModel):
    """Parameterized OpenCypher query executed via graphlode.exec_cypher."""

    query: str
    params: dict[str, Any] = Field(default_factory=dict)


class OutboxNoteInput(_StrictModel):
    """Outbound chatter note staged into graphlode_ops.outbox_queue.

    Note: subtype_xmlid and is_internal intentionally use str / bool rather than Literal
    so invalid values reach assert_internal_chatter_safe and raise PublicChatterLeakError (GL009).
    """

    event_id: UUID
    agreement_id: UUID
    rule_entity_uid: UUID | None = None
    idempotency_key: str
    target_system: Literal["odoo_ext", "archive_spool"] = "odoo_ext"
    target_model: str
    target_record_ref: str
    subtype_xmlid: str = "mail.mt_note"
    is_internal: bool = True
    recipient_partner_ids: list[int] = Field(default_factory=list)
    email_to: str | None = None
    note_body_md: str
    grace_seconds: int | None = Field(default=None, ge=0, le=86400)


class OutboxClaimedItem(_StrictModel):
    """Leased PENDING outbox row handed to an OutboxTransport outside any DB transaction."""

    outbox_id: UUID
    tenant_id: str
    event_id: UUID
    agreement_id: UUID
    tx_batch_id: UUID | None
    rule_entity_uid: UUID | None
    idempotency_key: str
    target_system: str
    target_model: str
    target_record_ref: str
    subtype_xmlid: str
    is_internal: bool
    recipient_partner_ids: list[int]
    email_to: str | None
    note_body_md: str
    attempt_count: int
    max_attempts: int


class CognitiveTraceEnvelope(_StrictModel):
    """Optional Module 04 Elephant/Goldfish reasoning annotations for DFSDT distillation."""

    context_snapshot: dict[str, Any] | None = None
    syntax_grounding: str | None = None
    error_analysis: str | None = None
    backtrack_decision: str | None = None
    verify_verdict: Literal["SUCCESS", "CHECK_REQUIRED"] | None = None


def _default_episode_id() -> str:
    return f"ep_{uuid4().hex[:16]}"


class DryRunRequest(_StrictModel):
    """Speculative or committed SAVEPOINT evaluation request."""

    tenant_id: str
    episode_id: str = Field(default_factory=_default_episode_id)
    attempt_index: int = Field(default=0, ge=0)
    tx_batch_id: UUID = Field(default_factory=uuid4)
    commit: bool = False
    domain_entities: list[DomainEntitySpec] = Field(default_factory=list)
    cypher_calls: list[CypherCallSpec] = Field(default_factory=list)
    ledger_entries: list[LedgerEntrySpec] = Field(default_factory=list)
    outbox_notes: list[OutboxNoteInput] = Field(default_factory=list)
    cognitive_trace: CognitiveTraceEnvelope | None = None


class DryRunResponse(_StrictModel):
    """Structured result of a SAVEPOINT dry-run or atomic commit."""

    valid: bool
    committed: bool
    episode_id: str
    attempt_index: int
    tx_batch_id: UUID
    inserted_entity_uids: list[UUID] = Field(default_factory=list)
    queued_outbox_ids: list[UUID] = Field(default_factory=list)
    gl_code: str | None = None
    explanation: dict[str, str] | None = None
    detail: dict[str, Any] | None = None
    latency_us: int


class DeclarativeRuleGuards(_StrictModel):
    """Closed Layer-2 Harness² thresholds + metadata in CandidateRuleSpec.rule_payload."""

    min_hours: Decimal | None = Field(default=None, ge=Decimal("0.00"))
    max_hours: Decimal | None = Field(default=None, ge=Decimal("0.00"))
    excluded_ci_tags: list[str] | None = None
    agreement_archetypes: list[Literal["AYCE", "PREPAID_BLOCK", "RETAINER", "TM"]] | None = None
    owner: str | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def _validate_hour_bounds(self) -> DeclarativeRuleGuards:
        if (
            self.min_hours is not None
            and self.max_hours is not None
            and self.max_hours < self.min_hours
        ):
            raise ValueError("max_hours must be >= min_hours")
        return self


def parse_declarative_rule_guards(rule_payload: Mapping[str, Any]) -> DeclarativeRuleGuards:
    """Validate CandidateRuleSpec.rule_payload against closed DeclarativeRuleGuards (zero exec)."""
    return DeclarativeRuleGuards.model_validate(dict(rule_payload))


class CandidateRuleSpec(_StrictModel):
    """Declarative rule specification with open rule_payload metadata for Modules 04-05."""

    rule_slug: str = Field(pattern=r"^[a-z0-9_]{3,64}$")
    schema_version: str = "1.0.0"
    valid_window: str = "[-infinity,infinity)"
    priority_levels: list[Literal["P1", "P2", "P3", "P4"]] | None = None
    escalation_tiers: list[Literal["L1", "L2", "L3"]] | None = None
    rate_tiers: list[str] | None = None
    required_ci_tags: list[str] | None = None
    external_source_models: list[str] | None = None
    target_bucket: SinkBucket
    target_realization_class: RealizationClass | None = None
    rate_multiplier: Decimal = Field(default=Decimal("1.00"), ge=Decimal("0.00"))
    provenance_entity_uid: UUID | None = None
    markdown_doc: str = ""
    rule_payload: dict[str, Any] = Field(default_factory=dict)


class ProbeCandidateBatch(_StrictModel):
    """Per-ticket candidate batch passed to graphlode_ops.probe_candidate_batches."""

    event_id: UUID
    agreement_id: UUID
    baseline_engineer_id: str
    baseline_prepaid_net_hours: Decimal = Decimal("0.00")
    legs: list[LedgerEntrySpec]


class ProbeRequest(_StrictModel):
    """50-ticket historical behavioral-contrast probe request."""

    tenant_id: str
    rule: CandidateRuleSpec
    sample_size: int = Field(default=50, ge=1, le=100)
    candidate_batches: list[ProbeCandidateBatch] | None = None


class TicketContrastItem(_StrictModel):
    """Per-ticket behavioral comparison between committed baseline and candidate rule."""

    event_id: UUID
    external_event_ref: str
    matched_rule: bool
    flipped: bool
    passed_constraints: bool
    gl_code: str | None = None
    baseline_buckets: list[str]
    candidate_buckets: list[str]
    delta_hard_cash: Decimal
    delta_salaried_hours: Decimal
    delta_goodwill_memo: Decimal


class BehavioralContrastReport(_StrictModel):
    """Aggregate diff report produced by BehavioralProbeRunner."""

    tenant_id: str
    rule_slug: str
    tickets_evaluated: int
    tickets_matched_count: int
    tickets_flipped_count: int
    candidate_constraint_failures_count: int
    previously_approved_broken: int
    delta_hard_cash: Decimal
    delta_salaried_hours: Decimal
    delta_goodwill_memo: Decimal
    items: list[TicketContrastItem] = Field(default_factory=list)
    latency_us: int


class RulePromoteRequest(_StrictModel):
    """Gated rule promotion request running the 50-ticket probe prior to commit."""

    tenant_id: str
    rule: CandidateRuleSpec
    sample_size: int = Field(default=50, ge=1, le=100)
    force_override_reason: str | None = None
    actor: str = "sdm"


class RulePromoteResponse(_StrictModel):
    """Outcome of a gated rule promotion attempt."""

    promoted: bool
    rule_entity_uid: UUID | None = None
    parent_entity_uid: UUID | None = None
    revision_sha256: str
    skill_md_path: str | None = None
    probe_report: BehavioralContrastReport


class UndoRequest(_StrictModel):
    """[60-Second Undo Last Rule] rollback request."""

    tenant_id: str
    rule_entity_uid: UUID | None = None
    rule_slug: str | None = None
    acting_engineer_id: str | None = None
    actor: str = "sdm"
    reason: str = "sdm_60s_undo"


class UndoResponse(_StrictModel):
    """Summary of an atomic rule/ledger/outbox Undo operation."""

    already_undone: bool
    undone_entity_uid: UUID
    restored_entity_uid: UUID | None
    rule_undo_receipt_uid: UUID
    reversed_tx_batch_ids: list[UUID]
    reversal_tx_batch_ids: list[UUID]
    cancelled_outbox_count: int
    retraction_outbox_ids: list[UUID]
    chain_valid: bool
    latency_us: int


class OutboxDrainRequest(_StrictModel):
    """Caller-driven per-tenant outbox drain request."""

    tenant_id: str
    limit: int = Field(default=25, ge=1, le=100)


class OutboxDrainResponse(_StrictModel):
    """Summary of a three-phase OutboxWorker drain batch."""

    tenant_id: str
    claimed_count: int
    dispatched_count: int
    dead_lettered_count: int
    retracted_race_count: int


class SandboxHealthResponse(_StrictModel):
    """Zero-SSH health response supporting both zero-tenant boot and tenant diagnostics."""

    status: Literal["ok", "degraded"]
    db_reachable: bool
    tenant_id: str | None = None
    pending_outbox_count: int = 0
    oldest_pending_age_seconds: float | None = None
    dead_letter_count: int = 0
    last_outbox_error: str | None = None
    active_rules_count: int = 0
    chain_valid: bool | None = None
    chain_checked_rows: int | None = None


class TrajectoryRecord(_StrictModel):
    """Lossless DFSDT episode attempt record persisted to per-tenant JSONL logs."""

    schema_version: str = "1.0"
    tenant_id: str
    episode_id: str
    attempt_index: int
    tx_batch_id: UUID
    recorded_at: datetime
    committed: bool
    passed: bool
    gl_code: str | None = None
    constraint_detail: dict[str, Any] | None = None
    action_payload: dict[str, Any]
    cognitive_trace: CognitiveTraceEnvelope | None = None
    latency_us: int
