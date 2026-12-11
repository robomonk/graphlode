"""Zero-SSH onboarding, clause-override, GL002 sign-off, batch triage & spike/undo coordinator."""

from __future__ import annotations

import json
import math
import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from graphlode.adapters.embeddings import EmbeddingProvider
from graphlode.adapters.ingestion import (
    IngestionCoordinator,
    compute_clause_terms_sha256,
)
from graphlode.adapters.models import (
    AgreementArchetype,
    CanonicalContractClause,
    CanonicalIngestionBundle,
    IngestionDiagnostic,
    StudioMappingSpec,
    StudioMappingUpsertRequest,
    StudioMappingUpsertResponse,
)
from graphlode.adapters.msa_parser import BilingualMsaParser
from graphlode.db.errors import GraphlodeConstraintError, map_psycopg_error
from graphlode.runtime.api import list_triage_queue, resolve_triage_item
from graphlode.runtime.egm_loop import (
    CriticBackend,
    DeterministicGoldfishCritic,
    DeterministicRulePlanner,
    EgmRuntimeEngine,
    PlannerBackend,
    VllmElephantPlanner,
    VllmGoldfishCritic,
)
from graphlode.runtime.fast_cards import FastCardService
from graphlode.runtime.models import (
    RunbookBatchUpsertRequest,
    RunbookBatchUpsertResponse,
    RunbookUpsertSpec,
    TriageQueueStatus,
    TriageResolveRequest,
    TriageResolveResponse,
)
from graphlode.runtime.vllm_client import VllmInferenceClient, VllmOriginSecurityError
from graphlode.sandbox.engine import ConnectionCheckoutPool, SandboxEngine
from graphlode.sandbox.models import OutboxDrainResponse, UndoRequest, UndoResponse
from graphlode.sandbox.outbox import (
    LocalSpoolTransport,
    OutboxTransport,
    OutboxWorker,
    validate_tenant_slug,
)
from graphlode.sandbox.probe import BehavioralProbeRunner
from graphlode.sandbox.skill_store import SkillProjectionStore, parse_rule_from_domain_payload
from graphlode.sandbox.trajectory import TrajectorySink
from graphlode.sandbox.undo import RuleUndoOrchestrator
from graphlode.workbench.models import (
    AgreementSignOffRequest,
    AgreementSignOffResponse,
    AgreementTermsUpdateRequest,
    AgreementTermsUpdateResponse,
    BatchTriageResolveItemResult,
    BatchTriageResolveRequest,
    BatchTriageResolveResponse,
    ContractRiderUploadRequest,
    ContractRiderUploadResponse,
    DiagnosticDismissRequest,
    DiagnosticDismissResponse,
    OnboardingAgreementSummary,
    OnboardingClauseSummary,
    OnboardingRunbookSummary,
    OnboardingStateResponse,
    OnboardingWaiverSummary,
    TenantDirectoryItem,
    TenantDirectoryResponse,
    TriageWorkbenchStateResponse,
    UndoableRuleSummary,
    VolumeSpikeStatus,
    WorkbenchUndoRequest,
)


def _decode_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        loaded = json.loads(raw)
        if isinstance(loaded, dict):
            return loaded
    return {}


class WorkbenchService:
    """Coordinates Zero-SSH Screen B onboarding, Screen C batch triage, spike guard & 60s undo."""

    def __init__(
        self,
        pool: ConnectionCheckoutPool | Callable[[], ConnectionCheckoutPool],
        *,
        runtime_dir: Path,
        trajectory_sink: TrajectorySink | None = None,
        skill_store: SkillProjectionStore | None = None,
        default_grace_seconds: int = 60,
        outbox_transport: OutboxTransport | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        vllm_client: VllmInferenceClient | None = None,
        max_undo_window_seconds: int | None = None,
    ) -> None:
        self._pool = pool
        self._runtime_dir = runtime_dir
        self._trajectory_sink = trajectory_sink or TrajectorySink(runtime_dir=runtime_dir)
        self._skill_store = skill_store or SkillProjectionStore(runtime_dir=runtime_dir)
        self._default_grace_seconds = default_grace_seconds
        self._outbox_transport = outbox_transport or LocalSpoolTransport(runtime_dir=runtime_dir)
        self._embedding_provider = embedding_provider
        self._vllm_client = vllm_client
        self._max_undo_window_seconds = max_undo_window_seconds
        self._msa_parser = BilingualMsaParser()
        self._svc_lock = threading.Lock()
        self._svc_cache: dict[
            int,
            tuple[
                IngestionCoordinator,
                SandboxEngine,
                RuleUndoOrchestrator,
                FastCardService,
                EgmRuntimeEngine,
            ],
        ] = {}

    def _get_pool(self) -> ConnectionCheckoutPool:
        return self._pool() if callable(self._pool) else self._pool

    def _get_components(
        self,
    ) -> tuple[
        ConnectionCheckoutPool,
        IngestionCoordinator,
        SandboxEngine,
        RuleUndoOrchestrator,
        FastCardService,
        EgmRuntimeEngine,
    ]:
        p_inst = self._get_pool()
        pid = id(p_inst)
        with self._svc_lock:
            cached = self._svc_cache.get(pid)
            if cached is None:
                coord = IngestionCoordinator(
                    p_inst,
                    embedding_provider=self._embedding_provider,
                )
                sbx = SandboxEngine(
                    pool=p_inst,
                    trajectory_sink=self._trajectory_sink,
                    default_grace_seconds=self._default_grace_seconds,
                    require_timesheets_on_commit=True,
                    forbid_commit_domain_entities=True,
                )
                prb = BehavioralProbeRunner(pool=p_inst)
                orc = RuleUndoOrchestrator(
                    pool=p_inst,
                    probe_runner=prb,
                    skill_store=self._skill_store,
                    max_undo_window_seconds=self._max_undo_window_seconds,
                )
                fc_svc = FastCardService(
                    p_inst,
                    embedding_provider=self._embedding_provider,
                    ingestion_coordinator=coord,
                )
                planner: PlannerBackend = (
                    VllmElephantPlanner(self._vllm_client)
                    if self._vllm_client is not None
                    else DeterministicRulePlanner()
                )
                critic: CriticBackend = (
                    VllmGoldfishCritic(self._vllm_client)
                    if self._vllm_client is not None
                    else DeterministicGoldfishCritic()
                )
                egm = EgmRuntimeEngine(
                    p_inst,
                    sandbox_engine=sbx,
                    trajectory_sink=self._trajectory_sink,
                    planner=planner,
                    critic=critic,
                    embedding_provider=self._embedding_provider,
                    fast_card_service=fc_svc,
                )
                cached = (coord, sbx, orc, fc_svc, egm)
                self._svc_cache[pid] = cached
        return (p_inst, *cached)

    def _require_tenant_row(
        self,
        tenant_id: str,
    ) -> tuple[str, str, str, str, str, list[str]]:
        tid = validate_tenant_slug(tenant_id)
        try:
            with self._get_pool().connection() as conn, conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    """
                    SELECT external_system,
                           currency_code,
                           work_calendar_code,
                           timezone_iana,
                           COALESCE(required_clearances, '{}'::text[])
                      FROM graphlode.tenants
                     WHERE tenant_id = %s;
                    """,
                    (tid,),
                )
                row = cur.fetchone()
                conn.rollback()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        if row is None:
            raise LookupError(f"Tenant {tid!r} not found")
        clearances = [str(c) for c in (row[4] or [])]
        return (
            tid,
            str(row[0]).strip(),
            str(row[1]).strip(),
            str(row[2]).strip(),
            str(row[3]).strip(),
            clearances,
        )

    def list_tenants(self) -> TenantDirectoryResponse:
        try:
            with self._get_pool().connection() as conn, conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    """
                    SELECT tenant_id,
                           external_system,
                           external_tenant_ref,
                           currency_code,
                           work_calendar_code,
                           timezone_iana,
                           created_at,
                           unsigned_agreements_count,
                           open_triage_count,
                           pending_outbox_count,
                           active_diagnostics_count
                      FROM graphlode_ops.list_tenant_directory();
                    """
                )
                rows = cur.fetchall()
                conn.rollback()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        return TenantDirectoryResponse(
            tenants=[
                TenantDirectoryItem(
                    tenant_id=str(r[0]),
                    external_system=str(r[1]),
                    external_tenant_ref=str(r[2]),
                    currency_code=str(r[3]).strip(),
                    work_calendar_code=str(r[4]),
                    timezone_iana=str(r[5]),
                    created_at=r[6],
                    unsigned_agreements_count=int(r[7]),
                    open_triage_count=int(r[8]),
                    pending_outbox_count=int(r[9]),
                    active_diagnostics_count=int(r[10]),
                )
                for r in rows
            ]
        )

    def get_onboarding_state(self, tenant_id: str) -> OnboardingStateResponse:
        t0 = time.perf_counter_ns()
        tid, _, ccy, cal_code, tz_iana, req_clearances = self._require_tenant_row(tenant_id)
        p_inst, coord, _, _, _, _ = self._get_components()

        try:
            with p_inst.connection() as conn, conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    """
                    SELECT a.agreement_id,
                           a.external_system,
                           a.external_agreement_ref,
                           a.archetype,
                           CASE
                               WHEN pg_catalog.lower_inf(a.valid_window)
                                 OR pg_catalog.lower(a.valid_window) = '-infinity'::timestamptz
                               THEN NULL
                               ELSE pg_catalog.lower(a.valid_window)
                           END AS valid_from,
                           CASE
                               WHEN pg_catalog.upper_inf(a.valid_window)
                                 OR pg_catalog.upper(a.valid_window) = 'infinity'::timestamptz
                               THEN NULL
                               ELSE pg_catalog.upper(a.valid_window)
                           END AS valid_to,
                           a.monthly_mrr,
                           a.target_ehr_floor,
                           a.prepaid_hours_cap,
                           a.rate_card_matrix,
                           a.ruleset_status,
                           a.signed_off_by,
                           a.signed_off_at,
                           (
                               SELECT COUNT(*)::int
                                 FROM graphlode.domain_entities de
                                WHERE de.tenant_id = a.tenant_id
                                  AND de.entity_type = 'contract_clause'
                                  AND de.tx_superseded_at IS NULL
                                  AND de.canonical_payload->>'external_agreement_ref'
                                      = a.external_agreement_ref
                           ) AS clause_count,
                           NULLIF(pg_catalog.btrim(a.signed_terms_sha256), '')
                               AS signed_terms_sha256
                      FROM graphlode.agreements a
                     WHERE a.tenant_id = %s
                     ORDER BY a.external_agreement_ref ASC, a.agreement_id ASC;
                    """,
                    (tid,),
                )
                agr_rows = cur.fetchall()

                cur.execute(
                    """
                    SELECT entity_uid,
                           COALESCE(external_entity_ref, ''),
                           entity_type,
                           canonical_payload,
                           valid_window::text
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s
                       AND tx_superseded_at IS NULL
                       AND entity_type IN (
                           'contract_clause',
                           'waiver',
                           'chatter_promise',
                           'x_studio_mapping',
                           'runbook'
                       )
                     ORDER BY entity_type ASC, external_entity_ref ASC, tx_recorded_at ASC;
                    """,
                    (tid,),
                )
                ent_rows = cur.fetchall()
                conn.rollback()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        diagnostics = coord.load_active_diagnostics(tid)

        agreements: list[OnboardingAgreementSummary] = []
        for a_row in agr_rows:
            rc_raw = _decode_json_dict(a_row[9])
            rc_matrix = {str(k): Decimal(str(v)) for k, v in rc_raw.items()}
            agreements.append(
                OnboardingAgreementSummary(
                    agreement_id=a_row[0] if isinstance(a_row[0], UUID) else UUID(str(a_row[0])),
                    external_system=str(a_row[1]),
                    external_agreement_ref=str(a_row[2]),
                    archetype=cast(AgreementArchetype, str(a_row[3])),
                    valid_from=a_row[4],
                    valid_to=a_row[5],
                    monthly_mrr=Decimal(str(a_row[6])),
                    target_ehr_floor=Decimal(str(a_row[7])),
                    prepaid_hours_cap=Decimal(str(a_row[8])),
                    rate_card_matrix=rc_matrix,
                    ruleset_status=cast(
                        Literal["DRAFT_UNVERIFIED", "SDM_SIGNED_OFF"],
                        str(a_row[10]),
                    ),
                    signed_off_by=str(a_row[11]) if a_row[11] is not None else None,
                    signed_off_at=a_row[12],
                    signed_terms_sha256=str(a_row[14]) if a_row[14] is not None else None,
                    clause_count=int(a_row[13]),
                )
            )

        clauses: list[OnboardingClauseSummary] = []
        waivers: list[OnboardingWaiverSummary] = []
        studio_mappings: list[StudioMappingSpec] = []
        runbooks: list[OnboardingRunbookSummary] = []

        for e_row in ent_rows:
            e_uid = e_row[0] if isinstance(e_row[0], UUID) else UUID(str(e_row[0]))
            ext_ref = str(e_row[1])
            etype = str(e_row[2])
            payload = _decode_json_dict(e_row[3])
            v_win = str(e_row[4])

            if etype == "contract_clause":
                ro_raw = payload.get("rate_overrides")
                ro_map = (
                    {str(k): Decimal(str(v)) for k, v in ro_raw.items()}
                    if isinstance(ro_raw, dict)
                    else {}
                )
                clauses.append(
                    OnboardingClauseSummary(
                        entity_uid=e_uid,
                        external_entity_ref=ext_ref,
                        external_agreement_ref=(
                            str(payload["external_agreement_ref"])
                            if payload.get("external_agreement_ref") is not None
                            else None
                        ),
                        clause_code=str(payload.get("clause_code", ext_ref)),
                        clause_category=str(payload.get("clause_category", "general")),
                        language=str(payload.get("language", "en")),
                        sanitized_text=str(payload.get("sanitized_text", "")),
                        rate_overrides=ro_map,
                        valid_window=v_win,
                    )
                )
            elif etype in {"waiver", "chatter_promise"}:
                waivers.append(
                    OnboardingWaiverSummary(
                        entity_uid=e_uid,
                        entity_type=etype,
                        external_entity_ref=ext_ref,
                        external_agreement_ref=(
                            str(payload["external_agreement_ref"])
                            if payload.get("external_agreement_ref") is not None
                            else None
                        ),
                        external_event_ref=(
                            str(payload["external_event_ref"])
                            if payload.get("external_event_ref") is not None
                            else None
                        ),
                        author_is_internal_staff=bool(
                            payload.get("author_is_internal_staff", True)
                        ),
                        sanitized_text=str(payload.get("sanitized_text", "")),
                        valid_window=v_win,
                    )
                )
            elif etype == "x_studio_mapping":
                clean_map = {
                    k: v
                    for k, v in payload.items()
                    if k in {"source_model", "field_aliases", "value_maps", "defaults"}
                }
                clean_map.setdefault("source_model", ext_ref or "helpdesk.ticket")
                studio_mappings.append(StudioMappingSpec.model_validate(clean_map))
            elif etype == "runbook":
                ci_raw = payload.get("applicable_ci_refs")
                pr_raw = payload.get("priority_levels")
                runbooks.append(
                    OnboardingRunbookSummary(
                        entity_uid=e_uid,
                        external_runbook_ref=str(payload.get("external_runbook_ref", ext_ref)),
                        title=str(payload.get("title", ext_ref)),
                        applicable_ci_refs=(
                            [str(x) for x in ci_raw] if isinstance(ci_raw, list) else []
                        ),
                        priority_levels=(
                            [str(x) for x in pr_raw] if isinstance(pr_raw, list) else []
                        ),
                        embedding_model=str(payload.get("embedding_model", "blake2b-hash-v1")),
                    )
                )

        elapsed_us = max(1, (time.perf_counter_ns() - t0) // 1000)
        return OnboardingStateResponse(
            tenant_id=tid,
            currency_code=ccy,
            work_calendar_code=cal_code,
            timezone_iana=tz_iana,
            required_clearances=req_clearances,
            agreements=agreements,
            clauses=clauses,
            waivers=waivers,
            studio_mappings=studio_mappings,
            runbooks=runbooks,
            diagnostics=diagnostics,
            latency_us=elapsed_us,
        )

    def upload_contract_rider(
        self,
        tenant_id: str,
        request: ContractRiderUploadRequest,
    ) -> ContractRiderUploadResponse:
        t0 = time.perf_counter_ns()
        tid, _, _, _, tz_iana, _ = self._require_tenant_row(tenant_id)
        p_inst, coord, _, _, _, _ = self._get_components()

        try:
            with p_inst.connection() as conn, conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    """
                    SELECT external_system,
                           external_agreement_ref,
                           CASE
                               WHEN pg_catalog.lower_inf(valid_window)
                                 OR pg_catalog.lower(valid_window) = '-infinity'::timestamptz
                               THEN NULL
                               ELSE pg_catalog.lower(valid_window)
                           END AS valid_from,
                           CASE
                               WHEN pg_catalog.upper_inf(valid_window)
                                 OR pg_catalog.upper(valid_window) = 'infinity'::timestamptz
                               THEN NULL
                               ELSE pg_catalog.upper(valid_window)
                           END AS valid_to,
                           ruleset_status,
                           COALESCE(
                               NULLIF(pg_catalog.btrim(signed_terms_sha256), ''),
                               graphlode.compute_agreement_terms_sha256(%s, agreement_id)
                           ) AS prior_sha
                      FROM graphlode.agreements
                     WHERE tenant_id = %s AND agreement_id = %s;
                    """,
                    (tid, tid, request.agreement_id),
                )
                agr_row = cur.fetchone()
                active_clause_rows: list[tuple[UUID, str, dict[str, Any], str]] = []
                if agr_row is not None:
                    cur.execute(
                        """
                        SELECT entity_uid,
                               COALESCE(external_entity_ref, ''),
                               canonical_payload,
                               graphlode.format_tstzrange_utc(valid_window)
                          FROM graphlode.domain_entities
                         WHERE tenant_id = %s
                           AND entity_type = 'contract_clause'
                           AND tx_superseded_at IS NULL
                           AND canonical_payload->>'external_agreement_ref' = %s;
                        """,
                        (tid, str(agr_row[1])),
                    )
                    for crow in cur.fetchall():
                        cuid = crow[0] if isinstance(crow[0], UUID) else UUID(str(crow[0]))
                        active_clause_rows.append(
                            (cuid, str(crow[1]), _decode_json_dict(crow[2]), str(crow[3]))
                        )
                conn.rollback()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        if agr_row is None:
            raise LookupError(f"Agreement {str(request.agreement_id)!r} not found")

        agr_ext_sys = str(agr_row[0])
        agr_ext_ref = str(agr_row[1])
        agr_valid_from: datetime = (
            agr_row[2] if agr_row[2] is not None else datetime(2026, 1, 1, tzinfo=UTC)
        )
        agr_valid_to: datetime | None = agr_row[3]
        was_signed_off = str(agr_row[4]) == "SDM_SIGNED_OFF"
        prior_signed_sha = str(agr_row[5]).strip() if agr_row[5] is not None else ""

        def _row_upstream_sha(payload_dict: dict[str, Any], win_utc: str) -> str:
            existing_ovr = payload_dict.get("overridden_upstream_sha256")
            if isinstance(existing_ovr, str) and existing_ovr.strip():
                return existing_ovr.strip()
            ro_raw = payload_dict.get("rate_overrides")
            ro_dict = ro_raw if isinstance(ro_raw, dict) else {}
            return compute_clause_terms_sha256(
                clause_code=str(payload_dict.get("clause_code", "")),
                clause_category=str(payload_dict.get("clause_category", "general")),
                language=str(payload_dict.get("language", "en")),
                sanitized_text=str(payload_dict.get("sanitized_text", "")),
                rate_overrides=ro_dict,
                valid_window_utc=win_utc,
            )

        active_by_code: dict[str, tuple[str, str]] = {}
        for _, ext_cref, c_payload, c_win_utc in active_clause_rows:
            ccode = str(c_payload.get("clause_code", ""))
            if ccode and ccode not in active_by_code:
                active_by_code[ccode] = (ext_cref, _row_upstream_sha(c_payload, c_win_utc))

        clauses_extracted = 0
        clauses_superseded = 0
        if request.raw_text.strip():
            parsed_clauses, _ = self._msa_parser.parse_text(
                raw_text=request.raw_text,
                tenant_id=tid,
                external_system=agr_ext_sys,
                external_agreement_ref=agr_ext_ref,
                attachment_ref=request.attachment_ref or f"rider:{request.rider_slug}",
                timezone_iana=tz_iana,
                default_valid_from=agr_valid_from,
                default_valid_to=agr_valid_to,
            )
            prepared: list[CanonicalContractClause] = []
            for c_obj in parsed_clauses:
                if request.override_matching_clause_codes:
                    matched_prior = active_by_code.get(c_obj.clause_code)
                    prepared.append(
                        c_obj.model_copy(
                            update={
                                "external_clause_ref": (
                                    matched_prior[0]
                                    if matched_prior is not None and matched_prior[0]
                                    else c_obj.external_clause_ref
                                ),
                                "clause_origin": "workbench_rider",
                                "rider_slug": request.rider_slug,
                                "overridden_upstream_sha256": (
                                    matched_prior[1] if matched_prior is not None else None
                                ),
                            }
                        )
                    )
                else:
                    prepared.append(
                        c_obj.model_copy(
                            update={
                                "external_clause_ref": (
                                    f"{agr_ext_ref}:rider:{request.rider_slug}"
                                    f":clause:{c_obj.clause_code}"
                                ),
                                "clause_origin": "workbench_rider",
                                "rider_slug": request.rider_slug,
                            }
                        )
                    )
            if prepared:
                bundle_sys = cast(
                    Literal["odoo_ext", "archive_bundle"],
                    agr_ext_sys if agr_ext_sys in {"odoo_ext", "archive_bundle"} else "odoo_ext",
                )
                ing_res = coord.ingest_bundle(
                    CanonicalIngestionBundle(
                        external_system=bundle_sys,
                        clauses=prepared,
                    ),
                    sync_engineers=False,
                    persist_diagnostics=False,
                    prune_absent_upstream_clauses=False,
                )
                clauses_extracted = ing_res.clauses_extracted
                clauses_superseded += ing_res.clauses_superseded

        if request.supersede_clause_uids:
            try:
                with p_inst.connection() as conn, conn.cursor() as cur:
                    cur.execute("SET LOCAL lock_timeout = '250ms';")
                    cur.execute("SET LOCAL statement_timeout = '2s';")
                    cur.execute(
                        "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                        (tid,),
                    )
                    cur.execute(
                        "SELECT pg_catalog.pg_advisory_xact_lock("
                        "pg_catalog.hashtextextended(%s, 0));",
                        (tid,),
                    )
                    cur.execute(
                        """
                        SELECT entity_uid,
                               canonical_payload,
                               graphlode.format_tstzrange_utc(valid_window)
                          FROM graphlode.domain_entities
                         WHERE tenant_id = %s
                           AND entity_type = 'contract_clause'
                           AND tx_superseded_at IS NULL
                           AND canonical_payload->>'external_agreement_ref' = %s
                           AND entity_uid = ANY(%s::uuid[])
                         FOR UPDATE;
                        """,
                        (tid, agr_ext_ref, list(request.supersede_clause_uids)),
                    )
                    to_tombstone = cur.fetchall()
                    for trow in to_tombstone:
                        t_uid = trow[0] if isinstance(trow[0], UUID) else UUID(str(trow[0]))
                        t_payload = _decode_json_dict(trow[1])
                        t_win_utc = str(trow[2])
                        t_up_sha = _row_upstream_sha(t_payload, t_win_utc)
                        cur.execute(
                            """
                            UPDATE graphlode.domain_entities
                               SET tx_superseded_at = now(),
                                   canonical_payload = canonical_payload
                                       || pg_catalog.jsonb_build_object(
                                       'superseded_by_workbench', true,
                                       'superseded_upstream_sha256', %s::text
                                   )
                             WHERE tenant_id = %s AND entity_uid = %s;
                            """,
                            (t_up_sha, tid, t_uid),
                        )
                        clauses_superseded += max(0, cur.rowcount)
                    conn.commit()
            except psycopg.Error as exc:
                mapped = map_psycopg_error(exc)
                if mapped is not None:
                    raise mapped from exc
                raise

        sign_off_demoted = False
        if was_signed_off:
            try:
                with p_inst.connection() as conn, conn.cursor() as cur:
                    cur.execute("SET LOCAL lock_timeout = '250ms';")
                    cur.execute("SET LOCAL statement_timeout = '2s';")
                    cur.execute(
                        "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                        (tid,),
                    )
                    cur.execute(
                        "SELECT pg_catalog.pg_advisory_xact_lock("
                        "pg_catalog.hashtextextended(%s, 0));",
                        (tid,),
                    )
                    cur.execute(
                        """
                        SELECT ruleset_status,
                               graphlode.compute_agreement_terms_sha256(%s, %s)
                          FROM graphlode.agreements
                         WHERE tenant_id = %s AND agreement_id = %s
                         FOR UPDATE;
                        """,
                        (tid, request.agreement_id, tid, request.agreement_id),
                    )
                    post_row = cur.fetchone()
                    if post_row is not None and str(post_row[0]) == "SDM_SIGNED_OFF":
                        post_sha = str(post_row[1]).strip() if post_row[1] is not None else ""
                        if post_sha != prior_signed_sha:
                            cur.execute(
                                """
                                UPDATE graphlode.agreements
                                   SET ruleset_status = 'DRAFT_UNVERIFIED',
                                       signed_off_by = NULL,
                                       signed_off_at = NULL,
                                       signed_terms_sha256 = NULL
                                 WHERE tenant_id = %s AND agreement_id = %s;
                                """,
                                (tid, request.agreement_id),
                            )
                            sign_off_demoted = True
                    conn.commit()
            except psycopg.Error as exc:
                mapped = map_psycopg_error(exc)
                if mapped is not None:
                    raise mapped from exc
                raise

            if sign_off_demoted:
                coord.merge_tenant_diagnostics(
                    tid,
                    [
                        IngestionDiagnostic(
                            code="agreement_sign_off_demoted",
                            message=(
                                f"Agreement {agr_ext_ref} governing clauses modified on Screen B "
                                f"rider {request.rider_slug!r}; SDM re-sign-off required."
                            ),
                            tenant_id=tid,
                            external_record_ref=agr_ext_ref,
                        )
                    ],
                )

        diagnostics_cleared = 0
        if request.clear_pdf_diagnostics:
            diagnostics_cleared = coord.clear_tenant_diagnostics(
                tid,
                attachment_ref=request.attachment_ref,
                codes=(
                    "unreadable_scanned_pdf",
                    "partial_scanned_pdf_pages",
                    "encrypted_or_corrupt_pdf",
                ),
            )

        elapsed_us = max(1, (time.perf_counter_ns() - t0) // 1000)
        return ContractRiderUploadResponse(
            tenant_id=tid,
            agreement_id=request.agreement_id,
            rider_slug=request.rider_slug,
            clauses_extracted=clauses_extracted,
            clauses_superseded=clauses_superseded,
            diagnostics_cleared=diagnostics_cleared,
            sign_off_demoted=sign_off_demoted,
            latency_us=elapsed_us,
        )

    def dismiss_diagnostics(
        self,
        tenant_id: str,
        request: DiagnosticDismissRequest,
    ) -> DiagnosticDismissResponse:
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        _, coord, _, _, _, _ = self._get_components()
        cleared = coord.clear_tenant_diagnostics(
            tid,
            attachment_ref=request.attachment_ref,
            codes=request.codes,
        )
        remaining = len(coord.load_active_diagnostics(tid))
        return DiagnosticDismissResponse(
            tenant_id=tid,
            diagnostics_cleared=cleared,
            remaining_count=remaining,
        )

    def upsert_studio_mapping(
        self,
        tenant_id: str,
        mapping: StudioMappingSpec,
    ) -> StudioMappingUpsertResponse:
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        _, coord, _, _, _, _ = self._get_components()
        return coord.upsert_studio_mapping(
            StudioMappingUpsertRequest(tenant_id=tid, mapping=mapping)
        )

    def upload_runbooks(
        self,
        tenant_id: str,
        runbooks: Sequence[RunbookUpsertSpec],
    ) -> RunbookBatchUpsertResponse:
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        _, _, _, _, fc_svc, _ = self._get_components()
        return fc_svc.upsert_runbooks(
            RunbookBatchUpsertRequest(tenant_id=tid, runbooks=list(runbooks))
        )

    def sign_off_agreement(
        self,
        tenant_id: str,
        agreement_id: UUID,
        request: AgreementSignOffRequest,
    ) -> AgreementSignOffResponse:
        t0 = time.perf_counter_ns()
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        actor = request.actor.strip()

        try:
            with self._get_pool().connection() as conn, conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, 0));",
                    (tid,),
                )
                cur.execute(
                    """
                    SELECT external_agreement_ref,
                           ruleset_status,
                           signed_off_by,
                           signed_off_at,
                           NULLIF(pg_catalog.btrim(signed_terms_sha256), '')
                      FROM graphlode.agreements
                     WHERE tenant_id = %s AND agreement_id = %s
                     FOR UPDATE;
                    """,
                    (tid, agreement_id),
                )
                row = cur.fetchone()
                if row is None:
                    conn.rollback()
                    raise LookupError(f"Agreement {str(agreement_id)!r} not found")

                ext_ref = str(row[0])
                already = str(row[1]) == "SDM_SIGNED_OFF"
                if already and row[2] is not None and row[3] is not None and row[4] is not None:
                    signed_by = str(row[2])
                    signed_at: datetime = row[3]
                    signed_sha = str(row[4])
                    conn.rollback()
                else:
                    cur.execute(
                        """
                        UPDATE graphlode.agreements
                           SET ruleset_status = 'SDM_SIGNED_OFF',
                               signed_off_by = COALESCE(signed_off_by, %s),
                               signed_off_at = COALESCE(signed_off_at, now()),
                               signed_terms_sha256 =
                                   graphlode.compute_agreement_terms_sha256(%s, %s)
                         WHERE tenant_id = %s AND agreement_id = %s
                        RETURNING signed_off_by, signed_off_at, signed_terms_sha256;
                        """,
                        (actor, tid, agreement_id, tid, agreement_id),
                    )
                    upd = cur.fetchone()
                    assert upd is not None
                    signed_by = str(upd[0])
                    signed_at = upd[1]
                    signed_sha = str(upd[2]).strip() if upd[2] is not None else ""
                    conn.commit()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        if not already:
            _, coord, _, _, _, _ = self._get_components()
            coord.clear_tenant_diagnostics(
                tid,
                codes=("agreement_sign_off_demoted",),
            )

        elapsed_us = max(1, (time.perf_counter_ns() - t0) // 1000)
        return AgreementSignOffResponse(
            tenant_id=tid,
            agreement_id=agreement_id,
            external_agreement_ref=ext_ref,
            ruleset_status="SDM_SIGNED_OFF",
            already_signed_off=already,
            signed_off_by=signed_by,
            signed_off_at=signed_at,
            signed_terms_sha256=signed_sha or None,
            latency_us=elapsed_us,
        )

    def update_agreement_terms(
        self,
        tenant_id: str,
        agreement_id: UUID,
        request: AgreementTermsUpdateRequest,
    ) -> AgreementTermsUpdateResponse:
        t0 = time.perf_counter_ns()
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        p_inst, coord, _, _, _, _ = self._get_components()

        sign_off_demoted = False
        ext_ref = ""
        final_arch: AgreementArchetype = "AYCE"
        final_mrr = Decimal("0.00")
        final_ehr = Decimal("1.00")
        final_cap = Decimal("0.00")
        final_rc: dict[str, Decimal] = {}
        final_status: Literal["DRAFT_UNVERIFIED", "SDM_SIGNED_OFF"] = "DRAFT_UNVERIFIED"
        terms_changed = False
        post_sha = ""

        try:
            with p_inst.connection() as conn, conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, 0));",
                    (tid,),
                )
                cur.execute(
                    """
                    SELECT external_agreement_ref,
                           archetype,
                           monthly_mrr,
                           target_ehr_floor,
                           prepaid_hours_cap,
                           rate_card_matrix,
                           ruleset_status,
                           COALESCE(
                               NULLIF(pg_catalog.btrim(signed_terms_sha256), ''),
                               graphlode.compute_agreement_terms_sha256(%s, agreement_id)
                           ) AS prior_sha
                      FROM graphlode.agreements
                     WHERE tenant_id = %s AND agreement_id = %s
                     FOR UPDATE;
                    """,
                    (tid, tid, agreement_id),
                )
                row = cur.fetchone()
                if row is None:
                    conn.rollback()
                    raise LookupError(f"Agreement {str(agreement_id)!r} not found")

                ext_ref = str(row[0])
                cur_arch = cast(AgreementArchetype, str(row[1]))
                cur_mrr = Decimal(str(row[2])).quantize(Decimal("0.01"))
                cur_ehr = Decimal(str(row[3])).quantize(Decimal("0.01"))
                cur_cap = Decimal(str(row[4])).quantize(Decimal("0.01"))
                rc_raw = _decode_json_dict(row[5])
                cur_rc = {
                    str(k): Decimal(str(v)).quantize(Decimal("0.01")) for k, v in rc_raw.items()
                }
                was_signed_off = str(row[6]) == "SDM_SIGNED_OFF"
                prior_sha = str(row[7]).strip() if row[7] is not None else ""

                final_arch = request.archetype if request.archetype is not None else cur_arch
                final_mrr = request.monthly_mrr if request.monthly_mrr is not None else cur_mrr
                final_ehr = (
                    request.target_ehr_floor if request.target_ehr_floor is not None else cur_ehr
                )
                final_cap = (
                    request.prepaid_hours_cap if request.prepaid_hours_cap is not None else cur_cap
                )
                final_rc = (
                    dict(request.rate_card_matrix)
                    if request.rate_card_matrix is not None
                    else cur_rc
                )
                rc_json = json.dumps(
                    {k: f"{v:.2f}" for k, v in sorted(final_rc.items())},
                    sort_keys=True,
                )

                cur.execute(
                    """
                    UPDATE graphlode.agreements
                       SET archetype = %s,
                           monthly_mrr = %s::numeric,
                           target_ehr_floor = %s::numeric,
                           prepaid_hours_cap = %s::numeric,
                           rate_card_matrix = %s::jsonb
                     WHERE tenant_id = %s AND agreement_id = %s;
                    """,
                    (final_arch, final_mrr, final_ehr, final_cap, rc_json, tid, agreement_id),
                )
                cur.execute(
                    "SELECT graphlode.compute_agreement_terms_sha256(%s, %s);",
                    (tid, agreement_id),
                )
                sha_row = cur.fetchone()
                post_sha = str(sha_row[0]).strip() if sha_row and sha_row[0] is not None else ""
                terms_changed = post_sha != prior_sha
                final_status = "SDM_SIGNED_OFF" if was_signed_off else "DRAFT_UNVERIFIED"

                if was_signed_off and terms_changed:
                    cur.execute(
                        """
                        UPDATE graphlode.agreements
                           SET ruleset_status = 'DRAFT_UNVERIFIED',
                               signed_off_by = NULL,
                               signed_off_at = NULL,
                               signed_terms_sha256 = NULL
                         WHERE tenant_id = %s AND agreement_id = %s;
                        """,
                        (tid, agreement_id),
                    )
                    sign_off_demoted = True
                    final_status = "DRAFT_UNVERIFIED"
                conn.commit()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        # Post-commit diagnostic merge (safe under pool_max_size=1)
        if sign_off_demoted:
            coord.merge_tenant_diagnostics(
                tid,
                [
                    IngestionDiagnostic(
                        code="agreement_sign_off_demoted",
                        message=(
                            f"Agreement {ext_ref} commercial terms modified on Screen B; "
                            "SDM re-sign-off required."
                        ),
                        tenant_id=tid,
                        external_record_ref=ext_ref,
                    )
                ],
            )

        elapsed_us = max(1, (time.perf_counter_ns() - t0) // 1000)
        return AgreementTermsUpdateResponse(
            tenant_id=tid,
            agreement_id=agreement_id,
            external_agreement_ref=ext_ref,
            archetype=final_arch,
            monthly_mrr=final_mrr,
            target_ehr_floor=final_ehr,
            prepaid_hours_cap=final_cap,
            rate_card_matrix=final_rc,
            ruleset_status=final_status,
            terms_changed=terms_changed,
            sign_off_demoted=sign_off_demoted,
            current_terms_sha256=post_sha,
            latency_us=elapsed_us,
        )

    def get_triage_workbench_state(
        self,
        tenant_id: str,
        *,
        status: TriageQueueStatus | None = "OPEN",
        limit: int = 50,
        anchor_local_date: date | None = None,
    ) -> TriageWorkbenchStateResponse:
        t0 = time.perf_counter_ns()
        if limit < 1 or limit > 200:
            raise ValueError("limit must be between 1 and 200")
        tid, ext_sys, ccy, _, tz_iana, _ = self._require_tenant_row(tenant_id)
        tz = ZoneInfo(tz_iana)
        p_inst = self._get_pool()

        try:
            with p_inst.connection() as conn, conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    """
                    SELECT min(service_timestamp), max(service_timestamp)
                      FROM graphlode.work_events
                     WHERE tenant_id = %s;
                    """,
                    (tid,),
                )
                mm_row = cur.fetchone()
                min_ts: datetime | None = mm_row[0] if mm_row is not None else None
                max_ts: datetime | None = mm_row[1] if mm_row is not None else None

                if anchor_local_date is not None:
                    resolved_anchor = anchor_local_date
                elif ext_sys == "archive_bundle" and max_ts is not None:
                    resolved_anchor = max_ts.astimezone(tz).date()
                else:
                    resolved_anchor = datetime.now(tz).date()

                win_start_local = datetime.combine(
                    resolved_anchor - timedelta(days=14),
                    datetime.min.time(),
                    tzinfo=tz,
                )
                win_end_local = datetime.combine(
                    resolved_anchor + timedelta(days=1),
                    datetime.min.time(),
                    tzinfo=tz,
                )
                cur.execute(
                    """
                    SELECT service_timestamp
                      FROM graphlode.work_events
                     WHERE tenant_id = %s
                       AND service_timestamp >= %s
                       AND service_timestamp < %s;
                    """,
                    (tid, win_start_local.astimezone(UTC), win_end_local.astimezone(UTC)),
                )
                ev_ts_rows = cur.fetchall()

                # Reversed batch IDs from active rule_undo_receipt rows
                cur.execute(
                    """
                    SELECT canonical_payload
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s
                       AND entity_type = 'rule_undo_receipt'
                       AND tx_superseded_at IS NULL;
                    """,
                    (tid,),
                )
                reversed_batches: set[str] = set()
                for (rcpt_raw,) in cur.fetchall():
                    rcpt_p = _decode_json_dict(rcpt_raw)
                    for key in ("reversed_tx_batch_ids", "reversal_tx_batch_ids"):
                        vals = rcpt_p.get(key)
                        if isinstance(vals, list):
                            for b_val in vals:
                                reversed_batches.add(str(b_val))

                # Active undoable rule_revision rows + outbox counts + ledger batch IDs
                cur.execute(
                    """
                    SELECT de.entity_uid,
                           COALESCE(de.external_entity_ref, ''),
                           de.schema_version,
                           de.canonical_payload,
                           de.tx_recorded_at,
                           (
                               SELECT COUNT(*)::int
                                 FROM graphlode_ops.outbox_queue oq
                                WHERE oq.tenant_id = de.tenant_id
                                  AND oq.rule_entity_uid = de.entity_uid
                                  AND oq.status = 'PENDING'
                           ) AS pending_cnt,
                           (
                               SELECT COUNT(*)::int
                                 FROM graphlode_ops.outbox_queue oq
                                WHERE oq.tenant_id = de.tenant_id
                                  AND oq.rule_entity_uid = de.entity_uid
                                  AND oq.status = 'DISPATCHED'
                           ) AS dispatched_cnt,
                           (
                               SELECT extract(epoch FROM (min(oq.deliver_after) - now()))
                                 FROM graphlode_ops.outbox_queue oq
                                WHERE oq.tenant_id = de.tenant_id
                                  AND oq.rule_entity_uid = de.entity_uid
                                  AND oq.status = 'PENDING'
                           ) AS min_sec_until,
                           ARRAY(
                               SELECT DISTINCT cl.tx_batch_id::text
                                 FROM graphlode.conservation_ledger cl
                                WHERE cl.tenant_id = de.tenant_id
                                  AND (
                                      cl.provenance_entity_uid = de.entity_uid
                                      OR cl.tx_batch_id IN (
                                          SELECT oq2.tx_batch_id
                                            FROM graphlode_ops.outbox_queue oq2
                                           WHERE oq2.tenant_id = de.tenant_id
                                             AND oq2.rule_entity_uid = de.entity_uid
                                             AND oq2.tx_batch_id IS NOT NULL
                                      )
                                  )
                           ) AS batch_ids
                      FROM graphlode.domain_entities de
                     WHERE de.tenant_id = %s
                       AND de.entity_type = 'rule_revision'
                       AND de.tx_superseded_at IS NULL
                     ORDER BY de.tx_recorded_at DESC
                     LIMIT 10;
                    """,
                    (tid,),
                )
                rule_rows = cur.fetchall()

                cur.execute(
                    """
                    SELECT COUNT(*) FILTER (WHERE status = 'PENDING')::int,
                           COUNT(*) FILTER (WHERE status = 'DEAD_LETTER')::int
                      FROM graphlode_ops.outbox_queue
                     WHERE tenant_id = %s;
                    """,
                    (tid,),
                )
                obx_tot_row = cur.fetchone()
                conn.rollback()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        counts_by_day: dict[date, int] = {}
        for (ts_val,) in ev_ts_rows:
            d_loc = ts_val.astimezone(tz).date()
            counts_by_day[d_loc] = counts_by_day.get(d_loc, 0) + 1

        today_cnt = counts_by_day.get(resolved_anchor, 0)
        baseline_counts: list[int] = []
        if min_ts is not None:
            earliest_date = min_ts.astimezone(tz).date()
            start_day = max(earliest_date, resolved_anchor - timedelta(days=14))
            end_day = resolved_anchor - timedelta(days=1)
            cursor_day = start_day
            while cursor_day <= end_day:
                baseline_counts.append(counts_by_day.get(cursor_day, 0))
                cursor_day += timedelta(days=1)

        b_days = len(baseline_counts)
        if b_days > 0:
            mean_val = sum(baseline_counts) / b_days
            variance = sum((c - mean_val) ** 2 for c in baseline_counts) / b_days
            stddev_val = math.sqrt(variance)
        else:
            mean_val = 0.0
            stddev_val = 0.0

        spike_thresh = max(10, math.ceil(mean_val + (2.0 * stddev_val)))
        is_spike = bool(b_days >= 7 and today_cnt >= spike_thresh and today_cnt > mean_val)
        spike_status = VolumeSpikeStatus(
            timezone_iana=tz_iana,
            anchor_local_date=resolved_anchor.isoformat(),
            baseline_days_available=b_days,
            baseline_mean_daily=round(mean_val, 4),
            baseline_stddev_daily=round(stddev_val, 4),
            spike_threshold_count=spike_thresh,
            today_ticket_count=today_cnt,
            sla_review_paused_spike=is_spike,
        )

        undoable_rules: list[UndoableRuleSummary] = []
        for r_row in rule_rows:
            r_uid = r_row[0] if isinstance(r_row[0], UUID) else UUID(str(r_row[0]))
            r_ext_ref = str(r_row[1])
            r_schema_v = str(r_row[2])
            r_payload = _decode_json_dict(r_row[3])
            r_spec = parse_rule_from_domain_payload(
                r_payload,
                schema_version=r_schema_v,
                fallback_slug=r_ext_ref or None,
            )
            actor_str = str(r_payload.get("promoted_by") or r_payload.get("actor") or "system")
            pend_cnt = int(r_row[5] or 0)
            disp_cnt = int(r_row[6] or 0)
            min_sec_raw = r_row[7]
            min_sec: int | None = (
                max(0, math.floor(float(min_sec_raw))) if min_sec_raw is not None else None
            )
            raw_batches: list[str] = list(r_row[8] or [])
            active_batches = sum(1 for b in raw_batches if b not in reversed_batches)
            undoable_rules.append(
                UndoableRuleSummary(
                    rule_entity_uid=r_uid,
                    rule_slug=r_spec.rule_slug,
                    target_bucket=r_spec.target_bucket,
                    target_realization_class=r_spec.target_realization_class,
                    promoted_at=r_row[4],
                    actor=actor_str,
                    active_batch_count=active_batches,
                    pending_outbox_count=pend_cnt,
                    dispatched_outbox_count=disp_cnt,
                    min_seconds_until_dispatch=min_sec,
                )
            )

        # Call public list_triage_queue AFTER releasing read connection (pool_max_size=1 safe)
        tq_resp = list_triage_queue(
            p_inst,
            tenant_id=tid,
            status=status,
            queue_kind=None,
            limit=limit,
        )

        pend_total = int(obx_tot_row[0] or 0) if obx_tot_row is not None else 0
        dead_total = int(obx_tot_row[1] or 0) if obx_tot_row is not None else 0
        elapsed_us = max(1, (time.perf_counter_ns() - t0) // 1000)
        return TriageWorkbenchStateResponse(
            tenant_id=tid,
            currency_code=ccy,
            spike_status=spike_status,
            undoable_rules=undoable_rules,
            triage_items=tq_resp.items,
            pending_outbox_total=pend_total,
            dead_letter_outbox_total=dead_total,
            latency_us=elapsed_us,
        )

    def batch_resolve_triage(
        self,
        tenant_id: str,
        request: BatchTriageResolveRequest,
    ) -> BatchTriageResolveResponse:
        t0 = time.perf_counter_ns()
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        p_inst, _, sbx, orc, _, egm = self._get_components()

        results: list[BatchTriageResolveItemResult] = []
        succeeded = 0
        failed = 0

        for tr_id in request.triage_ids:
            try:
                outcome = resolve_triage_item(
                    pool=p_inst,
                    sandbox_engine=sbx,
                    orchestrator=orc,
                    egm_engine=egm,
                    triage_id=tr_id,
                    request=TriageResolveRequest(
                        tenant_id=tid,
                        action=request.action,
                        actor=request.actor.strip(),
                        notes=request.notes,
                    ),
                )
                if isinstance(outcome, TriageResolveResponse):
                    succeeded += 1
                    results.append(
                        BatchTriageResolveItemResult(
                            triage_id=tr_id,
                            http_status=200,
                            resolved_status=outcome.status,
                            already_resolved=outcome.already_resolved,
                            resolved_tx_batch_id=outcome.resolved_tx_batch_id,
                            resolved_rule_entity_uid=outcome.resolved_rule_entity_uid,
                        )
                    )
                elif isinstance(outcome, JSONResponse):
                    failed += 1
                    body_obj = json.loads(bytes(outcome.body).decode("utf-8"))
                    detail_val = (
                        str(body_obj.get("detail", body_obj))
                        if isinstance(body_obj, dict)
                        else str(body_obj)
                    )
                    results.append(
                        BatchTriageResolveItemResult(
                            triage_id=tr_id,
                            http_status=int(outcome.status_code),
                            error_detail=detail_val,
                        )
                    )
            except LookupError as exc:
                failed += 1
                results.append(
                    BatchTriageResolveItemResult(
                        triage_id=tr_id,
                        http_status=404,
                        error_detail=str(exc),
                    )
                )
            except (
                GraphlodeConstraintError,
                VllmOriginSecurityError,
                ValidationError,
                ValueError,
            ) as exc:
                failed += 1
                results.append(
                    BatchTriageResolveItemResult(
                        triage_id=tr_id,
                        http_status=400,
                        error_detail=str(exc),
                    )
                )

        elapsed_us = max(1, (time.perf_counter_ns() - t0) // 1000)
        return BatchTriageResolveResponse(
            tenant_id=tid,
            requested_count=len(request.triage_ids),
            succeeded_count=succeeded,
            failed_count=failed,
            results=results,
            latency_us=elapsed_us,
        )

    def undo_promoted_rule(
        self,
        tenant_id: str,
        rule_slug: str,
        request: WorkbenchUndoRequest,
    ) -> UndoResponse:
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        _, _, _, orc, _, _ = self._get_components()
        return orc.undo_rule(
            UndoRequest(
                tenant_id=tid,
                rule_slug=rule_slug,
                rule_entity_uid=request.rule_entity_uid,
                actor=request.actor.strip(),
                reason=request.reason,
                acting_engineer_id=request.acting_engineer_id,
            )
        )

    def drain_outbox(self, tenant_id: str, *, limit: int = 25) -> OutboxDrainResponse:
        if limit < 1 or limit > 100:
            raise ValueError("limit must be between 1 and 100")
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        worker = OutboxWorker(
            app_dsn=self._get_pool().dsn,
            transport=self._outbox_transport,
        )
        return worker.drain_tenant_batch(tid, limit=limit)
