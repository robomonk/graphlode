"""Database error contracts, shared transaction helpers, and zero-ORM migration runner."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from graphlode.db.errors import (
    BlockHoursExhaustedError,
    ClearanceMismatchError,
    ConstraintDetail,
    CypherInjectionError,
    EntitlementMismatchError,
    GraphlodeConstraintError,
    LedgerImbalanceError,
    MigrationChecksumDriftError,
    PublicChatterLeakError,
    RulesetUnsignedError,
    SopPolicyViolationError,
    TenantContextError,
    WaiverExpiredError,
    map_psycopg_error,
)
from graphlode.db.tx import (
    FORBIDDEN_CREDENTIAL_SUBSTRINGS,
    LOCK_DOMAIN_BRAIN_AUDIT,
    LOCK_DOMAIN_LEDGER,
    LOCK_DOMAIN_METADATA,
    LOCK_DOMAIN_OPS,
    audit_log,
    build_libpq_dsn,
    configure_json_logging,
    read_env_or_file,
    tenant_transaction,
    validate_access_scopes,
    validate_cli_dsn,
    validate_secret_value,
    validate_tenant_slug,
)

if TYPE_CHECKING:
    from graphlode.db.migrate import (
        discover_function_modules as discover_function_modules,
    )
    from graphlode.db.migrate import run_migrations as run_migrations


def __getattr__(name: str) -> Any:
    if name in ("run_migrations", "discover_function_modules"):
        from graphlode.db import migrate as _mig

        return getattr(_mig, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "FORBIDDEN_CREDENTIAL_SUBSTRINGS",
    "LOCK_DOMAIN_BRAIN_AUDIT",
    "LOCK_DOMAIN_LEDGER",
    "LOCK_DOMAIN_METADATA",
    "LOCK_DOMAIN_OPS",
    "BlockHoursExhaustedError",
    "ClearanceMismatchError",
    "ConstraintDetail",
    "CypherInjectionError",
    "EntitlementMismatchError",
    "GraphlodeConstraintError",
    "LedgerImbalanceError",
    "MigrationChecksumDriftError",
    "PublicChatterLeakError",
    "RulesetUnsignedError",
    "SopPolicyViolationError",
    "TenantContextError",
    "WaiverExpiredError",
    "audit_log",
    "build_libpq_dsn",
    "configure_json_logging",
    "discover_function_modules",
    "map_psycopg_error",
    "read_env_or_file",
    "run_migrations",
    "tenant_transaction",
    "validate_access_scopes",
    "validate_cli_dsn",
    "validate_secret_value",
    "validate_tenant_slug",
]
