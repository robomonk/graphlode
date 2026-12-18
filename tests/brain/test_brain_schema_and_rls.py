"""Wave 1 DB tests: 0015 schema, FORCE RLS, AST validator, SAVEPOINTs & audit chain."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

import psycopg
import pytest

from graphlode.db import (
    LOCK_DOMAIN_BRAIN_AUDIT,
    LOCK_DOMAIN_LEDGER,
    LOCK_DOMAIN_METADATA,
    LOCK_DOMAIN_OPS,
    SopPolicyViolationError,
    TenantContextError,
    map_psycopg_error,
    tenant_transaction,
    validate_access_scopes,
)
from graphlode.sandbox.engine import ConnectionCheckoutPool
from tests.conftest import DbEndpoints, seed_tenant, set_tenant


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _set_brain_ctx(
    cur: psycopg.Cursor[Any],
    tenant_id: str,
    scopes: str = "org:default",
) -> None:
    set_tenant(cur, tenant_id)
    cur.execute("SELECT pg_catalog.set_config('graphlode.access_scopes', %s, true);", (scopes,))


def _sha256_json(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def test_tx_lock_domains_and_access_scope_validation() -> None:
    assert (
        LOCK_DOMAIN_METADATA,
        LOCK_DOMAIN_LEDGER,
        LOCK_DOMAIN_OPS,
        LOCK_DOMAIN_BRAIN_AUDIT,
    ) == (1, 0, 2, 3)
    assert validate_access_scopes(["org:default", "dept:sales", "org:default"]) == (
        "org:default",
        "dept:sales",
    )
    with pytest.raises(ValueError, match="at least one valid scope"):
        validate_access_scopes([])
    with pytest.raises(ValueError, match="Invalid access_scope"):
        validate_access_scopes(["bad,comma"])
    with pytest.raises(ValueError, match="Invalid access_scope"):
        validate_access_scopes(["NO_UPPER:scope"])


def test_migration_0015_and_function_70_applied_and_role_isolated(
    db_endpoints: DbEndpoints,
) -> None:
    with psycopg.connect(db_endpoints.migrator_dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT version FROM graphlode.schema_migrations WHERE version = '0015';")
        assert cur.fetchone() == ("0015",)
        cur.execute(
            "SELECT module_name FROM graphlode_ops.schema_functions "
            "WHERE module_name = '70_company_brain_savepoint.sql';"
        )
        assert cur.fetchone() == ("70_company_brain_savepoint.sql",)

        cur.execute(
            """
            SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
              FROM pg_catalog.pg_class c
              JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'graphlode_brain' AND c.relkind = 'r'
             ORDER BY c.relname;
            """
        )
        rows = cur.fetchall()
        assert [r[0] for r in rows] == [
            "audit_trail",
            "edges",
            "evidence_docs",
            "mined_rules",
            "nodes",
            "process_maps",
        ]
        assert all(r[1] and r[2] for r in rows)

    with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("SELECT 1 FROM graphlode_brain.nodes LIMIT 1;")
        conn.rollback()


def test_rls_cross_tenant_and_access_scope_isolation_preserves_org_default_rules(
    db_endpoints: DbEndpoints,
) -> None:
    t_a = _uid("brain_a")
    t_b = _uid("brain_b")
    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=2)
    try:
        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=t_a)
            seed_tenant(cur, tenant_id=t_b)
            conn.commit()

        cap_ast = json.dumps(
            {
                "op": "tiered_cap",
                "collection_path": "line_items",
                "group_by": "product_id",
                "basis": "quantity",
                "value_field": "discount_pct",
                "base_max": 0,
                "tiers": [{"min_value": 5, "max_allowed": 5}],
            }
        )
        with tenant_transaction(
            pool, t_a, access_scopes=("org:default", "dept:sales", "dept:hr"), commit=True
        ) as (_, cur):
            cur.execute(
                """
                INSERT INTO graphlode_brain.nodes (
                    tenant_id, node_id, node_type, external_id,
                    display_name, source_system, access_scope
                )
                VALUES
                    (%s, 'n:sales', 'Account', 'a1', 'Sales Acct', 'odoo_ext', 'dept:sales'),
                    (%s, 'n:hr', 'Account', 'a2', 'HR Acct', 'odoo_ext', 'dept:hr');
                """,
                (t_a, t_a),
            )
            cur.execute(
                """
                INSERT INTO graphlode_brain.mined_rules (
                    tenant_id, rule_id, rule_kind, rule_tag, rule_title, severity,
                    ast_predicate, source_kind, access_scope, status
                )
                VALUES (
                    %s, 'rule_global_cap', 'MUTATION_GUARD', 'volume_discount_cap',
                    'Org-wide cap', 'BLOCK', %s::jsonb, 'DOCUMENT_MINED', 'org:default', 'DRAFT'
                );
                """,
                (t_a, cap_ast),
            )
            cur.execute(
                """
                UPDATE graphlode_brain.mined_rules
                   SET status = 'CUSTOMER_APPROVED', approved_by = 'sdm:alice'
                 WHERE tenant_id = %s AND rule_id = 'rule_global_cap';
                """,
                (t_a,),
            )

        # Narrowed scope hides dept:hr node but CANNOT disable org:default BLOCK rule
        with tenant_transaction(pool, t_a, access_scopes=("dept:sales",), read_only=True) as (
            _,
            cur,
        ):
            cur.execute("SELECT node_id FROM graphlode_brain.nodes ORDER BY node_id;")
            assert cur.fetchall() == [("n:sales",)]

            bad_payload = json.dumps(
                {"line_items": [{"product_id": "p1", "quantity": 2, "discount_pct": 15}]}
            )
            cur.execute(
                """
                SELECT rule_id, violation_code
                  FROM graphlode_brain.sp_verify_payload(%s, %s::jsonb, false, NULL, NULL);
                """,
                (t_a, bad_payload),
            )
            assert cur.fetchall() == [("rule_global_cap", "CB_TIERED_CAP_EXCEEDED")]

        # Tenant B cannot see Tenant A nodes or rules
        with tenant_transaction(
            pool, t_b, access_scopes=("org:default", "dept:sales", "dept:hr"), read_only=True
        ) as (_, cur):
            cur.execute("SELECT count(*) FROM graphlode_brain.nodes;")
            assert cur.fetchone() == (0,)
            cur.execute("SELECT count(*) FROM graphlode_brain.mined_rules;")
            assert cur.fetchone() == (0,)

        # Unset access_scopes GUC fails closed (0 rows + GL007 on sp_verify_payload)
        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            set_tenant(cur, t_a)
            cur.execute("SELECT count(*) FROM graphlode_brain.nodes;")
            assert cur.fetchone() == (0,)
            with pytest.raises(psycopg.Error) as exc_info:
                cur.execute(
                    """
                    SELECT * FROM graphlode_brain.sp_verify_payload(
                        %s, '{}'::jsonb, false, NULL, NULL
                    );
                    """,
                    (t_a,),
                )
            assert isinstance(map_psycopg_error(exc_info.value), TenantContextError)
    finally:
        pool.close()
        with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (t_a,))
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (t_b,))
            conn.commit()


def test_mined_rules_and_process_maps_gl010_lifecycle_and_ast_validator(
    db_endpoints: DbEndpoints,
) -> None:
    tid = _uid("brain_lc")
    try:
        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            _set_brain_ctx(cur, tid)

            valid_ast = json.dumps(
                {
                    "op": "collection_qty_cap",
                    "collection_path": "line_items",
                    "id_field": "product_id",
                    "target_id": "sku_1",
                    "qty_field": "quantity",
                    "max_qty": 10,
                }
            )

            # 1. Direct INSERT as CUSTOMER_APPROVED raises GL010 on mined_rules & process_maps
            cur.execute("SAVEPOINT sp1;")
            with pytest.raises(psycopg.Error) as exc_info:
                cur.execute(
                    """
                    INSERT INTO graphlode_brain.mined_rules (
                        tenant_id, rule_id, rule_kind, rule_tag, rule_title, severity,
                        ast_predicate, source_kind, status, approved_by
                    )
                    VALUES (
                        %s, 'r_direct', 'MUTATION_GUARD', 'qty_cap', 'Direct', 'BLOCK',
                        %s::jsonb, 'DOCUMENT_MINED', 'CUSTOMER_APPROVED', 'sdm:bob'
                    );
                    """,
                    (tid, valid_ast),
                )
            assert isinstance(map_psycopg_error(exc_info.value), SopPolicyViolationError)
            cur.execute("ROLLBACK TO SAVEPOINT sp1;")

            cur.execute("SAVEPOINT sp2;")
            with pytest.raises(psycopg.Error) as exc_info:
                cur.execute(
                    """
                    INSERT INTO graphlode_brain.process_maps (
                        tenant_id, process_id, process_name, process_type, status, approved_by
                    )
                    VALUES (
                        %s, 'proc_direct', 'Direct', 'STAGE_WORKFLOW',
                        'CUSTOMER_APPROVED', 'sdm:bob'
                    );
                    """,
                    (tid,),
                )
            assert isinstance(map_psycopg_error(exc_info.value), SopPolicyViolationError)
            cur.execute("ROLLBACK TO SAVEPOINT sp2;")

            # 2. Unknown AST operator rejected with GL010
            cur.execute("SAVEPOINT sp3;")
            with pytest.raises(psycopg.Error) as exc_info:
                cur.execute(
                    """
                    INSERT INTO graphlode_brain.mined_rules (
                        tenant_id, rule_id, rule_kind, rule_tag, rule_title, severity,
                        ast_predicate, source_kind, status
                    )
                    VALUES (
                        %s, 'r_bad_op', 'MUTATION_GUARD', 'qty_cap', 'Bad', 'BLOCK',
                        '{"op":"eval_sql","sql":"DROP TABLE x"}'::jsonb,
                        'DOCUMENT_MINED', 'DRAFT'
                    );
                    """,
                    (tid,),
                )
            assert isinstance(map_psycopg_error(exc_info.value), SopPolicyViolationError)
            cur.execute("ROLLBACK TO SAVEPOINT sp3;")

            # 3. Unresolved prose_vs_data_conflict blocks approval until resolved
            conflict = json.dumps(
                {
                    "conflict_type": "PROSE_UNIT_TYPO_VS_EMPIRICAL_DATA",
                    "resolution_status": "UNRESOLVED",
                }
            )
            cur.execute(
                """
                INSERT INTO graphlode_brain.mined_rules (
                    tenant_id, rule_id, rule_kind, rule_tag, rule_title, severity,
                    ast_predicate, source_kind, prose_vs_data_conflict, status
                )
                VALUES (
                    %s, 'r_conflict', 'MUTATION_GUARD', 'qty_cap', 'Cap', 'BLOCK',
                    %s::jsonb, 'HYBRID_RECONCILED', %s::jsonb, 'DRAFT'
                );
                """,
                (tid, valid_ast, conflict),
            )
            cur.execute("SAVEPOINT sp4;")
            with pytest.raises(psycopg.Error) as exc_info:
                cur.execute(
                    """
                    UPDATE graphlode_brain.mined_rules
                       SET status = 'CUSTOMER_APPROVED', approved_by = 'sdm:bob'
                     WHERE tenant_id = %s AND rule_id = 'r_conflict';
                    """,
                    (tid,),
                )
            assert isinstance(map_psycopg_error(exc_info.value), SopPolicyViolationError)
            cur.execute("ROLLBACK TO SAVEPOINT sp4;")

            resolved = json.dumps(
                {
                    "conflict_type": "PROSE_UNIT_TYPO_VS_EMPIRICAL_DATA",
                    "resolution_status": "ADOPT_EMPIRICAL",
                }
            )
            cur.execute(
                """
                UPDATE graphlode_brain.mined_rules
                   SET prose_vs_data_conflict = %s::jsonb,
                       status = 'CUSTOMER_APPROVED',
                       approved_by = 'sdm:bob'
                 WHERE tenant_id = %s AND rule_id = 'r_conflict'
                RETURNING status, approved_by, approved_at IS NOT NULL;
                """,
                (resolved, tid),
            )
            assert cur.fetchone() == ("CUSTOMER_APPROVED", "sdm:bob", True)

            # 4. Mutating ast_predicate on approved rule auto-demotes back to DRAFT
            new_ast = json.dumps(
                {
                    "op": "collection_qty_cap",
                    "collection_path": "line_items",
                    "id_field": "product_id",
                    "target_id": "sku_1",
                    "qty_field": "quantity",
                    "max_qty": 99,
                }
            )
            cur.execute(
                """
                UPDATE graphlode_brain.mined_rules
                   SET ast_predicate = %s::jsonb
                 WHERE tenant_id = %s AND rule_id = 'r_conflict'
                RETURNING status, approved_by;
                """,
                (new_ast, tid),
            )
            assert cur.fetchone() == ("DRAFT", None)

            # 5. CUSTOMER_REJECTED -> CUSTOMER_APPROVED directly blocked
            cur.execute(
                """
                UPDATE graphlode_brain.mined_rules
                   SET status = 'CUSTOMER_REJECTED'
                 WHERE tenant_id = %s AND rule_id = 'r_conflict';
                """,
                (tid,),
            )
            cur.execute("SAVEPOINT sp5;")
            with pytest.raises(psycopg.Error) as exc_info:
                cur.execute(
                    """
                    UPDATE graphlode_brain.mined_rules
                       SET status = 'CUSTOMER_APPROVED', approved_by = 'sdm:bob'
                     WHERE tenant_id = %s AND rule_id = 'r_conflict';
                    """,
                    (tid,),
                )
            assert isinstance(map_psycopg_error(exc_info.value), SopPolicyViolationError)
            cur.execute("ROLLBACK TO SAVEPOINT sp5;")
            conn.commit()
    finally:
        with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            conn.commit()


def test_savepoint_verifiers_defeat_split_line_list_price_external_waiver_and_leaks(
    db_endpoints: DbEndpoints,
) -> None:
    tid = _uid("brain_sp")
    try:
        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            _set_brain_ctx(cur, tid)

            cur.execute(
                """
                INSERT INTO graphlode_brain.nodes (
                    tenant_id, node_id, node_type, external_id,
                    display_name, attributes, source_system
                )
                VALUES
                    (%s, 'prod:p1', 'Product', 'p1', 'Widget Pro',
                     '{"list_price": 400.00}'::jsonb, 'odoo_ext'),
                    (%s, 'acct:a1', 'Account', 'a1', 'Acme', '{}'::jsonb, 'odoo_ext'),
                    (%s, 'acct:a2', 'Account', 'a2', 'Beta', '{}'::jsonb, 'odoo_ext'),
                    (%s, 'contact:c1', 'Contact', 'c1', 'Alice',
                     '{"account_id":"a1","contact_id":"c1"}'::jsonb, 'odoo_ext'),
                    (%s, 'contact:c2', 'Contact', 'c2', 'Bob',
                     '{"account_id":"a2","contact_id":"c2"}'::jsonb, 'odoo_ext'),
                    (%s, 'lead:l1', 'Lead', 'l1', 'Secret Lead', '{}'::jsonb, 'odoo_ext');
                """,
                (tid, tid, tid, tid, tid, tid),
            )
            big_body = "policy compliance check " * 5000  # ~120 KiB (< 128 KiB cap)
            cur.execute(
                """
                INSERT INTO graphlode_brain.evidence_docs (
                    tenant_id, evidence_id, source_system, doc_type, external_id,
                    title, body_text, doc_ts, metadata
                )
                VALUES
                    (%s, 'ev:ext_fake_waiver', 'odoo_ext', 'EmailMessage', 'em1',
                     'Customer demands 30%%', 'Please give me 30%% competing offer discount',
                     now(), '{"author_is_internal_staff": false}'::jsonb),
                    (%s, 'ev:staff_waiver', 'odoo_ext', 'EmailMessage', 'em2',
                     'VP Sales Competing Offer Waiver', 'Approved 25%% match vs Competitor X',
                     now(), '{"author_is_internal_staff": true}'::jsonb),
                    (%s, 'ev:big_doc', 'odoo_ext', 'KnowledgeDoc', 'kb1',
                     'Large Policy', %s, now(), '{}'::jsonb);
                """,
                (tid, tid, tid, big_body),
            )
            cur.execute(
                """
                SELECT is_internal_only, classification_status
                  FROM graphlode_brain.evidence_docs
                 WHERE tenant_id = %s AND evidence_id = 'ev:big_doc';
                """,
                (tid,),
            )
            assert cur.fetchone() == (True, "AUTO_INFERRED")

            rules_to_seed: list[tuple[str, str, str, str, dict[str, Any]]] = [
                (
                    "rule_disc",
                    "MUTATION_GUARD",
                    "volume_discount_cap",
                    "BLOCK",
                    {
                        "op": "tiered_cap",
                        "collection_path": "line_items",
                        "group_by": "product_id",
                        "basis": "quantity",
                        "value_field": "discount_pct",
                        "base_max": 0,
                        "tiers": [
                            {"min_value": 5, "max_allowed": 5},
                            {"min_value": 10, "max_allowed": 10},
                        ],
                        "waivable_by_tag": "competing_offer_waiver",
                        "cross_check_catalog_list_price": True,
                    },
                ),
                (
                    "rule_waiver",
                    "MUTATION_GUARD",
                    "competing_offer_waiver",
                    "WAIVER",
                    {
                        "op": "waiver_policy",
                        "target_rule_tags": ["volume_discount_cap"],
                        "require_internal_staff": True,
                        "max_age_days": 30,
                    },
                ),
                (
                    "rule_qcap",
                    "MUTATION_GUARD",
                    "product_quantity_cap",
                    "BLOCK",
                    {
                        "op": "collection_qty_cap",
                        "collection_path": "line_items",
                        "id_field": "product_id",
                        "target_id": "p1",
                        "qty_field": "quantity",
                        "max_qty": 7,
                    },
                ),
                (
                    "rule_bundle",
                    "MUTATION_GUARD",
                    "mandatory_bundle",
                    "BLOCK",
                    {
                        "op": "collection_requires",
                        "collection_path": "line_items",
                        "id_field": "product_id",
                        "anchor_id": "p_anchor",
                        "required_ids": ["p_comp"],
                    },
                ),
                (
                    "rule_excl",
                    "MUTATION_GUARD",
                    "product_exclusion",
                    "BLOCK",
                    {
                        "op": "collection_forbids_pair",
                        "collection_path": "line_items",
                        "id_field": "product_id",
                        "item_a_id": "p_a",
                        "item_b_id": "p_b",
                    },
                ),
                (
                    "rule_appr",
                    "MUTATION_GUARD",
                    "approval_threshold_gate",
                    "BLOCK",
                    {
                        "op": "approval_gate",
                        "metric_path": ["total_amount"],
                        "cmp": "gt",
                        "threshold": 10000,
                        "currency": "AUD",
                        "required_approver_roles": ["VP_FINANCE"],
                    },
                ),
                (
                    "rule_wf",
                    "WORKFLOW_GUARD",
                    "stage_activity_alignment",
                    "WARN",
                    {
                        "op": "workflow_stage_check",
                        "process_id": "proc_sales",
                        "min_log_odds_margin": 3.0,
                    },
                ),
            ]
            for rid, rkind, rtag, sev, ast in rules_to_seed:
                cur.execute(
                    """
                    INSERT INTO graphlode_brain.mined_rules (
                        tenant_id, rule_id, rule_kind, rule_tag, rule_title,
                        severity, ast_predicate, source_kind
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, 'DOCUMENT_MINED');
                    """,
                    (tid, rid, rkind, rtag, rid, sev, json.dumps(ast)),
                )
                cur.execute(
                    """
                    UPDATE graphlode_brain.mined_rules
                       SET status = 'CUSTOMER_APPROVED', approved_by = 'sdm:alice'
                     WHERE tenant_id = %s AND rule_id = %s;
                    """,
                    (tid, rid),
                )

            # A. Split-line bypass defeated: 4 + 4 = 8 > max_qty 7
            split_payload = json.dumps(
                {
                    "line_items": [
                        {"product_id": "p1", "quantity": 4, "discount_pct": 5, "unit_price": 400},
                        {"product_id": "p1", "quantity": 4, "discount_pct": 5, "unit_price": 400},
                    ]
                }
            )
            cur.execute(
                """
                SELECT rule_id, violation_code
                  FROM graphlode_brain.sp_verify_payload(%s, %s::jsonb);
                """,
                (tid, split_payload),
            )
            assert ("rule_qcap", "CB_QUANTITY_CAP_EXCEEDED") in cur.fetchall()

            # B. List-price discount masking defeated: unit_price=300 vs list_price=400 -> 25% > 0%
            masked_payload = json.dumps(
                {
                    "line_items": [
                        {"product_id": "p1", "quantity": 2, "discount_pct": 0, "unit_price": 300}
                    ]
                }
            )
            cur.execute(
                """
                SELECT rule_id, violation_code
                  FROM graphlode_brain.sp_verify_payload(%s, %s::jsonb);
                """,
                (tid, masked_payload),
            )
            assert cur.fetchall() == [("rule_disc", "CB_TIERED_CAP_EXCEEDED")]

            # C. External customer email CANNOT waive; internal staff waiver CAN
            cur.execute(
                """
                SELECT rule_id
                  FROM graphlode_brain.sp_verify_payload(
                      %s, %s::jsonb, false, 'ev:ext_fake_waiver'
                  );
                """,
                (tid, masked_payload),
            )
            assert cur.fetchall() == [("rule_disc",)]
            cur.execute(
                """
                SELECT rule_id
                  FROM graphlode_brain.sp_verify_payload(
                      %s, %s::jsonb, false, 'ev:staff_waiver'
                  );
                """,
                (tid, masked_payload),
            )
            assert cur.fetchall() == []

            # D. Negative quantity fails closed (CB_INVALID_PAYLOAD)
            neg_payload = json.dumps(
                {"line_items": [{"product_id": "p1", "quantity": -2, "discount_pct": 0}]}
            )
            cur.execute(
                "SELECT violation_code FROM graphlode_brain.sp_verify_payload(%s, %s::jsonb);",
                (tid, neg_payload),
            )
            assert cur.fetchall() == [("CB_INVALID_PAYLOAD",)]

            # E. Bundle + Exclusion + Approval gate
            combo_payload = json.dumps(
                {
                    "currency": "AUD",
                    "total_amount": 25000,
                    "approver_roles": ["SALES_REP"],
                    "line_items": [
                        {"product_id": "p_anchor", "quantity": 1, "discount_pct": 0},
                        {"product_id": "p_a", "quantity": 1, "discount_pct": 0},
                        {"product_id": "p_b", "quantity": 1, "discount_pct": 0},
                    ],
                }
            )
            cur.execute(
                """
                SELECT rule_id, violation_code
                  FROM graphlode_brain.sp_verify_payload(%s, %s::jsonb);
                """,
                (tid, combo_payload),
            )
            got = set(cur.fetchall())
            assert ("rule_bundle", "CB_MANDATORY_BUNDLE_MISSING") in got
            assert ("rule_excl", "CB_INCOMPATIBLE_PAIR") in got
            assert ("rule_appr", "CB_APPROVAL_REQUIRED") in got

            # F. sp_verify_data_access: fail-closed default, isolation & missing target deny
            cur.execute(
                """
                SELECT violation_code
                  FROM graphlode_brain.sp_verify_data_access(
                      %s, 'EXTERNAL_CUSTOMER', 'c1', 'EVIDENCE_DOC', 'ev:big_doc'
                  );
                """,
                (tid,),
            )
            assert cur.fetchall() == [("CB_CONFIDENTIAL_INTERNAL_DOC",)]

            cur.execute(
                """
                UPDATE graphlode_brain.evidence_docs
                   SET is_internal_only = FALSE, classification_status = 'CUSTOMER_CONFIRMED'
                 WHERE tenant_id = %s AND evidence_id = 'ev:big_doc';
                """,
                (tid,),
            )
            cur.execute(
                """
                SELECT violation_code
                  FROM graphlode_brain.sp_verify_data_access(
                      %s, 'EXTERNAL_CUSTOMER', 'c1', 'EVIDENCE_DOC', 'ev:big_doc'
                  );
                """,
                (tid,),
            )
            assert cur.fetchall() == []

            for target_id, expected_code in (
                ("contact:c2", "CB_PRIVATE_CUSTOMER_ISOLATION"),
                ("lead:l1", "CB_PRIVATE_CUSTOMER_ISOLATION"),
                ("nonexistent:99", "CB_TARGET_NOT_FOUND_DENY"),
            ):
                cur.execute(
                    """
                    SELECT violation_code
                      FROM graphlode_brain.sp_verify_data_access(
                          %s, 'EXTERNAL_CUSTOMER', 'c1', 'NODE', %s
                      );
                    """,
                    (tid, target_id),
                )
                assert cur.fetchall() == [(expected_code,)]

            cur.execute(
                """
                SELECT violation_code
                  FROM graphlode_brain.sp_verify_data_access(
                      %s, 'EXTERNAL_CUSTOMER', 'c1', 'NODE', 'contact:c1'
                  );
                """,
                (tid,),
            )
            assert cur.fetchall() == []

            # G. Workflow stage check
            cur.execute(
                """
                SELECT rule_id, violation_code
                  FROM graphlode_brain.sp_verify_workflow_transition(
                      %s, 'proc_sales', 'Discovery', 'Negotiation', 5.2
                  );
                """,
                (tid,),
            )
            assert cur.fetchall() == [("rule_wf", "CB_STAGE_ACTIVITY_MISMATCH")]
            conn.commit()
    finally:
        with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            conn.commit()


def test_server_sealed_audit_chain_immutability_tamper_detection_and_offboarding(
    db_endpoints: DbEndpoints,
) -> None:
    tid = _uid("brain_aud")
    with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
        seed_tenant(cur, tenant_id=tid)
        _set_brain_ctx(cur, tid)

        # Forged prev_hash/entry_hash/tenant_seq MUST be overwritten server-side
        for i in range(1, 4):
            payload = {"step": i, "action": "test"}
            cur.execute(
                """
                INSERT INTO graphlode_brain.audit_trail (
                    tenant_id, tenant_seq, event_type, actor, subject_id, verdict,
                    payload, payload_sha256, prev_hash, entry_hash
                )
                VALUES (
                    %s, 999, 'MINING_COMPLETED', 'miner:test', %s, 'OK',
                    %s::jsonb, %s, %s, %s
                )
                RETURNING tenant_seq, prev_hash, entry_hash;
                """,
                (
                    tid,
                    f"subj_{i}",
                    json.dumps(payload),
                    _sha256_json(payload),
                    "f" * 64,
                    "e" * 64,
                ),
            )
            seq, prev_h, entry_h = cur.fetchone() or (0, "", "")
            assert seq == i
            assert entry_h != "e" * 64
            if i == 1:
                assert prev_h == "0" * 64

        cur.execute(
            """
            SELECT valid, checked_rows, first_broken_seq
              FROM graphlode_brain.verify_brain_audit_chain(%s);
            """,
            (tid,),
        )
        assert cur.fetchone() == (True, 3, None)
        cur.execute(
            """
            SELECT valid, checked_rows, first_broken_seq
              FROM graphlode_brain.verify_brain_audit_chain_tail(%s);
            """,
            (tid,),
        )
        assert cur.fetchone() == (True, 0, None)

        cur.execute("SAVEPOINT sp_no_upd;")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute(
                "UPDATE graphlode_brain.audit_trail SET verdict = 'TAMPERED' WHERE tenant_id = %s;",
                (tid,),
            )
        cur.execute("ROLLBACK TO SAVEPOINT sp_no_upd;")

        cur.execute("SAVEPOINT sp_no_del;")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("DELETE FROM graphlode_brain.audit_trail WHERE tenant_id = %s;", (tid,))
        cur.execute("ROLLBACK TO SAVEPOINT sp_no_del;")
        conn.commit()

    # Even graphlode_owner UPDATE raises ERRCODE '55000' (NOT GL006)
    with psycopg.connect(db_endpoints.migrator_dsn) as conn, conn.cursor() as cur:
        cur.execute("SET LOCAL ROLE graphlode_owner;")
        _set_brain_ctx(cur, tid)
        cur.execute("SAVEPOINT sp_owner_upd;")
        with pytest.raises(psycopg.Error) as exc_info:
            cur.execute(
                "UPDATE graphlode_brain.audit_trail SET verdict = 'TAMPERED' WHERE tenant_id = %s;",
                (tid,),
            )
        assert exc_info.value.sqlstate == "55000"
        cur.execute("ROLLBACK TO SAVEPOINT sp_owner_upd;")

        # Simulate DB-level tamper inside rolled-back tx -> verify_brain_audit_chain detects seq=2
        cur.execute("RESET ROLE;")
        cur.execute(
            "ALTER TABLE graphlode_brain.audit_trail DISABLE TRIGGER trg_05_immutable_brain_audit;"
        )
        cur.execute(
            """
            UPDATE graphlode_brain.audit_trail
               SET verdict = 'TAMPERED'
             WHERE tenant_id = %s AND tenant_seq = 2;
            """,
            (tid,),
        )
        cur.execute(
            "ALTER TABLE graphlode_brain.audit_trail ENABLE TRIGGER trg_05_immutable_brain_audit;"
        )
        _set_brain_ctx(cur, tid)
        cur.execute(
            """
            SELECT valid, first_broken_seq
              FROM graphlode_brain.verify_brain_audit_chain(%s);
            """,
            (tid,),
        )
        assert cur.fetchone() == (False, 2)
        conn.rollback()

    # Zero-SSH offboarding via graphlode_control purges ALL 6 graphlode_brain tables
    with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
        conn.commit()

    with psycopg.connect(db_endpoints.migrator_dsn) as conn, conn.cursor() as cur:
        tables = ("nodes", "edges", "process_maps", "mined_rules", "evidence_docs", "audit_trail")
        for tbl in tables:
            cur.execute(
                f"SELECT count(*) FROM graphlode_brain.{tbl} WHERE tenant_id = %s;",
                (tid,),
            )
            assert cur.fetchone() == (0,)
        cur.execute("SELECT count(*) FROM graphlode.tenants WHERE tenant_id = %s;", (tid,))
        assert cur.fetchone() == (0,)
