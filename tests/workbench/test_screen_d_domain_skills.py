"""Task 6 TDD tests: Screen D Domain Skills diff, Autonomy/LoRA sign-off, exports & corrections."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import uuid
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from graphlode.brain.models import (
    BrainKpiSnapshot,
    BrainWorkbenchStateResponse,
    DomainSkillIn,
    DomainSkillRecord,
)
from graphlode.brain.store import verify_audit_chain
from graphlode.db.tx import tenant_transaction
from graphlode.sandbox.api import create_sandbox_app
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.trajectory import TrajectorySink, purge_tenant_runtime_artifacts
from graphlode.workbench.api import QBR_EXPORT_HTML_CSP, WORKBENCH_HTML_CSP
from graphlode.workbench.scorecard import QBR_REPORT_STYLE_SHA256_B64
from graphlode.workbench.templates import (
    render_brain_diagnostic_html,
    render_brain_diagnostic_markdown,
    render_brain_page,
)
from tests.conftest import DbEndpoints, seed_tenant

_STYLE_BLOCK_RE = re.compile(r"<style>(.*?)</style>", re.DOTALL)
_EXTERNAL_URL_RE = re.compile(r"https?://", re.IGNORECASE)


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


class _CspDomSecurityAuditor(HTMLParser):
    """Strict DOM auditor enforcing zero inline scripts, zero on* handlers, zero inline styles."""

    _FORBIDDEN_TAGS: frozenset[str] = frozenset(
        {"img", "svg", "iframe", "object", "embed", "applet", "base"}
    )

    def __init__(self, *, allow_external_workbench_scripts: bool) -> None:
        super().__init__(convert_charrefs=False)
        self._allow_scripts = allow_external_workbench_scripts
        self.script_srcs: list[str | None] = []
        self.style_blocks: list[str] = []
        self._in_script = False
        self._in_style = False
        self._style_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        assert t not in self._FORBIDDEN_TAGS, f"Forbidden HTML tag <{t}> rendered"
        attr_dict = {k.lower(): v for k, v in attrs}
        for attr_name, attr_val in attr_dict.items():
            assert not attr_name.startswith("on"), f"Inline event handler {attr_name}= forbidden"
            assert attr_name != "style", "Inline style= attribute violates CSP"
            if attr_name in ("src", "href", "action") and attr_val is not None:
                v = attr_val.strip().lower()
                assert not (
                    v.startswith("http://")
                    or v.startswith("https://")
                    or v.startswith("//")
                    or v.startswith("javascript:")
                ), f"Unsafe external or javascript URL in {attr_name}={attr_val!r}"
        if t == "script":
            assert self._allow_scripts, "<script> tag forbidden in QBR/diagnostic HTML export"
            self.script_srcs.append(attr_dict.get("src"))
            assert "defer" in attr_dict, "<script> tag missing defer attribute"
            self._in_script = True
        elif t == "style":
            assert not self._allow_scripts, "Inline <style> tag forbidden under WORKBENCH_HTML_CSP"
            self._in_style = True
            self._style_buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "script":
            self._in_script = False
        elif t == "style":
            self._in_style = False
            self.style_blocks.append("".join(self._style_buf))

    def handle_data(self, data: str) -> None:
        if self._in_script:
            assert data.strip() == "", "Inline <script> code is forbidden under WORKBENCH_HTML_CSP"
        elif self._in_style:
            self._style_buf.append(data)


def _assert_workbench_ssr_csp_clean(html_text: str) -> None:
    assert _EXTERNAL_URL_RE.search(html_text) is None, "External URL found in Workbench SSR HTML"
    auditor = _CspDomSecurityAuditor(allow_external_workbench_scripts=True)
    auditor.feed(html_text)
    auditor.close()
    assert auditor.script_srcs == [
        "/workbench/static/htmx.min.js",
        "/workbench/static/workbench.js",
    ]


def _assert_diagnostic_export_csp_clean(html_text: str, csp_header: str) -> None:
    assert csp_header == QBR_EXPORT_HTML_CSP
    assert "script-src 'none'" in csp_header
    auditor = _CspDomSecurityAuditor(allow_external_workbench_scripts=False)
    auditor.feed(html_text)
    auditor.close()
    assert auditor.script_srcs == []
    assert len(auditor.style_blocks) == 1
    style_matches = _STYLE_BLOCK_RE.findall(html_text)
    assert len(style_matches) == 1
    computed_b64 = base64.b64encode(
        hashlib.sha256(style_matches[0].encode("utf-8")).digest()
    ).decode("ascii")
    assert computed_b64 == QBR_REPORT_STYLE_SHA256_B64
    assert f"'sha256-{computed_b64}'" in csp_header


def _seed_manufacturing_brain_bundle(tid: str) -> dict[str, Any]:
    now = datetime.now(UTC)
    nodes: list[dict[str, Any]] = [
        {
            "node_id": "product:SKU-VALVE-01",
            "node_type": "Product",
            "external_id": "SKU-VALVE-01",
            "display_name": "Sterile Titanium Valve",
            "attributes": {"list_price": 500.0},
            "source_system": "erp_sync",
        },
        {
            "node_id": "account:CUST-ACME",
            "node_type": "Account",
            "external_id": "CUST-ACME",
            "display_name": "Acme Medical GmbH",
            "attributes": {},
            "source_system": "erp_sync",
        },
        {
            "node_id": "account:CUST-OTHER",
            "node_type": "Account",
            "external_id": "CUST-OTHER",
            "display_name": "Zenith Biologics AG",
            "attributes": {},
            "source_system": "erp_sync",
        },
    ]
    edges: list[dict[str, Any]] = []
    stages = ("Draft", "ThreeWayMatch", "Approved", "Posted")
    for idx in range(1, 9):
        po_id = f"PO-{idx:03d}"
        st = stages[(idx - 1) % len(stages)]
        nodes.append(
            {
                "node_id": f"po:{po_id}",
                "node_type": "PurchaseOrder",
                "external_id": po_id,
                "display_name": f"Purchase Order {po_id}",
                "attributes": {
                    "status": st,
                    "plant": "PLANT-DE-01" if idx % 2 == 0 else "PLANT-AU-02",
                    "assigned_to": "buyer_team_eu" if idx % 2 == 0 else "buyer_team_apac",
                    "total_amount": 2500.0 * idx,
                },
                "source_system": "erp_sync",
            }
        )
        edges.append(
            {
                "edge_id": f"e:po_prod:{po_id}",
                "src_node_id": f"po:{po_id}",
                "dst_node_id": "product:SKU-VALVE-01",
                "edge_type": "ORDERS_PRODUCT",
                "attributes": {"product_id": "SKU-VALVE-01", "quantity": idx * 5},
                "source_system": "erp_sync",
            }
        )
    docs = [
        {
            "evidence_id": "ev:sop:p2p_01",
            "source_system": "erp_sync",
            "doc_type": "PolicyDoc",
            "external_id": "SOP-P2P-01",
            "title": "Procurement 3-Way Match Policy",
            "body_text": (
                "All supplier invoices require PO, GRN, and QC lot release verification. "
                "Maximum quantity per order of SKU-VALVE-01 is 100 units."
            ),
            "is_internal_only": True,
        }
    ]
    return {
        "tenant_id": tid,
        "source_system": "erp_sync",
        "scrub_attestation": {
            "scrubber_version": "2.2.0",
            "scrubbed_at": now.isoformat(),
            "pii_fields_redacted": 0,
            "attestation_sha256": "a" * 64,
        },
        "nodes": nodes,
        "edges": edges,
        "evidence_docs": docs,
    }


def _setup_workbench_test_env(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[str, Any, str, str, Path, ConnectionCheckoutPool]:
    tid = _uid("wb_sk")
    with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
        seed_tenant(cur, tenant_id=tid)
        conn.commit()

    internal_tok = "int_tok_task6_screen_d_0123456789_abcdef"
    sidecar_tok = "sidecar_tok_task6_screen_d_9876543210_xyz"
    runtime_dir = tmp_path / f"rt_{tid}"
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
    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=2)
    return tid, app, internal_tok, sidecar_tok, runtime_dir, pool


def _deprovision_env(
    db_endpoints: DbEndpoints,
    pool: ConnectionCheckoutPool,
    runtime_dir: Path,
    tid: str,
) -> None:
    pool.close()
    purge_tenant_runtime_artifacts(runtime_dir, tid)
    with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
        conn.commit()


def test_screen_d_renders_domain_skills_diff_and_enforces_rbac_csrf_csp(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove Screen D renders v1->v2 skill diffs, POLICY_DRIFT_DETECTED, XSS escaping & RBAC/CSP."""
    tid, app, _internal_tok, sidecar_tok, runtime_dir, db_pool = _setup_workbench_test_env(
        db_endpoints, tmp_path, monkeypatch
    )
    try:
        with TestClient(app) as client:
            r_ing = client.post(
                "/rpc/v1/brain/ingest",
                json=_seed_manufacturing_brain_bundle(tid),
                headers={"X-Graphlode-Ingest-Token": sidecar_tok},
            )
            assert r_ing.status_code == 200

            sample_skill = DomainSkillIn(
                skill_id="skill_p2p_three_way_match",
                skill_title="P2P 3-Way Match <script>alert('xss_title')</script>",
                domain_summary="Verify PO, GRN & QC release <img src=x onerror=alert(1)>",
                is_external_safe=False,
                autonomy_tier="ASSISTED_APPROVAL",
                lora_adapter_id="lora_p2p_match:v1",
                operating_sop="v1 SOP: Match PO line items against GRN quantities.",
                context_tool_playbook="v1 Playbook: Run SAVEPOINT verify before posting voucher.",
                common_pitfalls="v1 Pitfall: Never bypass QC hold <script>alert('pit')</script>.",
                validator_checklist="v1 Checklist: Escalate price variance > 2%.",
                source_kind="OPERATOR_AUTHORED",
            ).model_dump(mode="json")

            # Unauthenticated & sidecar token requests MUST fail with 401 on all 3 new RPCs
            for path, payload in (
                (
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/upsert",
                    {"skill": sample_skill},
                ),
                (
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_p2p_three_way_match/decision",
                    {"decision": "CUSTOMER_APPROVED"},
                ),
                (
                    f"/rpc/v1/workbench/tenants/{tid}/brain/corrections",
                    {"query": "Check PO-001", "corrected_response": "Verified PO-001 status."},
                ),
            ):
                assert client.post(path, json=payload).status_code == 401
                assert (
                    client.post(
                        path,
                        json=payload,
                        headers={"X-Graphlode-Internal-Token": sidecar_tok},
                    ).status_code
                    == 401
                )
                assert (
                    client.post(
                        path,
                        json=payload,
                        headers={"X-Graphlode-Ingest-Token": sidecar_tok},
                    ).status_code
                    == 401
                )

        # AUDITOR is strictly read-only -> 403 on all 3 new mutation endpoints
        with TestClient(app) as audit_client:
            r_login_aud = audit_client.post(
                "/rpc/v1/workbench/session",
                json={"username": "bob_audit", "password": "BobAuditPassword!2026"},
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_login_aud.status_code == 200

            for path, payload in (
                (
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/upsert",
                    {"skill": sample_skill},
                ),
                (
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_p2p_three_way_match/decision",
                    {"decision": "CUSTOMER_APPROVED"},
                ),
                (
                    f"/rpc/v1/workbench/tenants/{tid}/brain/corrections",
                    {"query": "Check PO-001", "corrected_response": "Verified PO-001 status."},
                ),
            ):
                r_forb = audit_client.post(
                    path,
                    json=payload,
                    headers={"X-Graphlode-Request": "1"},
                )
                assert r_forb.status_code == 403

        # SDM_ADMIN workflow: CSRF check, tenant_id binding, actor override, v1 -> v2 diff & drift
        with TestClient(app) as admin_client:
            r_login_adm = admin_client.post(
                "/rpc/v1/workbench/session",
                json={"username": "alice_sdm", "password": "AliceStrongPassword!2026"},
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_login_adm.status_code == 200

            # Missing X-Graphlode-Request: 1 CSRF header -> 403 on all 3 endpoints
            for path, payload in (
                (
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/upsert",
                    {"skill": sample_skill},
                ),
                (
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_p2p_three_way_match/decision",
                    {"decision": "CUSTOMER_APPROVED"},
                ),
                (
                    f"/rpc/v1/workbench/tenants/{tid}/brain/corrections",
                    {"query": "Check PO-001", "corrected_response": "Verified PO-001 status."},
                ),
            ):
                assert admin_client.post(path, json=payload).status_code == 403

            # Mismatched body tenant_id -> 400/422
            r_mismatch_up = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/skills/upsert",
                json={"tenant_id": "other_tenant_xyz", "skill": sample_skill},
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_mismatch_up.status_code in (400, 422)

            r_mismatch_corr = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/corrections",
                json={
                    "tenant_id": "other_tenant_xyz",
                    "query": "Check PO-001",
                    "corrected_response": "Verified PO-001 status.",
                },
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_mismatch_corr.status_code in (400, 422)

            # Run miner to auto-seed whole-company domain skills
            r_mine = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/mine_and_backtest",
                json={"run_backtest": True},
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_mine.status_code == 200
            assert r_mine.json()["skills_seeded"] >= 1

            # Upsert v1 DRAFT with spoofed client actor -> server overrides actor to 'alice_sdm'!
            r_up_v1 = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/skills/upsert",
                json={
                    "tenant_id": tid,
                    "actor": "spoofed_client_actor",
                    "skill": sample_skill,
                    "note": "Initial v1 operator skill",
                },
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_up_v1.status_code == 200, r_up_v1.text
            v1_data = r_up_v1.json()["skill"]
            assert v1_data["version"] == 1
            assert v1_data["status"] == "DRAFT"
            v1_sha = v1_data["content_sha256"]

            with tenant_transaction(db_pool, tid, read_only=True) as (_, cur):
                cur.execute(
                    """
                    SELECT actor
                      FROM graphlode_brain.audit_trail
                     WHERE tenant_id = %s
                       AND event_type = 'SKILL_DRAFT_STAGED'
                       AND subject_id = 'skill_p2p_three_way_match:v1'
                     ORDER BY tenant_seq DESC
                     LIMIT 1;
                    """,
                    (tid,),
                )
                audit_row = cur.fetchone()
                assert audit_row is not None
                assert audit_row[0] == "alice_sdm"

            # Client-supplied actor on decision endpoint is rejected (extra="forbid" -> 400)
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_p2p_three_way_match/decision",
                    json={"decision": "CUSTOMER_APPROVED", "actor": "spoofed_ceo"},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 400
            )

            # Approve v1 with SDM_ADMIN setting autonomy_tier & lora_adapter_id
            r_app_v1 = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_p2p_three_way_match/decision",
                json={
                    "decision": "CUSTOMER_APPROVED",
                    "version": 1,
                    "autonomy_tier": "ASSISTED_APPROVAL",
                    "lora_adapter_id": "lora_p2p_match:v1",
                    "note": "Approved v1 for assisted P2P review",
                },
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_app_v1.status_code == 200, r_app_v1.text
            assert r_app_v1.json()["skill"]["status"] == "CUSTOMER_APPROVED"
            assert r_app_v1.json()["skill"]["approved_by"] == "alice_sdm"

            # Stage v2 DRAFT alongside live v1 CUSTOMER_APPROVED
            v2_skill = {
                **sample_skill,
                "evolution_round": 1,
                "source_kind": "HARNESS2_EVOLVED",
                "autonomy_tier": "BOUNDED_AUTO_EXECUTE",
                "lora_adapter_id": "lora_p2p_match_opd:v2",
                "operating_sop": (
                    "v2 SOP: Match PO, GRN, and ISO-13485 lot certificate before release."
                ),
                "common_pitfalls": "v2 Pitfall: Block split-PO threshold circumvention.",
            }
            r_up_v2 = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/skills/upsert",
                json={"skill": v2_skill, "note": "Harness2 round 1 candidate"},
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_up_v2.status_code == 200, r_up_v2.text
            v2_data = r_up_v2.json()["skill"]
            assert v2_data["version"] == 2
            assert v2_data["status"] == "DRAFT"
            assert v2_data["parent_sha256"] == v1_sha

            # Render Screen D as SDM_ADMIN: verify CSP, XSS escaping, 4 sections, and v1 -> v2 diff
            r_ssr_adm = admin_client.get(f"/workbench/tenants/{tid}/brain")
            assert r_ssr_adm.status_code == 200
            assert r_ssr_adm.headers["content-security-policy"] == WORKBENCH_HTML_CSP
            _assert_workbench_ssr_csp_clean(r_ssr_adm.text)

            assert "<script>alert(" not in r_ssr_adm.text
            assert "<img src=x" not in r_ssr_adm.text
            assert "&lt;script&gt;alert(&#39;xss_title&#39;)&lt;/script&gt;" in r_ssr_adm.text
            assert "skill_p2p_three_way_match" in r_ssr_adm.text
            assert "HARNESS2_EVOLVED" in r_ssr_adm.text
            assert "ASSISTED_APPROVAL" in r_ssr_adm.text
            assert "BOUNDED_AUTO_EXECUTE" in r_ssr_adm.text
            assert "SHADOW_OBSERVE" in r_ssr_adm.text
            assert "lora_p2p_match:v1" in r_ssr_adm.text
            assert "lora_p2p_match_opd:v2" in r_ssr_adm.text
            assert v1_sha in r_ssr_adm.text
            assert v2_data["content_sha256"] in r_ssr_adm.text
            assert "v1 -> v2" in r_ssr_adm.text or "v1 -&gt; v2" in r_ssr_adm.text
            assert "v1 SOP: Match PO line items against GRN quantities." in r_ssr_adm.text
            assert (
                "v2 SOP: Match PO, GRN, and ISO-13485 lot certificate before release."
                in r_ssr_adm.text
            )
            assert "v1 Playbook: Run SAVEPOINT verify before posting voucher." in r_ssr_adm.text
            assert "v1 Checklist: Escalate price variance &gt; 2%." in r_ssr_adm.text
            assert 'data-action="brain-skill-decision-btn"' in r_ssr_adm.text

            # Approve v2 -> v1 becomes SUPERSEDED, then mutate policy to trigger drift!
            r_app_v2 = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_p2p_three_way_match/decision",
                json={
                    "decision": "CUSTOMER_APPROVED",
                    "version": 2,
                    "autonomy_tier": "BOUNDED_AUTO_EXECUTE",
                    "lora_adapter_id": "lora_p2p_match_opd:v2",
                    "note": "Promoted v2 after diff review",
                },
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_app_v2.status_code == 200
            assert r_app_v2.json()["skill"]["version"] == 2
            assert r_app_v2.json()["skill"]["status"] == "CUSTOMER_APPROVED"

            # Insert & approve a new policy rule so current_policy_fingerprint_sha256 changes
            with tenant_transaction(db_pool, tid, commit=True) as (_, cur):
                cur.execute(
                    """
                    INSERT INTO graphlode_brain.mined_rules (
                        tenant_id, rule_id, rule_kind, rule_tag, rule_title, plain_english,
                        severity, ast_predicate, source_kind, status
                    )
                    VALUES (
                        %s, 'rule_valve_qty_cap_100', 'MUTATION_GUARD', 'product_quantity_cap',
                        'Valve Max Qty 100', 'Cap SKU-VALVE-01 orders at 100 units.',
                        'BLOCK', %s::jsonb, 'DOCUMENT_MINED', 'DRAFT'
                    );
                    """,
                    (
                        tid,
                        json.dumps(
                            {
                                "op": "collection_qty_cap",
                                "collection_path": "line_items",
                                "id_field": "product_id",
                                "target_id": "SKU-VALVE-01",
                                "qty_field": "quantity",
                                "max_qty": 100,
                            }
                        ),
                    ),
                )
            r_rule_app = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/rules/rule_valve_qty_cap_100/decision",
                json={"decision": "CUSTOMER_APPROVED", "note": "Arm qty cap"},
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_rule_app.status_code == 200

            # Verify JSON state exposes policy_fingerprint_sha256 & superseded v1->v2 diff
            r_state = admin_client.get(f"/rpc/v1/workbench/tenants/{tid}/brain")
            assert r_state.status_code == 200
            state_json = r_state.json()
            assert len(state_json["policy_fingerprint_sha256"]) == 64
            v2_state = next(
                s
                for s in state_json["domain_skills"]
                if s["skill_id"] == "skill_p2p_three_way_match" and s["version"] == 2
            )
            assert v2_state["policy_fingerprint_sha256"] != state_json["policy_fingerprint_sha256"]
            assert v2_state["policy_drift_detected"] is True

            # Screen D SSR flags POLICY_DRIFT_DETECTED and keeps v1 -> v2 diff from superseded v1
            r_ssr_drift = admin_client.get(f"/workbench/tenants/{tid}/brain")
            assert r_ssr_drift.status_code == 200
            _assert_workbench_ssr_csp_clean(r_ssr_drift.text)
            assert "POLICY_DRIFT_DETECTED" in r_ssr_drift.text
            assert "v1 SOP: Match PO line items against GRN quantities." in r_ssr_drift.text

        # AUDITOR SSR renders read-only skills + POLICY_DRIFT_DETECTED with zero mutation buttons
        with TestClient(app) as audit_client:
            assert (
                audit_client.post(
                    "/rpc/v1/workbench/session",
                    json={"username": "bob_audit", "password": "BobAuditPassword!2026"},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 200
            )
            r_ssr_aud = audit_client.get(f"/workbench/tenants/{tid}/brain")
            assert r_ssr_aud.status_code == 200
            assert r_ssr_aud.headers["content-security-policy"] == WORKBENCH_HTML_CSP
            _assert_workbench_ssr_csp_clean(r_ssr_aud.text)
            assert "POLICY_DRIFT_DETECTED" in r_ssr_aud.text
            assert 'data-action="brain-skill-decision-btn"' not in r_ssr_aud.text
            assert 'data-action="brain-skill-upsert-form"' not in r_ssr_aud.text
            assert 'data-action="brain-correction-form"' not in r_ssr_aud.text
    finally:
        _deprovision_env(db_endpoints, db_pool, runtime_dir, tid)


def test_screen_d_skill_approval_updates_skill_md_and_diagnostic_reports(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove approved skills export to skill.md & diagnostic reports while DRAFT stays excluded."""
    tid, app, _internal_tok, sidecar_tok, runtime_dir, db_pool = _setup_workbench_test_env(
        db_endpoints, tmp_path, monkeypatch
    )
    try:
        with TestClient(app) as admin_client:
            assert (
                admin_client.post(
                    "/rpc/v1/brain/ingest",
                    json=_seed_manufacturing_brain_bundle(tid),
                    headers={"X-Graphlode-Ingest-Token": sidecar_tok},
                ).status_code
                == 200
            )
            assert (
                admin_client.post(
                    "/rpc/v1/workbench/session",
                    json={"username": "alice_sdm", "password": "AliceStrongPassword!2026"},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 200
            )

            approved_candidate = DomainSkillIn(
                skill_id="skill_capa_release_gate",
                skill_title="CAPA Lot Release Playbook",
                domain_summary="Govern ISO-13485 CAPA containment and QA lot release.",
                is_external_safe=False,
                autonomy_tier="ASSISTED_APPROVAL",
                operating_sop="CAPA_SOP_SECTION_1: Verify root-cause containment sign-off.",
                context_tool_playbook="CAPA_PLAYBOOK_SECTION_2: Query QualityCapa & BatchRecord.",
                common_pitfalls="CAPA_PITFALLS_SECTION_3: Never release quarantined batch lots.",
                validator_checklist="CAPA_CHECKLIST_SECTION_4: Require QA director approval.",
                source_kind="OPERATOR_AUTHORED",
            ).model_dump(mode="json")

            draft_only_candidate = DomainSkillIn(
                skill_id="skill_unapproved_draft_only",
                skill_title="Unapproved Draft Skill",
                is_external_safe=True,
                operating_sop="SECRET_DRAFT_SOP_MUST_NOT_EXPORT_LIVE",
                context_tool_playbook="SECRET_DRAFT_PLAYBOOK_MUST_NOT_EXPORT_LIVE",
                common_pitfalls="SECRET_DRAFT_PITFALL_MUST_NOT_EXPORT_LIVE",
                validator_checklist="SECRET_DRAFT_CHECKLIST_MUST_NOT_EXPORT_LIVE",
                source_kind="AUTO_SEEDED",
            ).model_dump(mode="json")

            for sk_payload in (approved_candidate, draft_only_candidate):
                r_up = admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/upsert",
                    json={"skill": sk_payload},
                    headers={"X-Graphlode-Request": "1"},
                )
                assert r_up.status_code == 200

            # Before approval, skill.md must exclude BOTH DRAFT skills
            r_md_before = admin_client.get(f"/workbench/tenants/{tid}/brain/skill.md")
            assert r_md_before.status_code == 200
            assert "skill_capa_release_gate" not in r_md_before.text
            assert "skill_unapproved_draft_only" not in r_md_before.text
            assert "SECRET_DRAFT_SOP_MUST_NOT_EXPORT_LIVE" not in r_md_before.text

            # Approve skill_capa_release_gate with BOUNDED_AUTO_EXECUTE + LoRA adapter
            r_dec = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_capa_release_gate/decision",
                json={
                    "decision": "CUSTOMER_APPROVED",
                    "autonomy_tier": "BOUNDED_AUTO_EXECUTE",
                    "lora_adapter_id": "lora_qa_capa_opd:v1",
                    "note": "Certified 0 escapes on CAPA holdout",
                },
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_dec.status_code == 200, r_dec.text
            approved_sk = r_dec.json()["skill"]
            assert approved_sk["status"] == "CUSTOMER_APPROVED"
            assert approved_sk["autonomy_tier"] == "BOUNDED_AUTO_EXECUTE"
            assert approved_sk["lora_adapter_id"] == "lora_qa_capa_opd:v1"
            approved_sha = approved_sk["content_sha256"]

            # Verify SHA-256 audit chain integrity
            chain_res = verify_audit_chain(db_pool, tid, tail_only=False)
            assert chain_res.valid is True

            # 1. Verify GET .../brain/skill.md has approved metadata + 4 sections, excludes DRAFT
            r_md_after = admin_client.get(f"/workbench/tenants/{tid}/brain/skill.md")
            assert r_md_after.status_code == 200
            md_text = r_md_after.text
            for expected_token in (
                "skill_capa_release_gate",
                "v1",
                "CUSTOMER_APPROVED",
                "BOUNDED_AUTO_EXECUTE",
                "lora_qa_capa_opd:v1",
                "false",
                approved_sha,
                "CAPA_SOP_SECTION_1: Verify root-cause containment sign-off.",
                "CAPA_PLAYBOOK_SECTION_2: Query QualityCapa & BatchRecord.",
                "CAPA_PITFALLS_SECTION_3: Never release quarantined batch lots.",
                "CAPA_CHECKLIST_SECTION_4: Require QA director approval.",
            ):
                assert expected_token in md_text, f"Missing {expected_token!r} in skill.md"
            assert "skill_unapproved_draft_only" not in md_text
            assert "SECRET_DRAFT_SOP_MUST_NOT_EXPORT_LIVE" not in md_text

            # Projected file on disk matches
            projected_path = (
                runtime_dir / ".graphlode" / "skills" / tid / "brain" / "company_brain_skill.md"
            )
            assert projected_path.is_file()
            assert "lora_qa_capa_opd:v1" in projected_path.read_text(encoding="utf-8")

            # 2. Verify GET .../brain/diagnostic_report.html (strict sha256 QBR_EXPORT_HTML_CSP)
            r_diag_html = admin_client.get(f"/workbench/tenants/{tid}/brain/diagnostic_report.html")
            assert r_diag_html.status_code == 200
            _assert_diagnostic_export_csp_clean(
                r_diag_html.text,
                r_diag_html.headers["content-security-policy"],
            )
            for expected_html_token in (
                "Domain Skills",
                "skill_capa_release_gate",
                "v1",
                "CUSTOMER_APPROVED",
                "BOUNDED_AUTO_EXECUTE",
                "lora_qa_capa_opd:v1",
                approved_sha,
                "CAPA_SOP_SECTION_1: Verify root-cause containment sign-off.",
                "CAPA_PLAYBOOK_SECTION_2: Query QualityCapa &amp; BatchRecord.",
                "CAPA_PITFALLS_SECTION_3: Never release quarantined batch lots.",
                "CAPA_CHECKLIST_SECTION_4: Require QA director approval.",
            ):
                assert expected_html_token in r_diag_html.text
            assert "SECRET_DRAFT_SOP_MUST_NOT_EXPORT_LIVE" not in r_diag_html.text

            # 3. Verify GET .../brain/diagnostic_report.md
            r_diag_md = admin_client.get(f"/workbench/tenants/{tid}/brain/diagnostic_report.md")
            assert r_diag_md.status_code == 200
            for expected_diag_md_token in (
                "Domain Skills",
                "skill_capa_release_gate",
                "v1",
                "CUSTOMER_APPROVED",
                "BOUNDED_AUTO_EXECUTE",
                "lora_qa_capa_opd:v1",
                approved_sha,
                "CAPA_SOP_SECTION_1: Verify root-cause containment sign-off.",
                "CAPA_PLAYBOOK_SECTION_2: Query QualityCapa & BatchRecord.",
                "CAPA_PITFALLS_SECTION_3: Never release quarantined batch lots.",
                "CAPA_CHECKLIST_SECTION_4: Require QA director approval.",
            ):
                assert expected_diag_md_token in r_diag_md.text
            assert "SECRET_DRAFT_SOP_MUST_NOT_EXPORT_LIVE" not in r_diag_md.text
    finally:
        _deprovision_env(db_endpoints, db_pool, runtime_dir, tid)


def test_workbench_human_correction_endpoint_appends_trajectory_and_audit(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove human correction seals audit_trail, writes TrajectorySink & rejects bad writes."""
    tid, app, _internal_tok, sidecar_tok, runtime_dir, db_pool = _setup_workbench_test_env(
        db_endpoints, tmp_path, monkeypatch
    )
    try:
        with TestClient(app) as admin_client:
            assert (
                admin_client.post(
                    "/rpc/v1/brain/ingest",
                    json=_seed_manufacturing_brain_bundle(tid),
                    headers={"X-Graphlode-Ingest-Token": sidecar_tok},
                ).status_code
                == 200
            )
            assert (
                admin_client.post(
                    "/rpc/v1/workbench/session",
                    json={"username": "alice_sdm", "password": "AliceStrongPassword!2026"},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 200
            )

            # Arm a SAVEPOINT quantity-cap rule so we can also test fail-closed rejection
            with tenant_transaction(db_pool, tid, commit=True) as (_, cur):
                cur.execute(
                    """
                    INSERT INTO graphlode_brain.mined_rules (
                        tenant_id, rule_id, rule_kind, rule_tag, rule_title, plain_english,
                        severity, ast_predicate, source_kind, status
                    )
                    VALUES (
                        %s, 'rule_po_qty_cap_100', 'MUTATION_GUARD', 'product_quantity_cap',
                        'Valve Max Qty 100', 'Cap SKU-VALVE-01 orders at 100 units.',
                        'BLOCK', %s::jsonb, 'DOCUMENT_MINED', 'DRAFT'
                    );
                    """,
                    (
                        tid,
                        json.dumps(
                            {
                                "op": "collection_qty_cap",
                                "collection_path": "line_items",
                                "id_field": "product_id",
                                "target_id": "SKU-VALVE-01",
                                "qty_field": "quantity",
                                "max_qty": 100,
                            }
                        ),
                    ),
                )
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/rules/rule_po_qty_cap_100/decision",
                    json={"decision": "CUSTOMER_APPROVED"},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 200
            )

            # 1. Valid human correction (omitting body tenant_id -> bound to path {tenant_id})
            r_corr = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/corrections",
                json={
                    "query": "Approve PO-002 for 40 units of Sterile Titanium Valve",
                    "corrected_response": (
                        "Verified PO-002 for 40 units of Sterile Titanium Valve under 3-way match."
                    ),
                    "corrected_payload": {
                        "line_items": [{"product_id": "SKU-VALVE-01", "quantity": 40}]
                    },
                    "episode_id": "corr_ep_po_002",
                    "source_episode_id": "ep_false_hold_002",
                    "skill_id": "skill_p2p_three_way_match",
                    "was_false_hold": True,
                    "evidence_refs": [{"evidence_id": "ev:sop:p2p_01", "quote": "Max 100 units"}],
                    "rationale": "40 units is within the 100-unit policy cap.",
                    "note": "Resolved false hold in Screen D",
                },
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_corr.status_code == 200, r_corr.text
            corr_body = r_corr.json()
            assert corr_body["tenant_id"] == tid
            assert corr_body["episode_id"] == "corr_ep_po_002"
            assert corr_body["origin"] == "HUMAN_CORRECTION"
            assert corr_body["was_false_hold"] is True
            assert corr_body["passed"] is True
            assert corr_body["committed"] is True
            assert corr_body["audit_seq"] >= 1
            assert len(corr_body["entry_hash"]) == 64

            # Verify TrajectorySink JSONL record persisted with server-derived actor 'alice_sdm'
            sink = TrajectorySink(runtime_dir=runtime_dir)
            records = sink.read_episode(tid, "corr_ep_po_002")
            assert len(records) == 1
            rec = records[0]
            assert rec.passed is True
            assert rec.committed is True
            assert rec.constraint_detail["origin"] == "HUMAN_CORRECTION"
            assert rec.constraint_detail["actor"] == "alice_sdm"
            assert rec.constraint_detail["was_false_hold"] is True
            assert rec.constraint_detail["source_episode_id"] == "ep_false_hold_002"
            assert rec.constraint_detail["skill_id"] == "skill_p2p_three_way_match"

            # Verify sealed HUMAN_CORRECTION_RECORDED row in graphlode_brain.audit_trail
            with tenant_transaction(db_pool, tid, read_only=True) as (_, cur):
                cur.execute(
                    """
                    SELECT actor, verdict, payload
                      FROM graphlode_brain.audit_trail
                     WHERE tenant_id = %s
                       AND event_type = 'HUMAN_CORRECTION_RECORDED'
                       AND subject_id = 'corr_ep_po_002';
                    """,
                    (tid,),
                )
                a_row = cur.fetchone()
                assert a_row is not None
                assert a_row[0] == "alice_sdm"
                assert a_row[1] == "FALSE_HOLD_RESOLVED"
                assert a_row[2]["origin"] == "HUMAN_CORRECTION"

            assert verify_audit_chain(db_pool, tid, tail_only=False).valid is True

            # 2. Correction violating active SAVEPOINT rule MUST fail closed (400) & write 0 traces
            r_bad_sp = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/corrections",
                json={
                    "query": "Override PO for 250 units",
                    "corrected_response": "Approved 250 units of Sterile Titanium Valve.",
                    "corrected_payload": {
                        "line_items": [{"product_id": "SKU-VALVE-01", "quantity": 250}]
                    },
                    "episode_id": "corr_ep_illegal_250",
                },
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_bad_sp.status_code == 400
            assert sink.read_episode(tid, "corr_ep_illegal_250") == []

            # 3. Cross-party account leak to external caller MUST fail HardGateway (400)
            r_bad_gw = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/corrections",
                json={
                    "query": "Check my order",
                    "corrected_response": "Zenith Biologics AG also ordered SKU-VALVE-01.",
                    "requester_role": "EXTERNAL_CUSTOMER",
                    "caller_context": {
                        "caller_is_external": True,
                        "caller_account_id": "CUST-ACME",
                    },
                    "episode_id": "corr_ep_leak_ext",
                },
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_bad_gw.status_code == 400
            assert sink.read_episode(tid, "corr_ep_leak_ext") == []

            # 4. Edge error mappings: non-dict JSON (400), unknown tenant/skill (404), GL010 & 409
            for ep in (
                f"/rpc/v1/workbench/tenants/{tid}/brain/skills/upsert",
                f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_x/decision",
                f"/rpc/v1/workbench/tenants/{tid}/brain/corrections",
            ):
                assert (
                    admin_client.post(
                        ep,
                        content=b"[1, 2]",
                        headers={
                            "X-Graphlode-Request": "1",
                            "Content-Type": "application/json",
                        },
                    ).status_code
                    == 400
                )

            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_missing_xyz/decision",
                    json={"decision": "DRAFT"},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 404
            )
            assert (
                admin_client.post(
                    "/rpc/v1/workbench/tenants/unknown_tenant_zzz/brain/corrections",
                    json={"query": "q", "corrected_response": "r"},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 404
            )

            # Reject -> direct approve triggers GL010 (400); conflicting DRAFT demotion triggers 409
            sk_edge = DomainSkillIn(
                skill_id="skill_edge_lifecycle",
                skill_title="Edge Lifecycle Skill",
                is_external_safe=False,
                operating_sop="v1 sop",
                context_tool_playbook="v1 play",
                common_pitfalls="v1 pit",
                validator_checklist="v1 val",
            ).model_dump(mode="json")
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/upsert",
                    json={"skill": sk_edge},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 200
            )
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_edge_lifecycle/decision",
                    json={"decision": "CUSTOMER_REJECTED"},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 200
            )
            r_gl010 = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_edge_lifecycle/decision",
                json={"decision": "CUSTOMER_APPROVED"},
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_gl010.status_code == 400
            assert r_gl010.json()["sqlstate"] == "GL010"

            # Reset never-approved v1 to DRAFT -> Approve v1 -> Stage v2 DRAFT
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_edge_lifecycle/decision",
                    json={"decision": "DRAFT"},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 200
            )
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_edge_lifecycle/decision",
                    json={"decision": "CUSTOMER_APPROVED", "version": 1},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 200
            )
            # CUSTOMER_APPROVED -> DRAFT is strictly forbidden (GL010 -> 400)!
            r_app_to_draft = admin_client.post(
                f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_edge_lifecycle/decision",
                json={"decision": "DRAFT", "version": 1},
                headers={"X-Graphlode-Request": "1"},
            )
            assert r_app_to_draft.status_code == 400
            assert r_app_to_draft.json()["sqlstate"] == "GL010"

            # CUSTOMER_APPROVED -> CUSTOMER_REJECTED deactivation succeeds; staging v2 + rejecting
            # v2 + staging v3 DRAFT + attempting DRAFT reset on never-approved v2 triggers 409!
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_edge_lifecycle/decision",
                    json={"decision": "CUSTOMER_REJECTED", "version": 1},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 200
            )
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/upsert",
                    json={
                        "skill": {
                            **sk_edge,
                            "is_external_safe": True,
                            "operating_sop": "v2 sop",
                        }
                    },
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 200
            )
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_edge_lifecycle/decision",
                    json={"decision": "CUSTOMER_REJECTED", "version": 2},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 200
            )
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/upsert",
                    json={
                        "skill": {
                            **sk_edge,
                            "is_external_safe": True,
                            "operating_sop": "v3 sop",
                        }
                    },
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 200
            )
            assert (
                admin_client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/brain/skills/skill_edge_lifecycle/decision",
                    json={"decision": "DRAFT", "version": 2},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 409
            )
    finally:
        _deprovision_env(db_endpoints, db_pool, runtime_dir, tid)


def test_screen_d_template_lineage_fallbacks_and_empty_skills_rendering() -> None:
    """Cover empty domain_skills and orphan/version-fallback parent lineage diff branches."""
    kpis = BrainKpiSnapshot(
        tenant_id="tenant_tpl",
        nodes_count=5,
        edges_count=4,
        evidence_docs_count=1,
        public_confirmed_docs_count=0,
        draft_rules_count=0,
        approved_rules_count=0,
        rejected_rules_count=0,
        unresolved_conflicts_count=0,
        draft_processes_count=0,
        approved_processes_count=0,
        draft_skills_count=0,
        approved_skills_count=0,
        audit_chain_valid=True,
        audit_tail_checked_rows=1,
    )
    empty_state = BrainWorkbenchStateResponse(
        tenant_id="tenant_tpl",
        kpis=kpis,
        policy_fingerprint_sha256="1" * 64,
    )
    empty_ssr = render_brain_page(empty_state)
    _assert_workbench_ssr_csp_clean(empty_ssr)
    assert "No whole-company domain skills staged yet" in empty_ssr
    empty_diag_html = render_brain_diagnostic_html(empty_state)
    _assert_diagnostic_export_csp_clean(empty_diag_html, QBR_EXPORT_HTML_CSP)
    assert "No domain skills staged yet" in empty_diag_html
    assert "_No domain skills staged yet._" in render_brain_diagnostic_markdown(empty_state)

    # Orphan parent_sha256 + version-fallback parent + is_external_safe meta diff
    v1_rec = DomainSkillRecord(
        tenant_id="tenant_tpl",
        skill_id="skill_ver_fb",
        version=1,
        skill_title="Fallback v1",
        parent_sha256="0" * 64,
        content_sha256="2" * 64,
        policy_fingerprint_sha256="1" * 64,
        is_external_safe=False,
        operating_sop="sop 1",
        context_tool_playbook="play 1",
        common_pitfalls="pit 1",
        validator_checklist="val 1",
        status="SUPERSEDED",
    )
    v2_ver_fb = DomainSkillRecord(
        tenant_id="tenant_tpl",
        skill_id="skill_ver_fb",
        version=2,
        skill_title="Fallback v2",
        parent_sha256="0" * 64,
        content_sha256="3" * 64,
        policy_fingerprint_sha256="1" * 64,
        is_external_safe=True,
        operating_sop="sop 2",
        context_tool_playbook="play 1",
        common_pitfalls="pit 1",
        validator_checklist="val 1",
        status="DRAFT",
    )
    orphan_v2 = DomainSkillRecord(
        tenant_id="tenant_tpl",
        skill_id="skill_orphan_parent",
        version=2,
        skill_title="Orphan Parent v2",
        parent_sha256="f" * 64,
        content_sha256="e" * 64,
        policy_fingerprint_sha256="9" * 64,
        is_external_safe=False,
        operating_sop="sop orphan",
        context_tool_playbook="play orphan",
        common_pitfalls="pit orphan",
        validator_checklist="val orphan",
        status="CUSTOMER_APPROVED",
    )
    lineage_state = BrainWorkbenchStateResponse(
        tenant_id="tenant_tpl",
        kpis=kpis.model_copy(update={"draft_skills_count": 1, "approved_skills_count": 1}),
        policy_fingerprint_sha256="1" * 64,
        domain_skills=[v2_ver_fb, orphan_v2],
        superseded_domain_skills=[v1_rec],
    )
    lineage_ssr = render_brain_page(lineage_state)
    _assert_workbench_ssr_csp_clean(lineage_ssr)
    assert "is_external_safe: False -&gt; True" in lineage_ssr
    assert "parent ffffffffffff -&gt; v2 Diff" in lineage_ssr
    assert "POLICY_DRIFT_DETECTED" in lineage_ssr

    draft_only_state = BrainWorkbenchStateResponse(
        tenant_id="tenant_tpl",
        kpis=kpis.model_copy(update={"draft_skills_count": 1, "approved_skills_count": 0}),
        policy_fingerprint_sha256="1" * 64,
        domain_skills=[v2_ver_fb],
        superseded_domain_skills=[v1_rec],
    )
    draft_diag_md = render_brain_diagnostic_markdown(draft_only_state)
    assert "`skill_ver_fb`" in draft_diag_md
    assert "Approved Domain Skill Playbook Sections" not in draft_diag_md

    # Approved skill card omits "Return to Draft" button and disables "Approve Skill";
    # CheckViolation in workbench API _map_service_exception returns static sanitized detail!
    approved_only_state = BrainWorkbenchStateResponse(
        tenant_id="tenant_tpl",
        kpis=kpis.model_copy(update={"draft_skills_count": 0, "approved_skills_count": 1}),
        policy_fingerprint_sha256="9" * 64,
        domain_skills=[orphan_v2],
    )
    approved_ssr = render_brain_page(approved_only_state)
    _assert_workbench_ssr_csp_clean(approved_ssr)
    skill_sec = approved_ssr.split("Whole-Company Domain Skills", 1)[1]
    assert 'data-action="brain-skill-decision-btn" data-decision="DRAFT"' not in skill_sec
    assert (
        'data-action="brain-skill-decision-btn" data-decision="CUSTOMER_APPROVED" disabled'
        in skill_sec
    )

    from graphlode.workbench.api import _map_service_exception

    sanitized_chk = _map_service_exception(
        psycopg.errors.CheckViolation("RAW_PG_CHECK_SECRET_CONSTRAINT_DETAIL")
    )
    assert sanitized_chk.status_code == 400
    assert b"RAW_PG_CHECK_SECRET_CONSTRAINT_DETAIL" not in sanitized_chk.body
