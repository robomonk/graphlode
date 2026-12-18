"""Wave 3 tests: Screen D Workbench RBAC/CSRF/CSP/XSS/traversal & vLLM thinking hygiene."""

from __future__ import annotations

import http.server
import json
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from graphlode.brain.models import BrainEvidenceDocIn, validate_evidence_id
from graphlode.runtime.vllm_client import (
    VllmConfig,
    VllmInferenceClient,
    VllmTransportError,
    has_thinking_leak,
    split_thinking_and_output,
    strip_thinking_for_user,
)
from graphlode.sandbox.api import create_sandbox_app
from graphlode.sandbox.trajectory import purge_tenant_runtime_artifacts
from graphlode.workbench.api import WORKBENCH_HTML_CSP
from tests.conftest import DbEndpoints, seed_tenant


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _seed_screen_d_bundle(tid: str) -> dict[str, Any]:
    now = datetime.now(UTC)
    nodes: list[dict[str, Any]] = [
        {
            "node_id": "product:SKU-1",
            "node_type": "Product",
            "external_id": "SKU-1",
            "display_name": "Alpha Server",
            "attributes": {"list_price": 1000.0},
            "source_system": "crm_sync",
        },
        {
            "node_id": "product:SKU-KIT",
            "node_type": "Product",
            "external_id": "SKU-KIT",
            "display_name": "Alpha Kit",
            "attributes": {"list_price": 150.0},
            "source_system": "crm_sync",
        },
        {
            "node_id": "account:ACC-1",
            "node_type": "Account",
            "external_id": "ACC-1",
            "display_name": "Acme Corp",
            "attributes": {},
            "source_system": "crm_sync",
        },
    ]
    edges: list[dict[str, Any]] = []
    for idx in range(1, 23):
        qid = f"Q-{idx:03d}"
        qty = 2 if idx <= 7 else (6 if idx <= 15 else 12)
        disc = 0.0 if qty < 5 else (5.0 if qty < 10 else 10.0)
        nodes.append(
            {
                "node_id": f"quote:{qid}",
                "node_type": "Quote",
                "external_id": qid,
                "display_name": f"Quote {qid}",
                "attributes": {"status": "Accepted", "account_id": "ACC-1"},
                "source_system": "crm_sync",
            }
        )
        edges.append(
            {
                "edge_id": f"e:qli:{qid}:1",
                "src_node_id": f"quote:{qid}",
                "dst_node_id": "product:SKU-1",
                "edge_type": "QUOTES_PRODUCT",
                "attributes": {
                    "product_id": "SKU-1",
                    "product_name": "Alpha Server",
                    "quantity": qty,
                    "discount_pct": disc,
                    "unit_price": 1000.0,
                    "total_price": qty * 1000.0 * (1.0 - disc / 100.0),
                },
                "source_system": "crm_sync",
            }
        )

    for i in range(1, 5):
        nodes.append(
            {
                "node_id": f"lead:LD-{i}",
                "node_type": "Lead",
                "external_id": f"LD-{i}",
                "display_name": f"Lead {i}",
                "attributes": {"status": "Converted", "is_converted": False, "owner_id": "U1"},
                "source_system": "crm_sync",
            }
        )

    docs = [
        {
            "evidence_id": "ev:kb:disc",
            "source_system": "crm_sync",
            "doc_type": "KnowledgeDoc",
            "external_id": "KB-DISC-01",
            "title": "Discount Policy <script>alert('xss')</script>",
            "body_text": (
                "Volume discounts:\n"
                "1. 5% discount for orders of at least $5.\n"
                "2. 10% discount for orders of at least $10.\n"
            ),
            "is_internal_only": True,
        },
        {
            "evidence_id": "ev:kb:warranty",
            "source_system": "crm_sync",
            "doc_type": "KnowledgeDoc",
            "external_id": "KB-WAR-01",
            "title": "Public Warranty Handbook",
            "body_text": "Hardware warranty covers 36 months.",
            "is_internal_only": True,
        },
    ]
    return {
        "tenant_id": tid,
        "source_system": "crm_sync",
        "scrub_attestation": {
            "scrubber_version": "2.0.0",
            "scrubbed_at": now.isoformat(),
            "pii_fields_redacted": 2,
            "attestation_sha256": "b" * 64,
        },
        "nodes": nodes,
        "edges": edges,
        "evidence_docs": docs,
    }


def test_evidence_id_traversal_validation_and_token_separation(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """Prove path-traversal evidence_ids and colliding sidecar/internal tokens are blocked."""
    for bad_ev in (
        "",
        "   ",
        "x/../secret",
        "x/../../../../tenant_b/brain/docs/secret",
        "/leading/slash",
        "trailing/slash/",
        "double//slash",
        "back\\slash",
        "nul\x00byte",
        "ctrl\nchar",
        "x/./y",
    ):
        with pytest.raises(ValueError):
            validate_evidence_id(bad_ev)
        with pytest.raises(ValueError):
            BrainEvidenceDocIn(
                evidence_id=bad_ev,
                source_system="crm_sync",
                doc_type="KnowledgeDoc",
                external_id="EXT-1",
            )
    assert validate_evidence_id("ev:kb:doc/2026") == "ev:kb:doc/2026"

    # Equal sidecar & internal tokens MUST fail closed even in create_sandbox_app()!
    shared_tok = "same_secret_token_0123456789_abcdef"
    with pytest.raises(ValueError, match="strictly distinct"):
        create_sandbox_app(
            app_dsn=db_endpoints.app_dsn,
            runtime_dir=tmp_path / "rt_same",
            internal_rpc_token=shared_tok,
            ingest_sidecar_token=shared_tok,
        )


def test_screen_d_workbench_rbac_csrf_csp_xss_signoff_and_skill_projection(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid = _uid("wb_brain")
    with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
        seed_tenant(cur, tenant_id=tid)
        conn.commit()

    internal_tok = "int_tok_screen_d_0123456789_abcdef"
    sidecar_tok = "sidecar_tok_screen_d_9876543210_xyz"
    runtime_dir = tmp_path / "rt"
    operators_json = json.dumps(
        [
            {"username": "alice_sdm", "password": "AliceStrongPassword!2026", "role": "SDM_ADMIN"},
            {"username": "bob_audit", "password": "BobAuditPassword!2026", "role": "AUDITOR"},
        ]
    )
    monkeypatch.setenv("GRAPHLODE_WORKBENCH_OPERATORS_JSON", operators_json)
    app = create_sandbox_app(
        app_dsn=db_endpoints.app_dsn,
        runtime_dir=runtime_dir,
        internal_rpc_token=internal_tok,
        ingest_sidecar_token=sidecar_tok,
        require_brain_scrub_attestation=True,
    )

    try:
        with TestClient(app) as client:
            # 1. Ingest company brain bundle using strictly dedicated sidecar token
            r_ing = client.post(
                "/rpc/v1/brain/ingest",
                json=_seed_screen_d_bundle(tid),
                headers={"X-Graphlode-Ingest-Token": sidecar_tok},
            )
            assert r_ing.status_code == 200

            # Sidecar token MUST NEVER access Screen D Workbench or approve rules!
            assert (
                client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/mine_and_backtest",
                    json={"run_backtest": True},
                    headers={"X-Graphlode-Internal-Token": sidecar_tok},
                ).status_code
                == 401
            )

            # Unauthenticated SSR renders login screen with strict CSP; skill.md returns 401
            r_unauth_ssr = client.get(f"/workbench/tenants/{tid}/brain")
            assert r_unauth_ssr.status_code == 200
            assert r_unauth_ssr.headers["content-security-policy"] == WORKBENCH_HTML_CSP
            assert "Graphlode Operator Authentication" in r_unauth_ssr.text
            assert client.get(f"/workbench/tenants/{tid}/brain/skill.md").status_code == 401

        # 2. Authenticate as AUDITOR (read-only)
        with TestClient(app) as audit_client:
            r_login_b = audit_client.post(
                "/rpc/v1/workbench/session",
                json={"username": "bob_audit", "password": "BobAuditPassword!2026"},
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_login_b.status_code == 200
            assert r_login_b.json()["role"] == "AUDITOR"

            # Directory shows Brain button & JSON state read works for AUDITOR
            r_dir = audit_client.get("/workbench")
            assert r_dir.status_code == 200
            assert f"/workbench/tenants/{tid}/brain" in r_dir.text
            r_json_state = audit_client.get(f"/rpc/v1/workbench/tenants/{tid}/brain")
            assert r_json_state.status_code == 200
            assert r_json_state.json()["tenant_id"] == tid

            # Screen D SSR returns 200 with strict CSP, read-only (no mutation buttons)
            r_aud_ssr = audit_client.get(f"/workbench/tenants/{tid}/brain")
            assert r_aud_ssr.status_code == 200
            assert r_aud_ssr.headers["content-security-policy"] == WORKBENCH_HTML_CSP
            assert "Company Brain Validation Workbench" in r_aud_ssr.text
            assert "Diagnostic Report (HTML)" in r_aud_ssr.text

            # Standalone printable HTML + Markdown Diagnostic Reports (zero-JS strict CSP)
            r_diag_html = audit_client.get(f"/workbench/tenants/{tid}/brain/diagnostic_report.html")
            assert r_diag_html.status_code == 200
            assert "script-src 'none'" in r_diag_html.headers["content-security-policy"]
            assert "Graphlode Sovereign Process Diagnostic Report" in r_diag_html.text
            assert "<script>" not in r_diag_html.text

            r_diag_md = audit_client.get(f"/workbench/tenants/{tid}/brain/diagnostic_report.md")
            assert r_diag_md.status_code == 200
            assert "sandbox" in r_diag_md.headers["content-security-policy"]
            assert f"# Graphlode Sovereign Process Diagnostic Report — `{tid}`" in r_diag_md.text
            assert "brain-mine-backtest-btn" not in r_aud_ssr.text
            assert "<script>alert(" not in r_aud_ssr.text
            assert "&lt;script&gt;alert(" in r_aud_ssr.text

            # Cookie-authenticated SKILL.md export succeeds for AUDITOR with sandbox CSP
            r_aud_md = audit_client.get(f"/workbench/tenants/{tid}/brain/skill.md")
            assert r_aud_md.status_code == 200
            assert r_aud_md.headers["content-type"].startswith("text/markdown")
            assert r_aud_md.headers["content-security-policy"] == "default-src 'none'; sandbox"
            assert f'filename="company_brain_{tid}.md"' in r_aud_md.headers["content-disposition"]
            assert "No customer-approved rules active" in r_aud_md.text

            # AUDITOR blocked with 403 on ALL 4 Screen D mutating RPCs
            for url, body in (
                (f"/rpc/v1/workbench/tenants/{tid}/brain/mine_and_backtest", {}),
                (
                    f"/rpc/v1/workbench/tenants/{tid}/brain/rules/rule_disc_kb_disc_01/decision",
                    {"decision": "CUSTOMER_APPROVED"},
                ),
                (
                    f"/rpc/v1/workbench/tenants/{tid}/brain/processes/proc_sales_lead_routing/decision",
                    {"decision": "CUSTOMER_APPROVED"},
                ),
                (
                    f"/rpc/v1/workbench/tenants/{tid}/brain/docs/classification",
                    {"evidence_id": "ev:kb:warranty", "is_internal_only": False},
                ),
            ):
                r_forb = audit_client.post(
                    url,
                    json=body,
                    headers={"X-Graphlode-Request": "1"},
                )
                assert r_forb.status_code == 403

        # 3. Authenticate as SDM_ADMIN (full validation gate)
        with TestClient(app) as admin_client:
            r_login_a = admin_client.post(
                "/rpc/v1/workbench/session",
                json={"username": "alice_sdm", "password": "AliceStrongPassword!2026"},
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_login_a.status_code == 200
            assert r_login_a.json()["role"] == "SDM_ADMIN"

            # Missing CSRF header -> 403
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/mine_and_backtest",
                    json={"run_backtest": True},
                ).status_code
                == 403
            )
            # Non-dict JSON, extra spoofed keys, NaN JSON, and invalid run_backtest -> 400
            for bad_body in (
                b"[1, 2, 3]",
                b'{"run_backtest": "yes"}',
                b'{"run_backtest": true, "actor": "spoofed"}',
                b'{"run_backtest": NaN}',
            ):
                assert (
                    admin_client.post(
                        f"/rpc/v1/workbench/tenants/{tid}/brain/mine_and_backtest",
                        content=bad_body,
                        headers={
                            "X-Graphlode-Request": "1",
                            "Content-Type": "application/json",
                        },
                    ).status_code
                    == 400
                )

            # Unknown tenant -> 404
            assert (
                admin_client.get("/workbench/tenants/missing_tenant_999/brain").status_code == 404
            )
            assert (
                admin_client.get("/workbench/tenants/missing_tenant_999/brain/skill.md").status_code
                == 404
            )

            # Empty body {} uses default run_backtest=True -> 200!
            r_mine = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/mine_and_backtest",
                json={},
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_mine.status_code == 200
            mine_data = r_mine.json()
            assert mine_data["prose_vs_data_conflicts"] == 1
            assert mine_data["field_contradictions_detected"] >= 1
            assert mine_data["records_backtested"] == 22

            # Screen D SSR renders BOTH candidate predicates, FIELD_CONTRADICTION, Return to Draft
            r_ssr = admin_client.get(f"/workbench/tenants/{tid}/brain")
            assert r_ssr.status_code == 200
            assert r_ssr.headers["content-security-policy"] == WORKBENCH_HTML_CSP
            assert "PROSE_VS_DATA_CONFLICT" in r_ssr.text
            assert "Candidate A — Document Prose Predicate" in r_ssr.text
            assert "Candidate B — Empirical Tier-1 Data Predicate" in r_ssr.text
            assert "FIELD_CONTRADICTION" in r_ssr.text
            assert "Return to Draft" in r_ssr.text
            assert "VERIFIED" in r_ssr.text
            assert "<script>alert(" not in r_ssr.text

            # Attempt to approve conflicted rule without conflict_resolution -> 400 GL010
            r_gl010 = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/rules/rule_disc_kb_disc_01/decision",
                json={"decision": "CUSTOMER_APPROVED"},
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_gl010.status_code == 400
            assert r_gl010.json()["sqlstate"] == "GL010"

            # Attempt to spoof actor in request body -> 400 (extra="forbid"!)
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/rules/rule_disc_kb_disc_01/decision",
                    json={
                        "decision": "CUSTOMER_APPROVED",
                        "conflict_resolution": "ADOPT_EMPIRICAL",
                        "actor": "spoofed_ceo",
                    },
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 400
            )

            # Approve conflicted rule with ADOPT_EMPIRICAL -> 200, actor strictly server-derived
            r_app = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/rules/rule_disc_kb_disc_01/decision",
                json={
                    "decision": "CUSTOMER_APPROVED",
                    "conflict_resolution": "ADOPT_EMPIRICAL",
                    "note": "Validated against billing system",
                },
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_app.status_code == 200
            app_rule = r_app.json()["rule"]
            assert app_rule["status"] == "CUSTOMER_APPROVED"
            assert app_rule["approved_by"] == "alice_sdm"

            # Reject -> Return to Draft -> Approve process map lifecycle works end-to-end
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/processes/proc_sales_lead_routing/decision",
                    json={"decision": "CUSTOMER_REJECTED"},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 200
            )
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/processes/proc_sales_lead_routing/decision",
                    json={"decision": "DRAFT"},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 200
            )
            r_proc = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/processes/proc_sales_lead_routing/decision",
                json={
                    "decision": "CUSTOMER_APPROVED",
                    "contradiction_resolutions": {
                        "Lead:status:is_converted": "status_is_authoritative"
                    },
                    "note": "Status field is authoritative",
                },
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_proc.status_code == 200
            assert r_proc.json()["process"]["status"] == "CUSTOMER_APPROVED"
            assert r_proc.json()["process"]["approved_by"] == "alice_sdm"

            # Fixed-path classification rejects missing/traversal evidence_id (400) & unknown (404)
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/docs/classification",
                    json={"is_internal_only": False},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 400
            )
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/docs/classification",
                    json={"evidence_id": "x/../secret", "is_internal_only": False},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 400
            )
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/docs/classification",
                    json={"evidence_id": "ev:does_not_exist", "is_internal_only": False},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 404
            )
            r_doc = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/docs/classification",
                json={
                    "evidence_id": "ev:kb:warranty",
                    "is_internal_only": False,
                    "note": "Approved for external customers",
                },
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_doc.status_code == 200
            assert r_doc.json()["is_internal_only"] is False
            assert r_doc.json()["classification_status"] == "CUSTOMER_CONFIRMED"

            # Cookie-authenticated SKILL.md export contains strictly approved artifacts
            r_md = admin_client.get(f"/workbench/tenants/{tid}/brain/skill.md")
            assert r_md.status_code == 200
            assert "rule_disc_kb_disc_01" in r_md.text
            assert "proc_sales_lead_routing" in r_md.text
            assert "rule_privacy_customer_isolation" not in r_md.text

            # Verify projected company_brain_skill.md exists, is purged, AND healed on restart!
            projected_path = (
                runtime_dir / ".graphlode" / "skills" / tid / "brain" / "company_brain_skill.md"
            )
            assert projected_path.is_file()
            assert "rule_disc_kb_disc_01" in projected_path.read_text(encoding="utf-8")
            purge_tenant_runtime_artifacts(runtime_dir, tid)
            assert not projected_path.exists()

        # Startup _lifespan() heals company_brain_skill.md automatically on clean runtime_dir!
        with TestClient(app):
            assert projected_path.is_file()
            assert "rule_disc_kb_disc_01" in projected_path.read_text(encoding="utf-8")
            purge_tenant_runtime_artifacts(runtime_dir, tid)
    finally:
        with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            conn.commit()


def test_vllm_strip_thinking_for_user_and_client_reasoning_hygiene() -> None:
    """Prove depth-tracking fail-closed thinking hygiene across all adversarial edge cases."""
    # 1. Complete, nested, empty, and mixed-case blocks
    out, trace = split_thinking_and_output(
        "<think>Step 1: check margin\nStep 2: verify cap</think>\nApproved quote at 5%."
    )
    assert out == "Approved quote at 5%."
    assert "check margin" in trace
    assert not has_thinking_leak(out)

    assert strip_thinking_for_user("<think></think>Exact") == "Exact"
    assert strip_thinking_for_user("</think>Exact") == "Exact"
    assert strip_thinking_for_user("Exact<think>") == "Exact"

    nested_out = strip_thinking_for_user(
        "<THINK>outer <think>inner</think> more secret</THINK>Clean answer"
    )
    assert nested_out == "Clean answer"
    assert not has_thinking_leak(nested_out)

    # 2. Goldfish B-03: Nested UNCLOSED <think> MUST NOT leak outer reasoning!
    nested_unclosed, nu_trace = split_thinking_and_output(
        "<think>outer <think>inner</think> LEAKED_OUTER_MARGIN_SECRET"
    )
    assert nested_unclosed == ""
    assert "LEAKED_OUTER_MARGIN_SECRET" in nu_trace
    assert not has_thinking_leak(nested_unclosed)

    # 3. Goldfish B-03: Multi-fragment attributed smuggling MUST NOT leak trailing CoT!
    smuggled1 = strip_thinking_for_user(
        "p1 </think foo> safe_answer <think bar> LEAKED_TRAILING_SECRET"
    )
    assert smuggled1 == "safe_answer"
    assert "LEAKED_TRAILING_SECRET" not in smuggled1
    assert not has_thinking_leak(smuggled1)

    smuggled2 = strip_thinking_for_user(
        "thought 1 </think foo> thought 2 </think bar> Final answer"
    )
    assert smuggled2 == "Final answer"
    assert "thought 2" not in smuggled2
    assert not has_thinking_leak(smuggled2)

    # 4. Unmatched leading </think>, truncated <think>, and malformed partial fragments
    unmatched_out, unmatched_trace = split_thinking_and_output(
        "Private reasoning chain without opening tag.\n</think>\nCustomer-safe reply."
    )
    assert unmatched_out == "Customer-safe reply."
    assert "Private reasoning chain" in unmatched_trace
    assert not has_thinking_leak(unmatched_out)

    trunc_out, trunc_trace = split_thinking_and_output(
        "<think>Checking internal cost margin of $420..."
    )
    assert trunc_out == ""
    assert "$420" in trunc_trace
    assert strip_thinking_for_user("Safe prefix <think>secret internal note") == "Safe prefix"
    assert strip_thinking_for_user("Safe start <think secret") == "Safe start"
    assert strip_thinking_for_user("secret </think") == ""
    assert has_thinking_leak("leaked <think> internal") is True
    assert has_thinking_leak("clean reply") is False

    # 5. Separate reasoning_content NEVER leaks into user output
    rc_out, rc_trace = split_thinking_and_output(
        "Final recommendation.",
        reasoning_content="Private CoT from vLLM reasoning parser.",
    )
    assert rc_out == "Final recommendation."
    assert "Private CoT" in rc_trace

    # 6. Live loopback stub server testing JSON Unicode escapes, trace reset on error, & edge errors
    responses_queue: list[dict[str, Any]] = [
        # (a) JSON with Unicode-escaped \u003cthink\u003e inside leaf string + reasoning fallback
        {
            "model": "Qwen/Qwen3-8B",
            "choices": [
                {
                    "message": {
                        "content": (
                            "<think>internal check</think>\n"
                            '```json\n{"ok": true, "note": "\\u003cthink\\u003e'
                            'secret\\u003c/think\\u003eSafe note", "items": ["ok"]}\n```'
                        ),
                        "reasoning_content": "",
                        "reasoning": "fallback reasoning field",
                    }
                }
            ],
            "usage": {"prompt_tokens": 50, "completion_tokens": 25},
        },
        # (b) Failing response right after (a) -> MUST clear last_reasoning_trace!
        {"choices": []},
        # (c) chat_text with unmatched </think> & valid usage
        {
            "model": "Qwen/Qwen3-8B",
            "choices": [
                {
                    "message": {
                        "content": "hidden chain\n</think>\nVerified customer answer.",
                        "reasoning_content": "extra trace",
                    }
                }
            ],
            "usage": {"prompt_tokens": 60, "completion_tokens": 30},
        },
        # (d) chat_text with content=None + reasoning_content (max_tokens hit in think)
        {
            "model": "Qwen/Qwen3-8B",
            "choices": [
                {
                    "message": {
                        "content": None,
                        "reasoning_content": "hit max_tokens inside thinking",
                    }
                }
            ],
        },
        # (e) chat_text clean output with NO reasoning_content & non-int usage
        {
            "model": "Qwen/Qwen3-8B",
            "choices": [{"message": {"content": "Plain reply."}}],
            "usage": {"prompt_tokens": True, "completion_tokens": -5},
        },
        # (f) Malformed chat_text responses (bad message, null+null, non-str content)
        {"choices": [{"message": "not-a-dict"}]},
        {"choices": [{"message": {"content": None}}]},
        {"choices": [{"message": {"content": 123}}]},
        {"choices": []},
    ]

    class _StubHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            body = json.dumps(responses_queue.pop(0)).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        origin = f"http://127.0.0.1:{port}"
        client = VllmInferenceClient(
            VllmConfig(base_url=origin, allowed_origins=frozenset({origin}))
        )
        assert client.config.chat_model == "Qwen/Qwen3-8B"
        assert client.last_reasoning_trace is None

        # (a) JSON leaf thinking leak stripped (defeats \u003cthink\u003e)
        parsed_json = client.chat_json(system_prompt="sys", user_prompt="usr", enable_thinking=True)
        assert parsed_json == {"ok": True, "note": "Safe note", "items": ["ok"]}
        assert client.last_reasoning_trace is not None
        assert "fallback reasoning field" in client.last_reasoning_trace

        # (b) Failed call resets last_reasoning_trace to None (zero cross-tenant stale leak!)
        with pytest.raises(VllmTransportError):
            client.chat_json(system_prompt="sys", user_prompt="usr")
        assert client.last_reasoning_trace is None

        # (c) chat_text normal + unmatched </think>
        text_resp = client.chat_text(system_prompt="sys", user_prompt="usr")
        assert text_resp.content == "Verified customer answer."
        assert not has_thinking_leak(text_resp.content)
        assert text_resp.prompt_tokens == 60
        assert text_resp.completion_tokens == 30

        # (d) chat_text content=None + reasoning_content -> fail-closed ""
        null_resp = client.chat_text(system_prompt="sys", user_prompt="usr")
        assert null_resp.content == ""
        assert null_resp.reasoning_trace == "hit max_tokens inside thinking"

        # (e) chat_text plain reply with zero reasoning & ignored invalid usage
        plain_resp = client.chat_text(system_prompt="sys", user_prompt="usr")
        assert plain_resp.content == "Plain reply."
        assert plain_resp.reasoning_trace is None
        assert plain_resp.prompt_tokens == 0
        assert plain_resp.completion_tokens == 0
        assert client.last_reasoning_trace is None

        # (f) Malformed envelopes raise VllmTransportError
        for _ in range(4):
            with pytest.raises(VllmTransportError):
                client.chat_text(system_prompt="sys", user_prompt="usr")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)
