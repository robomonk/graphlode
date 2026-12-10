"""Hybrid three-step cumulative 50-ticket behavioral-contrast probe (<50 ms p95)."""

from __future__ import annotations

import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg import pq

from graphlode.db.errors import map_psycopg_error
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.models import (
    BehavioralContrastReport,
    CandidateRuleSpec,
    DeclarativeRuleGuards,
    LedgerEntrySpec,
    ProbeCandidateBatch,
    ProbeRequest,
    TicketContrastItem,
    parse_declarative_rule_guards,
)
from graphlode.sandbox.outbox import validate_tenant_slug

_TWO_DEC = Decimal("0.01")

_STEP_A_COHORT_SQL = """
WITH event_rollup AS (
    SELECT
        we.event_id,
        we.agreement_id,
        we.external_source_model,
        we.external_event_ref,
        we.priority_level,
        we.escalation_tier,
        we.ci_asset_refs,
        we.service_timestamp,
        a.rate_card_matrix,
        a.archetype,
        a.external_agreement_ref,
        graphlode.classify_rate_tier(we.tenant_id, we.service_timestamp) AS rate_tier,
        SUM(cl.credit_hours - cl.debit_hours)
            FILTER (WHERE cl.bucket = 'ENGINEER_CAPACITY_SOURCE') AS net_source_hours,
        (array_agg(cl.engineer_id ORDER BY cl.entry_id DESC)
            FILTER (WHERE cl.bucket = 'ENGINEER_CAPACITY_SOURCE'))[1] AS baseline_engineer_id,
        COALESCE(
            SUM(cl.debit_hours - cl.credit_hours)
                FILTER (WHERE cl.bucket = 'PREPAID_BLOCK_BURNDOWN'),
            0.00
        ) AS baseline_prepaid_net_hours,
        COALESCE(
            SUM(
                CASE WHEN cl.debit_hours > 0 THEN cl.economic_value ELSE -cl.economic_value END
            ) FILTER (
                WHERE cl.bucket <> 'ENGINEER_CAPACITY_SOURCE'
                  AND cl.realization_class = 'HARD_EXTERNAL_CASH'
            ),
            0.00
        ) AS baseline_hard_cash,
        COALESCE(
            SUM(
                CASE WHEN cl.debit_hours > 0 THEN cl.economic_value ELSE -cl.economic_value END
            ) FILTER (
                WHERE cl.bucket <> 'ENGINEER_CAPACITY_SOURCE'
                  AND cl.realization_class = 'INTERCEPTED_SALARIED_HOURS'
            ),
            0.00
        ) AS baseline_salaried_hours,
        COALESCE(
            SUM(
                CASE WHEN cl.debit_hours > 0 THEN cl.economic_value ELSE -cl.economic_value END
            ) FILTER (
                WHERE cl.bucket <> 'ENGINEER_CAPACITY_SOURCE'
                  AND cl.realization_class = 'QBR_GOODWILL_MEMO'
            ),
            0.00
        ) AS baseline_goodwill_memo
      FROM graphlode.work_events we
      JOIN graphlode.agreements a
        ON a.tenant_id = we.tenant_id
       AND a.agreement_id = we.agreement_id
      JOIN graphlode.conservation_ledger cl
        ON cl.tenant_id = we.tenant_id
       AND cl.event_id = we.event_id
     WHERE we.tenant_id = %s
     GROUP BY
        we.event_id,
        we.agreement_id,
        we.external_source_model,
        we.external_event_ref,
        we.priority_level,
        we.escalation_tier,
        we.ci_asset_refs,
        we.service_timestamp,
        a.rate_card_matrix,
        a.archetype,
        a.external_agreement_ref
    HAVING SUM(cl.credit_hours - cl.debit_hours)
               FILTER (WHERE cl.bucket = 'ENGINEER_CAPACITY_SOURCE') > 0
     ORDER BY we.service_timestamp DESC, we.event_id DESC
     LIMIT %s
),
bucket_set AS (
    SELECT
        cl.event_id,
        array_agg(cl.bucket_tag ORDER BY cl.bucket_tag) AS active_buckets
      FROM (
          SELECT
              cl2.event_id,
              CASE
                  WHEN cl2.realization_class IS NOT NULL
                      THEN cl2.bucket || ':' || cl2.realization_class
                  ELSE cl2.bucket
              END AS bucket_tag
            FROM graphlode.conservation_ledger cl2
            JOIN event_rollup er2 ON er2.event_id = cl2.event_id
           WHERE cl2.tenant_id = %s
             AND cl2.bucket <> 'ENGINEER_CAPACITY_SOURCE'
           GROUP BY cl2.event_id, cl2.bucket, cl2.realization_class
          HAVING SUM(cl2.debit_hours - cl2.credit_hours) > 0
      ) cl
     GROUP BY cl.event_id
),
eng_slices AS (
    SELECT
        cl3.event_id,
        pg_catalog.jsonb_agg(
            pg_catalog.jsonb_build_object(
                'engineer_id', cl3.engineer_id,
                'net_hours', cl3.eng_net_hours::NUMERIC(10,2)::TEXT,
                'loaded_hourly_cost', COALESCE(ca3.loaded_hourly_cost, 0.00)::NUMERIC(10,2)::TEXT
            )
            ORDER BY cl3.engineer_id ASC
        ) AS engineer_slices
      FROM (
          SELECT
              cl_s.event_id,
              cl_s.engineer_id,
              SUM(cl_s.credit_hours - cl_s.debit_hours) AS eng_net_hours
            FROM graphlode.conservation_ledger cl_s
            JOIN event_rollup er_s ON er_s.event_id = cl_s.event_id
           WHERE cl_s.tenant_id = %s
             AND cl_s.bucket = 'ENGINEER_CAPACITY_SOURCE'
           GROUP BY cl_s.event_id, cl_s.engineer_id
          HAVING SUM(cl_s.credit_hours - cl_s.debit_hours) > 0
      ) cl3
      LEFT JOIN graphlode.capacity_allocations ca3
        ON ca3.engineer_id = cl3.engineer_id
     GROUP BY cl3.event_id
)
SELECT
    er.event_id,
    er.agreement_id,
    er.external_source_model,
    er.external_event_ref,
    er.priority_level,
    er.escalation_tier,
    er.ci_asset_refs,
    er.rate_card_matrix,
    er.rate_tier,
    er.net_source_hours,
    er.baseline_engineer_id,
    COALESCE(ca.loaded_hourly_cost, 0.00) AS loaded_hourly_cost,
    er.baseline_prepaid_net_hours,
    er.baseline_hard_cash,
    er.baseline_salaried_hours,
    er.baseline_goodwill_memo,
    COALESCE(bs.active_buckets, '{}'::text[]) AS baseline_buckets,
    er.archetype,
    COALESCE(es.engineer_slices, '[]'::jsonb) AS engineer_slices,
    er.external_agreement_ref,
    er.service_timestamp
  FROM event_rollup er
  LEFT JOIN graphlode.capacity_allocations ca
    ON ca.engineer_id = er.baseline_engineer_id
  LEFT JOIN bucket_set bs
    ON bs.event_id = er.event_id
  LEFT JOIN eng_slices es
    ON es.event_id = er.event_id
 ORDER BY er.service_timestamp ASC, er.event_id ASC;
"""


@dataclass(frozen=True)
class SettledTicketSnapshot:
    """Read-only historical work_event and baseline net ledger allocation."""

    event_id: UUID
    agreement_id: UUID
    external_source_model: str
    external_event_ref: str
    priority_level: str
    escalation_tier: str
    ci_asset_refs: tuple[str, ...]
    rate_card_matrix: dict[str, Any]
    rate_tier: str
    net_hours: Decimal
    baseline_engineer_id: str
    loaded_hourly_cost: Decimal
    baseline_prepaid_net_hours: Decimal
    baseline_hard_cash: Decimal
    baseline_salaried_hours: Decimal
    baseline_goodwill_memo: Decimal
    baseline_buckets: tuple[str, ...]
    archetype: str = "AYCE"
    engineer_slices: tuple[tuple[str, Decimal, Decimal], ...] = ()
    external_agreement_ref: str = ""
    service_timestamp: datetime | None = None


def _bucket_tag(bucket: str, realization_class: str | None) -> str:
    return f"{bucket}:{realization_class}" if realization_class else bucket


def matches_candidate_rule(
    *,
    priority_level: str,
    escalation_tier: str,
    rate_tier: str,
    ci_asset_refs: Sequence[str],
    external_source_model: str,
    net_hours: Decimal,
    agreement_archetype: str,
    rule: CandidateRuleSpec,
    parsed_guards: DeclarativeRuleGuards | None = None,
) -> bool:
    """Evaluate Layer-1 CandidateRuleSpec + Layer-2 DeclarativeRuleGuards identically."""
    guards = (
        parsed_guards
        if parsed_guards is not None
        else parse_declarative_rule_guards(rule.rule_payload)
    )
    if rule.priority_levels is not None and priority_level not in rule.priority_levels:
        return False
    if rule.escalation_tiers is not None and escalation_tier not in rule.escalation_tiers:
        return False
    if rule.rate_tiers is not None and rate_tier not in rule.rate_tiers:
        return False
    ci_set = set(ci_asset_refs)
    if rule.required_ci_tags is not None and not set(rule.required_ci_tags).issubset(ci_set):
        return False
    if (
        rule.external_source_models is not None
        and external_source_model not in rule.external_source_models
    ):
        return False
    if guards.min_hours is not None and net_hours < guards.min_hours:
        return False
    if guards.max_hours is not None and net_hours > guards.max_hours:
        return False
    if guards.excluded_ci_tags is not None and not set(guards.excluded_ci_tags).isdisjoint(ci_set):
        return False
    return guards.agreement_archetypes is None or agreement_archetype in guards.agreement_archetypes


class BehavioralProbeRunner:
    """Executes the hybrid three-step cumulative 50-ticket behavioral-contrast probe."""

    def __init__(self, pool: ConnectionCheckoutPool | None = None) -> None:
        self._pool = pool

    def _fetch_on_conn(
        self,
        conn: psycopg.Connection[Any],
        tenant_id: str,
        sample_size: int,
        *,
        owns_outer_tx: bool,
    ) -> list[SettledTicketSnapshot]:
        try:
            with conn.cursor() as cur:
                if owns_outer_tx:
                    cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tenant_id,),
                )
                cur.execute(_STEP_A_COHORT_SQL, (tenant_id, sample_size, tenant_id, tenant_id))
                rows = cur.fetchall()
            if owns_outer_tx:
                conn.rollback()
        except psycopg.Error as exc:
            if owns_outer_tx and not conn.closed and not conn.broken:
                conn.rollback()
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        snapshots: list[SettledTicketSnapshot] = []
        for r in rows:
            raw_matrix = r[7]
            matrix = raw_matrix if isinstance(raw_matrix, dict) else json.loads(str(raw_matrix))
            raw_slices = r[18]
            slices_list = (
                raw_slices if isinstance(raw_slices, list) else json.loads(str(raw_slices))
            )
            parsed_slices = tuple(
                (
                    str(sl["engineer_id"]),
                    Decimal(str(sl["net_hours"])).quantize(_TWO_DEC, rounding=ROUND_HALF_UP),
                    Decimal(str(sl["loaded_hourly_cost"])).quantize(
                        _TWO_DEC, rounding=ROUND_HALF_UP
                    ),
                )
                for sl in slices_list
                if isinstance(sl, dict)
            )
            snapshots.append(
                SettledTicketSnapshot(
                    event_id=r[0],
                    agreement_id=r[1],
                    external_source_model=str(r[2]),
                    external_event_ref=str(r[3]),
                    priority_level=str(r[4]),
                    escalation_tier=str(r[5]),
                    ci_asset_refs=tuple(r[6] or ()),
                    rate_card_matrix=matrix,
                    rate_tier=str(r[8]),
                    net_hours=Decimal(str(r[9])),
                    baseline_engineer_id=str(r[10]),
                    loaded_hourly_cost=Decimal(str(r[11])),
                    baseline_prepaid_net_hours=Decimal(str(r[12])),
                    baseline_hard_cash=Decimal(str(r[13])),
                    baseline_salaried_hours=Decimal(str(r[14])),
                    baseline_goodwill_memo=Decimal(str(r[15])),
                    baseline_buckets=tuple(r[16] or ()),
                    archetype=str(r[17]),
                    engineer_slices=parsed_slices,
                    external_agreement_ref=str(r[19] or ""),
                    service_timestamp=r[20] if isinstance(r[20], datetime) else None,
                )
            )
        return snapshots

    def fetch_settled_cohort(
        self,
        tenant_id: str,
        sample_size: int = 50,
        *,
        conn: psycopg.Connection[Any] | None = None,
    ) -> list[SettledTicketSnapshot]:
        """Step A: Fetch settled historical work_events holding zero advisory locks."""
        tid = validate_tenant_slug(tenant_id)
        if conn is not None:
            owns = conn.info.transaction_status == pq.TransactionStatus.IDLE
            return self._fetch_on_conn(conn, tid, sample_size, owns_outer_tx=owns)

        if self._pool is None:
            raise RuntimeError("BehavioralProbeRunner requires either pool or conn")

        with self._pool.connection() as pooled_conn:
            return self._fetch_on_conn(pooled_conn, tid, sample_size, owns_outer_tx=True)

    @staticmethod
    def _matches_rule(
        snap: SettledTicketSnapshot,
        rule: CandidateRuleSpec,
        *,
        parsed_guards: DeclarativeRuleGuards | None = None,
    ) -> bool:
        return matches_candidate_rule(
            priority_level=snap.priority_level,
            escalation_tier=snap.escalation_tier,
            rate_tier=snap.rate_tier,
            ci_asset_refs=snap.ci_asset_refs,
            external_source_model=snap.external_source_model,
            net_hours=snap.net_hours,
            agreement_archetype=snap.archetype,
            rule=rule,
            parsed_guards=parsed_guards,
        )

    @staticmethod
    def _compute_candidate_value(
        snap: SettledTicketSnapshot,
        rule: CandidateRuleSpec,
        *,
        clause_rate_overrides: Mapping[str, Any] | None = None,
    ) -> Decimal:
        if rule.target_realization_class in ("HARD_EXTERNAL_CASH", "QBR_GOODWILL_MEMO"):
            unit_rate: Decimal | None = None
            if clause_rate_overrides is not None:
                ov = clause_rate_overrides.get(snap.rate_tier) or clause_rate_overrides.get(
                    "STANDARD"
                )
                if ov is not None:
                    unit_rate = Decimal(str(ov))
            if unit_rate is None:
                raw_rate = snap.rate_card_matrix.get(
                    snap.rate_tier,
                    snap.rate_card_matrix.get("STANDARD", 0),
                )
                unit_rate = Decimal(str(raw_rate))
            slices = snap.engineer_slices or (
                (snap.baseline_engineer_id, snap.net_hours, snap.loaded_hourly_cost),
            )
            return sum(
                (
                    (hrs * unit_rate * rule.rate_multiplier).quantize(
                        _TWO_DEC, rounding=ROUND_HALF_UP
                    )
                    for _eng, hrs, _cost in slices
                ),
                Decimal("0.00"),
            )
        if rule.target_realization_class == "INTERCEPTED_SALARIED_HOURS":
            slices = snap.engineer_slices or (
                (snap.baseline_engineer_id, snap.net_hours, snap.loaded_hourly_cost),
            )
            return sum(
                (
                    (hrs * cost * rule.rate_multiplier).quantize(_TWO_DEC, rounding=ROUND_HALF_UP)
                    for _eng, hrs, cost in slices
                ),
                Decimal("0.00"),
            )
        return Decimal("0.00")

    @staticmethod
    def _verify_step_c_on_conn(
        conn: psycopg.Connection[Any],
        *,
        tenant_id: str,
        rule: CandidateRuleSpec,
        staged_rule_uid: UUID,
        batches: list[ProbeCandidateBatch],
        owns_outer_tx: bool,
    ) -> dict[UUID, tuple[bool, str | None, Decimal, Decimal, Decimal]]:
        serialized = [
            {
                "event_id": str(b.event_id),
                "agreement_id": str(b.agreement_id),
                "baseline_engineer_id": b.baseline_engineer_id,
                "baseline_prepaid_net_hours": str(b.baseline_prepaid_net_hours),
                "legs": [leg.model_dump(mode="json") for leg in b.legs],
            }
            for b in batches
        ]
        sp_opened = False
        try:
            with conn.cursor() as cur:
                if owns_outer_tx:
                    cur.execute("SET LOCAL lock_timeout = '250ms';")
                    cur.execute("SET LOCAL statement_timeout = '2s';")
                else:
                    cur.execute("SAVEPOINT sp_probe_step_c;")
                    sp_opened = True

                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tenant_id,),
                )
                # Supersede any active rule_revision sharing rule_slug inside this rolled-back tx
                cur.execute(
                    """
                    UPDATE graphlode.domain_entities
                       SET tx_superseded_at = now()
                     WHERE tenant_id = %s
                       AND external_system = 'graphlode_local'
                       AND entity_type = 'rule_revision'
                       AND external_entity_ref = %s
                       AND tx_superseded_at IS NULL;
                    """,
                    (tenant_id, rule.rule_slug),
                )
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        entity_uid, tenant_id, external_system, external_entity_ref,
                        entity_type, schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, %s, 'graphlode_local', %s,
                        'rule_revision', %s, %s::jsonb, %s::tstzrange
                    );
                    """,
                    (
                        staged_rule_uid,
                        tenant_id,
                        rule.rule_slug,
                        rule.schema_version,
                        json.dumps(rule.model_dump(mode="json"), sort_keys=True),
                        rule.valid_window,
                    ),
                )

                results: dict[UUID, tuple[bool, str | None, Decimal, Decimal, Decimal]] = {}
                if serialized:
                    cur.execute(
                        "SELECT event_id, passed, gl_code, "
                        "cand_hard_cash, cand_salaried_cost, cand_goodwill "
                        "FROM graphlode_ops.probe_candidate_batches(%s::jsonb);",
                        (json.dumps(serialized),),
                    )
                    for row in cur.fetchall():
                        ev_uid = row[0] if isinstance(row[0], UUID) else UUID(str(row[0]))
                        results[ev_uid] = (
                            bool(row[1]),
                            str(row[2]) if row[2] else None,
                            Decimal(str(row[3] if row[3] is not None else "0.00")).quantize(
                                _TWO_DEC, rounding=ROUND_HALF_UP
                            ),
                            Decimal(str(row[4] if row[4] is not None else "0.00")).quantize(
                                _TWO_DEC, rounding=ROUND_HALF_UP
                            ),
                            Decimal(str(row[5] if row[5] is not None else "0.00")).quantize(
                                _TWO_DEC, rounding=ROUND_HALF_UP
                            ),
                        )

                if sp_opened:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_probe_step_c;")
                    cur.execute("RELEASE SAVEPOINT sp_probe_step_c;")
                    sp_opened = False
            if owns_outer_tx:
                conn.rollback()
            return results
        except psycopg.Error as exc:
            if sp_opened and not conn.closed and not conn.broken:
                with conn.cursor() as rcur:
                    rcur.execute("ROLLBACK TO SAVEPOINT sp_probe_step_c;")
                    rcur.execute("RELEASE SAVEPOINT sp_probe_step_c;")
            elif owns_outer_tx and not conn.closed and not conn.broken:
                conn.rollback()
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

    def run_probe(
        self,
        request: ProbeRequest,
        *,
        conn: psycopg.Connection[Any] | None = None,
    ) -> BehavioralContrastReport:
        """Execute Steps A, B, and C and return the zero-residue BehavioralContrastReport."""
        t0 = time.perf_counter()
        tid = validate_tenant_slug(request.tenant_id)
        rule = request.rule
        parsed_guards = parse_declarative_rule_guards(rule.rule_payload)

        # Step A: Lock-free settled historical snapshot (already sorted chronologically)
        snapshots = self.fetch_settled_cohort(tid, request.sample_size, conn=conn)

        # Step B: In-memory candidate batch synthesis (<2 ms)
        staged_rule_uid = uuid4()
        default_prov = rule.provenance_entity_uid or staged_rule_uid
        batches_by_event: dict[UUID, ProbeCandidateBatch] = {}
        if request.candidate_batches is not None:
            for cb in request.candidate_batches:
                normalized_legs = [
                    leg.model_copy(update={"provenance_entity_uid": default_prov})
                    if (
                        leg.provenance_entity_uid is None
                        and leg.bucket in ("VARIATION_DRAFT_OR_APPROVED", "QBR_GOODWILL_LEDGER")
                    )
                    else leg
                    for leg in cb.legs
                ]
                batches_by_event[cb.event_id] = cb.model_copy(update={"legs": normalized_legs})
        else:
            for snap in snapshots:
                if not self._matches_rule(snap, rule, parsed_guards=parsed_guards):
                    continue
                prov_uid: UUID | None
                if rule.target_bucket in ("VARIATION_DRAFT_OR_APPROVED", "QBR_GOODWILL_LEDGER"):
                    prov_uid = staged_rule_uid
                else:
                    prov_uid = rule.provenance_entity_uid

                slices = snap.engineer_slices or (
                    (snap.baseline_engineer_id, snap.net_hours, snap.loaded_hourly_cost),
                )
                cand_legs: list[LedgerEntrySpec] = []
                for eng_id, eng_hrs, eng_cost in slices:
                    leg_econ: Decimal | None = None
                    if rule.target_bucket in ("COVERED_AYCE_DELIVERY", "PREPAID_BLOCK_BURNDOWN"):
                        leg_econ = Decimal("0.00")
                    elif rule.target_realization_class == "INTERCEPTED_SALARIED_HOURS":
                        leg_econ = (eng_hrs * eng_cost * rule.rate_multiplier).quantize(
                            _TWO_DEC, rounding=ROUND_HALF_UP
                        )
                    elif (
                        rule.target_realization_class in ("HARD_EXTERNAL_CASH", "QBR_GOODWILL_MEMO")
                        and rule.provenance_entity_uid is None
                    ):
                        raw_r = snap.rate_card_matrix.get(
                            snap.rate_tier,
                            snap.rate_card_matrix.get("STANDARD", 0),
                        )
                        leg_econ = (eng_hrs * Decimal(str(raw_r)) * rule.rate_multiplier).quantize(
                            _TWO_DEC, rounding=ROUND_HALF_UP
                        )

                    cand_legs.append(
                        LedgerEntrySpec(
                            event_id=snap.event_id,
                            agreement_id=snap.agreement_id,
                            engineer_id=eng_id,
                            bucket="ENGINEER_CAPACITY_SOURCE",
                            credit_hours=eng_hrs,
                        )
                    )
                    cand_legs.append(
                        LedgerEntrySpec(
                            event_id=snap.event_id,
                            agreement_id=snap.agreement_id,
                            engineer_id=eng_id,
                            bucket=rule.target_bucket,
                            realization_class=rule.target_realization_class,
                            debit_hours=eng_hrs,
                            economic_value=leg_econ,
                            provenance_entity_uid=prov_uid,
                        )
                    )

                batches_by_event[snap.event_id] = ProbeCandidateBatch(
                    event_id=snap.event_id,
                    agreement_id=snap.agreement_id,
                    baseline_engineer_id=snap.baseline_engineer_id,
                    baseline_prepaid_net_hours=snap.baseline_prepaid_net_hours,
                    legs=cand_legs,
                )

        ordered_batches = [
            batches_by_event[s.event_id] for s in snapshots if s.event_id in batches_by_event
        ]

        # Step C: Single-call server-side cumulative verification inside rolled-back tx
        if conn is not None:
            owns_c = conn.info.transaction_status == pq.TransactionStatus.IDLE
            verdicts = self._verify_step_c_on_conn(
                conn,
                tenant_id=tid,
                rule=rule,
                staged_rule_uid=staged_rule_uid,
                batches=ordered_batches,
                owns_outer_tx=owns_c,
            )
        else:
            if self._pool is None:
                raise RuntimeError("BehavioralProbeRunner requires either pool or conn")
            with self._pool.connection() as pooled_conn:
                verdicts = self._verify_step_c_on_conn(
                    pooled_conn,
                    tenant_id=tid,
                    rule=rule,
                    staged_rule_uid=staged_rule_uid,
                    batches=ordered_batches,
                    owns_outer_tx=True,
                )

        # Aggregate BehavioralContrastReport
        matched_count = 0
        flipped_count = 0
        failures_count = 0
        broken_count = 0
        total_delta_cash = Decimal("0.00")
        total_delta_salaried = Decimal("0.00")
        total_delta_goodwill = Decimal("0.00")
        items: list[TicketContrastItem] = []

        for snap in snapshots:
            cand_batch = batches_by_event.get(snap.event_id)
            if cand_batch is None:
                items.append(
                    TicketContrastItem(
                        event_id=snap.event_id,
                        external_event_ref=snap.external_event_ref,
                        matched_rule=False,
                        flipped=False,
                        passed_constraints=True,
                        baseline_buckets=list(snap.baseline_buckets),
                        candidate_buckets=list(snap.baseline_buckets),
                        delta_hard_cash=Decimal("0.00"),
                        delta_salaried_hours=Decimal("0.00"),
                        delta_goodwill_memo=Decimal("0.00"),
                    )
                )
                continue

            matched_count += 1
            passed, gl_code, cand_cash, cand_salaried, cand_goodwill = verdicts.get(
                snap.event_id,
                (
                    False,
                    "PROBE_MISSING",
                    Decimal("0.00"),
                    Decimal("0.00"),
                    Decimal("0.00"),
                ),
            )
            cand_sink_legs = [
                leg for leg in cand_batch.legs if leg.bucket != "ENGINEER_CAPACITY_SOURCE"
            ]
            cand_buckets = sorted(
                {_bucket_tag(leg.bucket, leg.realization_class) for leg in cand_sink_legs}
            )

            if not passed:
                failures_count += 1
                if snap.baseline_hard_cash == Decimal("0.00"):
                    broken_count += 1
                items.append(
                    TicketContrastItem(
                        event_id=snap.event_id,
                        external_event_ref=snap.external_event_ref,
                        matched_rule=True,
                        flipped=False,
                        passed_constraints=False,
                        gl_code=gl_code,
                        baseline_buckets=list(snap.baseline_buckets),
                        candidate_buckets=cand_buckets,
                        delta_hard_cash=Decimal("0.00"),
                        delta_salaried_hours=Decimal("0.00"),
                        delta_goodwill_memo=Decimal("0.00"),
                    )
                )
                continue

            d_cash = cand_cash - snap.baseline_hard_cash
            d_sal = cand_salaried - snap.baseline_salaried_hours
            d_gw = cand_goodwill - snap.baseline_goodwill_memo
            is_flipped = cand_buckets != list(snap.baseline_buckets)
            if is_flipped:
                flipped_count += 1
            if snap.baseline_hard_cash == Decimal("0.00") and cand_cash > Decimal("0.00"):
                broken_count += 1

            total_delta_cash += d_cash
            total_delta_salaried += d_sal
            total_delta_goodwill += d_gw

            items.append(
                TicketContrastItem(
                    event_id=snap.event_id,
                    external_event_ref=snap.external_event_ref,
                    matched_rule=True,
                    flipped=is_flipped,
                    passed_constraints=True,
                    baseline_buckets=list(snap.baseline_buckets),
                    candidate_buckets=cand_buckets,
                    delta_hard_cash=d_cash,
                    delta_salaried_hours=d_sal,
                    delta_goodwill_memo=d_gw,
                )
            )

        latency_us = max(1, int((time.perf_counter() - t0) * 1_000_000))
        return BehavioralContrastReport(
            tenant_id=tid,
            rule_slug=rule.rule_slug,
            tickets_evaluated=len(snapshots),
            tickets_matched_count=matched_count,
            tickets_flipped_count=flipped_count,
            candidate_constraint_failures_count=failures_count,
            previously_approved_broken=broken_count,
            delta_hard_cash=total_delta_cash,
            delta_salaried_hours=total_delta_salaried,
            delta_goodwill_memo=total_delta_goodwill,
            items=items,
            latency_us=latency_us,
        )
