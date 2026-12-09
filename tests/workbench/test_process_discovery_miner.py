"""Phase 3 TDD tests: zero-lock ProcessDiscoveryMiner & Harness2Compiler regression gate."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest

from graphlode.db.errors import TenantContextError
from graphlode.runtime.api import list_triage_queue
from graphlode.runtime.egm_loop import CriticBackend, DeterministicGoldfishCritic
from graphlode.runtime.harness2 import Harness2Compiler
from graphlode.runtime.models import (
    GoldfishVerdict,
    Harness2CompileRequest,
    Harness2CompileResponse,
)
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.models import (
    BehavioralContrastReport,
    CandidateRuleSpec,
    RulePromoteRequest,
)
from graphlode.sandbox.skill_store import SkillProjectionStore
from graphlode.sandbox.undo import RuleUndoOrchestrator
from graphlode.workbench import (
    ProcessDiscoveryMiner,
    ProcessDiscoveryRequest,
)
from tests.conftest import (
    DbEndpoints,
    seed_agreement,
    seed_domain_entity,
    seed_engineer,
    seed_tenant,
    seed_work_event,
)


class _TrackedPool:
    """Wraps a 1-connection pool to prove 0 checked-out connections during compile_proposal."""

    def __init__(self, inner: ConnectionCheckoutPool) -> None:
        self._inner = inner
        self.active_checkouts = 0

    @property
    def dsn(self) -> str:
        return self._inner.dsn

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[Any]]:
        self.active_checkouts += 1
        try:
            with self._inner.connection() as conn:
                yield conn
        finally:
            self.active_checkouts -= 1

    def close(self) -> None:
        self._inner.close()


class _SpyHarness2Compiler(Harness2Compiler):
    """Asserts 0 active DB checkouts on entry to compile_proposal and tests ValueError guard."""

    def __init__(
        self,
        tracked_pool: _TrackedPool,
        *,
        critic: CriticBackend | None = None,
        raise_on_slug_substring: str | None = None,
    ) -> None:
        super().__init__(tracked_pool, critic=critic)  # type: ignore[arg-type]
        self._tracked_pool = tracked_pool
        self._raise_on = raise_on_slug_substring
        self.observed_checkouts_on_entry: list[int] = []

    def compile_proposal(self, request: Harness2CompileRequest) -> Harness2CompileResponse:
        self.observed_checkouts_on_entry.append(self._tracked_pool.active_checkouts)
        assert self._tracked_pool.active_checkouts == 0
        if self._raise_on and self._raise_on in request.rule.rule_slug:
            raise ValueError("simulated_concurrent_provenance_supersession")
        return super().compile_proposal(request)


class _RejectSlugCritic(DeterministicGoldfishCritic):
    """Custom CriticBackend returning CHECK_REQUIRED on a specific slug substring."""

    def __init__(self, reject_substring: str) -> None:
        self._reject = reject_substring

    def verify_rule_diff(
        self,
        *,
        tenant_id: str,
        rule: CandidateRuleSpec,
        probe_report: BehavioralContrastReport,
        parent_rule: CandidateRuleSpec | None,
        provenance_entity: Mapping[str, Any] | None,
    ) -> GoldfishVerdict:
        if self._reject in rule.rule_slug:
            return GoldfishVerdict(
                verdict="CHECK_REQUIRED",
                rationale="critic_flagged_overbroad_rule",
            )
        return super().verify_rule_diff(
            tenant_id=tenant_id,
            rule=rule,
            probe_report=probe_report,
            parent_rule=parent_rule,
            provenance_entity=provenance_entity,
        )


def _insert_settled_batch(
    cur: psycopg.Cursor[Any],
    *,
    tenant_id: str,
    event_id: uuid.UUID,
    agreement_id: uuid.UUID,
    engineer_id: str,
    sink_bucket: str,
    realization_class: str | None,
    hours: Decimal,
    economic_value: Decimal,
    provenance_entity_uid: uuid.UUID | None,
    escalation_tier: str = "L1",
    ci_asset_refs: list[str] | None = None,
) -> None:
    cur.execute(
        """
        UPDATE graphlode.work_events
           SET escalation_tier = %s,
               ci_asset_refs = %s::text[]
         WHERE tenant_id = %s AND event_id = %s;
        """,
        (escalation_tier, ci_asset_refs or [], tenant_id, event_id),
    )
    batch_id = uuid.uuid4()
    cur.execute(
        """
        INSERT INTO graphlode.conservation_ledger (
            tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
            engineer_id, bucket, realization_class, debit_hours, credit_hours,
            economic_value, provenance_entity_uid, prev_hash, row_hash
        ) VALUES
            (%s, %s, 0, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', NULL,
             0.00, %s::numeric, 0.00, NULL, repeat('0', 64), repeat('0', 64)),
            (%s, %s, 0, %s, %s, %s, %s, %s,
             %s::numeric, 0.00, %s::numeric, %s, repeat('0', 64), repeat('0', 64));
        """,
        (
            batch_id,
            tenant_id,
            event_id,
            agreement_id,
            engineer_id,
            hours,
            batch_id,
            tenant_id,
            event_id,
            agreement_id,
            engineer_id,
            sink_bucket,
            realization_class,
            hours,
            economic_value,
            provenance_entity_uid,
        ),
    )
    cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
    cur.execute("SET CONSTRAINTS ALL DEFERRED;")


def test_process_discovery_miner_zero_lock_pool1_cluster_and_clause_mining(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    suffix = uuid.uuid4().hex[:6]
    tid = f"wb_mine_{suffix}"
    eng_id = f"eng_mine_{suffix}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id, allowed_tenant_ids=[tid], loaded_hourly_cost="110")

    raw_pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=1)
    tracked_pool = _TrackedPool(raw_pool)
    try:
        long_ci_tag = "ci:ad-forest-schema-migration-prod-cluster-sydney-01-very-long-tag-name"
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn,
            conn.cursor() as cur,
        ):
            seed_tenant(cur, tenant_id=tid, currency_code="AUD")
            agr_id = seed_agreement(
                cur,
                tenant_id=tid,
                external_agreement_ref="SO-AU-MINE",
                archetype="AYCE",
                ruleset_status="SDM_SIGNED_OFF",
            )

            # Active Clause 4.2.1A for cluster 1 (long punctuated slug clamping test)
            clause_cluster_uid = seed_domain_entity(
                cur,
                tenant_id=tid,
                entity_type="contract_clause",
                external_entity_ref="SO-AU-MINE:clause:4.2.1A",
                valid_window="[-infinity,infinity)",
            )
            cur.execute(
                """
                UPDATE graphlode.domain_entities
                   SET canonical_payload = %s::jsonb
                 WHERE tenant_id = %s AND entity_uid = %s;
                """,
                (
                    json.dumps(
                        {
                            "external_agreement_ref": "SO-AU-MINE",
                            "clause_code": "4.2.1A",
                            "clause_category": "scope_exclusion",
                            "sanitized_text": "Active Directory forest migrations excluded.",
                        }
                    ),
                    tid,
                    clause_cluster_uid,
                ),
            )

            # Active internal waiver for goodwill cluster 2 (will be flagged by custom critic)
            waiver_uid = seed_domain_entity(
                cur,
                tenant_id=tid,
                entity_type="waiver",
                external_entity_ref="msg:waiver-gw",
                valid_window="[-infinity,infinity)",
            )
            cur.execute(
                """
                UPDATE graphlode.domain_entities
                   SET canonical_payload = %s::jsonb
                 WHERE tenant_id = %s AND entity_uid = %s;
                """,
                (
                    json.dumps(
                        {
                            "author_is_internal_staff": True,
                            "sanitized_text": "Approved QBR goodwill for ci:san-upgrade",
                        }
                    ),
                    tid,
                    waiver_uid,
                ),
            )

            # Uncovered scope_exclusion Clause 7.1 referencing ci:erp-cutover (has 1 settled match)
            clause_uncov_matched_uid = seed_domain_entity(
                cur,
                tenant_id=tid,
                entity_type="contract_clause",
                external_entity_ref="SO-AU-MINE:clause:7.1",
                valid_window="[-infinity,infinity)",
            )
            cur.execute(
                """
                UPDATE graphlode.domain_entities
                   SET canonical_payload = %s::jsonb
                 WHERE tenant_id = %s AND entity_uid = %s;
                """,
                (
                    json.dumps(
                        {
                            "external_agreement_ref": "SO-AU-MINE",
                            "clause_code": "7.1",
                            "clause_category": "scope_exclusion",
                            "sanitized_text": "Out-of-scope ERP cutover on ci:erp-cutover.",
                        }
                    ),
                    tid,
                    clause_uncov_matched_uid,
                ),
            )

            # Uncovered scope_exclusion Clause 8.9 referencing ci:zero-match (0 tickets -> skip)
            clause_uncov_zero_uid = seed_domain_entity(
                cur,
                tenant_id=tid,
                entity_type="contract_clause",
                external_entity_ref="SO-AU-MINE:clause:8.9",
                valid_window="[-infinity,infinity)",
            )
            cur.execute(
                """
                UPDATE graphlode.domain_entities
                   SET canonical_payload = %s::jsonb
                 WHERE tenant_id = %s AND entity_uid = %s;
                """,
                (
                    json.dumps(
                        {
                            "external_agreement_ref": "SO-AU-MINE",
                            "clause_code": "8.9",
                            "clause_category": "scope_exclusion",
                            "sanitized_text": "Decommissioned mainframe ci:zero-match excluded.",
                        }
                    ),
                    tid,
                    clause_uncov_zero_uid,
                ),
            )

            # Already-covered Clause 5.5 (active rule_revision exists -> skipped!)
            clause_already_cov_uid = seed_domain_entity(
                cur,
                tenant_id=tid,
                entity_type="contract_clause",
                external_entity_ref="SO-AU-MINE:clause:5.5",
                valid_window="[-infinity,infinity)",
            )
            cur.execute(
                """
                UPDATE graphlode.domain_entities
                   SET canonical_payload = %s::jsonb
                 WHERE tenant_id = %s AND entity_uid = %s;
                """,
                (
                    json.dumps(
                        {
                            "external_agreement_ref": "SO-AU-MINE",
                            "clause_code": "5.5",
                            "clause_category": "scope_exclusion",
                            "sanitized_text": "Exchange hybrid ci:exchange-hyb excluded.",
                        }
                    ),
                    tid,
                    clause_already_cov_uid,
                ),
            )

            # Superseded Clause 9.9 (settled tickets exist, then clause superseded -> skipped!)
            clause_superseded_uid = seed_domain_entity(
                cur,
                tenant_id=tid,
                entity_type="contract_clause",
                external_entity_ref="SO-AU-MINE:clause:9.9",
                valid_window="[-infinity,infinity)",
            )

            # Cluster 1: 3 L3 variation tickets on long_ci_tag >= 2.00h (passes & stages!)
            for idx, hrs in enumerate((Decimal("2.00"), Decimal("3.00"), Decimal("2.50"))):
                ev = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref=f"AD-{idx}",
                )
                _insert_settled_batch(
                    cur,
                    tenant_id=tid,
                    event_id=ev,
                    agreement_id=agr_id,
                    engineer_id=eng_id,
                    sink_bucket="VARIATION_DRAFT_OR_APPROVED",
                    realization_class="HARD_EXTERNAL_CASH",
                    hours=hrs,
                    economic_value=hrs * Decimal("220.00"),
                    provenance_entity_uid=clause_cluster_uid,
                    escalation_tier="L3",
                    ci_asset_refs=[long_ci_tag],
                )

            # Cluster 2: 2 L2 goodwill tickets on ci:san-upgrade (critic rejects -> staged=False)
            for idx in range(2):
                ev = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref=f"SAN-{idx}",
                )
                _insert_settled_batch(
                    cur,
                    tenant_id=tid,
                    event_id=ev,
                    agreement_id=agr_id,
                    engineer_id=eng_id,
                    sink_bucket="QBR_GOODWILL_LEDGER",
                    realization_class="QBR_GOODWILL_MEMO",
                    hours=Decimal("1.50"),
                    economic_value=Decimal("330.00"),
                    provenance_entity_uid=waiver_uid,
                    escalation_tier="L2",
                    ci_asset_refs=["ci:san-upgrade"],
                )

            # Cluster 3 (Noisy): 2 L2 variation tickets on ci:shared-noisy PLUS 1 covered AYCE L2
            # ticket on ci:shared-noisy -> skipped/rejected so previously_approved_broken stays 0!
            for idx in range(2):
                ev = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref=f"NOISY-VAR-{idx}",
                )
                _insert_settled_batch(
                    cur,
                    tenant_id=tid,
                    event_id=ev,
                    agreement_id=agr_id,
                    engineer_id=eng_id,
                    sink_bucket="VARIATION_DRAFT_OR_APPROVED",
                    realization_class="HARD_EXTERNAL_CASH",
                    hours=Decimal("2.00"),
                    economic_value=Decimal("440.00"),
                    provenance_entity_uid=clause_cluster_uid,
                    escalation_tier="L2",
                    ci_asset_refs=["ci:shared-noisy"],
                )
            ev_cov = seed_work_event(
                cur,
                tenant_id=tid,
                agreement_id=agr_id,
                external_event_ref="NOISY-AYCE-COV",
            )
            _insert_settled_batch(
                cur,
                tenant_id=tid,
                event_id=ev_cov,
                agreement_id=agr_id,
                engineer_id=eng_id,
                sink_bucket="COVERED_AYCE_DELIVERY",
                realization_class=None,
                hours=Decimal("3.00"),
                economic_value=Decimal("0.00"),
                provenance_entity_uid=None,
                escalation_tier="L2",
                ci_asset_refs=["ci:shared-noisy"],
            )

            # 1 settled L3 variation ticket on ci:erp-cutover (below cluster support=2, so picked
            # up by Generator #2 UNCOVERED_CONTRACT_CLAUSE with empirical match == 1!)
            ev_erp = seed_work_event(
                cur,
                tenant_id=tid,
                agreement_id=agr_id,
                external_event_ref="ERP-SINGLE-1",
            )
            _insert_settled_batch(
                cur,
                tenant_id=tid,
                event_id=ev_erp,
                agreement_id=agr_id,
                engineer_id=eng_id,
                sink_bucket="VARIATION_DRAFT_OR_APPROVED",
                realization_class="HARD_EXTERNAL_CASH",
                hours=Decimal("2.00"),
                economic_value=Decimal("440.00"),
                provenance_entity_uid=clause_uncov_matched_uid,
                escalation_tier="L3",
                ci_asset_refs=["ci:erp-cutover"],
            )

            # 2 settled variation tickets on already-covered ci:exchange-hyb
            for idx in range(2):
                ev = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref=f"EXCH-{idx}",
                )
                _insert_settled_batch(
                    cur,
                    tenant_id=tid,
                    event_id=ev,
                    agreement_id=agr_id,
                    engineer_id=eng_id,
                    sink_bucket="VARIATION_DRAFT_OR_APPROVED",
                    realization_class="HARD_EXTERNAL_CASH",
                    hours=Decimal("2.00"),
                    economic_value=Decimal("440.00"),
                    provenance_entity_uid=clause_already_cov_uid,
                    escalation_tier="L3",
                    ci_asset_refs=["ci:exchange-hyb"],
                )

            # 2 settled variation tickets on clause_superseded_uid, then mark clause superseded!
            for idx in range(2):
                ev = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref=f"SUP-{idx}",
                )
                _insert_settled_batch(
                    cur,
                    tenant_id=tid,
                    event_id=ev,
                    agreement_id=agr_id,
                    engineer_id=eng_id,
                    sink_bucket="VARIATION_DRAFT_OR_APPROVED",
                    realization_class="HARD_EXTERNAL_CASH",
                    hours=Decimal("2.00"),
                    economic_value=Decimal("440.00"),
                    provenance_entity_uid=clause_superseded_uid,
                    escalation_tier="L3",
                    ci_asset_refs=["ci:superseded-old"],
                )
            cur.execute(
                """
                UPDATE graphlode.domain_entities
                   SET tx_superseded_at = now()
                 WHERE tenant_id = %s AND entity_uid = %s;
                """,
                (tid, clause_superseded_uid),
            )
            conn.commit()

        # Promote active rule covering ci:exchange-hyb so ProcessDiscoveryMiner skips it
        skill_store = SkillProjectionStore(tmp_path)
        undo_orch = RuleUndoOrchestrator(raw_pool, skill_store=skill_store)
        prom_exch = undo_orch.promote_rule(
            RulePromoteRequest(
                tenant_id=tid,
                actor="sdm@msp.au",
                rule=CandidateRuleSpec(
                    rule_slug="existing_exchange_hyb_rule",
                    required_ci_tags=["ci:exchange-hyb"],
                    escalation_tiers=["L3"],
                    target_bucket="VARIATION_DRAFT_OR_APPROVED",
                    target_realization_class="HARD_EXTERNAL_CASH",
                    provenance_entity_uid=clause_already_cov_uid,
                ),
            )
        )
        assert prom_exch.promoted is True

        spy_h2 = _SpyHarness2Compiler(
            tracked_pool,
            critic=_RejectSlugCritic("san_upgrade"),
        )
        miner = ProcessDiscoveryMiner(
            tracked_pool,  # type: ignore[arg-type]
            harness2_compiler=spy_h2,
        )

        # Guards: GL007 invalid slug & 404 nonexistent tenant
        with pytest.raises(TenantContextError):
            miner.mine_proposals("BAD-SLUG!", ProcessDiscoveryRequest())
        with pytest.raises(LookupError):
            miner.mine_proposals(f"missing_mine_{suffix}", ProcessDiscoveryRequest())

        resp = miner.mine_proposals(
            tid,
            ProcessDiscoveryRequest(min_cluster_support=2, max_proposals=10, sample_size=50),
        )
        # 0 DB connections were checked out whenever Harness2Compiler.compile_proposal was entered!
        assert spy_h2.observed_checkouts_on_entry
        assert all(c == 0 for c in spy_h2.observed_checkouts_on_entry)

        # Every synthesized rule_slug matches ^[a-z0-9_]{3,64}$
        slug_re = re.compile(r"^[a-z0-9_]{3,64}$")
        for out in resp.outcomes:
            assert slug_re.match(out.rule_slug), f"Invalid slug: {out.rule_slug}"

        staged = [o for o in resp.outcomes if o.staged]
        rejected = [o for o in resp.outcomes if not o.staged]
        assert resp.staged_count == len(staged) == 2
        assert resp.rejected_count == len(rejected) >= 1
        assert {o.source_kind for o in staged} == {
            "SETTLED_TICKET_CLUSTER",
            "UNCOVERED_CONTRACT_CLAUSE",
        }
        assert all(o.previously_approved_broken == 0 for o in staged)
        assert all(o.tickets_matched_count >= 1 for o in staged)

        # Zero-match Clause 8.9 (ci:zero-match), already-covered ci:exchange-hyb, and superseded
        # ci:superseded-old were NOT staged!
        staged_slugs = " ".join(o.rule_slug for o in staged)
        assert "zero_match" not in staged_slugs
        assert "exchange_hyb" not in staged_slugs
        assert "superseded_old" not in staged_slugs

        # Critic-rejected san_upgrade was captured cleanly as staged=False
        assert any("san_upgrade" in o.rule_slug and not o.staged for o in resp.outcomes)

        # Confirm zero silent promotions into domain_entities (only 1 pre-existing rule_revision)
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as vconn,
            vconn.cursor() as vcur,
        ):
            vcur.execute(
                "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                (tid,),
            )
            vcur.execute(
                """
                SELECT count(*)
                  FROM graphlode.domain_entities
                 WHERE tenant_id = %s
                   AND entity_type = 'rule_revision'
                   AND tx_superseded_at IS NULL;
                """,
                (tid,),
            )
            assert vcur.fetchone() == (1,)
            vconn.rollback()

        tq_open = list_triage_queue(
            raw_pool,
            tenant_id=tid,
            status="OPEN",
            queue_kind="HARNESS2_RULE_PROPOSAL",
            limit=20,
        )
        assert len(tq_open.items) == 2

        # Also verify per-candidate ValueError capture in Phase C does not abort the batch
        err_miner = ProcessDiscoveryMiner(
            tracked_pool,  # type: ignore[arg-type]
            harness2_compiler=_SpyHarness2Compiler(
                tracked_pool,
                raise_on_slug_substring="erp_cutover",
            ),
        )
        err_resp = err_miner.mine_proposals(
            tid,
            ProcessDiscoveryRequest(min_cluster_support=2, max_proposals=10, sample_size=50),
        )
        assert any(
            "erp_cutover" in o.rule_slug
            and not o.staged
            and o.rejection_reason is not None
            and "simulated_concurrent_provenance_supersession" in o.rejection_reason
            for o in err_resp.outcomes
        )
    finally:
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = %s;",
                (eng_id,),
            )
        tracked_pool.close()
