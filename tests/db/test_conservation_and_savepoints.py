"""Failing-first Hypothesis conservation, GL001-GL008 precedence, and SAVEPOINT tests."""

from __future__ import annotations

import os
import time
import uuid
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from graphlode.db.errors import (
    BlockHoursExhaustedError,
    ClearanceMismatchError,
    CypherInjectionError,
    EntitlementMismatchError,
    LedgerImbalanceError,
    RulesetUnsignedError,
    WaiverExpiredError,
    map_psycopg_error,
)
from tests.conftest import (
    DbEndpoints,
    seed_agreement,
    seed_domain_entity,
    seed_engineer,
    seed_tenant,
    seed_work_event,
    set_tenant,
)


def _insert_ledger_row(
    cur: psycopg.Cursor[Any],
    *,
    tx_batch_id: uuid.UUID,
    tenant_id: str,
    event_id: uuid.UUID,
    agreement_id: uuid.UUID,
    engineer_id: str,
    bucket: str,
    realization_class: str | None = None,
    debit_hours: str = "0.00",
    credit_hours: str = "0.00",
    economic_value: str = "0.00",
    provenance_entity_uid: uuid.UUID | None = None,
) -> tuple[int, str, str]:
    """Insert a single conservation_ledger leg (hash & tenant_seq assigned by BEFORE trigger)."""
    cur.execute(
        """
        INSERT INTO graphlode.conservation_ledger (
            tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
            engineer_id, bucket, realization_class, debit_hours, credit_hours,
            economic_value, provenance_entity_uid, prev_hash, row_hash
        )
        VALUES (
            %s, %s, 0, %s, %s,
            %s, %s, %s, %s::numeric, %s::numeric,
            %s::numeric, %s, repeat('0', 64), repeat('0', 64)
        )
        RETURNING tenant_seq, prev_hash, row_hash;
        """,
        (
            tx_batch_id,
            tenant_id,
            event_id,
            agreement_id,
            engineer_id,
            bucket,
            realization_class,
            debit_hours,
            credit_hours,
            economic_value,
            provenance_entity_uid,
        ),
    )
    row = cur.fetchone()
    assert row is not None
    return int(row[0]), str(row[1]), str(row[2])


def test_gl001_to_gl008_precedence_and_json_detail_contracts(
    db_endpoints: DbEndpoints,
) -> None:
    tid = "tenant_me_014"
    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id="eng_cleared_me",
            held_clearances=["NESA_CLEARED"],
            allowed_tenant_ids=[tid],
        )
        seed_engineer(
            ccur,
            engineer_id="eng_uncleared_me",
            held_clearances=[],
            allowed_tenant_ids=[tid],
        )
        seed_engineer(
            ccur,
            engineer_id="eng_hidden_other_tenant",
            held_clearances=["NESA_CLEARED"],
            allowed_tenant_ids=["tenant_other_only"],
        )

    try:
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn,
            aconn.cursor() as cur,
        ):
            seed_tenant(
                cur,
                tenant_id=tid,
                currency_code="AED",
                work_calendar_code="UAE_MON_FRI_FRI_PRAYER",
                timezone_iana="Asia/Dubai",
                required_clearances=["NESA_CLEARED"],
            )
            agr_signed = seed_agreement(
                cur,
                tenant_id=tid,
                external_agreement_ref="agr-signed",
                prepaid_hours_cap="4.00",
                ruleset_status="SDM_SIGNED_OFF",
                valid_window="[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)",
            )
            agr_unsigned = seed_agreement(
                cur,
                tenant_id=tid,
                external_agreement_ref="agr-unsigned",
                ruleset_status="DRAFT_UNVERIFIED",
            )
            evt_in_win = seed_work_event(
                cur,
                tenant_id=tid,
                agreement_id=agr_signed,
                external_event_ref="tkt-in-win",
                service_timestamp="2026-10-15T09:00:00Z",
            )
            evt_out_win = seed_work_event(
                cur,
                tenant_id=tid,
                agreement_id=agr_signed,
                external_event_ref="tkt-out-win",
                service_timestamp="2028-02-01T09:00:00Z",
            )
            evt_unsigned = seed_work_event(
                cur,
                tenant_id=tid,
                agreement_id=agr_unsigned,
                external_event_ref="tkt-unsigned",
                service_timestamp="2026-10-15T09:00:00Z",
            )
            clause_active = seed_domain_entity(
                cur,
                tenant_id=tid,
                entity_type="contract_clause",
                external_entity_ref="cl-active",
                valid_window="[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)",
                age_element_id=111111,
            )
            clause_superseded = seed_domain_entity(
                cur,
                tenant_id=tid,
                entity_type="contract_clause",
                external_entity_ref="cl-sup",
                valid_window="[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)",
                tx_superseded_at="2026-08-01T00:00:00Z",
                age_element_id=222222,
            )
            waiver_expired = seed_domain_entity(
                cur,
                tenant_id=tid,
                entity_type="waiver",
                external_entity_ref="wv-exp",
                valid_window="[2026-09-01T00:00:00Z,2026-09-10T00:00:00Z)",
                age_element_id=844724930131969,
            )

            # 1. GL001 takes precedence even when ruleset is unsigned & engineer is uncleared
            cur.execute("SAVEPOINT sp_gl1;")
            b1 = uuid.uuid4()
            _insert_ledger_row(
                cur,
                tx_batch_id=b1,
                tenant_id=tid,
                event_id=evt_unsigned,
                agreement_id=agr_unsigned,
                engineer_id="eng_uncleared_me",
                bucket="ENGINEER_CAPACITY_SOURCE",
                credit_hours="1.00",
            )
            _insert_ledger_row(
                cur,
                tx_batch_id=b1,
                tenant_id=tid,
                event_id=evt_unsigned,
                agreement_id=agr_unsigned,
                engineer_id="eng_uncleared_me",
                bucket="VARIATION_DRAFT_OR_APPROVED",
                realization_class="HARD_EXTERNAL_CASH",
                debit_hours="2.50",
                economic_value="550.00",
            )
            with pytest.raises(psycopg.Error) as exc1:
                cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;")
            err1 = map_psycopg_error(exc1.value)
            assert isinstance(err1, LedgerImbalanceError)
            assert Decimal(str(err1.detail.context["delta_hours"])) == Decimal("1.50")
            cur.execute(
                "ROLLBACK TO SAVEPOINT sp_gl1; RELEASE SAVEPOINT sp_gl1; "
                "SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;"
            )

            # 2. GL002 (RulesetUnsignedError) takes precedence over GL003 when balanced
            cur.execute("SAVEPOINT sp_gl2;")
            b2 = uuid.uuid4()
            _insert_ledger_row(
                cur,
                tx_batch_id=b2,
                tenant_id=tid,
                event_id=evt_unsigned,
                agreement_id=agr_unsigned,
                engineer_id="eng_uncleared_me",
                bucket="ENGINEER_CAPACITY_SOURCE",
                credit_hours="2.00",
            )
            _insert_ledger_row(
                cur,
                tx_batch_id=b2,
                tenant_id=tid,
                event_id=evt_unsigned,
                agreement_id=agr_unsigned,
                engineer_id="eng_uncleared_me",
                bucket="VARIATION_DRAFT_OR_APPROVED",
                realization_class="HARD_EXTERNAL_CASH",
                debit_hours="2.00",
                economic_value="440.00",
                provenance_entity_uid=clause_active,
            )
            with pytest.raises(psycopg.Error) as exc2:
                cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;")
            err2 = map_psycopg_error(exc2.value)
            assert isinstance(err2, RulesetUnsignedError)
            assert err2.detail.context["ruleset_status"] == "DRAFT_UNVERIFIED"
            cur.execute(
                "ROLLBACK TO SAVEPOINT sp_gl2; RELEASE SAVEPOINT sp_gl2; "
                "SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;"
            )

            # 3a. GL003 (ClearanceMismatchError) on visible uncleared engineer (precedes GL004)
            cur.execute("SAVEPOINT sp_gl3a;")
            b3a = uuid.uuid4()
            _insert_ledger_row(
                cur,
                tx_batch_id=b3a,
                tenant_id=tid,
                event_id=evt_in_win,
                agreement_id=agr_signed,
                engineer_id="eng_uncleared_me",
                bucket="ENGINEER_CAPACITY_SOURCE",
                credit_hours="1.00",
            )
            _insert_ledger_row(
                cur,
                tx_batch_id=b3a,
                tenant_id=tid,
                event_id=evt_in_win,
                agreement_id=agr_signed,
                engineer_id="eng_uncleared_me",
                bucket="QBR_GOODWILL_LEDGER",
                realization_class="QBR_GOODWILL_MEMO",
                debit_hours="1.00",
                economic_value="220.00",
                provenance_entity_uid=waiver_expired,
            )
            with pytest.raises(psycopg.Error) as exc3a:
                cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;")
            err3a = map_psycopg_error(exc3a.value)
            assert isinstance(err3a, ClearanceMismatchError)
            assert err3a.detail.context["tenant_visible"] is True
            cur.execute(
                "ROLLBACK TO SAVEPOINT sp_gl3a; RELEASE SAVEPOINT sp_gl3a; "
                "SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;"
            )

            # 3b. GL003 on RLS-hidden cross-tenant engineer (proves zero PL/pgSQL NULL bypass!)
            cur.execute("SAVEPOINT sp_gl3b;")
            b3b = uuid.uuid4()
            _insert_ledger_row(
                cur,
                tx_batch_id=b3b,
                tenant_id=tid,
                event_id=evt_in_win,
                agreement_id=agr_signed,
                engineer_id="eng_hidden_other_tenant",
                bucket="ENGINEER_CAPACITY_SOURCE",
                credit_hours="1.00",
            )
            _insert_ledger_row(
                cur,
                tx_batch_id=b3b,
                tenant_id=tid,
                event_id=evt_in_win,
                agreement_id=agr_signed,
                engineer_id="eng_hidden_other_tenant",
                bucket="COVERED_AYCE_DELIVERY",
                debit_hours="1.00",
            )
            with pytest.raises(psycopg.Error) as exc3b:
                cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;")
            err3b = map_psycopg_error(exc3b.value)
            assert isinstance(err3b, ClearanceMismatchError)
            assert err3b.detail.context["tenant_visible"] is False
            cur.execute(
                "ROLLBACK TO SAVEPOINT sp_gl3b; RELEASE SAVEPOINT sp_gl3b; "
                "SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;"
            )

            # 4. GL004 (WaiverExpiredError) takes precedence over GL005 & surfaces age_element_id
            cur.execute("SAVEPOINT sp_gl4;")
            b4 = uuid.uuid4()
            _insert_ledger_row(
                cur,
                tx_batch_id=b4,
                tenant_id=tid,
                event_id=evt_in_win,
                agreement_id=agr_signed,
                engineer_id="eng_cleared_me",
                bucket="ENGINEER_CAPACITY_SOURCE",
                credit_hours="1.50",
            )
            _insert_ledger_row(
                cur,
                tx_batch_id=b4,
                tenant_id=tid,
                event_id=evt_in_win,
                agreement_id=agr_signed,
                engineer_id="eng_cleared_me",
                bucket="QBR_GOODWILL_LEDGER",
                realization_class="QBR_GOODWILL_MEMO",
                debit_hours="1.50",
                economic_value="330.00",
                provenance_entity_uid=waiver_expired,
            )
            with pytest.raises(psycopg.Error) as exc4:
                cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;")
            err4 = map_psycopg_error(exc4.value)
            assert isinstance(err4, WaiverExpiredError)
            assert err4.detail.context["age_element_id"] == 844724930131969
            cur.execute(
                "ROLLBACK TO SAVEPOINT sp_gl4; RELEASE SAVEPOINT sp_gl4; "
                "SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;"
            )

            # 5a. GL005 when service_timestamp falls outside agreements.valid_window
            cur.execute("SAVEPOINT sp_gl5a;")
            b5a = uuid.uuid4()
            _insert_ledger_row(
                cur,
                tx_batch_id=b5a,
                tenant_id=tid,
                event_id=evt_out_win,
                agreement_id=agr_signed,
                engineer_id="eng_cleared_me",
                bucket="ENGINEER_CAPACITY_SOURCE",
                credit_hours="1.00",
            )
            _insert_ledger_row(
                cur,
                tx_batch_id=b5a,
                tenant_id=tid,
                event_id=evt_out_win,
                agreement_id=agr_signed,
                engineer_id="eng_cleared_me",
                bucket="COVERED_AYCE_DELIVERY",
                debit_hours="1.00",
            )
            with pytest.raises(psycopg.Error) as exc5a:
                cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;")
            err5a = map_psycopg_error(exc5a.value)
            assert isinstance(err5a, EntitlementMismatchError)
            assert "agreement" in str(err5a.detail.context["reason"])
            cur.execute(
                "ROLLBACK TO SAVEPOINT sp_gl5a; RELEASE SAVEPOINT sp_gl5a; "
                "SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;"
            )

            # 5b. GL005 when variation lacks provenance_entity_uid or cites superseded clause
            for prov_uid in (None, clause_superseded):
                cur.execute("SAVEPOINT sp_gl5b;")
                b5b = uuid.uuid4()
                _insert_ledger_row(
                    cur,
                    tx_batch_id=b5b,
                    tenant_id=tid,
                    event_id=evt_in_win,
                    agreement_id=agr_signed,
                    engineer_id="eng_cleared_me",
                    bucket="ENGINEER_CAPACITY_SOURCE",
                    credit_hours="1.00",
                )
                _insert_ledger_row(
                    cur,
                    tx_batch_id=b5b,
                    tenant_id=tid,
                    event_id=evt_in_win,
                    agreement_id=agr_signed,
                    engineer_id="eng_cleared_me",
                    bucket="VARIATION_DRAFT_OR_APPROVED",
                    realization_class="INTERCEPTED_SALARIED_HOURS",
                    debit_hours="1.00",
                    economic_value="95.00",
                    provenance_entity_uid=prov_uid,
                )
                with pytest.raises(psycopg.Error) as exc5b:
                    cur.execute(
                        "SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;"
                    )
                err5b = map_psycopg_error(exc5b.value)
                assert isinstance(err5b, EntitlementMismatchError)
                cur.execute(
                    "ROLLBACK TO SAVEPOINT sp_gl5b; RELEASE SAVEPOINT sp_gl5b; "
                    "SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;"
                )

            # 6. GL006 net prepaid burndown + double-entry reversal restoring prepaid capacity
            b6_consume = uuid.uuid4()
            _insert_ledger_row(
                cur,
                tx_batch_id=b6_consume,
                tenant_id=tid,
                event_id=evt_in_win,
                agreement_id=agr_signed,
                engineer_id="eng_cleared_me",
                bucket="ENGINEER_CAPACITY_SOURCE",
                credit_hours="3.50",
            )
            _insert_ledger_row(
                cur,
                tx_batch_id=b6_consume,
                tenant_id=tid,
                event_id=evt_in_win,
                agreement_id=agr_signed,
                engineer_id="eng_cleared_me",
                bucket="PREPAID_BLOCK_BURNDOWN",
                debit_hours="3.50",
            )
            cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;")
            cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;")

            # Consuming another 1.00h exceeds 4.00h cap -> raises GL006
            cur.execute("SAVEPOINT sp_gl6;")
            b6_over = uuid.uuid4()
            _insert_ledger_row(
                cur,
                tx_batch_id=b6_over,
                tenant_id=tid,
                event_id=evt_in_win,
                agreement_id=agr_signed,
                engineer_id="eng_cleared_me",
                bucket="ENGINEER_CAPACITY_SOURCE",
                credit_hours="1.00",
            )
            _insert_ledger_row(
                cur,
                tx_batch_id=b6_over,
                tenant_id=tid,
                event_id=evt_in_win,
                agreement_id=agr_signed,
                engineer_id="eng_cleared_me",
                bucket="PREPAID_BLOCK_BURNDOWN",
                debit_hours="1.00",
            )
            with pytest.raises(psycopg.Error) as exc6:
                cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;")
            err6 = map_psycopg_error(exc6.value)
            assert isinstance(err6, BlockHoursExhaustedError)
            assert Decimal(str(err6.detail.context["overrun_hours"])) == Decimal("0.50")
            cur.execute(
                "ROLLBACK TO SAVEPOINT sp_gl6; RELEASE SAVEPOINT sp_gl6; "
                "SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;"
            )

            # Append double-entry reversal of 2.00h (credit PREPAID_BLOCK_BURNDOWN, debit source)
            b6_receipt = seed_domain_entity(
                cur,
                tenant_id=tid,
                entity_type="rule_undo_receipt",
                external_entity_ref="undo:b6-rev",
                valid_window="[-infinity,infinity)",
            )
            b6_rev = uuid.uuid4()
            _insert_ledger_row(
                cur,
                tx_batch_id=b6_rev,
                tenant_id=tid,
                event_id=evt_in_win,
                agreement_id=agr_signed,
                engineer_id="eng_cleared_me",
                bucket="ENGINEER_CAPACITY_SOURCE",
                debit_hours="2.00",
                provenance_entity_uid=b6_receipt,
            )
            _insert_ledger_row(
                cur,
                tx_batch_id=b6_rev,
                tenant_id=tid,
                event_id=evt_in_win,
                agreement_id=agr_signed,
                engineer_id="eng_cleared_me",
                bucket="PREPAID_BLOCK_BURNDOWN",
                credit_hours="2.00",
                provenance_entity_uid=b6_receipt,
            )
            # Now net burndown is 1.50h, so adding 2.50h (total net 4.00h <= 4.00h cap) succeeds!
            b6_after_rev = uuid.uuid4()
            _insert_ledger_row(
                cur,
                tx_batch_id=b6_after_rev,
                tenant_id=tid,
                event_id=evt_in_win,
                agreement_id=agr_signed,
                engineer_id="eng_cleared_me",
                bucket="ENGINEER_CAPACITY_SOURCE",
                credit_hours="2.50",
            )
            _insert_ledger_row(
                cur,
                tx_batch_id=b6_after_rev,
                tenant_id=tid,
                event_id=evt_in_win,
                agreement_id=agr_signed,
                engineer_id="eng_cleared_me",
                bucket="PREPAID_BLOCK_BURNDOWN",
                debit_hours="2.50",
            )
            cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;")
            cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;")

            # 7. Live PostgreSQL GL008 failing-path assertion
            cur.execute("SAVEPOINT sp_gl8;")
            with pytest.raises(psycopg.Error) as exc8:
                cur.execute("SELECT * FROM graphlode.exec_cypher(NULL);")
            err8 = map_psycopg_error(exc8.value)
            assert isinstance(err8, CypherInjectionError)
            assert err8.detail.code == "GL008"
            cur.execute("ROLLBACK TO SAVEPOINT sp_gl8; RELEASE SAVEPOINT sp_gl8;")

            aconn.rollback()
    finally:
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations "
                "WHERE engineer_id IN ("
                "'eng_cleared_me', 'eng_uncleared_me', 'eng_hidden_other_tenant'"
                ");"
            )


def test_ledger_immutability_composite_fk_and_batch_row_count_reverification(
    db_endpoints: DbEndpoints,
) -> None:
    tid = "tenant_imm_01"
    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id="eng_imm_01", allowed_tenant_ids=None)

    try:
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn,
            aconn.cursor() as cur,
        ):
            seed_tenant(cur, tenant_id=tid)
            agr1 = seed_agreement(cur, tenant_id=tid, external_agreement_ref="agr-1")
            agr2 = seed_agreement(cur, tenant_id=tid, external_agreement_ref="agr-2")
            evt1 = seed_work_event(cur, tenant_id=tid, agreement_id=agr1)

            # Composite FK (tenant_id, event_id, agreement_id) blocks mismatched agreement_id!
            cur.execute("SAVEPOINT sp_mismatch_fk;")
            with pytest.raises(psycopg.errors.ForeignKeyViolation):
                _insert_ledger_row(
                    cur,
                    tx_batch_id=uuid.uuid4(),
                    tenant_id=tid,
                    event_id=evt1,
                    agreement_id=agr2,
                    engineer_id="eng_imm_01",
                    bucket="COVERED_AYCE_DELIVERY",
                    debit_hours="1.00",
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_mismatch_fk; RELEASE SAVEPOINT sp_mismatch_fk;")

            # Insert valid 2-row batch and verify immediately
            batch_id = uuid.uuid4()
            s1, p1, h1 = _insert_ledger_row(
                cur,
                tx_batch_id=batch_id,
                tenant_id=tid,
                event_id=evt1,
                agreement_id=agr1,
                engineer_id="eng_imm_01",
                bucket="ENGINEER_CAPACITY_SOURCE",
                credit_hours="2.00",
            )
            s2, p2, h2 = _insert_ledger_row(
                cur,
                tx_batch_id=batch_id,
                tenant_id=tid,
                event_id=evt1,
                agreement_id=agr1,
                engineer_id="eng_imm_01",
                bucket="COVERED_AYCE_DELIVERY",
                debit_hours="2.00",
            )
            assert s1 < 0 and s2 < 0
            cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
            cur.execute("SET CONSTRAINTS ALL DEFERRED;")
            cur.execute(
                "SELECT tenant_seq, prev_hash, row_hash FROM graphlode.conservation_ledger "
                "WHERE tenant_id = %s AND tx_batch_id = %s ORDER BY tenant_seq ASC;",
                (tid, batch_id),
            )
            sealed_rows = cur.fetchall()
            assert len(sealed_rows) == 2
            (s1, p1, h1), (s2, p2, h2) = sealed_rows
            assert (s1, s2) == (1, 2)
            assert p1 == "0" * 64
            assert p2 == h1 and h2 != h1 and len(h2) == 64

            # Immutability: UPDATE and DELETE are blocked even if placeholder GUC is set
            cur.execute("SELECT set_config('graphlode.allow_offboard_delete', 'on', true);")
            for mut_sql in (
                "UPDATE graphlode.conservation_ledger SET economic_value = 999.00;",
                "DELETE FROM graphlode.conservation_ledger;",
            ):
                cur.execute("SAVEPOINT sp_mut_ledger;")
                with pytest.raises(psycopg.Error):
                    cur.execute(mut_sql)
                cur.execute("ROLLBACK TO SAVEPOINT sp_mut_ledger; RELEASE SAVEPOINT sp_mut_ledger;")

            # Appending a 3rd unbalanced row to the SAME tx_batch_id MUST re-verify and fail GL001
            cur.execute("SAVEPOINT sp_append_extra;")
            _insert_ledger_row(
                cur,
                tx_batch_id=batch_id,
                tenant_id=tid,
                event_id=evt1,
                agreement_id=agr1,
                engineer_id="eng_imm_01",
                bucket="COVERED_AYCE_DELIVERY",
                debit_hours="0.50",
            )
            with pytest.raises(psycopg.Error) as exc_reverify:
                cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;")
            assert isinstance(map_psycopg_error(exc_reverify.value), LedgerImbalanceError)
            cur.execute(
                "ROLLBACK TO SAVEPOINT sp_append_extra; RELEASE SAVEPOINT sp_append_extra; "
                "SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;"
            )
            aconn.rollback()
    finally:
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = 'eng_imm_01';"
            )


@settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    hours_cents=st.integers(min_value=25, max_value=800),
    delta_cents=st.integers(min_value=-200, max_value=200),
    sink_choice=st.sampled_from(
        [
            ("COVERED_AYCE_DELIVERY", None, Decimal("0.00")),
            ("PREPAID_BLOCK_BURNDOWN", None, Decimal("0.00")),
            ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("220.00")),
            ("VARIATION_DRAFT_OR_APPROVED", "INTERCEPTED_SALARIED_HOURS", Decimal("95.00")),
            ("QBR_GOODWILL_LEDGER", "QBR_GOODWILL_MEMO", Decimal("220.00")),
        ]
    ),
)
def test_hypothesis_savepoint_conservation_and_zero_sequence_gap_residue(
    db_endpoints: DbEndpoints,
    app_conn: psycopg.Connection[Any],
    hours_cents: int,
    delta_cents: int,
    sink_choice: tuple[str, str | None, Decimal],
) -> None:
    tid = "tenant_hyp_cons"
    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id="eng_hyp_cons", allowed_tenant_ids=None)

    with app_conn.cursor() as cur:
        set_tenant(cur, tid)
        cur.execute("SELECT count(*) FROM graphlode.tenants WHERE tenant_id = %s;", (tid,))
        if cur.fetchone() == (0,):
            seed_tenant(cur, tenant_id=tid)
            agr_id = seed_agreement(cur, tenant_id=tid, prepaid_hours_cap="5000.00")
            evt_id = seed_work_event(cur, tenant_id=tid, agreement_id=agr_id)
            prov_id = seed_domain_entity(cur, tenant_id=tid, entity_type="contract_clause")
        else:
            cur.execute("SELECT agreement_id FROM graphlode.agreements LIMIT 1;")
            r_a = cur.fetchone()
            assert r_a is not None
            agr_id = r_a[0] if isinstance(r_a[0], uuid.UUID) else uuid.UUID(str(r_a[0]))
            cur.execute("SELECT event_id FROM graphlode.work_events LIMIT 1;")
            r_e = cur.fetchone()
            assert r_e is not None
            evt_id = r_e[0] if isinstance(r_e[0], uuid.UUID) else uuid.UUID(str(r_e[0]))
            cur.execute("SELECT entity_uid FROM graphlode.domain_entities LIMIT 1;")
            r_p = cur.fetchone()
            assert r_p is not None
            prov_id = r_p[0] if isinstance(r_p[0], uuid.UUID) else uuid.UUID(str(r_p[0]))

        cur.execute("SELECT count(*) FROM graphlode.conservation_ledger;")
        before_row = cur.fetchone()
        assert before_row is not None
        before_count = int(before_row[0])

        src_hours = Decimal(hours_cents) / Decimal(100)
        sink_cents = max(1, hours_cents + delta_cents)
        sink_hours = Decimal(sink_cents) / Decimal(100)
        bucket, rclass, unit_rate = sink_choice
        econ_dec = (sink_hours * unit_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        econ_val = f"{econ_dec:.2f}"

        cur.execute("SAVEPOINT sp_hyp_branch;")
        batch_id = uuid.uuid4()
        _insert_ledger_row(
            cur,
            tx_batch_id=batch_id,
            tenant_id=tid,
            event_id=evt_id,
            agreement_id=agr_id,
            engineer_id="eng_hyp_cons",
            bucket="ENGINEER_CAPACITY_SOURCE",
            credit_hours=f"{src_hours:.2f}",
        )
        _insert_ledger_row(
            cur,
            tx_batch_id=batch_id,
            tenant_id=tid,
            event_id=evt_id,
            agreement_id=agr_id,
            engineer_id="eng_hyp_cons",
            bucket=bucket,
            realization_class=rclass,
            debit_hours=f"{sink_hours:.2f}",
            economic_value=econ_val,
            provenance_entity_uid=prov_id,
        )

        if src_hours == sink_hours:
            cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;")
        else:
            with pytest.raises(psycopg.Error) as exc_imb:
                cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;")
            assert isinstance(map_psycopg_error(exc_imb.value), LedgerImbalanceError)

        cur.execute(
            "ROLLBACK TO SAVEPOINT sp_hyp_branch; RELEASE SAVEPOINT sp_hyp_branch; "
            "SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;"
        )

        # Verify zero row residue AND zero tenant_seq gap on subsequent insert
        cur.execute("SELECT count(*) FROM graphlode.conservation_ledger;")
        assert cur.fetchone() == (before_count,)

        cur.execute("SAVEPOINT sp_seq_check;")
        seq_unsealed, _, _ = _insert_ledger_row(
            cur,
            tx_batch_id=uuid.uuid4(),
            tenant_id=tid,
            event_id=evt_id,
            agreement_id=agr_id,
            engineer_id="eng_hyp_cons",
            bucket="ENGINEER_CAPACITY_SOURCE",
            credit_hours="1.00",
        )
        assert seq_unsealed < 0
        cur.execute("SET CONSTRAINTS graphlode.trg_zz_seal_ledger_hash_chain IMMEDIATE;")
        cur.execute(
            "SELECT MAX(tenant_seq) FROM graphlode.conservation_ledger WHERE tenant_id = %s;",
            (tid,),
        )
        seq_row = cur.fetchone()
        assert seq_row is not None and int(seq_row[0]) == before_count + 1
        cur.execute("ROLLBACK TO SAVEPOINT sp_seq_check; RELEASE SAVEPOINT sp_seq_check;")
        cur.execute("SET CONSTRAINTS graphlode.trg_zz_seal_ledger_hash_chain DEFERRED;")


@pytest.mark.benchmark
def test_savepoint_single_branch_and_50_ticket_probe_p95_latency(
    db_endpoints: DbEndpoints,
) -> None:
    tid = "tenant_bench_01"
    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id="eng_bench_01", allowed_tenant_ids=None)

    try:
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn,
            aconn.cursor() as cur,
        ):
            seed_tenant(cur, tenant_id=tid)
            agr = seed_agreement(cur, tenant_id=tid, prepaid_hours_cap="500.00")
            evt = seed_work_event(cur, tenant_id=tid, agreement_id=agr)
            prov = seed_domain_entity(cur, tenant_id=tid, entity_type="contract_clause")
            aconn.commit()

        # Reclaim dead tuples from preceding Hypothesis fuzz tests and refresh planner statistics
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute("VACUUM ANALYZE;")

        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn,
            aconn.cursor() as cur,
        ):
            set_tenant(cur, tid)

            insert_two_legs_sql = """
                INSERT INTO graphlode.conservation_ledger (
                    tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                    engineer_id, bucket, realization_class, debit_hours, credit_hours,
                    economic_value, provenance_entity_uid, prev_hash, row_hash
                ) VALUES
                    (%s, %s, 0, %s, %s, 'eng_bench_01',
                     'ENGINEER_CAPACITY_SOURCE', NULL, 0.00, 1.00, 0.00, NULL,
                     repeat('0', 64), repeat('0', 64)),
                    (%s, %s, 0, %s, %s, 'eng_bench_01',
                     'VARIATION_DRAFT_OR_APPROVED', 'HARD_EXTERNAL_CASH', 1.00, 0.00,
                     220.00, %s, repeat('0', 64), repeat('0', 64));
            """

            def _run_client_pipeline(b_uuid: uuid.UUID) -> None:
                with aconn.pipeline():
                    cur.execute("SAVEPOINT sp_b;")
                    cur.execute(
                        insert_two_legs_sql,
                        (b_uuid, tid, evt, agr, b_uuid, tid, evt, agr, prov),
                        prepare=True,
                    )
                    cur.execute(
                        "SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;"
                    )
                    cur.execute("ROLLBACK TO SAVEPOINT sp_b;")
                    cur.execute("RELEASE SAVEPOINT sp_b;")
                    cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;")

            for _ in range(8):
                _run_client_pipeline(uuid.uuid4())

            branch_ms: list[float] = []
            for _ in range(60):
                b_id = uuid.uuid4()
                t0 = time.perf_counter()
                _run_client_pipeline(b_id)
                branch_ms.append((time.perf_counter() - t0) * 1000.0)

            p95_client = sorted(branch_ms)[int(len(branch_ms) * 0.95)]
            cpu_count = os.cpu_count() or 2
            p95_budget = 1.0 if cpu_count >= 8 else 5.0
            assert p95_client < p95_budget, (
                f"Client pipeline p95={p95_client:.3f}ms >= {p95_budget}ms (cpus={cpu_count})"
            )

            # 2. Measure 50-ticket historical regression probe inside one SAVEPOINT (<50ms p95)
            values_rows: list[str] = []
            probe_batch = uuid.uuid4()
            for _ in range(50):
                values_rows.append(
                    f"('{probe_batch}', '{tid}', 0, '{evt}', '{agr}', 'eng_bench_01', "
                    "'ENGINEER_CAPACITY_SOURCE', NULL, 0.00, 1.00, 0.00, NULL, "
                    "repeat('0', 64), repeat('0', 64))"
                )
                values_rows.append(
                    f"('{probe_batch}', '{tid}', 0, '{evt}', '{agr}', 'eng_bench_01', "
                    "'COVERED_AYCE_DELIVERY', NULL, 1.00, 0.00, 0.00, NULL, "
                    "repeat('0', 64), repeat('0', 64))"
                )
            probe_sql = (
                "SAVEPOINT sp_probe50; "
                "INSERT INTO graphlode.conservation_ledger ("
                "tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id, engineer_id, "
                "bucket, realization_class, debit_hours, credit_hours, economic_value, "
                "provenance_entity_uid, prev_hash, row_hash) VALUES "
                + ", ".join(values_rows)
                + "; SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE; "
                "ROLLBACK TO SAVEPOINT sp_probe50; "
                "RELEASE SAVEPOINT sp_probe50; "
                "SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;"
            ).encode("utf-8")

            probe_ms: list[float] = []
            for _ in range(20):
                t0 = time.perf_counter()
                cur.execute(probe_sql)
                probe_ms.append((time.perf_counter() - t0) * 1000.0)

            p95_probe = sorted(probe_ms)[int(len(probe_ms) * 0.95)]
            assert p95_probe < 50.0, f"50-ticket probe p95={p95_probe:.2f}ms >= 50ms"

            cur.execute("SELECT count(*) FROM graphlode.conservation_ledger;")
            assert cur.fetchone() == (0,)
            aconn.rollback()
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
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = 'eng_bench_01';"
            )


def test_two_tenant_concurrent_inserts_do_not_block_each_other(
    db_endpoints: DbEndpoints,
) -> None:
    t_a = "tenant_conc_a"
    t_b = "tenant_conc_b"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id="eng_conc_shared", allowed_tenant_ids=None)

    try:
        # Commit baseline tenants/agreements/events for both tenants
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as setup_conn:
            with setup_conn.cursor() as cur:
                seed_tenant(cur, tenant_id=t_a)
                agr_a = seed_agreement(cur, tenant_id=t_a)
                evt_a = seed_work_event(cur, tenant_id=t_a, agreement_id=agr_a)

                seed_tenant(cur, tenant_id=t_b)
                agr_b = seed_agreement(cur, tenant_id=t_b)
                evt_b = seed_work_event(cur, tenant_id=t_b, agreement_id=agr_b)
            setup_conn.commit()

        # Session A opens a tx for tenant_conc_a, inserts ledger rows, and stays UNCOMMITTED
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn_a,
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn_b,
        ):
            with conn_a.cursor() as cur_a:
                set_tenant(cur_a, t_a)
                b_a = uuid.uuid4()
                _insert_ledger_row(
                    cur_a,
                    tx_batch_id=b_a,
                    tenant_id=t_a,
                    event_id=evt_a,
                    agreement_id=agr_a,
                    engineer_id="eng_conc_shared",
                    bucket="ENGINEER_CAPACITY_SOURCE",
                    credit_hours="1.00",
                )
                _insert_ledger_row(
                    cur_a,
                    tx_batch_id=b_a,
                    tenant_id=t_a,
                    event_id=evt_a,
                    agreement_id=agr_a,
                    engineer_id="eng_conc_shared",
                    bucket="COVERED_AYCE_DELIVERY",
                    debit_hours="1.00",
                )

                # While conn_a holds tenant_conc_a's lock, conn_b inserts & COMMITS tenant_conc_b
                t0 = time.perf_counter()
                with conn_b.cursor() as cur_b:
                    set_tenant(cur_b, t_b)
                    cur_b.execute("SET LOCAL lock_timeout = '500ms';")
                    b_b = uuid.uuid4()
                    _insert_ledger_row(
                        cur_b,
                        tx_batch_id=b_b,
                        tenant_id=t_b,
                        event_id=evt_b,
                        agreement_id=agr_b,
                        engineer_id="eng_conc_shared",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours="2.00",
                    )
                    _insert_ledger_row(
                        cur_b,
                        tx_batch_id=b_b,
                        tenant_id=t_b,
                        event_id=evt_b,
                        agreement_id=agr_b,
                        engineer_id="eng_conc_shared",
                        bucket="COVERED_AYCE_DELIVERY",
                        debit_hours="2.00",
                    )
                conn_b.commit()
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                assert elapsed_ms < 250.0
            conn_a.rollback()
    finally:
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            for tid in (t_a, t_b):
                ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = 'eng_conc_shared';"
            )
