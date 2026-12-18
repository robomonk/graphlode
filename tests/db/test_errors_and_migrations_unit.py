"""Failing-first unit tests for GL001-GL008 error mapping and migration checksums."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from graphlode.db import (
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
    run_migrations,
)
from graphlode.db.migrate import compute_sha256, discover_migrations, main


class _SyntheticPsycopgError(psycopg.DatabaseError):
    """Minimal psycopg.Error test double carrying sqlstate and diag.message_detail."""

    def __init__(
        self, sqlstate: str | None, detail_text: str | None, message: str = "db error"
    ) -> None:
        self._diag = SimpleNamespace(message_detail=detail_text, sqlstate=sqlstate)
        super().__init__(message)
        self.sqlstate = sqlstate

    @property
    def diag(self) -> Any:
        return self._diag


BATCH_UUID = "11111111-2222-3333-4444-555555555555"


@pytest.mark.parametrize(
    ("code", "error_name", "expected_cls", "tx_batch_id", "context"),
    [
        (
            "GL001",
            "LedgerImbalanceError",
            LedgerImbalanceError,
            BATCH_UUID,
            {"debit_hours_sum": "2.00", "credit_hours_sum": "1.50", "delta_hours": "0.50"},
        ),
        (
            "GL002",
            "RulesetUnsignedError",
            RulesetUnsignedError,
            BATCH_UUID,
            {
                "agreement_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                "ruleset_status": "DRAFT_UNVERIFIED",
            },
        ),
        (
            "GL003",
            "ClearanceMismatchError",
            ClearanceMismatchError,
            BATCH_UUID,
            {
                "engineer_id": "eng_12",
                "tenant_visible": True,
                "required_clearances": ["NESA_CLEARED"],
                "held_clearances": [],
            },
        ),
        (
            "GL004",
            "WaiverExpiredError",
            WaiverExpiredError,
            BATCH_UUID,
            {
                "provenance_entity_uid": "99999999-8888-7777-6666-555555555555",
                "entity_type": "waiver",
                "age_element_id": 844724930131969,
                "service_timestamp": "2026-10-15T09:00:00Z",
                "valid_window": "[2026-09-01 00:00:00+00,2026-09-10 00:00:00+00)",
                "tx_superseded_at": None,
            },
        ),
        (
            "GL005",
            "EntitlementMismatchError",
            EntitlementMismatchError,
            BATCH_UUID,
            {
                "agreement_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                "agreement_valid_window": "[2026-01-01 00:00:00+00,2027-01-01 00:00:00+00)",
                "service_timestamp": "2026-10-15T09:00:00Z",
                "bucket": "VARIATION_DRAFT_OR_APPROVED",
                "provenance_entity_uid": None,
                "age_element_id": None,
                "reason": "missing_provenance",
            },
        ),
        (
            "GL006",
            "BlockHoursExhaustedError",
            BlockHoursExhaustedError,
            BATCH_UUID,
            {
                "agreement_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                "net_burndown_hours": "42.00",
                "prepaid_hours_cap": "40.00",
                "overrun_hours": "2.00",
            },
        ),
        (
            "GL007",
            "TenantContextError",
            TenantContextError,
            None,
            {
                "session_tenant_id": None,
                "target_tenant_id": "tenant_me_014",
                "reason": "missing_or_mismatched_tenant_context",
            },
        ),
        (
            "GL008",
            "CypherInjectionError",
            CypherInjectionError,
            None,
            {"reason": "delimiter_collision"},
        ),
        (
            "GL009",
            "PublicChatterLeakError",
            PublicChatterLeakError,
            BATCH_UUID,
            {
                "subtype_xmlid": "mail.mt_comment",
                "is_internal": False,
                "recipient_count": 2,
                "has_email_to": True,
            },
        ),
        (
            "GL010",
            "SopPolicyViolationError",
            SopPolicyViolationError,
            BATCH_UUID,
            {
                "error_code": "GL010",
                "sop_rule_code": "SOP-SCOPE-ROUTINE",
                "effect": "FORBID_BUCKET",
                "remediation_hint": (
                    "Ticket scope is routine in-scope maintenance; "
                    "book COVERED_AYCE_DELIVERY or abstain."
                ),
            },
        ),
    ],
)
def test_map_psycopg_error_maps_all_gl_codes_and_explains(
    code: str,
    error_name: str,
    expected_cls: type[GraphlodeConstraintError],
    tx_batch_id: str | None,
    context: dict[str, Any],
) -> None:
    payload = {
        "code": code,
        "error": error_name,
        "tenant_id": "tenant_me_014" if code != "GL007" else None,
        "tx_batch_id": tx_batch_id,
        "context": context,
    }
    exc = _SyntheticPsycopgError(code, json.dumps(payload))
    mapped = map_psycopg_error(exc)

    assert mapped is not None
    assert isinstance(mapped, expected_cls)
    assert isinstance(mapped, GraphlodeConstraintError)
    assert isinstance(mapped.detail, ConstraintDetail)
    assert mapped.detail.code == code
    assert mapped.detail.error == error_name
    assert mapped.detail.tx_batch_id == (UUID(tx_batch_id) if tx_batch_id else None)
    assert mapped.detail.context == context

    explanation = mapped.explain()
    assert explanation["code"] == code
    assert explanation["error"] == error_name
    assert len(explanation["summary"].strip()) > 10
    assert len(explanation["remediation"].strip()) > 10


def test_map_psycopg_error_returns_none_for_non_gl_sqlstates() -> None:
    import graphlode.db as db_pkg

    with pytest.raises(AttributeError):
        _ = db_pkg.nonexistent_symbol
    assert map_psycopg_error(_SyntheticPsycopgError("23505", '{"code":"23505"}')) is None
    assert map_psycopg_error(_SyntheticPsycopgError(None, None)) is None


def test_map_psycopg_error_handles_missing_or_malformed_json_detail() -> None:
    missing_detail = map_psycopg_error(_SyntheticPsycopgError("GL003", None, "clearance failed"))
    assert isinstance(missing_detail, ClearanceMismatchError)
    assert missing_detail.detail.code == "GL003"
    assert missing_detail.detail.context == {}

    malformed = map_psycopg_error(_SyntheticPsycopgError("GL007", "not-json-at-all"))
    assert isinstance(malformed, TenantContextError)
    assert malformed.detail.code == "GL007"
    assert malformed.detail.context == {"raw_detail": "not-json-at-all"}


def test_clearance_and_waiver_explain_branches() -> None:
    hidden_eng = ClearanceMismatchError(
        ConstraintDetail(
            code="GL003",
            error="ClearanceMismatchError",
            tenant_id="tenant_sa_009",
            tx_batch_id=UUID(BATCH_UUID),
            context={"engineer_id": "eng_99", "tenant_visible": False},
        )
    )
    assert "allowlist" in hidden_eng.explain()["summary"].lower()

    superseded_waiver = WaiverExpiredError(
        ConstraintDetail(
            code="GL004",
            error="WaiverExpiredError",
            tenant_id="tenant_me_014",
            tx_batch_id=UUID(BATCH_UUID),
            context={"provenance_entity_uid": "abc", "tx_superseded_at": "2026-09-05T00:00:00Z"},
        )
    )
    assert "superseded" in superseded_waiver.explain()["summary"].lower()


def test_discover_migrations_lexical_order_and_sha256(tmp_path: Path) -> None:
    assert discover_migrations(tmp_path / "nonexistent") == []
    (tmp_path / "subdir").mkdir()
    (tmp_path / "README.md").write_text("ignored", encoding="utf-8")
    (tmp_path / "0002_second.sql").write_text("SELECT 2;", encoding="utf-8")
    (tmp_path / "0001_first.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "bad_name.sql").write_text("SELECT 3;", encoding="utf-8")

    discovered = discover_migrations(tmp_path)
    assert [m.version for m in discovered] == ["0001", "0002"]
    assert [m.filename for m in discovered] == ["0001_first.sql", "0002_second.sql"]
    assert discovered[0].sha256 == hashlib.sha256(b"SELECT 1;").hexdigest()
    assert compute_sha256(tmp_path / "0002_second.sql") == hashlib.sha256(b"SELECT 2;").hexdigest()


class _FakeCursor:
    def __init__(self, applied_rows: dict[str, tuple[str, str]]) -> None:
        self.applied_rows = applied_rows
        self.executed: list[tuple[Any, Any]] = []
        self._last_results: list[tuple[Any, ...]] = []

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, query: Any, params: Any = None) -> _FakeCursor:
        q_str = query if isinstance(query, str) else repr(query)
        self.executed.append((q_str, params))
        if "SELECT version, filename, sha256 FROM graphlode.schema_migrations" in q_str:
            self._last_results = [
                (ver, fname, digest) for ver, (fname, digest) in sorted(self.applied_rows.items())
            ]
        elif "to_regclass('graphlode_ops.schema_functions')" in q_str:
            self._last_results = [(None,)]
        elif "SELECT filename, sha256 FROM graphlode_ops.schema_functions" in q_str:
            self._last_results = []
        elif "pg_advisory_lock" in q_str or "pg_advisory_unlock" in q_str:
            self._last_results = [(True,)]
        elif "SELECT 1 FROM pg_roles WHERE rolname = %s" in q_str:
            self._last_results = [(1,)]
        elif "INSERT INTO graphlode.schema_migrations" in q_str and params is not None:
            ver, fname, digest = params
            self.applied_rows[ver] = (fname, digest)
            self._last_results = []
        else:
            self._last_results = []
        return self

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._last_results)

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._last_results[0] if self._last_results else None


class _FakeTransaction:
    def __enter__(self) -> _FakeTransaction:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class _FakeConn:
    def __init__(self, applied_rows: dict[str, tuple[str, str]]) -> None:
        self.cur = _FakeCursor(applied_rows)

    def __enter__(self) -> _FakeConn:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def cursor(self) -> _FakeCursor:
        return self.cur

    def transaction(self) -> _FakeTransaction:
        return _FakeTransaction()


def test_run_migrations_detects_checksum_drift_and_applies_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f1 = tmp_path / "0001_init.sql"
    f2 = tmp_path / "0002_tables.sql"
    f1.write_text("CREATE SCHEMA IF NOT EXISTS graphlode;", encoding="utf-8")
    f2.write_text("SELECT 2;", encoding="utf-8")

    applied: dict[str, tuple[str, str]] = {"0001": ("0001_init.sql", compute_sha256(f1))}
    fake_conn = _FakeConn(applied)
    monkeypatch.setattr(psycopg, "connect", lambda dsn, **kwargs: fake_conn)

    newly_applied = run_migrations(
        "postgresql://fake",
        migrations_dir=tmp_path,
        functions_dir=tmp_path / "no_funcs",
        app_password="app_secret_value",
        control_password="control_secret_value",
    )
    assert newly_applied == ["0002_tables.sql"]
    assert "0002" in applied

    # Re-run when all applied -> idempotent empty list
    assert (
        run_migrations(
            "postgresql://fake", migrations_dir=tmp_path, functions_dir=tmp_path / "no_funcs"
        )
        == []
    )

    # Tamper with applied file -> raises MigrationChecksumDriftError
    f1.write_text("CREATE SCHEMA tampered;", encoding="utf-8")
    with pytest.raises(MigrationChecksumDriftError, match=r"0001_init\.sql"):
        run_migrations(
            "postgresql://fake", migrations_dir=tmp_path, functions_dir=tmp_path / "no_funcs"
        )


def test_run_migrations_rejects_empty_duplicate_prefix_and_downgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    with pytest.raises(RuntimeError, match=r"No numbered .* migrations discovered"):
        run_migrations("postgresql://fake", migrations_dir=empty_dir)

    dup_dir = tmp_path / "dup"
    dup_dir.mkdir()
    (dup_dir / "0001_a.sql").write_text("SELECT 1;", encoding="utf-8")
    (dup_dir / "0001_b.sql").write_text("SELECT 2;", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Duplicate migration version prefix"):
        run_migrations("postgresql://fake", migrations_dir=dup_dir)

    dg_dir = tmp_path / "dg"
    dg_dir.mkdir()
    f1 = dg_dir / "0001_a.sql"
    f1.write_text("SELECT 1;", encoding="utf-8")
    applied = {
        "0001": ("0001_a.sql", compute_sha256(f1)),
        "0002": ("0002_newer.sql", "0" * 64),
    }
    fake_conn = _FakeConn(applied)
    monkeypatch.setattr(psycopg, "connect", lambda dsn, **kwargs: fake_conn)
    with pytest.raises(MigrationChecksumDriftError, match="downgrade"):
        run_migrations("postgresql://fake", migrations_dir=dg_dir, functions_dir=tmp_path / "none")


def test_migrate_cli_main_requires_dsn_and_invokes_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GRAPHLODE_MIGRATOR_DSN", raising=False)
    monkeypatch.delenv("GRAPHLODE_MIGRATOR_DSN_FILE", raising=False)
    monkeypatch.delenv("GRAPHLODE_PG_HOST", raising=False)
    with pytest.raises(RuntimeError, match="GRAPHLODE_MIGRATOR_DSN"):
        main([])

    f1 = tmp_path / "0001_init.sql"
    f1.write_text("SELECT 1;", encoding="utf-8")
    fake_conn = _FakeConn({})
    monkeypatch.setattr(psycopg, "connect", lambda dsn, **kwargs: fake_conn)
    monkeypatch.setenv("GRAPHLODE_MIGRATOR_DSN", "postgresql://fake")
    monkeypatch.setenv("GRAPHLODE_APP_PASSWORD", "pw1")
    monkeypatch.setenv("GRAPHLODE_CONTROL_PASSWORD", "pw2")

    assert main(["--migrations-dir", str(tmp_path), "--functions-dir", str(tmp_path / "none")]) == 0
