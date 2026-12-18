"""Zero-ORM, fail-closed two-stage SQL migration & repeatable function runner for Graphlode."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql

from graphlode.db.errors import MigrationChecksumDriftError
from graphlode.db.tx import (
    audit_log,
    build_libpq_dsn,
    configure_json_logging,
    read_env_or_file,
    validate_cli_dsn,
    validate_secret_value,
)

_REPO_SQL_DIR = Path(__file__).resolve().parents[2] / "sql"
_PACKAGED_SQL_DIR = Path(__file__).resolve().parents[1] / "_sql"

DEFAULT_MIGRATIONS_DIR = (
    _REPO_SQL_DIR / "migrations"
    if (_REPO_SQL_DIR / "migrations").is_dir()
    else _PACKAGED_SQL_DIR / "migrations"
)
DEFAULT_FUNCTIONS_DIR = (
    _REPO_SQL_DIR / "functions"
    if (_REPO_SQL_DIR / "functions").is_dir()
    else _PACKAGED_SQL_DIR / "functions"
)

_MIGRATION_PATTERN = re.compile(r"^([0-9]{4})_.+\.sql$")
_FUNCTION_PATTERN = re.compile(r"^([0-9]{2})_.+\.sql$")
_MIGRATION_ADVISORY_LOCK_KEY = 78349201451234567

logger = configure_json_logging()


@dataclass(frozen=True)
class MigrationFile:
    """Discovered numbered SQL migration artifact with verified SHA-256 digest."""

    version: str
    filename: str
    path: Path
    sha256: str


@dataclass(frozen=True)
class FunctionModuleFile:
    """Discovered repeatable SQL function module tracked by SHA-256 digest."""

    module_name: str
    path: Path
    sha256: str


def compute_sha256(path: Path) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of a SQL file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def discover_migrations(migrations_dir: Path = DEFAULT_MIGRATIONS_DIR) -> list[MigrationFile]:
    """Return sorted [0-9]{4}_*.sql migrations, rejecting duplicate version prefixes."""
    if not migrations_dir.exists():
        return []

    found: list[MigrationFile] = []
    seen_versions: dict[str, str] = {}
    for entry in sorted(migrations_dir.iterdir(), key=lambda p: p.name):
        if not entry.is_file():
            continue
        match = _MIGRATION_PATTERN.match(entry.name)
        if match is None:
            continue
        ver = match.group(1)
        if ver in seen_versions:
            raise RuntimeError(
                f"Duplicate migration version prefix {ver!r}: {seen_versions[ver]} and {entry.name}"
            )
        seen_versions[ver] = entry.name
        found.append(
            MigrationFile(
                version=ver,
                filename=entry.name,
                path=entry,
                sha256=compute_sha256(entry),
            )
        )
    return found


def discover_function_modules(
    functions_dir: Path = DEFAULT_FUNCTIONS_DIR,
) -> list[FunctionModuleFile]:
    """Return repeatable [0-9]{2}_*.sql function modules sorted in lexical order."""
    if not functions_dir.exists():
        return []

    found: list[FunctionModuleFile] = []
    for entry in sorted(functions_dir.iterdir(), key=lambda p: p.name):
        if not entry.is_file():
            continue
        if _FUNCTION_PATTERN.match(entry.name) is None:
            continue
        found.append(
            FunctionModuleFile(
                module_name=entry.name,
                path=entry,
                sha256=compute_sha256(entry),
            )
        )
    return found


def _sync_role_password(cur: psycopg.Cursor[Any], role_name: str, password: str) -> None:
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s;", (role_name,))
    if cur.fetchone() is not None:
        stmt = sql.SQL("ALTER ROLE {} PASSWORD {};").format(
            sql.Identifier(role_name),
            sql.Literal(password),
        )
        cur.execute(stmt)


def _connect_with_retry(
    dsn: str,
    *,
    max_attempts: int = 15,
    base_delay_sec: float = 0.25,
) -> psycopg.Connection[Any]:
    """Bounded exponential-backoff connect loop eliminating clean-install initdb races (C-B07)."""
    last_exc: Exception | None = None
    for attempt in range(max(1, max_attempts)):
        try:
            try:
                return psycopg.connect(dsn, autocommit=False, connect_timeout=5)
            except TypeError:
                return psycopg.connect(dsn, autocommit=False)
        except psycopg.OperationalError as exc:
            last_exc = exc
            if attempt + 1 >= max_attempts:
                break
            sleep_s = min(2.0, base_delay_sec * (1.5**attempt))
            audit_log(
                logger,
                "migrate.connect_retry",
                attempt=attempt + 1,
                sleep_sec=round(sleep_s, 3),
                error=str(exc),
            )
            time.sleep(sleep_s)
    assert last_exc is not None
    raise last_exc


def run_migrations(
    dsn: str,
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
    app_password: str | None = None,
    control_password: str | None = None,
    *,
    functions_dir: Path | None = None,
    allow_newer_schema: bool = False,
    connect_retries: int = 15,
) -> list[str]:
    """Verify checksums, reject downgrades, apply pending migrations and repeatable SQL modules."""
    t0 = time.perf_counter()
    if not migrations_dir.is_dir():
        raise RuntimeError(f"Migrations directory does not exist: {migrations_dir}")
    migrations = discover_migrations(migrations_dir)
    if not migrations:
        raise RuntimeError(
            f"No numbered [0-9]{{4}}_*.sql migrations discovered in {migrations_dir}"
        )

    resolved_fn_dir = (
        functions_dir
        if functions_dir is not None
        else (
            migrations_dir.parent / "functions"
            if (migrations_dir.parent / "functions").is_dir()
            else (
                DEFAULT_FUNCTIONS_DIR
                if migrations_dir == DEFAULT_MIGRATIONS_DIR and DEFAULT_FUNCTIONS_DIR.is_dir()
                else None
            )
        )
    )
    fn_modules = discover_function_modules(resolved_fn_dir) if resolved_fn_dir is not None else []
    newly_applied: list[str] = []

    with _connect_with_retry(dsn, max_attempts=connect_retries) as conn:
        # Acquire session-level migration advisory lock before reading schema_migrations (C-B05)
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = '0';")
            cur.execute("SET LOCAL lock_timeout = '30s';")
            cur.execute("SELECT pg_catalog.pg_advisory_lock(%s);", (_MIGRATION_ADVISORY_LOCK_KEY,))

        try:
            with conn.transaction(), conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '0';")
                cur.execute("CREATE SCHEMA IF NOT EXISTS graphlode;")
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS graphlode.schema_migrations (
                        version    TEXT PRIMARY KEY,
                        filename   TEXT NOT NULL,
                        sha256     CHAR(64) NOT NULL,
                        applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                    );
                    """
                )
                cur.execute(
                    "SELECT version, filename, sha256 "
                    "FROM graphlode.schema_migrations ORDER BY version;"
                )
                applied_by_version: dict[str, tuple[str, str]] = {
                    str(row[0]): (str(row[1]), str(row[2]).strip()) for row in cur.fetchall()
                }

            disk_versions = {m.version for m in migrations}
            unknown_db_versions = sorted(set(applied_by_version.keys()) - disk_versions)
            if unknown_db_versions and not allow_newer_schema:
                raise MigrationChecksumDriftError(
                    f"Database contains applied migration version(s) missing on disk "
                    f"(unsafe downgrade blocked): {unknown_db_versions}"
                )

            # Pass 1: Verify ALL applied migration checksums BEFORE applying ANY pending SQL (C-M11)
            for migration in migrations:
                recorded = applied_by_version.get(migration.version)
                if recorded is not None:
                    rec_filename, rec_sha = recorded
                    if rec_filename != migration.filename or rec_sha != migration.sha256:
                        raise MigrationChecksumDriftError(
                            f"Checksum or filename drift on migration {migration.version} "
                            f"({migration.filename}): expected {rec_filename}@{rec_sha}, "
                            f"found {migration.filename}@{migration.sha256}"
                        )

            # Pass 2: Apply pending migrations under statement_timeout = '0' (C-B05)
            for migration in migrations:
                if migration.version in applied_by_version:
                    continue
                m_t0 = time.perf_counter()
                sql_bytes = migration.path.read_bytes()
                with conn.transaction(), conn.cursor() as cur:
                    cur.execute("SET LOCAL statement_timeout = '0';")
                    cur.execute("SET LOCAL lock_timeout = '30s';")
                    cur.execute(sql_bytes)
                    cur.execute("RESET ROLE;")
                    cur.execute(
                        """
                        INSERT INTO graphlode.schema_migrations (version, filename, sha256)
                        VALUES (%s, %s, %s);
                        """,
                        (migration.version, migration.filename, migration.sha256),
                    )
                newly_applied.append(migration.filename)
                audit_log(
                    logger,
                    "migrate.applied_migration",
                    version=migration.version,
                    filename=migration.filename,
                    sha256=migration.sha256,
                    duration_ms=round((time.perf_counter() - m_t0) * 1000.0, 2),
                )

            # Stage 2: Apply checksum-tracked repeatable SQL modules (`sql/functions/*.sql`)
            if fn_modules:
                with conn.transaction(), conn.cursor() as cur:
                    cur.execute("SET LOCAL statement_timeout = '0';")
                    cur.execute("SELECT to_regclass('graphlode_ops.schema_functions');")
                    reg_row = cur.fetchone()
                    has_fn_table = reg_row is not None and reg_row[0] is not None
                    recorded_fns: dict[str, str] = {}
                    if has_fn_table:
                        cur.execute(
                            "SELECT module_name, sha256 FROM graphlode_ops.schema_functions;"
                        )
                        recorded_fns = {str(row[0]): str(row[1]).strip() for row in cur.fetchall()}

                if has_fn_table:
                    for mod in fn_modules:
                        if recorded_fns.get(mod.module_name) == mod.sha256:
                            continue
                        f_t0 = time.perf_counter()
                        mod_bytes = mod.path.read_bytes()
                        with conn.transaction(), conn.cursor() as cur:
                            cur.execute("SET LOCAL statement_timeout = '0';")
                            cur.execute("SET LOCAL lock_timeout = '30s';")
                            cur.execute(mod_bytes)
                            cur.execute("RESET ROLE;")
                            cur.execute(
                                """
                                INSERT INTO graphlode_ops.schema_functions
                                    (module_name, sha256, applied_at)
                                VALUES (%s, %s, now())
                                ON CONFLICT (module_name) DO UPDATE
                                    SET sha256     = EXCLUDED.sha256,
                                        applied_at = EXCLUDED.applied_at;
                                """,
                                (mod.module_name, mod.sha256),
                            )
                        newly_applied.append(f"functions/{mod.module_name}")
                        audit_log(
                            logger,
                            "migrate.applied_function_module",
                            module=mod.module_name,
                            sha256=mod.sha256,
                            duration_ms=round((time.perf_counter() - f_t0) * 1000.0, 2),
                        )

            if app_password or control_password:
                with conn.transaction(), conn.cursor() as cur:
                    cur.execute("SET LOCAL statement_timeout = '0';")
                    if app_password:
                        _sync_role_password(cur, "graphlode_app", app_password)
                    if control_password:
                        _sync_role_password(cur, "graphlode_control", control_password)
        finally:
            try:
                with conn.transaction(), conn.cursor() as cur:
                    cur.execute(
                        "SELECT pg_catalog.pg_advisory_unlock(%s);",
                        (_MIGRATION_ADVISORY_LOCK_KEY,),
                    )
            except Exception:
                pass

    audit_log(
        logger,
        "migrate.complete",
        newly_applied_count=len(newly_applied),
        total_migrations=len(migrations),
        function_modules=len(fn_modules),
        duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
    )
    return newly_applied


def _resolve_migrator_dsn() -> str:
    """Resolve GRAPHLODE_MIGRATOR_DSN (direct/_FILE or discrete PG* vars with URI escaping)."""
    dsn = read_env_or_file("GRAPHLODE_MIGRATOR_DSN")
    if dsn:
        return dsn
    pg_host = os.environ.get("GRAPHLODE_PG_HOST", "").strip()
    pg_pw = read_env_or_file("POSTGRES_PASSWORD")
    if pg_host and pg_pw:
        pg_user = os.environ.get("POSTGRES_USER", "graphlode_migrator").strip()
        pg_db = os.environ.get("POSTGRES_DB", "graphlode").strip()
        pg_port_raw = os.environ.get("GRAPHLODE_PG_PORT", "").strip()
        pg_port = int(pg_port_raw) if pg_port_raw and not pg_host.startswith("/") else None
        sslmode = (
            None
            if pg_host.startswith("/")
            else (os.environ.get("GRAPHLODE_PG_SSLMODE", "").strip() or None)
        )
        sslrootcert = os.environ.get("GRAPHLODE_PG_SSLROOTCERT", "").strip() or None
        return build_libpq_dsn(
            user=pg_user,
            password=pg_pw,
            database=pg_db,
            host=pg_host,
            port=pg_port,
            sslmode=sslmode,
            sslrootcert=sslrootcert,
        )
    raise RuntimeError(
        "GRAPHLODE_MIGRATOR_DSN (or *_FILE / GRAPHLODE_PG_HOST + POSTGRES_PASSWORD) "
        "environment variable is required."
    )


def _validate_cli_secret_and_dsn(
    dsn: str,
    *,
    raw_app_pw: str | None,
    raw_ctrl_pw: str | None,
) -> None:
    validate_cli_dsn(dsn, env_name="GRAPHLODE_MIGRATOR_DSN")
    for env_name, raw_val in (
        ("GRAPHLODE_APP_PASSWORD", raw_app_pw),
        ("GRAPHLODE_CONTROL_PASSWORD", raw_ctrl_pw),
    ):
        if raw_val is not None:
            validate_secret_value(raw_val, env_name=env_name)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `python -m graphlode.db.migrate` and `graphlode-migrate`."""
    parser = argparse.ArgumentParser(description="Apply numbered Graphlode SQL migrations.")
    parser.add_argument(
        "--migrations-dir",
        type=Path,
        default=DEFAULT_MIGRATIONS_DIR,
        help="Directory containing [0-9]{4}_*.sql migrations.",
    )
    parser.add_argument(
        "--functions-dir",
        type=Path,
        default=None,
        help="Optional directory containing repeatable [0-9]{2}_*.sql function modules.",
    )
    parser.add_argument(
        "--allow-newer-schema",
        action="store_true",
        help="Permit DB containing migrations newer than local disk (explicit override).",
    )
    args = parser.parse_args(argv)

    dsn = _resolve_migrator_dsn()
    raw_app_pw: str | None = None
    if os.environ.get("GRAPHLODE_APP_PASSWORD_FILE") or "GRAPHLODE_APP_PASSWORD" in os.environ:
        raw_app_pw = read_env_or_file("GRAPHLODE_APP_PASSWORD")
    raw_ctrl_pw: str | None = None
    if (
        os.environ.get("GRAPHLODE_CONTROL_PASSWORD_FILE")
        or "GRAPHLODE_CONTROL_PASSWORD" in os.environ
    ):
        raw_ctrl_pw = read_env_or_file("GRAPHLODE_CONTROL_PASSWORD")

    _validate_cli_secret_and_dsn(dsn, raw_app_pw=raw_app_pw, raw_ctrl_pw=raw_ctrl_pw)

    run_migrations(
        dsn=dsn,
        migrations_dir=args.migrations_dir,
        app_password=raw_app_pw or None,
        control_password=raw_ctrl_pw or None,
        functions_dir=args.functions_dir,
        allow_newer_schema=args.allow_newer_schema,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
