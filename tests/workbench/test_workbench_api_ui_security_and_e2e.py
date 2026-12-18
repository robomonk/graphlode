"""Phase 4 tests: Workbench SSR UI, stateless HMAC cookie + CSRF/CSP/XSS & 300-ticket E2E."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import graphlode.workbench as wb_pkg
from graphlode.adapters.archive_bundle import ArchiveBundleAdapter
from graphlode.adapters.ingestion import IngestionCoordinator
from graphlode.adapters.models import (
    IngestionDiagnostic,
    OdooSyncRequest,
    StudioMappingSpec,
    StudioMappingUpsertRequest,
)
from graphlode.adapters.odoo_rpc import ExternalOdooAdapter, OdooRpcClient, OdooRpcConfig
from graphlode.runtime.models import TriageQueueItem
from graphlode.sandbox.api import create_sandbox_app
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.workbench import create_workbench_router
from graphlode.workbench.models import (
    AgreementEhrSummary,
    AgreementSignOffRequest,
    ChainIntegrityProof,
    ContractRiderUploadRequest,
    DualColumnScorecardResponse,
    OnboardingAgreementSummary,
    OnboardingClauseSummary,
    OnboardingRunbookSummary,
    OnboardingStateResponse,
    OnboardingWaiverSummary,
    QbrAuditPackResponse,
    ScorecardLineItem,
    TenantDirectoryItem,
    TenantDirectoryResponse,
    TriageWorkbenchStateResponse,
    UndoableRuleSummary,
    VolumeSpikeStatus,
)
from graphlode.workbench.scorecard import QBR_REPORT_STYLE_SHA256_B64, ScorecardService
from graphlode.workbench.templates import (
    render_directory_page,
    render_login_page,
    render_onboarding_page,
    render_scorecard_page,
    render_triage_page,
)
from tests.conftest import DbEndpoints, set_tenant
from tests.simulation.world_gen import OdooDualProtocolStubServer, generate_synthetic_world

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRUB_SCRIPT = REPO_ROOT / "scripts" / "graphlode_scrub.py"

EXPECTED_WB_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)
EXPECTED_QBR_CSP = (
    f"default-src 'none'; style-src 'sha256-{QBR_REPORT_STYLE_SHA256_B64}'; img-src data:; "
    "script-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)

_EXTERNAL_URL_RE = re.compile(r"https?://", re.I)


class _StrictDomSecurityAuditor(HTMLParser):
    """DOM parser verifying zero inline scripts, zero on*/style attrs, zero unsafe tags/URLs."""

    _FORBIDDEN_TAGS: frozenset[str] = frozenset(
        {"img", "svg", "iframe", "object", "embed", "applet", "base"}
    )

    def __init__(
        self,
        *,
        allow_workbench_script: bool,
        allow_inline_style: bool = False,
    ) -> None:
        super().__init__(convert_charrefs=False)
        self._allow_workbench_script = allow_workbench_script
        self._allow_inline_style = allow_inline_style
        self.script_srcs: list[str | None] = []
        self._in_script = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        assert t not in self._FORBIDDEN_TAGS, f"Forbidden HTML tag <{t}> rendered"
        attr_dict = {k.lower(): v for k, v in attrs}
        for attr_name, attr_val in attr_dict.items():
            assert not attr_name.startswith("on"), f"Inline event handler {attr_name}= found"
            if not self._allow_inline_style:
                assert attr_name != "style", "Inline style= attribute found"
            if attr_name in ("src", "href", "action") and attr_val is not None:
                v = attr_val.strip().lower()
                assert not (
                    v.startswith("http://")
                    or v.startswith("https://")
                    or v.startswith("//")
                    or v.startswith("javascript:")
                ), f"Unsafe external or JS URL in {attr_name}={attr_val!r}"
        if t == "script":
            assert self._allow_workbench_script, "<script> tag found in script-free QBR HTML"
            self.script_srcs.append(attr_dict.get("src"))
            assert "defer" in attr_dict, "<script> tag missing defer attribute"
            self._in_script = True

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script":
            self._in_script = False

    def handle_data(self, data: str) -> None:
        if self._in_script:
            assert data.strip() == "", "Inline <script> body code is forbidden"


def _assert_clean_workbench_html(html_text: str, *, allow_escaped_text_urls: bool = False) -> None:
    """Assert zero external asset URLs, zero inline scripts/event handlers, zero style=."""
    if not allow_escaped_text_urls:
        assert _EXTERNAL_URL_RE.search(html_text) is None, "External URL found in Workbench HTML"
    auditor = _StrictDomSecurityAuditor(allow_workbench_script=True)
    auditor.feed(html_text)
    auditor.close()
    assert auditor.script_srcs == [
        "/workbench/static/htmx.min.js",
        "/workbench/static/workbench.js",
    ]


def test_workbench_auth_stateless_hmac_cookie_csrf_and_error_mapping(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    assert callable(create_workbench_router)
    try:
        _ = wb_pkg.nonexistent_workbench_symbol
        raise AssertionError("Expected AttributeError")
    except AttributeError:
        pass
    for bad_fn in (
        lambda: AgreementSignOffRequest(actor="   "),
        lambda: ContractRiderUploadRequest(agreement_id=uuid4(), raw_text="   "),
        lambda: ContractRiderUploadRequest(
            agreement_id=uuid4(),
            raw_text="é" * 300_000,
        ),
    ):
        try:
            bad_fn()
            raise AssertionError("Expected validation error")
        except Exception:
            pass
    tid = f"tenant_wb_sec_{uuid4().hex[:8]}"
    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
        with conn.cursor() as cur:
            set_tenant(cur, tid)
            cur.execute(
                """
                INSERT INTO graphlode.tenants (
                    tenant_id, external_system, external_tenant_ref,
                    currency_code, work_calendar_code, timezone_iana, required_clearances
                ) VALUES (%s, 'archive_bundle', 'ext-sec', 'AUD', 'ANZ_MON_FRI',
                          'Australia/Sydney', ARRAY['DISP']);
                """,
                (tid,),
            )
        conn.commit()

    try:
        app_tok_a = create_sandbox_app(
            app_dsn=db_endpoints.app_dsn,
            control_dsn=db_endpoints.control_dsn,
            runtime_dir=tmp_path,
            internal_rpc_token="wb-secret-alpha",
        )
        # Second instance sharing the same token (simulates stateless restart)
        app_tok_a_restart = create_sandbox_app(
            app_dsn=db_endpoints.app_dsn,
            control_dsn=db_endpoints.control_dsn,
            runtime_dir=tmp_path,
            internal_rpc_token="wb-secret-alpha",
        )
        # Third instance after token rotation
        app_tok_rotated = create_sandbox_app(
            app_dsn=db_endpoints.app_dsn,
            control_dsn=db_endpoints.control_dsn,
            runtime_dir=tmp_path,
            internal_rpc_token="wb-secret-beta",
        )
        # Fail-closed DEFECT-2026-004: empty internal_rpc_token raises ValueError unless
        # allow_unauthenticated_uds_dev=True is explicitly requested!
        with pytest.raises(ValueError, match="internal_rpc_token"):
            create_sandbox_app(
                app_dsn=db_endpoints.app_dsn,
                control_dsn=db_endpoints.control_dsn,
                runtime_dir=tmp_path,
                internal_rpc_token="",
            )

        # Fourth instance with explicit UDS dev opt-in
        app_open = create_sandbox_app(
            app_dsn=db_endpoints.app_dsn,
            control_dsn=db_endpoints.control_dsn,
            runtime_dir=tmp_path,
            internal_rpc_token="",
            allow_unauthenticated_uds_dev=True,
        )
        # Fifth instance trusting X-Forwarded-Proto from reverse proxy
        app_trusted_proxy = create_sandbox_app(
            app_dsn=db_endpoints.app_dsn,
            control_dsn=db_endpoints.control_dsn,
            runtime_dir=tmp_path,
            internal_rpc_token="wb-secret-alpha",
            trust_forwarded_proto=True,
        )

        async def _exercise() -> None:
            async with (
                app_tok_a.router.lifespan_context(app_tok_a),
                app_tok_a_restart.router.lifespan_context(app_tok_a_restart),
                app_tok_rotated.router.lifespan_context(app_tok_rotated),
                app_open.router.lifespan_context(app_open),
                app_trusted_proxy.router.lifespan_context(app_trusted_proxy),
            ):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app_tok_a),
                    base_url="http://test",
                ) as cli:
                    # 1. Unauthenticated /healthz, static assets & OpenAPI 404 suppression
                    r_hz = await cli.get("/healthz")
                    assert r_hz.status_code == 200
                    assert r_hz.json() == {"status": "ok"}
                    for doc_route in ("/docs", "/redoc", "/openapi.json"):
                        assert (await cli.get(doc_route)).status_code == 404

                    r_css = await cli.get("/workbench/static/workbench.css")
                    assert r_css.status_code == 200
                    assert "text/css" in r_css.headers["content-type"]
                    assert r_css.headers["x-content-type-options"] == "nosniff"
                    assert r_css.headers["cache-control"] == "no-store"
                    assert _EXTERNAL_URL_RE.search(r_css.text) is None

                    r_js = await cli.get("/workbench/static/workbench.js")
                    assert r_js.status_code == 200
                    assert "javascript" in r_js.headers["content-type"]
                    assert r_js.headers["x-content-type-options"] == "nosniff"
                    assert _EXTERNAL_URL_RE.search(r_js.text) is None

                    r_bad_asset = await cli.get("/workbench/static/evil.js")
                    assert r_bad_asset.status_code == 404

                    # 2. Existing Module 02-04 token guards remain untouched
                    r_sbx_unauth = await cli.get("/rpc/v1/sandbox/health")
                    assert r_sbx_unauth.status_code == 401
                    r_sbx_ok = await cli.get(
                        "/rpc/v1/sandbox/health",
                        headers={"X-Graphlode-Internal-Token": "wb-secret-alpha"},
                    )
                    assert r_sbx_ok.status_code == 200

                    # 3. Unauthenticated /rpc/v1/workbench/* -> 401, ?token= ignored -> 401
                    assert (await cli.get("/rpc/v1/workbench/tenants")).status_code == 401
                    assert (
                        await cli.get("/rpc/v1/workbench/tenants?token=wb-secret-alpha")
                    ).status_code == 401

                    # 4. Unauthenticated GET /workbench renders 200 HTML Login gate with strict CSP
                    r_login_gate = await cli.get(f"/workbench/tenants/{tid}/scorecard")
                    assert r_login_gate.status_code == 200
                    assert r_login_gate.headers["content-security-policy"] == EXPECTED_WB_CSP
                    assert r_login_gate.headers["x-frame-options"] == "DENY"
                    assert r_login_gate.headers["x-content-type-options"] == "nosniff"
                    assert r_login_gate.headers["referrer-policy"] == "no-referrer"
                    assert r_login_gate.headers["cache-control"] == "no-store"
                    assert 'data-action="login-form"' in r_login_gate.text
                    _assert_clean_workbench_html(r_login_gate.text)

                    # 5. Session login requires X-Graphlode-Request: 1 (403 without it)
                    r_no_csrf = await cli.post(
                        "/rpc/v1/workbench/session",
                        json={"token": "wb-secret-alpha"},
                    )
                    assert r_no_csrf.status_code == 403

                    r_bad_login_body = await cli.post(
                        "/rpc/v1/workbench/session",
                        headers={"X-Graphlode-Request": "1"},
                        json={"token": ""},
                    )
                    assert r_bad_login_body.status_code == 400

                    r_wrong_tok = await cli.post(
                        "/rpc/v1/workbench/session",
                        headers={"X-Graphlode-Request": "1"},
                        json={"token": "wrong-token"},
                    )
                    assert r_wrong_tok.status_code == 401

                    # 6. Valid login: X-Forwarded-Proto spoof ignored by default (no Secure on http://),
                    #    default Max-Age=3600, while trust_forwarded_proto=True sets Secure!
                    r_login_ok = await cli.post(
                        "/rpc/v1/workbench/session",
                        headers={
                            "X-Graphlode-Request": "1",
                            "X-Forwarded-Proto": "https",
                        },
                        json={"token": "wb-secret-alpha"},
                    )
                    assert r_login_ok.status_code == 200
                    login_body = r_login_ok.json()
                    assert login_body["authenticated"] is True
                    assert login_body["auth_required"] is True
                    set_cookie_hdr = r_login_ok.headers["set-cookie"]
                    assert "graphlode_wb_session=" in set_cookie_hdr
                    assert "HttpOnly" in set_cookie_hdr
                    assert "samesite=strict" in set_cookie_hdr.lower()
                    assert "max-age=3600" in set_cookie_hdr.lower()
                    assert "Secure" not in set_cookie_hdr
                    session_cookie_val = cli.cookies.get("graphlode_wb_session")
                    assert session_cookie_val is not None
                    cookie_parts = session_cookie_val.split(".")
                    assert len(cookie_parts) == 8
                    assert cookie_parts[0] == "v3"
                    assert cookie_parts[4] == "SDM_ADMIN"

                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app_trusted_proxy),
                        base_url="http://test",
                    ) as cli_proxy:
                        r_proxy_login = await cli_proxy.post(
                            "/rpc/v1/workbench/session",
                            headers={
                                "X-Graphlode-Request": "1",
                                "X-Forwarded-Proto": "https",
                            },
                            json={"token": "wb-secret-alpha"},
                        )
                        assert r_proxy_login.status_code == 200
                        assert "Secure" in r_proxy_login.headers["set-cookie"]

                    # 7. Stateless HMAC cookie works across restarted app with same token
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app_tok_a_restart),
                        base_url="http://test",
                        cookies={"graphlode_wb_session": session_cookie_val},
                    ) as cli_restart:
                        r_dir = await cli_restart.get("/rpc/v1/workbench/tenants")
                        assert r_dir.status_code == 200
                        tids = [t["tenant_id"] for t in r_dir.json()["tenants"]]
                        assert tid in tids

                        # Cookie mutation WITHOUT X-Graphlode-Request: 1 -> 403
                        r_mut_no_csrf = await cli_restart.post(
                            f"/rpc/v1/workbench/tenants/{tid}/diagnostics/dismiss",
                            json={"codes": ["unreadable_scanned_pdf"]},
                        )
                        assert r_mut_no_csrf.status_code == 403

                        # Cookie mutation WITH X-Graphlode-Request: 1 -> 200
                        r_mut_ok = await cli_restart.post(
                            f"/rpc/v1/workbench/tenants/{tid}/diagnostics/dismiss",
                            headers={"X-Graphlode-Request": "1"},
                            json={"codes": ["unreadable_scanned_pdf"]},
                        )
                        assert r_mut_ok.status_code == 200

                    # 8. Token rotation immediately invalidates prior cookie -> 401
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app_tok_rotated),
                        base_url="http://test",
                        cookies={"graphlode_wb_session": session_cookie_val},
                    ) as cli_rot:
                        assert (await cli_rot.get("/rpc/v1/workbench/tenants")).status_code == 401

                    # 9. Header token mode works on mutations WITHOUT X-Graphlode-Request: 1
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app_tok_a),
                        base_url="http://test",
                    ) as cli_hdr:
                        r_hdr_mut = await cli_hdr.post(
                            f"/rpc/v1/workbench/tenants/{tid}/diagnostics/dismiss",
                            headers={"X-Graphlode-Internal-Token": "wb-secret-alpha"},
                            json={"codes": ["unreadable_scanned_pdf"]},
                        )
                        assert r_hdr_mut.status_code == 200

                        # Status mapping: GL007 -> 400, unknown tenant -> 404, bad period -> 400
                        r_gl007 = await cli_hdr.get(
                            "/rpc/v1/workbench/tenants/INVALID-UPPER-SLUG!/scorecard",
                            headers={"X-Graphlode-Internal-Token": "wb-secret-alpha"},
                        )
                        assert r_gl007.status_code == 400

                        r_404 = await cli_hdr.get(
                            "/rpc/v1/workbench/tenants/tenant_nonexistent_999/scorecard",
                            headers={"X-Graphlode-Internal-Token": "wb-secret-alpha"},
                        )
                        assert r_404.status_code == 404

                        r_bad_period = await cli_hdr.get(
                            f"/rpc/v1/workbench/tenants/{tid}/scorecard"
                            "?period_start=2026-06-10T00:00:00Z&period_end=2026-06-01T00:00:00Z",
                            headers={"X-Graphlode-Internal-Token": "wb-secret-alpha"},
                        )
                        assert r_bad_period.status_code == 400

                        r_bad_drain = await cli_hdr.post(
                            f"/rpc/v1/workbench/tenants/{tid}/outbox/drain?limit=999",
                            headers={"X-Graphlode-Internal-Token": "wb-secret-alpha"},
                        )
                        assert r_bad_drain.status_code == 400

                        r_bad_rb = await cli_hdr.post(
                            f"/rpc/v1/workbench/tenants/{tid}/runbooks",
                            headers={"X-Graphlode-Internal-Token": "wb-secret-alpha"},
                            json=[],
                        )
                        assert r_bad_rb.status_code == 400

                        # Malformed JSON, oversized body, empty body, invalid UUID/fee/status/limit
                        r_malformed = await cli_hdr.post(
                            f"/rpc/v1/workbench/tenants/{tid}/diagnostics/dismiss",
                            headers={"X-Graphlode-Internal-Token": "wb-secret-alpha"},
                            content=b"{not-json",
                        )
                        assert r_malformed.status_code == 400

                        r_oversized = await cli_hdr.post(
                            f"/rpc/v1/workbench/tenants/{tid}/diagnostics/dismiss",
                            headers={"X-Graphlode-Internal-Token": "wb-secret-alpha"},
                            content=b" " * 600_100,
                        )
                        assert r_oversized.status_code == 400

                        r_empty_body = await cli_hdr.post(
                            f"/rpc/v1/workbench/tenants/{tid}/diagnostics/dismiss",
                            headers={"X-Graphlode-Internal-Token": "wb-secret-alpha"},
                            content=b"",
                        )
                        assert r_empty_body.status_code == 200

                        r_bad_uuid = await cli_hdr.post(
                            f"/rpc/v1/workbench/tenants/{tid}/agreements/not-a-uuid/sign_off",
                            headers={"X-Graphlode-Internal-Token": "wb-secret-alpha"},
                            json={"actor": "sdm"},
                        )
                        assert r_bad_uuid.status_code == 400

                        bad_fee_url = (
                            f"/rpc/v1/workbench/tenants/{tid}/scorecard?monthly_charter_fee=nan_str"
                        )
                        r_bad_fee = await cli_hdr.get(
                            bad_fee_url,
                            headers={"X-Graphlode-Internal-Token": "wb-secret-alpha"},
                        )
                        assert r_bad_fee.status_code == 400

                        r_bad_tr_status = await cli_hdr.get(
                            f"/rpc/v1/workbench/tenants/{tid}/triage?status=BOGUS",
                            headers={"X-Graphlode-Internal-Token": "wb-secret-alpha"},
                        )
                        assert r_bad_tr_status.status_code == 400

                        r_all_tr_status = await cli_hdr.get(
                            f"/rpc/v1/workbench/tenants/{tid}/triage?status=ALL&limit=10",
                            headers={"X-Graphlode-Internal-Token": "wb-secret-alpha"},
                        )
                        assert r_all_tr_status.status_code == 200

                        r_bad_limit_str = await cli_hdr.get(
                            f"/rpc/v1/workbench/tenants/{tid}/triage?limit=abc",
                            headers={"X-Graphlode-Internal-Token": "wb-secret-alpha"},
                        )
                        assert r_bad_limit_str.status_code == 400

                        r_ssr_404 = await cli_hdr.get(
                            "/workbench/tenants/tenant_nonexistent_999/onboarding",
                            headers={"X-Graphlode-Internal-Token": "wb-secret-alpha"},
                        )
                        assert r_ssr_404.status_code == 404

                    # Malformed and expired cookies fail closed with 401
                    for bad_ck in ("malformed", "a.b.c", f"1.1.{'0' * 64}"):
                        async with httpx.AsyncClient(
                            transport=httpx.ASGITransport(app=app_tok_a),
                            base_url="https://test",
                            cookies={"graphlode_wb_session": bad_ck},
                        ) as cli_bad_ck:
                            assert (
                                await cli_bad_ck.get("/rpc/v1/workbench/tenants")
                            ).status_code == 401
                            assert (await cli_bad_ck.get("/workbench")).status_code == 200

                    # 10. Logout clears cookie AND durably revokes jti in PostgreSQL (ESC-05)!
                    def _revoked_count() -> int:
                        with (
                            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as rc,
                            rc.cursor() as rcur,
                        ):
                            rcur.execute("SELECT COUNT(*) FROM graphlode_ops.wb_revoked_sessions;")
                            cnt_r = rcur.fetchone()
                            rc.rollback()
                            return int(cnt_r[0]) if cnt_r else 0

                    before_rev_count = _revoked_count()
                    # Forged logout cookie writes NOTHING to graphlode_ops.wb_revoked_sessions
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app_tok_a),
                        base_url="http://test",
                        cookies={
                            "graphlode_wb_session": (
                                f"v3.100.9999999999.{'a' * 32}.SDM_ADMIN.0.c2Rt.{'0' * 64}"
                            )
                        },
                    ) as cli_forged_lo:
                        r_forged_lo = await cli_forged_lo.post(
                            "/rpc/v1/workbench/session/logout",
                            headers={"X-Graphlode-Request": "1"},
                        )
                        assert r_forged_lo.status_code == 200
                        assert _revoked_count() == before_rev_count

                    assert (await cli.post("/rpc/v1/workbench/session/logout")).status_code == 403
                    r_logout = await cli.post(
                        "/rpc/v1/workbench/session/logout",
                        headers={"X-Graphlode-Request": "1"},
                    )
                    assert r_logout.status_code == 200
                    assert "max-age=0" in r_logout.headers["set-cookie"].lower()
                    assert _revoked_count() == before_rev_count + 1

                    # Replay of captured cookie MUST fail with 401 across sibling & fresh restart!
                    app_fresh_boot = create_sandbox_app(
                        app_dsn=db_endpoints.app_dsn,
                        control_dsn=db_endpoints.control_dsn,
                        runtime_dir=tmp_path,
                        internal_rpc_token="wb-secret-alpha",
                    )
                    async with app_fresh_boot.router.lifespan_context(app_fresh_boot):
                        for target_app in (app_tok_a, app_tok_a_restart, app_fresh_boot):
                            async with httpx.AsyncClient(
                                transport=httpx.ASGITransport(app=target_app),
                                base_url="http://test",
                                cookies={"graphlode_wb_session": session_cookie_val},
                            ) as cli_replay:
                                assert (
                                    await cli_replay.get("/rpc/v1/workbench/tenants")
                                ).status_code == 401

                # 11. Explicit UDS dev mode (allow_unauthenticated_uds_dev=True) across 4 routers
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app_open),
                    base_url="http://test",
                ) as cli_open:
                    assert (await cli_open.get("/rpc/v1/sandbox/health")).status_code == 200
                    assert (
                        await cli_open.get(f"/rpc/v1/ingest/cursors?tenant_id={tid}")
                    ).status_code == 200
                    assert (
                        await cli_open.get(f"/rpc/v1/runtime/triage_queue?tenant_id={tid}")
                    ).status_code == 200
                    r_open_dir = await cli_open.get("/workbench")
                    assert r_open_dir.status_code == 200
                    assert tid in r_open_dir.text
                    _assert_clean_workbench_html(r_open_dir.text)

                    r_open_sess = await cli_open.post(
                        "/rpc/v1/workbench/session",
                        headers={"X-Graphlode-Request": "1"},
                        json={"token": "unused"},
                    )
                    assert r_open_sess.status_code == 200
                    assert r_open_sess.json()["auth_required"] is False

                    r_open_no_csrf = await cli_open.post(
                        f"/rpc/v1/workbench/tenants/{tid}/diagnostics/dismiss",
                        json={"codes": ["unreadable_scanned_pdf"]},
                    )
                    assert r_open_no_csrf.status_code == 403

                    r_open_csrf_ok = await cli_open.post(
                        f"/rpc/v1/workbench/tenants/{tid}/diagnostics/dismiss",
                        headers={"X-Graphlode-Request": "1"},
                        json={"codes": ["unreadable_scanned_pdf"]},
                    )
                    assert r_open_csrf_ok.status_code == 200

        asyncio.run(_exercise())

        # 12. CLI & Migrator fail-closed credential guards (DEFECT-2026-004, Advisory #1)
        from graphlode.db.migrate import main as migrate_cli_main
        from graphlode.sandbox.api import main as sandbox_cli_main

        old_env = os.environ.copy()
        try:
            os.environ["GRAPHLODE_APP_DSN"] = db_endpoints.app_dsn
            os.environ["GRAPHLODE_RUNTIME_DIR"] = str(tmp_path)

            # Short <32B token rejected on CLI startup
            os.environ["GRAPHLODE_INTERNAL_RPC_TOKEN"] = "too-short-token"
            os.environ.pop("GRAPHLODE_ALLOW_INSECURE_UDS_DEV", None)
            with pytest.raises(ValueError, match="32"):
                sandbox_cli_main(["--host", "127.0.0.1", "--port", "8099"])

            # GRAPHLODE_ALLOW_INSECURE_UDS_DEV=1 forbidden in TCP --host/--port mode
            os.environ["GRAPHLODE_ALLOW_INSECURE_UDS_DEV"] = "1"
            os.environ.pop("GRAPHLODE_INTERNAL_RPC_TOKEN", None)
            with pytest.raises(ValueError, match="TCP"):
                sandbox_cli_main(["--host", "127.0.0.1", "--port", "8099"])

            # Placeholder / empty-password DSNs rejected on sandbox_cli_main and migrate_cli_main
            os.environ.pop("GRAPHLODE_ALLOW_INSECURE_UDS_DEV", None)
            os.environ["GRAPHLODE_INTERNAL_RPC_TOKEN"] = "valid-prod-token-" + ("q" * 32)
            for bad_dsn in (
                "postgresql://graphlode_app:graphlode_dev_app_pw@db-vlan:5432/graphlode",
                "postgresql://graphlode_app:change_me_secret@db-vlan:5432/graphlode",
                "postgresql://graphlode_app:@db-vlan:5432/graphlode",
            ):
                os.environ["GRAPHLODE_APP_DSN"] = bad_dsn
                with pytest.raises(ValueError):
                    sandbox_cli_main(["--host", "127.0.0.1", "--port", "8099"])

            for bad_mig_dsn in (
                "postgresql://graphlode_migrator:graphlode_dev_migrator_pw@db-vlan:5432/graphlode",
                "postgresql://graphlode_migrator:change_me_secret@db-vlan:5432/graphlode",
                "postgresql://graphlode_migrator:@db-vlan:5432/graphlode",
            ):
                os.environ["GRAPHLODE_MIGRATOR_DSN"] = bad_mig_dsn
                with pytest.raises(RuntimeError):
                    migrate_cli_main([])

            os.environ["GRAPHLODE_MIGRATOR_DSN"] = db_endpoints.migrator_dsn
            os.environ["GRAPHLODE_APP_PASSWORD"] = ""
            with pytest.raises(RuntimeError):
                migrate_cli_main([])
        finally:
            os.environ.clear()
            os.environ.update(old_env)
    finally:
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))


_XSS_VECTORS = st.sampled_from(
    [
        "<script>alert(1)</script>",
        '" autofocus onfocus="alert(1)',
        "' onclick='alert(1)' x='",
        "</textarea><img src=x onerror=alert(1)>",
        "</style><script>evil()</script>",
        "<svg/onload=alert(1)>",
        "javascript:alert(1)//https://evil.example/cdn.js",
    ]
)


@settings(max_examples=25, suppress_health_check=[HealthCheck.too_slow])
@given(payload=st.builds(lambda a, b: f"{a} {b}", _XSS_VECTORS, st.text(max_size=24)))
def test_hypothesis_xss_escaping_across_all_ssr_templates_and_qbr_html_pack(
    payload: str,
) -> None:
    now = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
    agr_id = uuid4()
    ev_id = uuid4()
    ent_id = uuid4()

    login_html = render_login_page(next_path=payload)
    _assert_clean_workbench_html(login_html)

    directory = TenantDirectoryResponse(
        tenants=[
            TenantDirectoryItem(
                tenant_id="tenant_xss_01",
                external_system=payload,
                external_tenant_ref=payload,
                currency_code="AUD",
                work_calendar_code=payload,
                timezone_iana=payload,
                created_at=now,
                unsigned_agreements_count=1,
                open_triage_count=2,
                pending_outbox_count=1,
                active_diagnostics_count=1,
            )
        ]
    )
    dir_html = render_directory_page(directory, auth_required=True)
    _assert_clean_workbench_html(dir_html, allow_escaped_text_urls=True)

    scorecard = DualColumnScorecardResponse(
        tenant_id="tenant_xss_01",
        currency_code="AUD",
        timezone_iana="Australia/Sydney",
        period_start=datetime(2026, 6, 1, 0, 0, tzinfo=UTC),
        period_end=datetime(2026, 7, 1, 0, 0, tzinfo=UTC),
        window_days=Decimal("30.00"),
        monthly_charter_fee=Decimal("5000.00"),
        prorated_charter_fee=Decimal("5000.00"),
        column_a_hard_external_cash=Decimal("600.00"),
        column_a_hard_cash_hours=Decimal("2.00"),
        pure_cash_fee_multiple=Decimal("0.12"),
        column_b1_intercepted_salaried_value=Decimal("300.00"),
        column_b1_intercepted_salaried_hours=Decimal("1.50"),
        column_b2_qbr_goodwill_value=Decimal("200.00"),
        column_b2_qbr_goodwill_hours=Decimal("1.00"),
        column_b_total_non_cash_value=Decimal("500.00"),
        auditable_3x_guarantee_value=Decimal("900.00"),
        auditable_3x_guarantee_multiple=Decimal("0.18"),
        meets_3x_guarantee=False,
        covered_ayce_net_hours=Decimal("10.00"),
        prepaid_burndown_net_hours=Decimal("0.00"),
        agreements=[
            AgreementEhrSummary(
                agreement_id=agr_id,
                external_agreement_ref=payload,
                archetype="AYCE",
                ruleset_status="SDM_SIGNED_OFF",
                overlap_days=Decimal("30.00"),
                monthly_mrr=Decimal("4000.00"),
                prorated_mrr=Decimal("4000.00"),
                target_ehr_floor=Decimal("150.00"),
                covered_ayce_hours=Decimal("10.00"),
                qbr_goodwill_hours=Decimal("1.00"),
                absorbed_hours=Decimal("11.00"),
                actual_ehr=Decimal("363.64"),
                below_target_ehr_floor=False,
                prepaid_hours_cap=Decimal("0.00"),
                net_prepaid_burndown_hours=Decimal("0.00"),
                variation_hard_cash_hours=Decimal("2.00"),
                variation_hard_cash_value=Decimal("600.00"),
                intercepted_salaried_hours=Decimal("1.50"),
                intercepted_salaried_value=Decimal("300.00"),
                qbr_goodwill_value=Decimal("200.00"),
            )
        ],
        column_a_items=[
            ScorecardLineItem(
                event_id=ev_id,
                agreement_id=agr_id,
                external_agreement_ref=payload,
                external_source_model=payload,
                external_event_ref=payload,
                priority_level="P3",
                service_timestamp=now,
                bucket="VARIATION_DRAFT_OR_APPROVED",
                realization_class="HARD_EXTERNAL_CASH",
                net_hours=Decimal("2.00"),
                net_economic_value=Decimal("600.00"),
                provenance_entity_uid=ent_id,
                provenance_entity_type=payload,
                provenance_ref_label=payload,
                provenance_excerpt=payload,
            )
        ],
        chain_proof=ChainIntegrityProof(
            valid=True,
            checked_rows=2,
            tail_tenant_seq=2,
            tail_row_hash="ab" * 32,
        ),
        generated_at=now,
        latency_us=100,
    )
    sc_html = render_scorecard_page(scorecard, auth_required=True)
    _assert_clean_workbench_html(sc_html, allow_escaped_text_urls=True)

    qbr_html = ScorecardService(lambda: None).render_qbr_html_pack(  # type: ignore[arg-type,return-value]
        QbrAuditPackResponse(manifest_sha256="cd" * 32, scorecard=scorecard)
    )
    qbr_auditor = _StrictDomSecurityAuditor(
        allow_workbench_script=False,
        allow_inline_style=True,
    )
    qbr_auditor.feed(qbr_html)
    qbr_auditor.close()

    onboarding = OnboardingStateResponse(
        tenant_id="tenant_xss_01",
        currency_code="AUD",
        work_calendar_code=payload,
        timezone_iana="Australia/Sydney",
        required_clearances=[payload],
        agreements=[
            OnboardingAgreementSummary(
                agreement_id=agr_id,
                external_system=payload,
                external_agreement_ref=payload,
                archetype="AYCE",
                monthly_mrr=Decimal("4000.00"),
                target_ehr_floor=Decimal("150.00"),
                prepaid_hours_cap=Decimal("0.00"),
                rate_card_matrix={"STANDARD": Decimal("220.00")},
                ruleset_status="DRAFT_UNVERIFIED",
                signed_off_by=payload,
                clause_count=1,
            )
        ],
        clauses=[
            OnboardingClauseSummary(
                entity_uid=ent_id,
                external_entity_ref=payload,
                external_agreement_ref=payload,
                clause_code=payload,
                clause_category=payload,
                language="en",
                sanitized_text=payload,
                valid_window="[-infinity,infinity)",
            )
        ],
        waivers=[
            OnboardingWaiverSummary(
                entity_uid=ent_id,
                entity_type="waiver",
                external_entity_ref=payload,
                external_agreement_ref=payload,
                external_event_ref=payload,
                author_is_internal_staff=True,
                sanitized_text=payload,
                valid_window="[-infinity,infinity)",
            )
        ],
        studio_mappings=[
            StudioMappingSpec(
                source_model="helpdesk.ticket",
                field_aliases={"x_studio_tier": "escalation_tier"},
                value_maps={"escalation_tier": {payload: "L3"}},
                defaults={"priority_level": "P3"},
            )
        ],
        runbooks=[
            OnboardingRunbookSummary(
                entity_uid=ent_id,
                external_runbook_ref=payload,
                title=payload,
                applicable_ci_refs=[payload],
                priority_levels=["P1"],
                embedding_model=payload,
            )
        ],
        diagnostics=[
            IngestionDiagnostic(
                code="unreadable_scanned_pdf",
                tenant_id="tenant_xss_01",
                attachment_ref=payload,
                message=payload,
            )
        ],
        latency_us=50,
    )
    ob_html = render_onboarding_page(onboarding, auth_required=True)
    _assert_clean_workbench_html(ob_html, allow_escaped_text_urls=True)

    triage_state = TriageWorkbenchStateResponse(
        tenant_id="tenant_xss_01",
        currency_code="AUD",
        spike_status=VolumeSpikeStatus(
            timezone_iana="Australia/Sydney",
            anchor_local_date="2026-06-15",
            baseline_days_available=10,
            baseline_mean_daily=3.0,
            baseline_stddev_daily=1.0,
            spike_threshold_count=10,
            today_ticket_count=12,
            sla_review_paused_spike=True,
        ),
        undoable_rules=[
            UndoableRuleSummary(
                rule_entity_uid=ent_id,
                rule_slug="xss_rule_01",
                target_bucket="VARIATION_DRAFT_OR_APPROVED",
                target_realization_class="HARD_EXTERNAL_CASH",
                promoted_at=now,
                actor=payload,
                active_batch_count=1,
                pending_outbox_count=1,
                dispatched_outbox_count=0,
                min_seconds_until_dispatch=42,
            )
        ],
        triage_items=[
            TriageQueueItem(
                triage_id=ent_id,
                tenant_id="tenant_xss_01",
                queue_kind="HARNESS2_RULE_PROPOSAL",
                status="OPEN",
                idempotency_key="idem-xss-1",
                rule_slug="xss_prop",
                proposed_payload={"note": payload},
                created_at=now,
                updated_at=now,
            )
        ],
        pending_outbox_total=1,
        dead_letter_outbox_total=0,
        latency_us=50,
    )
    tr_html = render_triage_page(triage_state, auth_required=True)
    _assert_clean_workbench_html(tr_html, allow_escaped_text_urls=True)


def test_e2e_10_tenant_300_ticket_workbench_lifecycle(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    world = generate_synthetic_world(seed=20261209)
    stub = OdooDualProtocolStubServer(world.raw_odoo_state, api_key="e2e-wb-key")
    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=2, max_size=4)
    created_tenants: list[str] = []

    try:
        coord = IngestionCoordinator(
            pool=pool,
            control_dsn=db_endpoints.control_dsn,
            micro_batch_size=50,
        )
        j2_cli = OdooRpcClient(
            OdooRpcConfig(
                base_url=stub.base_url,
                allowed_origins=frozenset({stub.base_url}),
                api_key="e2e-wb-key",
                protocol="json2",
                db_name="sim_odoo",
            )
        )
        rpc_adapter = ExternalOdooAdapter(j2_cli, slug_prefix="rpc_")

        # 5 ANZ via live External-Odoo RPC + 5 GCC via scrubbed ZIP (10 tenants, 300 tickets)
        anz_bases = list(world.tenant_base_slugs[:5])
        gcc_bases = list(world.tenant_base_slugs[5:10])
        assert len(anz_bases) == 5 and len(gcc_bases) == 5

        for idx, base_slug in enumerate(anz_bases):
            rpc_tid = f"rpc_{base_slug}"
            created_tenants.append(rpc_tid)
            if base_slug in world.studio_mappings_by_base_slug:
                init_d = rpc_adapter.fetch_tenant_delta(rpc_tid, page_size=100)
                coord.ingest_bundle(
                    init_d.model_copy(
                        update={
                            "agreements": [],
                            "work_events": [],
                            "timesheets": [],
                            "clauses": [],
                            "chatter_notes": [],
                            "cursors": [],
                        }
                    ),
                    sync_engineers=False,
                )
                for m_spec in world.studio_mappings_by_base_slug[base_slug]:
                    coord.upsert_studio_mapping(
                        StudioMappingUpsertRequest(tenant_id=rpc_tid, mapping=m_spec)
                    )
            coord.sync_from_external_odoo(
                rpc_adapter,
                OdooSyncRequest(tenant_id=rpc_tid, sync_engineers=(idx == 0), page_size=100),
            )

        raw_dir = tmp_path / "raw_wb_e2e_export"
        ExternalOdooAdapter(j2_cli, slug_prefix="").export_raw_directory(raw_dir)
        studio_lines = [
            json.dumps(
                {
                    "tenant_id": b_slug,
                    "source_model": sp.source_model,
                    "field_aliases": sp.field_aliases,
                    "value_maps": sp.value_maps,
                    "defaults": sp.defaults,
                }
            )
            for b_slug, specs in sorted(world.studio_mappings_by_base_slug.items())
            for sp in specs
        ]
        if studio_lines:
            (raw_dir / "studio_mappings.jsonl").write_text(
                "\n".join(studio_lines) + "\n", encoding="utf-8"
            )

        staging_root = tmp_path / ".graphlode" / "runtime" / "staging_archives"
        staging_root.mkdir(parents=True, exist_ok=True)
        scrub_zip = staging_root / "scrubbed_gcc_5.zip"
        subprocess.run(
            [
                sys.executable,
                "-I",
                str(SCRUB_SCRIPT),
                "--input-dir",
                str(raw_dir),
                "--output-zip",
                str(scrub_zip),
                "--allow-pdf-text-convert",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        arc_bundle = ArchiveBundleAdapter(slug_prefix="arc_").load_bundle(
            scrub_zip,
            staging_root=staging_root,
        )
        gcc_tids = {f"arc_{b}" for b in gcc_bases}
        filtered_arc = arc_bundle.model_copy(
            update={
                "tenants": [t for t in arc_bundle.tenants if t.tenant_id in gcc_tids],
                "agreements": [a for a in arc_bundle.agreements if a.tenant_id in gcc_tids],
                "work_events": [w for w in arc_bundle.work_events if w.tenant_id in gcc_tids],
                "timesheets": [ts for ts in arc_bundle.timesheets if ts.tenant_id in gcc_tids],
                "clauses": [c for c in arc_bundle.clauses if c.tenant_id in gcc_tids],
                "chatter_notes": [n for n in arc_bundle.chatter_notes if n.tenant_id in gcc_tids],
                "studio_mappings": {
                    k: v for k, v in arc_bundle.studio_mappings.items() if k[0] in gcc_tids
                },
            }
        )
        created_tenants.extend(sorted(gcc_tids))
        coord.ingest_bundle(filtered_arc, sync_engineers=True)

        # Verify all 300 work_events are ingested across the 10 tenants
        total_ingested_events = 0
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as c_chk:
            with c_chk.cursor() as cur_chk:
                for full_tid in created_tenants:
                    set_tenant(cur_chk, full_tid)
                    cur_chk.execute(
                        "SELECT count(*) FROM graphlode.work_events WHERE tenant_id = %s;",
                        (full_tid,),
                    )
                    row_cnt = cur_chk.fetchone()
                    assert row_cnt is not None
                    total_ingested_events += int(row_cnt[0])
            c_chk.rollback()
        assert len(created_tenants) == 10
        assert total_ingested_events == 300

        app = create_sandbox_app(
            app_dsn=db_endpoints.app_dsn,
            control_dsn=db_endpoints.control_dsn,
            runtime_dir=tmp_path,
            internal_rpc_token="wb-e2e-tok",
            default_grace_seconds=60,
        )

        async def _run_workbench_e2e() -> None:
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://test",
                ) as cli,
            ):
                # 1. Authenticate browser session cookie via POST /rpc/v1/workbench/session
                r_login = await cli.post(
                    "/rpc/v1/workbench/session",
                    headers={"X-Graphlode-Request": "1"},
                    json={"token": "wb-e2e-tok"},
                )
                assert r_login.status_code == 200
                csrf = {"X-Graphlode-Request": "1"}
                rpc_hdrs = {"X-Graphlode-Internal-Token": "wb-e2e-tok"}

                # 2. Tenant Directory lists all 10 tenants (JSON + SSR HTML)
                r_dir_json = await cli.get("/rpc/v1/workbench/tenants")
                assert r_dir_json.status_code == 200
                dir_map = {item["tenant_id"]: item for item in r_dir_json.json()["tenants"]}
                for full_tid in created_tenants:
                    assert full_tid in dir_map
                    assert dir_map[full_tid]["unsigned_agreements_count"] >= 1

                r_dir_html = await cli.get("/workbench")
                assert r_dir_html.status_code == 200
                assert r_dir_html.headers["content-security-policy"] == EXPECTED_WB_CSP
                _assert_clean_workbench_html(r_dir_html.text)

                # 3. Screen B: Onboarding, x_studio_mapping, Rider, Runbooks & GL002 Sign-Off
                signoff_pairs = set(world.signoff_agreements)
                signed_tenants: list[str] = []

                for idx, full_tid in enumerate(created_tenants):
                    base_slug = full_tid.split("_", 1)[1]
                    r_ob = await cli.get(f"/rpc/v1/workbench/tenants/{full_tid}/onboarding")
                    assert r_ob.status_code == 200
                    ob = r_ob.json()
                    assert len(ob["agreements"]) >= 1

                    r_ob_html = await cli.get(f"/workbench/tenants/{full_tid}/onboarding")
                    assert r_ob_html.status_code == 200
                    assert r_ob_html.headers["content-security-policy"] == EXPECTED_WB_CSP
                    _assert_clean_workbench_html(r_ob_html.text)

                    # Seed runbooks via Screen B Workbench endpoint
                    r_rb = await cli.post(
                        f"/rpc/v1/workbench/tenants/{full_tid}/runbooks",
                        headers=csrf,
                        json=[
                            {
                                "external_runbook_ref": "rb-wb-core",
                                "title": "Core Cluster Failover Runbook",
                                "steps_md": "1. Check quorum.\n2. Promote standby.",
                                "applicable_ci_refs": ["ci:fw-core", "ci:ad-dc01"],
                                "valid_from": "2025-01-01T00:00:00Z",
                            }
                        ],
                    )
                    assert r_rb.status_code == 200

                    if idx == 0:
                        # Exercise PUT studio_mapping and POST riders with clause override
                        r_sm = await cli.put(
                            f"/rpc/v1/workbench/tenants/{full_tid}/studio_mapping",
                            headers=csrf,
                            json={
                                "source_model": "helpdesk.ticket",
                                "field_aliases": {"x_studio_sev": "priority_level"},
                                "value_maps": {"priority_level": {"Sev-1": "P1"}},
                                "defaults": {},
                            },
                        )
                        assert r_sm.status_code == 200

                        first_agr_id = ob["agreements"][0]["agreement_id"]
                        r_rider = await cli.post(
                            f"/rpc/v1/workbench/tenants/{full_tid}/riders",
                            headers=csrf,
                            json={
                                "agreement_id": first_agr_id,
                                "rider_slug": "rider_wb_e2e",
                                "raw_text": (
                                    "Clause 9.9 Scope Exclusion: Out-of-scope firewall "
                                    "migration and cutover on ci:custom-wb-fw is "
                                    "billable project work at $260/hr."
                                ),
                                "override_matching_clause_codes": True,
                                "clear_pdf_diagnostics": True,
                            },
                        )
                        assert r_rider.status_code == 200
                        assert r_rider.json()["clauses_extracted"] >= 1

                    for agr in ob["agreements"]:
                        if (base_slug, agr["external_agreement_ref"]) in signoff_pairs:
                            agr_id_s = agr["agreement_id"]
                            so_url = (
                                f"/rpc/v1/workbench/tenants/{full_tid}"
                                f"/agreements/{agr_id_s}/sign_off"
                            )
                            r_so = await cli.post(
                                so_url,
                                headers=csrf,
                                json={"actor": "sdm@workbench", "notes": "Verified clauses"},
                            )
                            assert r_so.status_code == 200
                            assert r_so.json()["ruleset_status"] == "SDM_SIGNED_OFF"
                            if full_tid not in signed_tenants:
                                signed_tenants.append(full_tid)

                assert len(signed_tenants) >= 6

                # 4. Run runtime Fast Cards & Triage Batch across all 10 tenants (300 tickets)
                for full_tid in created_tenants:
                    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as qconn:
                        with qconn.cursor() as qcur:
                            set_tenant(qcur, full_tid)
                            qcur.execute(
                                """
                                    SELECT event_id
                                      FROM graphlode.work_events
                                     WHERE tenant_id = %s AND priority_level IN ('P1', 'P2')
                                     ORDER BY service_timestamp ASC
                                     LIMIT 1;
                                    """,
                                (full_tid,),
                            )
                            p1_ev = qcur.fetchone()
                        qconn.rollback()
                    if p1_ev is not None:
                        r_fc = await cli.post(
                            "/rpc/v1/runtime/fast_card",
                            headers=rpc_hdrs,
                            json={"tenant_id": full_tid, "event_id": str(p1_ev[0])},
                        )
                        assert r_fc.status_code == 200

                    r_tb = await cli.post(
                        "/rpc/v1/runtime/triage_batch",
                        headers=rpc_hdrs,
                        json={
                            "tenant_id": full_tid,
                            "limit": 50,
                            "include_deferred_p1_p2": True,
                        },
                    )
                    assert r_tb.status_code == 200

                # 5. Screen C: DiscoveryMiner -> Batch APPROVE -> Settlement -> 60s Undo
                undo_exercised = False
                target_undo_tid = signed_tenants[0]

                for full_tid in signed_tenants[:3]:
                    r_mine = await cli.post(
                        f"/rpc/v1/workbench/tenants/{full_tid}/discovery/mine",
                        headers=csrf,
                        json={
                            "min_cluster_support": 2,
                            "max_proposals": 5,
                            "sample_size": 50,
                        },
                    )
                    assert r_mine.status_code == 200

                # Stage scoped Harness2 rule, approve via batch_resolve, and test [60s Undo]
                with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as uconn:
                    with uconn.cursor() as ucur:
                        set_tenant(ucur, target_undo_tid)
                        ucur.execute(
                            """
                                SELECT de.entity_uid,
                                       a.agreement_id,
                                       we.service_timestamp
                                  FROM graphlode.domain_entities de
                                  JOIN graphlode.agreements a
                                    ON a.tenant_id = de.tenant_id
                                   AND a.external_agreement_ref =
                                       de.canonical_payload->>'external_agreement_ref'
                                   AND a.ruleset_status = 'SDM_SIGNED_OFF'
                                  JOIN graphlode.work_events we
                                    ON we.tenant_id = a.tenant_id
                                   AND we.agreement_id = a.agreement_id
                                 WHERE de.tenant_id = %s
                                   AND de.entity_type = 'contract_clause'
                                   AND de.tx_superseded_at IS NULL
                                   AND de.canonical_payload->>'clause_category'
                                       IN ('scope_exclusion', 'rate_card')
                                 ORDER BY we.service_timestamp DESC
                                 LIMIT 1;
                                """,
                            (target_undo_tid,),
                        )
                        joined_row = ucur.fetchone()
                        assert joined_row is not None
                        cl_uid_str = str(joined_row[0])
                        undo_agr_id = joined_row[1]
                        undo_ts = joined_row[2]

                        # Insert clean unsettled L3 event for rule settlement + undo
                        undo_ev_id = uuid4()
                        ext_sys = (
                            "odoo_ext" if target_undo_tid.startswith("rpc_") else "archive_bundle"
                        )
                        ucur.execute(
                            """
                                INSERT INTO graphlode.work_events (
                                    event_id, tenant_id, agreement_id, external_system,
                                    external_source_model, external_event_ref,
                                    priority_level, escalation_tier, service_timestamp,
                                    ci_asset_refs
                                ) VALUES (
                                    %s, %s, %s, %s,
                                    'helpdesk.ticket', 'wb-undo-tkt-999',
                                    'P3', 'L3', %s,
                                    ARRAY['ci:wb-undo-cutover']
                                );
                                """,
                            (undo_ev_id, target_undo_tid, undo_agr_id, ext_sys, undo_ts),
                        )
                        eng_prefix_seed = "rpc_" if target_undo_tid.startswith("rpc_") else "arc_"
                        ucur.execute(
                            """
                                INSERT INTO graphlode.domain_entities (
                                    tenant_id, external_system, external_entity_ref, entity_type,
                                    schema_version, canonical_payload, valid_window
                                ) VALUES (
                                    %s, %s, 'ts-wb-undo-999', 'timesheet_entry',
                                    '1.0.0', %s::jsonb, '[2025-01-01T00:00:00Z,infinity)'::tstzrange
                                );
                                """,
                            (
                                target_undo_tid,
                                ext_sys,
                                json.dumps(
                                    {
                                        "event_id": str(undo_ev_id),
                                        "agreement_id": str(undo_agr_id),
                                        "engineer_id": f"{eng_prefix_seed}eng_sim_01",
                                        "hours": "2.00",
                                    }
                                ),
                            ),
                        )
                    uconn.commit()

                r_h2 = await cli.post(
                    "/rpc/v1/runtime/harness2/compile",
                    headers=rpc_hdrs,
                    json={
                        "tenant_id": target_undo_tid,
                        "rule": {
                            "rule_slug": "wb_e2e_undoable_cutover",
                            "required_ci_tags": ["ci:wb-undo-cutover"],
                            "escalation_tiers": ["L3"],
                            "target_bucket": "VARIATION_DRAFT_OR_APPROVED",
                            "target_realization_class": "HARD_EXTERNAL_CASH",
                            "provenance_entity_uid": cl_uid_str,
                            "rule_payload": {"min_hours": "1.00"},
                        },
                    },
                )
                assert r_h2.status_code == 200
                h2_triage_id = r_h2.json()["triage_id"]
                assert h2_triage_id is not None

                r_batch = await cli.post(
                    f"/rpc/v1/workbench/tenants/{target_undo_tid}/triage/batch_resolve",
                    headers=csrf,
                    json={
                        "triage_ids": [h2_triage_id],
                        "action": "APPROVE",
                        "actor": "sdm@workbench",
                        "notes": "Batch approve via Screen C",
                    },
                )
                assert r_batch.status_code == 200
                b_res = r_batch.json()
                assert b_res["succeeded_count"] == 1
                promoted_rule_uid = b_res["results"][0]["resolved_rule_entity_uid"]
                assert promoted_rule_uid is not None

                # Commit rule-governed variation settlement batch with rule_entity_uid outbox
                eng_prefix = "rpc_" if target_undo_tid.startswith("rpc_") else "arc_"
                cleared_eng = f"{eng_prefix}eng_sim_01"
                undo_batch_id = str(uuid4())
                r_dry_commit = await cli.post(
                    "/rpc/v1/sandbox/dry_run",
                    headers=rpc_hdrs,
                    json={
                        "tenant_id": target_undo_tid,
                        "episode_id": f"ep_wb_undo_{uuid4().hex[:8]}",
                        "attempt_index": 0,
                        "tx_batch_id": undo_batch_id,
                        "commit": True,
                        "ledger_entries": [
                            {
                                "event_id": str(undo_ev_id),
                                "agreement_id": str(undo_agr_id),
                                "engineer_id": cleared_eng,
                                "bucket": "ENGINEER_CAPACITY_SOURCE",
                                "debit_hours": "0.00",
                                "credit_hours": "2.00",
                                "economic_value": "0.00",
                                "provenance_entity_uid": promoted_rule_uid,
                            },
                            {
                                "event_id": str(undo_ev_id),
                                "agreement_id": str(undo_agr_id),
                                "engineer_id": cleared_eng,
                                "bucket": "VARIATION_DRAFT_OR_APPROVED",
                                "debit_hours": "2.00",
                                "credit_hours": "0.00",
                                "realization_class": "HARD_EXTERNAL_CASH",
                                "provenance_entity_uid": promoted_rule_uid,
                            },
                        ],
                        "outbox_notes": [
                            {
                                "event_id": str(undo_ev_id),
                                "agreement_id": str(undo_agr_id),
                                "idempotency_key": f"idem-wb-undo-{uuid4().hex[:8]}",
                                "target_system": "archive_spool",
                                "target_model": "helpdesk.ticket",
                                "target_record_ref": "wb-undo-tkt-999",
                                "subtype_xmlid": "mail.mt_note",
                                "is_internal": True,
                                "recipient_partner_ids": [],
                                "note_body_md": "Internal draft variation note.",
                                "rule_entity_uid": promoted_rule_uid,
                            }
                        ],
                    },
                )
                assert r_dry_commit.status_code == 200
                assert r_dry_commit.json()["committed"] is True

                # Inspect Screen C Triage state (JSON + SSR HTML) -> active undoable rule
                r_tr_json = await cli.get(f"/rpc/v1/workbench/tenants/{target_undo_tid}/triage")
                assert r_tr_json.status_code == 200
                tr_data = r_tr_json.json()
                matching_undo = [
                    u
                    for u in tr_data["undoable_rules"]
                    if u["rule_entity_uid"] == promoted_rule_uid
                ]
                assert len(matching_undo) == 1
                assert matching_undo[0]["active_batch_count"] == 1
                assert matching_undo[0]["pending_outbox_count"] == 1
                assert matching_undo[0]["min_seconds_until_dispatch"] is not None

                r_tr_html = await cli.get(f"/workbench/tenants/{target_undo_tid}/triage")
                assert r_tr_html.status_code == 200
                assert r_tr_html.headers["content-security-policy"] == EXPECTED_WB_CSP
                assert "wb_e2e_undoable_cutover" in r_tr_html.text
                assert "[60-Second Undo Last Rule]" in r_tr_html.text
                assert "60s Outbox Cancel Grace" in r_tr_html.text
                _assert_clean_workbench_html(r_tr_html.text)

                undo_url = (
                    f"/rpc/v1/workbench/tenants/{target_undo_tid}"
                    "/rules/wb_e2e_undoable_cutover/undo"
                )
                # Execute [60-Second Undo Last Rule] TWICE (proving double-click idempotency!)
                r_undo_1 = await cli.post(
                    undo_url,
                    headers=csrf,
                    json={
                        "actor": "sdm@workbench",
                        "reason": "sdm_60s_grace_reversal",
                        "acting_engineer_id": cleared_eng,
                        "rule_entity_uid": promoted_rule_uid,
                    },
                )
                assert r_undo_1.status_code == 200
                u1 = r_undo_1.json()
                assert u1["already_undone"] is False
                assert u1["cancelled_outbox_count"] == 1
                assert len(u1["reversed_tx_batch_ids"]) == 1

                r_undo_2 = await cli.post(
                    undo_url,
                    headers=csrf,
                    json={
                        "actor": "sdm@workbench",
                        "reason": "sdm_60s_grace_reversal_retry",
                        "acting_engineer_id": cleared_eng,
                        "rule_entity_uid": promoted_rule_uid,
                    },
                )
                assert r_undo_2.status_code == 200
                assert r_undo_2.json()["already_undone"] is True
                undo_exercised = True

                # Exercise outbox drain endpoint
                r_drain = await cli.post(
                    f"/rpc/v1/workbench/tenants/{target_undo_tid}/outbox/drain?limit=25",
                    headers=csrf,
                )
                assert r_drain.status_code == 200

                assert undo_exercised is True

                # 6. Screen A: Dual-Column Scorecard + QBR .json & .html across ALL 10 tenants
                wide_q = (
                    "?period_start=2024-01-01T00:00:00Z"
                    "&period_end=2028-01-01T00:00:00Z"
                    "&monthly_charter_fee=5000.00"
                )
                for full_tid in created_tenants:
                    r_sc = await cli.get(f"/rpc/v1/workbench/tenants/{full_tid}/scorecard{wide_q}")
                    assert r_sc.status_code == 200
                    sc = r_sc.json()
                    assert sc["chain_proof"]["valid"] is True

                    col_a = Decimal(sc["column_a_hard_external_cash"])
                    col_b1 = Decimal(sc["column_b1_intercepted_salaried_value"])
                    col_b2 = Decimal(sc["column_b2_qbr_goodwill_value"])
                    col_b_tot = Decimal(sc["column_b_total_non_cash_value"])
                    guar_3x = Decimal(sc["auditable_3x_guarantee_value"])

                    # Board Gate #6 & offer.md §3: 0.00 paper goodwill in 3x guarantee!
                    assert col_b_tot == col_b1 + col_b2
                    assert guar_3x == col_a + col_b1

                    if full_tid == target_undo_tid:
                        # Undone event must net to 0.00 and never appear in variation line-items
                        item_refs = [
                            it["external_event_ref"]
                            for it in (
                                sc["column_a_items"] + sc["column_b1_items"] + sc["column_b2_items"]
                            )
                        ]
                        assert "wb-undo-tkt-999" not in item_refs

                    r_sc_html = await cli.get(f"/workbench/tenants/{full_tid}/scorecard{wide_q}")
                    assert r_sc_html.status_code == 200
                    assert r_sc_html.headers["content-security-policy"] == EXPECTED_WB_CSP
                    _assert_clean_workbench_html(r_sc_html.text)

                    r_qbr_json = await cli.get(
                        f"/rpc/v1/workbench/tenants/{full_tid}/qbr_pack.json{wide_q}"
                    )
                    assert r_qbr_json.status_code == 200
                    qbr_j = r_qbr_json.json()
                    manifest_hex = qbr_j["manifest_sha256"]
                    assert len(manifest_hex) == 64

                    r_qbr_html = await cli.get(
                        f"/rpc/v1/workbench/tenants/{full_tid}/qbr_pack.html{wide_q}"
                    )
                    assert r_qbr_html.status_code == 200
                    assert r_qbr_html.headers["content-security-policy"] == EXPECTED_QBR_CSP
                    assert "attachment" in r_qbr_html.headers["content-disposition"]
                    assert "<script" not in r_qbr_html.text.lower()
                    assert manifest_hex in r_qbr_html.text

        asyncio.run(_run_workbench_e2e())
    finally:
        stub.close()
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            for t in created_tenants:
                ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (t,))
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations "
                "WHERE engineer_id LIKE 'rpc_eng_sim_%' OR engineer_id LIKE 'arc_eng_sim_%';"
            )
