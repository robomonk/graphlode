"""Runtime Elephant-Goldfish loop, P1/P2 Fast Runbook Cards, 2-layer Harness2, and vLLM clients."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from graphlode.runtime.api import create_runtime_router

from graphlode.runtime.egm_loop import (
    CriticBackend,
    DeterministicGoldfishCritic,
    DeterministicRulePlanner,
    EgmRuntimeEngine,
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
    VllmConfig,
    VllmEmbeddingProvider,
    VllmInferenceClient,
    VllmOriginSecurityError,
    VllmTransportError,
)

__all__ = [
    "ClearedResponderSummary",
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
    "VllmConfig",
    "VllmElephantPlanner",
    "VllmEmbeddingProvider",
    "VllmGoldfishCritic",
    "VllmInferenceClient",
    "VllmOriginSecurityError",
    "VllmTransportError",
    "compute_unsettled_by_engineer",
    "create_runtime_router",
    "escape_untrusted_evidence",
]


def __getattr__(name: str) -> Any:
    if name == "create_runtime_router":
        from graphlode.runtime.api import create_runtime_router

        return create_runtime_router
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
