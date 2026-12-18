"""Zero-I/O Connector #1: project scrubbed Odoo 19 bundles into `graphlode_brain`."""

from __future__ import annotations

from collections.abc import Sequence

from graphlode.adapters.models import CanonicalIngestionBundle
from graphlode.brain.models import (
    MAX_BRAIN_DOCS_PER_BATCH,
    MAX_BRAIN_EDGES_PER_BATCH,
    MAX_BRAIN_NODES_PER_BATCH,
    MAX_EVIDENCE_BODY_BYTES,
    BrainEdgeIn,
    BrainEvidenceDocIn,
    BrainIngestResponse,
    BrainNodeIn,
    CanonicalBrainIngestionBundle,
    ScrubAttestation,
)
from graphlode.brain.store import upsert_brain_bundle
from graphlode.db.tx import validate_access_scopes
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.outbox import validate_tenant_slug


def _truncate_utf8(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def _resolve_target_tenant(bundle: CanonicalIngestionBundle, tenant_id: str | None) -> str:
    if tenant_id is not None:
        return validate_tenant_slug(tenant_id)
    found: set[str] = set()
    for t in bundle.tenants:
        found.add(t.tenant_id)
    for a in bundle.agreements:
        found.add(a.tenant_id)
    for w in bundle.work_events:
        found.add(w.tenant_id)
    for ts in bundle.timesheets:
        found.add(ts.tenant_id)
    for cl in bundle.clauses:
        found.add(cl.tenant_id)
    for ch in bundle.chatter_notes:
        found.add(ch.tenant_id)
    if len(found) != 1:
        raise ValueError(
            "Expected exactly 1 tenant_id in bundle when tenant_id is omitted; "
            f"found {sorted(found)}"
        )
    return validate_tenant_slug(next(iter(found)))


def project_odoo_bundle_to_brain(
    bundle: CanonicalIngestionBundle,
    *,
    tenant_id: str | None = None,
    access_scope: str = "org:default",
    scrub_attestation: ScrubAttestation | None = None,
) -> list[CanonicalBrainIngestionBundle]:
    """Deterministically project a scrubbed Odoo 19 bundle into chunked Brain ingestion batches.

    Zero network or disk I/O; operates solely on the already-parsed/scrubbed Pydantic bundle.
    All projected Tier-2 evidence documents default fail-closed (`is_internal_only=True`).
    """
    tid = _resolve_target_tenant(bundle, tenant_id)
    scope = validate_access_scopes((access_scope,))[0]
    src_sys = bundle.external_system

    nodes_map: dict[str, BrainNodeIn] = {}
    edges_map: dict[str, BrainEdgeIn] = {}
    docs_map: dict[str, BrainEvidenceDocIn] = {}

    def _put_node(node: BrainNodeIn) -> None:
        nodes_map[node.node_id] = node

    # 1. Root Account node(s) from CanonicalTenant
    account_node_id = f"account:{tid}"
    matching_tenants = [t for t in bundle.tenants if t.tenant_id == tid]
    if matching_tenants:
        t0 = matching_tenants[0]
        _put_node(
            BrainNodeIn(
                node_id=account_node_id,
                node_type="Account",
                external_id=t0.external_tenant_ref,
                display_name=t0.tenant_id,
                attributes={
                    "commercial_partner_id": t0.commercial_partner_id,
                    "currency_code": t0.currency_code,
                    "work_calendar_code": t0.work_calendar_code,
                    "timezone_iana": t0.timezone_iana,
                    "regulatory_profile": list(t0.regulatory_profile),
                    "required_clearances": list(t0.required_clearances),
                },
                source_system=src_sys,
                access_scope=scope,
            )
        )
    else:
        _put_node(
            BrainNodeIn(
                node_id=account_node_id,
                node_type="Account",
                external_id=tid,
                display_name=tid,
                attributes={},
                source_system=src_sys,
                access_scope=scope,
            )
        )

    # 2. Engineer User nodes (scoped to tenant roster if allowed_tenant_ids matches or is None)
    for eng in bundle.engineers:
        if eng.allowed_tenant_ids is not None and tid not in eng.allowed_tenant_ids:
            continue
        uid = f"user:{eng.engineer_id}"
        _put_node(
            BrainNodeIn(
                node_id=uid,
                node_type="User",
                external_id=eng.engineer_id,
                display_name=eng.engineer_id,
                attributes={
                    "external_engineer_ref": eng.external_engineer_ref,
                    "skill_tags": list(eng.skill_tags),
                    "held_clearances": list(eng.held_clearances),
                    "shift_minutes_free": eng.shift_minutes_free,
                    "loaded_hourly_cost": str(eng.loaded_hourly_cost),
                },
                source_system=eng.external_system,
                access_scope=scope,
            )
        )

    # 3. Agreement nodes + BELONGS_TO_ACCOUNT edges
    for ag in bundle.agreements:
        if ag.tenant_id != tid:
            continue
        ag_nid = f"agreement:{ag.external_agreement_ref}"
        _put_node(
            BrainNodeIn(
                node_id=ag_nid,
                node_type="Agreement",
                external_id=ag.external_agreement_ref,
                display_name=f"{ag.archetype} Agreement ({ag.external_agreement_ref})",
                attributes={
                    "archetype": ag.archetype,
                    "monthly_mrr": str(ag.monthly_mrr),
                    "target_ehr_floor": str(ag.target_ehr_floor),
                    "prepaid_hours_cap": str(ag.prepaid_hours_cap),
                    "rate_card_matrix": {k: str(v) for k, v in ag.rate_card_matrix.items()},
                    "prepaid_reset_cadence": ag.prepaid_reset_cadence,
                    "valid_from": ag.valid_from.isoformat(),
                    "valid_to": ag.valid_to.isoformat() if ag.valid_to else None,
                    "account_id": tid,
                },
                source_system=ag.external_system,
                access_scope=scope,
            )
        )
        eid = f"edge:belongs:{ag.external_agreement_ref}"
        edges_map[eid] = BrainEdgeIn(
            edge_id=eid,
            src_node_id=ag_nid,
            dst_node_id=account_node_id,
            edge_type="BELONGS_TO_ACCOUNT",
            attributes={"archetype": ag.archetype},
            event_ts=ag.valid_from,
            source_system=ag.external_system,
            access_scope=scope,
        )

    # 4. WorkEvent nodes + UNDER_AGREEMENT edges
    for we in bundle.work_events:
        if we.tenant_id != tid:
            continue
        we_nid = f"work_event:{we.external_event_ref}"
        we_attrs: dict[str, object] = {
            "source_model": we.external_source_model,
            "priority_level": we.priority_level,
            "escalation_tier": we.escalation_tier,
            "service_timestamp": we.service_timestamp.isoformat(),
            "authoritative_sla_due_at": (
                we.authoritative_sla_due_at.isoformat() if we.authoritative_sla_due_at else None
            ),
            "ci_asset_refs": list(we.ci_asset_refs),
            "account_id": tid,
            **we.custom_fields,
        }
        _put_node(
            BrainNodeIn(
                node_id=we_nid,
                node_type="WorkEvent",
                external_id=we.external_event_ref,
                display_name=f"{we.external_source_model} {we.external_event_ref}",
                attributes=we_attrs,
                source_system=we.external_system,
                access_scope=scope,
            )
        )
        if we.external_agreement_ref:
            ag_nid = f"agreement:{we.external_agreement_ref}"
            if ag_nid in nodes_map:
                eid = f"edge:under_ag:{we.external_event_ref}"
                edges_map[eid] = BrainEdgeIn(
                    edge_id=eid,
                    src_node_id=we_nid,
                    dst_node_id=ag_nid,
                    edge_type="UNDER_AGREEMENT",
                    attributes={"priority_level": we.priority_level},
                    event_ts=we.service_timestamp,
                    source_system=we.external_system,
                    access_scope=scope,
                )

    # 5. Timesheet LOGGED_TIME edges (auto-ensure stub User & WorkEvent nodes so FK never fails)
    for ts in bundle.timesheets:
        if ts.tenant_id != tid:
            continue
        user_nid = f"user:{ts.engineer_id}"
        if user_nid not in nodes_map:
            _put_node(
                BrainNodeIn(
                    node_id=user_nid,
                    node_type="User",
                    external_id=ts.engineer_id,
                    display_name=ts.engineer_id,
                    attributes={},
                    source_system=ts.external_system,
                    access_scope=scope,
                )
            )
        we_nid = f"work_event:{ts.external_event_ref}"
        if we_nid not in nodes_map:
            _put_node(
                BrainNodeIn(
                    node_id=we_nid,
                    node_type="WorkEvent",
                    external_id=ts.external_event_ref,
                    display_name=f"{ts.external_source_model} {ts.external_event_ref}",
                    attributes={"source_model": ts.external_source_model, "account_id": tid},
                    source_system=ts.external_system,
                    access_scope=scope,
                )
            )
        eid = f"edge:ts:{ts.external_timesheet_ref}"
        edges_map[eid] = BrainEdgeIn(
            edge_id=eid,
            src_node_id=user_nid,
            dst_node_id=we_nid,
            edge_type="LOGGED_TIME",
            attributes={"hours": str(ts.hours), "source_model": ts.external_source_model},
            event_ts=ts.service_timestamp,
            source_system=ts.external_system,
            access_scope=scope,
        )

    # 6. ContractClause Tier-2 evidence_docs (fail-closed is_internal_only=True)
    for cl in bundle.clauses:
        if cl.tenant_id != tid:
            continue
        ag_nid = f"agreement:{cl.external_agreement_ref}"
        linked_nid = ag_nid if ag_nid in nodes_map else None
        ev_id = f"ev:clause:{cl.external_clause_ref}"
        docs_map[ev_id] = BrainEvidenceDocIn(
            evidence_id=ev_id,
            source_system=cl.external_system,
            doc_type="ContractClause",
            external_id=cl.external_clause_ref,
            title=f"{cl.clause_code} ({cl.clause_category})",
            body_text=_truncate_utf8(cl.sanitized_text, MAX_EVIDENCE_BODY_BYTES),
            linked_node_id=linked_nid,
            author=None,
            doc_ts=cl.valid_from,
            is_internal_only=True,
            metadata={
                "clause_code": cl.clause_code,
                "clause_category": cl.clause_category,
                "language": cl.language,
                "clause_role": cl.clause_role,
                "clause_origin": cl.clause_origin,
                "rate_overrides": {k: str(v) for k, v in cl.rate_overrides.items()},
                "valid_to": cl.valid_to.isoformat() if cl.valid_to else None,
            },
            access_scope=scope,
        )

    # 7. ChatterNote / WaiverNote Tier-2 evidence_docs (preserving author_is_internal_staff)
    for ch in bundle.chatter_notes:
        if ch.tenant_id != tid:
            continue
        ch_linked_nid: str | None = None
        if ch.external_event_ref:
            cand = f"work_event:{ch.external_event_ref}"
            if cand in nodes_map:
                ch_linked_nid = cand
        if ch_linked_nid is None and ch.external_agreement_ref:
            cand = f"agreement:{ch.external_agreement_ref}"
            if cand in nodes_map:
                ch_linked_nid = cand

        doc_type = "WaiverNote" if ch.entity_kind == "waiver" else "ChatterNote"
        ev_id = f"ev:chatter:{ch.external_message_ref}"
        meta: dict[str, object] = {
            "author_is_internal_staff": ch.author_is_internal_staff,
            "author_employee_ref": ch.author_employee_ref,
            "entity_kind": ch.entity_kind,
            "waived_clause_ref": ch.waived_clause_ref,
            "content_sha256": ch.content_sha256,
            "external_source_model": ch.external_source_model,
        }
        if ch.valid_to is not None:
            meta["expires_at"] = ch.valid_to.isoformat()

        docs_map[ev_id] = BrainEvidenceDocIn(
            evidence_id=ev_id,
            source_system=ch.external_system,
            doc_type=doc_type,
            external_id=ch.external_message_ref,
            title=f"{doc_type} ({ch.external_message_ref})",
            body_text=_truncate_utf8(ch.sanitized_text, MAX_EVIDENCE_BODY_BYTES),
            linked_node_id=ch_linked_nid,
            author=ch.author_employee_ref,
            doc_ts=ch.valid_from,
            is_internal_only=True,
            metadata=meta,
            access_scope=scope,
        )

    # Chunk cleanly to honor per-RPC batch ceilings (nodes first, then edges & docs)
    all_nodes = [nodes_map[k] for k in sorted(nodes_map)]
    all_edges = [edges_map[k] for k in sorted(edges_map)]
    all_docs = [docs_map[k] for k in sorted(docs_map)]

    batches: list[CanonicalBrainIngestionBundle] = []
    if (
        len(all_nodes) <= MAX_BRAIN_NODES_PER_BATCH
        and len(all_edges) <= MAX_BRAIN_EDGES_PER_BATCH
        and len(all_docs) <= MAX_BRAIN_DOCS_PER_BATCH
    ):
        batches.append(
            CanonicalBrainIngestionBundle(
                tenant_id=tid,
                source_system=src_sys,
                scrub_attestation=scrub_attestation,
                nodes=all_nodes,
                edges=all_edges,
                evidence_docs=all_docs,
            )
        )
        return batches

    for i in range(0, len(all_nodes), MAX_BRAIN_NODES_PER_BATCH):
        batches.append(
            CanonicalBrainIngestionBundle(
                tenant_id=tid,
                source_system=src_sys,
                scrub_attestation=scrub_attestation,
                nodes=all_nodes[i : i + MAX_BRAIN_NODES_PER_BATCH],
            )
        )
    for i in range(0, len(all_edges), MAX_BRAIN_EDGES_PER_BATCH):
        batches.append(
            CanonicalBrainIngestionBundle(
                tenant_id=tid,
                source_system=src_sys,
                scrub_attestation=scrub_attestation,
                edges=all_edges[i : i + MAX_BRAIN_EDGES_PER_BATCH],
            )
        )
    for i in range(0, len(all_docs), MAX_BRAIN_DOCS_PER_BATCH):
        batches.append(
            CanonicalBrainIngestionBundle(
                tenant_id=tid,
                source_system=src_sys,
                scrub_attestation=scrub_attestation,
                evidence_docs=all_docs[i : i + MAX_BRAIN_DOCS_PER_BATCH],
            )
        )
    return batches


def ingest_odoo_bundle_into_brain(
    pool: ConnectionCheckoutPool,
    bundle: CanonicalIngestionBundle,
    *,
    tenant_id: str | None = None,
    access_scope: str = "org:default",
    scrub_attestation: ScrubAttestation | None = None,
    actor: str = "connector:odoo_projector",
    access_scopes: Sequence[str] | None = None,
) -> BrainIngestResponse:
    """Project an Odoo 19 bundle and upsert all batches into `graphlode_brain`."""
    batches = project_odoo_bundle_to_brain(
        bundle,
        tenant_id=tenant_id,
        access_scope=access_scope,
        scrub_attestation=scrub_attestation,
    )
    total_nodes = 0
    total_edges = 0
    total_docs = 0
    last_resp: BrainIngestResponse | None = None
    for batch in batches:
        last_resp = upsert_brain_bundle(
            pool,
            batch,
            actor=actor,
            access_scopes=access_scopes,
        )
        total_nodes += last_resp.nodes_upserted
        total_edges += last_resp.edges_upserted
        total_docs += last_resp.docs_upserted

    assert last_resp is not None
    return BrainIngestResponse(
        tenant_id=last_resp.tenant_id,
        nodes_upserted=total_nodes,
        edges_upserted=total_edges,
        docs_upserted=total_docs,
        audit_seq=last_resp.audit_seq,
        entry_hash=last_resp.entry_hash,
    )
