"""Targeted v0.2.1 unit & integration tests for tx, worker, outbox, planner, scorecard, and RBAC."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import httpx
import psycopg
import pytest

from graphlode.adapters.odoo_rpc import (
    OdooOriginSecurityError,
    OdooRpcClient,
    OdooRpcConfig,
    _assert_ip_permitted,
    _normalize_origin_string,
    _unwrap_all_ip_transitions,
    _unwrap_ip_transition,
)
from graphlode.db.errors import TenantContextError
from graphlode.db.tx import (
    LOCK_DOMAIN_METADATA,
    _JsonLogFormatter,
    audit_log,
    build_libpq_dsn,
    configure_json_logging,
    read_env_or_file,
    resolve_role_dsn,
    tenant_transaction,
    validate_cli_dsn,
    validate_secret_value,
    validate_tenant_slug,
)
from graphlode.runtime.egm_loop import (
    DeterministicGoldfishCritic,
    DeterministicRulePlanner,
    GroundedEngineerRecord,
    GroundedEntityRecord,
    GroundedRuleRecord,
    HybridCascadingPlanner,
    PriorAttemptFailure,
    SyntaxGroundingSnapshot,
    _parse_agtype_dict,
    escape_untrusted_evidence,
)
from graphlode.runtime.models import ElephantProposal, ProposedSinkLegSpec
from graphlode.runtime.vllm_client import VllmTransportError
from graphlode.sandbox.api import create_sandbox_app
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.models import (
    CandidateRuleSpec,
    DeclarativeRuleGuards,
    DryRunRequest,
    LedgerEntrySpec,
    OutboxClaimedItem,
)
from graphlode.sandbox.outbox import (
    CompositeOutboxTransport,
    LocalSpoolTransport,
    OutboxWorker,
)
from graphlode.sandbox.skill_store import SkillProjectionStore
from graphlode.sandbox.worker import (
    _build_worker_transport,
    offboard_main,
    run_worker_cycle,
)
from graphlode.sandbox.worker import (
    main as worker_main,
)
from graphlode.workbench.api import (
    _DbRevokedSessionStore,
    _load_workbench_operators,
    _LoginRateLimiter,
    _OperatorCredential,
    _verify_operator_password,
)
from graphlode.workbench.models import validate_sop_condition_ast_py
from graphlode.workbench.scorecard import _exact_calendar_months, _extract_provenance_meta
from tests.conftest import DbEndpoints, seed_engineer, seed_tenant, set_tenant


def _make_snapshot(
    *,
    archetype: str = "AYCE",
    clauses: tuple[GroundedEntityRecord, ...] = (),
    waivers: tuple[GroundedEntityRecord, ...] = (),
    active_rules: tuple[GroundedRuleRecord, ...] = (),
    realization_routing: dict[str, str] | None = None,
    skill_tags: tuple[str, ...] = (),
) -> SyntaxGroundingSnapshot:
    ev_id = uuid.uuid4()
    agr_id = uuid.uuid4()
    eng = GroundedEngineerRecord(
        engineer_id="eng_u1",
        held_clearances=("DISP",),
        shift_minutes_free=240,
        loaded_hourly_cost=Decimal("100.00"),
        is_cleared=True,
        skill_tags=skill_tags,
    )
    entities: dict[uuid.UUID, GroundedEntityRecord] = {
        e.entity_uid: e for e in (*clauses, *waivers)
    }
    return SyntaxGroundingSnapshot(
        tenant_id="tenant_unit_a",
        event_id=ev_id,
        agreement_id=agr_id,
        external_system="odoo_ext",
        external_source_model="helpdesk.ticket",
        external_event_ref="TKT-900",
        external_agreement_ref="AGR-900",
        priority_level="P3",
        escalation_tier="L2",
        service_timestamp=datetime(2026, 6, 15, 2, 0, tzinfo=UTC),
        ci_asset_refs=("ci:fw-1",),
        archetype=archetype,
        ruleset_status="SDM_SIGNED_OFF",
        rate_tier="STANDARD",
        rate_card_matrix={"STANDARD": Decimal("220.00"), "AFTER_HOURS": Decimal("330.00")},
        prepaid_hours_cap=Decimal("10.00"),
        net_prepaid_burndown=Decimal("0.00"),
        required_clearances=("DISP",),
        currency_code="AUD",
        unsettled_by_engineer={"eng_u1": Decimal("2.00")},
        unsettled_sha16="0123456789abcdef",
        engineers_by_id={"eng_u1": eng},
        cleared_engineers=(eng,),
        active_rules=active_rules,
        clauses=clauses,
        waivers_and_notes=waivers,
        entities_by_uid=entities,
        graph_edges=(),
        realization_routing=realization_routing or {},
    )


def test_db_tx_helpers_secrets_dsn_logging_and_tenant_transaction(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert validate_tenant_slug(" tenant_ok_1 ") == "tenant_ok_1"
    with pytest.raises(ValueError, match="Invalid tenant_id"):
        validate_tenant_slug("../bad")

    secret_file = tmp_path / "db_pw.txt"
    secret_file.write_text("s3cr3t@:/?#%pw\n", encoding="utf-8")
    monkeypatch.setenv("TEST_GL_SECRET_FILE", str(secret_file))
    assert read_env_or_file("TEST_GL_SECRET") == "s3cr3t@:/?#%pw"

    monkeypatch.setenv("TEST_GL_SECRET_FILE", str(tmp_path / "missing.txt"))
    with pytest.raises(RuntimeError, match="does not point to an existing file"):
        read_env_or_file("TEST_GL_SECRET")
    monkeypatch.delenv("TEST_GL_SECRET_FILE", raising=False)
    monkeypatch.setenv("TEST_GL_SECRET", "plain_val")
    assert read_env_or_file("TEST_GL_SECRET") == "plain_val"

    tcp_dsn = build_libpq_dsn(
        user="graphlode_app",
        password="p@ss:/?#%w",
        database="graphlode",
        host="db-vlan",
        port=5432,
        sslmode="verify-full",
        sslrootcert="/etc/ssl/ca.crt",
    )
    assert "p%40ss%3A%2F%3F%23%25w@db-vlan:5432/graphlode" in tcp_dsn
    assert "sslmode=verify-full" in tcp_dsn and "sslrootcert=%2Fetc%2Fssl%2Fca.crt" in tcp_dsn

    uds_dsn = build_libpq_dsn(
        user="graphlode_app",
        password="pw",
        database="graphlode",
        host="/var/run/postgresql",
    )
    assert uds_dsn.startswith("postgresql://graphlode_app:pw@/graphlode?host=%2Fvar%2Frun")

    # resolve_role_dsn with discrete GRAPHLODE_PG_HOST + *_PASSWORD_FILE containing special chars
    monkeypatch.delenv("GRAPHLODE_APP_DSN", raising=False)
    monkeypatch.delenv("GRAPHLODE_APP_DSN_FILE", raising=False)
    monkeypatch.setenv("GRAPHLODE_PG_HOST", "db-vlan")
    monkeypatch.setenv("GRAPHLODE_PG_PORT", "5432")
    monkeypatch.setenv("GRAPHLODE_PG_SSLMODE", "verify-full")
    monkeypatch.setenv("GRAPHLODE_APP_PASSWORD_FILE", str(secret_file))
    resolved_tcp = resolve_role_dsn(
        "GRAPHLODE_APP_DSN", role_user="graphlode_app", password_env="GRAPHLODE_APP_PASSWORD"
    )
    assert "s3cr3t%40%3A%2F%3F%23%25pw@db-vlan:5432/graphlode" in resolved_tcp
    assert "sslmode=verify-full" in resolved_tcp
    monkeypatch.delenv("GRAPHLODE_APP_PASSWORD_FILE", raising=False)
    monkeypatch.delenv("GRAPHLODE_APP_PASSWORD", raising=False)
    assert (
        resolve_role_dsn(
            "GRAPHLODE_APP_DSN", role_user="graphlode_app", password_env="GRAPHLODE_APP_PASSWORD"
        )
        == ""
    )
    monkeypatch.delenv("GRAPHLODE_PG_HOST", raising=False)

    with pytest.raises(RuntimeError, match="must not be empty"):
        validate_cli_dsn("  ", env_name="DSN")
    with pytest.raises(RuntimeError, match="empty password"):
        validate_cli_dsn("postgresql://u:@db:5432/g", env_name="DSN")
    with pytest.raises(RuntimeError, match="prohibited placeholder"):
        validate_cli_dsn("postgresql://u:change_me_now@db:5432/g", env_name="DSN")
    validate_secret_value("valid_entropy_secret", env_name="TOK")
    with pytest.raises(RuntimeError, match="must not be empty"):
        validate_secret_value(" ", env_name="TOK")
    with pytest.raises(RuntimeError, match="prohibited placeholder"):
        validate_secret_value("graphlode_dev_app_pw", env_name="TOK")

    # Structured JSON formatter including exception formatting
    logger = configure_json_logging(logging.INFO)
    audit_log(logger, "unit_audit_event", tenant_id="tenant_a")
    fmt = _JsonLogFormatter()
    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        rec = logging.LogRecord(
            name="graphlode.test",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="err",
            args=(),
            exc_info=sys.exc_info(),
        )
        parsed = json.loads(fmt.format(rec))
        assert parsed["exc_type"] == "ValueError"

    # Real PostgreSQL tenant_transaction paths: read_only, commit, advisory lock, error mapping
    tid = f"tenant_tx_{uuid.uuid4().hex[:6]}"
    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=2)
    try:
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn,
            aconn.cursor() as acur,
        ):
            set_tenant(acur, tid)
            seed_tenant(acur, tenant_id=tid)
            aconn.commit()

        with tenant_transaction(pool, tid, read_only=True) as (_c, cur):
            cur.execute("SELECT current_setting('graphlode.tenant_id', true);")
            assert cur.fetchone() == (tid,)

        with tenant_transaction(
            pool, tid, advisory_lock_domain=LOCK_DOMAIN_METADATA, commit=True
        ) as (_c, cur):
            cur.execute("SELECT count(*) FROM graphlode.tenants WHERE tenant_id = %s;", (tid,))
            assert cur.fetchone() == (1,)

        with (
            pytest.raises(TenantContextError),
            tenant_transaction(pool, tid) as (_c, cur),
        ):
            cur.execute("SELECT pg_catalog.set_config('graphlode.tenant_id', '', true);")
            cur.execute(
                "SELECT graphlode.age_upsert_entity_vertex("
                "'WorkEvent', 'event_id', 'x', '{}'::jsonb);"
            )

        with (
            pytest.raises(psycopg.errors.UndefinedTable),
            tenant_transaction(pool, tid) as (_c, cur),
        ):
            cur.execute("SELECT * FROM graphlode.nonexistent_table_xyz;")

        with (
            pytest.raises(RuntimeError, match="boom_rollback"),
            tenant_transaction(pool, tid) as (_c, _cur),
        ):
            raise RuntimeError("boom_rollback")
    finally:
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))


def test_scorecard_calendar_proration_and_provenance_meta_helpers() -> None:
    syd = ZoneInfo("Australia/Sydney")
    # end <= start -> 0
    t0 = datetime(2026, 6, 1, 0, 0, tzinfo=UTC)
    assert _exact_calendar_months(t0, t0, syd) == Decimal("0.00")

    # Whole month exact shortcut
    t1 = datetime(2026, 7, 1, 0, 0, tzinfo=UTC)
    assert _exact_calendar_months(t0, t1, syd) == Decimal("1")

    # Partial non-leap Feb (14 / 28 = 0.5 exact months) in UTC
    utc = ZoneInfo("UTC")
    feb_half = _exact_calendar_months(
        datetime(2026, 2, 1, 0, 0, tzinfo=UTC),
        datetime(2026, 2, 15, 0, 0, tzinfo=UTC),
        utc,
    )
    assert feb_half == Decimal("0.5")

    # Partial leap Feb (14.5 / 29 = 0.5) & cross-year Dec->Jan partial window
    leap_half = _exact_calendar_months(
        datetime(2028, 2, 1, 0, 0, tzinfo=UTC),
        datetime(2028, 2, 15, 12, 0, tzinfo=UTC),
        utc,
    )
    assert leap_half == Decimal("0.5")
    cross_year = _exact_calendar_months(
        datetime(2026, 12, 16, 0, 0, tzinfo=UTC),
        datetime(2027, 1, 16, 0, 0, tzinfo=UTC),
        utc,
    )
    assert cross_year == Decimal("1")
    cross_partial = _exact_calendar_months(
        datetime(2026, 12, 20, 0, 0, tzinfo=UTC),
        datetime(2027, 1, 10, 0, 0, tzinfo=UTC),
        utc,
    )
    assert Decimal("0.60") < cross_partial < Decimal("0.75")

    # _extract_provenance_meta branches: JSON string, rule_revision nested & flat, truncation
    lbl1, ex1 = _extract_provenance_meta(
        "rule_revision",
        "r-ext",
        json.dumps({"rule_spec": {"rule_slug": "slug_a"}, "markdown_doc": "x" * 300}),
    )
    assert lbl1 == "slug_a" and ex1.endswith("...") and len(ex1) == 240
    lbl2, ex2 = _extract_provenance_meta("rule_revision", "r-ext", {"rule_slug": "slug_b"})
    assert lbl2 == "slug_b" and ex2 == ""
    lbl3, ex3 = _extract_provenance_meta("custom_entity", "ext-9", {"sanitized_text": "hello"})
    assert lbl3 == "ext-9" and ex3 == "hello"


def test_workbench_rbac_loaders_pbkdf2_rate_limiter_and_fail_closed_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # PBKDF2-HMAC-SHA256 verification + empty credential returning False
    salt_hex = "00112233445566778899aabbccddeeff"
    dk = hashlib.pbkdf2_hmac("sha256", b"StrongPass!99", bytes.fromhex(salt_hex), 1000).hex()
    cred_pbkdf2 = _OperatorCredential(
        username="ops_a",
        role="SDM_ADMIN",
        password_pbkdf2=f"pbkdf2_sha256$1000${salt_hex}${dk}",
    )
    assert _verify_operator_password(cred_pbkdf2, "StrongPass!99")
    assert not _verify_operator_password(cred_pbkdf2, "WrongPass")
    assert not _verify_operator_password(
        _OperatorCredential(username="bad", role="AUDITOR", password_pbkdf2="malformed"),
        "x",
    )
    assert not _verify_operator_password(_OperatorCredential(username="empty", role="AUDITOR"), "x")

    # Env loading + validation errors
    monkeypatch.setenv(
        "GRAPHLODE_WORKBENCH_OPERATORS_JSON",
        json.dumps([{"username": "aud1", "password": "pw1", "role": "AUDITOR"}]),
    )
    monkeypatch.setenv("GRAPHLODE_WORKBENCH_ADMIN_PASSWORD", "adminpw!")
    monkeypatch.setenv("GRAPHLODE_WORKBENCH_ADMIN_USERNAME", "root_sdm")
    ops = _load_workbench_operators()
    assert set(ops) == {"aud1", "root_sdm"}
    assert ops["aud1"].role == "AUDITOR" and ops["root_sdm"].role == "SDM_ADMIN"

    monkeypatch.setenv("GRAPHLODE_WORKBENCH_OPERATORS_JSON", json.dumps({"not": "a list"}))
    with pytest.raises(ValueError, match="must be a JSON array"):
        _load_workbench_operators()
    monkeypatch.delenv("GRAPHLODE_WORKBENCH_OPERATORS_JSON", raising=False)
    monkeypatch.delenv("GRAPHLODE_WORKBENCH_ADMIN_PASSWORD", raising=False)

    with pytest.raises(ValueError, match="must be a JSON object"):
        _load_workbench_operators(["bad"])  # type: ignore[list-item]
    with pytest.raises(ValueError, match="Invalid Workbench operator username"):
        _load_workbench_operators([{"username": "bad\nuser", "password": "p"}])
    with pytest.raises(ValueError, match="Invalid Workbench operator role"):
        _load_workbench_operators([{"username": "u1", "password": "p", "role": "SUPERUSER"}])
    with pytest.raises(ValueError, match="must configure password"):
        _load_workbench_operators([{"username": "u1", "role": "AUDITOR"}])

    # Sliding-window rate limiter expiry & eviction
    lim = _LoginRateLimiter(max_attempts=2, window_seconds=1)
    assert lim.check_retry_after("10.0.0.1") is None
    lim.record_failure("10.0.0.1")
    lim.record_failure("10.0.0.1")
    assert (lim.check_retry_after("10.0.0.1") or 0) >= 1
    # Backdate queue entries to simulate expiry
    lim._failures["10.0.0.1"][0] -= 5.0
    lim._failures["10.0.0.1"][1] -= 5.0
    assert lim.check_retry_after("10.0.0.1") is None
    lim.clear("10.0.0.1")

    # _DbRevokedSessionStore fails closed when pool raises
    broken_pool = MagicMock()
    broken_pool.connection.side_effect = RuntimeError("db down")
    store = _DbRevokedSessionStore(broken_pool)
    assert store.min_valid_issued_us() > 0
    assert store.is_revoked_or_watermarked("a" * 32, 1) is True


def test_egm_planners_backtracks_hybrid_cascade_and_goldfish_critic() -> None:
    assert escape_untrusted_evidence("a\x00<b>&c\r\nd", max_chars=20) == "a&lt;b&gt;&amp;c\nd"
    assert _parse_agtype_dict('{"k": 1}::vertex') == {"k": 1}
    assert _parse_agtype_dict("[1, 2]") == {}

    clause_uid = uuid.uuid4()
    waiver_uid = uuid.uuid4()
    cl_ex = GroundedEntityRecord(
        entity_uid=clause_uid,
        entity_type="contract_clause",
        external_entity_ref="CL-1",
        payload={
            "clause_category": "scope_exclusion",
            "sanitized_text": "Firewall migration is excluded out of scope.",
        },
        in_service_window=True,
        author_is_internal_staff=None,
        clause_role="BILLABLE_VARIATION",
    )
    wav_bad = GroundedEntityRecord(
        entity_uid=waiver_uid,
        entity_type="chatter_promise",
        external_entity_ref="MSG-1",
        payload={"sanitized_text": "We will waive this once."},
        in_service_window=True,
        author_is_internal_staff=False,
    )
    snap = _make_snapshot(
        archetype="TM",
        clauses=(cl_ex,),
        waivers=(wav_bad,),
        realization_routing={"engagement:salaried": "INTERCEPTED_SALARIED_HOURS"},
        skill_tags=("engagement:salaried",),
    )
    planner = DeterministicRulePlanner()
    dummy_prop = ElephantProposal(
        sink_legs=[
            ProposedSinkLegSpec(bucket="VARIATION_DRAFT_OR_APPROVED", hours=Decimal("2.00"))
        ],
        note_body_md="draft",
    )

    # 1. GL004 active_waiver_supersedes_billing backtrack -> QBR_GOODWILL_LEDGER
    p_gl4 = planner.propose_settlement(
        snapshot=snap,
        attempt_index=1,
        prior_failures=[
            PriorAttemptFailure(
                attempt_index=0,
                proposal=dummy_prop,
                gl_code="GL004",
                detail={
                    "context": {
                        "reason": "active_waiver_supersedes_billing",
                        "waiver_entity_uid": str(waiver_uid),
                    }
                },
            )
        ],
    )
    assert p_gl4.sink_legs[0].bucket == "QBR_GOODWILL_LEDGER"
    assert p_gl4.sink_legs[0].provenance_entity_uid == waiver_uid

    # 2. GL005 clause_role_mismatch backtrack -> BILLABLE_VARIATION + salaried realization routing
    p_gl5 = planner.propose_settlement(
        snapshot=snap,
        attempt_index=1,
        prior_failures=[
            PriorAttemptFailure(
                attempt_index=0,
                proposal=dummy_prop,
                gl_code="GL005",
                detail={
                    "context": {
                        "reason": "clause_role_mismatch",
                        "billable_variation_clause_uids": [str(clause_uid)],
                    }
                },
            )
        ],
    )
    assert p_gl5.sink_legs[0].bucket == "VARIATION_DRAFT_OR_APPROVED"
    assert p_gl5.sink_legs[0].realization_class == "INTERCEPTED_SALARIED_HOURS"

    # 3. GL010 REQUIRE_BUCKET & FORBID_BUCKET backtracks
    p_gl10_req = planner.propose_settlement(
        snapshot=snap,
        attempt_index=1,
        prior_failures=[
            PriorAttemptFailure(
                attempt_index=0,
                proposal=dummy_prop,
                gl_code="GL010",
                detail={
                    "context": {
                        "sop_rule_code": "SOP-1",
                        "effect": "REQUIRE_BUCKET",
                        "effect_params": {"required_bucket": "COVERED_AYCE_DELIVERY"},
                    }
                },
            )
        ],
    )
    assert p_gl10_req.sink_legs[0].bucket == "COVERED_AYCE_DELIVERY"

    snap_blk = _make_snapshot(archetype="PREPAID_BLOCK")
    p_gl10_forbid = planner.propose_settlement(
        snapshot=snap_blk,
        attempt_index=1,
        prior_failures=[
            PriorAttemptFailure(
                attempt_index=0,
                proposal=dummy_prop,
                gl_code="GL010",
                detail={
                    "context": {
                        "sop_rule_code": "SOP-2",
                        "effect": "FORBID_BUCKET",
                        "bucket": "VARIATION_DRAFT_OR_APPROVED",
                    }
                },
            )
        ],
    )
    assert p_gl10_forbid.sink_legs[0].bucket == "PREPAID_BLOCK_BURNDOWN"

    # 4. HybridCascadingPlanner: no vllm, deterministic rule hit, vllm success, and vllm brownout
    assert HybridCascadingPlanner(vllm_planner=None).propose_settlement(
        snapshot=snap, attempt_index=0, prior_failures=[]
    )
    rule_uid = uuid.uuid4()
    rule_rec = GroundedRuleRecord(
        entity_uid=rule_uid,
        rule_spec=CandidateRuleSpec(
            rule_slug="p3_cov",
            target_bucket="COVERED_AYCE_DELIVERY",
            priority_levels=["P3"],
            markdown_doc="Always cover P3.",
        ),
        guards=DeclarativeRuleGuards(agreement_archetypes=["AYCE"]),
        specificity=1,
    )
    snap_with_rule = _make_snapshot(active_rules=(rule_rec,))
    mock_vllm_planner = MagicMock()
    hyb = HybridCascadingPlanner(vllm_planner=mock_vllm_planner)
    p_fast = hyb.propose_settlement(snapshot=snap_with_rule, attempt_index=0, prior_failures=[])
    assert p_fast.matched_rule_entity_uid == rule_uid
    mock_vllm_planner.propose_settlement.assert_not_called()

    mock_vllm_planner.propose_settlement.return_value = dummy_prop
    assert hyb.propose_settlement(snapshot=snap, attempt_index=0, prior_failures=[]) == dummy_prop
    mock_vllm_planner.propose_settlement.side_effect = VllmTransportError("gpu timeout")
    p_brown = hyb.propose_settlement(snapshot=snap, attempt_index=0, prior_failures=[])
    assert p_brown.backtrack_decision and "brownout" in p_brown.backtrack_decision

    # 5. DeterministicGoldfishCritic checks
    critic = DeterministicGoldfishCritic()
    req_gw = DryRunRequest(
        tenant_id=snap.tenant_id,
        ledger_entries=[
            LedgerEntrySpec(
                event_id=snap.event_id,
                agreement_id=snap.agreement_id,
                engineer_id="eng_u1",
                bucket="ENGINEER_CAPACITY_SOURCE",
                credit_hours=Decimal("2.00"),
            ),
            LedgerEntrySpec(
                event_id=snap.event_id,
                agreement_id=snap.agreement_id,
                engineer_id="eng_u1",
                bucket="QBR_GOODWILL_LEDGER",
                realization_class="QBR_GOODWILL_MEMO",
                debit_hours=Decimal("2.00"),
                provenance_entity_uid=clause_uid,
            ),
        ],
    )
    v_gw = critic.verify_settlement(snapshot=snap, proposal=dummy_prop, synthesized_request=req_gw)
    assert v_gw.verdict == "CHECK_REQUIRED"


def test_outbox_rotation_undo_reconcile_dismiss_worker_cli_and_sandbox_api_errors(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. LocalSpoolTransport rotation & CompositeOutboxTransport unsupported target
    spool = LocalSpoolTransport(tmp_path, max_bytes_per_file=100, max_rotated_files=2)
    tid = f"tenant_w_{uuid.uuid4().hex[:6]}"
    ev_id = uuid.uuid4()
    agr_id = uuid.uuid4()
    for i in range(4):
        item = OutboxClaimedItem(
            outbox_id=uuid.uuid4(),
            tenant_id=tid,
            event_id=ev_id,
            agreement_id=agr_id,
            tx_batch_id=None,
            rule_entity_uid=None,
            idempotency_key=f"rot-{i}",
            target_system="archive_spool",
            target_model="helpdesk.ticket",
            target_record_ref="T-1",
            subtype_xmlid="mail.mt_note",
            is_internal=True,
            recipient_partner_ids=[],
            email_to=None,
            note_body_md="Internal note body payload " + ("x" * 80),
            attempt_count=1,
            max_attempts=3,
        )
        spool.deliver(item)
    spool_dir = tmp_path / ".graphlode" / "runtime" / "outbox_spool" / tid
    assert (spool_dir / "notes.jsonl").exists()
    assert (spool_dir / "notes.1.jsonl").exists()

    # 2. _build_worker_transport config branches
    monkeypatch.delenv("GRAPHLODE_ODOO_BASE_URL", raising=False)
    assert isinstance(_build_worker_transport(tmp_path), LocalSpoolTransport)
    monkeypatch.setenv("GRAPHLODE_ODOO_BASE_URL", "https://odoo.internal.local")
    monkeypatch.setenv("GRAPHLODE_ODOO_ALLOWED_ORIGINS", "https://odoo.internal.local")
    monkeypatch.setenv("GRAPHLODE_ODOO_API_KEY", "k123")
    monkeypatch.setenv("GRAPHLODE_ODOO_PROTOCOL", "bogus")
    with pytest.raises(ValueError, match="Unsupported GRAPHLODE_ODOO_PROTOCOL"):
        _build_worker_transport(tmp_path)
    monkeypatch.setenv("GRAPHLODE_ODOO_PROTOCOL", "json2")
    assert isinstance(_build_worker_transport(tmp_path), CompositeOutboxTransport)
    monkeypatch.delenv("GRAPHLODE_ODOO_BASE_URL", raising=False)

    # 3. DB-backed UNDO_REQUESTED reconciliation, dismiss_dead_letter, worker CLI & offboard CLI
    eng_id = f"eng_w_{uuid.uuid4().hex[:6]}"
    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id, allowed_tenant_ids=[tid])

    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
        with conn.cursor() as cur:
            set_tenant(cur, tid)
            seed_tenant(cur, tenant_id=tid)
            cur.execute(
                """
                INSERT INTO graphlode.agreements (
                    agreement_id, tenant_id, external_system, external_agreement_ref, archetype,
                    valid_window, monthly_mrr, target_ehr_floor, rate_card_matrix
                ) VALUES (
                    %s, %s, 'archive_bundle', 'AGR-W', 'AYCE',
                    tstzrange('2026-01-01T00:00:00Z', '2026-12-31T23:59:59Z', '[)'),
                    5000.00, 150.00, '{"STANDARD": 220.00}'::jsonb
                );
                """,
                (agr_id, tid),
            )
            cur.execute(
                """
                INSERT INTO graphlode.work_events (
                    event_id, tenant_id, agreement_id, external_system, external_source_model,
                    external_event_ref, priority_level, service_timestamp
                ) VALUES (
                    %s, %s, %s, 'archive_bundle', 'helpdesk.ticket', 'T-W1', 'P3',
                    '2026-06-15T04:00:00Z'
                );
                """,
                (ev_id, tid, agr_id),
            )
            undo_obx = uuid.uuid4()
            dl_obx = uuid.uuid4()
            past = datetime.now(UTC) - timedelta(seconds=120)
            cur.execute(
                """
                INSERT INTO graphlode_ops.outbox_queue (
                    outbox_id, tenant_id, event_id, agreement_id, idempotency_key,
                    target_system, target_model, target_record_ref,
                    subtype_xmlid, is_internal, recipient_partner_ids, note_body_md,
                    deliver_after, status, lease_expires_at
                ) VALUES
                    (%s, %s, %s, %s, 'k-undo-req', 'archive_spool', 'helpdesk.ticket', 'T-W1',
                     'mail.mt_note', true, '{}'::bigint[], 'draft', %s, 'UNDO_REQUESTED', %s),
                    (%s, %s, %s, %s, 'k-dl-dismiss', 'archive_spool', 'helpdesk.ticket', 'T-W1',
                     'mail.mt_note', true, '{}'::bigint[], 'dead', %s, 'DEAD_LETTER', NULL);
                """,
                (undo_obx, tid, ev_id, agr_id, past, past, dl_obx, tid, ev_id, agr_id, past),
            )
        conn.commit()

    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=3)
    try:
        worker = OutboxWorker(app_dsn=db_endpoints.app_dsn, transport=spool, pool=pool)
        res = worker.drain_tenant_batch(tid, limit=10)
        assert res.dispatched_count >= 1  # retraction note delivered!

        # Verify HTTP dead_letters/{id}/dismiss + 503/500 exception handlers
        rpc_tok = "t" * 32
        app = create_sandbox_app(
            app_dsn=db_endpoints.app_dsn,
            control_dsn=db_endpoints.control_dsn,
            runtime_dir=tmp_path,
            internal_rpc_token=rpc_tok,
        )

        @app.get("/_test_lock_err")
        def _raise_lock() -> dict[str, str]:
            raise psycopg.errors.LockNotAvailable("lock busy")

        @app.get("/_test_boom")
        def _raise_boom() -> dict[str, str]:
            raise RuntimeError("secret stack trace text")

        async def _check_http() -> None:
            hdrs = {"X-Graphlode-Internal-Token": rpc_tok}
            async with app.router.lifespan_context(app):
                t = httpx.ASGITransport(app=app, raise_app_exceptions=False)
                async with httpx.AsyncClient(transport=t, base_url="http://test") as cli:
                    r_dis = await cli.post(
                        f"/rpc/v1/sandbox/outbox/dead_letters/{dl_obx}/dismiss?tenant_id={tid}",
                        headers=hdrs,
                    )
                    assert r_dis.status_code == 200
                    assert r_dis.json()["status"] == "CANCELLED_BY_UNDO"
                    r_503 = await cli.get("/_test_lock_err")
                    assert r_503.status_code == 503 and "Retry-After" in r_503.headers
                    r_500 = await cli.get("/_test_boom")
                    assert r_500.status_code == 500
                    assert "secret stack trace" not in r_500.text
                    assert "request_id" in r_500.json()

        asyncio.run(_check_http())

        # run_worker_cycle isolates failing transport per tenant
        bad_transport = MagicMock()
        bad_transport.deliver.side_effect = RuntimeError("broken")
        totals = run_worker_cycle(pool, transport=bad_transport, batch_limit=5)
        assert totals["tenants"] >= 1

        # worker_main --once & offboard_main CLI
        monkeypatch.setenv("GRAPHLODE_APP_DSN", db_endpoints.app_dsn)
        monkeypatch.setenv("GRAPHLODE_CONTROL_DSN", db_endpoints.control_dsn)
        monkeypatch.setenv("GRAPHLODE_RUNTIME_DIR", str(tmp_path))
        assert worker_main(["--once", "--poll-seconds", "1", "--batch-limit", "5"]) == 0

        skills_dir = SkillProjectionStore(runtime_dir=tmp_path).tenant_skills_dir(tid)
        skills_dir.mkdir(parents=True, exist_ok=True)
        (skills_dir / "rule.md").write_text("# skill\n", encoding="utf-8")
        traj_dir = tmp_path / ".graphlode" / "runtime" / "trajectories" / tid
        traj_dir.mkdir(parents=True, exist_ok=True)
        (traj_dir / "trace.jsonl").write_text("{}\n", encoding="utf-8")
        stage_dir = tmp_path / ".graphlode" / "runtime" / "staging_archives" / tid
        stage_dir.mkdir(parents=True, exist_ok=True)
        (stage_dir / "bundle.zip").write_bytes(b"PK")
        assert offboard_main([tid]) == 0
        assert not skills_dir.exists()
        assert not traj_dir.exists()
        assert not stage_dir.exists()
        assert not spool_dir.exists()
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


def test_v0_2_1_sop_ast_operators_ssrf_transitions_and_critic_edges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ipaddress

    # 1. TRIZ-03 generic SOP AST operators (SQL-mirrored valid + invalid branches)
    assert (
        validate_sop_condition_ast_py(
            {
                "op": "ts_diff_hours",
                "key": "last_maintenance_at",
                "max_hours": 48,
                "direction": "after",
            }
        )
        == 1
    )
    with pytest.raises(ValueError, match="requires valid key"):
        validate_sop_condition_ast_py({"op": "ts_diff_hours", "key": "bad key!", "max_hours": 1})
    with pytest.raises(ValueError, match="positive finite numeric"):
        validate_sop_condition_ast_py({"op": "ts_diff_hours", "key": "k", "max_hours": True})
    with pytest.raises(ValueError, match="Invalid ts_diff_hours direction"):
        validate_sop_condition_ast_py(
            {"op": "ts_diff_hours", "key": "k", "max_hours": 1, "direction": "sideways"}
        )

    assert (
        validate_sop_condition_ast_py(
            {"op": "field_cmp_field", "cmp": "gte", "left_key": "a", "right_key": "b"}
        )
        == 1
    )
    with pytest.raises(ValueError, match="field_cmp_field requires valid cmp"):
        validate_sop_condition_ast_py({"op": "field_cmp_field", "cmp": "approx"})
    with pytest.raises(ValueError, match="Invalid field_cmp_field left_key"):
        validate_sop_condition_ast_py(
            {"op": "field_cmp_field", "cmp": "eq", "left_key": "", "right_key": "b"}
        )

    assert (
        validate_sop_condition_ast_py(
            {"op": "array_any_match", "key": "ci_asset_refs", "values": ["fw-1", "fw-2"]}
        )
        == 1
    )
    assert (
        validate_sop_condition_ast_py(
            {
                "op": "array_any_match",
                "key": "ci_asset_refs",
                "match_mode": "prefix",
                "prefix": "fw-",
            }
        )
        == 1
    )
    with pytest.raises(ValueError, match="Invalid array_any_match key"):
        validate_sop_condition_ast_py({"op": "array_any_match", "key": "bad!", "values": ["a"]})
    with pytest.raises(ValueError, match="non-empty values array"):
        validate_sop_condition_ast_py({"op": "array_any_match", "key": "k", "values": []})

    assert (
        validate_sop_condition_ast_py(
            {"op": "coalesce_field", "keys": ["a", "b"], "value": "urgent"}
        )
        == 1
    )
    with pytest.raises(ValueError, match="non-empty keys array"):
        validate_sop_condition_ast_py({"op": "coalesce_field", "keys": [], "value": "x"})
    with pytest.raises(ValueError, match="valid key strings"):
        validate_sop_condition_ast_py({"op": "coalesce_field", "keys": ["bad!"], "value": "x"})
    with pytest.raises(ValueError, match="scalar value or values array"):
        validate_sop_condition_ast_py({"op": "coalesce_field", "keys": ["a"]})
    with pytest.raises(ValueError, match="Unsupported condition_ast operator"):
        validate_sop_condition_ast_py({"op": "eval_sql"})

    # 2. Odoo origin & IPv6 transition SSRF guards (Teredo, NAT64, 6to4, cleartext http)
    with pytest.raises(OdooOriginSecurityError, match="Missing hostname"):
        _normalize_origin_string("https://")
    with pytest.raises(OdooOriginSecurityError, match="Invalid port"):
        _normalize_origin_string("https://odoo.local:99999")
    monkeypatch.delenv("GRAPHLODE_ALLOW_INSECURE_HTTP", raising=False)
    with pytest.raises(OdooOriginSecurityError, match="Cleartext http://"):
        OdooRpcClient(
            OdooRpcConfig(
                base_url="http://odoo.internal.local",
                allowed_origins=frozenset({"http://odoo.internal.local"}),
                api_key="k",
            )
        )
    monkeypatch.setenv("GRAPHLODE_ALLOW_INSECURE_HTTP", "1")
    OdooRpcClient(
        OdooRpcConfig(
            base_url="http://odoo.internal.local",
            allowed_origins=frozenset({"http://odoo.internal.local"}),
            api_key="k",
        )
    )
    monkeypatch.delenv("GRAPHLODE_ALLOW_INSECURE_HTTP", raising=False)

    # IPv4-mapped, 6to4, Teredo, and NAT64 unwrapping
    assert _unwrap_ip_transition(ipaddress.ip_address("::ffff:127.0.0.1")) == ipaddress.ip_address(
        "127.0.0.1"
    )
    assert _unwrap_ip_transition(ipaddress.ip_address("2002:7f00:0001::1")) == ipaddress.ip_address(
        "127.0.0.1"
    )
    teredo = ipaddress.IPv6Address("2001:0000:4136:e378:8000:63bf:3fff:fdd2")
    assert len(_unwrap_all_ip_transitions(teredo)) >= 3
    assert teredo.teredo is not None and _unwrap_ip_transition(teredo) == teredo.teredo[1]
    nat64 = ipaddress.ip_address("64:ff9b::127.0.0.1")
    assert _unwrap_ip_transition(nat64) == ipaddress.ip_address("127.0.0.1")
    with pytest.raises(OdooOriginSecurityError, match="Invalid resolved IP"):
        _assert_ip_permitted("not-an-ip", host="odoo.local")
    with pytest.raises(OdooOriginSecurityError, match="DNS rebinding blocked"):
        _assert_ip_permitted("64:ff9b::127.0.0.1", host="odoo.local")
    with pytest.raises(OdooOriginSecurityError, match="Blocked special/link-local"):
        _assert_ip_permitted("169.254.169.254", host="odoo.local")

    # 3. Critic & Planner additional branches
    cl_ex = GroundedEntityRecord(
        entity_uid=uuid.uuid4(),
        entity_type="contract_clause",
        external_entity_ref="CL-EX",
        payload={
            "clause_category": "scope_exclusion",
            "sanitized_text": "Firewall migration excluded out of scope",
        },
        in_service_window=True,
        author_is_internal_staff=None,
        clause_role="BILLABLE_VARIATION",
    )
    cl_gen = GroundedEntityRecord(
        entity_uid=uuid.uuid4(),
        entity_type="contract_clause",
        external_entity_ref="CL-GEN",
        payload={"clause_category": "general_terms", "sanitized_text": "Standard terms"},
        in_service_window=True,
        author_is_internal_staff=None,
        clause_role="GENERAL_TERMS",
    )
    wav_unverified = GroundedEntityRecord(
        entity_uid=uuid.uuid4(),
        entity_type="chatter_promise",
        external_entity_ref="MSG-EXT",
        payload={"sanitized_text": "Customer requests free work"},
        in_service_window=True,
        author_is_internal_staff=False,
    )
    snap_ex = _make_snapshot(
        archetype="AYCE",
        clauses=(cl_ex, cl_gen),
        waivers=(wav_unverified,),
        skill_tags=("engagement:salaried",),
    )
    critic = DeterministicGoldfishCritic()
    prop_cov = ElephantProposal(
        sink_legs=[ProposedSinkLegSpec(bucket="COVERED_AYCE_DELIVERY", hours=Decimal("2.00"))],
        note_body_md="Firewall migration completed",
    )
    req_cov = DryRunRequest(
        tenant_id=snap_ex.tenant_id,
        ledger_entries=[
            LedgerEntrySpec(
                event_id=snap_ex.event_id,
                agreement_id=snap_ex.agreement_id,
                engineer_id="eng_u1",
                bucket="ENGINEER_CAPACITY_SOURCE",
                credit_hours=Decimal("2.00"),
            ),
            LedgerEntrySpec(
                event_id=snap_ex.event_id,
                agreement_id=snap_ex.agreement_id,
                engineer_id="eng_u1",
                bucket="COVERED_AYCE_DELIVERY",
                debit_hours=Decimal("2.00"),
            ),
        ],
    )
    v_cov = critic.verify_settlement(
        snapshot=snap_ex, proposal=prop_cov, synthesized_request=req_cov
    )
    assert v_cov.verdict in {"SUCCESS", "CHECK_REQUIRED"}

    # Wrong clause_role on VARIATION_DRAFT_OR_APPROVED -> CHECK_REQUIRED
    req_var_bad = DryRunRequest(
        tenant_id=snap_ex.tenant_id,
        ledger_entries=[
            LedgerEntrySpec(
                event_id=snap_ex.event_id,
                agreement_id=snap_ex.agreement_id,
                engineer_id="eng_u1",
                bucket="ENGINEER_CAPACITY_SOURCE",
                credit_hours=Decimal("2.00"),
            ),
            LedgerEntrySpec(
                event_id=snap_ex.event_id,
                agreement_id=snap_ex.agreement_id,
                engineer_id="eng_u1",
                bucket="VARIATION_DRAFT_OR_APPROVED",
                realization_class="HARD_EXTERNAL_CASH",
                debit_hours=Decimal("2.00"),
                provenance_entity_uid=cl_gen.entity_uid,
            ),
        ],
    )
    v_var_bad = critic.verify_settlement(
        snapshot=snap_ex, proposal=prop_cov, synthesized_request=req_var_bad
    )
    assert v_var_bad.verdict == "CHECK_REQUIRED"

    # Unverified non-staff chatter_promise on QBR_GOODWILL_LEDGER -> CHECK_REQUIRED
    req_wav_bad = DryRunRequest(
        tenant_id=snap_ex.tenant_id,
        ledger_entries=[
            LedgerEntrySpec(
                event_id=snap_ex.event_id,
                agreement_id=snap_ex.agreement_id,
                engineer_id="eng_u1",
                bucket="ENGINEER_CAPACITY_SOURCE",
                credit_hours=Decimal("2.00"),
            ),
            LedgerEntrySpec(
                event_id=snap_ex.event_id,
                agreement_id=snap_ex.agreement_id,
                engineer_id="eng_u1",
                bucket="QBR_GOODWILL_LEDGER",
                realization_class="QBR_GOODWILL_MEMO",
                debit_hours=Decimal("2.00"),
                provenance_entity_uid=wav_unverified.entity_uid,
            ),
        ],
    )
    v_wav_bad = critic.verify_settlement(
        snapshot=snap_ex, proposal=prop_cov, synthesized_request=req_wav_bad
    )
    assert v_wav_bad.verdict == "CHECK_REQUIRED"

    # TM salaried default realization_class without explicit realization_routing map
    snap_tm_sal = _make_snapshot(
        archetype="TM", clauses=(cl_ex,), skill_tags=("engagement:salaried",)
    )
    p_tm = DeterministicRulePlanner().propose_settlement(
        snapshot=snap_tm_sal, attempt_index=0, prior_failures=[]
    )
    assert p_tm.sink_legs[0].realization_class == "INTERCEPTED_SALARIED_HOURS"


def test_v0_2_1_goldfish_regressions_write_skew_chronology_currency_waiver_sop_and_scrubber(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """End-to-end Goldfish sign-off regressions: B3, M1, M2, M3, M7, M8, M9."""
    import importlib.util
    import threading

    from graphlode.db.errors import map_psycopg_error
    from graphlode.workbench.models import SopPredicateUpsertRequest
    from graphlode.workbench.service import WorkbenchService

    tid = f"tenant_gf_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_gf_{uuid.uuid4().hex[:6]}"
    agr_blk = uuid.uuid4()
    ev_early = uuid.uuid4()
    ev_late = uuid.uuid4()
    ev_var = uuid.uuid4()
    cl_uid = uuid.uuid4()
    rule_uid = uuid.uuid4()
    wav_uid = uuid.uuid4()

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id, allowed_tenant_ids=[tid])

    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=2, max_size=6)
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                set_tenant(cur, tid)
                seed_tenant(cur, tenant_id=tid)
                cur.execute(
                    """
                    INSERT INTO graphlode.agreements (
                        agreement_id, tenant_id, external_system, external_agreement_ref,
                        archetype, valid_window, monthly_mrr, target_ehr_floor,
                        prepaid_hours_cap, prepaid_reset_cadence, rate_card_matrix,
                        ruleset_status, signed_off_by, signed_off_at
                    ) VALUES (
                        %s, %s, 'archive_bundle', 'AGR-BLK',
                        'PREPAID_BLOCK',
                        tstzrange('2026-01-01T00:00:00Z', '2026-12-31T23:59:59Z', '[)'),
                        4000.00, 150.00, 10.00, 'MONTHLY',
                        '{"STANDARD": 200.00}'::jsonb,
                        'SDM_SIGNED_OFF', 'alice', now()
                    );
                    """,
                    (agr_blk, tid),
                )
                for ev_id, ref, ts in (
                    (ev_early, "T-EARLY", "2026-06-10T02:00:00Z"),
                    (ev_late, "T-LATE", "2026-06-20T02:00:00Z"),
                    (ev_var, "T-VAR", "2026-06-12T02:00:00Z"),
                ):
                    cur.execute(
                        """
                        INSERT INTO graphlode.work_events (
                            event_id, tenant_id, agreement_id, external_system,
                            external_source_model, external_event_ref, priority_level,
                            service_timestamp
                        ) VALUES (
                            %s, %s, %s, 'archive_bundle', 'helpdesk.ticket', %s, 'P3', %s
                        );
                        """,
                        (ev_id, tid, agr_blk, ref, ts),
                    )
                    cur.execute(
                        """
                        INSERT INTO graphlode.domain_entities (
                            entity_uid, tenant_id, external_system, external_entity_ref,
                            entity_type, schema_version, canonical_payload, valid_window
                        ) VALUES (
                            %s, %s, 'archive_bundle', %s, 'timesheet_entry', '1.0.0',
                            %s::jsonb, '[-infinity,infinity)'::tstzrange
                        );
                        """,
                        (
                            uuid.uuid4(),
                            tid,
                            f"ts-{ref}",
                            json.dumps(
                                {"event_id": str(ev_id), "engineer_id": eng_id, "hours": "8.00"}
                            ),
                        ),
                    )

                # Clause S3 (BILLABLE_VARIATION) + rule_revision pointing to S3
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        entity_uid, tenant_id, external_system, external_entity_ref,
                        entity_type, schema_version, clause_role, canonical_payload, valid_window
                    ) VALUES (
                        %s, %s, 'archive_bundle', 'S3', 'contract_clause', '1.0.0',
                        'BILLABLE_VARIATION', %s::jsonb,
                        tstzrange('2026-01-01T00:00:00Z', '2026-12-31T23:59:59Z', '[)')
                    );
                    """,
                    (
                        cl_uid,
                        tid,
                        json.dumps(
                            {
                                "clause_code": "S3",
                                "external_agreement_ref": "AGR-BLK",
                                "clause_category": "rate_card",
                                "sanitized_text": "Overflow variation rate",
                            }
                        ),
                    ),
                )
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        entity_uid, tenant_id, external_system, external_entity_ref,
                        entity_type, schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, %s, 'graphlode_local', 'rule_s3_overflow', 'rule_revision', '1.0.0',
                        %s::jsonb, '[-infinity,infinity)'::tstzrange
                    );
                    """,
                    (
                        rule_uid,
                        tid,
                        json.dumps(
                            {
                                "rule_spec": {
                                    "rule_slug": "rule_s3_overflow",
                                    "target_bucket": "VARIATION_DRAFT_OR_APPROVED",
                                    "provenance_entity_uid": str(cl_uid),
                                }
                            }
                        ),
                    ),
                )
                # Stamp signed_terms_sha256 AFTER inserting clauses
                cur.execute(
                    """
                    UPDATE graphlode.agreements
                       SET signed_terms_sha256 = graphlode.compute_agreement_terms_sha256(%s, %s)
                     WHERE tenant_id = %s AND agreement_id = %s;
                    """,
                    (tid, agr_blk, tid, agr_blk),
                )
            conn.commit()

        # M7: Create ALL 4 TRIZ-03 SOP AST operators + within_maintenance_window_hours end-to-end
        wb = WorkbenchService(pool, runtime_dir=tmp_path)
        zero_sha = "0" * 64
        ast_cases: list[dict[str, Any]] = [
            {
                "op": "ts_diff_hours",
                "key": "last_maintenance_at",
                "max_hours": 24,
                "direction": "after",
            },
            {"op": "field_cmp_field", "cmp": "gte", "left_key": "a", "right_key": "b"},
            {
                "op": "array_any_match",
                "key": "ci_asset_refs",
                "match_mode": "prefix",
                "prefix": "fw-",
            },
            {"op": "coalesce_field", "keys": ["custom_a", "custom_b"], "value": "urgent"},
            {"op": "within_maintenance_window_hours", "hours": 24, "direction": "after"},
        ]
        for idx, ast_obj in enumerate(ast_cases):
            rec = wb.upsert_sop_predicate(
                tid,
                SopPredicateUpsertRequest(
                    sop_rule_code=f"SOP-GF-{idx}",
                    source_doc_sha256=zero_sha,
                    applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                    condition_ast=ast_obj,
                    effect="FORBID_BUCKET",
                    effect_params={},
                    remediation_hint="SOP test",
                ),
            )
            assert rec.predicate.status == "DRAFT"

        # SQL field_cmp_field with omitted/null cmp MUST fail closed with GL010 (3VL guard)
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn,
            conn.cursor() as cur,
        ):
            set_tenant(cur, tid)
            with pytest.raises(psycopg.Error) as exc_cmp:
                cur.execute(
                    "SELECT graphlode.validate_sop_condition_ast(%s::jsonb);",
                    (json.dumps({"op": "field_cmp_field", "left_key": "a", "right_key": "b"}),),
                )
            mapped_cmp = map_psycopg_error(exc_cmp.value)
            assert mapped_cmp is not None and mapped_cmp.detail.code == "GL010"
            conn.rollback()

        # M1: Commit 8h prepaid on T-LATE (June 20), then try billing VARIATION on T-EARLY (June 10)
        # Because June 20 is AFTER June 10, chronological prior prepaid at June 10 is 0h (< 10h cap)
        # -> GL005 prepaid_pool_not_exhausted MUST fire!
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                set_tenant(cur, tid)
                tx_late = uuid.uuid4()
                cur.execute(
                    """
                    INSERT INTO graphlode.conservation_ledger (
                        tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id, engineer_id,
                        bucket, realization_class, debit_hours, credit_hours, economic_value,
                        provenance_entity_uid, prev_hash, row_hash
                    ) VALUES
                        (%s, %s, 0, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', NULL, 0.00, 8.00, 0.00,
                         NULL, repeat('0', 64), repeat('0', 64)),
                        (%s, %s, 0, %s, %s, %s, 'PREPAID_BLOCK_BURNDOWN', NULL, 8.00, 0.00, 0.00,
                         NULL, repeat('0', 64), repeat('0', 64));
                    """,
                    (
                        tx_late,
                        tid,
                        ev_late,
                        agr_blk,
                        eng_id,
                        tx_late,
                        tid,
                        ev_late,
                        agr_blk,
                        eng_id,
                    ),
                )
            conn.commit()

        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn,
            conn.cursor() as cur,
        ):
            set_tenant(cur, tid)
            tx_early = uuid.uuid4()
            with pytest.raises(psycopg.Error) as exc_m1:
                cur.execute(
                    """
                    INSERT INTO graphlode.conservation_ledger (
                        tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id, engineer_id,
                        bucket, realization_class, debit_hours, credit_hours, economic_value,
                        provenance_entity_uid, prev_hash, row_hash
                    ) VALUES
                        (%s, %s, 0, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', NULL,
                         0.00, 2.00, 0.00, NULL, repeat('0', 64), repeat('0', 64)),
                        (%s, %s, 0, %s, %s, %s, 'VARIATION_DRAFT_OR_APPROVED',
                         'HARD_EXTERNAL_CASH', 2.00, 0.00, 400.00, %s,
                         repeat('0', 64), repeat('0', 64));
                    """,
                    (
                        tx_early,
                        tid,
                        ev_early,
                        agr_blk,
                        eng_id,
                        tx_early,
                        tid,
                        ev_early,
                        agr_blk,
                        eng_id,
                        cl_uid,
                    ),
                )
                conn.commit()
            mapped_m1 = map_psycopg_error(exc_m1.value)
            assert mapped_m1 is not None and mapped_m1.detail.code == "GL005"
            conn.rollback()

        # B3: Concurrent commit write-skew test: two threads each try to commit 2h prepaid
        # against 10h cap when 8h is already committed -> EXACTLY 1 commits, 1 gets GL006!
        barrier = threading.Barrier(2)
        outcomes: list[str] = []
        outcomes_lock = threading.Lock()

        def _worker_commit(ev_target: uuid.UUID) -> None:
            with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as tconn:
                try:
                    with tconn.cursor() as tcur:
                        set_tenant(tcur, tid)
                        tx_c = uuid.uuid4()
                        tcur.execute(
                            """
                            INSERT INTO graphlode.conservation_ledger (
                                tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                                engineer_id, bucket, realization_class, debit_hours, credit_hours,
                                economic_value, provenance_entity_uid, prev_hash, row_hash
                            ) VALUES
                                (%s, %s, 0, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', NULL,
                                 0.00, 2.00, 0.00, NULL, repeat('0', 64), repeat('0', 64)),
                                (%s, %s, 0, %s, %s, %s, 'PREPAID_BLOCK_BURNDOWN', NULL,
                                 2.00, 0.00, 0.00, NULL, repeat('0', 64), repeat('0', 64));
                            """,
                            (
                                tx_c,
                                tid,
                                ev_target,
                                agr_blk,
                                eng_id,
                                tx_c,
                                tid,
                                ev_target,
                                agr_blk,
                                eng_id,
                            ),
                        )
                    barrier.wait(timeout=5.0)
                    tconn.commit()
                    with outcomes_lock:
                        outcomes.append("OK")
                except psycopg.Error as exc:
                    tconn.rollback()
                    mapped = map_psycopg_error(exc)
                    with outcomes_lock:
                        outcomes.append(mapped.detail.code if mapped else f"PG:{exc.sqlstate}")

        th1 = threading.Thread(target=_worker_commit, args=(ev_early,))
        th2 = threading.Thread(target=_worker_commit, args=(ev_var,))
        th1.start()
        th2.start()
        th1.join(timeout=10.0)
        th2.join(timeout=10.0)
        assert sorted(outcomes) == ["GL006", "OK"], f"Write-skew detected: {outcomes}"

        # M3: Active waiver with waived_clause_ref='S3' blocks variation citing rule_revision -> S3
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        entity_uid, tenant_id, external_system, external_entity_ref,
                        entity_type, schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, %s, 'archive_bundle', 'WAV-S3', 'waiver', '1.0.0',
                        %s::jsonb,
                        tstzrange('2026-06-01T00:00:00Z', '2026-06-30T23:59:59Z', '[)')
                    );
                    """,
                    (
                        wav_uid,
                        tid,
                        json.dumps(
                            {
                                "external_agreement_ref": "AGR-BLK",
                                "waived_clause_ref": "S3",
                                "author_is_internal_staff": True,
                                "sanitized_text": "Waived clause S3 for June",
                            }
                        ),
                    ),
                )
            conn.commit()

        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn,
            conn.cursor() as cur,
        ):
            set_tenant(cur, tid)
            tx_m3 = uuid.uuid4()
            with pytest.raises(psycopg.Error) as exc_m3:
                cur.execute(
                    """
                    INSERT INTO graphlode.conservation_ledger (
                        tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id, engineer_id,
                        bucket, realization_class, debit_hours, credit_hours, economic_value,
                        provenance_entity_uid, prev_hash, row_hash
                    ) VALUES
                        (%s, %s, 0, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', NULL,
                         0.00, 1.00, 0.00, NULL, repeat('0', 64), repeat('0', 64)),
                        (%s, %s, 0, %s, %s, %s, 'VARIATION_DRAFT_OR_APPROVED',
                         'HARD_EXTERNAL_CASH', 1.00, 0.00, 200.00, %s,
                         repeat('0', 64), repeat('0', 64));
                    """,
                    (
                        tx_m3,
                        tid,
                        ev_var,
                        agr_blk,
                        eng_id,
                        tx_m3,
                        tid,
                        ev_var,
                        agr_blk,
                        eng_id,
                        rule_uid,
                    ),
                )
                conn.commit()
            mapped_m3 = map_psycopg_error(exc_m3.value)
            assert mapped_m3 is not None and mapped_m3.detail.code == "GL004"
            conn.rollback()

        # M2: Mutating tenants.currency_code refreshes current_terms_sha256 -> triggers GL002
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    "UPDATE graphlode.tenants SET currency_code = 'NZD' WHERE tenant_id = %s;",
                    (tid,),
                )
                cur.execute(
                    """
                    SELECT signed_terms_sha256 <> current_terms_sha256
                      FROM graphlode.agreements
                     WHERE tenant_id = %s AND agreement_id = %s;
                    """,
                    (tid, agr_blk),
                )
                assert cur.fetchone() == (True,)
            conn.commit()

        # M8: Admin HTTP offboard enforces confirm_tenant_id & purges all runtime dirs
        rpc_tok = "z" * 32
        app = create_sandbox_app(
            app_dsn=db_endpoints.app_dsn,
            control_dsn=db_endpoints.control_dsn,
            runtime_dir=tmp_path,
            internal_rpc_token=rpc_tok,
        )
        traj_dir = tmp_path / ".graphlode" / "runtime" / "trajectories" / tid
        traj_dir.mkdir(parents=True, exist_ok=True)
        (traj_dir / "t.jsonl").write_text("{}\n", encoding="utf-8")

        async def _check_offboard() -> None:
            hdrs = {"X-Graphlode-Internal-Token": rpc_tok}
            async with app.router.lifespan_context(app):
                t = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=t, base_url="http://test") as cli:
                    r_bad = await cli.post(
                        f"/rpc/v1/admin/tenants/{tid}/offboard",
                        headers=hdrs,
                        json={"confirm_tenant_id": "wrong_tid"},
                    )
                    assert r_bad.status_code == 400
                    r_ok = await cli.post(
                        f"/rpc/v1/admin/tenants/{tid}/offboard",
                        headers=hdrs,
                        json={"confirm_tenant_id": tid, "actor": "alice"},
                    )
                    assert r_ok.status_code == 200 and r_ok.json()["offboarded"] is True

        asyncio.run(_check_offboard())
        assert not traj_dir.exists()

        # M9: Scrubber _scrub_rate_schedule preserves salaried rates & scrubs PII in matrix/tier
        spec = importlib.util.spec_from_file_location(
            "graphlode_scrub_mod",
            Path(__file__).resolve().parents[2] / "scripts" / "graphlode_scrub.py",
        )
        assert spec is not None and spec.loader is not None
        scrub_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(scrub_mod)
        scrubber = scrub_mod._JumpBoxScrubber(b"s" * 32)
        scrubber._add_alias("Jane Doe", "PERSON_01")
        scrubber._add_alias("Acme Corp", "ORG_01")
        scrubber._rebuild_compiled_aliases()
        out_rs = scrubber._scrub_rate_schedule(
            [
                {
                    "effective_from": "2026-01-01",
                    "salaried_hourly_rate": "110.00",
                    "salaried_rate": "95.50",
                    "multiplier": float("nan"),
                    "rate_tier": "Jane Doe Tier",
                    "rate_card_matrix": {
                        "STANDARD": "220.00",
                        "Acme Corp": "Jane Doe alice@acme.com 0412 345 678",
                    },
                },
                {
                    "rate_tier": ["Jane Doe", "alice@acme.com"],
                    "rate_card_matrix": "Jane Doe alice@acme.com",
                },
            ]
        )
        assert out_rs[0]["salaried_hourly_rate"] == "110.00"
        assert out_rs[0]["salaried_rate"] == "95.50"
        assert str(out_rs[0]["multiplier"]) != "nan"
        dumped_rs = json.dumps(out_rs)
        for canary in ("Jane Doe", "Acme Corp", "alice@acme.com", "0412 345 678"):
            assert canary not in dumped_rs, f"Leaked {canary!r} in {dumped_rs}"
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
