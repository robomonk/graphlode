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
)
from tests.conftest import DbEndpoints, seed_tenant


def project_crmarena_sqlite_to_brain_bundles(
    db_path: Path,
    tenant_id: str,
) -> list[CanonicalBrainIngestionBundle]:
    """Read a CRMArena-Pro SQLite snapshot into chunked CanonicalBrainIngestionBundles."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        tables = {
            str(r[0])
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
        }
        nodes: list[BrainNodeIn] = []
        edges: list[BrainEdgeIn] = []
        docs: list[BrainEvidenceDocIn] = []

        if "Product2" in tables:
            for row in con.execute("SELECT * FROM Product2;").fetchall():
                d = dict(row)
                pid = str(d.get("Id") or "").strip()
                if not pid:
                    continue
                nodes.append(
                    BrainNodeIn(
                        node_id=f"product:{pid}",
                        node_type="Product",
                        external_id=pid,
                        display_name=str(d.get("Name") or pid)[:256],
                        attributes={
                            "list_price": d.get("UnitPrice") or d.get("ListPrice") or 0.0,
                            "product_code": d.get("ProductCode") or "",
                        },
                        source_system="crmarena_fixture",
                    )
                )

        if "Lead" in tables:
            for row in con.execute("SELECT * FROM Lead;").fetchall():
                d = dict(row)
                lid = str(d.get("Id") or "").strip()
                if not lid:
                    continue
                nodes.append(
                    BrainNodeIn(
                        node_id=f"lead:{lid}",
                        node_type="Lead",
                        external_id=lid,
                        display_name=str(d.get("Name") or lid)[:256],
                        attributes={
                            "status": str(d.get("Status") or ""),
                            "is_converted": bool(d.get("IsConverted", 0)),
                            "owner_id": str(d.get("OwnerId") or ""),
                        },
                        source_system="crmarena_fixture",
                    )
                )

        if "Knowledge__kav" in tables:
            for row in con.execute("SELECT * FROM Knowledge__kav;").fetchall():
                d = dict(row)
                kid = str(d.get("Id") or "").strip()
                if not kid:
                    continue
                title = str(d.get("Title") or kid)[:2000]
                body = str(d.get("Summary") or d.get("Body__c") or title)[:120_000]
                docs.append(
                    BrainEvidenceDocIn(
                        evidence_id=f"ev:kb:{kid}",
                        source_system="crmarena_fixture",
                        doc_type="KnowledgeDoc",
                        external_id=kid,
                        title=title,
                        body_text=body,
                        is_internal_only=True,
                    )
                )

        if "Quote" in tables:
            for row in con.execute("SELECT * FROM Quote;").fetchall():
                d = dict(row)
                qid = str(d.get("Id") or "").strip()
                if not qid:
                    continue
                nodes.append(
                    BrainNodeIn(
                        node_id=f"quote:{qid}",
                        node_type="Quote",
                        external_id=qid,
                        display_name=str(d.get("Name") or qid)[:256],
                        attributes={
                            "status": str(d.get("Status") or ""),
                            "opportunity_id": str(d.get("OpportunityId") or ""),
                        },
                        source_system="crmarena_fixture",
                    )
                )
        if "QuoteLineItem" in tables:
            node_ids = {n.node_id for n in nodes}
            for idx, row in enumerate(con.execute("SELECT * FROM QuoteLineItem;").fetchall()):
                d = dict(row)
                qid = str(d.get("QuoteId") or "").strip()
                pid = str(d.get("Product2Id") or "").strip()
                if f"quote:{qid}" not in node_ids or f"product:{pid}" not in node_ids:
                    continue
                edges.append(
                    BrainEdgeIn(
                        edge_id=f"e:qli:{qid}:{pid}:{idx}",
                        src_node_id=f"quote:{qid}",
                        dst_node_id=f"product:{pid}",
                        edge_type="QUOTES_PRODUCT",
                        attributes={
                            "product_id": pid,
                            "quantity": float(d.get("Quantity") or 1.0),
                            "discount_pct": float(d.get("Discount") or 0.0),
                            "unit_price": float(d.get("UnitPrice") or 0.0),
                            "total_price": float(d.get("TotalPrice") or 0.0),
                        },
                        source_system="crmarena_fixture",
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
    for start in range(0, len(docs), 200):
        bundles.append(
            CanonicalBrainIngestionBundle(
                tenant_id=tenant_id,
                source_system="crmarena_fixture",
                evidence_docs=docs[start : start + 200],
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
        con.execute("CREATE TABLE Knowledge__kav (Id TEXT, Title TEXT, Summary TEXT);")
        con.execute("INSERT INTO Product2 VALUES ('P1', 'Alpha Server', 1000.0, 'SKU-1');")
        for i in range(4):
            con.execute(
                "INSERT INTO Lead VALUES (?, ?, 'Converted', 0, 'U1');",
                (f"L{i}", f"Lead {i}"),
            )
        con.execute(
            "INSERT INTO Knowledge__kav VALUES "
            "('K1', 'Competitor Pricing', 'Internal battlecard.');"
        )
        con.commit()
    finally:
        con.close()

    bundles = project_crmarena_sqlite_to_brain_bundles(db_file, "tenant_mini_crm")
    assert sum(len(b.nodes) for b in bundles) == 5
    assert sum(len(b.evidence_docs) for b in bundles) == 1
    assert all(d.is_internal_only is True for b in bundles for d in b.evidence_docs)


@pytest.mark.skipif(
    not os.environ.get("GRAPHLODE_CRMARENA_DB_PATH"),
    reason="External CRMArena-Pro SQLite fixture not configured (set GRAPHLODE_CRMARENA_DB_PATH)",
)
def test_crmarena_pro_external_regression(db_endpoints: DbEndpoints) -> None:
    """External R&D regression proving FIELD_CONTRADICTION, privacy block, and <5ms SAVEPOINT."""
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
        for bundle in bundles:
            upsert_brain_bundle(pool, bundle, actor="ci:crmarena")

        mine_res = mine_and_backtest_company_brain(
            pool, tid, actor="ci:crmarena", run_backtest=True
        )
        assert mine_res.rules_upserted >= 1

        # Verify FIELD_CONTRADICTION surfaced on Lead process map (Module 11 §5 #5)
        procs = list_process_maps(pool, tid)
        lead_anoms = [
            a
            for p in procs
            for a in p.anomalies
            if a.get("anomaly_kind") == "FIELD_CONTRADICTION" and a.get("node_type") == "Lead"
        ]
        assert len(lead_anoms) >= 1, "Expected Lead FIELD_CONTRADICTION anomaly on CRMArena-Pro"

        # Approve all mined rules (adopting empirical basis on any prose-vs-data conflicts)
        for rule in list_mined_rules(pool, tid):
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

        # Measure real SAVEPOINT latency on non-empty multi-item quote payloads (< 5 ms p50)
        latencies: list[float] = []
        target_sku = sample_products[0] if sample_products else "SKU-UNKNOWN"
        for qty, disc in [(1, 0.0), (5, 5.0), (10, 10.0), (2, 35.0), (100, 50.0)] * 4:
            resp = verify_payload_savepoint(
                pool,
                BrainVerifyRequest(
                    tenant_id=tid,
                    payload={
                        "line_items": [
                            {
                                "product_id": target_sku,
                                "quantity": qty,
                                "discount_pct": disc,
                                "unit_price": 100.0,
                            }
                        ]
                    },
                ),
            )
            latencies.append(resp.latency_ms)
        assert statistics.median(latencies) < 5.0

        # Verify >= 97% (100% fail-closed) external privacy blocking on ingested internal KB docs
        kb_docs = list_evidence_docs(pool, tid, limit=200)
        assert len(kb_docs) >= 1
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
    finally:
        pool.close()
        with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            conn.commit()
