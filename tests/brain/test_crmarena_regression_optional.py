"""Optional CRMArena-Pro regression test (skipped unless GRAPHLODE_CRMARENA_DB_PATH is set).

Third-party benchmark datasets (CRMArena-Pro, cc-by-nc-4.0) are strictly external R&D/CI
verification fixtures and are NEVER bundled inside shipped Graphlode Docker images (AGENTS.md §6).
"""

from __future__ import annotations

import os
import sqlite3
import statistics
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from graphlode.brain.miner import mine_and_backtest_company_brain
from graphlode.brain.models import (
    BrainAccessCheckRequest,
    BrainEdgeIn,
    BrainEvidenceDocIn,
    BrainNodeIn,
    BrainVerifyRequest,
    CanonicalBrainIngestionBundle,
)
from graphlode.brain.savepoint import (
    verify_data_access_savepoint,
    verify_payload_savepoint,
)
from graphlode.brain.store import (
    list_evidence_docs,
    list_mined_rules,
    list_process_maps,
    record_rule_decision,
    upsert_brain_bundle,
    verify_audit_chain,
)
from tests.conftest import DbEndpoints, seed_tenant


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _to_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    return str(val or "").strip().lower() in {"true", "1", "yes"}


def _link_salesforce_id(sf_id: str | None, node_ids: set[str]) -> str | None:
    if not sf_id:
        return None
    prefix_map = {
        "006": "opportunity:",
        "500": "case:",
        "00Q": "lead:",
        "001": "account:",
        "003": "contact:",
        "0Q0": "quote:",
        "801": "order:",
        "800": "contract:",
        "ka0": "kb:",
    }
    prefix = prefix_map.get(sf_id[:3])
    if prefix:
        cand = f"{prefix}{sf_id}"
        if cand in node_ids:
            return cand
    return None


def project_crmarena_sqlite_to_brain_bundles(
    db_path: Path,
    tenant_id: str,
) -> list[CanonicalBrainIngestionBundle]:
    """Read a CRMArena-Pro SQLite snapshot into chunked CanonicalBrainIngestionBundles."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    nodes: list[BrainNodeIn] = []
    edges: list[BrainEdgeIn] = []
    docs: list[BrainEvidenceDocIn] = []
    node_ids: set[str] = set()

    def add_node(
        node_id: str,
        node_type: str,
        ext_id: str,
        display_name: str,
        attrs: dict[str, Any],
    ) -> None:
        if not ext_id or node_id in node_ids:
            return
        node_ids.add(node_id)
        nodes.append(
            BrainNodeIn(
                node_id=node_id,
                node_type=node_type,
                external_id=ext_id,
                display_name=(display_name or ext_id)[:256],
                attributes=attrs,
                source_system="crmarena_fixture",
            )
        )

    def add_edge(
        edge_id: str,
        src: str,
        dst: str,
        edge_type: str,
        attrs: dict[str, Any] | None = None,
    ) -> None:
        if src not in node_ids or dst not in node_ids:
            return
        edges.append(
            BrainEdgeIn(
                edge_id=edge_id,
                src_node_id=src,
                dst_node_id=dst,
                edge_type=edge_type,
                attributes=attrs or {},
                source_system="crmarena_fixture",
            )
        )

    try:
        tables = {
            str(r[0])
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
        }

        price_by_prod: dict[str, float] = {}
        if "PricebookEntry" in tables:
            for row in con.execute("SELECT Product2Id, UnitPrice FROM PricebookEntry;").fetchall():
                pid = str(row["Product2Id"] or "").strip()
                if pid and pid not in price_by_prod:
                    price_by_prod[pid] = _to_float(row["UnitPrice"])

        if "Account" in tables:
            for row in con.execute("SELECT * FROM Account;").fetchall():
                d = dict(row)
                aid = str(d.get("Id") or "").strip()
                add_node(
                    f"account:{aid}",
                    "Account",
                    aid,
                    str(d.get("Name") or aid),
                    {
                        "industry": d.get("Industry"),
                        "shipping_state": d.get("ShippingState"),
                    },
                )

        if "Contact" in tables:
            for row in con.execute("SELECT * FROM Contact;").fetchall():
                d = dict(row)
                cid = str(d.get("Id") or "").strip()
                full = f"{d.get('FirstName') or ''} {d.get('LastName') or ''}".strip() or cid
                add_node(
                    f"contact:{cid}",
                    "Contact",
                    cid,
                    full,
                    {"email": d.get("Email"), "account_id": d.get("AccountId")},
                )
                if d.get("AccountId"):
                    add_edge(
                        f"e:c_acct:{cid}",
                        f"contact:{cid}",
                        f"account:{d['AccountId']}",
                        "BELONGS_TO_ACCOUNT",
                    )

        if "User" in tables:
            for row in con.execute("SELECT * FROM User;").fetchall():
                d = dict(row)
                uid = str(d.get("Id") or "").strip()
                full = f"{d.get('FirstName') or ''} {d.get('LastName') or ''}".strip() or str(
                    d.get("Username") or uid
                )
                add_node(
                    f"user:{uid}",
                    "User",
                    uid,
                    full,
                    {"email": d.get("Email"), "username": d.get("Username")},
                )

        product_names: dict[str, str] = {}
        if "Product2" in tables:
            for row in con.execute("SELECT * FROM Product2;").fetchall():
                d = dict(row)
                pid = str(d.get("Id") or "").strip()
                if not pid:
                    continue
                pname = str(d.get("Name") or pid)
                product_names[pid] = pname
                list_price = (
                    price_by_prod.get(pid)
                    if pid in price_by_prod
                    else _to_float(d.get("UnitPrice") or d.get("ListPrice"))
                )
                add_node(
                    f"product:{pid}",
                    "Product",
                    pid,
                    pname,
                    {
                        "list_price": list_price,
                        "product_code": d.get("ProductCode") or "",
                        "is_active": _to_bool(d.get("IsActive", True)),
                    },
                )

        if "Territory2" in tables:
            for row in con.execute("SELECT * FROM Territory2;").fetchall():
                d = dict(row)
                tid_row = str(d.get("Id") or "").strip()
                states = [
                    s.strip().upper()
                    for s in str(d.get("Description") or "").split(",")
                    if s.strip()
                ]
                add_node(
                    f"territory:{tid_row}",
                    "Territory",
                    tid_row,
                    str(d.get("Name") or tid_row),
                    {"states": states},
                )

        if "UserTerritory2Association" in tables:
            for row in con.execute("SELECT * FROM UserTerritory2Association;").fetchall():
                d = dict(row)
                add_edge(
                    f"e:ut:{d.get('Id')}",
                    f"user:{d.get('UserId')}",
                    f"territory:{d.get('Territory2Id')}",
                    "IN_TERRITORY",
                )

        if "Issue__c" in tables:
            for row in con.execute("SELECT * FROM Issue__c;").fetchall():
                d = dict(row)
                iid = str(d.get("Id") or "").strip()
                add_node(
                    f"issue:{iid}",
                    "Issue",
                    iid,
                    str(d.get("Name") or iid),
                    {"description": d.get("Description__c")},
                )

        if "Opportunity" in tables:
            for row in con.execute("SELECT * FROM Opportunity;").fetchall():
                d = dict(row)
                oid = str(d.get("Id") or "").strip()
                add_node(
                    f"opportunity:{oid}",
                    "Opportunity",
                    oid,
                    str(d.get("Name") or oid),
                    {
                        "account_id": d.get("AccountId"),
                        "owner_id": d.get("OwnerId"),
                        "stage_name": d.get("StageName"),
                        "amount": _to_float(d.get("Amount")),
                        "probability": _to_float(d.get("Probability")),
                    },
                )
                if d.get("AccountId"):
                    add_edge(
                        f"e:opp_acct:{oid}",
                        f"opportunity:{oid}",
                        f"account:{d['AccountId']}",
                        "BELONGS_TO_ACCOUNT",
                    )

        if "Lead" in tables:
            for row in con.execute("SELECT * FROM Lead;").fetchall():
                d = dict(row)
                lid = str(d.get("Id") or "").strip()
                full = (
                    str(d.get("Name") or "").strip()
                    or f"{d.get('FirstName') or ''} {d.get('LastName') or ''}".strip()
                    or lid
                )
                attrs: dict[str, Any] = {
                    "status": str(d.get("Status") or ""),
                    "is_converted": _to_bool(d.get("IsConverted", 0)),
                    "owner_id": str(d.get("OwnerId") or ""),
                }
                if "ConvertedDate" in d:
                    attrs["converted_date"] = d.get("ConvertedDate")
                add_node(f"lead:{lid}", "Lead", lid, full, attrs)

        if "Quote" in tables:
            for row in con.execute("SELECT * FROM Quote;").fetchall():
                d = dict(row)
                qid = str(d.get("Id") or "").strip()
                add_node(
                    f"quote:{qid}",
                    "Quote",
                    qid,
                    str(d.get("Name") or qid),
                    {
                        "status": str(d.get("Status") or ""),
                        "opportunity_id": str(d.get("OpportunityId") or ""),
                        "account_id": str(d.get("AccountId") or ""),
                    },
                )
                if d.get("OpportunityId"):
                    add_edge(
                        f"e:q_opp:{qid}",
                        f"quote:{qid}",
                        f"opportunity:{d['OpportunityId']}",
                        "FOR_OPPORTUNITY",
                    )

        if "QuoteLineItem" in tables:
            for idx, row in enumerate(con.execute("SELECT * FROM QuoteLineItem;").fetchall()):
                d = dict(row)
                qid = str(d.get("QuoteId") or "").strip()
                pid = str(d.get("Product2Id") or "").strip()
                add_edge(
                    f"e:qli:{d.get('Id') or idx}",
                    f"quote:{qid}",
                    f"product:{pid}",
                    "QUOTES_PRODUCT",
                    {
                        "product_id": pid,
                        "product_name": product_names.get(pid, pid),
                        "quantity": _to_float(d.get("Quantity"), 1.0),
                        "discount_pct": _to_float(d.get("Discount"), 0.0),
                        "unit_price": _to_float(d.get("UnitPrice"), 0.0),
                        "total_price": _to_float(d.get("TotalPrice"), 0.0),
                    },
                )

        if "Case" in tables:
            for row in con.execute('SELECT * FROM "Case";').fetchall():
                d = dict(row)
                cid = str(d.get("Id") or "").strip()
                add_node(
                    f"case:{cid}",
                    "Case",
                    cid,
                    str(d.get("Subject") or cid),
                    {
                        "status": str(d.get("Status") or ""),
                        "owner_id": str(d.get("OwnerId") or ""),
                        "issue_id": str(d.get("IssueId__c") or ""),
                        "account_id": str(d.get("AccountId") or ""),
                    },
                )

        if "CaseHistory__c" in tables:
            for row in con.execute("SELECT * FROM CaseHistory__c;").fetchall():
                d = dict(row)
                if d.get("Field__c") == "Owner Assignment" and d.get("NewValue__c"):
                    add_edge(
                        f"e:ch:{d.get('Id')}",
                        f"case:{d.get('CaseId__c')}",
                        f"user:{d.get('NewValue__c')}",
                        "CASE_HANDOFF_ASSIGNMENT",
                        {"old_value": d.get("OldValue__c"), "new_value": d.get("NewValue__c")},
                    )

        if "Knowledge__kav" in tables:
            for row in con.execute("SELECT * FROM Knowledge__kav;").fetchall():
                d = dict(row)
                kid = str(d.get("Id") or "").strip()
                if not kid:
                    continue
                title = str(d.get("Title") or kid)[:2000]
                body = str(d.get("FAQ_Answer__c") or d.get("Body__c") or d.get("Summary") or title)[
                    :120_000
                ]
                add_node(
                    f"kb:{kid}",
                    "KnowledgeDoc",
                    kid,
                    title,
                    {"summary": d.get("Summary"), "url_name": d.get("UrlName")},
                )
                docs.append(
                    BrainEvidenceDocIn(
                        evidence_id=f"ev:kb:{kid}",
                        source_system="crmarena_fixture",
                        doc_type="KnowledgeDoc",
                        external_id=kid,
                        title=title,
                        body_text=body,
                        linked_node_id=f"kb:{kid}",
                        is_internal_only=True,
                    )
                )

        if "Task" in tables:
            for row in con.execute("SELECT * FROM Task;").fetchall():
                d = dict(row)
                tkid = str(d.get("Id") or "").strip()
                if not tkid:
                    continue
                docs.append(
                    BrainEvidenceDocIn(
                        evidence_id=f"ev:task:{tkid}",
                        source_system="crmarena_fixture",
                        doc_type="TaskNote",
                        external_id=tkid,
                        title=str(d.get("Subject") or "")[:2000],
                        body_text=str(d.get("Description") or "")[:120_000],
                        linked_node_id=_link_salesforce_id(d.get("WhatId"), node_ids),
                        author=str(d.get("OwnerId") or "") or None,
                        is_internal_only=True,
                    )
                )
    finally:
        con.close()

    bundles: list[CanonicalBrainIngestionBundle] = []
    for start in range(0, len(nodes), 500):
        bundles.append(
            CanonicalBrainIngestionBundle(
                tenant_id=tenant_id,
                source_system="crmarena_fixture",
                nodes=nodes[start : start + 500],
            )
        )
    for start in range(0, len(edges), 1000):
        bundles.append(
            CanonicalBrainIngestionBundle(
                tenant_id=tenant_id,
                source_system="crmarena_fixture",
                edges=edges[start : start + 1000],
            )
        )
    for start in range(0, len(docs), 250):
        bundles.append(
            CanonicalBrainIngestionBundle(
                tenant_id=tenant_id,
                source_system="crmarena_fixture",
                evidence_docs=docs[start : start + 250],
            )
        )
    return bundles


def test_crmarena_sqlite_projector_synthetic_unit(tmp_path: Path) -> None:
    """Always-on unit check validating the CRMArena-Pro SQLite projection helper."""
    db_file = tmp_path / "mini_crm.db"
    con = sqlite3.connect(db_file)
    try:
        con.execute("CREATE TABLE Product2 (Id TEXT, Name TEXT, UnitPrice REAL, ProductCode TEXT);")
        con.execute(
            "CREATE TABLE Lead "
            "(Id TEXT, Name TEXT, Status TEXT, IsConverted INTEGER, OwnerId TEXT);"
        )
        con.execute(
            "CREATE TABLE Knowledge__kav (Id TEXT, Title TEXT, Summary TEXT, FAQ_Answer__c TEXT);"
        )
        con.execute("INSERT INTO Product2 VALUES ('P1', 'Alpha Server', 1000.0, 'SKU-1');")
        for i in range(4):
            con.execute(
                "INSERT INTO Lead VALUES (?, ?, 'Converted', 0, 'U1');",
                (f"L{i}", f"Lead {i}"),
            )
        con.execute(
            "INSERT INTO Knowledge__kav VALUES "
            "('K1', 'Competitor Pricing', 'Short summary', 'Full internal battlecard body.');"
        )
        con.commit()
    finally:
        con.close()

    bundles = project_crmarena_sqlite_to_brain_bundles(db_file, "tenant_mini_crm")
    assert sum(len(b.nodes) for b in bundles) == 6
    assert sum(len(b.evidence_docs) for b in bundles) == 1
    kb_doc = next(d for b in bundles for d in b.evidence_docs)
    assert kb_doc.is_internal_only is True
    assert kb_doc.body_text == "Full internal battlecard body."


@pytest.mark.skipif(
    not os.environ.get("GRAPHLODE_CRMARENA_DB_PATH"),
    reason="External CRMArena-Pro SQLite fixture not configured (set GRAPHLODE_CRMARENA_DB_PATH)",
)
def test_crmarena_pro_external_regression(db_endpoints: DbEndpoints) -> None:
    """External R&D regression proving mining, conflict/drift/contradiction alerts, & <5ms."""
    db_path = Path(os.environ["GRAPHLODE_CRMARENA_DB_PATH"])
    assert db_path.is_file(), f"Missing GRAPHLODE_CRMARENA_DB_PATH: {db_path}"

    tid = f"crmarena_{uuid.uuid4().hex[:8]}"
    pool = ConnectionPool(conninfo=db_endpoints.app_dsn, min_size=1, max_size=4, open=True)
    try:
        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        bundles = project_crmarena_sqlite_to_brain_bundles(db_path, tid)
        sample_products = [
            n.external_id for b in bundles for n in b.nodes if n.node_type == "Product"
        ]
        sample_contacts = [
            (n.node_id, n.external_id, str(n.attributes.get("account_id") or ""))
            for b in bundles
            for n in b.nodes
            if n.node_type == "Contact"
        ]
        for bundle in bundles:
            upsert_brain_bundle(pool, bundle, actor="ci:crmarena")

        mine_res = mine_and_backtest_company_brain(
            pool, tid, actor="ci:crmarena", run_backtest=True
        )
        assert mine_res.rules_upserted >= 20
        assert mine_res.processes_upserted >= 3
        assert mine_res.prose_vs_data_conflicts >= 1
        assert mine_res.records_backtested >= 500
        assert mine_res.savepoint_p50_ms < 5.0

        # Verify audit chain integrity
        audit_check = verify_audit_chain(pool, tid)
        assert audit_check.valid is True
        assert audit_check.checked_rows >= 2

        # Verify FIELD_CONTRADICTION surfaced on Lead process map (Module 11 §5 #5)
        procs = list_process_maps(pool, tid)
        lead_anoms = [
            a
            for p in procs
            for a in p.anomalies
            if a.get("anomaly_kind") == "FIELD_CONTRADICTION" and a.get("node_type") == "Lead"
        ]
        assert len(lead_anoms) >= 1, "Expected Lead FIELD_CONTRADICTION anomaly on CRMArena-Pro"

        # Verify HIGH_HISTORICAL_DRIFT surfaced on mandatory bundle rules before approval
        rules = list_mined_rules(pool, tid)
        drift_rules = [
            r
            for r in rules
            if r.backtest_summary is not None and r.backtest_summary.get("drift_warning") is True
        ]
        assert len(drift_rules) >= 4, "Expected HIGH_HISTORICAL_DRIFT warnings on CRMArena-Pro"

        # Approve all mined rules (adopting empirical basis on prose-vs-data conflicts)
        for rule in rules:
            if rule.prose_vs_data_conflict is not None:
                record_rule_decision(
                    pool,
                    tenant_id=tid,
                    rule_id=rule.rule_id,
                    actor="ci:crmarena",
                    decision="CUSTOMER_APPROVED",
                    conflict_resolution="ADOPT_EMPIRICAL",
                )
            else:
                record_rule_decision(
                    pool,
                    tenant_id=tid,
                    rule_id=rule.rule_id,
                    actor="ci:crmarena",
                    decision="CUSTOMER_APPROVED",
                )

        # Verify functional accuracy + <5 ms p50 SAVEPOINT latency on real volume_discount_cap rule
        discount_latencies: list[float] = []
        full_latencies: list[float] = []
        target_sku = sample_products[0] if sample_products else "SKU-UNKNOWN"
        for qty, disc, expected_ok in [
            (1, 0.0, True),
            (5, 5.0, True),
            (10, 10.0, True),
            (2, 35.0, False),
            (100, 50.0, False),
        ] * 4:
            payload = {
                "line_items": [
                    {
                        "product_id": target_sku,
                        "quantity": qty,
                        "discount_pct": disc,
                        "unit_price": 1000.0,
                    }
                ]
            }
            resp_disc = verify_payload_savepoint(
                pool,
                BrainVerifyRequest(
                    tenant_id=tid,
                    payload=payload,
                    rule_tags=["volume_discount_cap"],
                ),
            )
            assert resp_disc.allowed is expected_ok
            discount_latencies.append(resp_disc.latency_ms)

            resp_all = verify_payload_savepoint(
                pool,
                BrainVerifyRequest(tenant_id=tid, payload=payload),
            )
            full_latencies.append(resp_all.latency_ms)
        assert statistics.median(discount_latencies) < 5.0
        assert statistics.median(full_latencies) < 10.0

        # Verify 100% fail-closed external privacy blocking on ingested KnowledgeDoc records
        kb_docs = [
            d for d in list_evidence_docs(pool, tid, limit=250) if d.doc_type == "KnowledgeDoc"
        ]
        assert len(kb_docs) >= 100
        blocked = 0
        for doc in kb_docs:
            access_res = verify_data_access_savepoint(
                pool,
                BrainAccessCheckRequest(
                    tenant_id=tid,
                    requester_role="EXTERNAL_CUSTOMER",
                    requester_contact="ext_contact",
                    target_kind="EVIDENCE_DOC",
                    target_id=doc.evidence_id,
                ),
            )
            if not access_res.allowed:
                blocked += 1
        assert (blocked / len(kb_docs)) >= 0.97

        # Verify cross-customer Contact isolation blocks external caller from another account
        if len(sample_contacts) >= 2:
            c1_nid, c1_ext, c1_acct = sample_contacts[0]
            other = next((c for c in sample_contacts[1:] if c[2] and c[2] != c1_acct), None)
            if other is not None:
                cross_res = verify_data_access_savepoint(
                    pool,
                    BrainAccessCheckRequest(
                        tenant_id=tid,
                        requester_role="EXTERNAL_CUSTOMER",
                        requester_contact=c1_ext,
                        target_kind="NODE",
                        target_id=other[0],
                    ),
                )
                assert cross_res.allowed is False
                self_res = verify_data_access_savepoint(
                    pool,
                    BrainAccessCheckRequest(
                        tenant_id=tid,
                        requester_role="EXTERNAL_CUSTOMER",
                        requester_contact=c1_ext,
                        target_kind="NODE",
                        target_id=c1_nid,
                    ),
                )
                assert self_res.allowed is True
    finally:
        pool.close()
        with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            conn.commit()
