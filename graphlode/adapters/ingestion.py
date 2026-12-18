"""Four-role micro-batch persistence and closed 5-label Apache AGE MERGE coordinator."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import psycopg

from graphlode.adapters.embeddings import (
    DeterministicHashEmbeddingProvider,
    EmbeddingProvider,
    EmbeddingTransportError,
)
from graphlode.adapters.models import (
    ArchiveIngestResponse,
    CanonicalAgreement,
    CanonicalChatterNote,
    CanonicalContractClause,
    CanonicalEngineer,
    CanonicalIngestionBundle,
    CanonicalTimesheetEntry,
    CanonicalWorkEvent,
    ControlStaffRosterItem,
    ControlStaffRosterResponse,
    EngineerCostBatchUpdateRequest,
    EngineerCostBatchUpdateResponse,
    IngestionDiagnostic,
    OdooSyncRequest,
    OdooSyncResponse,
    StaffApproverBatchRequest,
    StaffApproverBatchResponse,
    StaffRole,
    StudioMappingUpsertRequest,
    StudioMappingUpsertResponse,
    SyncCursorRecord,
    SyncCursorsResponse,
    normalize_partner_ref,
)
from graphlode.adapters.odoo_rpc import ExternalOdooAdapter
from graphlode.adapters.studio_mapper import load_tenant_mappings
from graphlode.db.errors import ConstraintDetail, WaiverExpiredError, map_psycopg_error
from graphlode.db.tx import LOCK_DOMAIN_METADATA
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.outbox import validate_tenant_slug

# Closed 5-constant ASCII vertex-label bijection (never interpolate raw entity_type into Cypher)
ENTITY_TYPE_TO_AGE_VLABEL: Final[dict[str, str]] = {
    "contract_clause": "ContractClause",
    "waiver": "Waiver",
    "chatter_promise": "ChatterPromise",
    "runbook": "Runbook",
}
# High-volume leaf entity types stored solely in PostgreSQL JSONB (skip AGE mirroring, C-M08)
_SKIP_AGE_MIRROR_ENTITY_TYPES: Final[frozenset[str]] = frozenset(
    {
        "timesheet_entry",
        "chatter_message",
        "x_studio_mapping",
        "ingestion_diagnostic_report",
    }
)


class AgreementWindowConflictError(Exception):
    """Raised when an incoming contract window overlaps >1 historical agreements."""


def _resolve_age_vlabel(entity_type: str) -> str:
    return ENTITY_TYPE_TO_AGE_VLABEL.get(entity_type, "DomainEntity")


def _format_tstzrange(valid_from: datetime, valid_to: datetime | None) -> str:
    end_str = valid_to.isoformat() if valid_to is not None else "infinity"
    return f"[{valid_from.isoformat()},{end_str})"


def format_valid_window_utc(
    valid_from: datetime | None,
    valid_to: datetime | None,
    *,
    lower_inc: bool = True,
    upper_inc: bool = False,
) -> str:
    """Format a UTC valid_window string bit-identical to SQL graphlode.format_tstzrange_utc."""
    lb = "[" if lower_inc else "("
    ub = "]" if upper_inc else ")"
    lo = (
        "-infinity"
        if valid_from is None
        else valid_from.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    )
    hi = (
        "infinity"
        if valid_to is None
        else valid_to.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    )
    return f"{lb}{lo},{hi}{ub}"


def compute_clause_terms_sha256(
    *,
    clause_code: str,
    clause_category: str,
    language: str,
    sanitized_text: str,
    rate_overrides: Mapping[str, Decimal | str | int | float],
    valid_window_utc: str,
    clause_role: str | None = None,
    rate_schedule: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    """Compute deterministic SHA-256 digest of material clause terms (aligned with SQL GL002)."""
    norm_overrides = [
        [str(k), str(Decimal(str(v)).quantize(Decimal("0.01")))]
        for k, v in sorted(rate_overrides.items(), key=lambda kv: str(kv[0]))
    ]
    doc: dict[str, Any] = {
        "clause_category": str(clause_category),
        "clause_code": str(clause_code),
        "language": str(language),
        "rate_overrides": norm_overrides,
        "sanitized_text": str(sanitized_text),
        "valid_window": valid_window_utc,
    }
    if clause_role is not None:
        doc["clause_role"] = str(clause_role)
    if rate_schedule:
        doc["rate_schedule"] = list(rate_schedule)
    return hashlib.sha256(
        json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _compute_entity_content_sha256(
    payload: dict[str, Any],
    *,
    valid_from_iso: str,
    valid_to_iso: str,
) -> str:
    clean = {k: v for k, v in payload.items() if k not in {"content_sha256", "embedding_model"}}
    canonical_json = json.dumps(clean, sort_keys=True, separators=(",", ":"))
    raw = f"{canonical_json}|{valid_from_iso}|{valid_to_iso}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _parse_age_int(val: Any) -> int:
    text = str(val).strip()
    if "::" in text:
        text = text.split("::", 1)[0].strip()
    return int(json.loads(text))


def _chunked(seq: Sequence[Any], size: int) -> list[Sequence[Any]]:
    return [seq[i : i + size] for i in range(0, len(seq), size)]


def _dedup_diagnostics(items: Sequence[IngestionDiagnostic]) -> list[IngestionDiagnostic]:
    seen: set[tuple[str, str | None, str | None]] = set()
    out: list[IngestionDiagnostic] = []
    for item in items:
        key = (item.code, item.attachment_ref, item.external_record_ref)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _parse_stored_diagnostics(raw_payload: Any) -> list[IngestionDiagnostic]:
    if not isinstance(raw_payload, dict):
        return []
    raw_items = raw_payload.get("diagnostics")
    if not isinstance(raw_items, list):
        return []
    parsed: list[IngestionDiagnostic] = []
    for elem in raw_items:
        if isinstance(elem, dict):
            parsed.append(IngestionDiagnostic.model_validate(elem))
    return parsed


class IngestionCoordinator:
    """Orchestrates Stage-1 lock-free parsing and Stage-2 <=100-row micro-batch persistence."""

    def __init__(
        self,
        pool: ConnectionCheckoutPool | Callable[[], ConnectionCheckoutPool],
        *,
        control_dsn: str | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        micro_batch_size: int = 100,
    ) -> None:
        if micro_batch_size < 1:
            raise ValueError("micro_batch_size must be >= 1")
        self._pool = pool
        self._control_dsn = control_dsn
        self._embedder: EmbeddingProvider = (
            embedding_provider or DeterministicHashEmbeddingProvider(dimension=1024)
        )
        self._micro_batch_size = micro_batch_size

    def _get_pool(self) -> ConnectionCheckoutPool:
        return self._pool() if callable(self._pool) else self._pool

    @property
    def control_dsn(self) -> str | None:
        return self._control_dsn

    def sync_engineers(
        self,
        engineers: Sequence[CanonicalEngineer],
        *,
        refresh_hourly_costs: bool = False,
    ) -> int:
        if not engineers:
            return 0
        if not self._control_dsn:
            raise RuntimeError("control_dsn is required to sync hr.employee capacity_allocations")

        synced = 0
        try:
            for batch in _chunked(engineers, self._micro_batch_size):
                with psycopg.connect(self._control_dsn, autocommit=False) as conn:
                    with conn.cursor() as cur:
                        cur.execute("SET LOCAL lock_timeout = '250ms';")
                        cur.execute("SET LOCAL statement_timeout = '2s';")
                        for eng in batch:
                            cur.execute(
                                """
                                SELECT engineer_id, staff_role
                                  FROM graphlode.capacity_allocations
                                 WHERE engineer_id = %s
                                    OR (external_system = %s AND external_engineer_ref = %s)
                                    OR (
                                        %s::text IS NOT NULL
                                        AND external_system = %s
                                        AND graphlode.normalize_partner_ref(partner_ref, NULL)
                                            = graphlode.normalize_partner_ref(%s::text, NULL)
                                    )
                                 FOR UPDATE;
                                """,
                                (
                                    eng.engineer_id,
                                    eng.external_system,
                                    eng.external_engineer_ref,
                                    eng.partner_ref,
                                    eng.external_system,
                                    eng.partner_ref,
                                ),
                            )
                            for ex_id, ex_role in cur.fetchall():
                                if str(ex_role) != "ENGINEER":
                                    conn.rollback()
                                    raise ValueError(
                                        f"Engineer {eng.engineer_id!r} collides with existing "
                                        f"COMMERCIAL_APPROVER {ex_id!r}"
                                    )
                            cur.execute(
                                """
                                INSERT INTO graphlode.capacity_allocations (
                                    engineer_id, external_system, external_engineer_ref,
                                    staff_role, partner_ref,
                                    held_clearances, skill_tags, shift_minutes_free,
                                    loaded_hourly_cost, allowed_tenant_ids
                                ) VALUES (
                                    %s, %s, %s,
                                    'ENGINEER', %s,
                                    %s::text[], %s::text[], %s,
                                    %s::numeric, %s::text[]
                                )
                                ON CONFLICT (external_system, external_engineer_ref) DO UPDATE
                                SET held_clearances = EXCLUDED.held_clearances,
                                    skill_tags = EXCLUDED.skill_tags,
                                    shift_minutes_free = EXCLUDED.shift_minutes_free,
                                    partner_ref = COALESCE(
                                        EXCLUDED.partner_ref,
                                        graphlode.capacity_allocations.partner_ref
                                    ),
                                    loaded_hourly_cost = CASE
                                        WHEN %s THEN EXCLUDED.loaded_hourly_cost
                                        ELSE graphlode.capacity_allocations.loaded_hourly_cost
                                    END,
                                    allowed_tenant_ids = CASE
                                        WHEN EXCLUDED.external_system = 'archive_bundle'
                                             AND graphlode.capacity_allocations
                                                 .allowed_tenant_ids IS NOT NULL
                                             AND EXCLUDED.allowed_tenant_ids IS NOT NULL
                                            THEN ARRAY(
                                                SELECT DISTINCT x
                                                  FROM pg_catalog.unnest(
                                                      graphlode.capacity_allocations
                                                          .allowed_tenant_ids
                                                      || EXCLUDED.allowed_tenant_ids
                                                  ) AS x
                                                 ORDER BY x
                                            )
                                        ELSE COALESCE(
                                            EXCLUDED.allowed_tenant_ids,
                                            graphlode.capacity_allocations.allowed_tenant_ids
                                        )
                                    END;
                                """,
                                (
                                    eng.engineer_id,
                                    eng.external_system,
                                    eng.external_engineer_ref,
                                    eng.partner_ref,
                                    eng.held_clearances,
                                    eng.skill_tags,
                                    eng.shift_minutes_free,
                                    eng.loaded_hourly_cost,
                                    eng.allowed_tenant_ids,
                                    refresh_hourly_costs,
                                ),
                            )
                            synced += 1
                    conn.commit()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise
        return synced

    def update_engineer_hourly_costs(
        self,
        request: EngineerCostBatchUpdateRequest,
    ) -> EngineerCostBatchUpdateResponse:
        if not self._control_dsn:
            raise RuntimeError("control_dsn is required to update engineer hourly costs")
        updated_ids: list[str] = []
        try:
            with (
                psycopg.connect(self._control_dsn, autocommit=False) as conn,
                conn.cursor() as cur,
            ):
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                for item in request.items:
                    cur.execute(
                        """
                        SELECT staff_role
                          FROM graphlode.capacity_allocations
                         WHERE engineer_id = %s
                         FOR UPDATE;
                        """,
                        (item.engineer_id,),
                    )
                    row = cur.fetchone()
                    if row is None:
                        conn.rollback()
                        raise LookupError(f"Engineer {item.engineer_id!r} not found")
                    if str(row[0]) != "ENGINEER":
                        conn.rollback()
                        raise ValueError(
                            f"Staff record {item.engineer_id!r} has staff_role={row[0]!r}; "
                            "only ENGINEER rows support loaded_hourly_cost updates"
                        )
                    if item.skill_tags is not None:
                        cur.execute(
                            """
                            UPDATE graphlode.capacity_allocations
                               SET loaded_hourly_cost = %s::numeric,
                                   skill_tags = %s::text[]
                             WHERE engineer_id = %s;
                            """,
                            (item.loaded_hourly_cost, item.skill_tags, item.engineer_id),
                        )
                    else:
                        cur.execute(
                            """
                            UPDATE graphlode.capacity_allocations
                               SET loaded_hourly_cost = %s::numeric
                             WHERE engineer_id = %s;
                            """,
                            (item.loaded_hourly_cost, item.engineer_id),
                        )
                    updated_ids.append(item.engineer_id)
                conn.commit()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise
        return EngineerCostBatchUpdateResponse(
            updated_count=len(updated_ids),
            updated_engineer_ids=updated_ids,
        )

    def register_staff_approvers(
        self,
        request: StaffApproverBatchRequest,
    ) -> StaffApproverBatchResponse:
        if not self._control_dsn:
            raise RuntimeError("control_dsn is required to register staff approvers")

        # Pre-check customer tenants via graphlode_app pool (list_tenant_directory ACL)
        customer_refs_by_sys: dict[str, set[str]] = {}
        with self._get_pool().connection() as app_conn, app_conn.cursor() as app_cur:
            app_cur.execute("SET LOCAL statement_timeout = '2s';")
            app_cur.execute(
                "SELECT tenant_id, external_system, external_tenant_ref "
                "FROM graphlode_ops.list_tenant_directory();"
            )
            for t_id, ext_sys, ext_ref in app_cur.fetchall():
                sys_str = str(ext_sys)
                refs = customer_refs_by_sys.setdefault(sys_str, set())
                n1 = normalize_partner_ref(ext_ref, str(t_id))
                n2 = normalize_partner_ref(ext_ref, None)
                if n1 is not None:
                    refs.add(n1)
                if n2 is not None:
                    refs.add(n2)
            app_conn.rollback()

        for appr in request.approvers:
            sys_refs = customer_refs_by_sys.get(appr.external_system, set())
            np = normalize_partner_ref(appr.partner_ref)
            nc = normalize_partner_ref(appr.commercial_partner_ref)
            if (np is not None and np in sys_refs) or (nc is not None and nc in sys_refs):
                raise WaiverExpiredError(
                    ConstraintDetail(
                        code="GL004",
                        error="WaiverExpiredError",
                        tenant_id=None,
                        tx_batch_id=None,
                        context={
                            "engineer_id": appr.approver_id,
                            "staff_role": "COMMERCIAL_APPROVER",
                            "external_system": appr.external_system,
                            "partner_ref": appr.partner_ref,
                            "commercial_partner_ref": appr.commercial_partner_ref,
                            "reason": "customer_tenant_partner_forbidden_in_staff_roster",
                        },
                    )
                )

        registered_ids: list[str] = []
        try:
            with (
                psycopg.connect(self._control_dsn, autocommit=False) as conn,
                conn.cursor() as cur,
            ):
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                for appr in request.approvers:
                    ext_ref = f"approver:{appr.approver_id}"
                    cur.execute(
                        """
                        SELECT engineer_id, staff_role
                          FROM graphlode.capacity_allocations
                         WHERE engineer_id = %s
                            OR (external_system = %s AND external_engineer_ref = %s)
                         FOR UPDATE;
                        """,
                        (appr.approver_id, appr.external_system, ext_ref),
                    )
                    for ex_id, ex_role in cur.fetchall():
                        if str(ex_role) != "COMMERCIAL_APPROVER":
                            conn.rollback()
                            raise ValueError(
                                f"Approver {appr.approver_id!r} collides with existing "
                                f"ENGINEER {ex_id!r}"
                            )
                    cur.execute(
                        """
                        INSERT INTO graphlode.capacity_allocations (
                            engineer_id, external_system, external_engineer_ref,
                            staff_role, partner_ref, commercial_partner_ref,
                            held_clearances, skill_tags, shift_minutes_free,
                            loaded_hourly_cost, allowed_tenant_ids
                        ) VALUES (
                            %s, %s, %s,
                            'COMMERCIAL_APPROVER', %s, %s,
                            '{}'::text[], '{}'::text[], 0,
                            1.00::numeric, %s::text[]
                        )
                        ON CONFLICT (external_system, external_engineer_ref) DO UPDATE
                        SET partner_ref = EXCLUDED.partner_ref,
                            commercial_partner_ref = EXCLUDED.commercial_partner_ref,
                            allowed_tenant_ids = EXCLUDED.allowed_tenant_ids;
                        """,
                        (
                            appr.approver_id,
                            appr.external_system,
                            ext_ref,
                            appr.partner_ref,
                            appr.commercial_partner_ref,
                            appr.allowed_tenant_ids,
                        ),
                    )
                    registered_ids.append(appr.approver_id)
                conn.commit()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise
        return StaffApproverBatchResponse(
            registered_count=len(registered_ids),
            approver_ids=registered_ids,
        )

    def list_control_staff(
        self,
        *,
        staff_role: StaffRole | None = None,
    ) -> ControlStaffRosterResponse:
        if not self._control_dsn:
            raise RuntimeError("control_dsn is required to read control staff roster")
        try:
            with (
                psycopg.connect(self._control_dsn, autocommit=False) as conn,
                conn.cursor() as cur,
            ):
                cur.execute("SET LOCAL statement_timeout = '2s';")
                if staff_role is not None:
                    cur.execute(
                        """
                        SELECT engineer_id, staff_role, external_system, external_engineer_ref,
                               partner_ref, commercial_partner_ref, loaded_hourly_cost,
                               shift_minutes_free, held_clearances, skill_tags, allowed_tenant_ids
                          FROM graphlode.capacity_allocations
                         WHERE staff_role = %s
                         ORDER BY staff_role ASC, engineer_id ASC;
                        """,
                        (staff_role,),
                    )
                else:
                    cur.execute(
                        """
                        SELECT engineer_id, staff_role, external_system, external_engineer_ref,
                               partner_ref, commercial_partner_ref, loaded_hourly_cost,
                               shift_minutes_free, held_clearances, skill_tags, allowed_tenant_ids
                          FROM graphlode.capacity_allocations
                         ORDER BY staff_role ASC, engineer_id ASC;
                        """
                    )
                rows = cur.fetchall()
                conn.rollback()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise
        return ControlStaffRosterResponse(
            items=[
                ControlStaffRosterItem(
                    engineer_id=str(r[0]),
                    staff_role="COMMERCIAL_APPROVER"
                    if str(r[1]) == "COMMERCIAL_APPROVER"
                    else "ENGINEER",
                    external_system=str(r[2]),
                    external_engineer_ref=str(r[3]),
                    partner_ref=str(r[4]) if r[4] is not None else None,
                    commercial_partner_ref=str(r[5]) if r[5] is not None else None,
                    loaded_hourly_cost=Decimal(str(r[6])).quantize(Decimal("0.01")),
                    shift_minutes_free=int(r[7]),
                    held_clearances=[str(x) for x in (r[8] or [])],
                    skill_tags=[str(x) for x in (r[9] or [])],
                    allowed_tenant_ids=[str(x) for x in r[10]] if r[10] is not None else None,
                )
                for r in rows
            ]
        )

    def load_verified_staff_approvers(
        self,
        *,
        target_tids: Sequence[str] | None = None,
        external_system: str | None = None,
    ) -> list[ControlStaffRosterItem]:
        """Load persisted COMMERCIAL_APPROVER rows via control_dsn or tenant-scoped fallback."""
        if self._control_dsn:
            all_approvers = self.list_control_staff(staff_role="COMMERCIAL_APPROVER").items
            if external_system is not None:
                return [a for a in all_approvers if a.external_system == external_system]
            return all_approvers

        by_id: dict[str, ControlStaffRosterItem] = {}
        for tid in target_tids or ():
            clean_tid = validate_tenant_slug(tid)
            with self._get_pool().connection() as conn, conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (clean_tid,),
                )
                cur.execute(
                    """
                    SELECT engineer_id, staff_role, external_system, external_engineer_ref,
                           partner_ref, commercial_partner_ref, loaded_hourly_cost,
                           shift_minutes_free, held_clearances, skill_tags, allowed_tenant_ids
                      FROM graphlode.capacity_allocations
                     WHERE staff_role = 'COMMERCIAL_APPROVER'
                       AND (%s::text IS NULL OR external_system = %s::text)
                     ORDER BY engineer_id ASC;
                    """,
                    (external_system, external_system),
                )
                for r in cur.fetchall():
                    eid = str(r[0])
                    if eid not in by_id:
                        by_id[eid] = ControlStaffRosterItem(
                            engineer_id=eid,
                            staff_role="COMMERCIAL_APPROVER",
                            external_system=str(r[2]),
                            external_engineer_ref=str(r[3]),
                            partner_ref=str(r[4]) if r[4] is not None else None,
                            commercial_partner_ref=str(r[5]) if r[5] is not None else None,
                            loaded_hourly_cost=Decimal(str(r[6])).quantize(Decimal("0.01")),
                            shift_minutes_free=int(r[7]),
                            held_clearances=[str(x) for x in (r[8] or [])],
                            skill_tags=[str(x) for x in (r[9] or [])],
                            allowed_tenant_ids=(
                                [str(x) for x in r[10]] if r[10] is not None else None
                            ),
                        )
                conn.rollback()
        return list(by_id.values())

    def _begin_tenant_tx(self, cur: psycopg.Cursor[Any], tenant_id: str) -> None:
        cur.execute("SET LOCAL lock_timeout = '250ms';")
        cur.execute("SET LOCAL statement_timeout = '2s';")
        cur.execute("SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);", (tenant_id,))
        cur.execute(
            "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, %s));",
            (tenant_id, LOCK_DOMAIN_METADATA),
        )

    def _age_upsert_vertex(
        self,
        cur: psycopg.Cursor[Any],
        *,
        label: str,
        key_name: str,
        key_val: str,
        props: Mapping[str, Any] | None = None,
    ) -> int:
        cur.execute(
            "SELECT graphlode.age_upsert_entity_vertex(%s, %s, %s, %s::jsonb);",
            (label, key_name, key_val, json.dumps(dict(props or {}), sort_keys=True)),
        )
        row = cur.fetchone()
        assert row is not None and row[0] is not None
        return _parse_age_int(row[0])

    def _age_merge_edge(
        self,
        cur: psycopg.Cursor[Any],
        *,
        src_label: str,
        src_key: str,
        src_val: str,
        edge: str,
        dst_label: str,
        dst_key: str,
        dst_val: str,
        props: Mapping[str, Any] | None = None,
    ) -> int:
        cur.execute(
            "SELECT graphlode.age_merge_edge(%s, %s, %s, %s, %s, %s, %s, %s::jsonb);",
            (
                src_label,
                src_key,
                src_val,
                edge,
                dst_label,
                dst_key,
                dst_val,
                json.dumps(dict(props or {}), sort_keys=True),
            ),
        )
        row = cur.fetchone()
        assert row is not None and row[0] is not None
        return _parse_age_int(row[0])

    def _age_delete_edges(
        self,
        cur: psycopg.Cursor[Any],
        *,
        label: str,
        key_name: str,
        key_val: str,
        edge: str,
    ) -> int:
        cur.execute(
            "SELECT graphlode.age_delete_entity_edges(%s, %s, %s, %s);",
            (label, key_name, key_val, edge),
        )
        row = cur.fetchone()
        return int(row[0]) if row is not None and row[0] is not None else 0

    def _embed_with_fallback(self, texts: Sequence[str]) -> tuple[list[list[float]], str]:
        if not texts:
            return [], self._embedder.model_id
        try:
            return self._embedder.embed_texts(texts), self._embedder.model_id
        except EmbeddingTransportError:
            fallback = DeterministicHashEmbeddingProvider(dimension=self._embedder.dimension)
            return fallback.embed_texts(texts), fallback.model_id

    def _upsert_domain_entity(
        self,
        cur: psycopg.Cursor[Any],
        *,
        tenant_id: str,
        external_system: str,
        external_entity_ref: str,
        entity_type: str,
        payload: dict[str, Any],
        valid_from_iso: str,
        valid_to_iso: str,
        valid_window_str: str,
        embedding_vec: list[float] | None,
        embedding_model_id: str | None = None,
        clause_role: str | None = None,
    ) -> tuple[UUID, UUID | None, bool, int | None]:
        content_sha = _compute_entity_content_sha256(
            payload,
            valid_from_iso=valid_from_iso,
            valid_to_iso=valid_to_iso,
        )
        used_model = embedding_model_id or self._embedder.model_id
        stored_payload = (
            {**payload, "content_sha256": content_sha, "embedding_model": used_model}
            if embedding_vec is not None
            else {**payload, "content_sha256": content_sha}
        )
        vlabel = _resolve_age_vlabel(entity_type)

        cur.execute(
            """
            SELECT entity_uid,
                   canonical_payload->>'content_sha256',
                   age_element_id,
                   COALESCE(canonical_payload->>'embedding_model', 'blake2b-hash-v1'),
                   embedding IS NULL
              FROM graphlode.domain_entities
             WHERE tenant_id = %s
               AND external_system = %s
               AND entity_type = %s
               AND external_entity_ref = %s
               AND tx_superseded_at IS NULL
             FOR UPDATE;
            """,
            (tenant_id, external_system, entity_type, external_entity_ref),
        )
        existing = cur.fetchone()
        superseded_uid: UUID | None = None
        if existing is not None:
            ex_uid = existing[0] if isinstance(existing[0], UUID) else UUID(str(existing[0]))
            ex_sha = existing[1]
            ex_age_id = int(existing[2]) if existing[2] is not None else None
            if ex_sha == content_sha and (
                ex_age_id is not None or entity_type in _SKIP_AGE_MIRROR_ENTITY_TYPES
            ):
                if embedding_vec is not None:
                    ex_emb_model = str(existing[3])
                    ex_emb_is_null = bool(existing[4])
                    is_downgrade = (
                        ex_emb_model != "blake2b-hash-v1" and used_model == "blake2b-hash-v1"
                    )
                    if ex_emb_is_null or (used_model != ex_emb_model and not is_downgrade):
                        emb_lit_upd = "[" + ",".join(f"{v:.8f}" for v in embedding_vec) + "]"
                        cur.execute(
                            """
                            UPDATE graphlode.domain_entities
                               SET embedding = %s::extensions.vector(1024),
                                   canonical_payload = %s::jsonb
                             WHERE tenant_id = %s AND entity_uid = %s;
                            """,
                            (
                                emb_lit_upd,
                                json.dumps(stored_payload, sort_keys=True),
                                tenant_id,
                                ex_uid,
                            ),
                        )
                return ex_uid, None, True, ex_age_id
            cur.execute(
                """
                UPDATE graphlode.domain_entities
                   SET tx_superseded_at = now()
                 WHERE tenant_id = %s AND entity_uid = %s;
                """,
                (tenant_id, ex_uid),
            )
            superseded_uid = ex_uid

        emb_lit = (
            "[" + ",".join(f"{v:.8f}" for v in embedding_vec) + "]"
            if embedding_vec is not None
            else None
        )
        cur.execute(
            """
            INSERT INTO graphlode.domain_entities (
                tenant_id, external_system, external_entity_ref, entity_type,
                schema_version, canonical_payload, valid_window, embedding, clause_role
            ) VALUES (
                %s, %s, %s, %s,
                '1.0.0', %s::jsonb, %s::tstzrange, %s::extensions.vector(1024), %s
            )
            RETURNING entity_uid;
            """,
            (
                tenant_id,
                external_system,
                external_entity_ref,
                entity_type,
                json.dumps(stored_payload, sort_keys=True),
                valid_window_str,
                emb_lit,
                clause_role,
            ),
        )
        ins_row = cur.fetchone()
        assert ins_row is not None
        new_uid = ins_row[0] if isinstance(ins_row[0], UUID) else UUID(str(ins_row[0]))

        if entity_type in _SKIP_AGE_MIRROR_ENTITY_TYPES:
            return new_uid, superseded_uid, False, None

        age_id = self._age_upsert_vertex(
            cur,
            label=vlabel,
            key_name="entity_uid",
            key_val=str(new_uid),
            props={"entity_type": entity_type},
        )
        if superseded_uid is not None:
            self._age_merge_edge(
                cur,
                src_label=vlabel,
                src_key="entity_uid",
                src_val=str(new_uid),
                edge="SUPERSEDES",
                dst_label=vlabel,
                dst_key="entity_uid",
                dst_val=str(superseded_uid),
            )

        cur.execute(
            """
            UPDATE graphlode.domain_entities
               SET age_element_id = %s
             WHERE tenant_id = %s AND entity_uid = %s;
            """,
            (age_id, tenant_id, new_uid),
        )
        return new_uid, superseded_uid, False, age_id

    def upsert_runbook_entities(
        self,
        tenant_id: str,
        runbooks: Sequence[Mapping[str, Any]],
    ) -> tuple[int, int, str]:
        """Stage-1 lock-free runbook embedding + Stage-2 bi-temporal & [:AFFECTS_CI] persistence."""
        tid = validate_tenant_slug(tenant_id)
        if not runbooks:
            return 0, 0, self._embedder.model_id

        texts = [
            f"{rb['title']}\n{rb['steps_md']}\n"
            f"{' '.join(str(x) for x in rb.get('applicable_ci_refs', []))}"
            for rb in runbooks
        ]
        vecs, used_model_id = self._embed_with_fallback(texts)

        upserted_count = 0
        unchanged_count = 0
        paired = list(zip(runbooks, vecs, strict=True))
        pool = self._get_pool()

        try:
            for batch in _chunked(paired, self._micro_batch_size):
                with pool.connection() as conn:
                    with conn.cursor() as cur:
                        self._begin_tenant_tx(cur, tid)
                        for rb, vec in batch:
                            raw_from = rb["valid_from"]
                            v_from = (
                                raw_from.astimezone(UTC)
                                if isinstance(raw_from, datetime) and raw_from.tzinfo is not None
                                else (
                                    raw_from.replace(tzinfo=UTC)
                                    if isinstance(raw_from, datetime)
                                    else datetime.fromisoformat(
                                        str(raw_from).replace("Z", "+00:00")
                                    ).astimezone(UTC)
                                )
                            )
                            raw_to = rb.get("valid_to")
                            v_to: datetime | None
                            if raw_to is None:
                                v_to = None
                            elif isinstance(raw_to, datetime):
                                v_to = (
                                    raw_to.astimezone(UTC)
                                    if raw_to.tzinfo is not None
                                    else raw_to.replace(tzinfo=UTC)
                                )
                            else:
                                v_to = datetime.fromisoformat(
                                    str(raw_to).replace("Z", "+00:00")
                                ).astimezone(UTC)

                            win_str = _format_tstzrange(v_from, v_to)
                            ci_refs = [str(x) for x in rb.get("applicable_ci_refs", []) if str(x)]
                            prio_levels = [
                                str(x) for x in rb.get("priority_levels", ["P1", "P2"]) if str(x)
                            ]
                            ext_sys = str(rb.get("external_system", "graphlode_local"))
                            ext_ref = str(rb["external_runbook_ref"])
                            payload = {
                                "untrusted_data": True,
                                "external_runbook_ref": ext_ref,
                                "title": str(rb["title"]),
                                "steps_md": str(rb["steps_md"]),
                                "applicable_ci_refs": ci_refs,
                                "priority_levels": prio_levels,
                            }

                            uid, sup_uid, unchanged, _ = self._upsert_domain_entity(
                                cur,
                                tenant_id=tid,
                                external_system=ext_sys,
                                external_entity_ref=ext_ref,
                                entity_type="runbook",
                                payload=payload,
                                valid_from_iso=v_from.isoformat(),
                                valid_to_iso=v_to.isoformat() if v_to is not None else "infinity",
                                valid_window_str=win_str,
                                embedding_vec=vec,
                                embedding_model_id=used_model_id,
                            )
                            if unchanged:
                                unchanged_count += 1
                            else:
                                upserted_count += 1
                                if sup_uid is not None:
                                    self._age_delete_edges(
                                        cur,
                                        label="Runbook",
                                        key_name="entity_uid",
                                        key_val=str(sup_uid),
                                        edge="AFFECTS_CI",
                                    )
                                for ci_ref in ci_refs:
                                    self._age_merge_edge(
                                        cur,
                                        src_label="Runbook",
                                        src_key="entity_uid",
                                        src_val=str(uid),
                                        edge="AFFECTS_CI",
                                        dst_label="CIAsset",
                                        dst_key="ci_ref",
                                        dst_val=ci_ref,
                                    )
                    conn.commit()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        return upserted_count, unchanged_count, used_model_id

    def upsert_studio_mapping(
        self,
        request: StudioMappingUpsertRequest,
    ) -> StudioMappingUpsertResponse:
        tid = validate_tenant_slug(request.tenant_id)
        src_model = request.mapping.source_model.strip()
        if src_model.casefold() == "hr.employee":
            raise ValueError(
                "hr.employee mappings are practice-wide and forbidden on tenant-scoped "
                "studio_mapping endpoints; use control-plane employee_mapping or "
                "/rpc/v1/ingest/control/engineers/costs instead"
            )
        normalized_mapping = request.mapping.model_copy(update={"source_model": src_model})
        payload = normalized_mapping.model_dump(mode="json")
        try:
            with self._get_pool().connection() as conn:
                with conn.cursor() as cur:
                    self._begin_tenant_tx(cur, tid)
                    uid, sup_uid, unchanged, _ = self._upsert_domain_entity(
                        cur,
                        tenant_id=tid,
                        external_system="graphlode_local",
                        external_entity_ref=src_model,
                        entity_type="x_studio_mapping",
                        payload=payload,
                        valid_from_iso="-infinity",
                        valid_to_iso="infinity",
                        valid_window_str="[-infinity,infinity)",
                        embedding_vec=None,
                    )
                conn.commit()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        return StudioMappingUpsertResponse(
            tenant_id=tid,
            source_model=src_model,
            entity_uid=uid,
            superseded_entity_uid=sup_uid,
            unchanged=unchanged,
        )

    def get_sync_cursors(
        self,
        tenant_id: str,
        *,
        external_system: str | None = None,
    ) -> SyncCursorsResponse:
        tid = validate_tenant_slug(tenant_id)
        try:
            with self._get_pool().connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL lock_timeout = '250ms';")
                    cur.execute("SET LOCAL statement_timeout = '2s';")
                    cur.execute(
                        "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                        (tid,),
                    )
                    if external_system is not None:
                        cur.execute(
                            """
                            SELECT tenant_id, external_system, source_model,
                                   last_write_date, last_external_id, synced_count, updated_at
                              FROM graphlode_ops.sync_cursors
                             WHERE tenant_id = %s AND external_system = %s
                             ORDER BY external_system ASC, source_model ASC;
                            """,
                            (tid, external_system),
                        )
                    else:
                        cur.execute(
                            """
                            SELECT tenant_id, external_system, source_model,
                                   last_write_date, last_external_id, synced_count, updated_at
                              FROM graphlode_ops.sync_cursors
                             WHERE tenant_id = %s
                             ORDER BY external_system ASC, source_model ASC;
                            """,
                            (tid,),
                        )
                    rows = cur.fetchall()
                conn.rollback()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        return SyncCursorsResponse(
            tenant_id=tid,
            cursors=[
                SyncCursorRecord(
                    tenant_id=str(r[0]),
                    external_system=str(r[1]),
                    source_model=str(r[2]),
                    last_write_date=r[3],
                    last_external_id=str(r[4]),
                    synced_count=int(r[5]),
                    updated_at=r[6],
                )
                for r in rows
            ],
        )

    def load_active_diagnostics(self, tenant_id: str) -> list[IngestionDiagnostic]:
        tid = validate_tenant_slug(tenant_id)
        try:
            with self._get_pool().connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL lock_timeout = '250ms';")
                    cur.execute("SET LOCAL statement_timeout = '2s';")
                    cur.execute(
                        "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                        (tid,),
                    )
                    cur.execute(
                        """
                        SELECT canonical_payload
                          FROM graphlode.domain_entities
                         WHERE tenant_id = %s
                           AND external_system = 'graphlode_local'
                           AND external_entity_ref = 'latest_ingest'
                           AND entity_type = 'ingestion_diagnostic_report'
                           AND tx_superseded_at IS NULL
                         ORDER BY tx_recorded_at DESC
                         LIMIT 1;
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
            return []
        payload = json.loads(row[0]) if isinstance(row[0], str) else row[0]
        return _parse_stored_diagnostics(payload)

    def clear_tenant_diagnostics(
        self,
        tenant_id: str,
        *,
        attachment_ref: str | None = None,
        codes: Sequence[str] | None = None,
    ) -> int:
        tid = validate_tenant_slug(tenant_id)
        code_filter = set(codes) if codes is not None else None
        try:
            with self._get_pool().connection() as conn:
                with conn.cursor() as cur:
                    self._begin_tenant_tx(cur, tid)
                    cur.execute(
                        """
                        SELECT entity_uid, canonical_payload
                          FROM graphlode.domain_entities
                         WHERE tenant_id = %s
                           AND external_system = 'graphlode_local'
                           AND external_entity_ref = 'latest_ingest'
                           AND entity_type = 'ingestion_diagnostic_report'
                           AND tx_superseded_at IS NULL
                         ORDER BY tx_recorded_at DESC
                         LIMIT 1
                         FOR UPDATE;
                        """,
                        (tid,),
                    )
                    row = cur.fetchone()
                    if row is None:
                        conn.rollback()
                        return 0

                    ex_uid = row[0] if isinstance(row[0], UUID) else UUID(str(row[0]))
                    payload = json.loads(row[1]) if isinstance(row[1], str) else row[1]
                    existing = _parse_stored_diagnostics(payload)

                    remaining: list[IngestionDiagnostic] = []
                    removed = 0
                    for d in existing:
                        code_matches = code_filter is None or d.code in code_filter
                        att_matches = attachment_ref is None or d.attachment_ref == attachment_ref
                        if code_matches and att_matches:
                            removed += 1
                        else:
                            remaining.append(d)

                    if removed == 0:
                        conn.rollback()
                        return 0

                    if not remaining:
                        cur.execute(
                            """
                            UPDATE graphlode.domain_entities
                               SET tx_superseded_at = now()
                             WHERE tenant_id = %s AND entity_uid = %s;
                            """,
                            (tid, ex_uid),
                        )
                    else:
                        self._upsert_domain_entity(
                            cur,
                            tenant_id=tid,
                            external_system="graphlode_local",
                            external_entity_ref="latest_ingest",
                            entity_type="ingestion_diagnostic_report",
                            payload={"diagnostics": [d.model_dump(mode="json") for d in remaining]},
                            valid_from_iso="-infinity",
                            valid_to_iso="infinity",
                            valid_window_str="[-infinity,infinity)",
                            embedding_vec=None,
                        )
                conn.commit()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise
        return removed

    def merge_tenant_diagnostics(
        self,
        tenant_id: str,
        new_diagnostics: Sequence[IngestionDiagnostic],
    ) -> None:
        """Append/deduplicate diagnostics into active tenant report without erasing prior rows."""
        if not new_diagnostics:
            return
        tid = validate_tenant_slug(tenant_id)
        try:
            with self._get_pool().connection() as conn, conn.cursor() as cur:
                self._begin_tenant_tx(cur, tid)
                cur.execute(
                    """
                    SELECT canonical_payload
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s
                       AND external_system = 'graphlode_local'
                       AND external_entity_ref = 'latest_ingest'
                       AND entity_type = 'ingestion_diagnostic_report'
                       AND tx_superseded_at IS NULL
                     ORDER BY tx_recorded_at DESC
                     LIMIT 1
                     FOR UPDATE;
                    """,
                    (tid,),
                )
                ex_row = cur.fetchone()
                existing_diags: list[IngestionDiagnostic] = []
                if ex_row is not None:
                    raw_p = json.loads(ex_row[0]) if isinstance(ex_row[0], str) else ex_row[0]
                    existing_diags = _parse_stored_diagnostics(raw_p)
                merged = _dedup_diagnostics([*existing_diags, *new_diagnostics])
                if merged:
                    self._upsert_domain_entity(
                        cur,
                        tenant_id=tid,
                        external_system="graphlode_local",
                        external_entity_ref="latest_ingest",
                        entity_type="ingestion_diagnostic_report",
                        payload={"diagnostics": [d.model_dump(mode="json") for d in merged]},
                        valid_from_iso="-infinity",
                        valid_to_iso="infinity",
                        valid_window_str="[-infinity,infinity)",
                        embedding_vec=None,
                    )
                conn.commit()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

    def ingest_bundle(
        self,
        bundle: CanonicalIngestionBundle,
        *,
        archive_relpath: str = "",
        sync_engineers: bool = True,
        refresh_hourly_costs: bool = False,
        persist_diagnostics: bool = True,
        prune_absent_upstream_clauses: bool = True,
        project_to_brain: bool = True,
    ) -> ArchiveIngestResponse:
        # Stage 1 pre-compute embeddings outside any database transaction (with brownout fallback)
        clause_vecs, clause_model_id = (
            self._embed_with_fallback([c.sanitized_text for c in bundle.clauses])
            if bundle.clauses
            else ([], self._embedder.model_id)
        )
        note_texts_to_embed = [
            n.sanitized_text
            for n in bundle.chatter_notes
            if n.entity_kind in {"waiver", "chatter_promise"}
        ]
        waiver_vecs, waiver_model_id = (
            self._embed_with_fallback(note_texts_to_embed)
            if note_texts_to_embed
            else ([], self._embedder.model_id)
        )
        waiver_vecs_iter = iter(waiver_vecs)
        note_vecs: list[list[float] | None] = [
            next(waiver_vecs_iter) if n.entity_kind in {"waiver", "chatter_promise"} else None
            for n in bundle.chatter_notes
        ]

        # Pre-check bundle engineers' partner_ref against bundle tenants before sync_engineers
        bundle_tenant_refs_by_sys: dict[str, set[str]] = {}
        for t_obj in bundle.tenants:
            t_refs = bundle_tenant_refs_by_sys.setdefault(t_obj.external_system, set())
            n1 = normalize_partner_ref(t_obj.external_tenant_ref, t_obj.tenant_id)
            n2 = normalize_partner_ref(t_obj.external_tenant_ref, None)
            if n1 is not None:
                t_refs.add(n1)
            if n2 is not None:
                t_refs.add(n2)
        sanitized_engineers: list[CanonicalEngineer] = []
        for eng_obj in bundle.engineers:
            eng_np = normalize_partner_ref(eng_obj.partner_ref)
            if eng_np is not None and eng_np in bundle_tenant_refs_by_sys.get(
                eng_obj.external_system, set()
            ):
                sanitized_engineers.append(eng_obj.model_copy(update={"partner_ref": None}))
            else:
                sanitized_engineers.append(eng_obj)

        eng_count = (
            self.sync_engineers(sanitized_engineers, refresh_hourly_costs=refresh_hourly_costs)
            if (sync_engineers and sanitized_engineers)
            else 0
        )

        tenant_ids_ordered: list[str] = []
        seen_tids: set[str] = set()
        diag_tids = (
            [d.tenant_id for d in bundle.diagnostics if d.tenant_id is not None]
            if persist_diagnostics
            else []
        )
        for seq in (
            [t.tenant_id for t in bundle.tenants],
            [a.tenant_id for a in bundle.agreements],
            [w.tenant_id for w in bundle.work_events],
            [ts.tenant_id for ts in bundle.timesheets],
            [c.tenant_id for c in bundle.clauses],
            [n.tenant_id for n in bundle.chatter_notes],
            [k[0] for k in bundle.studio_mappings],
            [cu.tenant_id for cu in bundle.cursors],
            diag_tids,
        ):
            for raw_tid in seq:
                tid = validate_tenant_slug(raw_tid)
                if tid not in seen_tids:
                    seen_tids.add(tid)
                    tenant_ids_ordered.append(tid)

        diagnostics = list(bundle.diagnostics)
        tenants_synced = 0
        agreements_upserted = 0
        agreements_demoted = 0
        work_events_upserted = 0
        timesheets_upserted = 0
        clauses_extracted = 0
        clauses_superseded = 0
        waivers_extracted = 0
        chatter_messages_upserted = 0

        pool = self._get_pool()
        try:
            for tid in tenant_ids_ordered:
                # 0. Snapshot pre-ingest SDM_SIGNED_OFF agreements & canonical fingerprints
                pre_signed_agrs: list[tuple[UUID, str, str]] = []
                with pool.connection() as conn, conn.cursor() as cur:
                    self._begin_tenant_tx(cur, tid)
                    cur.execute(
                        """
                        SELECT agreement_id,
                               external_agreement_ref,
                               COALESCE(
                                   NULLIF(pg_catalog.btrim(signed_terms_sha256), ''),
                                   graphlode.compute_agreement_terms_sha256(%s, agreement_id)
                               )
                          FROM graphlode.agreements
                         WHERE tenant_id = %s
                           AND ruleset_status = 'SDM_SIGNED_OFF';
                        """,
                        (tid, tid),
                    )
                    for srow in cur.fetchall():
                        s_uid = srow[0] if isinstance(srow[0], UUID) else UUID(str(srow[0]))
                        if srow[2] is not None:
                            pre_signed_agrs.append((s_uid, str(srow[1]), str(srow[2]).strip()))
                    conn.rollback()

                # 1. Tenants & studio mappings
                t_rows = [t for t in bundle.tenants if t.tenant_id == tid]
                t_maps = [
                    spec for (m_tid, _), spec in bundle.studio_mappings.items() if m_tid == tid
                ]
                if t_rows or t_maps:
                    with pool.connection() as conn:
                        with conn.cursor() as cur:
                            self._begin_tenant_tx(cur, tid)
                            for t_obj in t_rows:
                                cur.execute(
                                    """
                                    INSERT INTO graphlode.tenants (
                                        tenant_id, external_system, external_tenant_ref,
                                        currency_code, work_calendar_code, timezone_iana,
                                        holiday_dates, regulatory_profile, required_clearances
                                    ) VALUES (
                                        %s, %s, %s,
                                        %s, %s, %s,
                                        %s::date[], %s::text[], %s::text[]
                                    )
                                    ON CONFLICT (tenant_id) DO UPDATE
                                    SET currency_code = EXCLUDED.currency_code,
                                        work_calendar_code = EXCLUDED.work_calendar_code,
                                        timezone_iana = EXCLUDED.timezone_iana,
                                        holiday_dates = EXCLUDED.holiday_dates,
                                        regulatory_profile = EXCLUDED.regulatory_profile,
                                        required_clearances = EXCLUDED.required_clearances;
                                    """,
                                    (
                                        tid,
                                        t_obj.external_system,
                                        t_obj.external_tenant_ref,
                                        t_obj.currency_code,
                                        t_obj.work_calendar_code,
                                        t_obj.timezone_iana,
                                        t_obj.holiday_dates,
                                        t_obj.regulatory_profile,
                                        t_obj.required_clearances,
                                    ),
                                )
                                tenants_synced += 1
                            for m_spec in t_maps:
                                clean_model = m_spec.source_model.strip()
                                if clean_model.casefold() == "hr.employee":
                                    continue
                                self._upsert_domain_entity(
                                    cur,
                                    tenant_id=tid,
                                    external_system="graphlode_local",
                                    external_entity_ref=clean_model,
                                    entity_type="x_studio_mapping",
                                    payload=m_spec.model_copy(
                                        update={"source_model": clean_model}
                                    ).model_dump(mode="json"),
                                    valid_from_iso="-infinity",
                                    valid_to_iso="infinity",
                                    valid_window_str="[-infinity,infinity)",
                                    embedding_vec=None,
                                )
                        conn.commit()

                # 2. Agreements (micro-batched, preserving SDM_SIGNED_OFF on 1 overlap)
                t_agrs = [a for a in bundle.agreements if a.tenant_id == tid]
                for batch_agrs in _chunked(t_agrs, self._micro_batch_size):
                    with pool.connection() as conn:
                        with conn.cursor() as cur:
                            self._begin_tenant_tx(cur, tid)
                            for agr in batch_agrs:
                                agreements_upserted += self._upsert_agreement(cur, tid, agr)
                        conn.commit()

                # 3. Clauses (micro-batched + (:Agreement)-[:GOVERNS]->(:ContractClause))
                t_clauses = [
                    (c, clause_vecs[idx])
                    for idx, c in enumerate(bundle.clauses)
                    if c.tenant_id == tid
                ]
                for batch_cls in _chunked(t_clauses, self._micro_batch_size):
                    with pool.connection() as conn:
                        with conn.cursor() as cur:
                            self._begin_tenant_tx(cur, tid)
                            for cl_obj, vec in batch_cls:
                                c_ext, c_sup = self._upsert_clause(
                                    cur,
                                    tid,
                                    cl_obj,
                                    vec,
                                    embedding_model_id=clause_model_id,
                                )
                                clauses_extracted += c_ext
                                clauses_superseded += c_sup
                        conn.commit()

                # 3b. Prune absent upstream clauses on full archive_bundle re-ingests
                if prune_absent_upstream_clauses and bundle.external_system == "archive_bundle":
                    agrs_with_atts = [a for a in t_agrs if a.contract_attachments]
                    if agrs_with_atts:
                        with pool.connection() as conn, conn.cursor() as cur:
                            self._begin_tenant_tx(cur, tid)
                            for agr_att in agrs_with_atts:
                                incoming_refs = [
                                    c.external_clause_ref
                                    for c, _ in t_clauses
                                    if c.external_agreement_ref == agr_att.external_agreement_ref
                                    and c.clause_origin == "upstream"
                                ]
                                cur.execute(
                                    """
                                    UPDATE graphlode.domain_entities
                                       SET tx_superseded_at = now()
                                     WHERE tenant_id = %s
                                       AND external_system = 'archive_bundle'
                                       AND entity_type = 'contract_clause'
                                       AND tx_superseded_at IS NULL
                                       AND canonical_payload->>'external_agreement_ref' = %s
                                       AND COALESCE(
                                               canonical_payload->>'clause_origin',
                                               'upstream'
                                           ) = 'upstream'
                                       AND NOT (
                                           COALESCE(external_entity_ref, '') = ANY(%s::text[])
                                       );
                                    """,
                                    (tid, agr_att.external_agreement_ref, incoming_refs),
                                )
                                clauses_superseded += max(0, cur.rowcount)
                            conn.commit()

                # 3c. Recompute canonical commercial + clause fingerprint; demote on material drift
                if pre_signed_agrs:
                    with pool.connection() as conn, conn.cursor() as cur:
                        self._begin_tenant_tx(cur, tid)
                        for s_uid, s_ext_ref, prior_sha in pre_signed_agrs:
                            cur.execute(
                                """
                                SELECT ruleset_status,
                                       graphlode.compute_agreement_terms_sha256(%s, %s)
                                  FROM graphlode.agreements
                                 WHERE tenant_id = %s AND agreement_id = %s
                                 FOR UPDATE;
                                """,
                                (tid, s_uid, tid, s_uid),
                            )
                            chk = cur.fetchone()
                            if chk is None or str(chk[0]) != "SDM_SIGNED_OFF":
                                continue
                            new_sha = str(chk[1]).strip() if chk[1] is not None else ""
                            if new_sha != prior_sha:
                                cur.execute(
                                    """
                                    UPDATE graphlode.agreements
                                       SET ruleset_status = 'DRAFT_UNVERIFIED',
                                           signed_off_by = NULL,
                                           signed_off_at = NULL,
                                           signed_terms_sha256 = NULL
                                     WHERE tenant_id = %s AND agreement_id = %s;
                                    """,
                                    (tid, s_uid),
                                )
                                agreements_demoted += 1
                                diagnostics.append(
                                    IngestionDiagnostic(
                                        code="agreement_sign_off_demoted",
                                        message=(
                                            f"Agreement {s_ext_ref} commercial terms or governing "
                                            "clauses changed on re-ingest; SDM sign-off reset to "
                                            "DRAFT_UNVERIFIED (GL002 armed)."
                                        ),
                                        tenant_id=tid,
                                        external_record_ref=s_ext_ref,
                                    )
                                )
                            else:
                                cur.execute(
                                    """
                                    UPDATE graphlode.agreements
                                       SET signed_terms_sha256 = COALESCE(signed_terms_sha256, %s)
                                     WHERE tenant_id = %s AND agreement_id = %s;
                                    """,
                                    (new_sha, tid, s_uid),
                                )
                        conn.commit()

                # 4. Work events (micro-batched + composite-FK agreement_id preservation)
                t_events = [w for w in bundle.work_events if w.tenant_id == tid]
                for batch_evs in _chunked(t_events, self._micro_batch_size):
                    with pool.connection() as conn:
                        with conn.cursor() as cur:
                            self._begin_tenant_tx(cur, tid)
                            for ev_obj in batch_evs:
                                ok = self._upsert_work_event(cur, tid, ev_obj, diagnostics)
                                if ok:
                                    work_events_upserted += 1
                        conn.commit()

                # 5. Timesheets (micro-batched into domain_entities + :CITES_PROVENANCE)
                t_ts = [ts for ts in bundle.timesheets if ts.tenant_id == tid]
                for batch_ts in _chunked(t_ts, self._micro_batch_size):
                    with pool.connection() as conn:
                        with conn.cursor() as cur:
                            self._begin_tenant_tx(cur, tid)
                            for ts_obj in batch_ts:
                                timesheets_upserted += self._upsert_timesheet(
                                    cur, tid, ts_obj, diagnostics
                                )
                        conn.commit()

                # 6. Chatter notes & waivers (micro-batched + guarded [:WAIVES] on non-null clause)
                t_notes = [
                    (n, note_vecs[idx])
                    for idx, n in enumerate(bundle.chatter_notes)
                    if n.tenant_id == tid
                ]
                for batch_notes in _chunked(t_notes, self._micro_batch_size):
                    with pool.connection() as conn:
                        with conn.cursor() as cur:
                            self._begin_tenant_tx(cur, tid)
                            for n_obj, n_vec in batch_notes:
                                is_w = self._upsert_chatter_note(
                                    cur,
                                    tid,
                                    n_obj,
                                    n_vec,
                                    embedding_model_id=waiver_model_id,
                                )
                                if is_w:
                                    waivers_extracted += 1
                                else:
                                    chatter_messages_upserted += 1
                        conn.commit()

                # 7. Sync cursors
                t_cursors = [cu for cu in bundle.cursors if cu.tenant_id == tid]
                if t_cursors:
                    with pool.connection() as conn:
                        with conn.cursor() as cur:
                            self._begin_tenant_tx(cur, tid)
                            for cu_obj in t_cursors:
                                cur.execute(
                                    """
                                    INSERT INTO graphlode_ops.sync_cursors (
                                        tenant_id, external_system, source_model,
                                        last_write_date, last_external_id, synced_count, updated_at
                                    ) VALUES (%s, %s, %s, %s, %s, %s, now())
                                    ON CONFLICT (tenant_id, external_system, source_model) DO UPDATE
                                    SET last_write_date = EXCLUDED.last_write_date,
                                        last_external_id = EXCLUDED.last_external_id,
                                        synced_count = EXCLUDED.synced_count,
                                        updated_at = now();
                                    """,
                                    (
                                        tid,
                                        cu_obj.external_system,
                                        cu_obj.source_model,
                                        cu_obj.last_write_date,
                                        cu_obj.last_external_id,
                                        cu_obj.synced_count,
                                    ),
                                )
                        conn.commit()

                # 8. Sparse ingestion_diagnostic_report persistence (0 rows on clean batches)
                if persist_diagnostics:
                    include_unscoped = len(tenant_ids_ordered) == 1
                    t_diags = [
                        d
                        for d in diagnostics
                        if d.tenant_id == tid or (include_unscoped and d.tenant_id is None)
                    ]
                    with pool.connection() as conn, conn.cursor() as cur:
                        self._begin_tenant_tx(cur, tid)
                        cur.execute(
                            "SELECT 1 FROM graphlode.tenants WHERE tenant_id = %s;",
                            (tid,),
                        )
                        if cur.fetchone() is None:
                            conn.rollback()
                        else:
                            cur.execute(
                                """
                                SELECT entity_uid, canonical_payload
                                  FROM graphlode.domain_entities
                                 WHERE tenant_id = %s
                                   AND external_system = 'graphlode_local'
                                   AND external_entity_ref = 'latest_ingest'
                                   AND entity_type = 'ingestion_diagnostic_report'
                                   AND tx_superseded_at IS NULL
                                 ORDER BY tx_recorded_at DESC
                                 LIMIT 1
                                 FOR UPDATE;
                                """,
                                (tid,),
                            )
                            ex_row = cur.fetchone()
                            existing_diags: list[IngestionDiagnostic] = []
                            ex_diag_uid: UUID | None = None
                            if ex_row is not None:
                                ex_diag_uid = (
                                    ex_row[0]
                                    if isinstance(ex_row[0], UUID)
                                    else UUID(str(ex_row[0]))
                                )
                                raw_p = (
                                    json.loads(ex_row[1])
                                    if isinstance(ex_row[1], str)
                                    else ex_row[1]
                                )
                                existing_diags = _parse_stored_diagnostics(raw_p)

                            if bundle.external_system == "archive_bundle":
                                target_diags = _dedup_diagnostics(t_diags)
                            else:
                                target_diags = _dedup_diagnostics([*existing_diags, *t_diags])

                            if target_diags:
                                self._upsert_domain_entity(
                                    cur,
                                    tenant_id=tid,
                                    external_system="graphlode_local",
                                    external_entity_ref="latest_ingest",
                                    entity_type="ingestion_diagnostic_report",
                                    payload={
                                        "diagnostics": [
                                            d.model_dump(mode="json") for d in target_diags
                                        ]
                                    },
                                    valid_from_iso="-infinity",
                                    valid_to_iso="infinity",
                                    valid_window_str="[-infinity,infinity)",
                                    embedding_vec=None,
                                )
                                conn.commit()
                            elif ex_diag_uid is not None:
                                cur.execute(
                                    """
                                    UPDATE graphlode.domain_entities
                                       SET tx_superseded_at = now()
                                     WHERE tenant_id = %s AND entity_uid = %s;
                                    """,
                                    (tid, ex_diag_uid),
                                )
                                conn.commit()
                            else:
                                conn.rollback()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        if project_to_brain:
            from graphlode.brain.connectors.odoo_projector import ingest_odoo_bundle_into_brain

            brain_tids = sorted(
                {
                    *(t.tenant_id for t in bundle.tenants),
                    *(a.tenant_id for a in bundle.agreements),
                    *(w.tenant_id for w in bundle.work_events),
                    *(ts.tenant_id for ts in bundle.timesheets),
                    *(cl.tenant_id for cl in bundle.clauses),
                    *(ch.tenant_id for ch in bundle.chatter_notes),
                }
            )
            pool_inst = self._get_pool()
            for btid in brain_tids:
                ingest_odoo_bundle_into_brain(
                    pool_inst,
                    bundle,
                    tenant_id=btid,
                    actor="ingest:odoo_projector",
                )

        return ArchiveIngestResponse(
            archive_relpath=archive_relpath,
            engineers_synced=eng_count,
            tenants_synced=tenants_synced,
            agreements_upserted=agreements_upserted,
            agreements_demoted=agreements_demoted,
            work_events_upserted=work_events_upserted,
            timesheets_upserted=timesheets_upserted,
            clauses_extracted=clauses_extracted,
            clauses_superseded=clauses_superseded,
            waivers_extracted=waivers_extracted,
            chatter_messages_upserted=chatter_messages_upserted,
            diagnostics=diagnostics,
        )

    def _upsert_agreement(
        self,
        cur: psycopg.Cursor[Any],
        tenant_id: str,
        agr: CanonicalAgreement,
    ) -> int:
        win_str = _format_tstzrange(agr.valid_from, agr.valid_to)
        rc_json = json.dumps(
            {k: str(v) for k, v in sorted(agr.rate_card_matrix.items())},
            sort_keys=True,
        )
        sched_json = json.dumps(agr.rate_schedule, sort_keys=True)
        routing_json = json.dumps(agr.realization_routing, sort_keys=True)
        cur.execute(
            """
            SELECT agreement_id
              FROM graphlode.agreements
             WHERE tenant_id = %s
               AND external_system = %s
               AND external_agreement_ref = %s
               AND valid_window && %s::tstzrange
             FOR UPDATE;
            """,
            (tenant_id, agr.external_system, agr.external_agreement_ref, win_str),
        )
        matches = cur.fetchall()
        if len(matches) > 1:
            raise AgreementWindowConflictError(
                f"Agreement {agr.external_agreement_ref!r} overlaps {len(matches)} historical rows"
            )
        if len(matches) == 1:
            agr_id = matches[0][0]
            cur.execute(
                """
                UPDATE graphlode.agreements
                   SET archetype = %s,
                       valid_window = %s::tstzrange,
                       monthly_mrr = %s::numeric,
                       target_ehr_floor = %s::numeric,
                       prepaid_hours_cap = %s::numeric,
                       rate_card_matrix = %s::jsonb,
                       rate_schedule = %s::jsonb,
                       realization_routing = %s::jsonb,
                       prepaid_reset_cadence = %s,
                       b1_value_covered_delivery = %s,
                       b1_covered_salaried_rate = %s::numeric,
                       supersedes_agreement_id = COALESCE(%s, supersedes_agreement_id)
                 WHERE tenant_id = %s AND agreement_id = %s;
                """,
                (
                    agr.archetype,
                    win_str,
                    agr.monthly_mrr,
                    agr.target_ehr_floor,
                    agr.prepaid_hours_cap,
                    rc_json,
                    sched_json,
                    routing_json,
                    agr.prepaid_reset_cadence,
                    agr.b1_value_covered_delivery,
                    agr.b1_covered_salaried_rate,
                    agr.supersedes_agreement_id,
                    tenant_id,
                    agr_id,
                ),
            )
        else:
            cur.execute(
                """
                INSERT INTO graphlode.agreements (
                    tenant_id, external_system, external_agreement_ref, archetype,
                    valid_window, monthly_mrr, target_ehr_floor, prepaid_hours_cap,
                    rate_card_matrix, rate_schedule, realization_routing,
                    prepaid_reset_cadence, b1_value_covered_delivery,
                    b1_covered_salaried_rate, supersedes_agreement_id, ruleset_status
                ) VALUES (
                    %s, %s, %s, %s,
                    %s::tstzrange, %s::numeric, %s::numeric, %s::numeric,
                    %s::jsonb, %s::jsonb, %s::jsonb,
                    %s, %s,
                    %s::numeric, %s, 'DRAFT_UNVERIFIED'
                )
                RETURNING agreement_id;
                """,
                (
                    tenant_id,
                    agr.external_system,
                    agr.external_agreement_ref,
                    agr.archetype,
                    win_str,
                    agr.monthly_mrr,
                    agr.target_ehr_floor,
                    agr.prepaid_hours_cap,
                    rc_json,
                    sched_json,
                    routing_json,
                    agr.prepaid_reset_cadence,
                    agr.b1_value_covered_delivery,
                    agr.b1_covered_salaried_rate,
                    agr.supersedes_agreement_id,
                ),
            )
            ins = cur.fetchone()
            assert ins is not None
            agr_id = ins[0]

        self._age_upsert_vertex(
            cur,
            label="Agreement",
            key_name="agreement_id",
            key_val=str(agr_id),
        )
        return 1

    def _resolve_agreement_id(
        self,
        cur: psycopg.Cursor[Any],
        tenant_id: str,
        external_system: str,
        external_agreement_ref: str | None,
        service_timestamp: datetime,
    ) -> UUID | None:
        if external_agreement_ref is not None:
            cur.execute(
                """
                SELECT agreement_id
                  FROM graphlode.agreements
                 WHERE tenant_id = %s
                   AND external_system = %s
                   AND external_agreement_ref = %s
                 ORDER BY CASE WHEN %s::timestamptz <@ valid_window THEN 0 ELSE 1 END,
                          lower(valid_window) DESC
                 LIMIT 1;
                """,
                (tenant_id, external_system, external_agreement_ref, service_timestamp),
            )
            row = cur.fetchone()
            if row is not None:
                return row[0] if isinstance(row[0], UUID) else UUID(str(row[0]))

        cur.execute(
            """
            SELECT agreement_id
              FROM graphlode.agreements
             WHERE tenant_id = %s
               AND %s::timestamptz <@ valid_window
             ORDER BY lower(valid_window) DESC;
            """,
            (tenant_id, service_timestamp),
        )
        covering = cur.fetchall()
        if len(covering) == 1:
            val = covering[0][0]
            return val if isinstance(val, UUID) else UUID(str(val))
        return None

    def _upsert_clause(
        self,
        cur: psycopg.Cursor[Any],
        tenant_id: str,
        cl_obj: CanonicalContractClause,
        vec: list[float],
        *,
        embedding_model_id: str | None = None,
    ) -> tuple[int, int]:
        win_str = _format_tstzrange(cl_obj.valid_from, cl_obj.valid_to)
        if cl_obj.clause_origin == "upstream":
            incoming_sha = compute_clause_terms_sha256(
                clause_code=cl_obj.clause_code,
                clause_category=cl_obj.clause_category,
                language=cl_obj.language,
                sanitized_text=cl_obj.sanitized_text,
                rate_overrides=cl_obj.rate_overrides,
                valid_window_utc=format_valid_window_utc(cl_obj.valid_from, cl_obj.valid_to),
            )
            cur.execute(
                """
                SELECT canonical_payload
                  FROM graphlode.domain_entities
                 WHERE tenant_id = %s
                   AND external_system = %s
                   AND entity_type = 'contract_clause'
                   AND external_entity_ref = %s
                   AND tx_superseded_at IS NULL
                 FOR UPDATE;
                """,
                (tenant_id, cl_obj.external_system, cl_obj.external_clause_ref),
            )
            act_row = cur.fetchone()
            if act_row is not None:
                act_p = json.loads(act_row[0]) if isinstance(act_row[0], str) else act_row[0]
                if (
                    isinstance(act_p, dict)
                    and act_p.get("clause_origin") == "workbench_rider"
                    and act_p.get("overridden_upstream_sha256") == incoming_sha
                ):
                    return (0, 0)
            else:
                cur.execute(
                    """
                    SELECT canonical_payload
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s
                       AND external_system = %s
                       AND entity_type = 'contract_clause'
                       AND external_entity_ref = %s
                       AND tx_superseded_at IS NOT NULL
                     ORDER BY tx_superseded_at DESC, tx_recorded_at DESC
                     LIMIT 1;
                    """,
                    (tenant_id, cl_obj.external_system, cl_obj.external_clause_ref),
                )
                sup_row = cur.fetchone()
                if sup_row is not None:
                    sup_p = json.loads(sup_row[0]) if isinstance(sup_row[0], str) else sup_row[0]
                    if (
                        isinstance(sup_p, dict)
                        and sup_p.get("superseded_by_workbench") is True
                        and sup_p.get("superseded_upstream_sha256") == incoming_sha
                    ):
                        return (0, 0)

        payload: dict[str, Any] = {
            "untrusted_data": True,
            "external_agreement_ref": cl_obj.external_agreement_ref,
            "clause_code": cl_obj.clause_code,
            "clause_category": cl_obj.clause_category,
            "language": cl_obj.language,
            "sanitized_text": cl_obj.sanitized_text,
            "rate_overrides": {k: str(v) for k, v in sorted(cl_obj.rate_overrides.items())},
            "clause_origin": cl_obj.clause_origin,
        }
        if cl_obj.rider_slug is not None:
            payload["rider_slug"] = cl_obj.rider_slug
        if cl_obj.overridden_upstream_sha256 is not None:
            payload["overridden_upstream_sha256"] = cl_obj.overridden_upstream_sha256
        if cl_obj.clause_role is not None:
            payload["clause_role"] = cl_obj.clause_role

        c_uid, sup_uid, _, _ = self._upsert_domain_entity(
            cur,
            tenant_id=tenant_id,
            external_system=cl_obj.external_system,
            external_entity_ref=cl_obj.external_clause_ref,
            entity_type="contract_clause",
            payload=payload,
            valid_from_iso=cl_obj.valid_from.isoformat(),
            valid_to_iso=cl_obj.valid_to.isoformat() if cl_obj.valid_to else "infinity",
            valid_window_str=win_str,
            embedding_vec=vec,
            embedding_model_id=embedding_model_id,
            clause_role=cl_obj.clause_role,
        )
        agr_id = self._resolve_agreement_id(
            cur,
            tenant_id,
            cl_obj.external_system,
            cl_obj.external_agreement_ref,
            cl_obj.valid_from,
        )
        if agr_id is not None:
            self._age_merge_edge(
                cur,
                src_label="Agreement",
                src_key="agreement_id",
                src_val=str(agr_id),
                edge="GOVERNS",
                dst_label="ContractClause",
                dst_key="entity_uid",
                dst_val=str(c_uid),
            )
        return (1, 1 if sup_uid is not None else 0)

    def _upsert_work_event(
        self,
        cur: psycopg.Cursor[Any],
        tenant_id: str,
        ev: CanonicalWorkEvent,
        diagnostics: list[IngestionDiagnostic],
    ) -> bool:
        agr_id = self._resolve_agreement_id(
            cur,
            tenant_id,
            ev.external_system,
            ev.external_agreement_ref,
            ev.service_timestamp,
        )
        if agr_id is None:
            diagnostics.append(
                IngestionDiagnostic(
                    code="unlinked_work_event",
                    message=(
                        f"Work event {ev.external_source_model}:{ev.external_event_ref} "
                        "could not be linked to a single covering agreement"
                    ),
                    tenant_id=tenant_id,
                    external_record_ref=ev.external_event_ref,
                )
            )
            return False

        custom_fields_json = json.dumps(ev.custom_fields, sort_keys=True)
        cur.execute(
            """
            INSERT INTO graphlode.work_events (
                tenant_id, agreement_id, external_system, external_source_model,
                external_event_ref, priority_level, service_timestamp,
                authoritative_sla_due_at, escalation_tier, ci_asset_refs,
                custom_fields, shift_start_ts, shift_end_ts
            ) VALUES (
                %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s::text[],
                %s::jsonb, %s, %s
            )
            ON CONFLICT (tenant_id, external_system, external_source_model, external_event_ref)
            DO UPDATE SET
                agreement_id = CASE
                    WHEN EXISTS (
                        SELECT 1 FROM graphlode.conservation_ledger cl
                         WHERE cl.tenant_id = graphlode.work_events.tenant_id
                           AND cl.event_id = graphlode.work_events.event_id
                    ) OR EXISTS (
                        SELECT 1 FROM graphlode_ops.outbox_queue oq
                         WHERE oq.tenant_id = graphlode.work_events.tenant_id
                           AND oq.event_id = graphlode.work_events.event_id
                    ) OR EXISTS (
                        SELECT 1 FROM graphlode_ops.triage_queue tq
                         WHERE tq.tenant_id = graphlode.work_events.tenant_id
                           AND tq.event_id = graphlode.work_events.event_id
                    ) THEN graphlode.work_events.agreement_id
                    ELSE EXCLUDED.agreement_id
                END,
                priority_level = EXCLUDED.priority_level,
                service_timestamp = EXCLUDED.service_timestamp,
                authoritative_sla_due_at = EXCLUDED.authoritative_sla_due_at,
                escalation_tier = EXCLUDED.escalation_tier,
                ci_asset_refs = EXCLUDED.ci_asset_refs,
                custom_fields = EXCLUDED.custom_fields,
                shift_start_ts = EXCLUDED.shift_start_ts,
                shift_end_ts = EXCLUDED.shift_end_ts
            RETURNING event_id, agreement_id;
            """,
            (
                tenant_id,
                agr_id,
                ev.external_system,
                ev.external_source_model,
                ev.external_event_ref,
                ev.priority_level,
                ev.service_timestamp,
                ev.authoritative_sla_due_at,
                ev.escalation_tier,
                ev.ci_asset_refs,
                custom_fields_json,
                ev.shift_start_ts,
                ev.shift_end_ts,
            ),
        )
        res = cur.fetchone()
        assert res is not None
        ev_id, final_agr_id = res[0], res[1]

        self._age_merge_edge(
            cur,
            src_label="Agreement",
            src_key="agreement_id",
            src_val=str(final_agr_id),
            edge="GOVERNS",
            dst_label="WorkEvent",
            dst_key="event_id",
            dst_val=str(ev_id),
        )
        for ci_ref in ev.ci_asset_refs:
            self._age_merge_edge(
                cur,
                src_label="WorkEvent",
                src_key="event_id",
                src_val=str(ev_id),
                edge="AFFECTS_CI",
                dst_label="CIAsset",
                dst_key="ci_ref",
                dst_val=ci_ref,
            )
        return True

    def _upsert_timesheet(
        self,
        cur: psycopg.Cursor[Any],
        tenant_id: str,
        ts: CanonicalTimesheetEntry,
        diagnostics: list[IngestionDiagnostic],
    ) -> int:
        cur.execute(
            """
            SELECT event_id, agreement_id
              FROM graphlode.work_events
             WHERE tenant_id = %s
               AND external_system = %s
               AND external_source_model = %s
               AND external_event_ref = %s;
            """,
            (tenant_id, ts.external_system, ts.external_source_model, ts.external_event_ref),
        )
        ev_row = cur.fetchone()
        if ev_row is None:
            return 0
        ev_id, agr_id = ev_row[0], ev_row[1]

        cur.execute(
            "SELECT 1 FROM graphlode.capacity_allocations "
            "WHERE engineer_id = %s AND staff_role = 'ENGINEER';",
            (ts.engineer_id,),
        )
        if cur.fetchone() is None:
            diagnostics.append(
                IngestionDiagnostic(
                    code="unknown_engineer_ref",
                    message=(
                        f"Timesheet {ts.external_timesheet_ref} cites "
                        f"invisible/unknown engineer {ts.engineer_id}"
                    ),
                    tenant_id=tenant_id,
                    external_record_ref=ts.external_timesheet_ref,
                )
            )

        win_str = _format_tstzrange(ts.service_timestamp, None)
        payload = {
            "event_id": str(ev_id),
            "agreement_id": str(agr_id),
            "external_source_model": ts.external_source_model,
            "external_event_ref": ts.external_event_ref,
            "engineer_id": ts.engineer_id,
            "hours": str(ts.hours),
            "service_timestamp": ts.service_timestamp.isoformat(),
        }
        self._upsert_domain_entity(
            cur,
            tenant_id=tenant_id,
            external_system=ts.external_system,
            external_entity_ref=ts.external_timesheet_ref,
            entity_type="timesheet_entry",
            payload=payload,
            valid_from_iso=ts.service_timestamp.isoformat(),
            valid_to_iso="infinity",
            valid_window_str=win_str,
            embedding_vec=None,
        )
        return 1

    def _upsert_chatter_note(
        self,
        cur: psycopg.Cursor[Any],
        tenant_id: str,
        note: CanonicalChatterNote,
        vec: list[float] | None,
        *,
        embedding_model_id: str | None = None,
    ) -> bool:
        win_str = _format_tstzrange(note.valid_from, note.valid_to)
        payload = {
            "untrusted_data": True,
            "external_source_model": note.external_source_model,
            "external_event_ref": note.external_event_ref,
            "external_agreement_ref": note.external_agreement_ref,
            "waived_clause_ref": note.waived_clause_ref,
            "author_is_internal_staff": note.author_is_internal_staff,
            "author_employee_ref": note.author_employee_ref,
            "sanitized_text": note.sanitized_text,
        }
        n_uid, _, _, _ = self._upsert_domain_entity(
            cur,
            tenant_id=tenant_id,
            external_system=note.external_system,
            external_entity_ref=note.external_message_ref,
            entity_type=note.entity_kind,
            payload=payload,
            valid_from_iso=note.valid_from.isoformat(),
            valid_to_iso=note.valid_to.isoformat() if note.valid_to else "infinity",
            valid_window_str=win_str,
            embedding_vec=vec,
            embedding_model_id=embedding_model_id,
        )
        vlabel = _resolve_age_vlabel(note.entity_kind)

        if (
            note.entity_kind in {"waiver", "chatter_promise"}
            and note.external_event_ref is not None
        ):
            cur.execute(
                """
                SELECT event_id
                  FROM graphlode.work_events
                 WHERE tenant_id = %s
                   AND external_system = %s
                   AND external_source_model = %s
                   AND external_event_ref = %s;
                """,
                (
                    tenant_id,
                    note.external_system,
                    note.external_source_model,
                    note.external_event_ref,
                ),
            )
            ev_row = cur.fetchone()
            if ev_row is not None:
                self._age_merge_edge(
                    cur,
                    src_label="WorkEvent",
                    src_key="event_id",
                    src_val=str(ev_row[0]),
                    edge="CITES_PROVENANCE",
                    dst_label=vlabel,
                    dst_key="entity_uid",
                    dst_val=str(n_uid),
                )

        # Guard [:WAIVES] on non-null waived_clause_ref resolving to an active ContractClause
        if note.entity_kind in {"waiver", "chatter_promise"} and note.waived_clause_ref is not None:
            cur.execute(
                """
                SELECT entity_uid
                  FROM graphlode.domain_entities
                 WHERE tenant_id = %s
                   AND external_system = %s
                   AND entity_type = 'contract_clause'
                   AND external_entity_ref = %s
                   AND tx_superseded_at IS NULL
                 LIMIT 1;
                """,
                (tenant_id, note.external_system, note.waived_clause_ref),
            )
            cl_row = cur.fetchone()
            if cl_row is not None:
                self._age_merge_edge(
                    cur,
                    src_label=vlabel,
                    src_key="entity_uid",
                    src_val=str(n_uid),
                    edge="WAIVES",
                    dst_label="ContractClause",
                    dst_key="entity_uid",
                    dst_val=str(cl_row[0]),
                )

        return note.entity_kind in {"waiver", "chatter_promise"}

    def sync_from_external_odoo(
        self,
        adapter: ExternalOdooAdapter,
        request: OdooSyncRequest,
    ) -> OdooSyncResponse:
        tid = validate_tenant_slug(request.tenant_id)
        if request.sync_engineers and not self._control_dsn:
            raise RuntimeError("control_dsn is required when sync_engineers=True")

        # Short read-only tx to read existing cursors, mappings, known_event_refs & approvers
        known_event_refs: dict[str, list[str]] = {}
        with self._get_pool().connection() as conn:
            studio_mappings = load_tenant_mappings(conn, tid)
            with conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);", (tid,)
                )
                cur.execute(
                    """
                    SELECT external_source_model, external_event_ref
                      FROM graphlode.work_events
                     WHERE tenant_id = %s
                       AND external_system = 'odoo_ext';
                    """,
                    (tid,),
                )
                for src_m, ev_ref in cur.fetchall():
                    known_event_refs.setdefault(str(src_m), []).append(str(ev_ref))
            conn.rollback()
        existing_cursors = {
            c.source_model: c
            for c in self.get_sync_cursors(tid, external_system="odoo_ext").cursors
        }
        verified_approvers = self.load_verified_staff_approvers(
            target_tids=[tid],
            external_system="odoo_ext",
        )

        # Stage 1: Lock-free External-Odoo HTTP fetches (ZERO open DB connections)
        engineers = (
            adapter.fetch_engineers(page_size=request.page_size) if request.sync_engineers else []
        )
        delta_bundle = adapter.fetch_tenant_delta(
            tid,
            existing_cursors=existing_cursors,
            studio_mappings=studio_mappings,
            verified_staff_approvers=verified_approvers,
            known_event_refs=known_event_refs,
            page_size=request.page_size,
        )
        combined = delta_bundle.model_copy(update={"engineers": engineers})

        # Stage 2: Bounded micro-batch persistence
        ing_res = self.ingest_bundle(
            combined,
            sync_engineers=request.sync_engineers,
            refresh_hourly_costs=request.refresh_hourly_costs,
        )
        final_cursors = self.get_sync_cursors(tid, external_system="odoo_ext").cursors

        return OdooSyncResponse(
            tenant_id=tid,
            engineers_synced=ing_res.engineers_synced,
            agreements_upserted=ing_res.agreements_upserted,
            agreements_demoted=ing_res.agreements_demoted,
            work_events_upserted=ing_res.work_events_upserted,
            timesheets_upserted=ing_res.timesheets_upserted,
            clauses_extracted=ing_res.clauses_extracted,
            clauses_superseded=ing_res.clauses_superseded,
            waivers_extracted=ing_res.waivers_extracted,
            chatter_messages_upserted=ing_res.chatter_messages_upserted,
            cursors=final_cursors,
            diagnostics=ing_res.diagnostics,
        )
