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
    SopBucket,
    SopPredicateApproveRequest,
    SopPredicateEffect,
    SopPredicateListResponse,
    SopPredicateMutationResponse,
    SopPredicateRevokeRequest,
    SopPredicateStatus,
    SopPredicateSummary,
    SopPredicateUpsertRequest,
    TenantDirectoryItem,
    TenantDirectoryResponse,
    TriageWorkbenchStateResponse,
    UndoableRuleSummary,
    VolumeSpikeStatus,
    WorkbenchOperatorRole,
    WorkbenchSessionLoginRequest,
    WorkbenchSessionResponse,
    WorkbenchUndoRequest,
)
from graphlode.workbench.scorecard import (
    QBR_REPORT_STYLE_CSS,
    QBR_REPORT_STYLE_SHA256_B64,
    ScorecardService,
)
from graphlode.workbench.service import WorkbenchService

if TYPE_CHECKING:
    from graphlode.workbench.api import create_workbench_router


def __getattr__(name: str) -> Any:
    if name == "create_workbench_router":
        from graphlode.workbench.api import create_workbench_router

        return create_workbench_router
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "QBR_REPORT_STYLE_CSS",
    "QBR_REPORT_STYLE_SHA256_B64",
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
    "SopBucket",
    "SopPredicateApproveRequest",
    "SopPredicateEffect",
    "SopPredicateListResponse",
    "SopPredicateMutationResponse",
    "SopPredicateRevokeRequest",
    "SopPredicateStatus",
    "SopPredicateSummary",
    "SopPredicateUpsertRequest",
    "TenantDirectoryItem",
    "TenantDirectoryResponse",
    "TriageWorkbenchStateResponse",
    "UndoableRuleSummary",
    "VolumeSpikeStatus",
    "WorkbenchOperatorRole",
    "WorkbenchService",
    "WorkbenchSessionLoginRequest",
    "WorkbenchSessionResponse",
    "WorkbenchUndoRequest",
    "create_workbench_router",
]
