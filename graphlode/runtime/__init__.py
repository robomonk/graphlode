"""Runtime Elephant-Goldfish loop, P1/P2 Fast Runbook Cards, 2-layer Harness2, and vLLM clients."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from graphlode.runtime.api import (
        create_context_router,
        create_runtime_router,
        list_triage_queue,
        resolve_triage_item,
        retrieve_context,
    )

from graphlode.runtime.egm_loop import (
    CriticBackend,
    DeterministicGoldfishCritic,
    DeterministicRulePlanner,
    EgmRuntimeEngine,
    HybridCascadingPlanner,
    PlannerBackend,
    VllmElephantPlanner,
    VllmGoldfishCritic,
    compute_unsettled_by_engineer,
    escape_untrusted_evidence,
)
from graphlode.runtime.fast_cards import FastCardService
from graphlode.runtime.harness2 import Harness2Compiler
from graphlode.runtime.models import (
    ClearedResponderSummary,
    ContextAgreementSummary,
    ContextClauseSummary,
    ContextRetrieveRequest,
    ContextRetrieveResponse,
    ContextSopPredicateSummary,
    ContextWaiverSummary,
    ContextWorkEventSummary,
    ElephantProposal,
    FastCardRequest,
    FastCardResponse,
    FastCardRetrievalMode,
    GoldfishVerdict,
    Harness2CompileRequest,
    Harness2CompileResponse,
    MatchedRunbookSummary,
    ProposedSinkLegSpec,
    RunbookBatchUpsertRequest,
    RunbookBatchUpsertResponse,
    RunbookUpsertSpec,
    SinkBucket,
    TriageBatchRequest,
    TriageBatchResponse,
    TriageEventRequest,
    TriageEventResponse,
    TriageOutcome,
    TriageQueueItem,
    TriageQueueKind,
    TriageQueueListResponse,
    TriageQueueStageItem,
    TriageQueueStageRequest,
    TriageQueueStageResponse,
    TriageQueueStatus,
    TriageResolveRequest,
    TriageResolveResponse,
    TriageStageStatus,
)
from graphlode.runtime.vllm_client import (
    SafeUnixHTTPConnection,
    VllmChatResponse,
    VllmConfig,
    VllmEmbeddingProvider,
    VllmInferenceClient,
    VllmOriginSecurityError,
    VllmTransportError,
    has_thinking_leak,
    split_thinking_and_output,
    strip_thinking_for_user,
)

__all__ = [
    "ClearedResponderSummary",
    "ContextAgreementSummary",
    "ContextClauseSummary",
    "ContextRetrieveRequest",
    "ContextRetrieveResponse",
    "ContextSopPredicateSummary",
    "ContextWaiverSummary",
    "ContextWorkEventSummary",
    "CriticBackend",
    "DeterministicGoldfishCritic",
    "DeterministicRulePlanner",
    "EgmRuntimeEngine",
    "ElephantProposal",
    "FastCardRequest",
    "FastCardResponse",
    "FastCardRetrievalMode",
    "FastCardService",
    "GoldfishVerdict",
    "Harness2CompileRequest",
    "Harness2CompileResponse",
    "Harness2Compiler",
    "HybridCascadingPlanner",
    "MatchedRunbookSummary",
    "PlannerBackend",
    "ProposedSinkLegSpec",
    "RunbookBatchUpsertRequest",
    "RunbookBatchUpsertResponse",
    "RunbookUpsertSpec",
    "SafeUnixHTTPConnection",
    "SinkBucket",
    "TriageBatchRequest",
    "TriageBatchResponse",
    "TriageEventRequest",
    "TriageEventResponse",
    "TriageOutcome",
    "TriageQueueItem",
    "TriageQueueKind",
    "TriageQueueListResponse",
    "TriageQueueStageItem",
    "TriageQueueStageRequest",
    "TriageQueueStageResponse",
    "TriageQueueStatus",
    "TriageResolveRequest",
    "TriageResolveResponse",
    "TriageStageStatus",
    "VllmChatResponse",
    "VllmConfig",
    "VllmElephantPlanner",
    "VllmEmbeddingProvider",
    "VllmGoldfishCritic",
    "VllmInferenceClient",
    "VllmOriginSecurityError",
    "VllmTransportError",
    "compute_unsettled_by_engineer",
    "create_context_router",
    "create_runtime_router",
    "escape_untrusted_evidence",
    "has_thinking_leak",
    "list_triage_queue",
    "resolve_triage_item",
    "retrieve_context",
    "split_thinking_and_output",
    "strip_thinking_for_user",
]

_LAZY_API_EXPORTS = frozenset(
    {
        "create_context_router",
        "create_runtime_router",
        "list_triage_queue",
        "resolve_triage_item",
        "retrieve_context",
    }
)


def __getattr__(name: str) -> Any:
    if name in _LAZY_API_EXPORTS:
        from graphlode.runtime import api as _api

        return getattr(_api, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
