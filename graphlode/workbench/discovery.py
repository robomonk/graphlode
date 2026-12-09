"""Zero-lock Human-in-the-Loop Process Auto-Discovery Miner gated by Harness2Compiler."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID

import psycopg
from pydantic import ValidationError

from graphlode.adapters.models import AgreementArchetype
from graphlode.db.errors import map_psycopg_error
from graphlode.runtime.egm_loop import (
    CriticBackend,
    DeterministicGoldfishCritic,
    VllmGoldfishCritic,
)
from graphlode.runtime.harness2 import Harness2Compiler
from graphlode.runtime.models import Harness2CompileRequest, SinkBucket
from graphlode.runtime.vllm_client import VllmInferenceClient
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.models import (
    CandidateRuleSpec,
    DeclarativeRuleGuards,
    RealizationClass,
    parse_declarative_rule_guards,
)
from graphlode.sandbox.outbox import validate_tenant_slug
from graphlode.sandbox.probe import (
    BehavioralProbeRunner,
    SettledTicketSnapshot,
    matches_candidate_rule,
)
from graphlode.sandbox.skill_store import parse_rule_from_domain_payload
from graphlode.sandbox.trajectory import TrajectorySink
from graphlode.workbench.models import (
    DiscoveredRuleOutcome,
    ProcessDiscoveryRequest,
    ProcessDiscoveryResponse,
)

_CI_TOKEN_RE = re.compile(r"\b(ci:[a-zA-Z0-9_-]+)\b")
_NON_SLUG_RE = re.compile(r"[^a-z0-9_]+")
_CENT = Decimal("0.01")


def _sanitize_rule_slug(raw: str) -> str:
    lowered = raw.lower().strip()
    cleaned = _NON_SLUG_RE.sub("_", lowered).strip("_")
    if len(cleaned) < 3:
        cleaned = f"rule_{cleaned}".strip("_")
    if len(cleaned) < 3:
        cleaned = "rule_auto"
    if len(cleaned) > 64:
        digest8 = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:8]
        prefix = cleaned[:55].rstrip("_")
        if len(prefix) < 3:
            prefix = "rule_auto"
        cleaned = f"{prefix}_{digest8}"
    return cleaned


def _decode_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        loaded = json.loads(raw)
        if isinstance(loaded, dict):
            return loaded
    return {}


@dataclass(frozen=True)
class _SynthesizedCandidate:
    rule: CandidateRuleSpec
    source_kind: Literal["SETTLED_TICKET_CLUSTER", "UNCOVERED_CONTRACT_CLAUSE"]
    support_count: int


def _is_covered_by_active_rules(
    *,
    active_rules: list[CandidateRuleSpec],
    target_bucket: str,
    provenance_uid: UUID,
    ci_tag: str | None,
    escalation_tiers: list[str],
) -> bool:
    esc_set = set(escalation_tiers)
    for ar in active_rules:
        if ar.target_bucket != target_bucket:
            continue
        ci_overlap = (
            ar.required_ci_tags is None
            or (ci_tag is not None and set(ar.required_ci_tags) == {ci_tag})
        )
        esc_overlap = ar.escalation_tiers is None or bool(set(ar.escalation_tiers) & esc_set)
        if (
            ci_tag is not None
            and ar.required_ci_tags
            and ci_tag in ar.required_ci_tags
            and esc_overlap
        ):
            return True
        if ar.provenance_entity_uid == provenance_uid and ci_overlap and esc_overlap:
            return True
    return False


class ProcessDiscoveryMiner:
    """Synthesizes bounded 2-layer rules from settled clusters & signed-off exclusions."""

    def __init__(
        self,
        pool: ConnectionCheckoutPool | Callable[[], ConnectionCheckoutPool],
        *,
        harness2_compiler: Harness2Compiler | None = None,
        runtime_dir: Path | None = None,
        trajectory_sink: TrajectorySink | None = None,
        vllm_client: VllmInferenceClient | None = None,
    ) -> None:
        self._pool = pool
        self._custom_compiler = harness2_compiler
        self._runtime_dir = runtime_dir
        self._trajectory_sink = trajectory_sink
        self._vllm_client = vllm_client

    def _get_pool(self) -> ConnectionCheckoutPool:
        return self._pool() if callable(self._pool) else self._pool

    def _get_compiler(self, pool: ConnectionCheckoutPool) -> Harness2Compiler:
        if self._custom_compiler is not None:
            return self._custom_compiler
        critic: CriticBackend = (
            VllmGoldfishCritic(self._vllm_client)
            if self._vllm_client is not None
            else DeterministicGoldfishCritic()
        )
        return Harness2Compiler(
            pool,
            probe_runner=BehavioralProbeRunner(pool=pool),
            critic=critic,
        )

    def mine_proposals(
        self,
        tenant_id: str,
        request: ProcessDiscoveryRequest,
    ) -> ProcessDiscoveryResponse:
        t0 = time.perf_counter_ns()
        tid = validate_tenant_slug(tenant_id)
        p_inst = self._get_pool()
        probe_runner = BehavioralProbeRunner(pool=p_inst)
        cohort_limit = max(request.sample_size, 100)

        # Phase A: Short read-only snapshot; release connection BEFORE Phase C!
        try:
            with p_inst.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL statement_timeout = '2s';")
                    cur.execute(
                        "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                        (tid,),
                    )
                    cur.execute(
                        "SELECT 1 FROM graphlode.tenants WHERE tenant_id = %s;",
                        (tid,),
                    )
                    if cur.fetchone() is None:
                        conn.rollback()
                        raise LookupError(f"Tenant {tid!r} not found")

                    # Active rule_revision specs
                    cur.execute(
                        """
                        SELECT COALESCE(external_entity_ref, ''),
                               schema_version,
                               canonical_payload
                          FROM graphlode.domain_entities
                         WHERE tenant_id = %s
                           AND entity_type = 'rule_revision'
                           AND tx_superseded_at IS NULL;
                        """,
                        (tid,),
                    )
                    active_rule_rows = cur.fetchall()

                    # Active scope_exclusion clauses on SDM_SIGNED_OFF agreements
                    cur.execute(
                        """
                        SELECT de.entity_uid,
                               COALESCE(de.external_entity_ref, ''),
                               de.canonical_payload,
                               a.archetype
                          FROM graphlode.domain_entities de
                          JOIN graphlode.agreements a
                            ON a.tenant_id = de.tenant_id
                           AND a.external_agreement_ref
                               = de.canonical_payload->>'external_agreement_ref'
                         WHERE de.tenant_id = %s
                           AND de.entity_type = 'contract_clause'
                           AND de.tx_superseded_at IS NULL
                           AND a.ruleset_status = 'SDM_SIGNED_OFF'
                           AND de.canonical_payload->>'clause_category' = 'scope_exclusion'
                         ORDER BY de.external_entity_ref ASC;
                        """,
                        (tid,),
                    )
                    excl_clause_rows = cur.fetchall()

                    # Unreversed settled variation/goodwill event provenance with active entity
                    cur.execute(
                        """
                        WITH settled_sink AS (
                            SELECT cl.event_id,
                                   cl.bucket,
                                   cl.realization_class,
                                   SUM(cl.debit_hours - cl.credit_hours)::numeric AS net_hrs,
                                   (
                                       pg_catalog.array_agg(
                                           cl.provenance_entity_uid
                                           ORDER BY cl.entry_id DESC
                                       ) FILTER (
                                           WHERE cl.debit_hours > 0
                                             AND cl.provenance_entity_uid IS NOT NULL
                                       )
                                   )[1] AS prov_uid
                              FROM graphlode.conservation_ledger cl
                             WHERE cl.tenant_id = %s
                               AND cl.bucket IN (
                                   'VARIATION_DRAFT_OR_APPROVED',
                                   'QBR_GOODWILL_LEDGER'
                               )
                             GROUP BY cl.event_id, cl.bucket, cl.realization_class
                            HAVING SUM(cl.debit_hours - cl.credit_hours) > 0
                        )
                        SELECT ss.event_id,
                               ss.bucket,
                               ss.realization_class,
                               ss.prov_uid,
                               de.entity_type,
                               COALESCE(
                                   de.canonical_payload->>'clause_code',
                                   de.external_entity_ref,
                                   'prov'
                               ) AS prov_label
                          FROM settled_sink ss
                          JOIN graphlode.work_events we
                            ON we.tenant_id = %s
                           AND we.event_id = ss.event_id
                          JOIN graphlode.agreements a
                            ON a.tenant_id = we.tenant_id
                           AND a.agreement_id = we.agreement_id
                          JOIN graphlode.domain_entities de
                            ON de.tenant_id = %s
                           AND de.entity_uid = ss.prov_uid
                         WHERE de.tx_superseded_at IS NULL
                           AND (
                               (
                                   de.entity_type = 'contract_clause'
                                   AND a.ruleset_status = 'SDM_SIGNED_OFF'
                               )
                               OR (
                                   de.entity_type IN ('waiver', 'chatter_promise')
                                   AND COALESCE(
                                       (de.canonical_payload->>'author_is_internal_staff')::boolean,
                                       true
                                   ) IS TRUE
                               )
                           );
                        """,
                        (tid, tid, tid),
                    )
                    prov_event_rows = cur.fetchall()

                cohort = probe_runner.fetch_settled_cohort(
                    tid,
                    sample_size=cohort_limit,
                    conn=conn,
                )
                conn.rollback()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        # Phase B: Deterministic 2-layer synthesis in Python (0 DB locks, 0 exec/eval)
        active_rules: list[CandidateRuleSpec] = []
        cited_prov_uids: set[UUID] = set()
        for r_ext, r_ver, r_pay_raw in active_rule_rows:
            r_pay = _decode_json_dict(r_pay_raw)
            spec = parse_rule_from_domain_payload(
                r_pay,
                schema_version=str(r_ver),
                fallback_slug=str(r_ext) or None,
            )
            active_rules.append(spec)
            if spec.provenance_entity_uid is not None:
                cited_prov_uids.add(spec.provenance_entity_uid)

        snap_by_event: dict[UUID, SettledTicketSnapshot] = {s.event_id: s for s in cohort}
        covered_ayce_snaps = [
            s for s in cohort if "COVERED_AYCE_DELIVERY" in s.baseline_buckets
        ]

        # Group key: (archetype, bucket, realization_class, prov_uid, prov_label, ci_tag, esc_tier)
        ClusterKey = tuple[str, str, str | None, UUID, str, str | None, str]
        clusters: dict[ClusterKey, list[SettledTicketSnapshot]] = {}
        for ev_raw, b_raw, rc_raw, p_uid_raw, _, p_lbl_raw in prov_event_rows:
            ev_uid = ev_raw if isinstance(ev_raw, UUID) else UUID(str(ev_raw))
            snap = snap_by_event.get(ev_uid)
            if snap is None:
                continue
            p_uid = p_uid_raw if isinstance(p_uid_raw, UUID) else UUID(str(p_uid_raw))
            b_str = str(b_raw)
            rc_str = str(rc_raw) if rc_raw is not None else None
            p_lbl = str(p_lbl_raw)
            ci_tags: tuple[str | None, ...] = (
                tuple(sorted(set(snap.ci_asset_refs))) if snap.ci_asset_refs else (None,)
            )
            for ci_tag in ci_tags:
                key: ClusterKey = (
                    snap.archetype,
                    b_str,
                    rc_str,
                    p_uid,
                    p_lbl,
                    ci_tag,
                    snap.escalation_tier,
                )
                clusters.setdefault(key, []).append(snap)

        valid_window_now = f"[{datetime(2020, 1, 1, tzinfo=UTC).isoformat()},infinity)"
        synthesized: list[_SynthesizedCandidate] = []
        seen_slugs: set[str] = {r.rule_slug for r in active_rules}
        emitted_clause_ci: set[tuple[UUID, str]] = set()

        # Generator 1: Settled ticket clusters (support >= min_cluster_support)
        for key, members in clusters.items():
            if len(members) < request.min_cluster_support:
                continue
            arch, b_str, rc_str, p_uid, p_lbl, ci_tag, esc_tier = key
            if _is_covered_by_active_rules(
                active_rules=active_rules,
                target_bucket=b_str,
                provenance_uid=p_uid,
                ci_tag=ci_tag,
                escalation_tiers=[esc_tier],
            ):
                continue

            cluster_min_hours = min(m.net_hours for m in members).quantize(
                _CENT,
                rounding=ROUND_HALF_UP,
            )
            # Reject clusters conflicting with COVERED_AYCE_DELIVERY tickets
            has_conflict = False
            for cov in covered_ayce_snaps:
                if cov.archetype != arch or cov.escalation_tier != esc_tier:
                    continue
                if cov.net_hours < cluster_min_hours:
                    continue
                if ci_tag is not None and ci_tag not in cov.ci_asset_refs:
                    continue
                has_conflict = True
                break
            if has_conflict:
                continue

            slug_base = _sanitize_rule_slug(
                f"auto_cluster_{p_lbl}_{ci_tag or 'any'}_{esc_tier}"
            )
            slug = slug_base
            if slug in seen_slugs:
                slug = _sanitize_rule_slug(f"{slug_base}_{str(p_uid)[:6]}")
            if slug in seen_slugs:
                continue

            guards = DeclarativeRuleGuards(
                min_hours=cluster_min_hours,
                agreement_archetypes=[cast(AgreementArchetype, arch)],
                notes="auto_discovered_cluster",
            )
            esc_lit = cast(Literal["L1", "L2", "L3"], esc_tier)
            cand_rule = CandidateRuleSpec(
                rule_slug=slug,
                valid_window=valid_window_now,
                escalation_tiers=[esc_lit],
                required_ci_tags=[ci_tag] if ci_tag is not None else None,
                target_bucket=cast(SinkBucket, b_str),
                target_realization_class=cast(RealizationClass | None, rc_str),
                provenance_entity_uid=p_uid,
                markdown_doc=(
                    f"# Auto-Discovered Cluster Rule: `{slug}`\n"
                    f"- Support: {len(members)} settled events citing `{p_lbl}`\n"
                ),
                rule_payload=guards.model_dump(mode="json", exclude_none=True),
            )
            parsed_g = parse_declarative_rule_guards(cand_rule.rule_payload)
            in_mem_matches = sum(
                1
                for s in cohort
                if matches_candidate_rule(
                    priority_level=s.priority_level,
                    escalation_tier=s.escalation_tier,
                    rate_tier=s.rate_tier,
                    ci_asset_refs=s.ci_asset_refs,
                    external_source_model=s.external_source_model,
                    net_hours=s.net_hours,
                    agreement_archetype=s.archetype,
                    rule=cand_rule,
                    parsed_guards=parsed_g,
                )
            )
            if in_mem_matches < request.min_cluster_support:
                continue

            seen_slugs.add(slug)
            if ci_tag is not None:
                emitted_clause_ci.add((p_uid, ci_tag))
            synthesized.append(
                _SynthesizedCandidate(
                    rule=cand_rule,
                    source_kind="SETTLED_TICKET_CLUSTER",
                    support_count=len(members),
                )
            )

        # Generator 2: Empirically matched uncovered scope_exclusion clauses (explicit ci:<slug>)
        for c_uid_raw, c_ext_ref, c_pay_raw, arch_raw in excl_clause_rows:
            c_uid = c_uid_raw if isinstance(c_uid_raw, UUID) else UUID(str(c_uid_raw))
            if c_uid in cited_prov_uids:
                continue
            c_pay = _decode_json_dict(c_pay_raw)
            c_code = str(c_pay.get("clause_code") or c_ext_ref or "clause")
            c_text = str(c_pay.get("sanitized_text", ""))
            arch_str = str(arch_raw)
            ci_tokens = sorted({m.group(1).lower() for m in _CI_TOKEN_RE.finditer(c_text)})
            for ci_tok in ci_tokens:
                if (c_uid, ci_tok) in emitted_clause_ci:
                    continue
                if _is_covered_by_active_rules(
                    active_rules=active_rules,
                    target_bucket="VARIATION_DRAFT_OR_APPROVED",
                    provenance_uid=c_uid,
                    ci_tag=ci_tok,
                    escalation_tiers=["L2", "L3"],
                ):
                    continue

                slug_base = _sanitize_rule_slug(f"auto_excl_{c_code}_{ci_tok}")
                slug = slug_base
                if slug in seen_slugs:
                    slug = _sanitize_rule_slug(f"{slug_base}_{str(c_uid)[:6]}")
                if slug in seen_slugs:
                    continue

                guards = DeclarativeRuleGuards(
                    min_hours=Decimal("1.00"),
                    agreement_archetypes=[cast(AgreementArchetype, arch_str)],
                    notes="auto_discovered_clause",
                )
                cand_rule = CandidateRuleSpec(
                    rule_slug=slug,
                    valid_window=valid_window_now,
                    escalation_tiers=["L2", "L3"],
                    required_ci_tags=[ci_tok],
                    target_bucket="VARIATION_DRAFT_OR_APPROVED",
                    target_realization_class="HARD_EXTERNAL_CASH",
                    provenance_entity_uid=c_uid,
                    markdown_doc=(
                        f"# Auto-Discovered Exclusion Rule: `{slug}`\n"
                        f"- Clause: `{c_code}` (`{ci_tok}`)\n"
                    ),
                    rule_payload=guards.model_dump(mode="json", exclude_none=True),
                )
                parsed_g = parse_declarative_rule_guards(cand_rule.rule_payload)
                in_mem_matches = sum(
                    1
                    for s in cohort
                    if matches_candidate_rule(
                        priority_level=s.priority_level,
                        escalation_tier=s.escalation_tier,
                        rate_tier=s.rate_tier,
                        ci_asset_refs=s.ci_asset_refs,
                        external_source_model=s.external_source_model,
                        net_hours=s.net_hours,
                        agreement_archetype=s.archetype,
                        rule=cand_rule,
                        parsed_guards=parsed_g,
                    )
                )
                if in_mem_matches < 1:
                    continue

                seen_slugs.add(slug)
                emitted_clause_ci.add((c_uid, ci_tok))
                synthesized.append(
                    _SynthesizedCandidate(
                        rule=cand_rule,
                        source_kind="UNCOVERED_CONTRACT_CLAUSE",
                        support_count=in_mem_matches,
                    )
                )

        # Deterministic ranking & max_proposals truncation
        synthesized.sort(key=lambda item: (-item.support_count, item.rule.rule_slug))
        selected = synthesized[: request.max_proposals]

        # Phase C: Harness2Compiler probe + Goldfish diff audit (0 outer DB connections held!)
        compiler = self._get_compiler(p_inst)
        outcomes: list[DiscoveredRuleOutcome] = []
        staged_count = 0
        rejected_count = 0

        for cand in selected:
            try:
                comp_res = compiler.compile_proposal(
                    Harness2CompileRequest(
                        tenant_id=tid,
                        rule=cand.rule,
                        sample_size=request.sample_size,
                    )
                )
                matched_cnt = comp_res.probe_report.tickets_matched_count
                broken_cnt = comp_res.probe_report.previously_approved_broken
                delta_cash = comp_res.probe_report.delta_hard_cash
                if comp_res.staged and matched_cnt >= 1:
                    staged_count += 1
                    outcomes.append(
                        DiscoveredRuleOutcome(
                            rule_slug=cand.rule.rule_slug,
                            source_kind=cand.source_kind,
                            support_count=cand.support_count,
                            staged=True,
                            triage_id=comp_res.triage_id,
                            tickets_matched_count=matched_cnt,
                            previously_approved_broken=broken_cnt,
                            delta_hard_cash=delta_cash,
                        )
                    )
                else:
                    rejected_count += 1
                    reason = comp_res.rejection_reason or (
                        "zero_empirical_probe_matches"
                        if matched_cnt == 0
                        else "rejected_by_harness2"
                    )
                    outcomes.append(
                        DiscoveredRuleOutcome(
                            rule_slug=cand.rule.rule_slug,
                            source_kind=cand.source_kind,
                            support_count=cand.support_count,
                            staged=False,
                            rejection_reason=reason,
                            tickets_matched_count=matched_cnt,
                            previously_approved_broken=broken_cnt,
                            delta_hard_cash=delta_cash,
                        )
                    )
            except (ValidationError, ValueError) as exc:
                rejected_count += 1
                outcomes.append(
                    DiscoveredRuleOutcome(
                        rule_slug=cand.rule.rule_slug,
                        source_kind=cand.source_kind,
                        support_count=cand.support_count,
                        staged=False,
                        rejection_reason=str(exc),
                    )
                )

        elapsed_us = max(1, (time.perf_counter_ns() - t0) // 1000)
        return ProcessDiscoveryResponse(
            tenant_id=tid,
            candidates_evaluated=len(selected),
            staged_count=staged_count,
            rejected_count=rejected_count,
            outcomes=outcomes,
            latency_us=elapsed_us,
        )
