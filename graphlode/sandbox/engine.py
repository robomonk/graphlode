"""Zero-dependency LifoQueue connection pool and SAVEPOINT speculative dry-run engine."""

from __future__ import annotations

import json
import queue
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg import pq

from graphlode.db.errors import GraphlodeConstraintError, map_psycopg_error
from graphlode.sandbox.models import (
    DryRunRequest,
    DryRunResponse,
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
    (%s, %s, 0, %s, %s, %s, %s, %s, %s, %s, %s, %s, repeat('0', 64), repeat('0', 64)),
    (%s, %s, 0, %s, %s, %s, %s, %s, %s, %s, %s, %s, repeat('0', 64), repeat('0', 64));
"""


class ConnectionCheckoutPool:
    """Bounded thread-safe LifoQueue of pre-warmed psycopg3 graphlode_app connections."""

    def __init__(
        self,
        dsn: str,
        *,
        min_size: int = 2,
        max_size: int = 8,
        checkout_timeout_sec: float = 5.0,
    ) -> None:
        if min_size < 0 or max_size < 1 or min_size > max_size:
            raise ValueError(
                "Invalid pool bounds: require 0 <= min_size <= max_size and max_size >= 1"
            )
        self._dsn = dsn
        self._max_size = max_size
        self._timeout = checkout_timeout_sec
        self._pool: queue.LifoQueue[psycopg.Connection[Any]] = queue.LifoQueue(maxsize=max_size)
        self._sem = threading.BoundedSemaphore(max_size)
        self._closed = False
        self._lock = threading.Lock()

        prewarmed: list[psycopg.Connection[Any]] = []
        for _ in range(min_size):
            self._sem.acquire()
            prewarmed.append(psycopg.connect(self._dsn, autocommit=False))
        for conn in prewarmed:
            self._pool.put_nowait(conn)
            self._sem.release()

    @property
    def dsn(self) -> str:
        return self._dsn

    def _is_closed(self) -> bool:
        return self._closed

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[Any]]:
        """Check out a clean IDLE connection and rollback any uncommitted state before return."""
        with self._lock:
            if self._is_closed():
                raise RuntimeError("ConnectionCheckoutPool is closed")

        if not self._sem.acquire(timeout=self._timeout):
            raise TimeoutError("Timed out waiting for psycopg3 connection from pool")

        conn: psycopg.Connection[Any] | None = None
        try:
            try:
                candidate = self._pool.get_nowait()
                if candidate.closed or candidate.broken:
                    candidate.close()
                    conn = psycopg.connect(self._dsn, autocommit=False)
                else:
                    conn = candidate
            except queue.Empty:
                conn = psycopg.connect(self._dsn, autocommit=False)

            yield conn
        finally:
            if conn is not None:
                try:
                    if not conn.closed and not conn.broken:
                        if conn.info.transaction_status != pq.TransactionStatus.IDLE:
                            conn.rollback()
                        with self._lock:
                            if self._is_closed():
                                conn.close()
                            else:
                                self._pool.put_nowait(conn)
                    else:
                        conn.close()
                except Exception:
                    conn.close()
            self._sem.release()

    def close(self) -> None:
        """Close all idle pooled connections."""
        with self._lock:
            self._closed = True
        while True:
            try:
                conn = self._pool.get_nowait()
            except queue.Empty:
                break
            conn.close()


class SandboxEngine:
    """Evaluates speculative or committed multi-action candidate branches inside SAVEPOINTs."""

    def __init__(
        self,
        pool: ConnectionCheckoutPool | None = None,
        *,
        trajectory_sink: TrajectorySink | None = None,
        default_grace_seconds: int = 60,
    ) -> None:
        self._pool = pool
        self._trajectory_sink = trajectory_sink
        self._default_grace_seconds = default_grace_seconds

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
    ) -> DryRunResponse:
        tid = request.tenant_id
        inserted_entities: list[UUID] = []
        queued_outbox: list[UUID] = []
        savepoint_opened = False

        # Sub-millisecond pipelined fast path for pure 2-leg speculative ledger dry-runs
        if (
            not request.commit
            and len(request.ledger_entries) == 2
            and not request.domain_entities
            and not request.cypher_calls
            and not request.outbox_notes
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
                            l1.provenance_entity_uid,
                        ),
                        prepare=True,
                    )
                    cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
                    cur.execute("SET CONSTRAINTS ALL DEFERRED;")
                    cur.execute("ROLLBACK TO SAVEPOINT sp_branch;")
                    cur.execute("RELEASE SAVEPOINT sp_branch;")
                savepoint_opened = False
                if owns_outer_tx:
                    conn.rollback()
                latency_us = max(1, int((time.perf_counter() - t0) * 1_000_000))
                return DryRunResponse(
                    valid=True,
                    committed=False,
                    episode_id=request.episode_id,
                    attempt_index=request.attempt_index,
                    tx_batch_id=request.tx_batch_id,
                    latency_us=latency_us,
                )
            except psycopg.Error as exc:
                self._recover_failed_branch(
                    conn, owns_outer_tx=owns_outer_tx, sp_open=savepoint_opened
                )
                return self._build_error_response(request, exc, t0)

        try:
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

                for cypher in request.cypher_calls:
                    cur.execute(
                        "SELECT * FROM graphlode.exec_cypher(%s, %s::ag_catalog.agtype);",
                        (cypher.query, json.dumps(cypher.params)),
                    )
                    _ = cur.fetchall()

                for leg in request.ledger_entries:
                    cur.execute(
                        """
                        INSERT INTO graphlode.conservation_ledger (
                            tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                            engineer_id, bucket, realization_class, debit_hours, credit_hours,
                            economic_value, provenance_entity_uid, prev_hash, row_hash
                        ) VALUES (
                            %s, %s, 0, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s, repeat('0', 64), repeat('0', 64)
                        );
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
                            leg.economic_value,
                            leg.provenance_entity_uid,
                        ),
                    )

                for note in request.outbox_notes:
                    obx_id = insert_outbox_note_on_cursor(
                        cur,
                        tenant_id=tid,
                        tx_batch_id=request.tx_batch_id if request.ledger_entries else None,
                        note=note,
                        default_grace_seconds=self._default_grace_seconds,
                    )
                    queued_outbox.append(obx_id)

                cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
                cur.execute("SET CONSTRAINTS ALL DEFERRED;")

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

            latency_us = max(1, int((time.perf_counter() - t0) * 1_000_000))
            return DryRunResponse(
                valid=True,
                committed=request.commit,
                episode_id=request.episode_id,
                attempt_index=request.attempt_index,
                tx_batch_id=request.tx_batch_id,
                inserted_entity_uids=inserted_entities,
                queued_outbox_ids=queued_outbox,
                latency_us=latency_us,
            )
        except psycopg.Error as exc:
            self._recover_failed_branch(
                conn, owns_outer_tx=owns_outer_tx, sp_open=savepoint_opened
            )
            return self._build_error_response(request, exc, t0)

    @staticmethod
    def _recover_failed_branch(
        conn: psycopg.Connection[Any],
        *,
        owns_outer_tx: bool,
        sp_open: bool,
    ) -> None:
        if sp_open and not conn.closed and not conn.broken:
            try:
                with conn.cursor() as rcur:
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
            resp = self._execute_on_connection(
                conn,
                request,
                owns_outer_tx=owns_outer,
                t0=t0,
            )
            self._record_trajectory(request, resp)
            return resp

        if self._pool is None:
            raise RuntimeError("SandboxEngine requires either a ConnectionCheckoutPool or conn")

        with self._pool.connection() as pooled_conn:
            resp = self._execute_on_connection(
                pooled_conn,
                request,
                owns_outer_tx=True,
                t0=t0,
            )
        self._record_trajectory(request, resp)
        return resp
