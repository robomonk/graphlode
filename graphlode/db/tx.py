"""Shared database transaction helpers, advisory lock domains, secret loading, and JSON logging."""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import urllib.parse
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import psycopg

from graphlode.db.errors import map_psycopg_error

# Canonical per-tenant advisory lock namespaces (`hashtextextended(tenant_id, domain)`).
# Canonical lock order:
#   LOCK_DOMAIN_METADATA (1) -> LOCK_DOMAIN_LEDGER (0)
#   -> LOCK_DOMAIN_OPS (2) -> LOCK_DOMAIN_BRAIN_AUDIT (3).
LOCK_DOMAIN_LEDGER: int = 0
LOCK_DOMAIN_METADATA: int = 1
LOCK_DOMAIN_OPS: int = 2
LOCK_DOMAIN_BRAIN_AUDIT: int = 3

_TENANT_SLUG_RE = re.compile(r"^[a-z0-9_]{3,48}$")
_ACCESS_SCOPE_RE = re.compile(r"^[a-z0-9_]{2,24}:[a-z0-9_.-]{1,64}$")

FORBIDDEN_CREDENTIAL_SUBSTRINGS: tuple[str, ...] = (
    "graphlode_dev_migrator_pw",
    "graphlode_dev_app_pw",
    "graphlode_dev_control_pw",
    "change_me_",
)


class _PoolProtocol(Protocol):
    def connection(self) -> Any: ...


def validate_tenant_slug(tenant_id: str) -> str:
    """Validate and return a canonical Graphlode tenant slug (`^[a-z0-9_]{3,48}$`)."""
    cleaned = tenant_id.strip()
    if not _TENANT_SLUG_RE.match(cleaned):
        raise ValueError(f"Invalid tenant_id slug: {tenant_id!r}")
    return cleaned


def validate_access_scopes(access_scopes: Sequence[str]) -> tuple[str, ...]:
    """Validate non-empty `graphlode.access_scopes` values (`domain:slug` regex)."""
    cleaned: list[str] = []
    for raw in access_scopes:
        s = raw.strip()
        if not _ACCESS_SCOPE_RE.match(s):
            raise ValueError(f"Invalid access_scope: {raw!r}")
        if s not in cleaned:
            cleaned.append(s)
    if not cleaned:
        raise ValueError("access_scopes must contain at least one valid scope")
    return tuple(cleaned)


def read_env_or_file(env_name: str, default: str = "") -> str:
    """Read a configuration secret from `<ENV>_FILE` (Docker secrets) or `<ENV>`."""
    file_path = os.environ.get(f"{env_name}_FILE", "").strip()
    if file_path:
        p = Path(file_path)
        if not p.is_file():
            raise RuntimeError(f"{env_name}_FILE does not point to an existing file: {file_path!r}")
        return p.read_text(encoding="utf-8").strip()
    return os.environ.get(env_name, default).strip()


def build_libpq_dsn(
    *,
    user: str,
    password: str,
    database: str,
    host: str,
    port: int | None = None,
    sslmode: str | None = None,
    sslrootcert: str | None = None,
) -> str:
    """Safely construct a PostgreSQL URI with percent-encoded credentials (handles `@:/?#%`)."""
    enc_user = urllib.parse.quote(user, safe="")
    enc_pw = urllib.parse.quote(password, safe="")
    enc_db = urllib.parse.quote(database, safe="")
    query_params: list[tuple[str, str]] = []
    if host.startswith("/"):
        query_params.append(("host", host))
        netloc = f"{enc_user}:{enc_pw}@"
    else:
        netloc = f"{enc_user}:{enc_pw}@{host}"
        if port is not None:
            netloc = f"{netloc}:{port}"
    if sslmode:
        query_params.append(("sslmode", sslmode))
    if sslrootcert:
        query_params.append(("sslrootcert", sslrootcert))
    qs = urllib.parse.urlencode(query_params)
    return f"postgresql://{netloc}/{enc_db}" + (f"?{qs}" if qs else "")


def resolve_role_dsn(
    dsn_env: str,
    *,
    role_user: str,
    password_env: str,
    default_db: str = "graphlode",
) -> str:
    """Resolve explicit `<DSN>` / `<DSN>_FILE` or assemble URI-escaped DSN from discrete PG vars."""
    explicit = read_env_or_file(dsn_env, "")
    if explicit:
        return explicit
    pg_host = os.environ.get("GRAPHLODE_PG_HOST", "").strip()
    if not pg_host:
        return ""
    pg_pw = read_env_or_file(password_env, "")
    if not pg_pw:
        return ""
    pg_db = os.environ.get("POSTGRES_DB", default_db).strip() or default_db
    raw_port = os.environ.get("GRAPHLODE_PG_PORT", "").strip()
    pg_port = int(raw_port) if raw_port and not pg_host.startswith("/") else None
    sslmode = os.environ.get("GRAPHLODE_PG_SSLMODE", "").strip() or None
    if pg_host.startswith("/"):
        sslmode = None
    sslrootcert = os.environ.get("GRAPHLODE_PG_SSLROOTCERT", "").strip() or None
    return build_libpq_dsn(
        user=role_user,
        password=pg_pw,
        database=pg_db,
        host=pg_host,
        port=pg_port,
        sslmode=sslmode,
        sslrootcert=sslrootcert,
    )


def validate_cli_dsn(dsn: str, *, env_name: str) -> None:
    """Fail-closed validation against empty passwords and placeholder credentials."""
    if not dsn.strip():
        raise RuntimeError(f"{env_name} must not be empty.")
    if ":@" in dsn:
        raise RuntimeError(f"{env_name} contains an empty password (':@').")
    parsed = urllib.parse.urlsplit(dsn)
    if parsed.password == "":
        raise RuntimeError(f"{env_name} contains an empty password.")
    lowered = dsn.lower()
    for bad in FORBIDDEN_CREDENTIAL_SUBSTRINGS:
        if bad in lowered:
            raise RuntimeError(f"{env_name} uses prohibited placeholder credential ({bad!r}).")


def validate_secret_value(value: str, *, env_name: str) -> None:
    """Fail-closed validation on standalone password/token env values."""
    stripped = value.strip()
    if not stripped:
        raise RuntimeError(f"{env_name} must not be empty when set.")
    low = stripped.lower()
    for bad in FORBIDDEN_CREDENTIAL_SUBSTRINGS:
        if bad in low:
            raise RuntimeError(f"{env_name} uses prohibited placeholder credential ({bad!r}).")


@contextmanager
def tenant_transaction(
    pool: _PoolProtocol,
    tenant_id: str,
    *,
    access_scopes: Sequence[str] = ("org:default",),
    advisory_lock_domain: int | None = None,
    lock_timeout: str = "250ms",
    statement_timeout: str = "2s",
    read_only: bool = False,
    repeatable_read: bool = False,
    commit: bool = False,
) -> Iterator[tuple[psycopg.Connection[Any], psycopg.Cursor[Any]]]:
    """Unified fail-closed tenant DB transaction with RLS GUCs, timeouts, and error mapping."""
    tid = validate_tenant_slug(tenant_id)
    validated_scopes = validate_access_scopes(access_scopes)
    scopes_csv = ",".join(validated_scopes)
    with pool.connection() as conn:
        try:
            with conn.cursor() as cur:
                if repeatable_read and read_only:
                    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY;")
                elif repeatable_read:
                    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ;")
                elif read_only:
                    cur.execute("SET TRANSACTION READ ONLY;")
                if advisory_lock_domain is not None:
                    cur.execute(
                        """
                        SELECT pg_catalog.set_config('lock_timeout', %s, true),
                               pg_catalog.set_config('statement_timeout', %s, true),
                               pg_catalog.set_config('graphlode.tenant_id', %s, true),
                               pg_catalog.set_config('graphlode.access_scopes', %s, true),
                               pg_catalog.pg_advisory_xact_lock(
                                   pg_catalog.hashtextextended(%s, %s)
                               );
                        """,
                        (
                            lock_timeout,
                            statement_timeout,
                            tid,
                            scopes_csv,
                            tid,
                            int(advisory_lock_domain),
                        ),
                    )
                else:
                    cur.execute(
                        """
                        SELECT pg_catalog.set_config('lock_timeout', %s, true),
                               pg_catalog.set_config('statement_timeout', %s, true),
                               pg_catalog.set_config('graphlode.tenant_id', %s, true),
                               pg_catalog.set_config('graphlode.access_scopes', %s, true);
                        """,
                        (lock_timeout, statement_timeout, tid, scopes_csv),
                    )
                yield conn, cur
            if commit and not read_only:
                conn.commit()
            else:
                conn.rollback()
        except psycopg.Error as exc:
            conn.rollback()
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise
        except Exception:
            conn.rollback()
            raise


class _JsonLogFormatter(logging.Formatter):
    """Zero-dependency structured JSON log formatter for audit & operational events."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        extra_fields = getattr(record, "structured_fields", None)
        if isinstance(extra_fields, dict):
            payload.update(extra_fields)
        if record.exc_info:
            payload["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else "Exception"
        return json.dumps(payload, sort_keys=True, default=str)


def configure_json_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure stdlib JSON structured logging once on the `graphlode` logger namespace."""
    logger = logging.getLogger("graphlode")
    if not any(isinstance(h.formatter, _JsonLogFormatter) for h in logger.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(_JsonLogFormatter())
        logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    return logger


def audit_log(logger: logging.Logger, event: str, **fields: Any) -> None:
    """Emit a structured JSON security/operational audit event."""
    logger.info(event, extra={"structured_fields": {"event": event, **fields}})


__all__ = [
    "FORBIDDEN_CREDENTIAL_SUBSTRINGS",
    "LOCK_DOMAIN_BRAIN_AUDIT",
    "LOCK_DOMAIN_LEDGER",
    "LOCK_DOMAIN_METADATA",
    "LOCK_DOMAIN_OPS",
    "audit_log",
    "build_libpq_dsn",
    "configure_json_logging",
    "read_env_or_file",
    "resolve_role_dsn",
    "tenant_transaction",
    "validate_access_scopes",
    "validate_cli_dsn",
    "validate_secret_value",
    "validate_tenant_slug",
]
