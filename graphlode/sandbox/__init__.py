"""Speculative SAVEPOINT sandbox, behavioral-contrast probe, 60s Undo, and mail.mt_note outbox."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from graphlode.sandbox.engine import ConnectionCheckoutPool, SandboxEngine
from graphlode.sandbox.models import (
    BehavioralContrastReport,
    CandidateRuleSpec,
    CognitiveTraceEnvelope,
    CypherCallSpec,
    DeclarativeRuleGuards,
    DomainEntitySpec,
    DryRunRequest,
    DryRunResponse,
    LedgerEntrySpec,
    OutboxClaimedItem,
    OutboxDrainRequest,
    OutboxDrainResponse,
    OutboxNoteInput,
    ProbeCandidateBatch,
    ProbeRequest,
    RulePromoteRequest,
    RulePromoteResponse,
    SandboxHealthResponse,
    TicketContrastItem,
    TrajectoryRecord,
    UndoRequest,
    UndoResponse,
    parse_declarative_rule_guards,
)
from graphlode.sandbox.outbox import (
    LocalSpoolTransport,
    OutboxService,
    OutboxTransport,
    OutboxWorker,
    assert_internal_chatter_safe,
)
from graphlode.sandbox.probe import BehavioralProbeRunner, matches_candidate_rule
from graphlode.sandbox.skill_store import (
    ProjectedSkill,
    SkillProjectionStore,
    compute_rule_revision_sha256,
)
from graphlode.sandbox.trajectory import TrajectorySink, purge_tenant_runtime_artifacts
from graphlode.sandbox.undo import RuleUndoOrchestrator

if TYPE_CHECKING:
    from graphlode.sandbox.api import (
        check_sandbox_health,
        create_sandbox_app,
        create_sandbox_router,
    )

__all__ = [
    "BehavioralContrastReport",
    "BehavioralProbeRunner",
    "CandidateRuleSpec",
    "CognitiveTraceEnvelope",
    "ConnectionCheckoutPool",
    "CypherCallSpec",
    "DeclarativeRuleGuards",
    "DomainEntitySpec",
    "DryRunRequest",
    "DryRunResponse",
    "LedgerEntrySpec",
    "LocalSpoolTransport",
    "OutboxClaimedItem",
    "OutboxDrainRequest",
    "OutboxDrainResponse",
    "OutboxNoteInput",
    "OutboxService",
    "OutboxTransport",
    "OutboxWorker",
    "ProbeCandidateBatch",
    "ProbeRequest",
    "ProjectedSkill",
    "RulePromoteRequest",
    "RulePromoteResponse",
    "RuleUndoOrchestrator",
    "SandboxEngine",
    "SandboxHealthResponse",
    "SkillProjectionStore",
    "TicketContrastItem",
    "TrajectoryRecord",
    "TrajectorySink",
    "UndoRequest",
    "UndoResponse",
    "assert_internal_chatter_safe",
    "check_sandbox_health",
    "compute_rule_revision_sha256",
    "create_sandbox_app",
    "create_sandbox_router",
    "matches_candidate_rule",
    "parse_declarative_rule_guards",
    "purge_tenant_runtime_artifacts",
]

_API_EXPORTS = frozenset({"check_sandbox_health", "create_sandbox_app", "create_sandbox_router"})


def __getattr__(name: str) -> Any:
    if name in _API_EXPORTS:
        from graphlode.sandbox import api as _api

        return getattr(_api, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
