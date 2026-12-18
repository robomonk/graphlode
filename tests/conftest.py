"""Pytest database fixtures and multi-role connection helpers for Graphlode."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pytest

from graphlode.db.migrate import run_migrations

MIGRATOR_USER = "graphlode_migrator"
MIGRATOR_PASSWORD = "pytest_migrator_scram_pw"
CONTROL_PASSWORD = "pytest_control_scram_pw"
APP_PASSWORD = "pytest_app_scram_pw"
DB_NAME = "graphlode"


@dataclass(frozen=True)
class DbEndpoints:
    """Connection strings for the three login roles in tests."""

    migrator_dsn: str
    control_dsn: str
    app_dsn: str
    socket_dir: Path | None = None
    container_name: str | None = None


def _wait_for_postgres(dsn: str, timeout_sec: float = 25.0) -> None:
    deadline = time.monotonic() + timeout_sec
    last_err: Exception | None = None
    consecutive_ok = 0
    while time.monotonic() < deadline:
        try:
            with psycopg.connect(dsn, connect_timeout=2) as conn, conn.cursor() as cur:
                cur.execute("SELECT 1;")
                consecutive_ok += 1
                if consecutive_ok >= 3:
                    return
                time.sleep(0.25)
        except Exception as exc:  # pragma: no cover - transient initdb restart retry
            consecutive_ok = 0
            last_err = exc
            time.sleep(0.25)
    raise RuntimeError(f"PostgreSQL did not become ready within {timeout_sec}s: {last_err}")


@pytest.fixture(scope="session")
def db_endpoints() -> Iterator[DbEndpoints]:
    """Provision or attach to graphlode-db under network_mode=='none' Unix-socket IPC."""
    env_migrator = os.environ.get("GRAPHLODE_MIGRATOR_DSN", "").strip()
    if env_migrator:
        run_migrations(
            dsn=env_migrator,
            app_password=os.environ.get("GRAPHLODE_APP_PASSWORD", APP_PASSWORD),
            control_password=os.environ.get("GRAPHLODE_CONTROL_PASSWORD", CONTROL_PASSWORD),
        )
        yield DbEndpoints(
            migrator_dsn=env_migrator,
            control_dsn=os.environ["GRAPHLODE_CONTROL_DSN"],
            app_dsn=os.environ["GRAPHLODE_APP_DSN"],
        )
        return

    repo_root = Path(__file__).resolve().parents[1]
    sock_dir = repo_root / "artifacts" / f"pytest-pgsock-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    sock_dir.mkdir(parents=True, exist_ok=True)
    sock_dir.chmod(0o777)

    container_name = f"graphlode-pytest-db-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--rm",
            "--name",
            container_name,
            "--network",
            "none",
            "-e",
            f"POSTGRES_USER={MIGRATOR_USER}",
            "-e",
            f"POSTGRES_PASSWORD={MIGRATOR_PASSWORD}",
            "-e",
            f"POSTGRES_DB={DB_NAME}",
            "-e",
            "GRAPHLODE_HOST_DEV_SOCKET=1",
            "-v",
            f"{sock_dir}:/var/run/postgresql",
            "graphlode-db:latest",
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    migrator_dsn = (
        f"postgresql://{MIGRATOR_USER}:{MIGRATOR_PASSWORD}@/{DB_NAME}?host={sock_dir}"
    )
    control_dsn = f"postgresql://graphlode_control:{CONTROL_PASSWORD}@/{DB_NAME}?host={sock_dir}"
    app_dsn = f"postgresql://graphlode_app:{APP_PASSWORD}@/{DB_NAME}?host={sock_dir}"

    try:
        _wait_for_postgres(migrator_dsn)
        run_migrations(
            dsn=migrator_dsn,
            app_password=APP_PASSWORD,
            control_password=CONTROL_PASSWORD,
        )
        yield DbEndpoints(
            migrator_dsn=migrator_dsn,
            control_dsn=control_dsn,
            app_dsn=app_dsn,
            socket_dir=sock_dir,
            container_name=container_name,
        )
    finally:
        subprocess.run(
            ["docker", "rm", "-f", container_name],
            check=False,
            capture_output=True,
            text=True,
        )
        shutil.rmtree(sock_dir, ignore_errors=True)


@pytest.fixture()
def migrator_conn(db_endpoints: DbEndpoints) -> Iterator[psycopg.Connection[Any]]:
    """Privileged connection used strictly for catalog inspection and rolled-back tamper tests."""
    with psycopg.connect(db_endpoints.migrator_dsn, autocommit=False) as conn:
        try:
            yield conn
        finally:
            conn.rollback()


@pytest.fixture()
def control_conn(db_endpoints: DbEndpoints) -> Iterator[psycopg.Connection[Any]]:
    """Zero-DDL control-plane connection (graphlode_control) for roster sync and offboarding."""
    with psycopg.connect(db_endpoints.control_dsn, autocommit=False) as conn:
        try:
            yield conn
        finally:
            conn.rollback()


@pytest.fixture()
def app_conn(db_endpoints: DbEndpoints) -> Iterator[psycopg.Connection[Any]]:
    """Runtime worker connection (graphlode_app) enforcing FORCE ROW LEVEL SECURITY."""
    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
        try:
            yield conn
        finally:
            conn.rollback()


def set_tenant(cur: psycopg.Cursor[Any], tenant_id: str) -> None:
    """Bind transaction-local graphlode.tenant_id GUC on the active cursor."""
    cur.execute("SELECT set_config('graphlode.tenant_id', %s, true);", (tenant_id,))


def seed_tenant(
    cur: psycopg.Cursor[Any],
    *,
    tenant_id: str,
    currency_code: str = "AUD",
    work_calendar_code: str = "ANZ_MON_FRI",
    timezone_iana: str = "Australia/Sydney",
    holiday_dates: list[str] | None = None,
    required_clearances: list[str] | None = None,
    external_system: str = "odoo_ext",
) -> str:
    """Set tenant GUC and insert a tenant row (triggering ag_<tenant_id> AGE provisioning)."""
    set_tenant(cur, tenant_id)
    cur.execute(
        """
        INSERT INTO graphlode.tenants (
            tenant_id, external_system, external_tenant_ref, currency_code,
            work_calendar_code, timezone_iana, holiday_dates, required_clearances
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s::date[], %s::text[])
        RETURNING tenant_id;
        """,
        (
            tenant_id,
            external_system,
            f"partner:{tenant_id}",
            currency_code,
            work_calendar_code,
            timezone_iana,
            holiday_dates or [],
            required_clearances or [],
        ),
    )
    row = cur.fetchone()
    assert row is not None
    return str(row[0])


def seed_agreement(
    cur: psycopg.Cursor[Any],
    *,
    tenant_id: str,
    external_agreement_ref: str = "agr-001",
    archetype: str = "AYCE",
    valid_window: str = "[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)",
    monthly_mrr: str = "8000.00",
    target_ehr_floor: str = "165.00",
    prepaid_hours_cap: str = "40.00",
    ruleset_status: str = "SDM_SIGNED_OFF",
    external_system: str = "odoo_ext",
    rate_card_matrix: dict[str, Any] | None = None,
    rate_schedule: list[dict[str, Any]] | None = None,
    realization_routing: dict[str, Any] | None = None,
    prepaid_reset_cadence: str = "MONTHLY",
    b1_value_covered_delivery: bool = False,
    b1_covered_salaried_rate: str | None = None,
    supersedes_agreement_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """Insert an agreement row for the active tenant."""
    cur.execute(
        """
        INSERT INTO graphlode.agreements (
            tenant_id, external_system, external_agreement_ref, archetype,
            valid_window, monthly_mrr, target_ehr_floor, prepaid_hours_cap,
            rate_card_matrix, rate_schedule, realization_routing,
            prepaid_reset_cadence, b1_value_covered_delivery, b1_covered_salaried_rate,
            supersedes_agreement_id,
            ruleset_status, signed_off_by, signed_off_at
        )
        VALUES (
            %s, %s, %s, %s,
            %s::tstzrange, %s::numeric, %s::numeric, %s::numeric,
            %s::jsonb, %s::jsonb, %s::jsonb,
            %s, %s, %s::numeric,
            %s,
            %s,
            CASE WHEN %s = 'SDM_SIGNED_OFF' THEN 'sdm@msp.example' ELSE NULL END,
            CASE WHEN %s = 'SDM_SIGNED_OFF' THEN now() ELSE NULL END
        )
        RETURNING agreement_id;
        """,
        (
            tenant_id,
            external_system,
            external_agreement_ref,
            archetype,
            valid_window,
            monthly_mrr,
            target_ehr_floor,
            prepaid_hours_cap,
            json.dumps(
                rate_card_matrix
                if rate_card_matrix is not None
                else {"STANDARD": 220.0, "AFTER_HOURS": 330.0}
            ),
            json.dumps(rate_schedule if rate_schedule is not None else []),
            json.dumps(realization_routing if realization_routing is not None else {}),
            prepaid_reset_cadence,
            b1_value_covered_delivery,
            b1_covered_salaried_rate,
            supersedes_agreement_id,
            ruleset_status,
            ruleset_status,
            ruleset_status,
        ),
    )
    row = cur.fetchone()
    assert row is not None
    val = row[0]
    return val if isinstance(val, uuid.UUID) else uuid.UUID(str(val))


def seed_work_event(
    cur: psycopg.Cursor[Any],
    *,
    tenant_id: str,
    agreement_id: uuid.UUID,
    external_event_ref: str = "tkt-1001",
    priority_level: str = "P3",
    service_timestamp: str = "2026-06-15T02:00:00Z",
    external_source_model: str = "helpdesk.ticket",
    external_system: str = "odoo_ext",
    custom_fields: dict[str, Any] | None = None,
    shift_start_ts: str | None = None,
    shift_end_ts: str | None = None,
) -> uuid.UUID:
    """Insert a work_events row linked to (tenant_id, agreement_id)."""
    cur.execute(
        """
        INSERT INTO graphlode.work_events (
            tenant_id, agreement_id, external_system, external_source_model,
            external_event_ref, priority_level, service_timestamp,
            custom_fields, shift_start_ts, shift_end_ts
        )
        VALUES (
            %s, %s, %s, %s,
            %s, %s, %s::timestamptz,
            %s::jsonb, %s::timestamptz, %s::timestamptz
        )
        RETURNING event_id;
        """,
        (
            tenant_id,
            agreement_id,
            external_system,
            external_source_model,
            external_event_ref,
            priority_level,
            service_timestamp,
            json.dumps(custom_fields if custom_fields is not None else {}),
            shift_start_ts,
            shift_end_ts,
        ),
    )
    row = cur.fetchone()
    assert row is not None
    val = row[0]
    return val if isinstance(val, uuid.UUID) else uuid.UUID(str(val))


def seed_engineer(
    cur: psycopg.Cursor[Any],
    *,
    engineer_id: str,
    held_clearances: list[str] | None = None,
    allowed_tenant_ids: list[str] | None = None,
    shift_minutes_free: int = 480,
    loaded_hourly_cost: str = "95.00",
    external_system: str = "odoo_ext",
    skill_tags: list[str] | None = None,
) -> str:
    """Insert or update a practice-wide engineer via graphlode_control cursor."""
    cur.execute(
        """
        INSERT INTO graphlode.capacity_allocations (
            engineer_id, external_system, external_engineer_ref,
            held_clearances, skill_tags, shift_minutes_free,
            loaded_hourly_cost, allowed_tenant_ids
        )
        VALUES (%s, %s, %s, %s::text[], %s::text[], %s, %s::numeric, %s::text[])
        ON CONFLICT (engineer_id) DO UPDATE
        SET held_clearances = EXCLUDED.held_clearances,
            skill_tags = EXCLUDED.skill_tags,
            loaded_hourly_cost = EXCLUDED.loaded_hourly_cost,
            allowed_tenant_ids = EXCLUDED.allowed_tenant_ids
        RETURNING engineer_id;
        """,
        (
            engineer_id,
            external_system,
            f"emp:{engineer_id}",
            held_clearances or [],
            skill_tags if skill_tags is not None else ["network", "iam"],
            shift_minutes_free,
            loaded_hourly_cost,
            allowed_tenant_ids,
        ),
    )
    row = cur.fetchone()
    assert row is not None
    return str(row[0])


def seed_domain_entity(
    cur: psycopg.Cursor[Any],
    *,
    tenant_id: str,
    entity_type: str = "contract_clause",
    external_entity_ref: str | None = "clause-4.2",
    valid_window: str = "[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)",
    tx_superseded_at: str | None = None,
    age_element_id: int | None = 844724930131969,
    embedding: list[float] | None = None,
    external_system: str | None = "odoo_ext",
    canonical_payload: dict[str, Any] | None = None,
) -> uuid.UUID:
    """Insert a domain_entities row with optional vector(1024) embedding."""
    emb_literal = (
        "[" + ",".join(f"{v:.6f}" for v in embedding) + "]" if embedding is not None else None
    )
    payload = (
        canonical_payload
        if canonical_payload is not None
        else {"ref": external_entity_ref, "type": entity_type}
    )
    cur.execute(
        """
        INSERT INTO graphlode.domain_entities (
            tenant_id, external_system, external_entity_ref, entity_type,
            schema_version, canonical_payload, valid_window, tx_superseded_at,
            embedding, age_element_id
        )
        VALUES (
            %s, %s, %s, %s,
            '1.0.0', %s::jsonb, %s::tstzrange, %s::timestamptz,
            %s::extensions.vector(1024), %s
        )
        RETURNING entity_uid;
        """,
        (
            tenant_id,
            external_system,
            external_entity_ref,
            entity_type,
            json.dumps(payload),
            valid_window,
            tx_superseded_at,
            emb_literal,
            age_element_id,
        ),
    )
    row = cur.fetchone()
    assert row is not None
    val = row[0]
    return val if isinstance(val, uuid.UUID) else uuid.UUID(str(val))
