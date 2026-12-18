"""Connection pool (psycopg_pool) and SAVEPOINT speculative dry-run engine."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg import pq
from psycopg_pool import ConnectionPool, PoolTimeout

from graphlode.db.errors import (
    ConstraintDetail,
    CypherInjectionError,
    EntitlementMismatchError,
    GraphlodeConstraintError,
    map_psycopg_error,
)
from graphlode.sandbox.models import (
    DryRunRequest,
    DryRunResponse,
    LedgerEntrySpec,
    TrajectoryRecord,
)
from graphlode.sandbox.outbox import (
    assert_internal_chatter_safe,
    insert_outbox_note_on_cursor,
    validate_tenant_slug,
)
from graphlode.sandbox.trajectory import TrajectorySink

_TWO_LEG_INSERT_SQL = """
INSERT INTO graphlode.conservation_ledger (
    tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
    engineer_id, bucket, realization_class, debit_hours, credit_hours,
    economic_value, provenance_entity_uid, prev_hash, row_hash
) VALUES
    (
        %s, %s, 0, %s, %s, %s, %s, %s, %s, %s,
        COALESCE(
            %s::numeric(14,2),
            graphlode.compute_expected_ledger_economic_value(
                %s, %s, %s, %s, %s, %s, %s, %s, %s
            )
        ),
        %s, repeat('0', 64), repeat('0', 64)
    ),
    (
        %s, %s, 0, %s, %s, %s, %s, %s, %s, %s,
        COALESCE(
            %s::numeric(14,2),
            graphlode.compute_expected_ledger_economic_value(
                %s, %s, %s, %s, %s, %s, %s, %s, %s
            )
        ),
        %s, repeat('0', 64), repeat('0', 64)
    )
RETURNING entry_id, economic_value;
"""


class ConnectionCheckoutPool:
    """Bounded thread-safe psycopg_pool wrapper with TCP keepalives and max_lifetime."""

    def __init__(
        self,
        dsn: str,
        *,
        min_size: int = 2,
        max_size: int = 8,
        checkout_timeout_sec: float = 5.0,
        max_lifetime_sec: float = 1800.0,
        connect_timeout_sec: int = 5,
    ) -> None:
        if min_size < 0 or max_size < 1 or min_size > max_size:
            raise ValueError(
                "Invalid pool bounds: require 0 <= min_size <= max_size and max_size >= 1"
            )
        self._dsn = dsn
        self._max_size = max_size
        self._timeout = checkout_timeout_sec
        self._closed = False
        conn_kwargs: dict[str, Any] = {
            "autocommit": False,
            "connect_timeout": max(1, int(connect_timeout_sec)),
        }
        # TCP keepalives only apply to TCP sockets (libpq ignores or warns on Unix sockets)
        if "host=/" not in dsn:
            conn_kwargs.update(
                {
                    "keepalives": 1,
                    "keepalives_idle": 30,
                    "keepalives_interval": 10,
                    "keepalives_count": 3,
                }
            )
        self._pool: ConnectionPool[psycopg.Connection[Any]] = ConnectionPool(
            conninfo=dsn,
            min_size=min_size,
            max_size=max_size,
            timeout=checkout_timeout_sec,
            max_lifetime=max_lifetime_sec,
            max_idle=300.0,
            kwargs=conn_kwargs,
            open=True,
        )
        if min_size > 0:
            self._pool.wait(timeout=max(checkout_timeout_sec, 10.0))

    @property
    def dsn(self) -> str:
        return self._dsn

    def _is_closed(self) -> bool:
        return self._closed or self._pool.closed

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[Any]]:
        """Check out a live IDLE connection and rollback any uncommitted state before return."""
        if self._is_closed():
            raise RuntimeError("ConnectionCheckoutPool is closed")
        try:
            with self._pool.connection(timeout=self._timeout) as conn:
                try:
                    yield conn
                finally:
                    if (
                        not conn.closed
                        and not conn.broken
                        and conn.info.transaction_status != pq.TransactionStatus.IDLE
                    ):
                        conn.rollback()
        except PoolTimeout as exc:
            raise TimeoutError("Timed out waiting for psycopg3 connection from pool") from exc

    def close(self) -> None:
        """Close all idle pooled connections cleanly."""
        self._closed = True
        self._pool.close()


def resolve_pool_bounds(
    default_min: int = 2,
    default_max: int = 8,
) -> tuple[int, int]:
    """Read optional GRAPHLODE_DB_POOL_MIN / GRAPHLODE_DB_POOL_MAX env bounds."""
    raw_min = os.environ.get("GRAPHLODE_DB_POOL_MIN", "").strip()
    raw_max = os.environ.get("GRAPHLODE_DB_POOL_MAX", "").strip()
    min_sz = int(raw_min) if raw_min else default_min
    max_sz = int(raw_max) if raw_max else default_max
    if min_sz < 0 or max_sz < 1 or min_sz > max_sz:
        raise ValueError(f"Invalid GRAPHLODE_DB_POOL_MIN={min_sz} / GRAPHLODE_DB_POOL_MAX={max_sz}")
    return min_sz, max_sz


class SandboxEngine:
    """Evaluates speculative or committed multi-action candidate branches inside SAVEPOINTs."""

    def __init__(
        self,
        pool: ConnectionCheckoutPool | None = None,
        *,
        trajectory_sink: TrajectorySink | None = None,
        default_grace_seconds: int = 60,
        require_timesheets_on_commit: bool = False,
        forbid_commit_domain_entities: bool = False,
        forbid_cypher_calls: bool = False,
    ) -> None:
        self._pool = pool
        self._trajectory_sink = trajectory_sink
        self._default_grace_seconds = default_grace_seconds
        self._require_timesheets_on_commit = require_timesheets_on_commit
        self._forbid_commit_domain_entities = forbid_commit_domain_entities
        self._forbid_cypher_calls = forbid_cypher_calls

    @staticmethod
    def _serialize_action_payload(request: DryRunRequest) -> dict[str, Any]:
        return {
            "domain_entities": [e.model_dump(mode="json") for e in request.domain_entities],
            "cypher_calls": [c.model_dump(mode="json") for c in request.cypher_calls],
            "ledger_entries": [le.model_dump(mode="json") for le in request.ledger_entries],
            "outbox_notes": [n.model_dump(mode="json") for n in request.outbox_notes],
        }

    def _record_trajectory(
        self,
        request: DryRunRequest,
        response: DryRunResponse,
    ) -> None:
        if self._trajectory_sink is None:
            return
        self._trajectory_sink.append(
            TrajectoryRecord(
                tenant_id=request.tenant_id,
                episode_id=request.episode_id,
                attempt_index=request.attempt_index,
                tx_batch_id=request.tx_batch_id,
                recorded_at=datetime.now(UTC),
                committed=response.committed,
                passed=response.valid,
                gl_code=response.gl_code,
                constraint_detail=response.detail,
                action_payload=self._serialize_action_payload(request),
                cognitive_trace=request.cognitive_trace,
                latency_us=response.latency_us,
            )
        )

    def _execute_on_connection(
        self,
        conn: psycopg.Connection[Any],
        request: DryRunRequest,
        *,
        owns_outer_tx: bool,
        t0: float,
    ) -> tuple[DryRunResponse, DryRunRequest]:
        tid = request.tenant_id
        inserted_entities: list[UUID] = []
        queued_outbox: list[UUID] = []
        savepoint_opened = False

        # Sub-millisecond pipelined fast path for pure 2-leg speculative ledger dry-runs
        has_auto_monetized_reversal = any(
            leg.economic_value is None
            and (
                leg.bucket in ("VARIATION_DRAFT_OR_APPROVED", "QBR_GOODWILL_LEDGER")
                or (
                    leg.bucket in ("COVERED_AYCE_DELIVERY", "PREPAID_BLOCK_BURNDOWN")
                    and leg.realization_class is not None
                )
            )
            and leg.credit_hours > Decimal("0.00")
            for leg in request.ledger_entries
        )
        if (
            not request.commit
            and len(request.ledger_entries) == 2
            and not request.domain_entities
            and not request.cypher_calls
            and not request.outbox_notes
            and not has_auto_monetized_reversal
            and conn.info.transaction_status != pq.TransactionStatus.INERROR
        ):
            l0, l1 = request.ledger_entries[0], request.ledger_entries[1]
            try:
                with conn.cursor() as cur, conn.pipeline():
                    if owns_outer_tx:
                        cur.execute("SET LOCAL lock_timeout = '250ms';")
                        cur.execute("SET LOCAL statement_timeout = '2s';")
                    cur.execute(
                        "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                        (tid,),
                        prepare=True,
                    )
                    cur.execute("SAVEPOINT sp_branch;")
                    savepoint_opened = True
                    cur.execute(
                        _TWO_LEG_INSERT_SQL,
                        (
                            request.tx_batch_id,
                            tid,
                            l0.event_id,
                            l0.agreement_id,
                            l0.engineer_id,
                            l0.bucket,
                            l0.realization_class,
                            l0.debit_hours,
                            l0.credit_hours,
                            l0.economic_value,
                            tid,
                            l0.event_id,
                            l0.agreement_id,
                            l0.engineer_id,
                            l0.bucket,
                            l0.realization_class,
                            l0.debit_hours,
                            l0.credit_hours,
                            l0.provenance_entity_uid,
                            l0.provenance_entity_uid,
                            request.tx_batch_id,
                            tid,
                            l1.event_id,
                            l1.agreement_id,
                            l1.engineer_id,
                            l1.bucket,
                            l1.realization_class,
                            l1.debit_hours,
                            l1.credit_hours,
                            l1.economic_value,
                            tid,
                            l1.event_id,
                            l1.agreement_id,
                            l1.engineer_id,
                            l1.bucket,
                            l1.realization_class,
                            l1.debit_hours,
                            l1.credit_hours,
                            l1.provenance_entity_uid,
                            l1.provenance_entity_uid,
                        ),
                        prepare=True,
                    )
                    ret_rows = cur.fetchall()
                    # Speculative commit=False branch: validate GL001-GL010 without firing
                    # deferred commit-time hash-chain sealing (zero production ledger lock!).
                    cur.execute(
                        "SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;"
                    )
                    cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;")
                    cur.execute("ROLLBACK TO SAVEPOINT sp_branch;")
                    cur.execute("RELEASE SAVEPOINT sp_branch;")
                savepoint_opened = False
                if owns_outer_tx:
                    conn.rollback()
                resolved_req = request
                if len(ret_rows) == 2 and (l0.economic_value is None or l1.economic_value is None):
                    resolved_req = request.model_copy(
                        update={
                            "ledger_entries": [
                                l0.model_copy(
                                    update={"economic_value": Decimal(str(ret_rows[0][1]))}
                                ),
                                l1.model_copy(
                                    update={"economic_value": Decimal(str(ret_rows[1][1]))}
                                ),
                            ]
                        }
                    )
                latency_us = max(1, int((time.perf_counter() - t0) * 1_000_000))
                return (
                    DryRunResponse(
                        valid=True,
                        committed=False,
                        episode_id=request.episode_id,
                        attempt_index=request.attempt_index,
                        tx_batch_id=request.tx_batch_id,
                        latency_us=latency_us,
                    ),
                    resolved_req,
                )
            except (psycopg.Error, GraphlodeConstraintError) as exc:
                self._recover_failed_branch(
                    conn, owns_outer_tx=owns_outer_tx, sp_open=savepoint_opened
                )
                return self._build_error_response(request, exc, t0), request

        try:
            resolved_legs: list[LedgerEntrySpec] = []
            with conn.cursor() as cur:
                if owns_outer_tx:
                    cur.execute("SET LOCAL lock_timeout = '250ms';")
                    cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute("SAVEPOINT sp_branch;")
                savepoint_opened = True
                cur.execute("SET CONSTRAINTS ALL DEFERRED;")

                if (
                    request.commit
                    and self._forbid_commit_domain_entities
                    and request.domain_entities
                ):
                    raise EntitlementMismatchError(
                        ConstraintDetail(
                            code="GL005",
                            error="EntitlementMismatchError",
                            tenant_id=tid,
                            tx_batch_id=request.tx_batch_id,
                            context={
                                "domain_entities_count": len(request.domain_entities),
                                "reason": "untrusted_commit_domain_entities",
                            },
                        )
                    )

                for ent in request.domain_entities:
                    ent_uid = ent.entity_uid or uuid4()
                    cur.execute(
                        """
                        INSERT INTO graphlode.domain_entities (
                            entity_uid, tenant_id, external_system, external_entity_ref,
                            entity_type, schema_version, canonical_payload, valid_window,
                            age_element_id
                        ) VALUES (
                            %s, %s, %s, %s,
                            %s, %s, %s::jsonb, %s::tstzrange,
                            %s
                        );
                        """,
                        (
                            ent_uid,
                            tid,
                            ent.external_system,
                            ent.external_entity_ref,
                            ent.entity_type,
                            ent.schema_version,
                            json.dumps(ent.canonical_payload, sort_keys=True),
                            ent.valid_window,
                            ent.age_element_id,
                        ),
                    )
                    inserted_entities.append(ent_uid)

                if request.cypher_calls and (
                    self._forbid_cypher_calls
                    or (request.commit and self._forbid_commit_domain_entities)
                ):
                    raise CypherInjectionError(
                        ConstraintDetail(
                            code="GL008",
                            error="CypherInjectionError",
                            tenant_id=tid,
                            tx_batch_id=request.tx_batch_id,
                            context={
                                "cypher_calls_count": len(request.cypher_calls),
                                "reason": "untrusted_cypher_calls_forbidden",
                            },
                        )
                    )

                for cypher in request.cypher_calls:
                    cur.execute(
                        "SELECT * FROM graphlode.exec_cypher(%s, %s::ag_catalog.agtype);",
                        (cypher.query, json.dumps(cypher.params)),
                    )
                    _ = cur.fetchall()

                for leg in request.ledger_entries:
                    leg_econ = leg.economic_value
                    if (
                        leg_econ is None
                        and (
                            leg.bucket in ("VARIATION_DRAFT_OR_APPROVED", "QBR_GOODWILL_LEDGER")
                            or (
                                leg.bucket in ("COVERED_AYCE_DELIVERY", "PREPAID_BLOCK_BURNDOWN")
                                and leg.realization_class is not None
                            )
                        )
                        and leg.credit_hours > Decimal("0.00")
                        and leg.debit_hours == Decimal("0.00")
                    ):
                        cur.execute(
                            """
                            SELECT cl.economic_value
                              FROM graphlode.conservation_ledger cl
                             WHERE cl.tenant_id = %s
                               AND cl.event_id = %s
                               AND cl.agreement_id = %s
                               AND cl.bucket = %s
                               AND COALESCE(cl.realization_class, '') = %s
                               AND (
                                   (cl.debit_hours = %s AND cl.credit_hours = 0.00)
                                   OR (cl.credit_hours = %s AND cl.debit_hours = 0.00)
                               )
                             GROUP BY cl.economic_value
                            HAVING COUNT(*) FILTER (
                                       WHERE cl.debit_hours = %s AND cl.credit_hours = 0.00
                                   )
                                 > COUNT(*) FILTER (
                                       WHERE cl.credit_hours = %s AND cl.debit_hours = 0.00
                                   )
                             ORDER BY cl.economic_value ASC
                             LIMIT 1;
                            """,
                            (
                                tid,
                                leg.event_id,
                                leg.agreement_id,
                                leg.bucket,
                                leg.realization_class or "",
                                leg.credit_hours,
                                leg.credit_hours,
                                leg.credit_hours,
                                leg.credit_hours,
                            ),
                        )
                        unrev_row = cur.fetchone()
                        if unrev_row is not None:
                            leg_econ = Decimal(str(unrev_row[0])).quantize(Decimal("0.01"))
                        else:
                            leg_econ = Decimal("0.00")

                    cur.execute(
                        """
                        INSERT INTO graphlode.conservation_ledger (
                            tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                            engineer_id, bucket, realization_class, debit_hours, credit_hours,
                            economic_value, provenance_entity_uid, prev_hash, row_hash
                        ) VALUES (
                            %s, %s, 0, %s, %s,
                            %s, %s, %s, %s, %s,
                            COALESCE(
                                %s::numeric(14,2),
                                graphlode.compute_expected_ledger_economic_value(
                                    %s, %s, %s, %s, %s, %s, %s, %s, %s
                                )
                            ),
                            %s, repeat('0', 64), repeat('0', 64)
                        )
                        RETURNING economic_value;
                        """,
                        (
                            request.tx_batch_id,
                            tid,
                            leg.event_id,
                            leg.agreement_id,
                            leg.engineer_id,
                            leg.bucket,
                            leg.realization_class,
                            leg.debit_hours,
                            leg.credit_hours,
                            leg_econ,
                            tid,
                            leg.event_id,
                            leg.agreement_id,
                            leg.engineer_id,
                            leg.bucket,
                            leg.realization_class,
                            leg.debit_hours,
                            leg.credit_hours,
                            leg.provenance_entity_uid,
                            leg.provenance_entity_uid,
                        ),
                    )
                    ins_econ = cur.fetchone()
                    resolved_val = (
                        Decimal(str(ins_econ[0])).quantize(Decimal("0.01"))
                        if ins_econ is not None
                        else Decimal("0.00")
                    )
                    resolved_legs.append(leg.model_copy(update={"economic_value": resolved_val}))

                for note in request.outbox_notes:
                    obx_id = insert_outbox_note_on_cursor(
                        cur,
                        tenant_id=tid,
                        tx_batch_id=request.tx_batch_id if request.ledger_entries else None,
                        note=note,
                        default_grace_seconds=self._default_grace_seconds,
                    )
                    queued_outbox.append(obx_id)

                if request.commit:
                    cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
                    cur.execute("SET CONSTRAINTS ALL DEFERRED;")
                else:
                    cur.execute(
                        "SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;"
                    )
                    cur.execute("SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;")

                if request.commit and self._require_timesheets_on_commit:
                    src_net_by_event: dict[UUID, Decimal] = {}
                    for leg in resolved_legs:
                        if leg.bucket == "ENGINEER_CAPACITY_SOURCE":
                            src_net_by_event[leg.event_id] = src_net_by_event.get(
                                leg.event_id, Decimal("0.00")
                            ) + (leg.credit_hours - leg.debit_hours)
                    for ev_id, net_src in src_net_by_event.items():
                        if net_src <= Decimal("0.00"):
                            continue
                        cur.execute(
                            """
                            SELECT COUNT(*),
                                   COALESCE(
                                       SUM(
                                           CASE
                                               WHEN pg_catalog.btrim(
                                                        COALESCE(canonical_payload->>'hours', '')
                                                    ) ~ '^-?[0-9]+(\\.[0-9]+)?$'
                                                   THEN pg_catalog.btrim(
                                                            canonical_payload->>'hours'
                                                        )::NUMERIC(14,2)
                                               ELSE 0.00
                                           END
                                       ),
                                       0.00
                                   )
                              FROM graphlode.domain_entities
                             WHERE tenant_id = %s
                               AND entity_type = 'timesheet_entry'
                               AND tx_superseded_at IS NULL
                               AND canonical_payload->>'event_id' = %s;
                            """,
                            (tid, str(ev_id)),
                        )
                        ts_row = cur.fetchone()
                        ts_cnt = int(ts_row[0]) if ts_row is not None else 0
                        ts_hrs = (
                            Decimal(str(ts_row[1])).quantize(Decimal("0.01"))
                            if ts_row is not None
                            else Decimal("0.00")
                        )
                        if ts_cnt == 0 or ts_hrs <= Decimal("0.00"):
                            raise EntitlementMismatchError(
                                ConstraintDetail(
                                    code="GL005",
                                    error="EntitlementMismatchError",
                                    tenant_id=tid,
                                    tx_batch_id=request.tx_batch_id,
                                    context={
                                        "event_id": str(ev_id),
                                        "timesheet_count": ts_cnt,
                                        "timesheet_hours": f"{ts_hrs:.2f}",
                                        "reason": "awaiting_recorded_timesheets",
                                    },
                                )
                            )

                if request.commit:
                    cur.execute("RELEASE SAVEPOINT sp_branch;")
                    savepoint_opened = False
                else:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_branch;")
                    cur.execute("RELEASE SAVEPOINT sp_branch;")
                    savepoint_opened = False
                    inserted_entities = []
                    queued_outbox = []

            if owns_outer_tx:
                if request.commit:
                    conn.commit()
                else:
                    conn.rollback()

            resolved_req = (
                request.model_copy(update={"ledger_entries": resolved_legs})
                if resolved_legs
                else request
            )
            latency_us = max(1, int((time.perf_counter() - t0) * 1_000_000))
            return (
                DryRunResponse(
                    valid=True,
                    committed=request.commit,
                    episode_id=request.episode_id,
                    attempt_index=request.attempt_index,
                    tx_batch_id=request.tx_batch_id,
                    inserted_entity_uids=inserted_entities,
                    queued_outbox_ids=queued_outbox,
                    latency_us=latency_us,
                ),
                resolved_req,
            )
        except (psycopg.Error, GraphlodeConstraintError) as exc:
            self._recover_failed_branch(conn, owns_outer_tx=owns_outer_tx, sp_open=savepoint_opened)
            return self._build_error_response(request, exc, t0), request

    @staticmethod
    def _recover_failed_branch(
        conn: psycopg.Connection[Any],
        *,
        owns_outer_tx: bool,
        sp_open: bool,
    ) -> None:
        if sp_open and not conn.closed and not conn.broken:
            try:
                with conn.cursor() as rcur, conn.pipeline():
                    rcur.execute("ROLLBACK TO SAVEPOINT sp_branch;")
                    rcur.execute("RELEASE SAVEPOINT sp_branch;")
            except psycopg.Error:
                if owns_outer_tx:
                    conn.rollback()
                    return
                raise
        if owns_outer_tx and not conn.closed and not conn.broken:
            conn.rollback()

    @staticmethod
    def _build_error_response(
        request: DryRunRequest,
        exc: psycopg.Error | GraphlodeConstraintError,
        t0: float,
    ) -> DryRunResponse:
        latency_us = max(1, int((time.perf_counter() - t0) * 1_000_000))
        mapped = exc if isinstance(exc, GraphlodeConstraintError) else map_psycopg_error(exc)

        if mapped is not None:
            return DryRunResponse(
                valid=False,
                committed=False,
                episode_id=request.episode_id,
                attempt_index=request.attempt_index,
                tx_batch_id=request.tx_batch_id,
                gl_code=mapped.detail.code,
                explanation=mapped.explain(),
                detail=mapped.detail.model_dump(mode="json"),
                latency_us=latency_us,
            )

        sqlstate = getattr(exc, "sqlstate", None) or "SQL_ERR"
        return DryRunResponse(
            valid=False,
            committed=False,
            episode_id=request.episode_id,
            attempt_index=request.attempt_index,
            tx_batch_id=request.tx_batch_id,
            gl_code=sqlstate,
            explanation={
                "code": sqlstate,
                "error": type(exc).__name__,
                "summary": str(exc),
                "remediation": "Inspect database constraint message and candidate payload.",
            },
            detail={"sqlstate": sqlstate, "message": str(exc)},
            latency_us=latency_us,
        )

    def dry_run(
        self,
        request: DryRunRequest,
        *,
        conn: psycopg.Connection[Any] | None = None,
    ) -> DryRunResponse:
        """Evaluate a candidate branch inside a SAVEPOINT and log its DFSDT trajectory."""
        t0 = time.perf_counter()
        try:
            validate_tenant_slug(request.tenant_id)
            for note in request.outbox_notes:
                assert_internal_chatter_safe(
                    note,
                    tenant_id=request.tenant_id,
                    tx_batch_id=request.tx_batch_id,
                )
        except GraphlodeConstraintError as pre_exc:
            resp = self._build_error_response(request, pre_exc, t0)
            self._record_trajectory(request, resp)
            return resp

        if conn is not None:
            owns_outer = conn.info.transaction_status == pq.TransactionStatus.IDLE
            resp, rec_req = self._execute_on_connection(
                conn,
                request,
                owns_outer_tx=owns_outer,
                t0=t0,
            )
            self._record_trajectory(rec_req, resp)
            return resp

        if self._pool is None:
            raise RuntimeError("SandboxEngine requires either a ConnectionCheckoutPool or conn")

        with self._pool.connection() as pooled_conn:
            resp, rec_req = self._execute_on_connection(
                pooled_conn,
                request,
                owns_outer_tx=True,
                t0=t0,
            )
        self._record_trajectory(rec_req, resp)
        return resp
