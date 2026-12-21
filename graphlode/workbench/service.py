"""Zero-SSH onboarding, clause-override, GL002 sign-off, batch triage & spike/undo coordinator."""

from __future__ import annotations

import json
import logging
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
    ClauseRole,
    IngestionDiagnostic,
    PrepaidResetCadence,
    StudioMappingSpec,
    StudioMappingUpsertRequest,
    StudioMappingUpsertResponse,
)
from graphlode.adapters.msa_parser import BilingualMsaParser
from graphlode.brain.miner import mine_and_backtest_company_brain
from graphlode.brain.models import (
    BrainDocClassificationResponse,
    BrainHumanCorrectionRequest,
    BrainHumanCorrectionResponse,
    BrainMineAndBacktestResult,
    BrainProcessDecisionResponse,
    BrainRuleDecisionResponse,
    BrainSkillDecisionResponse,
    BrainSkillUpsertResponse,
    BrainWorkbenchStateResponse,
    DocClassificationRequest,
    ProcessDecisionRequest,
    RuleDecisionRequest,
    SkillDecisionRequest,
    SkillUpsertRequest,
)
from graphlode.brain.runtime import record_human_correction
from graphlode.brain.store import (
    export_approved_skill_markdown,
    get_brain_workbench_snapshot,
    project_brain_skill_md,
    record_doc_classification,
    record_process_decision,
    record_rule_decision,
    record_skill_decision,
    upsert_domain_skill_draft,
)
from graphlode.db.errors import GraphlodeConstraintError, map_psycopg_error
from graphlode.db.tx import LOCK_DOMAIN_METADATA, tenant_transaction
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
    SopBucket,
    SopPredicateApproveRequest,
    SopPredicateEffect,
    SopPredicateListResponse,
    SopPredicateMutationResponse,
    SopPredicateRevokeRequest,
    SopPredicateStatus,
    SopPredicateSummary,
    SopPredicateUpsertRequest,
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


def _decode_json_list(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [dict(x) for x in raw if isinstance(x, dict)]
    if isinstance(raw, str):
        loaded = json.loads(raw)
        if isinstance(loaded, list):
            return [dict(x) for x in loaded if isinstance(x, dict)]
    return []


def _sop_row_to_summary(row: tuple[Any, ...]) -> SopPredicateSummary:
    pred_id = row[0] if isinstance(row[0], UUID) else UUID(str(row[0]))
    agr_id: UUID | None = None
    if row[2] is not None:
        agr_id = row[2] if isinstance(row[2], UUID) else UUID(str(row[2]))
    return SopPredicateSummary(
        predicate_id=pred_id,
        tenant_id=str(row[1]),
        agreement_id=agr_id,
        sop_rule_code=str(row[3]),
        status=cast(SopPredicateStatus, str(row[4])),
        source_doc_sha256=str(row[5]).strip(),
        signed_doc_sha256=str(row[6]).strip() if row[6] is not None else None,
        signed_off_by=str(row[7]) if row[7] is not None else None,
        signed_off_at=row[8],
        applies_to_buckets=[cast(SopBucket, str(b)) for b in (row[9] or [])],
        condition_ast=_decode_json_dict(row[10]),
        effect=cast(SopPredicateEffect, str(row[11])),
        effect_params=_decode_json_dict(row[12]),
        remediation_hint=str(row[13]),
        created_at=row[14],
        updated_at=row[15],
    )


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

    @staticmethod
    def _demote_agreement_if_terms_changed(
        cur: psycopg.Cursor[Any],
        *,
        tenant_id: str,
        agreement_id: UUID,
        prior_sha: str,
    ) -> tuple[bool, str]:
        """Recompute agreement terms digest and demote SDM_SIGNED_OFF if it drifted."""
        cur.execute(
            """
            SELECT ruleset_status,
                   graphlode.compute_agreement_terms_sha256(%s, %s)
              FROM graphlode.agreements
             WHERE tenant_id = %s AND agreement_id = %s
             FOR UPDATE;
            """,
            (tenant_id, agreement_id, tenant_id, agreement_id),
        )
        post_row = cur.fetchone()
        if post_row is None:
            return False, ""
        post_sha = str(post_row[1]).strip() if post_row[1] is not None else ""
        if str(post_row[0]) == "SDM_SIGNED_OFF" and post_sha != prior_sha:
            cur.execute(
                """
                UPDATE graphlode.agreements
                   SET ruleset_status = 'DRAFT_UNVERIFIED',
                       signed_off_by = NULL,
                       signed_off_at = NULL,
                       signed_terms_sha256 = NULL
                 WHERE tenant_id = %s AND agreement_id = %s;
                """,
                (tenant_id, agreement_id),
            )
            return True, post_sha
        return False, post_sha

    @staticmethod
    def _probe_sop_predicate_impact_on_cur(
        cur: psycopg.Cursor[Any],
        *,
        tenant_id: str,
        agreement_id: UUID | None,
        applies_to_buckets: Sequence[str],
        condition_ast: dict[str, Any],
        effect: str,
        effect_params: dict[str, Any],
        sample_size: int = 50,
    ) -> dict[str, Any]:
        """Run a zero-residue 50-ticket SAVEPOINT probe using PostgreSQL eval_sop_condition_ast."""
        cur.execute("SAVEPOINT sp_sop_impact_probe;")
        try:
            req_bucket = str(
                effect_params.get("required_bucket") or effect_params.get("bucket") or ""
            ).strip()
            req_rc = str(
                effect_params.get("required_realization_class")
                or effect_params.get("realization_class")
                or ""
            ).strip()
            raw_cap = (
                effect_params.get("max_debit_hours")
                if effect_params.get("max_debit_hours") is not None
                else effect_params.get("max_hours")
            )
            cap_val: Decimal | None = Decimal(str(raw_cap)) if raw_cap is not None else None

            cur.execute(
                """
                WITH recent_events AS (
                    SELECT we.event_id,
                           we.agreement_id,
                           we.external_event_ref,
                           we.priority_level,
                           we.escalation_tier,
                           we.urgency_protocol,
                           we.external_source_model,
                           we.service_timestamp,
                           we.ci_asset_refs,
                           COALESCE(we.custom_fields, '{}'::jsonb) AS custom_fields,
                           a.archetype,
                           a.external_agreement_ref,
                           a.prepaid_hours_cap,
                           a.prepaid_reset_cadence,
                           a.ruleset_status,
                           SUM(cl.credit_hours - cl.debit_hours)
                               FILTER (
                                   WHERE cl.bucket = 'ENGINEER_CAPACITY_SOURCE'
                               ) AS event_net_hours
                      FROM graphlode.work_events we
                      JOIN graphlode.agreements a
                        ON a.tenant_id = we.tenant_id AND a.agreement_id = we.agreement_id
                      JOIN graphlode.conservation_ledger cl
                        ON cl.tenant_id = we.tenant_id AND cl.event_id = we.event_id
                     WHERE we.tenant_id = %s
                       AND (%s::uuid IS NULL OR we.agreement_id = %s::uuid)
                     GROUP BY we.event_id, we.agreement_id, we.external_event_ref,
                              we.priority_level, we.escalation_tier, we.urgency_protocol,
                              we.external_source_model, we.service_timestamp, we.ci_asset_refs,
                              we.custom_fields, a.archetype, a.external_agreement_ref,
                              a.prepaid_hours_cap, a.prepaid_reset_cadence, a.ruleset_status
                    HAVING SUM(cl.credit_hours - cl.debit_hours)
                               FILTER (WHERE cl.bucket = 'ENGINEER_CAPACITY_SOURCE') > 0
                     ORDER BY we.service_timestamp DESC, we.event_id DESC
                     LIMIT %s
                ),
                active_sinks AS (
                    SELECT re.event_id,
                           re.agreement_id,
                           re.external_event_ref,
                           cl.engineer_id,
                           cl.bucket,
                           cl.realization_class,
                           SUM(cl.debit_hours - cl.credit_hours) AS net_debit_hours,
                           SUM(
                               CASE
                                   WHEN cl.debit_hours > 0 THEN cl.economic_value
                                   ELSE -cl.economic_value
                               END
                           ) AS net_value,
                           (array_agg(cl.provenance_entity_uid ORDER BY cl.entry_id DESC)
                               FILTER (WHERE cl.debit_hours > 0))[1] AS latest_prov_uid,
                           re.priority_level,
                           re.escalation_tier,
                           re.urgency_protocol,
                           re.external_source_model,
                           re.service_timestamp,
                           re.ci_asset_refs,
                           re.custom_fields,
                           re.archetype,
                           re.external_agreement_ref,
                           re.prepaid_hours_cap,
                           re.prepaid_reset_cadence,
                           re.ruleset_status,
                           re.event_net_hours,
                           COALESCE(ca.skill_tags, '{}'::text[]) AS skill_tags,
                           COALESCE(ca.held_clearances, '{}'::text[]) AS held_clearances,
                           COALESCE(ca.loaded_hourly_cost, 0.00) AS loaded_hourly_cost
                      FROM recent_events re
                      JOIN graphlode.conservation_ledger cl
                        ON cl.tenant_id = %s
                       AND cl.event_id = re.event_id
                       AND cl.bucket <> 'ENGINEER_CAPACITY_SOURCE'
                      JOIN graphlode.capacity_allocations ca
                        ON ca.engineer_id = cl.engineer_id
                     GROUP BY re.event_id, re.agreement_id, re.external_event_ref,
                              cl.engineer_id, cl.bucket, cl.realization_class,
                              re.priority_level, re.escalation_tier, re.urgency_protocol,
                              re.external_source_model, re.service_timestamp, re.ci_asset_refs,
                              re.custom_fields, re.archetype, re.external_agreement_ref,
                              re.prepaid_hours_cap, re.prepaid_reset_cadence, re.ruleset_status,
                              re.event_net_hours, ca.skill_tags, ca.held_clearances,
                              ca.loaded_hourly_cost
                    HAVING SUM(cl.debit_hours - cl.credit_hours) > 0
                )
                SELECT s.event_id,
                       s.external_event_ref,
                       s.bucket,
                       s.realization_class,
                       s.net_debit_hours,
                       s.net_value,
                       (s.bucket = ANY(%s::text[])) AS in_scope_bucket,
                       CASE
                           WHEN s.bucket = ANY(%s::text[]) THEN
                               graphlode.eval_sop_condition_ast(
                                   %s::jsonb,
                                   s.custom_fields,
                                   pg_catalog.jsonb_build_object(
                                       'priority_level', s.priority_level,
                                       'urgency_tier', s.priority_level,
                                       'escalation_tier', s.escalation_tier,
                                       'urgency_protocol', s.urgency_protocol,
                                       'external_source_model', s.external_source_model,
                                       'net_hours', s.event_net_hours::NUMERIC(10,2),
                                       'debit_hours', s.net_debit_hours::NUMERIC(10,2),
                                       'service_timestamp', pg_catalog.to_char(
                                           s.service_timestamp AT TIME ZONE 'UTC',
                                           'YYYY-MM-DD"T"HH24:MI:SS"Z"'
                                       ),
                                       'rate_tier', graphlode.classify_rate_tier(
                                           %s, s.service_timestamp
                                       ),
                                       'ci_asset_refs', pg_catalog.to_jsonb(s.ci_asset_refs)
                                   ),
                                   pg_catalog.jsonb_build_object(
                                       'commercial_archetype', s.archetype,
                                       'archetype', s.archetype,
                                       'external_agreement_ref', s.external_agreement_ref,
                                       'prepaid_hours_cap', s.prepaid_hours_cap::NUMERIC(10,2),
                                       'prepaid_reset_cadence', s.prepaid_reset_cadence,
                                       'ruleset_status', s.ruleset_status
                                   ),
                                   pg_catalog.jsonb_build_object(
                                       'engineer_id', s.engineer_id,
                                       'skill_tags', pg_catalog.to_jsonb(s.skill_tags),
                                       'held_clearances', pg_catalog.to_jsonb(s.held_clearances),
                                       'loaded_hourly_cost', s.loaded_hourly_cost::NUMERIC(10,2)
                                   ),
                                   pg_catalog.jsonb_build_object(
                                       'bucket', s.bucket,
                                       'realization_class', s.realization_class,
                                       'debit_hours', s.net_debit_hours::NUMERIC(10,2)
                                   ),
                                   s.skill_tags,
                                   s.service_timestamp,
                                   0
                               )
                           ELSE false
                       END AS cond_matched,
                       CASE
                           WHEN s.latest_prov_uid IS NULL THEN false
                           ELSE EXISTS (
                               SELECT 1
                                 FROM graphlode.domain_entities w
                                WHERE w.tenant_id = %s
                                  AND w.entity_uid = s.latest_prov_uid
                                  AND graphlode.is_waiver_valid_for_event(
                                      w.entity_type,
                                      w.tx_superseded_at,
                                      w.valid_window,
                                      w.canonical_payload,
                                      s.service_timestamp,
                                      s.event_id,
                                      s.external_event_ref,
                                      s.external_source_model,
                                      s.external_agreement_ref,
                                      true,
                                      NULL
                                  )
                           )
                       END AS has_valid_waiver
                  FROM active_sinks s
                 ORDER BY s.service_timestamp DESC, s.event_id ASC;
                """,
                (
                    tenant_id,
                    agreement_id,
                    agreement_id,
                    sample_size,
                    tenant_id,
                    list(applies_to_buckets),
                    list(applies_to_buckets),
                    json.dumps(condition_ast, sort_keys=True),
                    tenant_id,
                    tenant_id,
                ),
            )
            rows = cur.fetchall()
            evaluated_events: set[UUID] = set()
            matched_events: set[UUID] = set()
            violated_events: set[UUID] = set()
            affected_items: list[dict[str, Any]] = []
            total_hours = Decimal("0.00")
            total_value = Decimal("0.00")

            for (
                ev_id_raw,
                ext_ev_ref,
                bkt,
                rclass,
                net_hrs_raw,
                net_val_raw,
                _in_scope,
                cond_matched,
                has_valid_waiver,
            ) in rows:
                ev_uid = ev_id_raw if isinstance(ev_id_raw, UUID) else UUID(str(ev_id_raw))
                evaluated_events.add(ev_uid)
                if not cond_matched:
                    continue
                matched_events.add(ev_uid)
                net_hrs = Decimal(str(net_hrs_raw or "0.00")).quantize(Decimal("0.01"))
                net_val = Decimal(str(net_val_raw or "0.00")).quantize(Decimal("0.01"))
                violated = False
                if effect == "FORBID_BUCKET":
                    violated = True
                elif effect == "REQUIRE_BUCKET":
                    violated = str(bkt) != req_bucket
                elif effect == "REQUIRE_REALIZATION_CLASS":
                    violated = (str(rclass) if rclass is not None else "") != req_rc
                elif effect == "REQUIRE_WAIVER_ENTITY":
                    violated = not bool(has_valid_waiver)
                elif effect == "CAP_DEBIT_HOURS" and cap_val is not None:
                    violated = net_hrs > cap_val

                if violated:
                    violated_events.add(ev_uid)
                    total_hours += net_hrs
                    total_value += net_val
                    if len(affected_items) < 25:
                        affected_items.append(
                            {
                                "event_id": str(ev_uid),
                                "external_event_ref": str(ext_ev_ref),
                                "bucket": str(bkt),
                                "realization_class": str(rclass) if rclass is not None else None,
                                "debit_hours": f"{net_hrs:.2f}",
                                "economic_value": f"{net_val:.2f}",
                            }
                        )

            return {
                "sample_size": sample_size,
                "tickets_evaluated": len(evaluated_events),
                "tickets_matched_count": len(matched_events),
                "tickets_would_violate_count": len(violated_events),
                "total_affected_hours": f"{total_hours:.2f}",
                "total_affected_value": f"{total_value:.2f}",
                "affected_events": affected_items,
                "zero_residue_savepoint": True,
            }
        finally:
            cur.execute("ROLLBACK TO SAVEPOINT sp_sop_impact_probe;")
            cur.execute("RELEASE SAVEPOINT sp_sop_impact_probe;")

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
                               AS signed_terms_sha256,
                           COALESCE(a.rate_schedule, '[]'::jsonb),
                           COALESCE(a.realization_routing, '{}'::jsonb),
                           a.prepaid_reset_cadence,
                           a.b1_value_covered_delivery,
                           a.b1_covered_salaried_rate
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
                           valid_window::text,
                           clause_role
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

                cur.execute(
                    """
                    SELECT predicate_id,
                           tenant_id,
                           agreement_id,
                           sop_rule_code,
                           status,
                           source_doc_sha256,
                           signed_doc_sha256,
                           signed_off_by,
                           signed_off_at,
                           applies_to_buckets,
                           condition_ast,
                           effect,
                           effect_params,
                           remediation_hint,
                           created_at,
                           updated_at
                      FROM graphlode.tenant_sop_predicates
                     WHERE tenant_id = %s
                     ORDER BY agreement_id NULLS FIRST, sop_rule_code ASC;
                    """,
                    (tid,),
                )
                sop_rows = cur.fetchall()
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
            sched_list = _decode_json_list(a_row[15])
            routing_raw = _decode_json_dict(a_row[16])
            routing_map = {str(k): str(v) for k, v in routing_raw.items()}
            cadence_val = cast(
                PrepaidResetCadence,
                str(a_row[17]) if str(a_row[17]) in {"MONTHLY", "AGREEMENT_TERM"} else "MONTHLY",
            )
            b1_opt = bool(a_row[18])
            b1_rate = (
                Decimal(str(a_row[19])).quantize(Decimal("0.01")) if a_row[19] is not None else None
            )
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
                    rate_schedule=sched_list,
                    realization_routing=routing_map,
                    prepaid_reset_cadence=cadence_val,
                    b1_value_covered_delivery=b1_opt,
                    b1_covered_salaried_rate=b1_rate,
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
        sop_predicates: list[SopPredicateSummary] = [_sop_row_to_summary(r) for r in sop_rows]

        for e_row in ent_rows:
            e_uid = e_row[0] if isinstance(e_row[0], UUID) else UUID(str(e_row[0]))
            ext_ref = str(e_row[1])
            etype = str(e_row[2])
            payload = _decode_json_dict(e_row[3])
            v_win = str(e_row[4])
            raw_crole = e_row[5] if e_row[5] is not None else payload.get("clause_role")
            eff_crole: ClauseRole | None = (
                cast(ClauseRole, str(raw_crole))
                if str(raw_crole)
                in {
                    "COVERED_SCOPE",
                    "BILLABLE_VARIATION",
                    "PREPAID_POOL",
                    "GOODWILL_WAIVER",
                    "ANY",
                }
                else None
            )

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
                        clause_role=eff_crole,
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
            sop_predicates=sop_predicates,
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
                        "pg_catalog.hashtextextended(%s, %s));",
                        (tid, LOCK_DOMAIN_METADATA),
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
                        "pg_catalog.hashtextextended(%s, %s));",
                        (tid, LOCK_DOMAIN_METADATA),
                    )
                    sign_off_demoted, _ = self._demote_agreement_if_terms_changed(
                        cur,
                        tenant_id=tid,
                        agreement_id=request.agreement_id,
                        prior_sha=prior_signed_sha,
                    )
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
                    "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, %s));",
                    (tid, LOCK_DOMAIN_METADATA),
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
        final_sched: list[dict[str, Any]] = []
        final_routing: dict[str, str] = {}
        final_cadence: PrepaidResetCadence = "MONTHLY"
        final_b1_opt = False
        final_b1_rate: Decimal | None = None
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
                    "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, %s));",
                    (tid, LOCK_DOMAIN_METADATA),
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
                           ) AS prior_sha,
                           COALESCE(rate_schedule, '[]'::jsonb),
                           COALESCE(realization_routing, '{}'::jsonb),
                           prepaid_reset_cadence,
                           b1_value_covered_delivery,
                           b1_covered_salaried_rate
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
                cur_sched = _decode_json_list(row[8])
                cur_routing = {str(k): str(v) for k, v in _decode_json_dict(row[9]).items()}
                cur_cadence = cast(
                    PrepaidResetCadence,
                    str(row[10]) if str(row[10]) in {"MONTHLY", "AGREEMENT_TERM"} else "MONTHLY",
                )
                cur_b1_opt = bool(row[11])
                cur_b1_rate = (
                    Decimal(str(row[12])).quantize(Decimal("0.01")) if row[12] is not None else None
                )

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
                final_sched = (
                    list(request.rate_schedule) if request.rate_schedule is not None else cur_sched
                )
                final_routing = (
                    dict(request.realization_routing)
                    if request.realization_routing is not None
                    else cur_routing
                )
                final_cadence = (
                    request.prepaid_reset_cadence
                    if request.prepaid_reset_cadence is not None
                    else cur_cadence
                )
                final_b1_opt = (
                    request.b1_value_covered_delivery
                    if request.b1_value_covered_delivery is not None
                    else cur_b1_opt
                )
                if request.clear_b1_covered_salaried_rate:
                    final_b1_rate = None
                elif request.b1_covered_salaried_rate is not None:
                    final_b1_rate = request.b1_covered_salaried_rate
                else:
                    final_b1_rate = cur_b1_rate

                rc_json = json.dumps(
                    {k: f"{v:.2f}" for k, v in sorted(final_rc.items())},
                    sort_keys=True,
                )
                sched_json = json.dumps(final_sched, sort_keys=True)
                routing_json = json.dumps(final_routing, sort_keys=True)

                cur.execute(
                    """
                    UPDATE graphlode.agreements
                       SET archetype = %s,
                           monthly_mrr = %s::numeric,
                           target_ehr_floor = %s::numeric,
                           prepaid_hours_cap = %s::numeric,
                           rate_card_matrix = %s::jsonb,
                           rate_schedule = %s::jsonb,
                           realization_routing = %s::jsonb,
                           prepaid_reset_cadence = %s,
                           b1_value_covered_delivery = %s,
                           b1_covered_salaried_rate = %s::numeric
                     WHERE tenant_id = %s AND agreement_id = %s;
                    """,
                    (
                        final_arch,
                        final_mrr,
                        final_ehr,
                        final_cap,
                        rc_json,
                        sched_json,
                        routing_json,
                        final_cadence,
                        final_b1_opt,
                        final_b1_rate,
                        tid,
                        agreement_id,
                    ),
                )
                sign_off_demoted, post_sha = self._demote_agreement_if_terms_changed(
                    cur,
                    tenant_id=tid,
                    agreement_id=agreement_id,
                    prior_sha=prior_sha,
                )
                terms_changed = post_sha != prior_sha
                final_status = (
                    "DRAFT_UNVERIFIED"
                    if (sign_off_demoted or not was_signed_off)
                    else "SDM_SIGNED_OFF"
                )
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
            rate_schedule=final_sched,
            realization_routing=final_routing,
            prepaid_reset_cadence=final_cadence,
            b1_value_covered_delivery=final_b1_opt,
            b1_covered_salaried_rate=final_b1_rate,
            ruleset_status=final_status,
            terms_changed=terms_changed,
            sign_off_demoted=sign_off_demoted,
            current_terms_sha256=post_sha,
            latency_us=elapsed_us,
        )

    def list_sop_predicates(
        self,
        tenant_id: str,
        *,
        status: SopPredicateStatus | None = None,
        agreement_id: UUID | None = None,
    ) -> SopPredicateListResponse:
        t0 = time.perf_counter_ns()
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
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
                    SELECT predicate_id,
                           tenant_id,
                           agreement_id,
                           sop_rule_code,
                           status,
                           source_doc_sha256,
                           signed_doc_sha256,
                           signed_off_by,
                           signed_off_at,
                           applies_to_buckets,
                           condition_ast,
                           effect,
                           effect_params,
                           remediation_hint,
                           created_at,
                           updated_at
                      FROM graphlode.tenant_sop_predicates
                     WHERE tenant_id = %s
                       AND (%s::text IS NULL OR status = %s::text)
                       AND (
                           %s::uuid IS NULL
                           OR agreement_id IS NULL
                           OR agreement_id = %s::uuid
                       )
                     ORDER BY agreement_id NULLS FIRST, sop_rule_code ASC;
                    """,
                    (tid, status, status, agreement_id, agreement_id),
                )
                rows = cur.fetchall()
                conn.rollback()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        elapsed_us = max(1, (time.perf_counter_ns() - t0) // 1000)
        return SopPredicateListResponse(
            tenant_id=tid,
            predicates=[_sop_row_to_summary(r) for r in rows],
            latency_us=elapsed_us,
        )

    def upsert_sop_predicate(
        self,
        tenant_id: str,
        request: SopPredicateUpsertRequest,
    ) -> SopPredicateMutationResponse:
        t0 = time.perf_counter_ns()
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        ast_json = json.dumps(request.condition_ast, sort_keys=True)
        ep_json = json.dumps(request.effect_params, sort_keys=True)

        created = False
        demoted = False
        try:
            with self._get_pool().connection() as conn, conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, %s));",
                    (tid, LOCK_DOMAIN_METADATA),
                )
                if request.agreement_id is not None:
                    cur.execute(
                        """
                        SELECT 1
                          FROM graphlode.agreements
                         WHERE tenant_id = %s AND agreement_id = %s;
                        """,
                        (tid, request.agreement_id),
                    )
                    if cur.fetchone() is None:
                        conn.rollback()
                        raise LookupError(f"Agreement {str(request.agreement_id)!r} not found")

                cur.execute(
                    """
                    SELECT predicate_id,
                           status,
                           agreement_id,
                           source_doc_sha256,
                           applies_to_buckets,
                           condition_ast,
                           effect,
                           effect_params,
                           remediation_hint
                      FROM graphlode.tenant_sop_predicates
                     WHERE tenant_id = %s AND sop_rule_code = %s
                     FOR UPDATE;
                    """,
                    (tid, request.sop_rule_code),
                )
                existing = cur.fetchone()

                if existing is None:
                    created = True
                    cur.execute(
                        """
                        INSERT INTO graphlode.tenant_sop_predicates (
                            tenant_id, agreement_id, sop_rule_code, status,
                            source_doc_sha256, applies_to_buckets,
                            condition_ast, effect, effect_params, remediation_hint
                        ) VALUES (
                            %s, %s, %s, 'DRAFT',
                            %s, %s::text[],
                            %s::jsonb, %s, %s::jsonb, %s
                        )
                        RETURNING predicate_id, tenant_id, agreement_id, sop_rule_code,
                                  status, source_doc_sha256, signed_doc_sha256,
                                  signed_off_by, signed_off_at, applies_to_buckets,
                                  condition_ast, effect, effect_params, remediation_hint,
                                  created_at, updated_at;
                        """,
                        (
                            tid,
                            request.agreement_id,
                            request.sop_rule_code,
                            request.source_doc_sha256,
                            list(request.applies_to_buckets),
                            ast_json,
                            request.effect,
                            ep_json,
                            request.remediation_hint,
                        ),
                    )
                    out_row = cur.fetchone()
                else:
                    ex_id = existing[0]
                    ex_status = str(existing[1])
                    ex_agr = existing[2]
                    ex_sha = str(existing[3]).strip()
                    ex_buckets = [str(b) for b in (existing[4] or [])]
                    ex_ast = _decode_json_dict(existing[5])
                    ex_eff = str(existing[6])
                    ex_ep = _decode_json_dict(existing[7])
                    ex_hint = str(existing[8])
                    changed = (
                        ex_agr != request.agreement_id
                        or ex_sha != request.source_doc_sha256
                        or ex_buckets != list(request.applies_to_buckets)
                        or ex_ast != request.condition_ast
                        or ex_eff != request.effect
                        or ex_ep != request.effect_params
                        or ex_hint != request.remediation_hint
                    )
                    target_status = (
                        "SDM_SIGNED_OFF"
                        if (ex_status == "SDM_SIGNED_OFF" and not changed)
                        else "DRAFT"
                    )
                    demoted = ex_status == "SDM_SIGNED_OFF" and changed
                    cur.execute(
                        """
                        UPDATE graphlode.tenant_sop_predicates
                           SET agreement_id = %s,
                               status = %s,
                               source_doc_sha256 = %s,
                               applies_to_buckets = %s::text[],
                               condition_ast = %s::jsonb,
                               effect = %s,
                               effect_params = %s::jsonb,
                               remediation_hint = %s
                         WHERE tenant_id = %s AND predicate_id = %s
                        RETURNING predicate_id, tenant_id, agreement_id, sop_rule_code,
                                  status, source_doc_sha256, signed_doc_sha256,
                                  signed_off_by, signed_off_at, applies_to_buckets,
                                  condition_ast, effect, effect_params, remediation_hint,
                                  created_at, updated_at;
                        """,
                        (
                            request.agreement_id,
                            target_status,
                            request.source_doc_sha256,
                            list(request.applies_to_buckets),
                            ast_json,
                            request.effect,
                            ep_json,
                            request.remediation_hint,
                            tid,
                            ex_id,
                        ),
                    )
                    out_row = cur.fetchone()
                assert out_row is not None
                conn.commit()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        summary = _sop_row_to_summary(out_row)
        elapsed_us = max(1, (time.perf_counter_ns() - t0) // 1000)
        return SopPredicateMutationResponse(
            predicate=summary,
            created=created,
            demoted_to_draft=demoted,
            already_in_target_status=(
                not created and not demoted and summary.status == "SDM_SIGNED_OFF"
            ),
            latency_us=elapsed_us,
        )

    def approve_sop_predicate(
        self,
        tenant_id: str,
        predicate_id: UUID,
        request: SopPredicateApproveRequest,
    ) -> SopPredicateMutationResponse:
        t0 = time.perf_counter_ns()
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        actor = request.actor.strip()
        already = False
        audit_uid: UUID | None = None
        impact_probe: dict[str, Any] | None = None

        try:
            with self._get_pool().connection() as conn, conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, %s));",
                    (tid, LOCK_DOMAIN_METADATA),
                )
                cur.execute(
                    """
                    SELECT predicate_id, tenant_id, agreement_id, sop_rule_code,
                           status, source_doc_sha256, signed_doc_sha256,
                           signed_off_by, signed_off_at, applies_to_buckets,
                           condition_ast, effect, effect_params, remediation_hint,
                           created_at, updated_at
                      FROM graphlode.tenant_sop_predicates
                     WHERE tenant_id = %s AND predicate_id = %s
                     FOR UPDATE;
                    """,
                    (tid, predicate_id),
                )
                row = cur.fetchone()
                if row is None:
                    conn.rollback()
                    raise LookupError(f"SOP predicate {str(predicate_id)!r} not found")

                cur_status = str(row[4])
                cur_src_sha = str(row[5]).strip()
                cur_signed_sha = str(row[6]).strip() if row[6] is not None else None
                if cur_status == "REVOKED":
                    conn.rollback()
                    raise ValueError(
                        "Cannot approve a REVOKED SOP predicate; upsert a new DRAFT first"
                    )

                pred_agr_id: UUID | None = (
                    row[2]
                    if isinstance(row[2], UUID)
                    else (UUID(str(row[2])) if row[2] is not None else None)
                )
                impact_probe = self._probe_sop_predicate_impact_on_cur(
                    cur,
                    tenant_id=tid,
                    agreement_id=pred_agr_id,
                    applies_to_buckets=[str(b) for b in (row[9] or [])],
                    condition_ast=_decode_json_dict(row[10]),
                    effect=str(row[11]),
                    effect_params=_decode_json_dict(row[12]),
                    sample_size=50,
                )

                if cur_status == "SDM_SIGNED_OFF" and cur_signed_sha == cur_src_sha:
                    already = True
                    out_row = row
                    conn.rollback()
                else:
                    cur.execute(
                        """
                        UPDATE graphlode.tenant_sop_predicates
                           SET status = 'SDM_SIGNED_OFF',
                               signed_doc_sha256 = source_doc_sha256,
                               signed_off_by = %s,
                               signed_off_at = now()
                         WHERE tenant_id = %s AND predicate_id = %s
                        RETURNING predicate_id, tenant_id, agreement_id, sop_rule_code,
                                  status, source_doc_sha256, signed_doc_sha256,
                                  signed_off_by, signed_off_at, applies_to_buckets,
                                  condition_ast, effect, effect_params, remediation_hint,
                                  created_at, updated_at;
                        """,
                        (actor, tid, predicate_id),
                    )
                    out_row = cur.fetchone()
                    assert out_row is not None
                    audit_payload = {
                        "action": "APPROVE",
                        "predicate_id": str(predicate_id),
                        "sop_rule_code": str(out_row[3]),
                        "actor": actor,
                        "notes": request.notes,
                        "source_doc_sha256": str(out_row[5]).strip(),
                        "signed_doc_sha256": str(out_row[6]).strip() if out_row[6] else None,
                        "impact_probe_summary": {
                            "tickets_evaluated": impact_probe["tickets_evaluated"],
                            "tickets_matched_count": impact_probe["tickets_matched_count"],
                            "tickets_would_violate_count": impact_probe[
                                "tickets_would_violate_count"
                            ],
                        },
                    }
                    cur.execute(
                        """
                        INSERT INTO graphlode.domain_entities (
                            tenant_id, external_system, external_entity_ref, entity_type,
                            schema_version, canonical_payload, valid_window
                        ) VALUES (
                            %s, 'graphlode_local', %s, 'sop_predicate_audit',
                            '1.0.0', %s::jsonb, '[-infinity,infinity)'::tstzrange
                        )
                        RETURNING entity_uid;
                        """,
                        (
                            tid,
                            f"sop_approve:{predicate_id}:{time.time_ns()}",
                            json.dumps(audit_payload, sort_keys=True),
                        ),
                    )
                    a_row = cur.fetchone()
                    if a_row is not None:
                        audit_uid = a_row[0] if isinstance(a_row[0], UUID) else UUID(str(a_row[0]))
                    conn.commit()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        summary = _sop_row_to_summary(out_row)
        elapsed_us = max(1, (time.perf_counter_ns() - t0) // 1000)
        return SopPredicateMutationResponse(
            predicate=summary,
            created=False,
            demoted_to_draft=False,
            already_in_target_status=already,
            audit_entity_uid=audit_uid,
            impact_probe=impact_probe,
            latency_us=elapsed_us,
        )

    def revoke_sop_predicate(
        self,
        tenant_id: str,
        predicate_id: UUID,
        request: SopPredicateRevokeRequest,
    ) -> SopPredicateMutationResponse:
        t0 = time.perf_counter_ns()
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        actor = request.actor.strip()
        already = False
        audit_uid: UUID | None = None

        try:
            with self._get_pool().connection() as conn, conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, %s));",
                    (tid, LOCK_DOMAIN_METADATA),
                )
                cur.execute(
                    """
                    SELECT predicate_id, tenant_id, agreement_id, sop_rule_code,
                           status, source_doc_sha256, signed_doc_sha256,
                           signed_off_by, signed_off_at, applies_to_buckets,
                           condition_ast, effect, effect_params, remediation_hint,
                           created_at, updated_at
                      FROM graphlode.tenant_sop_predicates
                     WHERE tenant_id = %s AND predicate_id = %s
                     FOR UPDATE;
                    """,
                    (tid, predicate_id),
                )
                row = cur.fetchone()
                if row is None:
                    conn.rollback()
                    raise LookupError(f"SOP predicate {str(predicate_id)!r} not found")

                if str(row[4]) == "REVOKED":
                    already = True
                    out_row = row
                    conn.rollback()
                else:
                    cur.execute(
                        """
                        UPDATE graphlode.tenant_sop_predicates
                           SET status = 'REVOKED'
                         WHERE tenant_id = %s AND predicate_id = %s
                        RETURNING predicate_id, tenant_id, agreement_id, sop_rule_code,
                                  status, source_doc_sha256, signed_doc_sha256,
                                  signed_off_by, signed_off_at, applies_to_buckets,
                                  condition_ast, effect, effect_params, remediation_hint,
                                  created_at, updated_at;
                        """,
                        (tid, predicate_id),
                    )
                    out_row = cur.fetchone()
                    assert out_row is not None
                    audit_payload = {
                        "action": "REVOKE",
                        "predicate_id": str(predicate_id),
                        "sop_rule_code": str(out_row[3]),
                        "actor": actor,
                        "reason": request.reason,
                    }
                    cur.execute(
                        """
                        INSERT INTO graphlode.domain_entities (
                            tenant_id, external_system, external_entity_ref, entity_type,
                            schema_version, canonical_payload, valid_window
                        ) VALUES (
                            %s, 'graphlode_local', %s, 'sop_predicate_audit',
                            '1.0.0', %s::jsonb, '[-infinity,infinity)'::tstzrange
                        )
                        RETURNING entity_uid;
                        """,
                        (
                            tid,
                            f"sop_revoke:{predicate_id}:{time.time_ns()}",
                            json.dumps(audit_payload, sort_keys=True),
                        ),
                    )
                    a_row = cur.fetchone()
                    if a_row is not None:
                        audit_uid = a_row[0] if isinstance(a_row[0], UUID) else UUID(str(a_row[0]))
                    conn.commit()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        summary = _sop_row_to_summary(out_row)
        elapsed_us = max(1, (time.perf_counter_ns() - t0) // 1000)
        return SopPredicateMutationResponse(
            predicate=summary,
            created=False,
            demoted_to_draft=False,
            already_in_target_status=already,
            audit_entity_uid=audit_uid,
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
        pool = self._get_pool()
        worker = OutboxWorker(
            app_dsn=pool.dsn,
            transport=self._outbox_transport,
            pool=pool,
        )
        return worker.drain_tenant_batch(tid, limit=limit)

    # ------------------------------------------------------------------
    # Screen D: v2.0.0 Sovereign Company Brain Customer Validation Gate
    # ------------------------------------------------------------------

    def get_brain_workbench_state(self, tenant_id: str) -> BrainWorkbenchStateResponse:
        return get_brain_workbench_snapshot(self._get_pool(), tenant_id, docs_limit=200)

    def mine_and_backtest_brain(
        self,
        tenant_id: str,
        *,
        actor: str,
        run_backtest: bool = True,
    ) -> BrainMineAndBacktestResult:
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        return mine_and_backtest_company_brain(
            self._get_pool(),
            tid,
            actor=actor,
            run_backtest=run_backtest,
        )

    def _safe_project_brain_skill_md(self, tid: str) -> None:
        try:
            project_brain_skill_md(self._get_pool(), tid, skill_store=self._skill_store)
        except OSError:
            logging.getLogger("graphlode.workbench").exception(
                "Post-commit company_brain_skill.md projection failed for tenant %s",
                tid,
            )

    def decide_brain_rule(
        self,
        tenant_id: str,
        rule_id: str,
        request: RuleDecisionRequest,
        *,
        actor: str,
    ) -> BrainRuleDecisionResponse:
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        pool = self._get_pool()
        rule, audit_seq, entry_hash = record_rule_decision(
            pool,
            tenant_id=tid,
            rule_id=rule_id,
            actor=actor,
            decision=request.decision,
            conflict_resolution=request.conflict_resolution,
            custom_ast_predicate=request.custom_ast_predicate,
            note=request.note,
        )
        self._safe_project_brain_skill_md(tid)
        return BrainRuleDecisionResponse(rule=rule, audit_seq=audit_seq, entry_hash=entry_hash)

    def decide_brain_process(
        self,
        tenant_id: str,
        process_id: str,
        request: ProcessDecisionRequest,
        *,
        actor: str,
    ) -> BrainProcessDecisionResponse:
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        pool = self._get_pool()
        proc, audit_seq, entry_hash = record_process_decision(
            pool,
            tenant_id=tid,
            process_id=process_id,
            actor=actor,
            decision=request.decision,
            contradiction_resolutions=request.contradiction_resolutions,
            note=request.note,
        )
        self._safe_project_brain_skill_md(tid)
        return BrainProcessDecisionResponse(
            process=proc, audit_seq=audit_seq, entry_hash=entry_hash
        )

    def classify_brain_doc(
        self,
        tenant_id: str,
        evidence_id: str,
        request: DocClassificationRequest,
        *,
        actor: str,
    ) -> BrainDocClassificationResponse:
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        is_internal, audit_seq, entry_hash = record_doc_classification(
            self._get_pool(),
            tenant_id=tid,
            evidence_id=evidence_id,
            actor=actor,
            is_internal_only=request.is_internal_only,
            note=request.note,
        )
        return BrainDocClassificationResponse(
            tenant_id=tid,
            evidence_id=evidence_id.strip(),
            is_internal_only=is_internal,
            classification_status="CUSTOMER_CONFIRMED",
            audit_seq=audit_seq,
            entry_hash=entry_hash,
        )

    def export_brain_skill_markdown(self, tenant_id: str) -> tuple[str, str]:
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        return tid, export_approved_skill_markdown(self._get_pool(), tid)

    def decide_brain_skill(
        self,
        tenant_id: str,
        skill_id: str,
        request: SkillDecisionRequest,
        *,
        actor: str,
    ) -> BrainSkillDecisionResponse:
        tid, _, _, _, _, _ = self._require_tenant_row(tenant_id)
        pool = self._get_pool()
        skill, audit_seq, entry_hash = record_skill_decision(
            pool,
            tenant_id=tid,
            skill_id=skill_id,
            version=request.version,
            actor=actor,
            decision=request.decision,
            autonomy_tier=request.autonomy_tier,
            lora_adapter_id=request.lora_adapter_id,
            note=request.note,
        )
        self._safe_project_brain_skill_md(tid)
        return BrainSkillDecisionResponse(
            skill=skill,
            audit_seq=audit_seq,
            entry_hash=entry_hash,
        )

    def upsert_brain_skill(
        self,
        tenant_id: str,
        request: SkillUpsertRequest,
        *,
        actor: str,
    ) -> BrainSkillUpsertResponse:
        tid = validate_tenant_slug(tenant_id)
        if request.tenant_id is not None and request.tenant_id != tid:
            raise ValueError(
                f"Body tenant_id ({request.tenant_id!r}) does not match path tenant_id ({tid!r})"
            )
        self._require_tenant_row(tid)
        pool = self._get_pool()
        skill_rec = upsert_domain_skill_draft(
            pool,
            tenant_id=tid,
            skill=request.skill,
            actor=actor,
            policy_fingerprint_sha256=request.policy_fingerprint_sha256,
            note=request.note,
        )
        with tenant_transaction(pool, tid, read_only=True) as (_, cur):
            cur.execute(
                """
                SELECT tenant_seq, entry_hash
                  FROM graphlode_brain.audit_trail
                 WHERE tenant_id = %s
                   AND event_type = 'SKILL_DRAFT_STAGED'
                   AND subject_id = %s
                 ORDER BY tenant_seq DESC
                 LIMIT 1;
                """,
                (tid, f"{skill_rec.skill_id}:v{skill_rec.version}"),
            )
            row = cur.fetchone()
            assert row is not None
            audit_seq = int(row[0])
            entry_hash = str(row[1])
        return BrainSkillUpsertResponse(
            skill=skill_rec,
            audit_seq=audit_seq,
            entry_hash=entry_hash,
        )

    def record_brain_human_correction(
        self,
        tenant_id: str,
        request: BrainHumanCorrectionRequest,
        *,
        actor: str,
    ) -> BrainHumanCorrectionResponse:
        tid = validate_tenant_slug(tenant_id)
        if request.tenant_id is not None and request.tenant_id != tid:
            raise ValueError(
                f"Body tenant_id ({request.tenant_id!r}) does not match path tenant_id ({tid!r})"
            )
        self._require_tenant_row(tid)
        bound_req = (
            request if request.tenant_id == tid else request.model_copy(update={"tenant_id": tid})
        )
        return record_human_correction(
            self._get_pool(),
            bound_req,
            actor=actor,
            trajectory_sink=self._trajectory_sink,
        )
