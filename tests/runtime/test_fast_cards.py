"""Failing-first Phase 2 tests and <150 ms p95 benchmark for P1/P2 FastCardService."""

from __future__ import annotations

import http.server
import json
import socketserver
import statistics
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from graphlode.adapters.embeddings import DeterministicHashEmbeddingProvider
from graphlode.runtime import (
    FastCardRequest,
    FastCardService,
    RunbookBatchUpsertRequest,
    RunbookUpsertSpec,
    VllmConfig,
    VllmEmbeddingProvider,
)
from graphlode.sandbox import ConnectionCheckoutPool
from tests.conftest import (
    DbEndpoints,
    seed_agreement,
    seed_domain_entity,
    seed_engineer,
    seed_tenant,
    seed_work_event,
    set_tenant,
)


class _TrackedCheckoutPool(ConnectionCheckoutPool):
    """ConnectionCheckoutPool tracking active checked-out sessions to prove zero-lock embedding."""

    def __init__(self, dsn: str, *, min_size: int = 1, max_size: int = 4) -> None:
        super().__init__(dsn, min_size=min_size, max_size=max_size)
        self.in_use = 0
        self._cnt_lock = threading.Lock()

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[Any]]:
        with self._cnt_lock:
            self.in_use += 1
        try:
            with super().connection() as conn:
                yield conn
        finally:
            with self._cnt_lock:
                self.in_use -= 1


class _ZeroLockAssertingEmbedder:
    """Stub <10 ms bge-m3 embedder asserting zero DB connections are checked out during calls."""

    def __init__(self, pool: _TrackedCheckoutPool) -> None:
        self._pool = pool
        self._inner = DeterministicHashEmbeddingProvider(dimension=1024)
        self.calls = 0
        self.observed_in_use: list[int] = []

    @property
    def dimension(self) -> int:
        return 1024

    @property
    def model_id(self) -> str:
        return "bge-m3"

    def embed_texts(
        self,
        texts: Sequence[str],
        *,
        timeout_sec: float | None = None,
    ) -> list[list[float]]:
        _ = timeout_sec
        self.calls += 1
        self.observed_in_use.append(self._pool.in_use)
        assert self._pool.in_use == 0, "DB connection held open during embedding call!"
        return self._inner.embed_texts(texts)


def test_fast_card_service_runbook_upsert_zero_lock_hnsw_and_50ms_brownout_150ms_p95_benchmark(
    db_endpoints: DbEndpoints,
) -> None:
    tid = "tenant_fc_bench"
    eng_cleared_top = "eng_fc_top"
    eng_cleared_second = "eng_fc_second"
    eng_uncleared = "eng_fc_uncleared"
    eng_off_shift = "eng_fc_offshift"

    pool = _TrackedCheckoutPool(db_endpoints.app_dsn, min_size=2, max_size=4)
    bge_spy = _ZeroLockAssertingEmbedder(pool)

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id=eng_cleared_top,
            held_clearances=["NV1", "ISO27001"],
            shift_minutes_free=420,
        )
        seed_engineer(
            ccur,
            engineer_id=eng_cleared_second,
            held_clearances=["NV1"],
            shift_minutes_free=180,
        )
        seed_engineer(
            ccur,
            engineer_id=eng_uncleared,
            held_clearances=[],
            shift_minutes_free=480,
        )
        seed_engineer(
            ccur,
            engineer_id=eng_off_shift,
            held_clearances=["NV1"],
            shift_minutes_free=0,
        )

    try:
        sla_due = datetime(2026, 6, 15, 11, 30, tzinfo=UTC)
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, required_clearances=["NV1"])
                agr_id = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="AGR-FC-1",
                    ruleset_status="SDM_SIGNED_OFF",
                )
                ev_p1 = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="TKT-P1-FW",
                    priority_level="P1",
                    service_timestamp="2026-06-15T10:00:00Z",
                )
                cur.execute(
                    """
                    UPDATE graphlode.work_events
                       SET authoritative_sla_due_at = %s,
                           ci_asset_refs = ARRAY['ci:fw-core-01']::text[]
                     WHERE tenant_id = %s AND event_id = %s;
                    """,
                    (sla_due, tid, ev_p1),
                )
                # Populate AGE graph vertices for WorkEvent, Agreement, and CIAsset
                cur.execute(
                    "SELECT * FROM graphlode.exec_cypher(%s, %s::ag_catalog.agtype);",
                    (
                        "MERGE (a:Agreement {agreement_id: $agr_id}) "
                        "MERGE (w:WorkEvent {event_id: $ev_id}) "
                        "MERGE (ci:CIAsset {ci_ref: $ci_ref}) "
                        "MERGE (a)-[:GOVERNS]->(w) "
                        "MERGE (w)-[:AFFECTS_CI]->(ci) "
                        "RETURN id(w)",
                        json.dumps(
                            {
                                "agr_id": str(agr_id),
                                "ev_id": str(ev_p1),
                                "ci_ref": "ci:fw-core-01",
                            }
                        ),
                    ),
                )
                # Seed an active chatter message on ev_p1
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        tenant_id, external_system, external_entity_ref, entity_type,
                        schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, 'odoo_ext', 'msg-fc-1', 'chatter_message',
                        '1.0.0', %s::jsonb, '[2026-06-15T10:00:00Z,infinity)'::tstzrange
                    );
                    """,
                    (
                        tid,
                        json.dumps(
                            {
                                "external_source_model": "helpdesk.ticket",
                                "external_event_ref": "TKT-P1-FW",
                                "sanitized_text": (
                                    "BGP session down on primary core firewall HA pair"
                                ),
                            }
                        ),
                    ),
                )
            aconn.commit()

        svc_hnsw = FastCardService(pool, embedding_provider=bge_spy)
        up_resp = svc_hnsw.upsert_runbooks(
            RunbookBatchUpsertRequest(
                tenant_id=tid,
                runbooks=[
                    RunbookUpsertSpec(
                        external_runbook_ref="rb-fw-bgp",
                        title="Core Firewall BGP HA Failover",
                        steps_md="1. Inspect BGP neighbor summary.\n2. Trigger HA failover.",
                        applicable_ci_refs=["ci:fw-core-01"],
                        priority_levels=["P1", "P2"],
                        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
                    ),
                    RunbookUpsertSpec(
                        external_runbook_ref="rb-printer",
                        title="Office Printer Toner Replacement",
                        steps_md="1. Open front tray.",
                        applicable_ci_refs=["ci:printer-02"],
                        priority_levels=["P3", "P4"],
                        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
                    ),
                ],
            )
        )
        assert up_resp.upserted_count == 2
        assert up_resp.unchanged_count == 0
        assert up_resp.embedding_model_used == "bge-m3"
        assert all(v == 0 for v in bge_spy.observed_in_use)

        # Unchanged re-upsert -> unchanged_count == 2
        up_resp_2 = svc_hnsw.upsert_runbooks(
            RunbookBatchUpsertRequest(
                tenant_id=tid,
                runbooks=[
                    RunbookUpsertSpec(
                        external_runbook_ref="rb-fw-bgp",
                        title="Core Firewall BGP HA Failover",
                        steps_md="1. Inspect BGP neighbor summary.\n2. Trigger HA failover.",
                        applicable_ci_refs=["ci:fw-core-01"],
                        priority_levels=["P1", "P2"],
                        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
                    ),
                    RunbookUpsertSpec(
                        external_runbook_ref="rb-printer",
                        title="Office Printer Toner Replacement",
                        steps_md="1. Open front tray.",
                        applicable_ci_refs=["ci:printer-02"],
                        priority_levels=["P3", "P4"],
                        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
                    ),
                ],
            )
        )
        assert (up_resp_2.upserted_count, up_resp_2.unchanged_count) == (0, 2)

        # 1. Homogeneous HNSW_VECTOR benchmark (<150 ms p95) & responder/SLA/idempotency assertions
        hnsw_samples_ms: list[float] = []
        first_card = svc_hnsw.generate_fast_card(FastCardRequest(tenant_id=tid, event_id=ev_p1))
        assert first_card.retrieval_mode == "HNSW_VECTOR"
        assert first_card.authoritative_sla_due_at == sla_due
        assert first_card.matched_runbooks[0].external_runbook_ref == "rb-fw-bgp"
        assert "ci:fw-core-01" in first_card.affected_ci_refs
        assert [r.engineer_id for r in first_card.cleared_responders] == [
            eng_cleared_top,
            eng_cleared_second,
        ]
        assert first_card.triage_status == "OPEN"
        assert all(v == 0 for v in bge_spy.observed_in_use)

        for _ in range(12):
            t0 = time.perf_counter()
            card_rep = svc_hnsw.generate_fast_card(FastCardRequest(tenant_id=tid, event_id=ev_p1))
            hnsw_samples_ms.append((time.perf_counter() - t0) * 1000.0)
            # Idempotent retry returns identical outbox_id & triage_id
            assert card_rep.outbox_id == first_card.outbox_id
            assert card_rep.triage_id == first_card.triage_id

        p95_hnsw_ms = sorted(hnsw_samples_ms)[int(len(hnsw_samples_ms) * 0.95) - 1]
        assert p95_hnsw_ms < 150.0, f"HNSW FastCard p95={p95_hnsw_ms:.2f}ms exceeded 150ms!"

        # 2. Simulated 200ms vLLM stall -> aborted at 50ms -> LEXICAL_CI_FALLBACK < 150ms p95
        release_stall = threading.Event()

        class _StallingEmbedHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                _ = (fmt, args)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                release_stall.wait(timeout=0.22)
                body_b = json.dumps(
                    {"data": [{"index": 0, "embedding": [1.0] + [0.0] * 1023}]}
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body_b)))
                self.end_headers()
                with suppress(OSError):
                    self.wfile.write(body_b)

        class _ThreadedTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
            daemon_threads = True

        stall_srv = _ThreadedTCPServer(("127.0.0.1", 0), _StallingEmbedHandler)
        stall_port = stall_srv.server_address[1]
        t_stall = threading.Thread(target=stall_srv.serve_forever, daemon=True)
        t_stall.start()
        try:
            stall_origin = f"http://127.0.0.1:{stall_port}"
            vllm_emb = VllmEmbeddingProvider(
                VllmConfig(
                    base_url=stall_origin,
                    allowed_origins=frozenset({stall_origin}),
                    embed_model="bge-m3",
                )
            )
            svc_brownout = FastCardService(
                pool,
                embedding_provider=vllm_emb,
                fast_card_embed_timeout_sec=0.05,
            )
            brownout_samples_ms: list[float] = []
            for _ in range(8):
                t0 = time.perf_counter()
                fb_card = svc_brownout.generate_fast_card(
                    FastCardRequest(tenant_id=tid, event_id=ev_p1)
                )
                brownout_samples_ms.append((time.perf_counter() - t0) * 1000.0)
                assert fb_card.retrieval_mode == "LEXICAL_CI_FALLBACK"
                assert fb_card.matched_runbooks[0].external_runbook_ref == "rb-fw-bgp"

            p95_fb_ms = sorted(brownout_samples_ms)[int(len(brownout_samples_ms) * 0.95) - 1]
            med_ms = statistics.median(brownout_samples_ms)
            assert p95_fb_ms < 150.0, (
                f"Brownout FastCard p95={p95_fb_ms:.2f}ms (median={med_ms:.1f}ms) >= 150ms"
            )
        finally:
            release_stall.set()
            stall_srv.shutdown()
            stall_srv.server_close()

        # 3. Mixed-basis inventory ({'bge-m3', 'blake2b-hash-v1'}) -> LEXICAL_CI_FALLBACK
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        tenant_id, external_system, external_entity_ref, entity_type,
                        schema_version, canonical_payload, valid_window, embedding
                    ) VALUES (
                        %s, 'graphlode_local', 'rb-mixed-hash', 'runbook',
                        '1.0.0', %s::jsonb, '[2026-01-01T00:00:00Z,infinity)'::tstzrange,
                        %s::extensions.vector(1024)
                    );
                    """,
                    (
                        tid,
                        json.dumps(
                            {
                                "external_runbook_ref": "rb-mixed-hash",
                                "title": "Hash-Seeded VPN Reset",
                                "steps_md": "1. Reset IPSec tunnel.",
                                "applicable_ci_refs": ["ci:vpn-01"],
                                "priority_levels": ["P2"],
                                "embedding_model": "blake2b-hash-v1",
                            }
                        ),
                        "[" + ",".join(["1.0"] + ["0.0"] * 1023) + "]",
                    ),
                )
            aconn.commit()

        mixed_card = svc_hnsw.generate_fast_card(FastCardRequest(tenant_id=tid, event_id=ev_p1))
        assert mixed_card.retrieval_mode == "LEXICAL_CI_FALLBACK"
        assert mixed_card.matched_runbooks[0].external_runbook_ref == "rb-fw-bgp"
    finally:
        pool.close()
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
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = ANY(%s::text[]);",
                ([eng_cleared_top, eng_cleared_second, eng_uncleared, eng_off_shift],),
            )


def test_fast_card_archive_spool_mapping_already_settled_auto_committed_and_p3_rejection(
    db_endpoints: DbEndpoints,
) -> None:
    tid = "tenant_fc_archive"
    eng_id = "eng_fc_arc_1"
    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=2)
    svc = FastCardService(pool)

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id)

    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid)
                agr_id = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="AGR-ARC-1",
                    ruleset_status="SDM_SIGNED_OFF",
                )
                # P2 archive_bundle event that is ALREADY settled on conservation_ledger
                cur.execute(
                    """
                    INSERT INTO graphlode.work_events (
                        tenant_id, agreement_id, external_system, external_source_model,
                        external_event_ref, priority_level, service_timestamp,
                        escalation_tier, ci_asset_refs
                    ) VALUES (
                        %s, %s, 'archive_bundle', 'helpdesk.ticket',
                        'TKT-ARC-P2', 'P2', '2026-06-15T12:00:00Z',
                        'L2', ARRAY['ci:db-01']::text[]
                    ) RETURNING event_id;
                    """,
                    (tid, agr_id),
                )
                r_p2 = cur.fetchone()
                assert r_p2 is not None
                ev_p2_settled = r_p2[0]

                # Seed 2.00h timesheet + 2.00h settled conservation_ledger batch
                seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="timesheet_entry",
                    external_entity_ref="ts-arc-1",
                )
                cur.execute(
                    """
                    UPDATE graphlode.domain_entities
                       SET canonical_payload = %s::jsonb
                     WHERE tenant_id = %s AND external_entity_ref = 'ts-arc-1';
                    """,
                    (
                        json.dumps(
                            {
                                "event_id": str(ev_p2_settled),
                                "engineer_id": eng_id,
                                "hours": "2.00",
                            }
                        ),
                        tid,
                    ),
                )
                b_id = uuid4()
                cur.execute(
                    """
                    INSERT INTO graphlode.conservation_ledger (
                        tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                        engineer_id, bucket, realization_class, debit_hours, credit_hours,
                        economic_value, provenance_entity_uid, prev_hash, row_hash
                    ) VALUES
                        (%s, %s, 0, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', NULL,
                         0.00, 2.00, 0.00, NULL, repeat('0', 64), repeat('0', 64)),
                        (%s, %s, 0, %s, %s, %s, 'COVERED_AYCE_DELIVERY', NULL,
                         2.00, 0.00, 0.00, NULL, repeat('0', 64), repeat('0', 64));
                    """,
                    (
                        b_id,
                        tid,
                        ev_p2_settled,
                        agr_id,
                        eng_id,
                        b_id,
                        tid,
                        ev_p2_settled,
                        agr_id,
                        eng_id,
                    ),
                )

                # Also seed a P3 event -> MUST be rejected by FastCardService
                ev_p3 = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="TKT-ARC-P3",
                    priority_level="P3",
                )
            aconn.commit()

        # Unknown event_id -> LookupError; P3 event -> ValueError
        with pytest.raises(LookupError):
            svc.generate_fast_card(FastCardRequest(tenant_id=tid, event_id=uuid4()))

        with pytest.raises(ValueError, match="P1 or P2"):
            svc.generate_fast_card(FastCardRequest(tenant_id=tid, event_id=ev_p3))

        # Settled archive_bundle P2 -> target_system == 'archive_spool' & 'AUTO_COMMITTED'
        resp = svc.generate_fast_card(FastCardRequest(tenant_id=tid, event_id=ev_p2_settled))
        assert resp.priority_level == "P2"
        assert resp.triage_status == "AUTO_COMMITTED"

        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    """
                    SELECT target_system, tx_batch_id, subtype_xmlid, is_internal,
                           recipient_partner_ids
                      FROM graphlode_ops.outbox_queue
                     WHERE tenant_id = %s AND outbox_id = %s;
                    """,
                    (tid, resp.outbox_id),
                )
                assert cur.fetchone() == ("archive_spool", None, "mail.mt_note", True, [])

                cur.execute(
                    """
                    SELECT queue_kind, status
                      FROM graphlode_ops.triage_queue
                     WHERE tenant_id = %s AND triage_id = %s;
                    """,
                    (tid, resp.triage_id),
                )
                assert cur.fetchone() == ("P1_P2_DEFERRED_SETTLEMENT", "AUTO_COMMITTED")
            aconn.rollback()
    finally:
        pool.close()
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
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = %s;",
                (eng_id,),
            )
