"""Zero-ORM psycopg3 SQL migration runner and role SCRAM credential synchronizer."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql

from graphlode.db.errors import MigrationChecksumDriftError

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "sql" / "migrations"
_MIGRATION_PATTERN = re.compile(r"^([0-9]{4})_.+\.sql$")


@dataclass(frozen=True)
class MigrationFile:
    """Discovered numbered SQL migration artifact with verified SHA-256 digest."""

    version: str
    filename: str
    path: Path
    sha256: str


def compute_sha256(path: Path) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of a migration file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def discover_migrations(migrations_dir: Path = DEFAULT_MIGRATIONS_DIR) -> list[MigrationFile]:
    """Return numbered [0-9]{4}_*.sql migrations sorted in deterministic lexical order."""
    if not migrations_dir.exists():
        return []

    found: list[MigrationFile] = []
    for entry in sorted(migrations_dir.iterdir(), key=lambda p: p.name):
        if not entry.is_file():
            continue
        match = _MIGRATION_PATTERN.match(entry.name)
        if match is None:
            continue
        found.append(
            MigrationFile(
                version=match.group(1),
                filename=entry.name,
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


def run_migrations(
    dsn: str,
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
    app_password: str | None = None,
    control_password: str | None = None,
) -> list[str]:
    """Verify checksums of applied migrations, apply pending SQL files, and sync role passwords."""
    migrations = discover_migrations(migrations_dir)
    newly_applied: list[str] = []

    with psycopg.connect(dsn, autocommit=False) as conn:
        with conn.transaction(), conn.cursor() as cur:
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
                continue

            sql_bytes = migration.path.read_bytes()
            with conn.transaction(), conn.cursor() as cur:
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

        if app_password or control_password:
            with conn.transaction(), conn.cursor() as cur:
                if app_password:
                    _sync_role_password(cur, "graphlode_app", app_password)
                if control_password:
                    _sync_role_password(cur, "graphlode_control", control_password)

    return newly_applied


_FORBIDDEN_CREDENTIAL_SUBSTRINGS = (
    "graphlode_dev_migrator_pw",
    "graphlode_dev_app_pw",
    "graphlode_dev_control_pw",
    "change_me_",
)


def _validate_cli_secret_and_dsn(
    dsn: str,
    *,
    raw_app_pw: str | None,
    raw_ctrl_pw: str | None,
) -> None:
    if ":@" in dsn:
        raise RuntimeError("GRAPHLODE_MIGRATOR_DSN contains an empty password (':@').")
    parsed = urllib.parse.urlsplit(dsn)
    if parsed.password == "":
        raise RuntimeError("GRAPHLODE_MIGRATOR_DSN contains an empty password.")
    lowered_dsn = dsn.lower()
    for bad in _FORBIDDEN_CREDENTIAL_SUBSTRINGS:
        if bad in lowered_dsn:
            raise RuntimeError(
                f"GRAPHLODE_MIGRATOR_DSN uses prohibited placeholder credential ({bad!r})."
            )

    for env_name, raw_val in (
        ("GRAPHLODE_APP_PASSWORD", raw_app_pw),
        ("GRAPHLODE_CONTROL_PASSWORD", raw_ctrl_pw),
    ):
        if raw_val is not None:
            stripped = raw_val.strip()
            if not stripped:
                raise RuntimeError(f"{env_name} must not be empty when set.")
            low = stripped.lower()
            for bad in _FORBIDDEN_CREDENTIAL_SUBSTRINGS:
                if bad in low:
                    raise RuntimeError(
                        f"{env_name} uses prohibited placeholder credential ({bad!r})."
                    )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for python -m graphlode.db.migrate."""
    parser = argparse.ArgumentParser(description="Apply numbered Graphlode SQL migrations.")
    parser.add_argument(
        "--migrations-dir",
        type=Path,
        default=DEFAULT_MIGRATIONS_DIR,
        help="Directory containing [0-9]{4}_*.sql migrations.",
    )
    args = parser.parse_args(argv)

    dsn = os.environ.get("GRAPHLODE_MIGRATOR_DSN", "").strip()
    if not dsn:
        raise RuntimeError("GRAPHLODE_MIGRATOR_DSN environment variable is required.")

    raw_app_pw = os.environ.get("GRAPHLODE_APP_PASSWORD")
    raw_ctrl_pw = os.environ.get("GRAPHLODE_CONTROL_PASSWORD")
    _validate_cli_secret_and_dsn(dsn, raw_app_pw=raw_app_pw, raw_ctrl_pw=raw_ctrl_pw)

    run_migrations(
        dsn=dsn,
        migrations_dir=args.migrations_dir,
        app_password=raw_app_pw or None,
        control_password=raw_ctrl_pw or None,
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
