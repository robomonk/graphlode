"""Failing-first tests for GL009 non-leakage, graphlode_ops.outbox_queue RLS, and OutboxWorker."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from graphlode.db import PublicChatterLeakError, TenantContextError, map_psycopg_error
from graphlode.sandbox.models import OutboxClaimedItem, OutboxNoteInput
from graphlode.sandbox.outbox import (
    LocalSpoolTransport,
    OutboxService,
    OutboxWorker,
    assert_internal_chatter_safe,
)
from tests.conftest import (
    DbEndpoints,
    seed_agreement,
    seed_domain_entity,
    seed_tenant,
    seed_work_event,
    set_tenant,
)


class _FlakyOrRacingTransport:
    """Deterministic transport double supporting failure retries and Undo race injection."""

    def __init__(
        self,
        *,
        fail_times: int = 0,
        on_deliver_hook: Any | None = None,
    ) -> None:
        self.fail_times = fail_times
        self.calls: list[OutboxClaimedItem] = []
        self.on_deliver_hook = on_deliver_hook

    def deliver(self, item: OutboxClaimedItem) -> str:
        assert_internal_chatter_safe(item)
        self.calls.append(item)
        if self.on_deliver_hook is not None:
            self.on_deliver_hook(item)
        if len(self.calls) <= self.fail_times:
            raise RuntimeError("odoo_rpc_timeout: simulated 503")
        return f"odoo_msg_{len(self.calls)}"


def test_schema_graphlode_keeps_strictly_six_core_tables_and_outbox_enforces_force_rls(
    db_endpoints: DbEndpoints,
    app_conn: psycopg.Connection[Any],
) -> None:
    with app_conn.cursor() as cur:
        cur.execute(
            """
            SELECT tablename
              FROM pg_catalog.pg_tables
             WHERE schemaname = 'graphlode'
               AND tablename <> 'schema_migrations'
             ORDER BY tablename;
            """
        )
        tables = [r[0] for r in cur.fetchall()]
        assert tables == [
            "agreements",
            "capacity_allocations",
            "conservation_ledger",
            "domain_entities",
            "tenant_sop_predicates",
            "tenants",
            "work_events",
        ]

        # Unset tenant_id -> 0 rows on SELECT, GL007 on INSERT
        cur.execute("SELECT count(*) FROM graphlode_ops.outbox_queue;")
        row = cur.fetchone()
        assert row is not None and row[0] == 0

        seed_tenant(cur, tenant_id="tenant_obx_a", currency_code="AUD")
        agr_a = seed_agreement(cur, tenant_id="tenant_obx_a")
        evt_a = seed_work_event(cur, tenant_id="tenant_obx_a", agreement_id=agr_a)

        seed_tenant(cur, tenant_id="tenant_obx_b", currency_code="NZD")
        agr_b = seed_agreement(cur, tenant_id="tenant_obx_b")
        _ = seed_work_event(cur, tenant_id="tenant_obx_b", agreement_id=agr_b)

        set_tenant(cur, "tenant_obx_a")
        cur.execute(
            """
            INSERT INTO graphlode_ops.outbox_queue (
                tenant_id, event_id, agreement_id, idempotency_key,
                target_system, target_model, target_record_ref, note_body_md
            ) VALUES (
                'tenant_obx_a', %s, %s, 'idem-a-1',
                'odoo_ext', 'helpdesk.ticket', '101', 'Internal margin triage note'
            ) RETURNING outbox_id;
            """,
            (evt_a, agr_a),
        )
        obx_row = cur.fetchone()
        assert obx_row is not None
        obx_id = obx_row[0]

        # Cross-tenant visibility and update blocked by FORCE RLS
        set_tenant(cur, "tenant_obx_b")
        cur.execute("SELECT count(*) FROM graphlode_ops.outbox_queue;")
        assert cur.fetchone() == (0,)
        cur.execute(
            "UPDATE graphlode_ops.outbox_queue SET status = 'DISPATCHED' WHERE outbox_id = %s;",
            (obx_id,),
        )
        assert cur.rowcount == 0

        # Mismatched tenant_id on INSERT raises GL007
        cur.execute("SAVEPOINT sp_gl007;")
        with pytest.raises(psycopg.Error) as exc_gl007:
            cur.execute(
                """
                INSERT INTO graphlode_ops.outbox_queue (
                    tenant_id, event_id, agreement_id, idempotency_key,
                    target_system, target_model, target_record_ref, note_body_md
                ) VALUES (
                    'tenant_obx_a', %s, %s, 'idem-cross',
                    'odoo_ext', 'helpdesk.ticket', '101', 'Cross-tenant attempt'
                );
                """,
                (evt_a, agr_a),
            )
        assert isinstance(map_psycopg_error(exc_gl007.value), TenantContextError)
        cur.execute("ROLLBACK TO SAVEPOINT sp_gl007; RELEASE SAVEPOINT sp_gl007;")

        # Direct DELETE as graphlode_app is denied
        set_tenant(cur, "tenant_obx_a")
        cur.execute("SAVEPOINT sp_del;")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(
                "DELETE FROM graphlode_ops.outbox_queue WHERE outbox_id = %s;",
                (obx_id,),
            )
        cur.execute("ROLLBACK TO SAVEPOINT sp_del; RELEASE SAVEPOINT sp_del;")


@settings(max_examples=100, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    bad_subtype=st.sampled_from(["mail.mt_comment", "mail.mt_activities", "", "public"]),
    is_internal=st.booleans(),
    recipients=st.lists(st.integers(min_value=1, max_value=99999), max_size=4),
    email_to=st.one_of(st.none(), st.sampled_from(["cfo@client.com", "portal@partner.ae"])),
    mode=st.sampled_from(["subtype", "internal", "recipients", "email"]),
)
def test_hypothesis_python_preflight_guard_rejects_any_non_internal_chatter_payload(
    bad_subtype: str,
    is_internal: bool,
    recipients: list[int],
    email_to: str | None,
    mode: str,
) -> None:
    evt_id = uuid.uuid4()
    agr_id = uuid.uuid4()
    subtype_val = bad_subtype if mode == "subtype" else "mail.mt_note"
    internal_val = False if mode == "internal" else is_internal
    recip_val = (recipients or [42]) if mode == "recipients" else []
    email_val = (email_to or "leak@client.com") if mode == "email" else None

    note = OutboxNoteInput(
        event_id=evt_id,
        agreement_id=agr_id,
        idempotency_key="fuzz-1",
        target_system="odoo_ext",
        target_model="helpdesk.ticket",
        target_record_ref="900",
        subtype_xmlid=subtype_val,
        is_internal=internal_val,
        recipient_partner_ids=recip_val,
        email_to=email_val,
        note_body_md="Internal variation draft",
    )

    with pytest.raises(PublicChatterLeakError) as exc_info:
        assert_internal_chatter_safe(note, tenant_id="tenant_fuzz")

    assert exc_info.value.detail.code == "GL009"
    assert exc_info.value.explain()["code"] == "GL009"


def test_sql_gl009_trigger_rejects_direct_insert_and_update_leaks_with_json_detail(
    app_conn: psycopg.Connection[Any],
) -> None:
    with app_conn.cursor() as cur:
        seed_tenant(
            cur,
            tenant_id="tenant_gl009_sql",
            currency_code="AED",
            work_calendar_code="UAE_MON_FRI_FRI_PRAYER",
            timezone_iana="Asia/Dubai",
        )
        agr_id = seed_agreement(cur, tenant_id="tenant_gl009_sql")
        evt_id = seed_work_event(cur, tenant_id="tenant_gl009_sql", agreement_id=agr_id)
        set_tenant(cur, "tenant_gl009_sql")

        bad_cases: list[tuple[str, bool, list[int], str | None]] = [
            ("mail.mt_comment", True, [], None),
            ("mail.mt_note", False, [], None),
            ("mail.mt_note", True, [501], None),
            ("mail.mt_note", True, [], "client@portal.ae"),
        ]
        for idx, (sub, is_int, recips, email) in enumerate(bad_cases):
            cur.execute("SAVEPOINT sp_bad_ins;")
            with pytest.raises(psycopg.Error) as exc_ins:
                cur.execute(
                    """
                    INSERT INTO graphlode_ops.outbox_queue (
                        tenant_id, event_id, agreement_id, idempotency_key,
                        target_system, target_model, target_record_ref,
                        subtype_xmlid, is_internal, recipient_partner_ids, email_to, note_body_md
                    ) VALUES (
                        'tenant_gl009_sql', %s, %s, %s,
                        'odoo_ext', 'helpdesk.ticket', '55',
                        %s, %s, %s::bigint[], %s, 'Draft note'
                    );
                    """,
                    (evt_id, agr_id, f"bad-{idx}", sub, is_int, recips, email),
                )
            mapped = map_psycopg_error(exc_ins.value)
            assert isinstance(mapped, PublicChatterLeakError)
            assert mapped.detail.code == "GL009"
            assert mapped.detail.tenant_id == "tenant_gl009_sql"
            cur.execute("ROLLBACK TO SAVEPOINT sp_bad_ins; RELEASE SAVEPOINT sp_bad_ins;")

        # Valid insert succeeds, then mutating to external via UPDATE raises GL009
        cur.execute(
            """
            INSERT INTO graphlode_ops.outbox_queue (
                tenant_id, event_id, agreement_id, idempotency_key,
                target_system, target_model, target_record_ref, note_body_md
            ) VALUES (
                'tenant_gl009_sql', %s, %s, 'good-1',
                'odoo_ext', 'helpdesk.ticket', '55', 'Safe internal note'
            ) RETURNING outbox_id;
            """,
            (evt_id, agr_id),
        )
        row = cur.fetchone()
        assert row is not None
        good_id = row[0]

        cur.execute("SAVEPOINT sp_bad_upd;")
        with pytest.raises(psycopg.Error) as exc_upd:
            cur.execute(
                "UPDATE graphlode_ops.outbox_queue "
                "SET email_to = 'leak@client.ae' WHERE outbox_id = %s;",
                (good_id,),
            )
        assert isinstance(map_psycopg_error(exc_upd.value), PublicChatterLeakError)
        cur.execute("ROLLBACK TO SAVEPOINT sp_bad_upd; RELEASE SAVEPOINT sp_bad_upd;")


def test_outbox_three_phase_drain_local_spool_dead_letter_undo_race_and_offboarding(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    tid = f"tenant_drain_{uuid.uuid4().hex[:8]}"
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, currency_code="AUD")
                agr_id = seed_agreement(cur, tenant_id=tid)
                evt_id = seed_work_event(cur, tenant_id=tid, agreement_id=agr_id)
                rule_uid = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="rule_revision",
                    external_system="graphlode_local",
                    external_entity_ref="ad_exclusion",
                )
            conn.commit()

        svc = OutboxService(app_dsn=db_endpoints.app_dsn, default_grace_seconds=0)

        # 1. LocalSpoolTransport delivery under archive-pov layout
        obx_spool_id = svc.enqueue_note(
            tenant_id=tid,
            tx_batch_id=uuid.uuid4(),
            note=OutboxNoteInput(
                event_id=evt_id,
                agreement_id=agr_id,
                rule_entity_uid=rule_uid,
                idempotency_key="spool-1",
                target_system="archive_spool",
                target_model="helpdesk.ticket",
                target_record_ref="701",
                note_body_md="Spool internal variation note",
                grace_seconds=0,
            ),
        )
        spool_transport = LocalSpoolTransport(runtime_dir=tmp_path)
        spool_worker = OutboxWorker(app_dsn=db_endpoints.app_dsn, transport=spool_transport)
        res_spool = spool_worker.drain_tenant_batch(tenant_id=tid)
        assert res_spool.claimed_count == 1
        assert res_spool.dispatched_count == 1

        spool_file = tmp_path / ".graphlode" / "runtime" / "outbox_spool" / tid / "notes.jsonl"
        assert spool_file.exists()
        lines = [json.loads(ln) for ln in spool_file.read_text(encoding="utf-8").splitlines()]
        assert len(lines) == 1
        assert lines[0]["outbox_id"] == str(obx_spool_id)
        assert lines[0]["subtype_xmlid"] == "mail.mt_note"

        # 2. Retry + DEAD_LETTER transition when max_attempts=1 fails
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    """
                    INSERT INTO graphlode_ops.outbox_queue (
                        tenant_id, event_id, agreement_id, idempotency_key,
                        target_system, target_model, target_record_ref,
                        note_body_md, max_attempts, deliver_after
                    ) VALUES (
                        %s, %s, %s, 'dead-1',
                        'odoo_ext', 'helpdesk.ticket', '702',
                        'Will fail once to dead-letter', 1, now()
                    );
                    """,
                    (tid, evt_id, agr_id),
                )
            conn.commit()

        fail_worker = OutboxWorker(
            app_dsn=db_endpoints.app_dsn,
            transport=_FlakyOrRacingTransport(fail_times=5),
        )
        res_fail = fail_worker.drain_tenant_batch(tenant_id=tid)
        assert res_fail.claimed_count == 1
        assert res_fail.dead_lettered_count == 1

        # 3. Undo race during Phase B: row marked CANCELLED_BY_UNDO mid-delivery queues 1 retraction
        race_obx_id = svc.enqueue_note(
            tenant_id=tid,
            tx_batch_id=uuid.uuid4(),
            note=OutboxNoteInput(
                event_id=evt_id,
                agreement_id=agr_id,
                rule_entity_uid=rule_uid,
                idempotency_key="race-1",
                target_system="odoo_ext",
                target_model="helpdesk.ticket",
                target_record_ref="703",
                note_body_md="Note racing with SDM Undo",
                grace_seconds=0,
            ),
        )

        def _simulate_concurrent_undo(claimed: OutboxClaimedItem) -> None:
            # Proves Phase B holds zero row lock on outbox_queue!
            with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as uconn:
                with uconn.cursor() as ucur:
                    ucur.execute("SET LOCAL lock_timeout = '200ms';")
                    set_tenant(ucur, tid)
                    ucur.execute(
                        """
                        UPDATE graphlode_ops.outbox_queue
                           SET status = 'CANCELLED_BY_UNDO', cancelled_at = now()
                         WHERE outbox_id = %s;
                        """,
                        (claimed.outbox_id,),
                    )
                uconn.commit()

        race_worker = OutboxWorker(
            app_dsn=db_endpoints.app_dsn,
            transport=_FlakyOrRacingTransport(on_deliver_hook=_simulate_concurrent_undo),
        )
        res_race = race_worker.drain_tenant_batch(tenant_id=tid)
        assert res_race.claimed_count == 1
        assert res_race.retracted_race_count == 1

        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn, conn.cursor() as cur:
            set_tenant(cur, tid)
            cur.execute(
                """
                SELECT idempotency_key, status, supersedes_outbox_id, note_body_md
                  FROM graphlode_ops.outbox_queue
                 WHERE supersedes_outbox_id = %s;
                """,
                (race_obx_id,),
            )
            retract_row = cur.fetchone()
            assert retract_row is not None
            assert retract_row[0] == f"undo:{race_obx_id}"
            assert retract_row[1] == "PENDING"
            assert retract_row[2] == race_obx_id
            assert "[SUPERSEDED BY SDM UNDO]" in retract_row[3]
    finally:
        # 4. Offboarding purges outbox_queue (including self-referential supersedes_outbox_id)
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
                "SELECT count(*) FROM graphlode_ops.outbox_queue WHERE tenant_id = %s;",
                (tid,),
            )
            assert mcur.fetchone() == (0,)
