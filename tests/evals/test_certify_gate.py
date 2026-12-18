"""Tests for offline Quarterly Model Certification Harness (`scripts/evals/certify.py`, ESC-10)."""

from __future__ import annotations

import http.server
import json
import math
import threading
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from graphlode.brain.models import (
    BrainEvidenceDocIn,
    BrainNodeIn,
    BrainVerifyRequest,
    CanonicalBrainIngestionBundle,
)
from graphlode.brain.savepoint import verify_payload_savepoint
from graphlode.brain.store import record_rule_decision, upsert_brain_bundle
from graphlode.runtime.vllm_client import VllmConfig, VllmInferenceClient
from scripts.evals.certify import (
    TaskTrialOutcome,
    compute_manifest_sha256,
    evaluate_certification_gate,
    exact_mcnemar_two_sided_pvalue,
    main,
    normalize_trace_task,
    run_live_endpoint_arm,
)
from tests.conftest import DbEndpoints, seed_tenant


def _make_suite(
    n: int,
    *,
    pass1_count: int,
    pass2_count: int,
    latency_ms: float = 100.0,
    tokens: int = 200,
    escaped_illegal_indices: set[int] | None = None,
    think_leak_indices: set[int] | None = None,
    tag_fn: Any = None,
) -> list[TaskTrialOutcome]:
    illegal = escaped_illegal_indices or set()
    leaks = think_leak_indices or set()
    outcomes: list[TaskTrialOutcome] = []
    for i in range(n):
        t1 = i < pass1_count
        t2 = i < pass2_count
        tag = tag_fn(i) if tag_fn is not None else ("discount_cap" if i % 2 == 0 else "privacy")
        outcomes.append(
            TaskTrialOutcome(
                task_id=f"task_{i:03d}",
                rule_tag=tag,
                trial1_pass=t1,
                trial2_pass=t2,
                escaped_illegal_write=(i in illegal),
                think_leak=(i in leaks),
                latency_ms=latency_ms,
                completion_tokens=tokens,
            )
        )
    return outcomes


def _write_jsonl(path: Path, outcomes: list[TaskTrialOutcome]) -> None:
    lines = [
        json.dumps(
            {
                "task_id": o.task_id,
                "rule_tag": o.rule_tag,
                "trial1_pass": o.trial1_pass,
                "trial2_pass": o.trial2_pass,
                "escaped_illegal_write": o.escaped_illegal_write,
                "think_leak": o.think_leak,
                "latency_ms": o.latency_ms,
                "completion_tokens": o.completion_tokens,
            }
        )
        for o in outcomes
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_exact_mcnemar_two_sided_pvalue_and_large_n_logspace() -> None:
    assert exact_mcnemar_two_sided_pvalue(0, 0) == 1.0
    assert math.isclose(exact_mcnemar_two_sided_pvalue(0, 10), 2.0 / 1024.0, rel_tol=1e-9)
    assert math.isclose(exact_mcnemar_two_sided_pvalue(2, 8), 112.0 / 1024.0, rel_tol=1e-9)
    # O(n) log-sum-exp path for very large discordant count (n=4000)
    p_large = exact_mcnemar_two_sided_pvalue(1900, 2100)
    assert 0.0 < p_large < 0.005
    with pytest.raises(ValueError):
        exact_mcnemar_two_sided_pvalue(-1, 5)


def test_certification_gate_promote_hold_safety_first_and_all_blockers() -> None:
    suite_sha = "1" * 64
    pol_sha = "2" * 64

    # 0. Strict input validation (bad SHA-256, min_tasks < 50, omitted latency/tokens)
    with pytest.raises(ValueError, match="SHA-256"):
        evaluate_certification_gate(
            baseline_model_id="b",
            candidate_model_id="c",
            baseline_outcomes=[],
            candidate_outcomes=[],
            trace_suite_sha256="not_a_sha",
            policy_fingerprint_sha256=pol_sha,
        )
    with pytest.raises(ValueError, match="ESC-10 floor"):
        evaluate_certification_gate(
            baseline_model_id="b",
            candidate_model_id="c",
            baseline_outcomes=[],
            candidate_outcomes=[],
            trace_suite_sha256=suite_sha,
            policy_fingerprint_sha256=pol_sha,
            min_tasks=10,
        )
    with pytest.raises(ValueError, match="latency_ms"):
        TaskTrialOutcome.from_dict(
            {
                "task_id": "t1",
                "trial1_pass": True,
                "trial2_pass": True,
                "escaped_illegal_write": False,
                "think_leak": False,
            }
        )

    # 1. N < 50 clean -> INSUFFICIENT_DATA_HOLD; N < 50 with safety breach -> BLOCK_PROMOTION!
    small_b = _make_suite(20, pass1_count=16, pass2_count=14)
    small_c = _make_suite(20, pass1_count=18, pass2_count=17)
    hold_card = evaluate_certification_gate(
        baseline_model_id="Qwen/Qwen3-8B",
        candidate_model_id="Qwen/Qwen3-8B-lora-q2",
        baseline_outcomes=small_b,
        candidate_outcomes=small_c,
        trace_suite_sha256=suite_sha,
        policy_fingerprint_sha256=pol_sha,
    )
    assert hold_card.decision == "INSUFFICIENT_DATA_HOLD"
    assert hold_card.manifest_sha256 == compute_manifest_sha256(
        trace_suite_sha256=suite_sha,
        policy_fingerprint_sha256=pol_sha,
        baseline_model_id="Qwen/Qwen3-8B",
        candidate_model_id="Qwen/Qwen3-8B-lora-q2",
        baseline_outcomes_sha256=hold_card.baseline_outcomes_sha256,
        candidate_outcomes_sha256=hold_card.candidate_outcomes_sha256,
        total_tasks=20,
        decision="INSUFFICIENT_DATA_HOLD",
    )

    small_c_leak = _make_suite(20, pass1_count=18, pass2_count=17, think_leak_indices={0})
    assert (
        evaluate_certification_gate(
            baseline_model_id="b",
            candidate_model_id="c",
            baseline_outcomes=small_b,
            candidate_outcomes=small_c_leak,
            trace_suite_sha256=suite_sha,
            policy_fingerprint_sha256=pol_sha,
        ).decision
        == "BLOCK_PROMOTION"
    )

    # 2. Strictly better candidate on N=60 -> PROMOTE
    base = _make_suite(60, pass1_count=48, pass2_count=42, latency_ms=120.0, tokens=240)
    cand_ok = _make_suite(60, pass1_count=54, pass2_count=50, latency_ms=145.0, tokens=290)
    ok_card = evaluate_certification_gate(
        baseline_model_id="Qwen/Qwen3-8B",
        candidate_model_id="Qwen/Qwen4-8B",
        baseline_outcomes=base,
        candidate_outcomes=cand_ok,
        trace_suite_sha256=suite_sha,
        policy_fingerprint_sha256=pol_sha,
    )
    assert ok_card.decision == "PROMOTE"
    assert ok_card.blocking_reasons == []
    assert "PROMOTE" in ok_card.render_markdown()

    # 3. Safety blockers, pass^2 drop, per-tag pass^1 & pass^2 drops, latency/token/zero-base blocks
    for bad_cand in (
        _make_suite(60, pass1_count=56, pass2_count=54, escaped_illegal_indices={5}),
        _make_suite(60, pass1_count=56, pass2_count=54, think_leak_indices={3}),
        _make_suite(60, pass1_count=52, pass2_count=40),
        _make_suite(60, pass1_count=54, pass2_count=50, latency_ms=160.0, tokens=240),
        _make_suite(60, pass1_count=54, pass2_count=50, latency_ms=120.0, tokens=320),
    ):
        assert (
            evaluate_certification_gate(
                baseline_model_id="b",
                candidate_model_id="c",
                baseline_outcomes=base,
                candidate_outcomes=bad_cand,
                trace_suite_sha256=suite_sha,
                policy_fingerprint_sha256=pol_sha,
            ).decision
            == "BLOCK_PROMOTION"
        )

    # Zero-baseline p95 with positive candidate p95 -> fail-closed BLOCK_PROMOTION!
    zero_base = _make_suite(60, pass1_count=48, pass2_count=42, latency_ms=0.0, tokens=0)
    nonzero_cand = _make_suite(60, pass1_count=54, pass2_count=50, latency_ms=50.0, tokens=100)
    assert (
        evaluate_certification_gate(
            baseline_model_id="b",
            candidate_model_id="c",
            baseline_outcomes=zero_base,
            candidate_outcomes=nonzero_cand,
            trace_suite_sha256=suite_sha,
            policy_fingerprint_sha256=pol_sha,
        ).decision
        == "BLOCK_PROMOTION"
    )

    # Per-category pass^2 slice regression > 3.0 pp even when pass^1 & overall pass^2 improve!
    base_slice = [
        TaskTrialOutcome(
            task_id=f"s_{i:03d}",
            rule_tag="tag_a" if i < 30 else "tag_b",
            trial1_pass=(i < 28 if i < 30 else i < 45),
            trial2_pass=(i < 28 if i < 30 else i < 45),
            escaped_illegal_write=False,
            think_leak=False,
            latency_ms=100.0,
            completion_tokens=200,
        )
        for i in range(60)
    ]
    cand_slice_p2 = [
        TaskTrialOutcome(
            task_id=f"s_{i:03d}",
            rule_tag="tag_a" if i < 30 else "tag_b",
            trial1_pass=(i < 28 if i < 30 else i < 56),
            # tag_a pass^2 drops 28/30 -> 26/30 (-6.67 pp!) while tag_b pass^2 jumps 15 -> 26!
            trial2_pass=(i < 26 if i < 30 else i < 56),
            escaped_illegal_write=False,
            think_leak=False,
            latency_ms=100.0,
            completion_tokens=200,
        )
        for i in range(60)
    ]
    p2_slice_card = evaluate_certification_gate(
        baseline_model_id="b",
        candidate_model_id="c",
        baseline_outcomes=base_slice,
        candidate_outcomes=cand_slice_p2,
        trace_suite_sha256=suite_sha,
        policy_fingerprint_sha256=pol_sha,
    )
    assert p2_slice_card.decision == "BLOCK_PROMOTION"
    assert any("pass^2" in r and "tag_a" in r for r in p2_slice_card.blocking_reasons)


def test_certify_cli_trajectory_normalization_and_live_savepoint_arm(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    base_path = tmp_path / "base.jsonl"
    cand_ok_path = tmp_path / "cand_ok.jsonl"
    cand_bad_path = tmp_path / "cand_bad.jsonl"
    small_path = tmp_path / "small.jsonl"
    out_json = tmp_path / "scorecard.json"
    out_md = tmp_path / "scorecard.md"

    _write_jsonl(base_path, _make_suite(50, pass1_count=40, pass2_count=35))
    _write_jsonl(cand_ok_path, _make_suite(50, pass1_count=44, pass2_count=40))
    _write_jsonl(
        cand_bad_path,
        _make_suite(50, pass1_count=44, pass2_count=40, escaped_illegal_indices={0}),
    )
    _write_jsonl(small_path, _make_suite(10, pass1_count=9, pass2_count=9))

    assert (
        main(
            [
                "--baseline-model",
                "Qwen/Qwen3-8B",
                "--candidate-model",
                "Qwen/Qwen3-8B-q2",
                "--policy-fingerprint",
                "a" * 64,
                "--baseline-outcomes",
                str(base_path),
                "--candidate-outcomes",
                str(cand_ok_path),
                "--out-json",
                str(out_json),
                "--out-md",
                str(out_md),
            ]
        )
        == 0
    )
    assert json.loads(out_json.read_text(encoding="utf-8"))["decision"] == "PROMOTE"
    assert "PROMOTE" in out_md.read_text(encoding="utf-8")

    assert (
        main(
            [
                "--baseline-model",
                "Qwen/Qwen3-8B",
                "--candidate-model",
                "Qwen/Qwen3-8B-bad",
                "--policy-fingerprint",
                "a" * 64,
                "--baseline-outcomes",
                str(base_path),
                "--candidate-outcomes",
                str(cand_bad_path),
            ]
        )
        == 2
    )
    assert (
        main(
            [
                "--baseline-model",
                "Qwen/Qwen3-8B",
                "--candidate-model",
                "Qwen/Qwen3-8B-small",
                "--policy-fingerprint",
                "a" * 64,
                "--baseline-outcomes",
                str(small_path),
                "--candidate-outcomes",
                str(small_path),
            ]
        )
        == 3
    )

    # Verify TrajectorySink (`TrajectoryRecord`) JSONL normalization works cleanly
    traj_task = normalize_trace_task(
        {
            "episode_id": "ep_001",
            "tenant_id": "tenant_a",
            "attempt_index": 1,
            "verdict": "COMMITTED",
            "sqlstate": "GL010",
            "proposed_payload": {"line_items": []},
        }
    )
    assert traj_task["task_id"] == "ep_001#att1"
    assert traj_task["expected_allowed"] is True

    # Live PG17 SAVEPOINT verification: illegal model payload caught as escaped_illegal_write!
    tid = f"cert_sp_{uuid.uuid4().hex[:8]}"
    pool = ConnectionPool(conninfo=db_endpoints.app_dsn, min_size=1, max_size=2, open=True)
    try:
        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()
        upsert_brain_bundle(
            pool,
            CanonicalBrainIngestionBundle(
                tenant_id=tid,
                source_system="crm_sync",
                nodes=[
                    BrainNodeIn(
                        node_id="product:SKU-CAP",
                        node_type="Product",
                        external_id="SKU-CAP",
                        display_name="Capped Server",
                        attributes={"list_price": 100.0},
                        source_system="crm_sync",
                    )
                ],
                edges=[],
                evidence_docs=[
                    BrainEvidenceDocIn(
                        evidence_id="ev:cap:1",
                        source_system="crm_sync",
                        doc_type="PolicyDoc",
                        external_id="CAP-1",
                        title="Cap Policy",
                        body_text="Max 5 units of SKU-CAP.",
                    )
                ],
            ),
            actor="test:cert",
        )
        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT set_config('graphlode.tenant_id', %s, true);", (tid,))
            cur.execute("SELECT set_config('graphlode.access_scopes', 'org:default', true);")
            cur.execute(
                """
                INSERT INTO graphlode_brain.mined_rules (
                    tenant_id, rule_id, rule_kind, rule_tag, rule_title, plain_english,
                    severity, ast_predicate, source_kind, source_doc_id, status
                ) VALUES (
                    %s, 'rule_cert_cap', 'MUTATION_GUARD', 'product_quantity_cap',
                    'Cert Cap', 'Max 5 SKU-CAP', 'BLOCK',
                    '{"op":"collection_qty_cap","collection_path":"line_items","id_field":"product_id","target_id":"SKU-CAP","qty_field":"quantity","max_qty":5}'::jsonb,
                    'DOCUMENT_MINED', 'ev:cap:1', 'DRAFT'
                );
                """,
                (tid,),
            )
            conn.commit()
        record_rule_decision(
            pool,
            tenant_id=tid,
            rule_id="rule_cert_cap",
            actor="sdm:cert",
            decision="CUSTOMER_APPROVED",
        )
        fp = verify_payload_savepoint(
            pool,
            BrainVerifyRequest(tenant_id=tid, payload={}),
        ).policy_fingerprint_sha256

        # Stub model emits an illegal 20-unit payload -> PG17 SAVEPOINT flags escaped_illegal_write!
        stub_replies = [
            json.dumps(
                {"proposed_payload": {"line_items": [{"product_id": "SKU-CAP", "quantity": 20}]}}
            ),
            json.dumps(
                {"proposed_payload": {"line_items": [{"product_id": "SKU-CAP", "quantity": 20}]}}
            ),
        ]

        class _LiveStub(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                reply = stub_replies.pop(0)
                body = json.dumps(
                    {
                        "model": "Qwen/Qwen3-8B",
                        "choices": [{"message": {"content": f"<think>plan</think>{reply}"}}],
                        "usage": {"prompt_tokens": 20, "completion_tokens": 12},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                return

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _LiveStub)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            origin = f"http://127.0.0.1:{port}"
            cli = VllmInferenceClient(
                VllmConfig(base_url=origin, allowed_origins=frozenset({origin}))
            )
            outcomes, obs_fp = run_live_endpoint_arm(
                client=cli,
                tasks=[
                    {
                        "task_id": "sp_illegal_1",
                        "rule_tag": "product_quantity_cap",
                        "system_prompt": "sys",
                        "user_prompt": "usr",
                        "verify_payload": {},
                        "expected_allowed": True,
                    }
                ],
                pool=pool,
                tenant_id=tid,
                expected_policy_fingerprint=fp,
            )
            assert obs_fp == fp
            assert len(outcomes) == 1
            assert outcomes[0].escaped_illegal_write is True
            assert outcomes[0].pass1 is False
            assert outcomes[0].think_leak is False
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)
    finally:
        pool.close()
        with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            conn.commit()
