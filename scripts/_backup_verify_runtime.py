"""Linted & mypy-verified DR backup/restore runtime verifier invoked by backup_restore_verify.sh."""

from __future__ import annotations

import argparse
import json
import time
import uuid
from pathlib import Path
from typing import Any

import psycopg

from graphlode.db.errors import (
    ClearanceMismatchError,
    EntitlementMismatchError,
    PublicChatterLeakError,
    SopPolicyViolationError,
    TenantContextError,
    WaiverExpiredError,
    map_psycopg_error,
)
from graphlode.db.migrate import discover_function_modules, discover_migrations, run_migrations
from graphlode.sandbox.models import CandidateRuleSpec
from graphlode.sandbox.skill_store import SkillProjectionStore, compute_rule_revision_sha256


def wait_for_postgres(sock: str, mig_pw: str, *, timeout_iters: int = 80) -> None:
    dsn = f"postgresql://graphlode_migrator:{mig_pw}@/graphlode?host={sock}"
    ok = 0
    for _ in range(timeout_iters):
        try:
            with psycopg.connect(dsn, connect_timeout=2) as conn, conn.cursor() as cur:
                cur.execute("SELECT 1;")
                ok += 1
                if ok >= 3:
                    return
        except Exception:
            ok = 0
        time.sleep(0.25)
    raise SystemExit(f"PostgreSQL on socket {sock!r} failed to become ready")


def seed_source(sock: str, mig_pw: str, ctrl_pw: str, app_pw: str) -> None:
    wait_for_postgres(sock, mig_pw)
    mig_dsn = f"postgresql://graphlode_migrator:{mig_pw}@/graphlode?host={sock}"
    ctrl_dsn = f"postgresql://graphlode_control:{ctrl_pw}@/graphlode?host={sock}"
    app_dsn = f"postgresql://graphlode_app:{app_pw}@/graphlode?host={sock}"

    expected_migs = len(discover_migrations())
    expected_fns = len(discover_function_modules())
    assert expected_migs >= 15, f"Expected >= 15 migrations, discovered={expected_migs}"
    assert expected_fns >= 7, f"Expected >= 7 function modules, discovered={expected_fns}"
    applied = run_migrations(mig_dsn, app_password=app_pw, control_password=ctrl_pw)
    assert len(applied) == expected_migs + expected_fns, (
        f"Expected {expected_migs + expected_fns} migrations+functions, applied={applied}"
    )

    with psycopg.connect(ctrl_dsn, autocommit=True) as cc, cc.cursor() as ccur:
        ccur.execute(
            """
            INSERT INTO graphlode.capacity_allocations (
                engineer_id, external_system, external_engineer_ref,
                held_clearances, skill_tags, shift_minutes_free, loaded_hourly_cost
            ) VALUES (
                'eng_bak_1', 'odoo_ext', 'emp:1',
                ARRAY['DISP','NCA_CLEARED'], ARRAY['iam'], 480, 110.00
            );
            """
        )

    vec_lit = "[" + ",".join(["0.500000"] + ["0.001000"] * 1023) + "]"

    with psycopg.connect(app_dsn, autocommit=False) as ac, ac.cursor() as cur:
        for tid, curr, cal, tz in [
            ("tenant_bak_au", "AUD", "ANZ_MON_FRI", "Australia/Sydney"),
            ("tenant_bak_sa", "SAR", "KSA_SUN_THU", "Asia/Riyadh"),
        ]:
            cur.execute("SELECT set_config('graphlode.tenant_id', %s, true);", (tid,))
            cur.execute(
                """
                INSERT INTO graphlode.tenants (
                    tenant_id, external_system, external_tenant_ref,
                    currency_code, work_calendar_code, timezone_iana, required_clearances
                ) VALUES (%s, 'odoo_ext', %s, %s, %s, %s, ARRAY['DISP']);
                """,
                (tid, f"p:{tid}", curr, cal, tz),
            )
            cur.execute(
                """
                INSERT INTO graphlode.agreements (
                    tenant_id, external_system, external_agreement_ref, archetype,
                    valid_window, monthly_mrr, target_ehr_floor, prepaid_hours_cap,
                    rate_card_matrix, ruleset_status
                ) VALUES (
                    %s, 'odoo_ext', 'agr-1', 'AYCE',
                    '[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)'::tstzrange,
                    9000.00, 175.00, 20.00, '{"STANDARD":220}'::jsonb, 'SDM_SIGNED_OFF'
                ) RETURNING agreement_id;
                """,
                (tid,),
            )
            row = cur.fetchone()
            assert row is not None
            agr_id = row[0]

            cur.execute(
                """
                INSERT INTO graphlode.work_events (
                    tenant_id, agreement_id, external_system, external_source_model,
                    external_event_ref, priority_level, service_timestamp
                ) VALUES (
                    %s, %s, 'odoo_ext', 'helpdesk.ticket', 'tkt-1', 'P2', '2026-05-10T04:00:00Z'
                )
                RETURNING event_id;
                """,
                (tid, agr_id),
            )
            row = cur.fetchone()
            assert row is not None
            evt_id = row[0]

            cur.execute(
                """
                INSERT INTO graphlode.domain_entities (
                    tenant_id, external_system, external_entity_ref, entity_type,
                    schema_version, canonical_payload, valid_window, embedding
                ) VALUES (
                    %s, 'odoo_ext', 'cl-1', 'contract_clause',
                    '1.0.0', '{"title":"Out of scope AD migration"}'::jsonb,
                    '[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)'::tstzrange,
                    %s::extensions.vector(1024)
                ) RETURNING entity_uid;
                """,
                (tid, vec_lit),
            )
            row = cur.fetchone()
            assert row is not None
            ent_id = row[0]

            rule_obj = CandidateRuleSpec(
                rule_slug="backup_goodwill_rule",
                priority_levels=["P2"],
                target_bucket="QBR_GOODWILL_LEDGER",
                target_realization_class="QBR_GOODWILL_MEMO",
                markdown_doc=f"# Backup Rule for {tid}",
            )
            rule_sha = compute_rule_revision_sha256(rule_obj)
            rule_payload: dict[str, Any] = {
                "revision_sha256": rule_sha,
                "parent_entity_uid": None,
                "rule_slug": rule_obj.rule_slug,
                "rule_spec": rule_obj.model_dump(mode="json", exclude={"markdown_doc"}),
                "markdown_doc": rule_obj.markdown_doc,
            }
            cur.execute(
                """
                INSERT INTO graphlode.domain_entities (
                    tenant_id, external_system, external_entity_ref, entity_type,
                    schema_version, canonical_payload, valid_window
                ) VALUES (
                    %s, 'graphlode_local', %s, 'rule_revision',
                    '1.0.0', %s::jsonb, '[-infinity,infinity)'::tstzrange
                ) RETURNING entity_uid;
                """,
                (tid, rule_obj.rule_slug, json.dumps(rule_payload, sort_keys=True)),
            )
            row = cur.fetchone()
            assert row is not None
            rule_uid = row[0]

            batch_id = uuid.uuid4()
            cur.execute(
                """
                INSERT INTO graphlode.conservation_ledger (
                    tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                    engineer_id, bucket, realization_class, debit_hours, credit_hours,
                    economic_value, provenance_entity_uid, prev_hash, row_hash
                ) VALUES
                    (%s, %s, 0, %s, %s, 'eng_bak_1', 'ENGINEER_CAPACITY_SOURCE', NULL,
                     0.00, 2.50, 0.00, NULL, repeat('0', 64), repeat('0', 64)),
                    (
                        %s, %s, 0, %s, %s, 'eng_bak_1',
                        'VARIATION_DRAFT_OR_APPROVED', 'HARD_EXTERNAL_CASH',
                     2.50, 0.00, 550.00, %s, repeat('0', 64), repeat('0', 64));
                """,
                (batch_id, tid, evt_id, agr_id, batch_id, tid, evt_id, agr_id, ent_id),
            )

            cur.execute(
                """
                INSERT INTO graphlode_ops.outbox_queue (
                    tenant_id, event_id, agreement_id, tx_batch_id, rule_entity_uid,
                    idempotency_key, target_system, target_model, target_record_ref,
                    subtype_xmlid, is_internal, recipient_partner_ids, email_to,
                    note_body_md, status, external_receipt_ref, dispatched_at
                ) VALUES
                    (%s, %s, %s, %s, %s, 'obx-pending-1', 'odoo_ext', 'helpdesk.ticket', 'tkt-1',
                     'mail.mt_note', true, '{}'::bigint[], NULL, 'Pending internal note',
                     'PENDING', NULL, NULL),
                    (%s, %s, %s, %s, %s, 'obx-dispatched-1', 'odoo_ext', 'helpdesk.ticket', 'tkt-1',
                     'mail.mt_note', true, '{}'::bigint[], NULL, 'Dispatched internal note',
                     'DISPATCHED', 'spool://receipt-1', now());
                """,
                (
                    tid,
                    evt_id,
                    agr_id,
                    batch_id,
                    rule_uid,
                    tid,
                    evt_id,
                    agr_id,
                    batch_id,
                    rule_uid,
                ),
            )

            cur.execute(
                """
                INSERT INTO graphlode_ops.sync_cursors (
                    tenant_id, external_system, source_model,
                    last_write_date, last_external_id, synced_count
                ) VALUES (
                    %s, 'odoo_ext', 'helpdesk.ticket',
                    '2026-06-15T10:20:30Z', '105', 4
                );
                """,
                (tid,),
            )

            cur.execute(
                """
                INSERT INTO graphlode_ops.triage_queue (
                    tenant_id, queue_kind, status, idempotency_key,
                    event_id, agreement_id, rule_slug, proposed_payload
                ) VALUES
                    (%s, 'P1_P2_DEFERRED_SETTLEMENT', 'OPEN', 'p1p2:tkt-1',
                     %s, %s, NULL, '{"priority_level":"P2"}'::jsonb),
                    (%s, 'EGM_CHECK_REQUIRED', 'OPEN', 'egm:tkt-1',
                     %s, %s, NULL, '{"reason":"critic_review"}'::jsonb),
                    (%s, 'HARNESS2_RULE_PROPOSAL', 'OPEN', 'h2:backup_goodwill_rule:v2',
                     NULL, NULL, 'backup_goodwill_rule', '{"rule":{}}'::jsonb);
                """,
                (tid, evt_id, agr_id, tid, evt_id, agr_id, tid),
            )

            # Two-step DRAFT -> SDM_SIGNED_OFF lifecycle (C-B16)
            cur.execute(
                """
                INSERT INTO graphlode.tenant_sop_predicates (
                    tenant_id, agreement_id, sop_rule_code, status,
                    source_doc_sha256, applies_to_buckets,
                    condition_ast, effect, effect_params, remediation_hint
                ) VALUES (
                    %s, %s, 'SOP-BAK-ROUTINE', 'DRAFT',
                    repeat('a', 64), ARRAY['VARIATION_DRAFT_OR_APPROVED']::text[],
                    '{"op":"field_eq","source":"custom_fields","key":"work_scope","value":"in_scope_routine"}'::jsonb,
                    'FORBID_BUCKET', '{}'::jsonb,
                    'Routine scope must not bill variation.'
                )
                RETURNING predicate_id;
                """,
                (tid, agr_id),
            )
            prow = cur.fetchone()
            assert prow is not None
            cur.execute(
                """
                UPDATE graphlode.tenant_sop_predicates
                   SET status = 'SDM_SIGNED_OFF',
                       signed_doc_sha256 = source_doc_sha256,
                       signed_off_by = 'sdm@bak',
                       signed_off_at = now()
                 WHERE tenant_id = %s AND predicate_id = %s;
                """,
                (tid, prow[0]),
            )

            cur.execute(
                "SELECT graphlode.age_upsert_entity_vertex("
                "'WorkEvent', 'event_id', %s, %s::jsonb);",
                (str(evt_id), json.dumps({"ref": f"evt-{tid}"})),
            )
            assert cur.fetchone() is not None
            cur.execute(
                "SELECT graphlode.age_upsert_entity_vertex("
                "'ContractClause', 'entity_uid', %s, %s::jsonb);",
                (str(ent_id), json.dumps({"code": f"cl-{tid}"})),
            )
            assert cur.fetchone() is not None
            cur.execute(
                "SELECT graphlode.age_merge_edge("
                "'WorkEvent', 'event_id', %s, 'CITES_PROVENANCE', "
                "'ContractClause', 'entity_uid', %s, '{}'::jsonb);",
                (str(evt_id), str(ent_id)),
            )
            assert cur.fetchone() is not None

            # Seed v2.0.0 graphlode_brain Two-Tier Hybrid Graph + approved rule + audit row
            cur.execute("SELECT set_config('graphlode.access_scopes', 'org:default', true);")
            cur.execute(
                """
                INSERT INTO graphlode_brain.nodes (
                    tenant_id, node_id, node_type, external_id, display_name,
                    attributes, source_system
                ) VALUES (
                    %s, 'product:SKU-BAK', 'Product', 'SKU-BAK', 'Backup Core Server',
                    '{"list_price": 1000.0}'::jsonb, 'odoo_ext'
                );
                """,
                (tid,),
            )
            cur.execute(
                """
                INSERT INTO graphlode_brain.evidence_docs (
                    tenant_id, evidence_id, source_system, doc_type, external_id,
                    title, body_text, linked_node_id
                ) VALUES (
                    %s, 'ev:bak:pol1', 'odoo_ext', 'PolicyDoc', 'POL-BAK-1',
                    'Backup Discount Policy', 'Maximum 10%% discount for SKU-BAK.',
                    'product:SKU-BAK'
                );
                """,
                (tid,),
            )
            cur.execute(
                """
                INSERT INTO graphlode_brain.mined_rules (
                    tenant_id, rule_id, rule_kind, rule_tag, rule_title, plain_english,
                    severity, ast_predicate, source_kind, source_doc_id, status
                ) VALUES (
                    %s, 'rule_bak_qtycap', 'MUTATION_GUARD', 'product_quantity_cap',
                    'Backup Quantity Cap', 'Limit SKU-BAK to 5 units.',
                    'BLOCK',
                    '{"op":"collection_qty_cap","collection_path":"line_items","id_field":"product_id","target_id":"SKU-BAK","qty_field":"quantity","max_qty":5}'::jsonb,
                    'DOCUMENT_MINED', 'ev:bak:pol1', 'DRAFT'
                );
                """,
                (tid,),
            )
            cur.execute(
                """
                UPDATE graphlode_brain.mined_rules
                   SET status = 'CUSTOMER_APPROVED',
                       approved_by = 'sdm@bak',
                       approved_at = now()
                 WHERE tenant_id = %s AND rule_id = 'rule_bak_qtycap';
                """,
                (tid,),
            )
            cur.execute(
                """
                INSERT INTO graphlode_brain.audit_trail (
                    tenant_id, event_type, actor, subject_id, verdict, payload
                ) VALUES (
                    %s, 'RULE_SIGN_OFF_DECISION', 'sdm@bak', 'rule_bak_qtycap',
                    'CUSTOMER_APPROVED', '{"rule_id":"rule_bak_qtycap"}'::jsonb
                );
                """,
                (tid,),
            )
            ac.commit()


def verify_restored(
    sock: str,
    app_pw: str,
    ctrl_pw: str,
    blank_skills_dir: str,
    mig_pw: str,
) -> None:
    mig_dsn = f"postgresql://graphlode_migrator:{mig_pw}@/graphlode?host={sock}"
    app_dsn = f"postgresql://graphlode_app:{app_pw}@/graphlode?host={sock}"
    ctrl_dsn = f"postgresql://graphlode_control:{ctrl_pw}@/graphlode?host={sock}"
    vec_lit = "[" + ",".join(["0.500000"] + ["0.001000"] * 1023) + "]"

    with psycopg.connect(mig_dsn, autocommit=True) as mc, mc.cursor() as mcur:
        mcur.execute("SELECT count(*) FROM graphlode.schema_migrations;")
        mrow = mcur.fetchone()
        assert mrow is not None and int(mrow[0]) >= 15, f"Expected >= 15 migrations, got {mrow}"
        mcur.execute("SELECT count(*) FROM graphlode_ops.schema_functions;")
        frow = mcur.fetchone()
        assert frow is not None and int(frow[0]) >= 7, f"Expected >= 7 function modules, got {frow}"
        # Verify graphlode_brain stays revoked from graphlode_control & graphlode_graph_writer
        for restricted_role in ("graphlode_control", "graphlode_graph_writer"):
            mcur.execute(
                "SELECT has_schema_privilege(%s, 'graphlode_brain', 'USAGE');",
                (restricted_role,),
            )
            assert mcur.fetchone() == (False,), (
                f"{restricted_role} must NOT have USAGE on graphlode_brain after restore"
            )

    skill_store = SkillProjectionStore(runtime_dir=Path(blank_skills_dir))
    from typing import cast

    from psycopg_pool import ConnectionPool

    from graphlode.brain.store import project_brain_skill_md
    from graphlode.sandbox.engine import ConnectionCheckoutPool

    with ConnectionPool(conninfo=app_dsn, min_size=1, max_size=2, open=True) as brain_pool:
        for tid in ("tenant_bak_au", "tenant_bak_sa"):
            brain_proj = project_brain_skill_md(
                cast(ConnectionCheckoutPool, brain_pool), tid, skill_store=skill_store
            )
            assert brain_proj is not None, f"Brain skill recovery returned None for {tid}"
            md_text, md_path = brain_proj
            assert md_path.is_file() and "rule_bak_qtycap" in md_text

    with psycopg.connect(app_dsn, autocommit=False) as dir_ac, dir_ac.cursor() as dcur:
        dcur.execute(
            """
            SELECT tenant_id,
                   unsigned_agreements_count,
                   open_triage_count,
                   pending_outbox_count,
                   active_diagnostics_count
              FROM graphlode_ops.list_tenant_directory();
            """
        )
        dir_rows = dcur.fetchall()
        assert [r[0] for r in dir_rows] == ["tenant_bak_au", "tenant_bak_sa"], (
            f"Unexpected restored directory rows: {dir_rows}"
        )
        dcur.execute("SET LOCAL graphlode.directory_lookup = '1';")
        dcur.execute("SELECT count(*) FROM graphlode.tenants;")
        assert dcur.fetchone() == (0,), "graphlode_app bypassed FORCE RLS via directory_lookup!"
        dir_ac.rollback()

    with psycopg.connect(ctrl_dsn, autocommit=False) as ctrl_dir_c, ctrl_dir_c.cursor() as cdcur:
        try:
            cdcur.execute("SELECT * FROM graphlode_ops.list_tenant_directory();")
            raise SystemExit("Expected graphlode_control EXECUTE denial on list_tenant_directory()")
        except psycopg.errors.InsufficientPrivilege:
            pass
        ctrl_dir_c.rollback()

    with psycopg.connect(app_dsn, autocommit=False) as ac:
        with ac.cursor() as cur:
            for tid in ("tenant_bak_au", "tenant_bak_sa"):
                cur.execute("SELECT set_config('graphlode.tenant_id', %s, true);", (tid,))
                cur.execute("SELECT * FROM graphlode.verify_chain_integrity(%s);", (tid,))
                res = cur.fetchone()
                assert res == (True, 2, None, None, None), (
                    f"Chain integrity failed for {tid}: {res}"
                )
                cur.execute("SELECT * FROM graphlode.verify_chain_integrity_tail(%s);", (tid,))
                tail_res = cur.fetchone()
                assert tail_res is not None and tail_res[0] is True, (
                    f"Tail integrity failed for {tid}: {tail_res}"
                )

                cur.execute("SELECT status FROM graphlode_ops.outbox_queue ORDER BY status ASC;")
                assert cur.fetchall() == [("DISPATCHED",), ("PENDING",)]

                cur.execute("SELECT event_id, agreement_id FROM graphlode.work_events LIMIT 1;")
                ev_row = cur.fetchone()
                assert ev_row is not None
                ev_id, ag_id = ev_row

                # Verify GL009 trigger rejection survived pg_restore
                cur.execute("SAVEPOINT sp_gl009_bak;")
                try:
                    cur.execute(
                        """
                        INSERT INTO graphlode_ops.outbox_queue (
                            tenant_id, event_id, agreement_id, idempotency_key,
                            target_system, target_model, target_record_ref,
                            subtype_xmlid, is_internal, note_body_md
                        ) VALUES (
                            %s, %s, %s, 'leak-bak',
                            'odoo_ext', 'helpdesk.ticket', 'tkt-1',
                            'mail.mt_comment', false, 'leak'
                        );
                        """,
                        (tid, ev_id, ag_id),
                    )
                    raise SystemExit("Expected GL009 trigger rejection on restored outbox_queue")
                except psycopg.Error as exc:
                    assert isinstance(map_psycopg_error(exc), PublicChatterLeakError)
                cur.execute("ROLLBACK TO SAVEPOINT sp_gl009_bak; RELEASE SAVEPOINT sp_gl009_bak;")

                # Verify GL005 economic_value trigger survived pg_restore
                cur.execute(
                    "SELECT entity_uid FROM graphlode.domain_entities "
                    "WHERE entity_type = 'contract_clause' AND tx_superseded_at IS NULL LIMIT 1;"
                )
                cl_row = cur.fetchone()
                assert cl_row is not None
                cl_uid_bak = cl_row[0]
                for imm_before in (False, True):
                    fab_batch = uuid.uuid4()
                    cur.execute("SAVEPOINT sp_gl005_rate_bak;")
                    try:
                        if imm_before:
                            cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
                        cur.execute(
                            """
                            INSERT INTO graphlode.conservation_ledger (
                                tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                                engineer_id, bucket, realization_class, debit_hours, credit_hours,
                                economic_value, provenance_entity_uid, prev_hash, row_hash
                            ) VALUES
                                (%s, %s, 0, %s, %s, 'eng_bak_1', 'ENGINEER_CAPACITY_SOURCE', NULL,
                                 0.00, 1.00, 0.00, NULL, repeat('0', 64), repeat('0', 64)),
                                (
                        %s, %s, 0, %s, %s, 'eng_bak_1',
                        'VARIATION_DRAFT_OR_APPROVED', 'HARD_EXTERNAL_CASH',
                                 1.00, 0.00, 999999.00, %s, repeat('0', 64), repeat('0', 64));
                            """,
                            (
                                fab_batch,
                                tid,
                                ev_id,
                                ag_id,
                                fab_batch,
                                tid,
                                ev_id,
                                ag_id,
                                cl_uid_bak,
                            ),
                        )
                        if not imm_before:
                            cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
                        raise SystemExit("Expected GL005 rejection on fabricated economic_value")
                    except psycopg.Error as exc:
                        assert isinstance(map_psycopg_error(exc), EntitlementMismatchError)
                    cur.execute(
                        "ROLLBACK TO SAVEPOINT sp_gl005_rate_bak; "
                        "RELEASE SAVEPOINT sp_gl005_rate_bak; "
                        "SET CONSTRAINTS ALL DEFERRED;"
                    )

                cur.execute("SELECT * FROM graphlode_ops.probe_candidate_batches('[]'::jsonb);")
                assert cur.fetchall() == []

                # Verify restored graphlode_brain audit chain, SAVEPOINT rule & fail-closed doc gate
                cur.execute("SELECT set_config('graphlode.access_scopes', 'org:default', true);")
                cur.execute("SELECT * FROM graphlode_brain.verify_brain_audit_chain(%s);", (tid,))
                brain_chain = cur.fetchone()
                assert brain_chain == (True, 1, None, None, None), (
                    f"Restored graphlode_brain audit chain failed for {tid}: {brain_chain}"
                )
                cur.execute(
                    "SELECT * FROM graphlode_brain.verify_brain_audit_chain_tail(%s);",
                    (tid,),
                )
                brain_tail = cur.fetchone()
                assert brain_tail is not None and brain_tail[0] is True, (
                    f"Restored graphlode_brain tail verification failed for {tid}: {brain_tail}"
                )
                cur.execute(
                    """
                    SELECT rule_id, violation_code
                      FROM graphlode_brain.sp_verify_payload(
                          %s,
                          '{"line_items":[{"product_id":"SKU-BAK","quantity":9}]}'::jsonb
                      );
                    """,
                    (tid,),
                )
                assert cur.fetchall() == [("rule_bak_qtycap", "CB_QUANTITY_CAP_EXCEEDED")]
                cur.execute(
                    """
                    SELECT violation_code
                      FROM graphlode_brain.sp_verify_data_access(
                          %s, 'EXTERNAL_CUSTOMER', 'c1', 'EVIDENCE_DOC', 'ev:bak:pol1'
                      );
                    """,
                    (tid,),
                )
                assert cur.fetchall() == [("CB_CONFIDENTIAL_INTERNAL_DOC",)]

                cur.execute(
                    "SELECT source_model, last_external_id, synced_count "
                    "FROM graphlode_ops.sync_cursors;"
                )
                assert cur.fetchall() == [("helpdesk.ticket", "105", 4)]

                cur.execute("SAVEPOINT sp_gl007_sc_bak;")
                try:
                    cur.execute(
                        """
                        INSERT INTO graphlode_ops.sync_cursors (
                            tenant_id, external_system, source_model,
                            last_write_date, last_external_id, synced_count
                        ) VALUES (
                            'tenant_wrong_ctx', 'odoo_ext', 'sale.order',
                            '2026-06-15T10:00:00Z', '1', 1
                        );
                        """
                    )
                    raise SystemExit("Expected GL007 trigger rejection on restored sync_cursors")
                except psycopg.Error as exc:
                    assert isinstance(map_psycopg_error(exc), TenantContextError)
                cur.execute(
                    "ROLLBACK TO SAVEPOINT sp_gl007_sc_bak; RELEASE SAVEPOINT sp_gl007_sc_bak;"
                )

                cur.execute(
                    "SELECT queue_kind, status FROM graphlode_ops.triage_queue "
                    "ORDER BY queue_kind ASC;"
                )
                assert cur.fetchall() == [
                    ("EGM_CHECK_REQUIRED", "OPEN"),
                    ("HARNESS2_RULE_PROPOSAL", "OPEN"),
                    ("P1_P2_DEFERRED_SETTLEMENT", "OPEN"),
                ]

                cur.execute("SELECT sop_rule_code, status FROM graphlode.tenant_sop_predicates;")
                assert cur.fetchall() == [("SOP-BAK-ROUTINE", "SDM_SIGNED_OFF")]

                # Live GL010 check on restored tenant_sop_predicates
                cur.execute("SAVEPOINT sp_gl010_bak;")
                try:
                    cur.execute(
                        """
                        INSERT INTO graphlode.work_events (
                            tenant_id, agreement_id, external_system, external_source_model,
                            external_event_ref, priority_level, service_timestamp, custom_fields
                        ) VALUES (
                            %s, %s, 'odoo_ext', 'helpdesk.ticket',
                            'tkt-sop-bak', 'P3', '2026-05-11T04:00:00Z',
                            '{"work_scope":"in_scope_routine"}'::jsonb
                        ) RETURNING event_id;
                        """,
                        (tid, ag_id),
                    )
                    sev_r = cur.fetchone()
                    assert sev_r is not None
                    sop_ev = sev_r[0]
                    sop_batch = uuid.uuid4()
                    cur.execute(
                        """
                        INSERT INTO graphlode.conservation_ledger (
                            tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                            engineer_id, bucket, realization_class, debit_hours, credit_hours,
                            economic_value, provenance_entity_uid, prev_hash, row_hash
                        ) VALUES
                            (%s, %s, 0, %s, %s, 'eng_bak_1', 'ENGINEER_CAPACITY_SOURCE', NULL,
                             0.00, 1.00, 0.00, NULL, repeat('0', 64), repeat('0', 64)),
                            (
                        %s, %s, 0, %s, %s, 'eng_bak_1',
                        'VARIATION_DRAFT_OR_APPROVED', 'HARD_EXTERNAL_CASH',
                             1.00, 0.00, 220.00, %s, repeat('0', 64), repeat('0', 64));
                        """,
                        (sop_batch, tid, sop_ev, ag_id, sop_batch, tid, sop_ev, ag_id, cl_uid_bak),
                    )
                    cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
                    raise SystemExit("Expected GL010 rejection on restored tenant_sop_predicates")
                except psycopg.Error as exc:
                    assert isinstance(map_psycopg_error(exc), SopPolicyViolationError)
                cur.execute(
                    "ROLLBACK TO SAVEPOINT sp_gl010_bak; "
                    "RELEASE SAVEPOINT sp_gl010_bak; "
                    "SET CONSTRAINTS ALL DEFERRED;"
                )

                # Verify pgvector HNSW search survived pg_restore
                cur.execute(
                    """
                    SELECT external_entity_ref
                      FROM graphlode.domain_entities
                     WHERE embedding IS NOT NULL AND tx_superseded_at IS NULL
                     ORDER BY embedding <=> %s::extensions.vector(1024)
                     LIMIT 1;
                    """,
                    (vec_lit,),
                )
                assert cur.fetchone() == ("cl-1",)

                # Verify Apache AGE graph & graphlode_graph_writer survived pg_restore
                cur.execute(
                    """
                    SELECT * FROM graphlode.exec_cypher(
                        'MATCH (e:WorkEvent)-[:CITES_PROVENANCE]->(c:ContractClause) '
                        'RETURN {ref: e.ref, code: c.code}'
                    );
                    """
                )
                cypher_rows = cur.fetchall()
                assert len(cypher_rows) == 1, (
                    f"Expected 1 restored edge for {tid}, got {cypher_rows}"
                )
                assert f"evt-{tid}" in str(cypher_rows[0][0])

                cur.execute(
                    "SELECT graphlode.age_upsert_entity_vertex("
                    "'Runbook', 'entity_uid', %s, %s::jsonb);",
                    (str(uuid.uuid4()), json.dumps({"slug": f"rb-post-{tid}"})),
                )
                assert cur.fetchone() is not None

                # Assert DR restore preserved C-B01 least-privilege on graphlode_graph_writer
                cur.execute(
                    """
                    SELECT pg_catalog.has_table_privilege(
                               'graphlode_graph_writer',
                               'graphlode.conservation_ledger',
                               'SELECT'
                           ),
                           pg_catalog.has_table_privilege(
                               'graphlode_graph_writer',
                               'ag_catalog.ag_graph',
                               'INSERT, UPDATE, DELETE'
                           ),
                           EXISTS (
                               SELECT 1
                                 FROM pg_catalog.pg_proc p
                                 JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                                WHERE n.nspname = 'ag_catalog'
                                  AND p.proname IN (
                                      'create_graph', 'drop_graph', 'alter_graph',
                                      'create_vlabel', 'create_elabel', 'drop_label',
                                      'alter_label', 'load_labels_from_file',
                                      'load_edges_from_file'
                                  )
                                  AND pg_catalog.has_function_privilege(
                                      'graphlode_graph_writer', p.oid, 'EXECUTE'
                                  )
                           ),
                           pg_catalog.has_function_privilege(
                               'graphlode_graph_writer',
                               'graphlode.deprovision_tenant_graph(text)',
                               'EXECUTE'
                           );
                    """
                )
                privs = cur.fetchone()
                assert privs == (False, False, False, False), (
                    f"DR restore violated graphlode_graph_writer least-privilege: {privs}"
                )

        recovered = skill_store.reconcile_tenant_skills(ac, "tenant_bak_au")
        assert len(recovered) == 1 and recovered[0].exists()
        proj = skill_store.read_projected_skill("tenant_bak_au", "backup_goodwill_rule")
        assert proj is not None and "Backup Rule for tenant_bak_au" in proj.markdown_doc

        with ac.cursor() as cur:
            cur.execute("SELECT set_config('graphlode.tenant_id', 'tenant_post_restore', true);")
            cur.execute(
                """
                INSERT INTO graphlode.tenants (
                    tenant_id, external_system, external_tenant_ref,
                    currency_code, work_calendar_code, timezone_iana
                ) VALUES (
                    'tenant_post_restore', 'odoo_ext', 'p:post', 'NZD',
                    'ANZ_MON_FRI', 'Pacific/Auckland'
                );
                """
            )
            cur.execute(
                """
                INSERT INTO graphlode.agreements (
                    tenant_id, external_system, external_agreement_ref, archetype,
                    valid_window, monthly_mrr, target_ehr_floor, prepaid_hours_cap,
                    rate_card_matrix, ruleset_status
                ) VALUES (
                    'tenant_post_restore', 'odoo_ext', 'agr-post', 'AYCE',
                    '[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)'::tstzrange,
                    5000.00, 150.00, 10.00, '{"STANDARD":200}'::jsonb, 'SDM_SIGNED_OFF'
                ) RETURNING agreement_id;
                """
            )
            pa_r = cur.fetchone()
            assert pa_r is not None
            post_agr = pa_r[0]
            cur.execute(
                """
                INSERT INTO graphlode.work_events (
                    tenant_id, agreement_id, external_system, external_source_model,
                    external_event_ref, priority_level, service_timestamp
                ) VALUES (
                    'tenant_post_restore', %s, 'odoo_ext', 'helpdesk.ticket',
                    'tkt-post', 'P3', '2026-06-01T00:00:00Z'
                ) RETURNING event_id;
                """,
                (post_agr,),
            )
            pe_r = cur.fetchone()
            assert pe_r is not None
            post_ev = pe_r[0]
            cur.execute(
                "SELECT graphlode.age_upsert_entity_vertex("
                "'Waiver', 'entity_uid', %s, '{}'::jsonb);",
                (str(uuid.uuid4()),),
            )
            assert cur.fetchone() is not None
            cur.execute("SELECT set_config('graphlode.access_scopes', 'org:default', true);")
            cur.execute(
                """
                INSERT INTO graphlode_brain.nodes (
                    tenant_id, node_id, node_type, external_id, display_name,
                    attributes, source_system
                ) VALUES (
                    'tenant_post_restore', 'node:post:1', 'Account', 'POST-1',
                    'Post Restore Account', '{}'::jsonb, 'odoo_ext'
                );
                """
            )
            cur.execute(
                """
                INSERT INTO graphlode_brain.audit_trail (
                    tenant_id, event_type, actor, subject_id, verdict, payload
                ) VALUES (
                    'tenant_post_restore', 'POST_RESTORE_TEST', 'sdm@bak',
                    'node:post:1', 'OK', '{}'::jsonb
                );
                """
            )
        ac.commit()

    # Verify COMMERCIAL_APPROVER GL004/GL003 & deprovision_tenant_graph post-restore
    with psycopg.connect(ctrl_dsn, autocommit=False) as cc, cc.cursor() as ccur:
        ccur.execute(
            """
            INSERT INTO graphlode.capacity_allocations (
                engineer_id, external_system, external_engineer_ref,
                staff_role, partner_ref, commercial_partner_ref,
                held_clearances, skill_tags, shift_minutes_free, loaded_hourly_cost
            ) VALUES (
                'aa_approver_bak', 'odoo_ext', 'approver:99',
                'COMMERCIAL_APPROVER', 'res.partner:99', 'res.partner:900',
                '{}'::text[], '{}'::text[], 0, 1.00
            );
            """
        )
        ccur.execute("SAVEPOINT sp_0012_cust_partner;")
        try:
            ccur.execute(
                """
                INSERT INTO graphlode.capacity_allocations (
                    engineer_id, external_system, external_engineer_ref,
                    staff_role, partner_ref, commercial_partner_ref,
                    held_clearances, skill_tags, shift_minutes_free, loaded_hourly_cost
                ) VALUES (
                    'aa_bad_cust_bak', 'odoo_ext', 'approver:bad',
                    'COMMERCIAL_APPROVER', 'res.partner:501', 'p:tenant_bak_au',
                    '{}'::text[], '{}'::text[], 0, 1.00
                );
                """
            )
            raise SystemExit("Expected GL004 rejection for customer-tenant partner in staff roster")
        except psycopg.Error as exc:
            assert isinstance(map_psycopg_error(exc), WaiverExpiredError)
        ccur.execute(
            "ROLLBACK TO SAVEPOINT sp_0012_cust_partner; RELEASE SAVEPOINT sp_0012_cust_partner;"
        )
        cc.commit()

    with psycopg.connect(app_dsn, autocommit=False) as ac_12, ac_12.cursor() as c12:
        c12.execute("SELECT set_config('graphlode.tenant_id', 'tenant_post_restore', true);")
        c12.execute("SAVEPOINT sp_gl003;")
        try:
            bad_b = uuid.uuid4()
            c12.execute(
                """
                INSERT INTO graphlode.conservation_ledger (
                    tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                    engineer_id, bucket, realization_class, debit_hours, credit_hours,
                    economic_value, provenance_entity_uid, prev_hash, row_hash
                ) VALUES
                    (
                        %s, 'tenant_post_restore', 0, %s, %s, 'aa_approver_bak',
                        'ENGINEER_CAPACITY_SOURCE', NULL,
                     0.00, 1.00, 0.00, NULL, repeat('0', 64), repeat('0', 64)),
                    (
                        %s, 'tenant_post_restore', 0, %s, %s, 'aa_approver_bak',
                        'COVERED_AYCE_DELIVERY', NULL,
                     1.00, 0.00, 0.00, NULL, repeat('0', 64), repeat('0', 64));
                """,
                (bad_b, post_ev, post_agr, bad_b, post_ev, post_agr),
            )
            c12.execute("SET CONSTRAINTS ALL IMMEDIATE;")
            raise SystemExit("Expected GL003 rejection for COMMERCIAL_APPROVER engineer_id")
        except psycopg.Error as exc:
            assert isinstance(map_psycopg_error(exc), ClearanceMismatchError)
        c12.execute("ROLLBACK TO SAVEPOINT sp_gl003; RELEASE SAVEPOINT sp_gl003;")
        ac_12.rollback()

    with psycopg.connect(ctrl_dsn, autocommit=False) as cc2, cc2.cursor() as ccur2:
        ccur2.execute("SELECT graphlode.deprovision_tenant_graph('tenant_post_restore');")
        cc2.commit()

    # Verify deprovision_tenant_graph purged all graphlode_brain rows for tenant_post_restore
    with psycopg.connect(mig_dsn, autocommit=True) as mc2, mc2.cursor() as mcur2:
        for tbl in (
            "nodes",
            "edges",
            "evidence_docs",
            "process_maps",
            "mined_rules",
            "audit_trail",
            "audit_checkpoints",
        ):
            mcur2.execute(
                f"SELECT count(*) FROM graphlode_brain.{tbl} "
                "WHERE tenant_id = 'tenant_post_restore';"
            )
            assert mcur2.fetchone() == (0,), (
                f"graphlode_brain.{tbl} still has rows after deprovision_tenant_graph!"
            )

    print(
        "  OK: Restored SHA-256 chains, graphlode_brain FORCE RLS/SAVEPOINT/audit chains, "
        "tail checkpoints, outbox RLS/GL009, GL010, graphlode_graph_writer AGE graphs, "
        ".md skill recovery, and offboarding verified."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts/_backup_verify_runtime.py")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_wait = sub.add_parser("wait")
    p_wait.add_argument("sock")
    p_wait.add_argument("mig_pw")

    p_seed = sub.add_parser("seed")
    p_seed.add_argument("sock")
    p_seed.add_argument("mig_pw")
    p_seed.add_argument("ctrl_pw")
    p_seed.add_argument("app_pw")

    p_ver = sub.add_parser("verify")
    p_ver.add_argument("sock")
    p_ver.add_argument("app_pw")
    p_ver.add_argument("ctrl_pw")
    p_ver.add_argument("blank_skills_dir")
    p_ver.add_argument("mig_pw")

    args = parser.parse_args(argv)
    if args.cmd == "wait":
        wait_for_postgres(args.sock, args.mig_pw)
    elif args.cmd == "seed":
        seed_source(args.sock, args.mig_pw, args.ctrl_pw, args.app_pw)
    elif args.cmd == "verify":
        verify_restored(args.sock, args.app_pw, args.ctrl_pw, args.blank_skills_dir, args.mig_pw)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
