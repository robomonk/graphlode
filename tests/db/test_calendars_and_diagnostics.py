"""Failing-first ANZ/UAE/KSA SQL calendar, verify_chain_integrity, and idempotency tests."""

from __future__ import annotations

import uuid
from typing import Any

import psycopg
import pytest

from graphlode.db import TenantContextError, map_psycopg_error, run_migrations
from tests.conftest import (
    DbEndpoints,
    seed_agreement,
    seed_domain_entity,
    seed_engineer,
    seed_tenant,
    seed_work_event,
    set_tenant,
)


def _classify(cur: psycopg.Cursor[Any], tenant_id: str, ts_iso: str) -> tuple[str, bool]:
    cur.execute(
        """
        SELECT graphlode.classify_rate_tier(%s, %s::timestamptz),
               graphlode.is_business_time(%s, %s::timestamptz);
        """,
        (tenant_id, ts_iso, tenant_id, ts_iso),
    )
    row = cur.fetchone()
    assert row is not None
    return str(row[0]), bool(row[1])


def test_anz_uae_ksa_work_calendars_dst_holidays_and_gl007_guards(
    app_conn: psycopg.Connection[Any],
) -> None:
    with app_conn.cursor() as cur:
        # 1. ANZ_MON_FRI across Australia/Sydney DST (AEDT +11 in Jan, AEST +10 in Jul) + holiday
        t_au = "tenant_cal_au"
        seed_tenant(
            cur,
            tenant_id=t_au,
            currency_code="AUD",
            work_calendar_code="ANZ_MON_FRI",
            timezone_iana="Australia/Sydney",
            holiday_dates=["2026-01-26"],  # Monday Australia Day
        )
        # Summer AEDT (+11): Tue 2026-01-27 08:00 AEDT = 2026-01-26T21:00:00Z
        assert _classify(cur, t_au, "2026-01-26T20:59:59Z") == ("AFTER_HOURS", False)
        assert _classify(cur, t_au, "2026-01-26T21:00:00Z") == ("STANDARD", True)
        assert _classify(cur, t_au, "2026-01-27T06:59:59Z") == ("STANDARD", True)
        assert _classify(cur, t_au, "2026-01-27T07:00:00Z") == ("AFTER_HOURS", False)
        # Winter AEST (+10): Wed 2026-07-15 08:00 AEST = 2026-07-14T22:00:00Z
        assert _classify(cur, t_au, "2026-07-14T21:59:59Z") == ("AFTER_HOURS", False)
        assert _classify(cur, t_au, "2026-07-14T22:00:00Z") == ("STANDARD", True)
        # Holiday Monday 2026-01-26 10:00 AEDT = 2026-01-25T23:00:00Z -> WEEKEND_HOLIDAY
        assert _classify(cur, t_au, "2026-01-25T23:00:00Z") == ("WEEKEND_HOLIDAY", False)
        # Saturday 2026-07-18 11:00 AEST = 2026-07-18T01:00:00Z -> WEEKEND_HOLIDAY
        assert _classify(cur, t_au, "2026-07-18T01:00:00Z") == ("WEEKEND_HOLIDAY", False)

        # New Zealand NZD tenant on Pacific/Auckland (NZST +12 in Jul)
        t_nz = "tenant_cal_nz"
        seed_tenant(
            cur,
            tenant_id=t_nz,
            currency_code="NZD",
            work_calendar_code="ANZ_MON_FRI",
            timezone_iana="Pacific/Auckland",
        )
        # Wed 2026-07-15 08:00 NZST = 2026-07-14T20:00:00Z
        assert _classify(cur, t_nz, "2026-07-14T20:00:00Z") == ("STANDARD", True)

        # 2. UAE_MON_FRI_FRI_PRAYER (Asia/Dubai, UTC+4, Fri 12:00 <= local < 14:30 prayer window)
        t_uae = "tenant_cal_uae"
        seed_tenant(
            cur,
            tenant_id=t_uae,
            currency_code="AED",
            work_calendar_code="UAE_MON_FRI_FRI_PRAYER",
            timezone_iana="Asia/Dubai",
            holiday_dates=["2026-12-04"],  # Friday holiday override
        )
        # Normal Friday 2026-10-16 (Asia/Dubai = UTC+4):
        # 07:59:59 local = 03:59:59Z -> AFTER_HOURS
        assert _classify(cur, t_uae, "2026-10-16T03:59:59Z") == ("AFTER_HOURS", False)
        # 08:00:00 local = 04:00:00Z -> STANDARD
        assert _classify(cur, t_uae, "2026-10-16T04:00:00Z") == ("STANDARD", True)
        # 11:59:59 local = 07:59:59Z -> STANDARD
        assert _classify(cur, t_uae, "2026-10-16T07:59:59Z") == ("STANDARD", True)
        # 12:00:00 local = 08:00:00Z -> FRIDAY_PRAYER_WINDOW
        assert _classify(cur, t_uae, "2026-10-16T08:00:00Z") == ("FRIDAY_PRAYER_WINDOW", False)
        # 14:29:59 local = 10:29:59Z -> FRIDAY_PRAYER_WINDOW
        assert _classify(cur, t_uae, "2026-10-16T10:29:59Z") == ("FRIDAY_PRAYER_WINDOW", False)
        # 14:30:00 local = 10:30:00Z -> STANDARD
        assert _classify(cur, t_uae, "2026-10-16T10:30:00Z") == ("STANDARD", True)
        # 17:59:59 local = 13:59:59Z -> STANDARD
        assert _classify(cur, t_uae, "2026-10-16T13:59:59Z") == ("STANDARD", True)
        # 18:00:00 local = 14:00:00Z -> AFTER_HOURS
        assert _classify(cur, t_uae, "2026-10-16T14:00:00Z") == ("AFTER_HOURS", False)
        # Holiday Friday 2026-12-04 at 12:30 local (08:30Z) -> WEEKEND_HOLIDAY overrides prayer
        assert _classify(cur, t_uae, "2026-12-04T08:30:00Z") == ("WEEKEND_HOLIDAY", False)
        # Saturday 2026-10-17 10:00 local (06:00Z) -> WEEKEND_HOLIDAY
        assert _classify(cur, t_uae, "2026-10-17T06:00:00Z") == ("WEEKEND_HOLIDAY", False)

        # 3. KSA_SUN_THU (Asia/Riyadh, UTC+3, Sun-Thu 08:00 <= local < 17:00, Fri/Sat weekend)
        t_ksa = "tenant_cal_ksa"
        seed_tenant(
            cur,
            tenant_id=t_ksa,
            currency_code="SAR",
            work_calendar_code="KSA_SUN_THU",
            timezone_iana="Asia/Riyadh",
            holiday_dates=["2026-09-23"],  # Wednesday Saudi National Day
        )
        # Sunday 2026-10-18 (working day in KSA): 08:00 local = 05:00Z; 17:00 local = 14:00Z
        assert _classify(cur, t_ksa, "2026-10-18T04:59:59Z") == ("AFTER_HOURS", False)
        assert _classify(cur, t_ksa, "2026-10-18T05:00:00Z") == ("STANDARD", True)
        assert _classify(cur, t_ksa, "2026-10-18T13:59:59Z") == ("STANDARD", True)
        assert _classify(cur, t_ksa, "2026-10-18T14:00:00Z") == ("AFTER_HOURS", False)
        # Friday 2026-10-16 10:00 local (07:00Z) -> WEEKEND_HOLIDAY in KSA
        assert _classify(cur, t_ksa, "2026-10-16T07:00:00Z") == ("WEEKEND_HOLIDAY", False)
        # Holiday Wednesday 2026-09-23 10:00 local (07:00Z) -> WEEKEND_HOLIDAY
        assert _classify(cur, t_ksa, "2026-09-23T07:00:00Z") == ("WEEKEND_HOLIDAY", False)

        # 4. Mismatched p_tenant_id vs graphlode.tenant_id GUC raises GL007
        cur.execute("SAVEPOINT sp_cal_gl7;")
        with pytest.raises(psycopg.Error) as exc_cal:
            _classify(cur, t_au, "2026-10-18T05:00:00Z")
        assert isinstance(map_psycopg_error(exc_cal.value), TenantContextError)
        cur.execute("ROLLBACK TO SAVEPOINT sp_cal_gl7; RELEASE SAVEPOINT sp_cal_gl7;")


def test_verify_chain_integrity_empty_valid_and_tamper_detection(
    db_endpoints: DbEndpoints,
) -> None:
    tid = "tenant_chain_audit"
    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id="eng_audit_01", allowed_tenant_ids=None)

    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid)

                # 1. Empty tenant -> (True, 0, None, None, None)
                cur.execute("SELECT * FROM graphlode.verify_chain_integrity(%s);", (tid,))
                assert cur.fetchone() == (True, 0, None, None, None)

                # Mismatched tenant argument raises GL007
                cur.execute("SAVEPOINT sp_audit_gl7;")
                with pytest.raises(psycopg.Error) as exc_g7:
                    cur.execute("SELECT * FROM graphlode.verify_chain_integrity('tenant_other');")
                assert isinstance(map_psycopg_error(exc_g7.value), TenantContextError)
                cur.execute("ROLLBACK TO SAVEPOINT sp_audit_gl7; RELEASE SAVEPOINT sp_audit_gl7;")

                # 2. Seed two balanced double-entry batches (4 rows, tenant_seq 1..4)
                agr = seed_agreement(cur, tenant_id=tid)
                evt = seed_work_event(cur, tenant_id=tid, agreement_id=agr)
                prov = seed_domain_entity(cur, tenant_id=tid, entity_type="contract_clause")

                b1 = uuid.uuid4()
                b2 = uuid.uuid4()
                cur.execute(
                    """
                    INSERT INTO graphlode.conservation_ledger (
                        tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                        engineer_id, bucket, realization_class, debit_hours, credit_hours,
                        economic_value, provenance_entity_uid, prev_hash, row_hash
                    ) VALUES
                        (%s, %s, 0, %s, %s, 'eng_audit_01',
                         'ENGINEER_CAPACITY_SOURCE', NULL, 0.00, 1.50, 0.00, NULL,
                         repeat('0', 64), repeat('0', 64)),
                        (%s, %s, 0, %s, %s, 'eng_audit_01',
                         'COVERED_AYCE_DELIVERY', NULL, 1.50, 0.00, 0.00, NULL,
                         repeat('0', 64), repeat('0', 64)),
                        (%s, %s, 0, %s, %s, 'eng_audit_01',
                         'ENGINEER_CAPACITY_SOURCE', NULL, 0.00, 2.00, 0.00, NULL,
                         repeat('0', 64), repeat('0', 64)),
                        (%s, %s, 0, %s, %s, 'eng_audit_01',
                         'VARIATION_DRAFT_OR_APPROVED', 'HARD_EXTERNAL_CASH', 2.00, 0.00,
                         440.00, %s, repeat('0', 64), repeat('0', 64));
                    """,
                    (
                        b1,
                        tid,
                        evt,
                        agr,
                        b1,
                        tid,
                        evt,
                        agr,
                        b2,
                        tid,
                        evt,
                        agr,
                        b2,
                        tid,
                        evt,
                        agr,
                        prov,
                    ),
                )

                cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
                cur.execute("SELECT * FROM graphlode.verify_chain_integrity(%s);", (tid,))
                assert cur.fetchone() == (True, 4, None, None, None)
                cur.execute("SELECT * FROM graphlode.verify_chain_integrity_tail(%s);", (tid,))
                assert cur.fetchone() == (True, 4, None, None, None)
            aconn.commit()

        # 3a. Tamper with row_hash at tenant_seq = 2 via migrator_conn inside rolled-back tx
        with psycopg.connect(db_endpoints.migrator_dsn, autocommit=False) as mconn:
            with mconn.cursor() as mcur:
                set_tenant(mcur, tid)
                mcur.execute(
                    "ALTER TABLE graphlode.conservation_ledger "
                    "DISABLE TRIGGER trg_05_immutable_conservation_ledger;"
                )
                mcur.execute(
                    """
                    UPDATE graphlode.conservation_ledger
                       SET row_hash = repeat('f', 64)
                     WHERE tenant_id = %s AND tenant_seq = 2;
                    """,
                    (tid,),
                )
                mcur.execute(
                    "ALTER TABLE graphlode.conservation_ledger "
                    "ENABLE TRIGGER trg_05_immutable_conservation_ledger;"
                )
                mcur.execute("SELECT * FROM graphlode.verify_chain_integrity(%s);", (tid,))
                tampered_res = mcur.fetchone()
                assert tampered_res is not None
                valid, checked, broken_seq, exp_hash, act_hash = tampered_res
                assert valid is False
                assert checked == 4
                assert broken_seq == 2
                assert act_hash == "f" * 64
                assert exp_hash is not None and exp_hash != act_hash
            mconn.rollback()

        # 3b. Tamper with recorded_at at tenant_seq = 3 (proving recorded_at is sealed in row_hash)
        with psycopg.connect(db_endpoints.migrator_dsn, autocommit=False) as mconn:
            with mconn.cursor() as mcur:
                set_tenant(mcur, tid)
                mcur.execute(
                    "ALTER TABLE graphlode.conservation_ledger "
                    "DISABLE TRIGGER trg_05_immutable_conservation_ledger;"
                )
                mcur.execute(
                    """
                    UPDATE graphlode.conservation_ledger
                       SET recorded_at = recorded_at + interval '5 minutes'
                     WHERE tenant_id = %s AND tenant_seq = 3;
                    """,
                    (tid,),
                )
                mcur.execute(
                    "ALTER TABLE graphlode.conservation_ledger "
                    "ENABLE TRIGGER trg_05_immutable_conservation_ledger;"
                )
                mcur.execute("SELECT * FROM graphlode.verify_chain_integrity(%s);", (tid,))
                ts_res = mcur.fetchone()
                assert ts_res is not None
                assert ts_res[0] is False
                assert ts_res[2] == 3
            mconn.rollback()
    finally:
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = 'eng_audit_01';"
            )


def test_live_migration_runner_is_idempotent(db_endpoints: DbEndpoints) -> None:
    assert run_migrations(db_endpoints.migrator_dsn) == []
