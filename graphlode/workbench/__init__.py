"""Local SDM Workbench, Dual-Column ROI/QBR Scorecard, Zero-SSH Onboarding & Auto-Discovery."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from graphlode.workbench.discovery import ProcessDiscoveryMiner
from graphlode.workbench.models import (
    AgreementEhrSummary,
    AgreementSignOffRequest,
    AgreementSignOffResponse,
    AgreementTermsUpdateRequest,
    AgreementTermsUpdateResponse,
    BatchTriageResolveItemResult,
    BatchTriageResolveRequest,
    BatchTriageResolveResponse,
    ChainIntegrityProof,
    ContractRiderUploadRequest,
    ContractRiderUploadResponse,
    DiagnosticDismissRequest,
    DiagnosticDismissResponse,
    DiscoveredRuleOutcome,
    DualColumnScorecardResponse,
    OnboardingAgreementSummary,
    OnboardingClauseSummary,
    OnboardingRunbookSummary,
    OnboardingStateResponse,
    OnboardingWaiverSummary,
    ProcessDiscoveryRequest,
    ProcessDiscoveryResponse,
    QbrAuditPackResponse,
    ScorecardLineItem,
    ScorecardQuery,
    TenantDirectoryItem,
    TenantDirectoryResponse,
    TriageWorkbenchStateResponse,
    UndoableRuleSummary,
    VolumeSpikeStatus,
    WorkbenchSessionLoginRequest,
    WorkbenchSessionResponse,
    WorkbenchUndoRequest,
)
from graphlode.workbench.scorecard import ScorecardService
from graphlode.workbench.service import WorkbenchService

if TYPE_CHECKING:
    from graphlode.workbench.api import create_workbench_router


def __getattr__(name: str) -> Any:
    if name == "create_workbench_router":
        from graphlode.workbench.api import create_workbench_router

        return create_workbench_router
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AgreementEhrSummary",
    "AgreementSignOffRequest",
    "AgreementSignOffResponse",
    "AgreementTermsUpdateRequest",
    "AgreementTermsUpdateResponse",
    "BatchTriageResolveItemResult",
    "BatchTriageResolveRequest",
    "BatchTriageResolveResponse",
    "ChainIntegrityProof",
    "ContractRiderUploadRequest",
    "ContractRiderUploadResponse",
    "DiagnosticDismissRequest",
    "DiagnosticDismissResponse",
    "DiscoveredRuleOutcome",
    "DualColumnScorecardResponse",
    "OnboardingAgreementSummary",
    "OnboardingClauseSummary",
    "OnboardingRunbookSummary",
    "OnboardingStateResponse",
    "OnboardingWaiverSummary",
    "ProcessDiscoveryMiner",
    "ProcessDiscoveryRequest",
    "ProcessDiscoveryResponse",
    "QbrAuditPackResponse",
    "ScorecardLineItem",
    "ScorecardQuery",
    "ScorecardService",
    "TenantDirectoryItem",
    "TenantDirectoryResponse",
    "TriageWorkbenchStateResponse",
    "UndoableRuleSummary",
    "VolumeSpikeStatus",
    "WorkbenchService",
    "WorkbenchSessionLoginRequest",
    "WorkbenchSessionResponse",
    "WorkbenchUndoRequest",
    "create_workbench_router",
]
