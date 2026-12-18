"""Failing-first multi-tenant RLS, 4-role boundary, GiST, partial-HNSW, and AGE isolation tests."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from graphlode.db.errors import TenantContextError, map_psycopg_error
from tests.conftest import (
    DbEndpoints,
    seed_agreement,
    seed_domain_entity,
    seed_engineer,
    seed_tenant,
    seed_work_event,
    set_tenant,
)


def _basis_vec(index: int, secondary: float = 0.0) -> list[float]:
    vec = [0.0001] * 1024
    vec[index % 1024] = 1.0
    vec[(index + 1) % 1024] = secondary
    return vec


def test_unset_or_invalid_tenant_context_fails_closed_and_invalid_timezone_raises_gl007(
    app_conn: psycopg.Connection[Any],
) -> None:
    with app_conn.cursor() as cur:
        # Unset GUC -> 0 rows returned on SELECT across all 5 tenant-scoped tables
        for tbl in (
            "tenants",
            "agreements",
            "work_events",
            "domain_entities",
            "conservation_ledger",
        ):
            cur.execute(f"SELECT count(*) FROM graphlode.{tbl};")
            row = cur.fetchone()
            assert row is not None and row[0] == 0

        # Unset GUC -> INSERT raises GL007 (TenantContextError)
        cur.execute("SAVEPOINT sp_unset;")
        with pytest.raises(psycopg.Error) as exc_info:
            cur.execute(
                """
                INSERT INTO graphlode.tenants (
                    tenant_id, external_system, external_tenant_ref,
                    currency_code, work_calendar_code, timezone_iana
                )
                VALUES (
                    'tenant_unset_1', 'odoo_ext', 'p:1',
                    'AUD', 'ANZ_MON_FRI', 'Australia/Sydney'
                );
                """
            )
        mapped = map_psycopg_error(exc_info.value)
        assert isinstance(mapped, TenantContextError)
        assert mapped.detail.code == "GL007"
        cur.execute("ROLLBACK TO SAVEPOINT sp_unset; RELEASE SAVEPOINT sp_unset;")

        # Invalid IANA timezone -> raises GL007
        set_tenant(cur, "tenant_bad_tz")
        cur.execute("SAVEPOINT sp_bad_tz;")
        with pytest.raises(psycopg.Error) as exc_info_tz:
            cur.execute(
                """
                INSERT INTO graphlode.tenants (
                    tenant_id, external_system, external_tenant_ref,
                    currency_code, work_calendar_code, timezone_iana
                )
                VALUES (
                    'tenant_bad_tz', 'odoo_ext', 'p:bad',
                    'AUD', 'ANZ_MON_FRI', 'Mars/Olympus_Mons'
                );
                """
            )
        mapped_tz = map_psycopg_error(exc_info_tz.value)
        assert isinstance(mapped_tz, TenantContextError)
        assert mapped_tz.detail.context.get("reason") == "invalid_timezone_iana"
        cur.execute("ROLLBACK TO SAVEPOINT sp_bad_tz; RELEASE SAVEPOINT sp_bad_tz;")


def test_cross_tenant_rls_and_composite_fk_isolation_with_aud_and_nzd(
    app_conn: psycopg.Connection[Any],
) -> None:
    with app_conn.cursor() as cur:
        seed_tenant(
            cur,
            tenant_id="tenant_au_rls",
            currency_code="AUD",
            timezone_iana="Australia/Sydney",
        )
        agr_au = seed_agreement(cur, tenant_id="tenant_au_rls", external_agreement_ref="agr-au")
        seed_work_event(cur, tenant_id="tenant_au_rls", agreement_id=agr_au)
        seed_domain_entity(cur, tenant_id="tenant_au_rls", external_entity_ref="cl-au")

        # Switch session to NZD tenant (verifying NZD currency acceptance under CA-05)
        seed_tenant(
            cur,
            tenant_id="tenant_nz_rls",
            currency_code="NZD",
            timezone_iana="Pacific/Auckland",
        )
        agr_nz = seed_agreement(cur, tenant_id="tenant_nz_rls", external_agreement_ref="agr-nz")

        # Tenant NZ sees strictly 1 row (its own) in tenants/agreements, 0 in events/entities
        cur.execute("SELECT tenant_id FROM graphlode.tenants;")
        assert cur.fetchall() == [("tenant_nz_rls",)]
        cur.execute("SELECT agreement_id FROM graphlode.agreements;")
        assert cur.fetchall() == [(agr_nz,)]
        cur.execute("SELECT count(*) FROM graphlode.work_events;")
        assert cur.fetchone() == (0,)
        cur.execute("SELECT count(*) FROM graphlode.domain_entities;")
        assert cur.fetchone() == (0,)

        # Cross-tenant composite FK link (NZ work_event pointing to AU agreement_id) MUST fail
        cur.execute("SAVEPOINT sp_cross_fk;")
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            seed_work_event(
                cur,
                tenant_id="tenant_nz_rls",
                agreement_id=agr_au,
                external_event_ref="tkt-cross",
            )
        cur.execute("ROLLBACK TO SAVEPOINT sp_cross_fk; RELEASE SAVEPOINT sp_cross_fk;")

        # Mutating tenant_id on an existing row MUST raise GL007
        cur.execute("SAVEPOINT sp_mut_tid;")
        with pytest.raises(psycopg.Error) as exc_mut:
            cur.execute(
                "UPDATE graphlode.agreements "
                "SET tenant_id = 'tenant_au_rls' WHERE agreement_id = %s;",
                (agr_nz,),
            )
        assert isinstance(map_psycopg_error(exc_mut.value), TenantContextError)
        cur.execute("ROLLBACK TO SAVEPOINT sp_mut_tid; RELEASE SAVEPOINT sp_mut_tid;")


def test_agreements_gist_non_overlap_and_valid_window_bounds(
    app_conn: psycopg.Connection[Any],
) -> None:
    with app_conn.cursor() as cur:
        seed_tenant(cur, tenant_id="tenant_gist_01")
        seed_agreement(
            cur,
            tenant_id="tenant_gist_01",
            external_agreement_ref="msa-2026",
            valid_window="[2026-01-01T00:00:00Z,2026-07-01T00:00:00Z)",
        )
        # Adjacent half-open window succeeds
        seed_agreement(
            cur,
            tenant_id="tenant_gist_01",
            external_agreement_ref="msa-2026",
            valid_window="[2026-07-01T00:00:00Z,2027-01-01T00:00:00Z)",
        )

        # Overlapping window for same (tenant_id, external_system, ref) fails GiST
        cur.execute("SAVEPOINT sp_overlap;")
        with pytest.raises(psycopg.errors.ExclusionViolation):
            seed_agreement(
                cur,
                tenant_id="tenant_gist_01",
                external_agreement_ref="msa-2026",
                valid_window="[2026-06-01T00:00:00Z,2026-08-01T00:00:00Z)",
            )
        cur.execute("ROLLBACK TO SAVEPOINT sp_overlap; RELEASE SAVEPOINT sp_overlap;")

        # Empty or lower-unbounded window fails CHECK
        for bad_window in ("empty", "(,2027-01-01T00:00:00Z)"):
            cur.execute("SAVEPOINT sp_bad_win;")
            with pytest.raises(psycopg.errors.CheckViolation):
                seed_agreement(
                    cur,
                    tenant_id="tenant_gist_01",
                    external_agreement_ref=f"msa-{bad_window}",
                    valid_window=bad_window,
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_bad_win; RELEASE SAVEPOINT sp_bad_win;")


def test_domain_entities_supersession_and_partial_hnsw_rls_recall(
    app_conn: psycopg.Connection[Any],
) -> None:
    with app_conn.cursor() as cur:
        # Large Tenant B: 300 active embedded runbooks (>98% of table) clustered near dim 0
        seed_tenant(cur, tenant_id="tenant_bulk_b")
        for idx in range(300):
            seed_domain_entity(
                cur,
                tenant_id="tenant_bulk_b",
                entity_type="runbook",
                external_entity_ref=f"rb-b-{idx}",
                embedding=_basis_vec(0, secondary=0.001 * (idx + 1)),
            )

        # Small Tenant A (<1% of table): test bi-temporal supersession + top-3 ANN recall under RLS
        seed_tenant(cur, tenant_id="tenant_small_a")
        uid_v1 = seed_domain_entity(
            cur,
            tenant_id="tenant_small_a",
            entity_type="contract_clause",
            external_entity_ref="clause-9.1",
        )

        # Duplicate active external_entity_ref fails uq_domain_entities_ext_ref
        cur.execute("SAVEPOINT sp_dup_active;")
        with pytest.raises(psycopg.errors.UniqueViolation):
            seed_domain_entity(
                cur,
                tenant_id="tenant_small_a",
                entity_type="contract_clause",
                external_entity_ref="clause-9.1",
            )
        cur.execute("ROLLBACK TO SAVEPOINT sp_dup_active; RELEASE SAVEPOINT sp_dup_active;")

        # Supersede v1 -> inserting active v2 succeeds!
        cur.execute(
            "UPDATE graphlode.domain_entities SET tx_superseded_at = now() WHERE entity_uid = %s;",
            (uid_v1,),
        )
        uid_v2 = seed_domain_entity(
            cur,
            tenant_id="tenant_small_a",
            entity_type="contract_clause",
            external_entity_ref="clause-9.1",
        )
        assert uid_v2 != uid_v1

        # Seed 2 superseded Tenant A runbooks + 3 active Tenant A runbooks near dim 0
        for s_idx in range(2):
            seed_domain_entity(
                cur,
                tenant_id="tenant_small_a",
                entity_type="runbook",
                external_entity_ref=f"rb-a-old-{s_idx}",
                tx_superseded_at="2026-03-01T00:00:00Z",
                embedding=_basis_vec(0, secondary=0.0001),
            )

        expected_active: set[uuid.UUID] = set()
        for a_idx in range(3):
            expected_active.add(
                seed_domain_entity(
                    cur,
                    tenant_id="tenant_small_a",
                    entity_type="runbook",
                    external_entity_ref=f"rb-a-live-{a_idx}",
                    embedding=_basis_vec(0, secondary=0.05 * (a_idx + 1)),
                )
            )

        query_literal = "[" + ",".join(f"{v:.6f}" for v in _basis_vec(0)) + "]"
        latencies_ms: list[float] = []
        rows: list[tuple[Any, ...]] = []
        for _ in range(25):
            t0 = time.perf_counter()
            cur.execute(
                """
                SELECT entity_uid
                FROM graphlode.domain_entities
                WHERE tenant_id = 'tenant_small_a'
                  AND entity_type = 'runbook'
                  AND embedding IS NOT NULL
                  AND tx_superseded_at IS NULL
                  AND '2026-06-15T00:00:00Z'::timestamptz <@ valid_window
                ORDER BY embedding <=> %s::extensions.vector(1024)
                LIMIT 3;
                """,
                (query_literal,),
            )
            rows = cur.fetchall()
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)

        returned_uids = {
            r[0] if isinstance(r[0], uuid.UUID) else uuid.UUID(str(r[0])) for r in rows
        }
        assert returned_uids == expected_active
        p95_ms = sorted(latencies_ms)[int(len(latencies_ms) * 0.95)]
        assert p95_ms < 20.0, f"Partial HNSW + GiST p95={p95_ms:.2f}ms exceeded 20ms budget"


def test_capacity_allocations_role_separation_and_zero_guc_escalation(
    db_endpoints: DbEndpoints,
) -> None:
    # Seed engineers via dedicated control-plane role (committed inside try/finally cleanup)
    with psycopg.connect(db_endpoints.control_dsn, autocommit=False) as ctrl_conn:
        try:
            with ctrl_conn.cursor() as ccur:
                seed_engineer(
                    ccur,
                    engineer_id="eng_global_test",
                    held_clearances=["DISP", "NESA_CLEARED"],
                    allowed_tenant_ids=None,
                )
                seed_engineer(
                    ccur,
                    engineer_id="eng_only_au",
                    held_clearances=["DISP"],
                    allowed_tenant_ids=["tenant_cap_au"],
                )
            ctrl_conn.commit()

            with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
                with aconn.cursor() as acur:
                    # Setting arbitrary two-part placeholder GUCs MUST NOT grant write access
                    acur.execute("SELECT set_config('graphlode.practice_sync', 'on', true);")
                    acur.execute(
                        "SELECT set_config('graphlode.allow_offboard_delete', 'on', true);"
                    )

                    # Unset tenant_id -> 0 engineers visible even with practice_sync='on'
                    acur.execute("SELECT count(*) FROM graphlode.capacity_allocations;")
                    assert acur.fetchone() == (0,)

                    for write_sql in (
                        """
                        INSERT INTO graphlode.capacity_allocations (
                            engineer_id, external_system, external_engineer_ref,
                            shift_minutes_free, loaded_hourly_cost
                        ) VALUES ('eng_hack', 'odoo_ext', 'e:hack', 60, 10.00);
                        """,
                        "UPDATE graphlode.capacity_allocations SET held_clearances = ARRAY['ALL'];",
                        "DELETE FROM graphlode.capacity_allocations;",
                    ):
                        acur.execute("SAVEPOINT sp_cap_write;")
                        with pytest.raises(psycopg.errors.InsufficientPrivilege):
                            acur.execute(write_sql)
                        acur.execute(
                            "ROLLBACK TO SAVEPOINT sp_cap_write; RELEASE SAVEPOINT sp_cap_write;"
                        )

                    # Tenant AU sees both global and AU-allowlisted engineers
                    set_tenant(acur, "tenant_cap_au")
                    acur.execute(
                        """
                        SELECT engineer_id FROM graphlode.capacity_allocations
                        WHERE engineer_id IN ('eng_global_test', 'eng_only_au')
                        ORDER BY engineer_id;
                        """
                    )
                    assert acur.fetchall() == [("eng_global_test",), ("eng_only_au",)]

                    # Tenant KSA sees ONLY global engineer (AU-allowlisted hidden by RLS)
                    set_tenant(acur, "tenant_cap_ksa")
                    acur.execute(
                        """
                        SELECT engineer_id FROM graphlode.capacity_allocations
                        WHERE engineer_id IN ('eng_global_test', 'eng_only_au')
                        ORDER BY engineer_id;
                        """
                    )
                    assert acur.fetchall() == [("eng_global_test",)]
                aconn.rollback()
        finally:
            with (
                psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
                mconn.cursor() as mcur,
            ):
                mcur.execute(
                    "DELETE FROM graphlode.capacity_allocations "
                    "WHERE engineer_id IN ('eng_global_test', 'eng_only_au');"
                )


def test_age_privilege_revocation_exec_cypher_savepoint_and_deprovisioning(
    db_endpoints: DbEndpoints,
) -> None:
    t_a = "tenant_age_alpha"
    t_b = "tenant_age_bravo"

    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
        try:
            with aconn.cursor() as cur:
                seed_tenant(
                    cur,
                    tenant_id=t_a,
                    currency_code="AED",
                    work_calendar_code="UAE_MON_FRI_FRI_PRAYER",
                    timezone_iana="Asia/Dubai",
                )
                agr_a = seed_agreement(cur, tenant_id=t_a)
                seed_work_event(cur, tenant_id=t_a, agreement_id=agr_a)
                seed_domain_entity(cur, tenant_id=t_a)

                seed_tenant(
                    cur,
                    tenant_id=t_b,
                    currency_code="SAR",
                    work_calendar_code="KSA_SUN_THU",
                    timezone_iana="Asia/Riyadh",
                )
                agr_b = seed_agreement(cur, tenant_id=t_b)
                seed_work_event(cur, tenant_id=t_b, agreement_id=agr_b)
            aconn.commit()

            with (
                psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
                cconn.cursor() as ccur,
            ):
                seed_engineer(
                    ccur,
                    engineer_id="eng_offboard_check",
                    allowed_tenant_ids=[t_a, t_b],
                )

            with aconn.cursor() as cur:
                set_tenant(cur, t_a)

                # Direct ag_catalog calls and direct ag_<tenant_b> reads MUST be denied
                for forbidden_sql in (
                    "SELECT ag_catalog.create_graph('ag_rogue');",
                    f"SELECT ag_catalog.drop_graph('ag_{t_b}', true);",
                    f"SELECT * FROM ag_{t_b}._ag_label_vertex;",
                    f"SELECT graphlode.deprovision_tenant_graph('{t_b}');",
                ):
                    cur.execute("SAVEPOINT sp_forbid;")
                    with pytest.raises(psycopg.errors.InsufficientPrivilege):
                        cur.execute(forbidden_sql)
                    cur.execute("ROLLBACK TO SAVEPOINT sp_forbid; RELEASE SAVEPOINT sp_forbid;")

                # exec_cypher without tenant_id raises GL007
                cur.execute("SELECT set_config('graphlode.tenant_id', '', true);")
                cur.execute("SAVEPOINT sp_no_tid_cyp;")
                with pytest.raises(psycopg.Error) as exc_cyp:
                    cur.execute("SELECT * FROM graphlode.exec_cypher('MATCH (n) RETURN count(n)');")
                assert isinstance(map_psycopg_error(exc_cyp.value), TenantContextError)
                cur.execute("ROLLBACK TO SAVEPOINT sp_no_tid_cyp; RELEASE SAVEPOINT sp_no_tid_cyp;")

                # Bind tenant_a: create vertex with ;, $env$, and Arabic $ع$ in params & literals
                set_tenant(cur, t_a)
                params_json = json.dumps(
                    {"note": "cmd1; cmd2; $PATH$ $$ $cypher$ $ع$ waiver approved"}
                )
                cur.execute(
                    """
                    SELECT * FROM graphlode.exec_cypher(
                        'CREATE (w:Waiver {code: "W;1-$var$", note: $note}) RETURN w.note',
                        %s::ag_catalog.agtype
                    );
                    """,
                    (params_json,),
                )
                created_row = cur.fetchone()
                assert created_row is not None
                assert "$cypher$" in str(created_row[0])

                # Speculative SAVEPOINT Cypher mutation rolls back cleanly with zero residue
                cur.execute("SAVEPOINT sp_cypher_branch;")
                cur.execute(
                    "SELECT * FROM graphlode.exec_cypher("
                    '\'CREATE (e:WorkEvent {ref: "temp-sp"})'
                    '-[:WAIVES]->(w:Waiver {code: "temp"}) RETURN e.ref\''
                    ");"
                )
                assert cur.fetchone() is not None
                cur.execute(
                    "ROLLBACK TO SAVEPOINT sp_cypher_branch; RELEASE SAVEPOINT sp_cypher_branch;"
                )

                cur.execute("SELECT * FROM graphlode.exec_cypher('MATCH (n) RETURN count(n)');")
                count_a = cur.fetchone()
                assert count_a is not None and int(str(count_a[0])) == 1

                # Switch to tenant_b -> sees 0 vertices from tenant_a
                set_tenant(cur, t_b)
                cur.execute("SELECT * FROM graphlode.exec_cypher('MATCH (n) RETURN count(n)');")
                count_b = cur.fetchone()
                assert count_b is not None and int(str(count_b[0])) == 0
            aconn.commit()

            # Zero-SSH offboarding via graphlode_control purges tenant_a without touching tenant_b
            with psycopg.connect(db_endpoints.control_dsn, autocommit=False) as cconn:
                with cconn.cursor() as ccur:
                    ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (t_a,))
                    ccur.execute(
                        "SELECT allowed_tenant_ids FROM graphlode.capacity_allocations "
                        "WHERE engineer_id = 'eng_offboard_check';"
                    )
                    assert ccur.fetchone() == ([t_b],)
                cconn.commit()

            with (
                psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
                mconn.cursor() as mcur,
            ):
                mcur.execute(
                    "SELECT count(*) FROM pg_namespace WHERE nspname = %s;",
                    (f"ag_{t_a}",),
                )
                assert mcur.fetchone() == (0,)
                mcur.execute(
                    "SELECT count(*) FROM pg_namespace WHERE nspname = %s;",
                    (f"ag_{t_b}",),
                )
                assert mcur.fetchone() == (1,)
                mcur.execute(
                    "SELECT count(*) FROM graphlode.tenants WHERE tenant_id = %s;",
                    (t_a,),
                )
                assert mcur.fetchone() == (0,)
                mcur.execute(
                    "SELECT count(*) FROM graphlode.tenants WHERE tenant_id = %s;",
                    (t_b,),
                )
                assert mcur.fetchone() == (1,)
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
                    "DELETE FROM graphlode.capacity_allocations "
                    "WHERE engineer_id = 'eng_offboard_check';"
                )


@settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    adversarial_payload=st.text(
        alphabet=st.sampled_from(
            list("abcdefghijklmnopqrstuvwxyz0123456789$;'\"\\-_(){}[] \n\tعé")
        ),
        min_size=1,
        max_size=80,
    )
)
def test_hypothesis_exec_cypher_parameterized_adversarial_inputs_never_leak_or_break_out(
    app_conn: psycopg.Connection[Any],
    adversarial_payload: str,
) -> None:
    with app_conn.cursor() as cur:
        cur.execute("SAVEPOINT sp_hyp_age;")
        try:
            cur.execute("SELECT count(*) FROM graphlode.tenants WHERE tenant_id = 'tenant_hyp_a';")
            if cur.fetchone() == (0,):
                seed_tenant(cur, tenant_id="tenant_hyp_a")
            else:
                set_tenant(cur, "tenant_hyp_a")

            params = json.dumps({"txt": adversarial_payload})
            cur.execute(
                """
                SELECT * FROM graphlode.exec_cypher(
                    'CREATE (p:ChatterPromise {body: $txt}) RETURN p.body',
                    %s::ag_catalog.agtype
                );
                """,
                (params,),
            )
            row = cur.fetchone()
            assert row is not None
            assert json.loads(str(row[0])) == adversarial_payload
        finally:
            cur.execute("ROLLBACK TO SAVEPOINT sp_hyp_age; RELEASE SAVEPOINT sp_hyp_age;")


def test_exec_cypher_blocks_pg_function_escape_and_cross_tenant_destruction(
    db_endpoints: DbEndpoints,
) -> None:
    """C-B01 regression: exec_cypher runs as graphlode_graph_writer and rejects PG calls."""
    t_a = "tenant_cb01_a"
    t_b = "tenant_cb01_b"
    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
        try:
            with aconn.cursor() as cur:
                seed_tenant(cur, tenant_id=t_a)
                seed_tenant(cur, tenant_id=t_b)
                set_tenant(cur, t_a)
                agr_a = seed_agreement(cur, tenant_id=t_a)
                ev_a = seed_work_event(cur, tenant_id=t_a, agreement_id=agr_a)
                rb_a = seed_domain_entity(cur, tenant_id=t_a, entity_type="runbook")
            aconn.commit()

            with aconn.cursor() as cur:
                set_tenant(cur, t_a)
                # Every PG function escape / destructive Cypher clause MUST fail with GL008
                for attack in (
                    f"RETURN ag_catalog.drop_graph('ag_{t_b}', true)",
                    f"RETURN graphlode.deprovision_tenant_graph('{t_b}')",
                    "RETURN pg_catalog.set_config('graphlode.tenant_id', 'tenant_cb01_b', true)",
                    "RETURN pg_read_file('/etc/passwd')",
                    "MATCH (n) DETACH DELETE n",
                    "MATCH (n) DELETE n",
                    "LOAD 'age'",
                    "CALL ag_catalog.drop_graph('ag_x', true)",
                    "// '\nMATCH (n) DETACH DELETE n RETURN count(n) // '",
                    (
                        '// "\nRETURN pg_catalog.query_to_xml('
                        f"'SELECT id FROM ag_{t_b}.\"ContractClause\"', false, true, '') // \""
                    ),
                    "RETURN query_to_xml('SELECT 1', false, true, '')",
                    "RETURN table_to_xml('graphlode.tenants', false, true, '')",
                    "/* comment */ MATCH (n) RETURN count(n)",
                    "RETURN `pg_catalog`.`query_to_xml`('SELECT 1', false, true, '')",
                    "RETURN `query_to_xml`('SELECT 1', false, true, '')",
                    "WITH 'a\n' AS x MATCH (n) DETACH DELETE n RETURN '\nb'",
                    "WITH 1 AS `a'` MATCH (n) DETACH DELETE n RETURN `b'`",
                    "MATCH (n) RETURN 'unclosed",
                ):
                    cur.execute("SAVEPOINT sp_cb01_atk;")
                    with pytest.raises(psycopg.Error) as exc_atk:
                        cur.execute("SELECT * FROM graphlode.exec_cypher(%s);", (attack,))
                    mapped = map_psycopg_error(exc_atk.value)
                    assert mapped is not None and mapped.detail.code == "GL008", (
                        f"Expected GL008 for {attack!r}, got {mapped}"
                    )
                    cur.execute("ROLLBACK TO SAVEPOINT sp_cb01_atk; RELEASE SAVEPOINT sp_cb01_atk;")

                # Verify graphlode_graph_writer cannot access tables or drop_graph directly
                cur.execute(
                    """
                    SELECT pg_catalog.has_table_privilege(
                               'graphlode_graph_writer',
                               'graphlode.conservation_ledger',
                               'SELECT'
                           ),
                           pg_catalog.has_function_privilege(
                               'graphlode_graph_writer',
                               'ag_catalog.drop_graph(name, boolean)',
                               'EXECUTE'
                           ),
                           pg_catalog.has_function_privilege(
                               'graphlode_graph_writer',
                               'graphlode.deprovision_tenant_graph(text)',
                               'EXECUTE'
                           );
                    """
                )
                privs = cur.fetchone()
                assert privs == (False, False, False)

                # Fixed-SQL parameterized AGE stored procs work cleanly
                cur.execute(
                    "SELECT graphlode.age_upsert_entity_vertex(%s, %s, %s, %s::jsonb);",
                    ("WorkEvent", "event_id", str(ev_a), json.dumps({"external_event_ref": "T-1"})),
                )
                eid1 = cur.fetchone()
                assert eid1 is not None and isinstance(eid1[0], str) and len(eid1[0]) > 0

                cur.execute(
                    "SELECT * FROM graphlode.age_batch_upsert_entities(%s, %s, %s::jsonb);",
                    (
                        "CIAsset",
                        "ci_ref",
                        json.dumps([{"key_val": "CI-CORE-01", "props": {"ci_ref": "CI-CORE-01"}}]),
                    ),
                )
                batch_rows = cur.fetchall()
                assert len(batch_rows) == 1 and batch_rows[0][0] == "CI-CORE-01"

                cur.execute(
                    "SELECT graphlode.age_upsert_entity_vertex(%s, %s, %s, %s::jsonb);",
                    ("Runbook", "entity_uid", str(rb_a), json.dumps({"title": "Restart VPN"})),
                )
                cur.execute(
                    "SELECT graphlode.age_upsert_entity_vertex(%s, %s, %s, %s::jsonb);",
                    ("Agreement", "agreement_id", str(agr_a), json.dumps({"archetype": "AYCE"})),
                )
                cur.execute(
                    "SELECT graphlode.age_merge_edge(%s, %s, %s, %s, %s, %s, %s, %s::jsonb);",
                    (
                        "WorkEvent",
                        "event_id",
                        str(ev_a),
                        "AFFECTS_CI",
                        "CIAsset",
                        "ci_ref",
                        "CI-CORE-01",
                        "{}",
                    ),
                )
                cur.execute(
                    "SELECT graphlode.age_merge_edge(%s, %s, %s, %s, %s, %s, %s, %s::jsonb);",
                    (
                        "Runbook",
                        "entity_uid",
                        str(rb_a),
                        "AFFECTS_CI",
                        "CIAsset",
                        "ci_ref",
                        "CI-CORE-01",
                        "{}",
                    ),
                )
                cur.execute(
                    "SELECT graphlode.age_merge_edge(%s, %s, %s, %s, %s, %s, %s, %s::jsonb);",
                    (
                        "Agreement",
                        "agreement_id",
                        str(agr_a),
                        "GOVERNS",
                        "WorkEvent",
                        "event_id",
                        str(ev_a),
                        "{}",
                    ),
                )

                cur.execute("SELECT * FROM graphlode.age_fetch_work_event_ci_context(%s);", (ev_a,))
                ci_rows = cur.fetchall()
                assert ci_rows == [("CI-CORE-01", str(rb_a), str(agr_a))]

                # Confirm tenant_b graph remained untouched!
                set_tenant(cur, t_b)
                cur.execute("SELECT * FROM graphlode.exec_cypher('MATCH (n) RETURN count(n)');")
                cnt = cur.fetchone()
                assert cnt is not None and int(str(cnt[0])) == 0
            aconn.commit()
        finally:
            with (
                psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
                cconn.cursor() as ccur,
            ):
                for tid in (t_a, t_b):
                    ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
