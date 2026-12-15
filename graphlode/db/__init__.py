"""Database error contracts and zero-ORM migration runner for Graphlode."""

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

if TYPE_CHECKING:
    from graphlode.db.migrate import run_migrations as run_migrations


def __getattr__(name: str) -> Any:
    if name == "run_migrations":
        from graphlode.db.migrate import run_migrations

        return run_migrations
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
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
    "map_psycopg_error",
    "run_migrations",
]
