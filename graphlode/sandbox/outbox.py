"""Dual-layer GL009 mail.mt_note outbox validator, transport protocol, and three-phase worker."""

from __future__ import annotations

import fcntl
import json
import os
import re
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

import psycopg

from graphlode.db.errors import (
    ConstraintDetail,
    EntitlementMismatchError,
    PublicChatterLeakError,
    TenantContextError,
    map_psycopg_error,
)
from graphlode.db.tx import audit_log, configure_json_logging
from graphlode.sandbox.models import OutboxClaimedItem, OutboxDrainResponse, OutboxNoteInput

_TENANT_RE = re.compile(r"^[a-z0-9_]{3,48}$")
_outbox_logger = configure_json_logging()
_DEFAULT_SPOOL_MAX_BYTES = 16 * 1024 * 1024
_DEFAULT_SPOOL_MAX_FILES = 8
_DEFAULT_LEASE_SECONDS = 45


def _write_all_fd(fd: int, data: bytes) -> None:
    """Loop os.write() until all bytes are written, preventing short-write JSONL truncation."""
    view = memoryview(data)
    written = 0
    total = len(data)
    while written < total:
        n = os.write(fd, view[written:])
        if n <= 0:
            raise OSError("Short write (0 bytes) while appending to outbox spool")
        written += n


def validate_tenant_slug(tenant_id: str) -> str:
    """Enforce canonical tenant slug format (raising GL007 TenantContextError on mismatch)."""
    if not _TENANT_RE.match(tenant_id):
        raise TenantContextError(
            ConstraintDetail(
                code="GL007",
                error="TenantContextError",
                tenant_id=None,
                context={"target_tenant_id": tenant_id, "reason": "invalid_tenant_slug"},
            )
        )
    return tenant_id


def assert_internal_chatter_safe(
    note: OutboxNoteInput | OutboxClaimedItem,
    *,
    tenant_id: str | None = None,
    tx_batch_id: UUID | None = None,
) -> None:
    """Deterministic Python pre-flight guard rejecting any non-internal chatter payload (GL009)."""
    resolved_tid = tenant_id or getattr(note, "tenant_id", None)
    resolved_batch = tx_batch_id or getattr(note, "tx_batch_id", None)
    if (
        note.subtype_xmlid != "mail.mt_note"
        or note.is_internal is not True
        or len(note.recipient_partner_ids) > 0
        or note.email_to is not None
    ):
        raise PublicChatterLeakError(
            ConstraintDetail(
                code="GL009",
                error="PublicChatterLeakError",
                tenant_id=resolved_tid,
                tx_batch_id=resolved_batch,
                context={
                    "subtype_xmlid": note.subtype_xmlid,
                    "is_internal": note.is_internal,
                    "recipient_count": len(note.recipient_partner_ids),
                    "has_email_to": note.email_to is not None,
                },
            )
        )


def build_undo_retraction_body(
    *,
    original_outbox_id: UUID,
    external_receipt_ref: str | None,
    reason: str = "sdm_60s_undo",
) -> str:
    """Format standardized internal retraction note body for post-dispatch Undo."""
    receipt_clause = f" (receipt `{external_receipt_ref}`)" if external_receipt_ref else ""
    return (
        f"[SUPERSEDED BY SDM UNDO] Prior internal note `{original_outbox_id}`"
        f"{receipt_clause} was retracted and reversed (`reason={reason}`)."
    )


class PermanentOutboxDeliveryError(Exception):
    """Raised when an outbox item permanently fails validation and must dead-letter immediately."""


class OutboxTransport(Protocol):
    """Pluggable outbound transport called strictly outside any open PostgreSQL transaction."""

    def deliver(self, item: OutboxClaimedItem) -> str:
        """Deliver an internal mail.mt_note and return the external receipt identifier."""


class CompositeOutboxTransport:
    """Routes archive_spool notes to LocalSpoolTransport and odoo_ext notes to External Odoo."""

    def __init__(
        self,
        odoo_transport: OutboxTransport | None,
        spool_transport: OutboxTransport,
    ) -> None:
        self._odoo_transport = odoo_transport
        self._spool_transport = spool_transport

    def deliver(self, item: OutboxClaimedItem) -> str:
        if item.target_system == "archive_spool":
            return self._spool_transport.deliver(item)
        if item.target_system == "odoo_ext":
            if self._odoo_transport is None:
                raise PermanentOutboxDeliveryError(
                    "ExternalOdooRpcTransport is not configured for target_system='odoo_ext'"
                )
            return self._odoo_transport.deliver(item)
        raise PermanentOutboxDeliveryError(
            f"Unsupported outbox target_system {item.target_system!r}"
        )


class LocalSpoolTransport:
    """Offline archive-pov spool writing bounded, flock-locked JSONL receipts."""

    def __init__(
        self,
        runtime_dir: Path,
        *,
        max_bytes_per_file: int | None = None,
        max_rotated_files: int | None = None,
    ) -> None:
        self._runtime_dir = runtime_dir
        raw_mb = os.environ.get("GRAPHLODE_OUTBOX_SPOOL_MAX_BYTES", "").strip()
        raw_mf = os.environ.get("GRAPHLODE_OUTBOX_SPOOL_MAX_FILES", "").strip()
        self._max_bytes = (
            max_bytes_per_file
            if max_bytes_per_file is not None
            else (int(raw_mb) if raw_mb else _DEFAULT_SPOOL_MAX_BYTES)
        )
        self._max_files = (
            max_rotated_files
            if max_rotated_files is not None
            else (int(raw_mf) if raw_mf else _DEFAULT_SPOOL_MAX_FILES)
        )

    def _rotate_if_needed(self, spool_file: Path, incoming_len: int) -> None:
        if not spool_file.exists():
            return
        if spool_file.stat().st_size + incoming_len <= self._max_bytes:
            return
        for idx in range(self._max_files - 1, 0, -1):
            src = spool_file.with_name(f"notes.{idx}.jsonl")
            dst = spool_file.with_name(f"notes.{idx + 1}.jsonl")
            if src.exists():
                if idx + 1 > self._max_files:
                    src.unlink(missing_ok=True)
                else:
                    os.replace(src, dst)
        if self._max_files >= 1:
            os.replace(spool_file, spool_file.with_name("notes.1.jsonl"))
        else:
            spool_file.unlink(missing_ok=True)

    def deliver(self, item: OutboxClaimedItem) -> str:
        assert_internal_chatter_safe(item)
        tid = validate_tenant_slug(item.tenant_id)
        spool_dir = self._runtime_dir / ".graphlode" / "runtime" / "outbox_spool" / tid
        spool_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(spool_dir, 0o700)

        spool_file = spool_dir / "notes.jsonl"
        lock_file = spool_dir / ".notes.lock"
        receipt = f"spool://{tid}/{item.outbox_id}"
        payload = {
            "receipt": receipt,
            "dispatched_at": datetime.now(UTC).isoformat(),
            "outbox_id": str(item.outbox_id),
            "tenant_id": tid,
            "event_id": str(item.event_id),
            "agreement_id": str(item.agreement_id),
            "tx_batch_id": str(item.tx_batch_id) if item.tx_batch_id else None,
            "rule_entity_uid": str(item.rule_entity_uid) if item.rule_entity_uid else None,
            "idempotency_key": item.idempotency_key,
            "target_system": item.target_system,
            "target_model": item.target_model,
            "target_record_ref": item.target_record_ref,
            "subtype_xmlid": item.subtype_xmlid,
            "is_internal": item.is_internal,
            "recipient_partner_ids": item.recipient_partner_ids,
            "email_to": item.email_to,
            "note_body_md": item.note_body_md,
        }
        line = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
        lock_fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            os.fchmod(lock_fd, 0o600)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            self._rotate_if_needed(spool_file, len(line))
            fd = os.open(spool_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.fchmod(fd, 0o600)
                _write_all_fd(fd, line)
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)
        return receipt


def insert_outbox_note_on_cursor(
    cur: psycopg.Cursor[Any],
    *,
    tenant_id: str,
    tx_batch_id: UUID | None,
    note: OutboxNoteInput,
    default_grace_seconds: int = 60,
) -> UUID:
    """Validate and stage an OutboxNoteInput using an active transaction cursor."""
    assert_internal_chatter_safe(note, tenant_id=tenant_id, tx_batch_id=tx_batch_id)
    grace = default_grace_seconds if note.grace_seconds is None else note.grace_seconds
    cur.execute(
        """
        INSERT INTO graphlode_ops.outbox_queue (
            tenant_id, event_id, agreement_id, tx_batch_id, rule_entity_uid,
            idempotency_key, target_system, target_model, target_record_ref,
            subtype_xmlid, is_internal, recipient_partner_ids, email_to,
            note_body_md, deliver_after
        ) VALUES (
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s::bigint[], %s,
            %s, now() + make_interval(secs => %s)
        )
        ON CONFLICT (tenant_id, idempotency_key) DO NOTHING
        RETURNING outbox_id;
        """,
        (
            tenant_id,
            note.event_id,
            note.agreement_id,
            tx_batch_id,
            note.rule_entity_uid,
            note.idempotency_key,
            note.target_system,
            note.target_model,
            note.target_record_ref,
            note.subtype_xmlid,
            note.is_internal,
            note.recipient_partner_ids,
            note.email_to,
            note.note_body_md,
            grace,
        ),
    )
    row = cur.fetchone()
    if row is not None:
        val = row[0]
        return val if isinstance(val, UUID) else UUID(str(val))

    cur.execute(
        """
        SELECT outbox_id, event_id, agreement_id
          FROM graphlode_ops.outbox_queue
         WHERE tenant_id = %s
           AND idempotency_key = %s;
        """,
        (tenant_id, note.idempotency_key),
    )
    existing = cur.fetchone()
    assert existing is not None
    ex_outbox = existing[0] if isinstance(existing[0], UUID) else UUID(str(existing[0]))
    ex_event = existing[1] if isinstance(existing[1], UUID) else UUID(str(existing[1]))
    ex_agr = existing[2] if isinstance(existing[2], UUID) else UUID(str(existing[2]))
    if ex_event != note.event_id or ex_agr != note.agreement_id:
        raise EntitlementMismatchError(
            ConstraintDetail(
                code="GL005",
                error="EntitlementMismatchError",
                tenant_id=tenant_id,
                tx_batch_id=tx_batch_id,
                context={
                    "idempotency_key": note.idempotency_key,
                    "existing_event_id": str(ex_event),
                    "existing_agreement_id": str(ex_agr),
                    "requested_event_id": str(note.event_id),
                    "requested_agreement_id": str(note.agreement_id),
                    "reason": "outbox_idempotency_key_conflict",
                },
            )
        )
    return ex_outbox


class OutboxService:
    """Stages internal mail.mt_note rows into graphlode_ops.outbox_queue."""

    def __init__(
        self,
        app_dsn: str,
        *,
        default_grace_seconds: int = 60,
        pool: Any | None = None,
    ) -> None:
        self._app_dsn = app_dsn
        self._default_grace_seconds = default_grace_seconds
        self._pool = pool

    @property
    def default_grace_seconds(self) -> int:
        return self._default_grace_seconds

    def _borrow_connection(self) -> Any:
        if self._pool is not None:
            return self._pool.connection()
        return psycopg.connect(self._app_dsn, autocommit=False, connect_timeout=5)

    def enqueue_note(
        self,
        *,
        tenant_id: str,
        tx_batch_id: UUID | None,
        note: OutboxNoteInput,
        conn: psycopg.Connection[Any] | None = None,
    ) -> UUID:
        tid = validate_tenant_slug(tenant_id)
        assert_internal_chatter_safe(note, tenant_id=tid, tx_batch_id=tx_batch_id)

        if conn is not None:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                return insert_outbox_note_on_cursor(
                    cur,
                    tenant_id=tid,
                    tx_batch_id=tx_batch_id,
                    note=note,
                    default_grace_seconds=self._default_grace_seconds,
                )

        try:
            with self._borrow_connection() as owned_conn:
                with owned_conn.cursor() as cur:
                    cur.execute("SET LOCAL lock_timeout = '250ms';")
                    cur.execute("SET LOCAL statement_timeout = '2s';")
                    cur.execute(
                        "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                        (tid,),
                    )
                    outbox_id = insert_outbox_note_on_cursor(
                        cur,
                        tenant_id=tid,
                        tx_batch_id=tx_batch_id,
                        note=note,
                        default_grace_seconds=self._default_grace_seconds,
                    )
                owned_conn.commit()
                return outbox_id
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise


class OutboxWorker:
    """Three-phase lease-based outbox drain with crash-safe IN_FLIGHT/UNDO_REQUESTED & pooling."""

    def __init__(
        self,
        app_dsn: str,
        transport: OutboxTransport,
        *,
        pool: Any | None = None,
        lease_seconds: int = _DEFAULT_LEASE_SECONDS,
    ) -> None:
        self._app_dsn = app_dsn
        self._transport = transport
        self._pool = pool
        self._lease_seconds = max(45, int(lease_seconds))

    def _borrow_connection(self) -> Any:
        if self._pool is not None:
            return self._pool.connection()
        return psycopg.connect(self._app_dsn, autocommit=False, connect_timeout=5)

    def _reconcile_expired_undo_requests(self, tenant_id: str) -> int:
        """Sweep crashed UNDO_REQUESTED IN_FLIGHT rows past lease_expires_at and retract."""
        retracted = 0
        with self._borrow_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tenant_id,),
                )
                cur.execute(
                    """
                    SELECT outbox_id, event_id, agreement_id, target_system,
                           target_model, target_record_ref, external_receipt_ref
                      FROM graphlode_ops.outbox_queue
                     WHERE tenant_id = %s
                       AND status = 'UNDO_REQUESTED'
                       AND (lease_expires_at IS NULL OR lease_expires_at <= now())
                     FOR UPDATE SKIP LOCKED;
                    """,
                    (tenant_id,),
                )
                rows = cur.fetchall()
                for r in rows:
                    obx_id, ev_id, agr_id, tgt_sys, tgt_mod, tgt_ref, ext_rcpt = r
                    cur.execute(
                        """
                        UPDATE graphlode_ops.outbox_queue
                           SET status = 'CANCELLED_BY_UNDO',
                               cancelled_at = COALESCE(cancelled_at, now()),
                               lease_expires_at = NULL
                         WHERE outbox_id = %s;
                        """,
                        (obx_id,),
                    )
                    retract_body = build_undo_retraction_body(
                        original_outbox_id=obx_id
                        if isinstance(obx_id, UUID)
                        else UUID(str(obx_id)),
                        external_receipt_ref=str(ext_rcpt or "crash_reconciled"),
                    )
                    cur.execute(
                        """
                        INSERT INTO graphlode_ops.outbox_queue (
                            tenant_id, event_id, agreement_id, tx_batch_id, rule_entity_uid,
                            supersedes_outbox_id, idempotency_key, target_system, target_model,
                            target_record_ref, subtype_xmlid, is_internal,
                            recipient_partner_ids, email_to, note_body_md, deliver_after
                        ) VALUES (
                            %s, %s, %s, NULL, NULL,
                            %s, %s, %s, %s,
                            %s, 'mail.mt_note', true,
                            '{}'::bigint[], NULL, %s, now()
                        )
                        ON CONFLICT (tenant_id, idempotency_key) DO NOTHING;
                        """,
                        (
                            tenant_id,
                            ev_id,
                            agr_id,
                            obx_id,
                            f"undo:{obx_id}",
                            tgt_sys,
                            tgt_mod,
                            tgt_ref,
                            retract_body,
                        ),
                    )
                    retracted += 1
            conn.commit()
        return retracted

    def _claim_due_items(self, tenant_id: str, limit: int) -> list[OutboxClaimedItem]:
        try:
            with self._borrow_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL lock_timeout = '250ms';")
                    cur.execute("SET LOCAL statement_timeout = '2s';")
                    cur.execute(
                        "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                        (tenant_id,),
                    )
                    cur.execute(
                        """
                        WITH due AS (
                            SELECT outbox_id
                              FROM graphlode_ops.outbox_queue
                             WHERE tenant_id = %s
                               AND (
                                   (status = 'PENDING' AND deliver_after <= now())
                                   OR (
                                       status = 'IN_FLIGHT'
                                       AND lease_expires_at IS NOT NULL
                                       AND lease_expires_at <= now()
                                   )
                               )
                             ORDER BY deliver_after ASC, created_at ASC
                             LIMIT %s
                             FOR UPDATE SKIP LOCKED
                        )
                        UPDATE graphlode_ops.outbox_queue oq
                           SET status = 'IN_FLIGHT',
                               attempt_count = oq.attempt_count + 1,
                               lease_expires_at = now() + make_interval(secs => %s),
                               deliver_after = now() + make_interval(
                                   secs => greatest(
                                       %s,
                                       least(300, (5 * (2 ^ least(oq.attempt_count, 10)))::int)
                                   )
                               )
                          FROM due
                         WHERE oq.outbox_id = due.outbox_id
                        RETURNING
                            oq.outbox_id,
                            oq.tenant_id,
                            oq.event_id,
                            oq.agreement_id,
                            oq.tx_batch_id,
                            oq.rule_entity_uid,
                            oq.idempotency_key,
                            oq.target_system,
                            oq.target_model,
                            oq.target_record_ref,
                            oq.subtype_xmlid,
                            oq.is_internal,
                            oq.recipient_partner_ids,
                            oq.email_to,
                            oq.note_body_md,
                            oq.attempt_count,
                            oq.max_attempts;
                        """,
                        (tenant_id, limit, self._lease_seconds, self._lease_seconds),
                    )
                    rows = cur.fetchall()
                conn.commit()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        return [
            OutboxClaimedItem(
                outbox_id=r[0],
                tenant_id=r[1],
                event_id=r[2],
                agreement_id=r[3],
                tx_batch_id=r[4],
                rule_entity_uid=r[5],
                idempotency_key=r[6],
                target_system=r[7],
                target_model=r[8],
                target_record_ref=r[9],
                subtype_xmlid=r[10],
                is_internal=r[11],
                recipient_partner_ids=list(r[12] or []),
                email_to=r[13],
                note_body_md=r[14],
                attempt_count=r[15],
                max_attempts=r[16],
            )
            for r in rows
        ]

    def _finalize_item(
        self,
        item: OutboxClaimedItem,
        *,
        receipt: str | None,
        error_msg: str | None,
        permanent_failure: bool = False,
        conn: psycopg.Connection[Any] | None = None,
    ) -> str:
        ctx = nullcontext(conn) if conn is not None else self._borrow_connection()
        with ctx as active_conn:
            with active_conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (item.tenant_id,),
                )
                cur.execute(
                    """
                    SELECT status
                      FROM graphlode_ops.outbox_queue
                     WHERE outbox_id = %s
                     FOR UPDATE;
                    """,
                    (item.outbox_id,),
                )
                status_row = cur.fetchone()
                current_status = str(status_row[0]) if status_row else "MISSING"

                if receipt is not None:
                    if current_status in ("PENDING", "IN_FLIGHT"):
                        cur.execute(
                            """
                            UPDATE graphlode_ops.outbox_queue
                               SET status = 'DISPATCHED',
                                   external_receipt_ref = %s,
                                   dispatched_at = now(),
                                   lease_expires_at = NULL,
                                   last_error = NULL
                             WHERE outbox_id = %s;
                            """,
                            (receipt, item.outbox_id),
                        )
                        outcome = "dispatched"
                    elif current_status in ("CANCELLED_BY_UNDO", "UNDO_REQUESTED"):
                        cur.execute(
                            """
                            UPDATE graphlode_ops.outbox_queue
                               SET status = 'CANCELLED_BY_UNDO',
                                   external_receipt_ref = %s,
                                   cancelled_at = COALESCE(cancelled_at, now()),
                                   lease_expires_at = NULL
                             WHERE outbox_id = %s;
                            """,
                            (receipt, item.outbox_id),
                        )
                        retract_body = build_undo_retraction_body(
                            original_outbox_id=item.outbox_id,
                            external_receipt_ref=receipt,
                        )
                        cur.execute(
                            """
                            INSERT INTO graphlode_ops.outbox_queue (
                                tenant_id, event_id, agreement_id, tx_batch_id, rule_entity_uid,
                                supersedes_outbox_id, idempotency_key, target_system, target_model,
                                target_record_ref, subtype_xmlid, is_internal,
                                recipient_partner_ids, email_to, note_body_md, deliver_after
                            ) VALUES (
                                %s, %s, %s, NULL, NULL,
                                %s, %s, %s, %s,
                                %s, 'mail.mt_note', true,
                                '{}'::bigint[], NULL, %s, now()
                            )
                            ON CONFLICT (tenant_id, idempotency_key) DO NOTHING;
                            """,
                            (
                                item.tenant_id,
                                item.event_id,
                                item.agreement_id,
                                item.outbox_id,
                                f"undo:{item.outbox_id}",
                                item.target_system,
                                item.target_model,
                                item.target_record_ref,
                                retract_body,
                            ),
                        )
                        outcome = "retracted_race"
                    else:
                        outcome = "noop"
                else:
                    sanitized = (error_msg or "transport_delivery_error")[:500]
                    if current_status in ("PENDING", "IN_FLIGHT"):
                        next_status = (
                            "DEAD_LETTER"
                            if (permanent_failure or item.attempt_count >= item.max_attempts)
                            else "PENDING"
                        )
                        cur.execute(
                            """
                            UPDATE graphlode_ops.outbox_queue
                               SET status = %s,
                                   lease_expires_at = NULL,
                                   last_error = %s
                             WHERE outbox_id = %s;
                            """,
                            (next_status, sanitized, item.outbox_id),
                        )
                        if next_status == "DEAD_LETTER":
                            audit_log(
                                _outbox_logger,
                                "outbox.dead_lettered",
                                tenant_id=item.tenant_id,
                                outbox_id=str(item.outbox_id),
                                attempt_count=item.attempt_count,
                                error=sanitized,
                            )
                        outcome = "dead_lettered" if next_status == "DEAD_LETTER" else "retried"
                    elif current_status == "UNDO_REQUESTED":
                        cur.execute(
                            """
                            UPDATE graphlode_ops.outbox_queue
                               SET status = 'CANCELLED_BY_UNDO',
                                   cancelled_at = COALESCE(cancelled_at, now()),
                                   lease_expires_at = NULL,
                                   last_error = %s
                             WHERE outbox_id = %s;
                            """,
                            (sanitized, item.outbox_id),
                        )
                        outcome = "noop"
                    else:
                        outcome = "noop"
            if conn is None:
                active_conn.commit()
            return outcome

    def drain_tenant_batch(self, tenant_id: str, limit: int = 25) -> OutboxDrainResponse:
        """Execute Phase A (claim), Phase B (lock-free deliver), and Phase C (batched finalize)."""
        tid = validate_tenant_slug(tenant_id)
        retracted_race = self._reconcile_expired_undo_requests(tid)
        claimed = self._claim_due_items(tid, limit)
        dispatched = 0
        dead_lettered = 0

        results: list[tuple[OutboxClaimedItem, str | None, str | None, bool]] = []
        for item in claimed:
            receipt: str | None = None
            err_msg: str | None = None
            permanent = False
            try:
                receipt = self._transport.deliver(item)
            except PermanentOutboxDeliveryError as exc:
                permanent = True
                err_msg = f"{type(exc).__name__}: {exc}"
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
            results.append((item, receipt, err_msg, permanent))

        if results:
            with self._borrow_connection() as conn:
                for item, receipt, err_msg, permanent in results:
                    outcome = self._finalize_item(
                        item,
                        receipt=receipt,
                        error_msg=err_msg,
                        permanent_failure=permanent,
                        conn=conn,
                    )
                    if outcome == "dispatched":
                        dispatched += 1
                    elif outcome == "dead_lettered":
                        dead_lettered += 1
                    elif outcome == "retracted_race":
                        retracted_race += 1
                conn.commit()

        return OutboxDrainResponse(
            tenant_id=tid,
            claimed_count=len(claimed),
            dispatched_count=dispatched,
            dead_lettered_count=dead_lettered,
            retracted_race_count=retracted_race,
        )

    def list_dead_letters(self, tenant_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        """List DEAD_LETTER outbox rows for Zero-SSH operator inspection (C-B07)."""
        tid = validate_tenant_slug(tenant_id)
        with self._borrow_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    """
                    SELECT outbox_id, event_id, agreement_id, idempotency_key,
                           target_system, target_model, target_record_ref,
                           attempt_count, max_attempts, last_error, created_at
                      FROM graphlode_ops.outbox_queue
                     WHERE tenant_id = %s
                       AND status = 'DEAD_LETTER'
                     ORDER BY created_at DESC
                     LIMIT %s;
                    """,
                    (tid, max(1, min(limit, 500))),
                )
                rows = cur.fetchall()
            conn.rollback()
        return [
            {
                "outbox_id": str(r[0]),
                "event_id": str(r[1]),
                "agreement_id": str(r[2]),
                "idempotency_key": str(r[3]),
                "target_system": str(r[4]),
                "target_model": str(r[5]),
                "target_record_ref": str(r[6]),
                "attempt_count": int(r[7]),
                "max_attempts": int(r[8]),
                "last_error": str(r[9]) if r[9] is not None else None,
                "created_at": r[10].isoformat() if r[10] is not None else None,
            }
            for r in rows
        ]

    def requeue_dead_letter(self, tenant_id: str, outbox_id: UUID) -> bool:
        """Reset a DEAD_LETTER item back to PENDING with attempt_count = 0 (C-B07)."""
        tid = validate_tenant_slug(tenant_id)
        with self._borrow_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    """
                    UPDATE graphlode_ops.outbox_queue
                       SET status = 'PENDING',
                           attempt_count = 0,
                           deliver_after = now(),
                           lease_expires_at = NULL,
                           last_error = NULL
                     WHERE tenant_id = %s
                       AND outbox_id = %s
                       AND status = 'DEAD_LETTER'
                    RETURNING outbox_id;
                    """,
                    (tid, outbox_id),
                )
                updated = cur.fetchone() is not None
            conn.commit()
        if updated:
            audit_log(
                _outbox_logger,
                "outbox.dead_letter_requeued",
                tenant_id=tid,
                outbox_id=str(outbox_id),
            )
        return updated

    def dismiss_dead_letter(self, tenant_id: str, outbox_id: UUID) -> bool:
        """Dismiss a DEAD_LETTER item (`CANCELLED_BY_UNDO`) to restore healthy status (C-B07)."""
        tid = validate_tenant_slug(tenant_id)
        with self._borrow_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    """
                    UPDATE graphlode_ops.outbox_queue
                       SET status = 'CANCELLED_BY_UNDO',
                           cancelled_at = now(),
                           lease_expires_at = NULL
                     WHERE tenant_id = %s
                       AND outbox_id = %s
                       AND status = 'DEAD_LETTER'
                    RETURNING outbox_id;
                    """,
                    (tid, outbox_id),
                )
                updated = cur.fetchone() is not None
            conn.commit()
        if updated:
            audit_log(
                _outbox_logger,
                "outbox.dead_letter_dismissed",
                tenant_id=tid,
                outbox_id=str(outbox_id),
            )
        return updated
