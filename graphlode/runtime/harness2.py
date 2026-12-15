"""Bounded 2-layer Harness2 Propose-Probe-Stage declarative rule compiler (zero exec/eval)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
from pydantic import ValidationError

from graphlode.db.errors import map_psycopg_error
from graphlode.runtime.egm_loop import CriticBackend, DeterministicGoldfishCritic
from graphlode.runtime.models import Harness2CompileRequest, Harness2CompileResponse
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.models import (
    CandidateRuleSpec,
    ProbeRequest,
    parse_declarative_rule_guards,
)
from graphlode.sandbox.outbox import validate_tenant_slug
from graphlode.sandbox.probe import BehavioralProbeRunner
from graphlode.sandbox.skill_store import (
    compute_rule_revision_sha256,
    parse_rule_from_domain_payload,
)

_ELIGIBLE_PROVENANCE_TYPES = frozenset(
    {
        "contract_clause",
        "waiver",
        "chatter_promise",
        "rule_revision",
        "rule_undo_receipt",
    }
)


def _validate_bucket_and_realization(rule: CandidateRuleSpec) -> None:
    rc = rule.target_realization_class
    if rule.target_bucket == "QBR_GOODWILL_LEDGER":
        if rc != "QBR_GOODWILL_MEMO":
            raise ValueError("QBR_GOODWILL_LEDGER requires realization_class='QBR_GOODWILL_MEMO'")
    elif rule.target_bucket == "VARIATION_DRAFT_OR_APPROVED":
        if rc not in ("HARD_EXTERNAL_CASH", "INTERCEPTED_SALARIED_HOURS"):
            raise ValueError(
                "VARIATION_DRAFT_OR_APPROVED requires HARD_EXTERNAL_CASH or "
                "INTERCEPTED_SALARIED_HOURS"
            )
    elif rc not in (None, "INTERCEPTED_SALARIED_HOURS"):
        raise ValueError(
            f"{rule.target_bucket} requires target_realization_class=None "
            "or 'INTERCEPTED_SALARIED_HOURS' (for b1_value_covered_delivery=TRUE agreements)"
        )


class Harness2Compiler:
    """Compiles 2-layer CandidateRuleSpec proposals via 50-ticket probe + Goldfish diff audit."""

    def __init__(
        self,
        pool: ConnectionCheckoutPool | Callable[[], ConnectionCheckoutPool],
        *,
        probe_runner: BehavioralProbeRunner | None = None,
        critic: CriticBackend | None = None,
    ) -> None:
        self._pool = pool
        self._probe_runner = probe_runner
        self._critic: CriticBackend = critic or DeterministicGoldfishCritic()

    def _get_pool(self) -> ConnectionCheckoutPool:
        return self._pool() if callable(self._pool) else self._pool

    def _get_probe_runner(self, pool: ConnectionCheckoutPool) -> BehavioralProbeRunner:
        return (
            self._probe_runner
            if self._probe_runner is not None
            else BehavioralProbeRunner(pool=pool)
        )

    def compile_proposal(self, request: Harness2CompileRequest) -> Harness2CompileResponse:
        """Validate 2-layer rule, run <50 ms 50-ticket probe, verify diff, and stage proposal."""
        t0 = time.perf_counter()
        tid = validate_tenant_slug(request.tenant_id)
        rule = request.rule

        # 1. Closed Layer-2 DeclarativeRuleGuards + (bucket, realization_class) validation
        _ = parse_declarative_rule_guards(rule.rule_payload)
        _validate_bucket_and_realization(rule)

        if (
            rule.target_bucket in ("VARIATION_DRAFT_OR_APPROVED", "QBR_GOODWILL_LEDGER")
            and rule.provenance_entity_uid is None
        ):
            raise ValueError(
                f"{rule.target_bucket} rules in Harness2 require an explicit provenance_entity_uid"
            )

        pool = self._get_pool()
        parent_uid: UUID | None = None
        parent_rule: CandidateRuleSpec | None = None
        prov_info: dict[str, Any] | None = None

        # 2. Validate tstzrange valid_window, active eligible provenance, & read active parent rule
        try:
            with pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL statement_timeout = '2s';")
                    cur.execute(
                        "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                        (tid,),
                    )
                    try:
                        cur.execute(
                            "SELECT NOT isempty(%s::tstzrange) "
                            "AND lower(%s::tstzrange) IS NOT NULL;",
                            (rule.valid_window, rule.valid_window),
                        )
                    except psycopg.Error as exc:
                        conn.rollback()
                        raise ValueError(
                            f"Invalid rule valid_window {rule.valid_window!r}"
                        ) from exc

                    win_row = cur.fetchone()
                    if win_row is None or not bool(win_row[0]):
                        conn.rollback()
                        raise ValueError(
                            f"Rule valid_window {rule.valid_window!r} must be non-empty "
                            "with a bounded lower timestamp"
                        )

                    if rule.provenance_entity_uid is not None:
                        cur.execute(
                            """
                            SELECT entity_type, tx_superseded_at, canonical_payload
                              FROM graphlode.domain_entities
                             WHERE tenant_id = %s AND entity_uid = %s;
                            """,
                            (tid, rule.provenance_entity_uid),
                        )
                        prow = cur.fetchone()
                        if prow is None:
                            conn.rollback()
                            raise ValueError(
                                f"provenance_entity_uid {rule.provenance_entity_uid} not found"
                            )
                        etype = str(prow[0])
                        sup_at = prow[1]
                        ppay = prow[2] if isinstance(prow[2], dict) else json.loads(str(prow[2]))
                        if sup_at is not None:
                            conn.rollback()
                            raise ValueError(
                                f"provenance_entity_uid {rule.provenance_entity_uid} is superseded"
                            )
                        if etype not in _ELIGIBLE_PROVENANCE_TYPES:
                            conn.rollback()
                            raise ValueError(
                                f"Ineligible provenance entity_type {etype!r} for Harness2 rule"
                            )
                        if (
                            etype in ("waiver", "chatter_promise")
                            and ppay.get("author_is_internal_staff") is False
                        ):
                            conn.rollback()
                            raise ValueError("External-author waiver cannot ground a Harness2 rule")
                        prov_info = {"entity_type": etype, "payload": ppay}

                    cur.execute(
                        """
                        SELECT entity_uid, schema_version, canonical_payload
                          FROM graphlode.domain_entities
                         WHERE tenant_id = %s
                           AND external_system = 'graphlode_local'
                           AND entity_type = 'rule_revision'
                           AND external_entity_ref = %s
                           AND tx_superseded_at IS NULL
                         LIMIT 1;
                        """,
                        (tid, rule.rule_slug),
                    )
                    par_row = cur.fetchone()
                    if par_row is not None:
                        parent_uid = (
                            par_row[0] if isinstance(par_row[0], UUID) else UUID(str(par_row[0]))
                        )
                        par_pay = (
                            par_row[2]
                            if isinstance(par_row[2], dict)
                            else json.loads(str(par_row[2]))
                        )
                        try:
                            parent_rule = parse_rule_from_domain_payload(
                                par_pay,
                                schema_version=str(par_row[1]),
                                fallback_slug=rule.rule_slug,
                            )
                        except (ValidationError, ValueError):
                            parent_rule = None
                conn.rollback()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        rev_sha = compute_rule_revision_sha256(rule)

        # 3. Run <50 ms 50-ticket historical regression probe
        probe_runner = self._get_probe_runner(pool)
        probe_report = probe_runner.run_probe(
            ProbeRequest(tenant_id=tid, rule=rule, sample_size=request.sample_size)
        )

        if probe_report.previously_approved_broken > 0:
            return Harness2CompileResponse(
                tenant_id=tid,
                rule_slug=rule.rule_slug,
                revision_sha256=rev_sha,
                staged=False,
                triage_id=None,
                rejection_reason=(
                    f"probe_broke_previously_approved:{probe_report.previously_approved_broken}"
                ),
                probe_report=probe_report,
                goldfish_verdict=None,
                latency_us=max(1, int((time.perf_counter() - t0) * 1_000_000)),
            )

        if probe_report.candidate_constraint_failures_count > 0:
            return Harness2CompileResponse(
                tenant_id=tid,
                rule_slug=rule.rule_slug,
                revision_sha256=rev_sha,
                staged=False,
                triage_id=None,
                rejection_reason=(
                    f"probe_constraint_failures:{probe_report.candidate_constraint_failures_count}"
                ),
                probe_report=probe_report,
                goldfish_verdict=None,
                latency_us=max(1, int((time.perf_counter() - t0) * 1_000_000)),
            )

        # 4. Zero-lock Stateless Goldfish rule-diff <VERIFY>
        verdict = self._critic.verify_rule_diff(
            tenant_id=tid,
            rule=rule,
            probe_report=probe_report,
            parent_rule=parent_rule,
            provenance_entity=prov_info,
        )
        if verdict.verdict != "SUCCESS":
            return Harness2CompileResponse(
                tenant_id=tid,
                rule_slug=rule.rule_slug,
                revision_sha256=rev_sha,
                staged=False,
                triage_id=None,
                rejection_reason=f"goldfish_check_required:{verdict.rationale}",
                probe_report=probe_report,
                goldfish_verdict=verdict,
                latency_us=max(1, int((time.perf_counter() - t0) * 1_000_000)),
            )

        # 5. Supersede older OPEN proposals for rule_slug & upsert HARNESS2_RULE_PROPOSAL
        idem_key = f"harness2:{rule.rule_slug}:{rev_sha}"
        proposed_payload: dict[str, Any] = {
            "rule": rule.model_dump(mode="json"),
            "revision_sha256": rev_sha,
            "parent_entity_uid": str(parent_uid) if parent_uid is not None else None,
            "probe_report": probe_report.model_dump(mode="json"),
            "goldfish_verdict": verdict.model_dump(mode="json"),
        }
        try:
            with pool.connection() as conn:
                with conn.cursor() as cur:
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
                        UPDATE graphlode_ops.triage_queue
                           SET status = 'SUPERSEDED',
                               updated_at = now(),
                               resolved_at = COALESCE(resolved_at, now())
                         WHERE tenant_id = %s
                           AND queue_kind = 'HARNESS2_RULE_PROPOSAL'
                           AND rule_slug = %s
                           AND status = 'OPEN'
                           AND idempotency_key <> %s;
                        """,
                        (tid, rule.rule_slug, idem_key),
                    )
                    cur.execute(
                        """
                        INSERT INTO graphlode_ops.triage_queue (
                            tenant_id, queue_kind, status, idempotency_key,
                            rule_slug, proposed_payload
                        ) VALUES (
                            %s, 'HARNESS2_RULE_PROPOSAL', 'OPEN', %s,
                            %s, %s::jsonb
                        )
                        ON CONFLICT (tenant_id, idempotency_key) DO UPDATE
                        SET proposed_payload = EXCLUDED.proposed_payload,
                            updated_at = now()
                        WHERE graphlode_ops.triage_queue.status = 'OPEN'
                        RETURNING triage_id;
                        """,
                        (
                            tid,
                            idem_key,
                            rule.rule_slug,
                            json.dumps(proposed_payload, sort_keys=True),
                        ),
                    )
                    trow = cur.fetchone()
                    if trow is None:
                        cur.execute(
                            """
                            SELECT triage_id
                              FROM graphlode_ops.triage_queue
                             WHERE tenant_id = %s AND idempotency_key = %s;
                            """,
                            (tid, idem_key),
                        )
                        trow = cur.fetchone()
                    assert trow is not None
                    triage_id = trow[0] if isinstance(trow[0], UUID) else UUID(str(trow[0]))
                conn.commit()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        return Harness2CompileResponse(
            tenant_id=tid,
            rule_slug=rule.rule_slug,
            revision_sha256=rev_sha,
            staged=True,
            triage_id=triage_id,
            rejection_reason=None,
            probe_report=probe_report,
            goldfish_verdict=verdict,
            latency_us=max(1, int((time.perf_counter() - t0) * 1_000_000)),
        )
