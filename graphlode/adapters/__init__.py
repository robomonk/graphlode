"""PSA-agnostic adapters, bilingual contract parser, chatter sanitizer, and sync contracts."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from graphlode.adapters.archive_bundle import (
    ArchiveBundleAdapter,
    ArchiveSecurityError,
    validate_staged_archive_path,
)
from graphlode.adapters.chatter import ChatterSanitizer, strip_untrusted_html
from graphlode.adapters.embeddings import (
    DeterministicHashEmbeddingProvider,
    EmbeddingProvider,
)
from graphlode.adapters.ingestion import (
    ENTITY_TYPE_TO_AGE_VLABEL,
    AgreementWindowConflictError,
    IngestionCoordinator,
)
from graphlode.adapters.models import (
    ArchiveIngestRequest,
    ArchiveIngestResponse,
    CanonicalAgreement,
    CanonicalChatterNote,
    CanonicalContractClause,
    CanonicalEngineer,
    CanonicalIngestionBundle,
    CanonicalTenant,
    CanonicalTimesheetEntry,
    CanonicalWorkEvent,
    IngestionDiagnostic,
    OdooSyncRequest,
    OdooSyncResponse,
    StudioMappingSpec,
    StudioMappingUpsertRequest,
    StudioMappingUpsertResponse,
    SyncCursorRecord,
    SyncCursorsResponse,
)
from graphlode.adapters.msa_parser import (
    BilingualMsaParser,
    anchor_local_date_window,
    normalize_bilingual_text,
)
from graphlode.adapters.odoo_rpc import (
    ExternalOdooAdapter,
    ExternalOdooRpcTransport,
    OdooOriginSecurityError,
    OdooPayloadTooLargeError,
    OdooRpcClient,
    OdooRpcConfig,
    OdooRpcError,
)
from graphlode.adapters.studio_mapper import StudioFieldMapper, load_tenant_mappings

if TYPE_CHECKING:
    from graphlode.adapters.api import create_ingest_router

__all__ = [
    "ENTITY_TYPE_TO_AGE_VLABEL",
    "AgreementWindowConflictError",
    "ArchiveBundleAdapter",
    "ArchiveIngestRequest",
    "ArchiveIngestResponse",
    "ArchiveSecurityError",
    "BilingualMsaParser",
    "CanonicalAgreement",
    "CanonicalChatterNote",
    "CanonicalContractClause",
    "CanonicalEngineer",
    "CanonicalIngestionBundle",
    "CanonicalTenant",
    "CanonicalTimesheetEntry",
    "CanonicalWorkEvent",
    "ChatterSanitizer",
    "DeterministicHashEmbeddingProvider",
    "EmbeddingProvider",
    "ExternalOdooAdapter",
    "ExternalOdooRpcTransport",
    "IngestionCoordinator",
    "IngestionDiagnostic",
    "OdooOriginSecurityError",
    "OdooPayloadTooLargeError",
    "OdooRpcClient",
    "OdooRpcConfig",
    "OdooRpcError",
    "OdooSyncRequest",
    "OdooSyncResponse",
    "StudioFieldMapper",
    "StudioMappingSpec",
    "StudioMappingUpsertRequest",
    "StudioMappingUpsertResponse",
    "SyncCursorRecord",
    "SyncCursorsResponse",
    "anchor_local_date_window",
    "create_ingest_router",
    "load_tenant_mappings",
    "normalize_bilingual_text",
    "strip_untrusted_html",
    "validate_staged_archive_path",
]


def __getattr__(name: str) -> Any:
    if name == "create_ingest_router":
        from graphlode.adapters.api import create_ingest_router

        return create_ingest_router
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
