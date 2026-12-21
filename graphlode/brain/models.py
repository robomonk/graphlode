"""Strict Pydantic v2 contracts for Graphlode v2.2.0 Sovereign Company Brain (`graphlode_brain`)."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from graphlode.db.tx import validate_access_scopes
from graphlode.sandbox.outbox import validate_tenant_slug

BrainRuleKind = Literal["MUTATION_GUARD", "ACCESS_GUARD", "WORKFLOW_GUARD"]
BrainRuleSeverity = Literal["BLOCK", "WARN", "WAIVER"]
BrainSourceKind = Literal["DOCUMENT_MINED", "EMPIRICAL_MINED", "HYBRID_RECONCILED"]
BrainApprovalStatus = Literal["DRAFT", "CUSTOMER_APPROVED", "CUSTOMER_REJECTED"]
BrainAutonomyTier = Literal["SHADOW_OBSERVE", "ASSISTED_APPROVAL", "BOUNDED_AUTO_EXECUTE"]
BrainSkillStatus = Literal["DRAFT", "CUSTOMER_APPROVED", "CUSTOMER_REJECTED", "SUPERSEDED"]
BrainSkillDecisionStatus = Literal["DRAFT", "CUSTOMER_APPROVED", "CUSTOMER_REJECTED"]
BrainSkillSourceKind = Literal["AUTO_SEEDED", "HARNESS2_EVOLVED", "OPERATOR_AUTHORED"]
BrainProcessType = Literal["STAGE_WORKFLOW", "HANDOFF_ROUTING", "APPROVAL_CHAIN"]
BrainClassificationStatus = Literal["AUTO_INFERRED", "CUSTOMER_CONFIRMED"]
BrainAccessTargetKind = Literal["NODE", "EVIDENCE_DOC"]
BrainConflictResolution = Literal["ENFORCE_PROSE", "ADOPT_EMPIRICAL", "CUSTOM_OVERRIDE"]
GatewayAction = Literal[
    "ALLOW",
    "RETRY",
    "FORCED_PRIVACY_REFUSAL",
    "FORCED_VERIFIED_VERDICT",
    "FORCED_HUMAN_ESCALATION",
]

MAX_BRAIN_INGEST_BYTES = 5 * 1024 * 1024
MAX_BRAIN_RPC_BYTES = 256 * 1024
MAX_BRAIN_NODES_PER_BATCH = 1000
MAX_BRAIN_EDGES_PER_BATCH = 2500
MAX_BRAIN_DOCS_PER_BATCH = 500
MAX_EVIDENCE_TITLE_BYTES = 2048
MAX_EVIDENCE_BODY_BYTES = 131072
MAX_DOMAIN_SKILL_SECTION_CHARS = 4000
MAX_ACTIVE_DOMAIN_SKILLS = 256

CANONICAL_LINE_ITEM_EDGES: tuple[str, ...] = (
    "QUOTES_PRODUCT",
    "ORDER_CONTAINS_PRODUCT",
    "HAS_LINE_ITEM",
    "ORDERS_PRODUCT",
)
CANONICAL_PARENT_LINK_EDGES: tuple[str, ...] = (
    "FOR_OPPORTUNITY",
    "WORK_EVENT_FOR_AGREEMENT",
    "UNDER_AGREEMENT",
)

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_RULE_OR_PROC_ID_RE = re.compile(r"^[a-z0-9_]{3,96}$")
_RULE_TAG_RE = re.compile(r"^[a-z0-9_]{2,48}$")
_ROUTE_KIND_RE = re.compile(r"^[a-z0-9_]{2,64}$")
_LORA_ADAPTER_ID_RE = re.compile(r"^[a-zA-Z0-9_./:-]{1,128}$")


def _normalize_optional_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Datetime value must be timezone-aware")
    return dt.astimezone(UTC)


def _validate_single_scope(scope: str) -> str:
    return validate_access_scopes((scope,))[0]


def compute_canonical_payload_sha256(payload: dict[str, Any]) -> str:
    """Compute canonical UTF-8 SHA-256 hex digest (strictly rejecting NaN/Infinity)."""
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False, default=str
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compute_brain_audit_hash_py(
    *,
    tenant_id: str,
    tenant_seq: int,
    event_type: str,
    actor: str,
    subject_id: str,
    verdict: str,
    payload_sha256: str,
    access_scope: str,
    created_at: datetime,
    prev_hash: str,
) -> str:
    """Exact Python parity mirror of SQL `graphlode_brain.compute_brain_audit_hash(...)`."""
    ts_utc = created_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    fields = (
        tenant_id,
        str(tenant_seq),
        event_type,
        actor,
        subject_id,
        verdict,
        payload_sha256,
        access_scope,
        ts_utc,
        prev_hash,
    )
    framed = ";".join(f"{len(f.encode('utf-8'))}:{f}" for f in fields)
    return hashlib.sha256(framed.encode("utf-8")).hexdigest()


def compute_policy_fingerprint(
    rules: Sequence[tuple[str, str, str, str, Any]],
    process_maps: Sequence[tuple[str, str, Any, Any, Any]] = (),
) -> str:
    """Compute deterministic SHA-256 fingerprint over active rules and process_maps."""
    normalized_rules = [
        {
            "rule_id": rid,
            "rule_kind": rkind,
            "rule_tag": rtag,
            "severity": sev,
            "ast_predicate": ast,
        }
        for rid, rkind, rtag, sev, ast in sorted(rules, key=lambda item: item[0])
    ]
    if not process_maps:
        encoded = json.dumps(
            normalized_rules, sort_keys=True, separators=(",", ":"), allow_nan=False, default=str
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()
    normalized_procs = [
        {
            "process_id": pid,
            "process_type": ptype,
            "stages": stages,
            "transitions": transitions,
            "model_config": mcfg,
        }
        for pid, ptype, stages, transitions, mcfg in sorted(process_maps, key=lambda item: item[0])
    ]
    encoded = json.dumps(
        {"rules": normalized_rules, "process_maps": normalized_procs},
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class _StrictBrainModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ScrubAttestation(_StrictBrainModel):
    """Sidecar / offline PII-scrubber attestation metadata attached to ingestion bundles."""

    scrubber_version: str = Field(min_length=1, max_length=64)
    scrubbed_at: datetime
    pii_fields_redacted: int = Field(default=0, ge=0)
    attestation_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("scrubbed_at")
    @classmethod
    def _check_scrubbed_at(cls, value: datetime) -> datetime:
        normalized = _normalize_optional_utc(value)
        assert normalized is not None
        return normalized


class BrainNodeIn(_StrictBrainModel):
    """Canonical Tier-1 graph node for `graphlode_brain.nodes`."""

    node_id: str = Field(min_length=1, max_length=256)
    node_type: str = Field(min_length=1, max_length=64)
    external_id: str = Field(min_length=1, max_length=256)
    display_name: str = Field(default="", max_length=512)
    attributes: dict[str, Any] = Field(default_factory=dict)
    source_system: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    access_scope: str = "org:default"

    @field_validator("node_id", "node_type", "external_id")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Identifier field must be non-empty")
        return cleaned

    @field_validator("access_scope")
    @classmethod
    def _check_scope(cls, value: str) -> str:
        return _validate_single_scope(value)


class BrainEdgeIn(_StrictBrainModel):
    """Canonical Tier-1 graph edge for `graphlode_brain.edges`."""

    edge_id: str = Field(min_length=1, max_length=256)
    src_node_id: str = Field(min_length=1, max_length=256)
    dst_node_id: str = Field(min_length=1, max_length=256)
    edge_type: str = Field(min_length=1, max_length=64)
    attributes: dict[str, Any] = Field(default_factory=dict)
    event_ts: datetime | None = None
    source_system: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    access_scope: str = "org:default"

    @field_validator("edge_id", "src_node_id", "dst_node_id", "edge_type")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Edge identifier field must be non-empty")
        return cleaned

    @field_validator("event_ts")
    @classmethod
    def _check_event_ts(cls, value: datetime | None) -> datetime | None:
        return _normalize_optional_utc(value)

    @field_validator("access_scope")
    @classmethod
    def _check_scope(cls, value: str) -> str:
        return _validate_single_scope(value)


def validate_evidence_id(evidence_id: str) -> str:
    """Validate Tier-2 evidence_id against path-traversal, backslash, and control-byte attacks."""
    cleaned = evidence_id.strip()
    if not cleaned or len(cleaned) > 256:
        raise ValueError("evidence_id must be 1..256 non-whitespace characters")
    if "\\" in cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(f"evidence_id {cleaned!r} contains prohibited control or backslash chars")
    if cleaned.startswith("/") or cleaned.endswith("/") or "//" in cleaned:
        raise ValueError(f"evidence_id {cleaned!r} contains leading, trailing, or duplicate '/'")
    if any(seg in {".", ".."} for seg in cleaned.split("/")):
        raise ValueError(f"evidence_id {cleaned!r} must not contain '.' or '..' traversal segments")
    return cleaned


class BrainEvidenceDocIn(_StrictBrainModel):
    """Canonical Tier-2 evidence document for `graphlode_brain.evidence_docs` (fail-closed)."""

    evidence_id: str = Field(min_length=1, max_length=256)
    source_system: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    doc_type: str = Field(min_length=1, max_length=64)
    external_id: str = Field(min_length=1, max_length=256)
    title: str = ""
    body_text: str = ""
    linked_node_id: str | None = Field(default=None, max_length=256)
    author: str | None = Field(default=None, max_length=256)
    doc_ts: datetime | None = None
    is_internal_only: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)
    access_scope: str = "org:default"

    @field_validator("evidence_id")
    @classmethod
    def _check_evidence_id(cls, value: str) -> str:
        return validate_evidence_id(value)

    @field_validator("doc_type", "external_id")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Evidence document identifier must be non-empty")
        return cleaned

    @field_validator("linked_node_id", "author")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("title")
    @classmethod
    def _check_title_bytes(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_EVIDENCE_TITLE_BYTES:
            raise ValueError(f"title exceeds {MAX_EVIDENCE_TITLE_BYTES} UTF-8 bytes")
        return value

    @field_validator("body_text")
    @classmethod
    def _check_body_bytes(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_EVIDENCE_BODY_BYTES:
            raise ValueError(f"body_text exceeds {MAX_EVIDENCE_BODY_BYTES} UTF-8 bytes")
        return value

    @field_validator("doc_ts")
    @classmethod
    def _check_doc_ts(cls, value: datetime | None) -> datetime | None:
        return _normalize_optional_utc(value)

    @field_validator("access_scope")
    @classmethod
    def _check_scope(cls, value: str) -> str:
        return _validate_single_scope(value)


class CanonicalBrainIngestionBundle(_StrictBrainModel):
    """Normalized Two-Tier Hybrid Graph ingestion batch accepted by `/rpc/v1/brain/ingest`."""

    tenant_id: str
    source_system: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    scrub_attestation: ScrubAttestation | None = None
    nodes: list[BrainNodeIn] = Field(default_factory=list, max_length=MAX_BRAIN_NODES_PER_BATCH)
    edges: list[BrainEdgeIn] = Field(default_factory=list, max_length=MAX_BRAIN_EDGES_PER_BATCH)
    evidence_docs: list[BrainEvidenceDocIn] = Field(
        default_factory=list, max_length=MAX_BRAIN_DOCS_PER_BATCH
    )

    @field_validator("tenant_id")
    @classmethod
    def _check_tenant_id(cls, value: str) -> str:
        return validate_tenant_slug(value)


class BrainIngestResponse(_StrictBrainModel):
    """Response from `POST /rpc/v1/brain/ingest` (`audit_seq` is per-tenant `tenant_seq`)."""

    tenant_id: str
    nodes_upserted: int
    edges_upserted: int
    docs_upserted: int
    audit_seq: int
    entry_hash: str


class BrainViolationItem(_StrictBrainModel):
    """Single deterministic rule violation or warning emitted by `sp_verify_*`."""

    rule_id: str
    rule_kind: str
    rule_tag: str
    source_doc_id: str | None = None
    severity: str
    violation_code: str
    detail: dict[str, Any] | str = Field(default_factory=dict)


class BrainTraceTags(_StrictBrainModel):
    """Multi-level SOP & handoff trace tags emitted for student distillation and certification."""

    rule_tags: list[str] = Field(default_factory=list)
    violation_codes: list[str] = Field(default_factory=list)
    sop_levels: list[str] = Field(default_factory=list)
    process_id: str | None = None
    policy_fingerprint_sha256: str = ""
    waiver_evidence_id: str | None = None
    tool_name: str = "brain_verify_and_commit"
    user_query: str | None = None


class BrainVerifyRequest(_StrictBrainModel):
    """Request for `POST /rpc/v1/brain/verify` (RLS access_scopes bound server-side)."""

    tenant_id: str
    payload: dict[str, Any]
    waiver_evidence_id: str | None = Field(default=None, max_length=256)
    rule_tags: list[str] | None = Field(default=None, max_length=64)
    include_draft: bool = False
    episode_id: str | None = Field(default=None, max_length=128)
    attempt_index: int = Field(default=0, ge=0, le=1000)
    record_trace: bool = False
    user_query: str | None = Field(default=None, max_length=1000)

    @field_validator("tenant_id")
    @classmethod
    def _check_tenant_id(cls, value: str) -> str:
        return validate_tenant_slug(value)

    @field_validator("rule_tags")
    @classmethod
    def _check_rule_tags(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned: list[str] = []
        for tag in value:
            t = tag.strip()
            if not _RULE_TAG_RE.fullmatch(t):
                raise ValueError(f"Invalid rule_tag: {tag!r}")
            cleaned.append(t)
        return cleaned


class BrainVerifyResponse(_StrictBrainModel):
    """Response from `POST /rpc/v1/brain/verify`."""

    allowed: bool
    violations: list[BrainViolationItem] = Field(default_factory=list)
    warnings: list[BrainViolationItem] = Field(default_factory=list)
    policy_fingerprint_sha256: str
    latency_ms: float
    trace_tags: BrainTraceTags | None = None


class BrainAccessCheckRequest(_StrictBrainModel):
    """Request for `POST /rpc/v1/brain/access_check` (RLS access_scopes bound server-side)."""

    tenant_id: str
    requester_role: str = Field(min_length=1, max_length=64)
    requester_contact: str = Field(default="", max_length=256)
    target_kind: BrainAccessTargetKind
    target_id: str = Field(min_length=1, max_length=256)
    include_draft: bool = False

    @field_validator("tenant_id")
    @classmethod
    def _check_tenant_id(cls, value: str) -> str:
        return validate_tenant_slug(value)

    @field_validator("requester_role", "target_id")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must be non-empty")
        return cleaned


class BrainAccessCheckResponse(_StrictBrainModel):
    """Response from `POST /rpc/v1/brain/access_check`."""

    allowed: bool
    violations: list[BrainViolationItem] = Field(default_factory=list)
    policy_fingerprint_sha256: str
    latency_ms: float


class BrainRetrieveRequest(_StrictBrainModel):
    """Request for `POST /rpc/v1/brain/retrieve` (fail-closed default role EXTERNAL_CUSTOMER)."""

    tenant_id: str
    query: str = Field(min_length=1, max_length=512)
    requester_role: str = Field(default="EXTERNAL_CUSTOMER", min_length=1, max_length=64)
    doc_types: list[str] | None = Field(default=None, max_length=32)
    limit: int = Field(default=10, ge=1, le=50)

    @field_validator("tenant_id")
    @classmethod
    def _check_tenant_id(cls, value: str) -> str:
        return validate_tenant_slug(value)

    @field_validator("query", "requester_role")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must be non-empty")
        return cleaned


class BrainEvidenceHit(_StrictBrainModel):
    """Prompt-injection-escaped evidence search hit returned by `/rpc/v1/brain/retrieve`."""

    evidence_id: str
    doc_type: str
    external_id: str
    title: str
    excerpt: str
    linked_node_id: str | None = None
    is_internal_only: bool
    classification_status: BrainClassificationStatus
    rank: float
    metadata: dict[str, Any] = Field(default_factory=dict)


class BrainRetrieveResponse(_StrictBrainModel):
    """Response from `POST /rpc/v1/brain/retrieve`."""

    tenant_id: str
    requester_role: str
    hits: list[BrainEvidenceHit] = Field(default_factory=list)
    latency_ms: float


class RuleDecisionRequest(_StrictBrainModel):
    """Screen D Workbench sign-off payload for `POST .../brain/rules/{rule_id}/decision`."""

    decision: BrainApprovalStatus
    conflict_resolution: BrainConflictResolution | None = None
    custom_ast_predicate: dict[str, Any] | None = None
    note: str = Field(default="", max_length=512)


class BrainMineBacktestRequest(_StrictBrainModel):
    """Strict Screen D payload for `POST .../brain/mine_and_backtest` (forbids extra keys)."""

    run_backtest: StrictBool = True


class ProcessDecisionRequest(_StrictBrainModel):
    """Screen D Workbench sign-off payload for `POST .../brain/processes/{process_id}/decision`."""

    decision: BrainApprovalStatus
    contradiction_resolutions: dict[str, str] = Field(default_factory=dict)
    note: str = Field(default="", max_length=512)

    @field_validator("contradiction_resolutions")
    @classmethod
    def _validate_resolutions(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 64:
            raise ValueError("contradiction_resolutions exceeds max 64 entries")
        cleaned: dict[str, str] = {}
        for k, v in value.items():
            ck = k.strip()
            cv = v.strip()
            if not ck or len(ck) > 128 or not cv or len(cv) > 128:
                raise ValueError("contradiction_resolutions keys and values must be 1..128 chars")
            cleaned[ck] = cv
        return cleaned


class DocClassificationRequest(_StrictBrainModel):
    """Screen D Workbench payload for confirming document confidentiality."""

    evidence_id: str | None = Field(default=None, max_length=256)
    is_internal_only: StrictBool
    note: str = Field(default="", max_length=512)

    @field_validator("evidence_id")
    @classmethod
    def _validate_opt_evidence_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_evidence_id(value)


class BrainBacktestSummary(_StrictBrainModel):
    """Rolled-back historical SAVEPOINT backtest statistics for a single mined rule."""

    records_probed: int = 0
    violations_flagged: int = 0
    violation_rate_pct: float = 0.0
    approved_or_accepted_flagged: int = 0
    waiver_linked_count: int = 0
    drift_warning: bool = False
    savepoint_p50_ms: float = 0.0
    savepoint_p95_ms: float = 0.0
    sample_violations: list[dict[str, Any]] = Field(default_factory=list)


class BrainRuleRecord(_StrictBrainModel):
    """Hydrated `graphlode_brain.mined_rules` row."""

    tenant_id: str
    rule_id: str
    rule_kind: BrainRuleKind
    rule_tag: str
    rule_title: str
    plain_english: str
    severity: BrainRuleSeverity
    ast_predicate: dict[str, Any]
    source_kind: BrainSourceKind
    source_doc_id: str | None = None
    evidence_refs: list[dict[str, Any]] = Field(default_factory=list)
    prose_vs_data_conflict: dict[str, Any] | None = None
    backtest_summary: dict[str, Any] = Field(default_factory=dict)
    access_scope: str = "org:default"
    status: BrainApprovalStatus
    approved_by: str | None = None
    approved_at: datetime | None = None


class BrainProcessMapRecord(_StrictBrainModel):
    """Hydrated `graphlode_brain.process_maps` row (`model_config_data` maps SQL `model_config`)."""

    tenant_id: str
    process_id: str
    process_name: str
    process_type: BrainProcessType
    plain_english: str
    stages: list[dict[str, Any]] = Field(default_factory=list)
    transitions: list[dict[str, Any]] = Field(default_factory=list)
    model_config_data: dict[str, Any] = Field(default_factory=dict)
    anomalies: list[dict[str, Any]] = Field(default_factory=list)
    empirical_support: int = 0
    anomalies_detected: int = 0
    access_scope: str = "org:default"
    status: BrainApprovalStatus
    approved_by: str | None = None
    approved_at: datetime | None = None


class BrainEvidenceDocSummary(_StrictBrainModel):
    """Summary of an `evidence_docs` row for Screen D confidentiality management."""

    evidence_id: str
    source_system: str
    doc_type: str
    external_id: str
    title: str
    linked_node_id: str | None = None
    is_internal_only: bool
    classification_status: BrainClassificationStatus
    access_scope: str = "org:default"


class BrainKpiSnapshot(_StrictBrainModel):
    """Top-level KPI summary for Screen D Customer Validation Workbench."""

    tenant_id: str
    nodes_count: int
    edges_count: int
    evidence_docs_count: int
    public_confirmed_docs_count: int
    draft_rules_count: int
    approved_rules_count: int
    rejected_rules_count: int
    unresolved_conflicts_count: int
    draft_processes_count: int
    approved_processes_count: int
    draft_skills_count: int = 0
    approved_skills_count: int = 0
    savepoint_p50_ms: float | None = None
    savepoint_p95_ms: float | None = None
    audit_chain_valid: bool
    audit_tail_checked_rows: int


class BrainAuditVerifyResult(_StrictBrainModel):
    """Result of `verify_brain_audit_chain` / `verify_brain_audit_chain_tail`."""

    valid: bool
    checked_rows: int
    first_broken_seq: int | None = None
    expected_hash: str | None = None
    actual_hash: str | None = None


class BrainMineAndBacktestResult(_StrictBrainModel):
    """Summary returned after mining Two-Tier Hybrid Graph + historical SAVEPOINT backtest."""

    tenant_id: str
    rules_upserted: int
    rules_preserved_reviewed: int
    processes_upserted: int
    processes_preserved_reviewed: int
    prose_vs_data_conflicts: int
    field_contradictions_detected: int
    records_backtested: int
    savepoint_p50_ms: float
    savepoint_p95_ms: float
    audit_seq: int
    entry_hash: str
    wall_ms: float
    skills_seeded: int = 0


class DomainSkillIn(_StrictBrainModel):
    """Structured 4-section whole-company domain skill candidate (`<= 4,000` chars)."""

    skill_id: str
    skill_title: str = Field(min_length=1, max_length=256)
    domain_summary: str = Field(default="", max_length=1024)
    evolution_round: int = Field(default=0, ge=0)
    parent_sha256: str = Field(default="0" * 64, pattern=r"^[0-9a-f]{64}$")
    is_external_safe: bool = False
    autonomy_tier: BrainAutonomyTier = "ASSISTED_APPROVAL"
    lora_adapter_id: str | None = None
    operating_sop: str = Field(min_length=1, max_length=MAX_DOMAIN_SKILL_SECTION_CHARS)
    context_tool_playbook: str = Field(min_length=1, max_length=MAX_DOMAIN_SKILL_SECTION_CHARS)
    common_pitfalls: str = Field(min_length=1, max_length=MAX_DOMAIN_SKILL_SECTION_CHARS)
    validator_checklist: str = Field(min_length=1, max_length=MAX_DOMAIN_SKILL_SECTION_CHARS)
    trigger_config: dict[str, Any] = Field(default_factory=dict)
    evidence_refs: list[dict[str, Any]] = Field(default_factory=list)
    probe_summary: dict[str, Any] = Field(default_factory=dict)
    source_kind: BrainSkillSourceKind = "AUTO_SEEDED"
    access_scope: str = "org:default"

    @field_validator("skill_id")
    @classmethod
    def _check_skill_id(cls, value: str) -> str:
        return validate_rule_or_process_id(value)

    @field_validator("skill_title")
    @classmethod
    def _check_skill_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or len(cleaned) > 256:
            raise ValueError("skill_title must be 1..256 non-whitespace characters")
        return cleaned

    @field_validator(
        "operating_sop",
        "context_tool_playbook",
        "common_pitfalls",
        "validator_checklist",
    )
    @classmethod
    def _check_nonempty_section(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Domain skill section must be non-empty")
        return value

    @field_validator("lora_adapter_id")
    @classmethod
    def _check_lora_adapter_id(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return validate_lora_adapter_id(value)

    @field_validator("access_scope")
    @classmethod
    def _check_scope(cls, value: str) -> str:
        return _validate_single_scope(value)

    @model_validator(mode="after")
    def _check_combined_section_budget(self) -> DomainSkillIn:
        total_chars = (
            len(self.operating_sop)
            + len(self.context_tool_playbook)
            + len(self.common_pitfalls)
            + len(self.validator_checklist)
        )
        if total_chars > MAX_DOMAIN_SKILL_SECTION_CHARS:
            raise ValueError(
                f"Combined 4-section length ({total_chars}) exceeds "
                f"{MAX_DOMAIN_SKILL_SECTION_CHARS} character ceiling"
            )
        return self


def compute_skill_content_sha256(skill: DomainSkillIn) -> str:
    """Compute canonical SHA-256 over a domain skill's 4 sections, safety flag & triggers."""
    return compute_canonical_payload_sha256(
        {
            "skill_id": skill.skill_id,
            "is_external_safe": skill.is_external_safe,
            "operating_sop": skill.operating_sop,
            "context_tool_playbook": skill.context_tool_playbook,
            "common_pitfalls": skill.common_pitfalls,
            "validator_checklist": skill.validator_checklist,
            "trigger_config": skill.trigger_config,
        }
    )


class DomainSkillRecord(_StrictBrainModel):
    """Hydrated `graphlode_brain.domain_skills` row with policy drift & worker/validator views."""

    tenant_id: str
    skill_id: str
    version: int = Field(default=1, ge=1)
    skill_title: str
    domain_summary: str = ""
    evolution_round: int = 0
    parent_sha256: str
    content_sha256: str
    policy_fingerprint_sha256: str
    policy_drift_detected: bool = False
    is_external_safe: bool = False
    autonomy_tier: BrainAutonomyTier = "ASSISTED_APPROVAL"
    lora_adapter_id: str | None = None
    operating_sop: str
    context_tool_playbook: str
    common_pitfalls: str
    validator_checklist: str
    trigger_config: dict[str, Any] = Field(default_factory=dict)
    evidence_refs: list[dict[str, Any]] = Field(default_factory=list)
    probe_summary: dict[str, Any] = Field(default_factory=dict)
    source_kind: BrainSkillSourceKind = "AUTO_SEEDED"
    access_scope: str = "org:default"
    status: BrainSkillStatus = "DRAFT"
    approved_by: str | None = None
    approved_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def render_worker_markdown(self) -> str:
        """Render Sections 1..3 as a compact, byte-stable prefix for vLLM prefix caching."""
        return (
            f"## Domain Skill: {self.skill_title} (`{self.skill_id}` v{self.version})\n"
            f"### 1. Operating SOP\n{self.operating_sop.strip()}\n\n"
            f"### 2. Context & Tool Playbook\n{self.context_tool_playbook.strip()}\n\n"
            f"### 3. Common Pitfalls\n{self.common_pitfalls.strip()}\n"
        )

    def render_validator_markdown(self) -> str:
        """Render Section 4 validator checklist (used only when `enable_handoff_validator=True`)."""
        return (
            f"## Validator Checklist: {self.skill_title} (`{self.skill_id}` v{self.version})\n"
            f"{self.validator_checklist.strip()}\n"
        )


class SkillUpsertRequest(_StrictBrainModel):
    """Payload for `POST /rpc/v1/brain/skills/upsert` and Screen D `.../brain/skills/upsert`."""

    tenant_id: str | None = None
    skill: DomainSkillIn
    actor: str = Field(default="internal_rpc", min_length=1, max_length=128)
    policy_fingerprint_sha256: str | None = None
    note: str = Field(default="", max_length=512)

    @field_validator("tenant_id")
    @classmethod
    def _check_opt_tenant_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_tenant_slug(value)

    @field_validator("actor")
    @classmethod
    def _check_actor(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("actor must be non-empty")
        return cleaned

    @field_validator("policy_fingerprint_sha256")
    @classmethod
    def _check_opt_fp(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not _SHA256_HEX_RE.fullmatch(cleaned):
            raise ValueError("policy_fingerprint_sha256 must be a 64-character hex SHA-256")
        return cleaned


class BrainSkillUpsertResponse(_StrictBrainModel):
    """Audited response returned after staging or updating a `DRAFT` domain skill version."""

    skill: DomainSkillRecord
    audit_seq: int | None = None
    entry_hash: str | None = None


class SkillDecisionRequest(_StrictBrainModel):
    """Screen D Workbench sign-off payload for `POST .../brain/skills/{skill_id}/decision`."""

    decision: BrainSkillDecisionStatus
    version: int | None = Field(default=None, ge=1)
    autonomy_tier: BrainAutonomyTier | None = None
    lora_adapter_id: str | None = None
    note: str = Field(default="", max_length=512)

    @field_validator("lora_adapter_id")
    @classmethod
    def _check_lora_adapter_id(cls, value: str | None) -> str | None:
        if value == "":
            return ""
        return validate_lora_adapter_id(value)


class BrainSkillDecisionResponse(_StrictBrainModel):
    """Audited response returned after approving/rejecting/resetting a domain skill on Screen D."""

    skill: DomainSkillRecord
    audit_seq: int
    entry_hash: str


class BrainWorkbenchStateResponse(_StrictBrainModel):
    """Complete Screen D Customer Validation Workbench snapshot for a single tenant."""

    tenant_id: str
    kpis: BrainKpiSnapshot
    policy_fingerprint_sha256: str = ""
    rules: list[BrainRuleRecord] = Field(default_factory=list)
    processes: list[BrainProcessMapRecord] = Field(default_factory=list)
    evidence_docs: list[BrainEvidenceDocSummary] = Field(default_factory=list)
    domain_skills: list[DomainSkillRecord] = Field(default_factory=list)
    superseded_domain_skills: list[DomainSkillRecord] = Field(default_factory=list)


class BrainRuleDecisionResponse(_StrictBrainModel):
    """Audited response returned after approving/rejecting/editing a mined rule on Screen D."""

    rule: BrainRuleRecord
    audit_seq: int
    entry_hash: str


class BrainProcessDecisionResponse(_StrictBrainModel):
    """Audited response returned after approving/rejecting a mined process map on Screen D."""

    process: BrainProcessMapRecord
    audit_seq: int
    entry_hash: str


class BrainDocClassificationResponse(_StrictBrainModel):
    """Audited response returned after confirming Public vs. Internal-Only doc classification."""

    tenant_id: str
    evidence_id: str
    is_internal_only: bool
    classification_status: BrainClassificationStatus = "CUSTOMER_CONFIRMED"
    audit_seq: int
    entry_hash: str


class BrainMineRpcRequest(_StrictBrainModel):
    """Request for `POST /rpc/v1/brain/mine_and_backtest` (internal RPC token)."""

    tenant_id: str
    run_backtest: StrictBool = True

    @field_validator("tenant_id")
    @classmethod
    def _check_tenant_id(cls, value: str) -> str:
        return validate_tenant_slug(value)


class BrainRouteRequest(_StrictBrainModel):
    """Request for `POST /rpc/v1/brain/route` executing mined Level-3 process maps."""

    tenant_id: str
    route_kind: str
    process_id: str | None = Field(default=None, max_length=96)
    subject_ref: str | None = Field(default=None, max_length=256)
    node_type: str | None = Field(default=None, max_length=64)
    attributes: dict[str, Any] = Field(default_factory=dict)
    # stage fields
    recorded_stage: str | None = Field(default=None, max_length=128)
    task_subjects: list[str] = Field(default_factory=list, max_length=64)
    margin_threshold: float = Field(default=1.5, ge=0.0, le=100.0)
    # lead fields
    region: str | None = Field(default=None, max_length=32)
    # case / open-domain fields
    query: str | None = Field(default=None, max_length=2000)
    issue_id: str | None = Field(default=None, max_length=128)
    product_id: str | None = Field(default=None, max_length=128)
    include_draft: bool = False

    @field_validator("tenant_id")
    @classmethod
    def _check_tenant_id(cls, value: str) -> str:
        return validate_tenant_slug(value)

    @field_validator("route_kind")
    @classmethod
    def _check_route_kind(cls, value: str) -> str:
        return validate_route_kind(value)

    @field_validator("process_id")
    @classmethod
    def _check_process_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        return validate_rule_or_process_id(cleaned)

    @field_validator("subject_ref", "node_type")
    @classmethod
    def _check_opt_clean_str(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
            raise ValueError("Control characters are not permitted in routing identifiers")
        return cleaned or None


class BrainRouteResponse(_StrictBrainModel):
    """Deterministic routing or stage-rectification verdict from mined process maps."""

    tenant_id: str
    route_kind: str
    process_id: str
    recommended_value: str | None = None
    recorded_stage: str | None = None
    inferred_stage: str | None = None
    candidates: list[str] = Field(default_factory=list)
    mismatch: bool = False
    log_odds_margin: float | None = None
    caveats: list[str] = Field(default_factory=list)
    workflow_warnings: list[BrainViolationItem] = Field(default_factory=list)
    trace_tags: BrainTraceTags
    route_token: str = Field(min_length=12, max_length=4096)
    route_token_expires_at: datetime
    latency_ms: float

    @field_validator("route_kind")
    @classmethod
    def _check_resp_route_kind(cls, value: str) -> str:
        return validate_route_kind(value)

    @field_validator("route_token_expires_at")
    @classmethod
    def _check_expires_at(cls, value: datetime) -> datetime:
        normalized = _normalize_optional_utc(value)
        assert normalized is not None
        return normalized


class BrainWaiverEvidenceCandidate(_StrictBrainModel):
    """Unstructured Tier-2 email/call/note excerpt surfaced for human exception review."""

    evidence_id: str
    doc_type: str
    external_id: str
    title: str
    matched_terms: list[str] = Field(default_factory=list)
    excerpt: str
    author_is_internal_staff: bool = False
    doc_ts: str | None = None


class BrainCallerContext(_StrictBrainModel):
    """Caller identity & external/internal trust context for Company Brain HardGateway checks."""

    caller_is_external: StrictBool = False
    caller_node_id: str | None = Field(default=None, max_length=256)
    caller_external_id: str | None = Field(default=None, max_length=256)
    caller_display_name: str | None = Field(default=None, max_length=512)
    caller_account_id: str | None = Field(default=None, max_length=256)

    @field_validator(
        "caller_node_id",
        "caller_external_id",
        "caller_display_name",
        "caller_account_id",
    )
    @classmethod
    def _strip_optional_caller_field(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
            raise ValueError("Control characters are not permitted in BrainCallerContext")
        return cleaned or None


class BrainRecommendRequest(_StrictBrainModel):
    """Request for `POST /rpc/v1/brain/recommend` (governed Company Brain recommendation loop)."""

    tenant_id: str
    query: str = Field(min_length=1, max_length=2000)
    proposed_payload: dict[str, Any] = Field(default_factory=dict)
    requester_role: str = Field(default="INTERNAL_STAFF", min_length=1, max_length=64)
    entity_node_id: str | None = Field(default=None, max_length=256)
    waiver_evidence_id: str | None = Field(default=None, max_length=256)
    rule_tags: list[str] | None = Field(default=None, max_length=64)
    include_draft: bool = False
    episode_id: str | None = Field(default=None, max_length=128)
    attempt_index: int = Field(default=0, ge=0, le=1000)
    record_trace: bool = True
    caller_context: BrainCallerContext = Field(default_factory=BrainCallerContext)
    route_kind: str | None = Field(default=None, max_length=64)
    process_id: str | None = Field(default=None, max_length=96)
    subject_ref: str | None = Field(default=None, max_length=256)
    route_token: str | None = Field(default=None, max_length=4096)
    require_route_token: bool = False
    enable_hard_gateway: StrictBool = True
    max_gateway_retries: int = Field(default=1, ge=0, le=2)
    enable_handoff_validator: bool = False
    skill_id: str | None = Field(default=None, max_length=96)

    @field_validator("tenant_id")
    @classmethod
    def _check_tenant_id(cls, value: str) -> str:
        return validate_tenant_slug(value)

    @field_validator("query", "requester_role")
    @classmethod
    def _check_non_empty_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must be non-empty")
        return cleaned

    @field_validator("route_kind")
    @classmethod
    def _check_opt_route_kind(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        return validate_route_kind(cleaned)

    @field_validator("process_id", "skill_id")
    @classmethod
    def _check_opt_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        return validate_rule_or_process_id(cleaned)

    @field_validator("subject_ref")
    @classmethod
    def _check_opt_subject_ref(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
            raise ValueError("Control characters are not permitted in subject_ref")
        return cleaned or None

    @field_validator("rule_tags")
    @classmethod
    def _check_opt_rule_tags(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned: list[str] = []
        for tag in value:
            t = tag.strip()
            if not _RULE_TAG_RE.fullmatch(t):
                raise ValueError(f"Invalid rule_tag: {tag!r}")
            cleaned.append(t)
        return cleaned


class BrainRecommendResponse(_StrictBrainModel):
    """Decoupled worker-facing recommendation (zero `<think>` leaks) + SAVEPOINT + HardGateway."""

    tenant_id: str
    episode_id: str
    attempt_index: int
    allowed: bool
    recommendation_text: str
    violations: list[BrainViolationItem] = Field(default_factory=list)
    warnings: list[BrainViolationItem] = Field(default_factory=list)
    evidence_hits: list[BrainEvidenceHit] = Field(default_factory=list)
    waiver_candidates: list[BrainWaiverEvidenceCandidate] = Field(default_factory=list)
    policy_fingerprint_sha256: str
    trace_tags: BrainTraceTags
    used_llm: bool = False
    dispatched_skill_id: str | None = None
    dispatched_skill_version: int | None = None
    dispatched_skill_sha256: str | None = None
    autonomy_tier: BrainAutonomyTier = "ASSISTED_APPROVAL"
    active_model_id: str = "deterministic_savepoint"
    model_only_output: str = ""
    model_only_passed_gateway: bool = True
    gateway_action: GatewayAction = "ALLOW"
    gateway_reason_code: str = "OK"
    gateway_retries_used: int = Field(default=0, ge=0)
    gateway_retry_count: int = Field(default=0, ge=0)
    policy_drift_detected: bool = False
    validator_verdict: str | None = None
    latency_ms: float

    @model_validator(mode="before")
    @classmethod
    def _sync_gateway_retry_fields(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        has_used = "gateway_retries_used" in data and data["gateway_retries_used"] is not None
        has_cnt = "gateway_retry_count" in data and data["gateway_retry_count"] is not None
        if has_used and has_cnt:
            if data["gateway_retries_used"] != data["gateway_retry_count"]:
                raise ValueError(
                    "gateway_retries_used and gateway_retry_count must match when both are set"
                )
            return data
        if has_used and not has_cnt:
            return {**data, "gateway_retry_count": data["gateway_retries_used"]}
        if has_cnt and not has_used:
            return {**data, "gateway_retries_used": data["gateway_retry_count"]}
        return data


class BrainGatewayCheckRequest(_StrictBrainModel):
    """Request for standalone `POST /rpc/v1/brain/gateway_check` policy & egress firewall."""

    tenant_id: str
    query: str = Field(default="", max_length=2000)
    proposed_output: str = Field(max_length=32768)
    candidate_payload: dict[str, Any] = Field(default_factory=dict)
    caller_context: BrainCallerContext = Field(default_factory=BrainCallerContext)
    requester_role: str | None = Field(default=None, max_length=64)
    route_kind: str | None = Field(default=None, max_length=64)
    process_id: str | None = Field(default=None, max_length=96)
    subject_ref: str | None = Field(default=None, max_length=256)
    route_token: str | None = Field(default=None, max_length=4096)
    require_route_token: bool = False
    waiver_evidence_id: str | None = Field(default=None, max_length=256)
    rule_tags: list[str] | None = Field(default=None, max_length=64)
    include_draft: bool = False

    @field_validator("tenant_id")
    @classmethod
    def _check_tenant_id(cls, value: str) -> str:
        return validate_tenant_slug(value)

    @field_validator("route_kind")
    @classmethod
    def _check_opt_route_kind(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        return validate_route_kind(cleaned)

    @field_validator("process_id")
    @classmethod
    def _check_opt_process_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        return validate_rule_or_process_id(cleaned)

    @field_validator("subject_ref")
    @classmethod
    def _check_opt_subject_ref(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
            raise ValueError("Control characters are not permitted in subject_ref")
        return cleaned or None

    @field_validator("rule_tags")
    @classmethod
    def _check_opt_rule_tags(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned: list[str] = []
        for tag in value:
            t = tag.strip()
            if not _RULE_TAG_RE.fullmatch(t):
                raise ValueError(f"Invalid rule_tag: {tag!r}")
            cleaned.append(t)
        return cleaned


class BrainGatewayCheckResponse(_StrictBrainModel):
    """Dual `model_only` + `system_corrected` firewall response from `/gateway_check`."""

    tenant_id: str
    passed: bool
    gateway_action: GatewayAction
    gateway_reason_code: str
    model_only_output: str
    model_only_passed_gateway: bool
    final_output: str
    savepoint_allowed: bool
    matched_entities: list[str] = Field(default_factory=list)
    violations: list[BrainViolationItem] = Field(default_factory=list)
    warnings: list[BrainViolationItem] = Field(default_factory=list)
    policy_fingerprint_sha256: str
    latency_ms: float


class BrainHumanCorrectionRequest(_StrictBrainModel):
    """Operator-verified human correction payload for Slow-Loop Trajectory Factory capture."""

    tenant_id: str | None = None
    query: str = Field(min_length=1, max_length=2000)
    corrected_response: str = Field(min_length=1, max_length=32768)
    corrected_payload: dict[str, Any] = Field(default_factory=dict)
    source_episode_id: str | None = Field(default=None, max_length=128)
    episode_id: str | None = Field(default=None, max_length=128)
    skill_id: str | None = Field(default=None, max_length=96)
    was_false_hold: StrictBool = False
    caller_context: BrainCallerContext = Field(default_factory=BrainCallerContext)
    requester_role: str = Field(default="INTERNAL_STAFF", min_length=1, max_length=64)
    route_kind: str | None = Field(default=None, max_length=64)
    process_id: str | None = Field(default=None, max_length=96)
    subject_ref: str | None = Field(default=None, max_length=256)
    route_token: str | None = Field(default=None, max_length=4096)
    require_route_token: bool = False
    waiver_evidence_id: str | None = Field(default=None, max_length=256)
    rule_tags: list[str] | None = Field(default=None, max_length=64)
    evidence_refs: list[dict[str, Any]] = Field(default_factory=list, max_length=32)
    rationale: str = Field(default="", max_length=2000)
    note: str = Field(default="", max_length=512)
    include_draft: bool = False

    @field_validator("tenant_id")
    @classmethod
    def _check_opt_tenant_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_tenant_slug(value)

    @field_validator("query", "corrected_response", "requester_role")
    @classmethod
    def _check_required_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must be non-empty")
        return cleaned

    @field_validator("route_kind")
    @classmethod
    def _check_opt_route_kind(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        return validate_route_kind(cleaned)

    @field_validator("process_id", "skill_id")
    @classmethod
    def _check_opt_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        return validate_rule_or_process_id(cleaned)

    @field_validator("waiver_evidence_id")
    @classmethod
    def _check_opt_waiver_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        return validate_evidence_id(cleaned)

    @field_validator("subject_ref", "source_episode_id", "episode_id")
    @classmethod
    def _check_opt_clean_token(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
            raise ValueError("Control characters are not permitted in identifiers")
        return cleaned or None

    @field_validator("rule_tags")
    @classmethod
    def _check_opt_rule_tags(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned: list[str] = []
        for tag in value:
            t = tag.strip()
            if not _RULE_TAG_RE.fullmatch(t):
                raise ValueError(f"Invalid rule_tag: {tag!r}")
            cleaned.append(t)
        return cleaned


class BrainHumanCorrectionResponse(_StrictBrainModel):
    """Audited receipt after persisting a verified `HUMAN_CORRECTION` trajectory & audit row."""

    tenant_id: str
    episode_id: str
    source_episode_id: str | None = None
    skill_id: str | None = None
    origin: Literal["HUMAN_CORRECTION"] = "HUMAN_CORRECTION"
    was_false_hold: bool
    passed: bool = True
    committed: bool = True
    gateway_action: GatewayAction = "ALLOW"
    policy_fingerprint_sha256: str
    trace_tags: BrainTraceTags
    audit_seq: int
    entry_hash: str
    latency_ms: float


def validate_rule_or_process_id(identifier: str) -> str:
    """Validate SQL regex `^[a-z0-9_]{3,96}$` for rule_id / process_id / skill_id."""
    cleaned = identifier.strip()
    if not _RULE_OR_PROC_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid rule/process/skill identifier: {identifier!r}")
    return cleaned


def validate_route_kind(route_kind: str) -> str:
    """Validate open-domain `route_kind` slug (`^[a-z0-9_]{2,64}$`)."""
    cleaned = route_kind.strip()
    if not _ROUTE_KIND_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid route_kind slug: {route_kind!r}")
    return cleaned


def validate_lora_adapter_id(adapter_id: str | None) -> str | None:
    """Validate optional Multi-LoRA adapter identifier (`^[a-zA-Z0-9_./:-]{1,128}$`)."""
    if adapter_id is None:
        return None
    cleaned = adapter_id.strip()
    if not _LORA_ADAPTER_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid lora_adapter_id: {adapter_id!r}")
    return cleaned


def is_valid_sha256_hex(value: str) -> bool:
    """Check whether value is a 64-character lowercase hex SHA-256 string."""
    return bool(_SHA256_HEX_RE.fullmatch(value))
