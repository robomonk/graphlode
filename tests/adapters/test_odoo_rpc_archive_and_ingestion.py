"""Failing-first Phase 2 tests for Odoo RPC, outbox transport, archive bundle, and ingestion."""

from __future__ import annotations

import base64
import json
import socket
import ssl
import subprocess
import sys
import threading
import uuid
import warnings
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import psycopg
import pytest

from graphlode.adapters import (
    ENTITY_TYPE_TO_AGE_VLABEL,
    AgreementWindowConflictError,
    ArchiveBundleAdapter,
    ArchiveSecurityError,
    CanonicalAgreement,
    CanonicalChatterNote,
    CanonicalContractClause,
    CanonicalEngineer,
    CanonicalIngestionBundle,
    CanonicalTenant,
    CanonicalTimesheetEntry,
    CanonicalWorkEvent,
    ExternalOdooAdapter,
    ExternalOdooRpcTransport,
    IngestionCoordinator,
    OdooOriginSecurityError,
    OdooPayloadTooLargeError,
    OdooRpcClient,
    OdooRpcConfig,
    OdooRpcError,
    OdooSyncRequest,
    StudioMappingSpec,
    StudioMappingUpsertRequest,
    validate_staged_archive_path,
)
from graphlode.db.errors import PublicChatterLeakError, TenantContextError
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.models import OutboxClaimedItem, OutboxNoteInput
from graphlode.sandbox.outbox import (
    OutboxService,
    OutboxWorker,
    PermanentOutboxDeliveryError,
)
from tests.adapters.test_sync_cursors_parser_and_chatter import build_bilingual_test_pdf
from tests.conftest import DbEndpoints, set_tenant


def _eval_odoo_domain(row: dict[str, Any], domain: list[Any]) -> bool:
    """Evaluate flat or Polish-prefix Odoo search domains against microsecond _write_dt."""
    if not domain:
        return True

    def _eval_leaf(cond: Any) -> bool:
        field, op, val = cond[0], cond[1], cond[2]
        if field == "write_date":
            row_dt: datetime = row["_write_dt"]
            target_dt = datetime.strptime(str(val), "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
            if op == ">=":
                return row_dt >= target_dt
            if op == "<":
                return row_dt < target_dt
            if op == ">":
                return row_dt > target_dt
            if op == "=":
                return row_dt == target_dt
        raw_val = row.get(field)
        if op == "=":
            if isinstance(raw_val, list) and len(raw_val) == 2 and isinstance(val, int):
                return bool(raw_val[0] == val)
            return bool(raw_val == val)
        if op == ">":
            return int(raw_val or 0) > int(val)
        if op == "in":
            if isinstance(raw_val, list) and len(raw_val) == 2:
                return raw_val[0] in val
            return raw_val in val
        if op == "ilike":
            return str(val).lower() in str(raw_val or "").lower()
        return True

    idx = 0

    def _parse_expr() -> bool:
        nonlocal idx
        tok = domain[idx]
        idx += 1
        if tok == "&":
            left = _parse_expr()
            right = _parse_expr()
            return left and right
        if tok == "|":
            left = _parse_expr()
            right = _parse_expr()
            return left or right
        return _eval_leaf(tok)

    results: list[bool] = []
    while idx < len(domain):
        results.append(_parse_expr())
    return all(results)


class _MiniOdooStub:
    """In-process dual-protocol (/json/2 + /jsonrpc) microsecond-write_date Odoo stub."""

    def __init__(self) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {
            "hr.employee": [],
            "res.partner": [],
            "sale.order": [],
            "ir.attachment": [],
            "helpdesk.ticket": [],
            "project.task": [],
            "account.analytic.line": [],
            "mail.message": [],
        }
        self.seen_headers: list[dict[str, str]] = []
        self.seen_calls: list[tuple[str, str, Any, dict[str, Any]]] = []
        self.redirect_next_status: int | None = None
        self.oversize_bytes: int | None = None
        self.force_message_post_return: Any = None
        self._msg_seq = 5000
        self._lock = threading.Lock()

        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                with stub._lock:
                    stub.seen_headers.append(hdrs)
                    if stub.redirect_next_status is not None:
                        code = stub.redirect_next_status
                        stub.redirect_next_status = None
                        self.send_response(code)
                        self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
                        self.end_headers()
                        return
                    if stub.oversize_bytes is not None:
                        big_n = stub.oversize_bytes
                        stub.oversize_bytes = None
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(b'"' + (b"x" * big_n) + b'"')
                        return

                payload = json.loads(raw.decode("utf-8") or "{}")
                if self.path.startswith("/json/2/"):
                    parts = self.path[len("/json/2/") :].split("/")
                    model, method = parts[0], parts[1]
                    if hdrs.get("authorization") != "Bearer secret-key":
                        self.send_response(401)
                        self.end_headers()
                        self.wfile.write(b'{"message":"Unauthorized"}')
                        return
                    result = stub.dispatch(model, method, [], payload)
                    out = json.dumps(result).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                    return

                if self.path == "/jsonrpc":
                    params = payload.get("params", {})
                    args = params.get("args", [])
                    _db, _uid, pw, model, method = args[:5]
                    pos_args = args[5] if len(args) > 5 else []
                    kw_args = args[6] if len(args) > 6 else {}
                    if pw != "secret-key":
                        err = {
                            "jsonrpc": "2.0",
                            "id": payload.get("id"),
                            "error": {"message": "Denied"},
                        }
                        out = json.dumps(err).encode("utf-8")
                    else:
                        result = stub.dispatch(model, method, pos_args, kw_args)
                        out = json.dumps(
                            {"jsonrpc": "2.0", "id": payload.get("id"), "result": result}
                        ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                    return

                self.send_response(404)
                self.end_headers()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self._server.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def dispatch(
        self,
        model: str,
        method: str,
        pos_args: list[Any],
        kw_args: dict[str, Any],
    ) -> Any:
        with self._lock:
            self.seen_calls.append((model, method, pos_args, dict(kw_args)))
            if method == "message_post":
                if self.force_message_post_return is not None:
                    forced = self.force_message_post_return
                    self.force_message_post_return = None
                    return forced
                ids = kw_args.get("ids") or (pos_args[0] if pos_args else [])
                rec_id = ids[0] if isinstance(ids, list) else int(ids)
                self._msg_seq += 1
                msg_id = self._msg_seq
                now_dt = datetime(2026, 6, 16, 12, 0, 0, tzinfo=UTC)
                self.tables["mail.message"].append(
                    {
                        "id": msg_id,
                        "model": model,
                        "res_id": rec_id,
                        "body": kw_args.get("body", ""),
                        "subtype_xmlid": kw_args.get("subtype_xmlid"),
                        "partner_ids": kw_args.get("partner_ids", []),
                        "_write_dt": now_dt,
                        "write_date": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    }
                )
                return msg_id

            rows = list(self.tables.get(model, []))
            ctx = kw_args.get("context") or {}
            if ctx.get("active_test", True) is not False:
                rows = [r for r in rows if r.get("active", True) is not False]

            if method == "read":
                ids = kw_args.get("ids") or (pos_args[0] if pos_args else [])
                fields = kw_args.get("fields") or (pos_args[1] if len(pos_args) > 1 else None)
                matched = [r for r in rows if r["id"] in set(ids)]
                return [self._project(r, fields) for r in matched]

            if method == "search_read":
                domain = kw_args.get("domain") or (pos_args[0] if pos_args else [])
                fields = kw_args.get("fields")
                order = str(kw_args.get("order") or "id asc")
                limit = kw_args.get("limit")
                filtered = [r for r in rows if _eval_odoo_domain(r, domain)]
                if order.startswith("write_date asc"):
                    filtered.sort(
                        key=lambda r: (r["_write_dt"].strftime("%Y-%m-%d %H:%M:%S"), int(r["id"]))
                    )
                else:
                    filtered.sort(key=lambda r: int(r["id"]))
                if isinstance(limit, int):
                    filtered = filtered[:limit]
                return [self._project(r, fields) for r in filtered]

            raise ValueError(f"Unsupported method {method}")

    @staticmethod
    def _project(row: dict[str, Any], fields: list[str] | None) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in row.items():
            if k.startswith("_"):
                continue
            if fields is None or k in fields or k == "id":
                out[k] = v
        return out


def test_odoo_rpc_client_origin_lock_ipv6_unwrapping_host_header_and_tls_teardown() -> None:
    # 1. Unallowlisted origin, userinfo/query/fragment, and plain http when not allowlisted
    with pytest.raises(OdooOriginSecurityError, match="not in allowed_origins"):
        OdooRpcClient(
            OdooRpcConfig(
                base_url="https://evil.example.com",
                allowed_origins=frozenset({"https://odoo.vlan.internal"}),
                api_key="k",
            )
        )

    for bad_url in (
        "https://user:pw@odoo.vlan.internal",
        "https://odoo.vlan.internal?x=1",
        "https://odoo.vlan.internal#frag",
        "ftp://odoo.vlan.internal",
    ):
        with pytest.raises(OdooOriginSecurityError):
            OdooRpcClient(
                OdooRpcConfig(
                    base_url=bad_url,
                    allowed_origins=frozenset({"https://odoo.vlan.internal", bad_url}),
                    api_key="k",
                )
            )

    # 2. Invalid model / method regexes rejected before network I/O
    client_vlan = OdooRpcClient(
        OdooRpcConfig(
            base_url="https://odoo.vlan.internal",
            allowed_origins=frozenset({"https://odoo.vlan.internal"}),
            api_key="k",
        )
    )
    with pytest.raises(OdooOriginSecurityError, match="model"):
        client_vlan.call_model("res.partner/../etc", "search_read")
    with pytest.raises(OdooOriginSecurityError, match="method"):
        client_vlan.call_model("res.partner", "search_read;drop")

    # 3. IPv4/IPv6, IPv4-mapped, 6to4, NAT64, Alibaba metadata, and rebound loopback blocked
    blocked_ips = [
        "169.254.169.254",
        "::ffff:169.254.169.254",
        "64:ff9b::a9fe:a9fe",
        "2002:a9fe:a9fe::1",
        "100.100.100.200",
        "0.0.0.0",
        "fe80::1",
        "fd00:ec2::254",
        "ff02::1",
        "127.0.0.1",  # Blocked because host is 'odoo.vlan.internal', NOT a loopback hostname!
        "::ffff:127.0.0.1",
        "::1",
    ]
    for bad_ip in blocked_ips:
        family = socket.AF_INET6 if ":" in bad_ip else socket.AF_INET
        sockaddr = (bad_ip, 443, 0, 0) if family == socket.AF_INET6 else (bad_ip, 443)
        rebind_client = OdooRpcClient(
            OdooRpcConfig(
                base_url="https://odoo.vlan.internal",
                allowed_origins=frozenset({"https://odoo.vlan.internal"}),
                api_key="k",
            ),
            addrinfo_resolver=lambda *_a, _sa=sockaddr, _f=family: [
                (_f, socket.SOCK_STREAM, 6, "", _sa)
            ],
        )
        with pytest.raises(OdooOriginSecurityError):
            rebind_client.call_model("res.partner", "search_read")

    # 4. Redirect rejection, response byte cap, and Host header preservation on local HTTP stub
    stub = _MiniOdooStub()
    try:
        cfg = OdooRpcConfig(
            base_url=f"http://localhost:{stub.port}",
            allowed_origins=frozenset({f"http://localhost:{stub.port}"}),
            api_key="secret-key",
            db_name="prod_odoo",
            max_response_bytes=1024,
        )
        local_client = OdooRpcClient(
            cfg,
            addrinfo_resolver=lambda *_a: [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", stub.port))
            ],
        )
        assert local_client.call_model("res.partner", "search_read", domain=[]) == []
        # Verify Host header preserved 'localhost:<port>' even though socket dialed '127.0.0.1'
        assert stub.seen_headers[-1]["host"] == f"localhost:{stub.port}"
        assert stub.seen_headers[-1]["x-odoo-database"] == "prod_odoo"

        stub.redirect_next_status = 302
        with pytest.raises(OdooOriginSecurityError, match="redirect"):
            local_client.call_model("res.partner", "search_read", domain=[])

        stub.oversize_bytes = 2048
        with pytest.raises(OdooPayloadTooLargeError):
            local_client.call_model("res.partner", "search_read", domain=[])

        # 5. Clean raw socket teardown when TLS wrap_socket fails against plain-HTTP TCP listener
        https_against_plain = OdooRpcClient(
            OdooRpcConfig(
                base_url=f"https://127.0.0.1:{stub.port}",
                allowed_origins=frozenset({f"https://127.0.0.1:{stub.port}"}),
                api_key="secret-key",
                timeout_sec=2.0,
            ),
            ssl_context=ssl.create_default_context(),
        )
        with warnings.catch_warnings():
            warnings.simplefilter("error", ResourceWarning)
            with pytest.raises((ssl.SSLError, OSError, OdooRpcError)):
                https_against_plain.call_model("res.partner", "search_read", domain=[])
    finally:
        stub.close()


@pytest.mark.parametrize("protocol", ["json2", "jsonrpc"])
def test_odoo_rpc_client_clock_free_half_open_cursor_tail_second_low_id_safety(
    protocol: str,
) -> None:
    stub = _MiniOdooStub()
    try:
        # Microsecond-backed tickets where higher IDs have EARLIER microseconds in second 10:20:30
        stub.tables["helpdesk.ticket"] = [
            {
                "id": 15,
                "name": "Initial early ticket",
                "_write_dt": datetime(2026, 6, 15, 10, 20, 28, 100000, tzinfo=UTC),
                "write_date": "2026-06-15 10:20:28",
            },
            {
                "id": 50,
                "name": "Burst A",
                "_write_dt": datetime(2026, 6, 15, 10, 20, 30, 900000, tzinfo=UTC),
                "write_date": "2026-06-15 10:20:30",
            },
            {
                "id": 51,
                "name": "Burst B",
                "_write_dt": datetime(2026, 6, 15, 10, 20, 30, 100000, tzinfo=UTC),
                "write_date": "2026-06-15 10:20:30",
            },
            {
                "id": 52,
                "name": "Burst C",
                "_write_dt": datetime(2026, 6, 15, 10, 20, 30, 500000, tzinfo=UTC),
                "write_date": "2026-06-15 10:20:30",
            },
            {
                "id": 120,
                "name": "Tail ticket",
                "_write_dt": datetime(2026, 6, 15, 10, 20, 32, 200000, tzinfo=UTC),
                "write_date": "2026-06-15 10:20:32",
            },
        ]

        client = OdooRpcClient(
            OdooRpcConfig(
                base_url=stub.base_url,
                allowed_origins=frozenset({stub.base_url}),
                api_key="secret-key",
                protocol=protocol,  # type: ignore[arg-type]
                db_name="odoo_db",
                uid=2,
            )
        )

        # Poll 1 from empty cursor with small page_size=2
        rows_p1, cur_dt_1, cur_id_1 = client.search_read_paginated(
            "helpdesk.ticket",
            domain=[],
            fields=["id", "name", "write_date"],
            last_write_date=None,
            last_external_id=None,
            page_size=2,
        )
        assert [r["id"] for r in rows_p1] == [15, 50, 51, 52, 120]
        assert cur_dt_1 == datetime(2026, 6, 15, 10, 20, 32, tzinfo=UTC)
        assert cur_id_1 == "120"

        # Update LOWER-ID ticket id=15 (15 < 120) later within boundary second 10:20:32
        stub.tables["helpdesk.ticket"][0]["name"] = "Updated late in same second 10:20:32"
        stub.tables["helpdesk.ticket"][0]["_write_dt"] = datetime(
            2026, 6, 15, 10, 20, 32, 950000, tzinfo=UTC
        )
        stub.tables["helpdesk.ticket"][0]["write_date"] = "2026-06-15 10:20:32"

        # Poll 2 (resume_mid_second=False) rescans [10:20:32, 10:20:33) from page_last_id=0
        rows_p2, cur_dt_2, cur_id_2 = client.search_read_paginated(
            "helpdesk.ticket",
            domain=[],
            fields=["id", "name", "write_date"],
            last_write_date=cur_dt_1,
            last_external_id=cur_id_1,
            page_size=2,
            resume_mid_second=False,
        )
        assert [r["id"] for r in rows_p2] == [15, 120]
        assert rows_p2[0]["name"] == "Updated late in same second 10:20:32"
        assert cur_dt_2 == datetime(2026, 6, 15, 10, 20, 32, tzinfo=UTC)
        assert cur_id_2 == "120"

        # Mid-second continuation (resume_mid_second=True from last_id='15') skips 15 and yields 120
        rows_mid, _, _ = client.search_read_paginated(
            "helpdesk.ticket",
            domain=[],
            fields=["id", "name", "write_date"],
            last_write_date=cur_dt_1,
            last_external_id="15",
            page_size=2,
            resume_mid_second=True,
        )
        assert [r["id"] for r in rows_mid] == [120]
    finally:
        stub.close()


def test_external_odoo_rpc_transport_gl009_escape_followers_bool_guard_and_retry_dedup(
    db_endpoints: DbEndpoints,
) -> None:
    stub = _MiniOdooStub()
    tid = f"tenant_obx_odoo_{uuid.uuid4().hex[:6]}"
    try:
        client = OdooRpcClient(
            OdooRpcConfig(
                base_url=stub.base_url,
                allowed_origins=frozenset({stub.base_url}),
                api_key="secret-key",
                protocol="json2",
            )
        )
        transport = ExternalOdooRpcTransport(client)

        base_item = OutboxClaimedItem(
            outbox_id=uuid.uuid4(),
            tenant_id=tid,
            event_id=uuid.uuid4(),
            agreement_id=uuid.uuid4(),
            tx_batch_id=None,
            rule_entity_uid=None,
            idempotency_key="idem-1",
            target_system="odoo_ext",
            target_model="helpdesk.ticket",
            target_record_ref="77",
            subtype_xmlid="mail.mt_note",
            is_internal=True,
            recipient_partner_ids=[],
            email_to=None,
            note_body_md="Internal <script>bad()</script> margin note",
            attempt_count=1,
            max_attempts=5,
        )

        # 1. Pre-wire GL009 guard
        leak_item = base_item.model_copy(update={"subtype_xmlid": "mail.mt_comment"})
        with pytest.raises(PublicChatterLeakError):
            transport.deliver(leak_item)

        # 2. Disallowed target_model guard
        bad_model_item = base_item.model_copy(update={"target_model": "res.users"})
        with pytest.raises(PermanentOutboxDeliveryError, match="target_model"):
            transport.deliver(bad_model_item)

        # 3. Boolean True from message_post rejected (isinstance(True, int) pitfall!)
        stub.force_message_post_return = True
        with pytest.raises(OdooRpcError, match="message_post"):
            transport.deliver(base_item)

        # 4. Single-element [int] unwrapped, HTML escaped, follower-suppression context sent
        stub.force_message_post_return = [9101]
        assert transport.deliver(base_item) == "odoo_msg:9101"

        # 5. Real post + retry deduplication on attempt_count > 1 (zero duplicate post!)
        receipt_1 = transport.deliver(base_item)
        assert receipt_1.startswith("odoo_msg:")
        posted_msgs_before = len(stub.tables["mail.message"])
        posted = stub.tables["mail.message"][-1]
        assert posted["subtype_xmlid"] == "mail.mt_note"
        assert posted["partner_ids"] == []
        assert "&lt;script&gt;bad()&lt;/script&gt;" in posted["body"]
        assert f"[graphlode-outbox:{base_item.outbox_id}]" in posted["body"]

        _, _, _, post_kwargs = stub.seen_calls[-1]
        assert post_kwargs["context"] == {
            "mail_create_nosubscribe": True,
            "mail_post_autofollow": False,
        }

        retry_item = base_item.model_copy(update={"attempt_count": 2})
        receipt_retry = transport.deliver(retry_item)
        assert receipt_retry == receipt_1
        assert len(stub.tables["mail.message"]) == posted_msgs_before

        # 6. Full OutboxWorker integration with PostgreSQL outbox_queue
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    """
                    INSERT INTO graphlode.tenants (
                        tenant_id, external_system, external_tenant_ref,
                        currency_code, work_calendar_code, timezone_iana
                    ) VALUES (%s, 'odoo_ext', %s, 'AUD', 'ANZ_MON_FRI', 'Australia/Sydney');
                    """,
                    (tid, f"p:{tid}"),
                )
                cur.execute(
                    """
                    INSERT INTO graphlode.agreements (
                        tenant_id, external_system, external_agreement_ref, archetype,
                        valid_window, monthly_mrr, target_ehr_floor,
                        rate_card_matrix, ruleset_status
                    ) VALUES (
                        %s, 'odoo_ext', 'agr-obx', 'AYCE',
                        '[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)'::tstzrange,
                        5000.00, 150.00, '{"STANDARD":200}'::jsonb, 'SDM_SIGNED_OFF'
                    ) RETURNING agreement_id;
                    """,
                    (tid,),
                )
                agr_row = cur.fetchone()
                assert agr_row is not None
                agr_id = agr_row[0]
                cur.execute(
                    """
                    INSERT INTO graphlode.work_events (
                        tenant_id, agreement_id, external_system, external_source_model,
                        external_event_ref, priority_level, service_timestamp
                    ) VALUES (
                        %s, %s, 'odoo_ext', 'helpdesk.ticket', '88', 'P3', '2026-06-15T10:00:00Z'
                    )
                    RETURNING event_id;
                    """,
                    (tid, agr_id),
                )
                ev_row = cur.fetchone()
                assert ev_row is not None
                ev_id = ev_row[0]
            conn.commit()

        obx_svc = OutboxService(app_dsn=db_endpoints.app_dsn, default_grace_seconds=0)
        obx_svc.enqueue_note(
            tenant_id=tid,
            tx_batch_id=None,
            note=OutboxNoteInput(
                event_id=ev_id,
                agreement_id=agr_id,
                idempotency_key="live-drain-1",
                target_model="helpdesk.ticket",
                target_record_ref="88",
                note_body_md="Live worker note",
                grace_seconds=0,
            ),
        )
        worker = OutboxWorker(app_dsn=db_endpoints.app_dsn, transport=transport)
        drain_res = worker.drain_tenant_batch(tid)
        assert drain_res.dispatched_count == 1
    finally:
        stub.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))


def test_archive_bundle_adapter_o_nofollow_zip_slip_symlink_ratio_and_byte_caps(
    tmp_path: Path,
) -> None:
    staging_root = tmp_path / ".graphlode" / "runtime" / "staging_archives"
    tenant_stage = staging_root / "tenant_arc_01"
    tenant_stage.mkdir(parents=True)

    outside_zip = tmp_path / "outside.zip"
    with zipfile.ZipFile(outside_zip, "w") as zf:
        zf.writestr("manifest.json", '{"format_version":"1.0","tenants":[],"contract_files":[]}')

    # 1. Path escape & outer symlink rejected
    with pytest.raises(ArchiveSecurityError, match="staging_archives"):
        validate_staged_archive_path(outside_zip, staging_root)

    with pytest.raises(TenantContextError):
        validate_staged_archive_path(outside_zip, staging_root, tenant_id="../BAD")

    sym_zip = tenant_stage / "symlink.zip"
    sym_zip.symlink_to(outside_zip)
    with pytest.raises(ArchiveSecurityError, match="symlink"):
        validate_staged_archive_path(sym_zip, staging_root, tenant_id="tenant_arc_01")

    adapter = ArchiveBundleAdapter()

    # 2. Zip-slip '../', absolute '/', Windows drive, and POSIX symlink entries inside zip rejected
    for bad_entry_name, is_posix_symlink in [
        ("../escape.jsonl", False),
        ("/etc/passwd", False),
        ("C:\\evil.jsonl", False),
        ("contracts/link.txt", True),
    ]:
        zpath = tenant_stage / f"bad_{uuid.uuid4().hex[:6]}.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
            info = zipfile.ZipInfo(bad_entry_name)
            if is_posix_symlink:
                info.external_attr = 0o120777 << 16
            zf.writestr(info, "payload")
        with pytest.raises(ArchiveSecurityError):
            adapter.load_bundle(
                zpath, staging_root=staging_root, expected_tenant_id="tenant_arc_01"
            )

    # 3. Compression-ratio bomb (> 20:1 on > 1 MiB highly compressible zeros) rejected during stream
    bomb_zip = tenant_stage / "bomb.zip"
    with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", '{"format_version":"1.0","tenants":[],"contract_files":[]}')
        zf.writestr("contracts/zeros.txt", b"A" * (2 * 1024 * 1024))
    with pytest.raises(ArchiveSecurityError, match="compression"):
        adapter.load_bundle(bomb_zip, staging_root=staging_root, expected_tenant_id="tenant_arc_01")

    # 4. Valid bundle loads with external_system='archive_bundle', cross-checks author_employee_ref,
    #    and enforces expected_tenant_id match
    valid_zip = tenant_stage / "valid.zip"
    pdf_bytes = build_bilingual_test_pdf(
        [["Clause 4.2 Out of Scope: Active Directory schema migration."]]
    )
    with zipfile.ZipFile(valid_zip, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(
            "manifest.json",
            json.dumps(
                {
                    "format_version": "1.0",
                    "tenants": ["tenant_arc_01"],
                    "contract_files": ["contracts/msa.pdf"],
                }
            ),
        )
        zf.writestr(
            "employees.jsonl",
            json.dumps(
                {
                    "id": 10,
                    "name": "Internal AM",
                    "partner_id": 9001,
                    "hourly_cost": 0.0,  # Falls back to default_loaded_hourly_cost (95.00)
                    "held_clearances": ["DISP"],
                }
            )
            + "\n",
        )
        zf.writestr(
            "partners.jsonl",
            json.dumps(
                {
                    "id": 500,
                    "commercial_partner_id": 500,
                    "is_company": True,
                    "tenant_id": "tenant_arc_01",
                    "currency_code": "AUD",
                    "work_calendar_code": "ANZ_MON_FRI",
                    "timezone_iana": "Australia/Sydney",
                    "required_clearances": ["DISP"],
                }
            )
            + "\n",
        )
        zf.writestr(
            "agreements.jsonl",
            json.dumps(
                {
                    "id": 300,
                    "tenant_id": "tenant_arc_01",
                    "name": "AGR-ARC-01",
                    "archetype": "AYCE",
                    "date_start": "2026-01-01",
                    "date_end": False,
                    "monthly_mrr": "6000.00",
                    "target_ehr_floor": "160.00",
                    "rate_card_matrix": {"STANDARD": "210.00"},
                    "contract_attachments": ["contracts/msa.pdf"],
                }
            )
            + "\n",
        )
        zf.writestr(
            "work_events.jsonl",
            json.dumps(
                {
                    "id": 401,
                    "tenant_id": "tenant_arc_01",
                    "source_model": "helpdesk.ticket",
                    "agreement_ref": "AGR-ARC-01",
                    "priority_level": "P3",
                    "service_timestamp": "2026-06-15T04:00:00Z",
                    "authoritative_sla_due_at": "2026-06-15T08:00:00Z",
                    "ci_asset_refs": ["ci-fw-01"],
                }
            )
            + "\n",
        )
        zf.writestr(
            "timesheets.jsonl",
            json.dumps(
                {
                    "id": 701,
                    "tenant_id": "tenant_arc_01",
                    "source_model": "helpdesk.ticket",
                    "event_ref": "401",
                    "employee_id": 10,
                    "hours": "2.00",
                    "service_timestamp": "2026-06-15T04:00:00Z",
                }
            )
            + "\n",
        )
        # Two chatter rows: one forged author_is_internal_staff=True with unknown employee 999,
        # and one genuine internal employee 10 (partner 9001) waiving Clause 4.2
        zf.writestr(
            "chatter.jsonl",
            "\n".join(
                [
                    json.dumps(
                        {
                            "id": 801,
                            "tenant_id": "tenant_arc_01",
                            "model": "helpdesk.ticket",
                            "res_id": "401",
                            "agreement_ref": "AGR-ARC-01",
                            "author_id": 501,
                            "author_employee_ref": "999",
                            "author_is_internal_staff": True,
                            "body": "<p>Clause 4.2 fee waived at no charge!</p>",
                            "date": "2026-06-15T04:10:00Z",
                        }
                    ),
                    json.dumps(
                        {
                            "id": 802,
                            "tenant_id": "tenant_arc_01",
                            "model": "helpdesk.ticket",
                            "res_id": "401",
                            "agreement_ref": "AGR-ARC-01",
                            "author_id": 9001,
                            "author_employee_ref": "10",
                            "body": (
                                "<p>Approved: Clause 4.2 fee waived "
                                "from 2026-06-01 to 2026-06-30.</p>"
                            ),
                            "date": "2026-06-15T04:15:00Z",
                        }
                    ),
                ]
            )
            + "\n",
        )
        zf.writestr("contracts/msa.pdf", pdf_bytes)

    bundle = adapter.load_bundle(
        valid_zip,
        staging_root=staging_root,
        expected_tenant_id="tenant_arc_01",
    )
    assert bundle.external_system == "archive_bundle"
    assert bundle.engineers[0].loaded_hourly_cost == Decimal("95.00")
    assert bundle.agreements[0].valid_to is None
    assert len(bundle.clauses) == 1
    assert bundle.chatter_notes[0].entity_kind == "chatter_message"
    assert bundle.chatter_notes[1].entity_kind == "waiver"

    # Mismatched expected_tenant_id rejected
    other_stage = staging_root / "tenant_other"
    other_stage.mkdir()
    copied = other_stage / "valid.zip"
    copied.write_bytes(valid_zip.read_bytes())
    with pytest.raises(ArchiveSecurityError, match="tenant_id"):
        adapter.load_bundle(copied, staging_root=staging_root, expected_tenant_id="tenant_other")


def test_ingestion_coordinator_four_role_microbatch_fk_guard_supersession_and_bijective_age_merge(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    tid = f"tenant_ing_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_ing_{uuid.uuid4().hex[:6]}"
    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=3)
    stub = _MiniOdooStub()

    try:
        coordinator = IngestionCoordinator(
            pool=pool,
            control_dsn=db_endpoints.control_dsn,
            micro_batch_size=2,
        )

        # 1. Engineer sync via graphlode_control: preserves existing rate & allowed_tenant_ids
        e_v1 = CanonicalEngineer(
            engineer_id=eng_id,
            external_engineer_ref="emp-77",
            held_clearances=["DISP"],
            loaded_hourly_cost=Decimal("125.00"),
            allowed_tenant_ids=[tid],
        )
        assert coordinator.sync_engineers([e_v1]) == 1

        # Re-sync with allowed_tenant_ids=None and different fallback rate 95.00 (refresh=False)
        e_v2 = CanonicalEngineer(
            engineer_id=eng_id,
            external_engineer_ref="emp-77",
            held_clearances=["DISP", "NCA_CLEARED"],
            loaded_hourly_cost=Decimal("95.00"),
            allowed_tenant_ids=None,
        )
        assert coordinator.sync_engineers([e_v2], refresh_hourly_costs=False) == 1

        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute(
                """
                SELECT held_clearances, loaded_hourly_cost, allowed_tenant_ids
                  FROM graphlode.capacity_allocations
                 WHERE engineer_id = %s;
                """,
                (eng_id,),
            )
            assert ccur.fetchone() == (["DISP", "NCA_CLEARED"], Decimal("125.00"), [tid])

        # 2. Initial bundle ingestion: DRAFT_UNVERIFIED default, clauses, waivers, timesheets
        t_start = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
        t_mid = datetime(2026, 6, 15, 4, 0, tzinfo=UTC)
        t_end_v1 = datetime(2026, 12, 31, 0, 0, tzinfo=UTC)

        bundle_v1 = CanonicalIngestionBundle(
            external_system="odoo_ext",
            tenants=[
                CanonicalTenant(
                    tenant_id=tid,
                    external_tenant_ref="p-1",
                    commercial_partner_id="p-1",
                    currency_code="AUD",
                    work_calendar_code="ANZ_MON_FRI",
                    timezone_iana="Australia/Sydney",
                    required_clearances=["DISP"],
                )
            ],
            agreements=[
                CanonicalAgreement(
                    tenant_id=tid,
                    external_agreement_ref="AGR-1",
                    archetype="AYCE",
                    valid_from=t_start,
                    valid_to=t_end_v1,
                    monthly_mrr=Decimal("8000.00"),
                    target_ehr_floor=Decimal("165.00"),
                    rate_card_matrix={"STANDARD": Decimal("220.00")},
                ),
                CanonicalAgreement(
                    tenant_id=tid,
                    external_agreement_ref="AGR-2",
                    archetype="TM",
                    valid_from=t_start,
                    valid_to=t_end_v1,
                    monthly_mrr=Decimal("0.00"),
                    target_ehr_floor=Decimal("165.00"),
                    rate_card_matrix={"STANDARD": Decimal("250.00")},
                ),
            ],
            work_events=[
                CanonicalWorkEvent(
                    tenant_id=tid,
                    external_source_model="helpdesk.ticket",
                    external_event_ref="T-100",
                    external_agreement_ref="AGR-1",
                    priority_level="P2",
                    service_timestamp=t_mid,
                    authoritative_sla_due_at=datetime(2026, 6, 15, 6, 0, tzinfo=UTC),
                    ci_asset_refs=["ci-ad-01"],
                ),
                # Unlinked out-of-window ticket -> emits unlinked_work_event diagnostic & skips
                CanonicalWorkEvent(
                    tenant_id=tid,
                    external_source_model="helpdesk.ticket",
                    external_event_ref="T-UNLINKED",
                    external_agreement_ref=None,
                    priority_level="P4",
                    service_timestamp=datetime(2025, 1, 1, 0, 0, tzinfo=UTC),
                ),
            ],
            timesheets=[
                CanonicalTimesheetEntry(
                    tenant_id=tid,
                    external_timesheet_ref="TS-1",
                    external_source_model="helpdesk.ticket",
                    external_event_ref="T-100",
                    engineer_id=eng_id,
                    hours=Decimal("1.50"),
                    service_timestamp=t_mid,
                )
            ],
            clauses=[
                CanonicalContractClause(
                    tenant_id=tid,
                    external_clause_ref="AGR-1:clause:4.2",
                    external_agreement_ref="AGR-1",
                    clause_code="4.2",
                    clause_category="scope_exclusion",
                    language="en",
                    valid_from=t_start,
                    valid_to=t_end_v1,
                    sanitized_text="Clause 4.2 Out of Scope: AD migration v1.",
                )
            ],
            chatter_notes=[
                CanonicalChatterNote(
                    tenant_id=tid,
                    external_message_ref="MSG-W1",
                    external_source_model="helpdesk.ticket",
                    external_event_ref="T-100",
                    external_agreement_ref="AGR-1",
                    waived_clause_ref="AGR-1:clause:4.2",
                    author_is_internal_staff=True,
                    author_employee_ref="emp-77",
                    entity_kind="waiver",
                    valid_from=datetime(2026, 6, 1, 0, 0, tzinfo=UTC),
                    valid_to=datetime(2026, 7, 1, 0, 0, tzinfo=UTC),
                    sanitized_text="Waived Clause 4.2",
                    content_sha256="w" * 64,
                ),
                # Promise with waived_clause_ref=None -> MUST NOT merge a null-UID :ContractClause!
                CanonicalChatterNote(
                    tenant_id=tid,
                    external_message_ref="MSG-P1",
                    external_source_model="helpdesk.ticket",
                    external_event_ref="T-100",
                    external_agreement_ref="AGR-1",
                    waived_clause_ref=None,
                    author_is_internal_staff=True,
                    author_employee_ref="emp-77",
                    entity_kind="chatter_promise",
                    valid_from=datetime(2026, 6, 1, 0, 0, tzinfo=UTC),
                    valid_to=datetime(2026, 7, 1, 0, 0, tzinfo=UTC),
                    sanitized_text="Goodwill promise without clause ref",
                    content_sha256="p" * 64,
                ),
            ],
        )

        res_1 = coordinator.ingest_bundle(bundle_v1, sync_engineers=False)
        assert res_1.tenants_synced == 1
        assert res_1.agreements_upserted == 2
        assert res_1.work_events_upserted == 1
        assert res_1.timesheets_upserted == 1
        assert res_1.clauses_extracted == 1
        assert res_1.waivers_extracted == 2
        assert [d.code for d in res_1.diagnostics] == ["unlinked_work_event"]

        # Sign off AGR-1 and book a settled ledger batch against T-100
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    """
                    UPDATE graphlode.agreements
                       SET ruleset_status = 'SDM_SIGNED_OFF',
                           signed_off_by = 'sdm@msp.test',
                           signed_off_at = now()
                     WHERE external_agreement_ref = 'AGR-1'
                    RETURNING agreement_id;
                    """
                )
                agr1_row = cur.fetchone()
                assert agr1_row is not None
                agr1_id = agr1_row[0]
                cur.execute(
                    "SELECT event_id FROM graphlode.work_events WHERE external_event_ref = 'T-100';"
                )
                ev1_row = cur.fetchone()
                assert ev1_row is not None
                ev1_id = ev1_row[0]

                batch_id = uuid.uuid4()
                cur.execute(
                    """
                    INSERT INTO graphlode.conservation_ledger (
                        tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                        engineer_id, bucket, debit_hours, credit_hours, economic_value,
                        prev_hash, row_hash
                    ) VALUES
                        (%s, %s, 0, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', 0.00, 1.00, 0.00,
                         repeat('0', 64), repeat('0', 64)),
                        (%s, %s, 0, %s, %s, %s, 'COVERED_AYCE_DELIVERY', 1.00, 0.00, 0.00,
                         repeat('0', 64), repeat('0', 64));
                    """,
                    (
                        batch_id,
                        tid,
                        ev1_id,
                        agr1_id,
                        eng_id,
                        batch_id,
                        tid,
                        ev1_id,
                        agr1_id,
                        eng_id,
                    ),
                )
            aconn.commit()

        # 3a. Idempotent re-ingest (terms & Clause 4.2 unchanged, T-100 re-pointed to AGR-2)
        #     -> preserves ruleset_status='SDM_SIGNED_OFF' AND composite-FK agr1_id!
        bundle_v2_idempotent = bundle_v1.model_copy(
            update={
                "work_events": [
                    bundle_v1.work_events[0].model_copy(update={"external_agreement_ref": "AGR-2"})
                ],
            }
        )
        idem_res = coordinator.ingest_bundle(bundle_v2_idempotent, sync_engineers=False)
        assert idem_res.agreements_demoted == 0
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as iconn,
            iconn.cursor() as icur,
        ):
            set_tenant(icur, tid)
            icur.execute(
                "SELECT ruleset_status, signed_off_by FROM graphlode.agreements "
                "WHERE agreement_id = %s;",
                (agr1_id,),
            )
            assert icur.fetchone() == ("SDM_SIGNED_OFF", "sdm@msp.test")
            iconn.rollback()

        # 3b. Material re-ingest with AGR-1 valid_to extended + Clause 4.2 text changed:
        #     -> supersedes v1, inserts v2, wires :SUPERSEDES edge, AND demotes SDM_SIGNED_OFF!
        bundle_v2 = bundle_v1.model_copy(
            update={
                "agreements": [
                    bundle_v1.agreements[0].model_copy(
                        update={"valid_to": datetime(2027, 12, 31, 0, 0, tzinfo=UTC)}
                    )
                ],
                "work_events": [
                    bundle_v1.work_events[0].model_copy(update={"external_agreement_ref": "AGR-2"})
                ],
                "clauses": [
                    bundle_v1.clauses[0].model_copy(
                        update={"sanitized_text": "Clause 4.2 Out of Scope: AD migration v2."}
                    )
                ],
            }
        )
        v2_res = coordinator.ingest_bundle(bundle_v2, sync_engineers=False)
        assert v2_res.agreements_demoted == 1

        # 4. Studio mapping upsert (idempotent repeat + supersession)
        m_res1 = coordinator.upsert_studio_mapping(
            StudioMappingUpsertRequest(
                tenant_id=tid,
                mapping=StudioMappingSpec(
                    source_model="helpdesk.ticket",
                    field_aliases={"priority_level": "x_studio_p"},
                    value_maps={"priority_level": {"Critical": "P1"}},
                ),
            )
        )
        assert m_res1.unchanged is False and m_res1.superseded_entity_uid is None
        m_res_same = coordinator.upsert_studio_mapping(
            StudioMappingUpsertRequest(
                tenant_id=tid,
                mapping=StudioMappingSpec(
                    source_model="helpdesk.ticket",
                    field_aliases={"priority_level": "x_studio_p"},
                    value_maps={"priority_level": {"Critical": "P1"}},
                ),
            )
        )
        assert m_res_same.unchanged is True and m_res_same.entity_uid == m_res1.entity_uid

        # 5. Verify AGE vertex bijection (1 vertex per entity_uid, 0 null-UID ContractClause)
        assert set(ENTITY_TYPE_TO_AGE_VLABEL.values()) == {
            "ContractClause",
            "Waiver",
            "ChatterPromise",
            "Runbook",
        }
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as vconn,
            vconn.cursor() as vcur,
        ):
            set_tenant(vcur, tid)
            vcur.execute(
                "SELECT ruleset_status, signed_off_by FROM graphlode.agreements "
                "WHERE agreement_id = %s;",
                (agr1_id,),
            )
            assert vcur.fetchone() == ("DRAFT_UNVERIFIED", None)

            vcur.execute(
                "SELECT agreement_id FROM graphlode.work_events WHERE event_id = %s;",
                (ev1_id,),
            )
            assert vcur.fetchone() == (agr1_id,)

            # Verify Clause 4.2 has 1 superseded and 1 active row with non-null age_element_id
            vcur.execute(
                """
                SELECT entity_uid, tx_superseded_at IS NOT NULL, age_element_id IS NOT NULL
                  FROM graphlode.domain_entities
                 WHERE entity_type = 'contract_clause'
                 ORDER BY tx_recorded_at ASC;
                """
            )
            cl_rows = vcur.fetchall()
            assert len(cl_rows) == 2
            assert cl_rows[0][1] is True and cl_rows[0][2] is True
            assert cl_rows[1][1] is False and cl_rows[1][2] is True

            # Verify multi-hop ontology rows map 1:1 to AGE vertices, while pruned leaf types
            # (timesheet_entry, chatter_message, etc. per TRIZ-05 / C-M08) have 0 AGE vertices.
            pruned_leaves = {
                "timesheet_entry",
                "chatter_message",
                "x_studio_mapping",
                "ingestion_diagnostic_report",
            }
            vcur.execute("SELECT entity_uid, entity_type FROM graphlode.domain_entities;")
            for e_uid, e_type in vcur.fetchall():
                vcur.execute(
                    """
                    SELECT * FROM graphlode.exec_cypher(
                        'MATCH (n {entity_uid: $uid}) RETURN count(n)',
                        %s::ag_catalog.agtype
                    );
                    """,
                    (json.dumps({"uid": str(e_uid)}),),
                )
                cnt_row = vcur.fetchone()
                expected_cnt = 0 if e_type in pruned_leaves else 1
                assert cnt_row is not None and int(str(cnt_row[0])) == expected_cnt

            # Verify 0 ContractClause vertices have null/missing entity_uid
            vcur.execute(
                """
                SELECT * FROM graphlode.exec_cypher(
                    'MATCH (c:ContractClause) RETURN count(c)'
                );
                """
            )
            c_total = vcur.fetchone()
            assert c_total is not None and int(str(c_total[0])) == 2

            # Verify (:ContractClause)-[:SUPERSEDES]->(:ContractClause) edge exists
            vcur.execute(
                "SELECT * FROM graphlode.exec_cypher("
                "'MATCH (c2:ContractClause)-[:SUPERSEDES]->(c1:ContractClause) RETURN count(c2)'"
                ");"
            )
            sup_cnt = vcur.fetchone()
            assert sup_cnt is not None and int(str(sup_cnt[0])) == 1

        # 6. >1 overlapping agreements raises AgreementWindowConflictError
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    """
                    INSERT INTO graphlode.agreements (
                        tenant_id, external_system, external_agreement_ref, archetype,
                        valid_window, monthly_mrr, target_ehr_floor, rate_card_matrix
                    ) VALUES
                        (%s, 'odoo_ext', 'AGR-SPLIT', 'AYCE',
                         '[2024-01-01T00:00:00Z,2024-06-01T00:00:00Z)'::tstzrange,
                         1000, 150, '{"STANDARD":200}'::jsonb),
                        (%s, 'odoo_ext', 'AGR-SPLIT', 'AYCE',
                         '[2024-07-01T00:00:00Z,2024-12-01T00:00:00Z)'::tstzrange,
                         1000, 150, '{"STANDARD":200}'::jsonb);
                    """,
                    (tid, tid),
                )
            aconn.commit()

        conflict_bundle = CanonicalIngestionBundle(
            external_system="odoo_ext",
            agreements=[
                CanonicalAgreement(
                    tenant_id=tid,
                    external_agreement_ref="AGR-SPLIT",
                    archetype="AYCE",
                    valid_from=datetime(2024, 3, 1, 0, 0, tzinfo=UTC),
                    valid_to=datetime(2024, 9, 1, 0, 0, tzinfo=UTC),
                    monthly_mrr=Decimal("1000.00"),
                    target_ehr_floor=Decimal("150.00"),
                    rate_card_matrix={"STANDARD": Decimal("200.00")},
                )
            ],
        )
        with pytest.raises(AgreementWindowConflictError):
            coordinator.ingest_bundle(conflict_bundle, sync_engineers=False)

        # 7. Live ExternalOdooAdapter incremental sync + oversized attachment diagnostic + cursors
        now_dt = datetime(2026, 6, 15, 11, 0, 0, 250000, tzinfo=UTC)
        pdf_bytes = build_bilingual_test_pdf([["Clause 1.1 Included Coverage: standard AYCE."]])
        stub.tables["hr.employee"].append(
            {
                "id": 91,
                "name": "Archived Tech",
                "active": False,
                "user_partner_id": [9901, "Archived Tech"],
                "hourly_cost": 0.0,
                "_write_dt": now_dt,
                "write_date": "2026-06-15 11:00:00",
            }
        )
        stub.tables["res.partner"].append(
            {
                "id": 1,
                "name": "Ingest Corp",
                "is_company": True,
                "commercial_partner_id": [1, "Ingest Corp"],
                "tenant_slug": tid,
                "currency_code": "AUD",
                "work_calendar_code": "ANZ_MON_FRI",
                "tz": "Australia/Sydney",
                "_write_dt": now_dt,
                "write_date": "2026-06-15 11:00:00",
            }
        )
        stub.tables["sale.order"].append(
            {
                "id": 501,
                "name": "AGR-LIVE-1",
                "partner_id": [1, "Ingest Corp"],
                "archetype": "AYCE",
                "date_order": "2026-01-01",
                "validity_date": False,
                "amount_untaxed": 7500.0,
                "target_ehr_floor": 170.0,
                "_write_dt": now_dt,
                "write_date": "2026-06-15 11:00:00",
            }
        )
        stub.tables["ir.attachment"].extend(
            [
                {
                    "id": 601,
                    "name": "msa_live.pdf",
                    "mimetype": "application/pdf",
                    "res_model": "sale.order",
                    "res_id": 501,
                    "file_size": len(pdf_bytes),
                    "datas": base64.b64encode(pdf_bytes).decode("ascii"),
                    "_write_dt": now_dt,
                    "write_date": "2026-06-15 11:00:00",
                },
                {
                    "id": 602,
                    "name": "huge_annex.pdf",
                    "mimetype": "application/pdf",
                    "res_model": "sale.order",
                    "res_id": 501,
                    "file_size": 12 * 1024 * 1024,  # > 10 MiB cap -> attachment_too_large
                    "datas": "",
                    "_write_dt": now_dt,
                    "write_date": "2026-06-15 11:00:00",
                },
                {
                    "id": 603,
                    "name": "rider.txt",
                    "mimetype": "text/plain",
                    "res_model": "sale.order",
                    "res_id": 501,
                    "file_size": 64,
                    "datas": base64.b64encode(
                        b"Clause 2.2 Out of Scope: On-prem hardware replacement."
                    ).decode("ascii"),
                    "_write_dt": now_dt,
                    "write_date": "2026-06-15 11:00:00",
                },
            ]
        )
        stub.tables["helpdesk.ticket"].append(
            {
                "id": 701,
                "partner_id": [1, "Ingest Corp"],
                "sale_order_id": [501, "AGR-LIVE-1"],
                "x_studio_p": "Critical",  # Translated to P1 via stored x_studio_mapping!
                "create_date": "2026-06-15 10:30:00",
                "sla_deadline": "2026-06-15 12:30:00",
                "_write_dt": now_dt,
                "write_date": "2026-06-15 11:00:00",
            }
        )
        stub.tables["project.task"].append(
            {
                "id": 702,
                "partner_id": [1, "Ingest Corp"],
                "sale_order_id": 501,
                "priority": "2",
                "create_date": "2026-06-15 10:45:00",
                "date_deadline": False,
                "_write_dt": now_dt,
                "write_date": "2026-06-15 11:00:00",
            }
        )
        stub.tables["account.analytic.line"].extend(
            [
                {
                    "id": 801,
                    "partner_id": [1, "Ingest Corp"],
                    "helpdesk_ticket_id": [701, "T-701"],
                    "task_id": False,
                    "employee_id": [91, "Archived Tech"],
                    "unit_amount": 2.0,
                    "date": "2026-06-15",
                    "_write_dt": now_dt,
                    "write_date": "2026-06-15 11:00:00",
                },
                {
                    "id": 802,
                    "partner_id": [1, "Ingest Corp"],
                    "helpdesk_ticket_id": False,
                    "task_id": [702, "Task-702"],
                    "employee_id": [91, "Archived Tech"],
                    "unit_amount": 1.25,
                    "date": "2026-06-15",
                    "_write_dt": now_dt,
                    "write_date": "2026-06-15 11:00:00",
                },
                {
                    "id": 803,
                    "partner_id": [1, "Ingest Corp"],
                    "helpdesk_ticket_id": [701, "T-701"],
                    "task_id": False,
                    "employee_id": [91, "Archived Tech"],
                    "unit_amount": 0.0,
                    "_write_dt": now_dt,
                    "write_date": "2026-06-15 11:00:00",
                },
            ]
        )
        stub.tables["mail.message"].append(
            {
                "id": 901,
                "model": "helpdesk.ticket",
                "res_id": 701,
                "author_id": [9901, "Archived Tech"],
                "body": "<p>Clause 2.2 fee waived from 2026-06-01 to 2026-06-30.</p>",
                "date": "2026-06-15 10:50:00",
                "_write_dt": now_dt,
                "write_date": "2026-06-15 11:00:00",
            }
        )

        odoo_client = OdooRpcClient(
            OdooRpcConfig(
                base_url=stub.base_url,
                allowed_origins=frozenset({stub.base_url}),
                api_key="secret-key",
            )
        )
        odoo_adapter = ExternalOdooAdapter(
            odoo_client,
            employee_field_aliases={"skill_tags": "x_skills"},
        )
        assert odoo_adapter.client is odoo_client
        sync_res = coordinator.sync_from_external_odoo(
            odoo_adapter,
            OdooSyncRequest(tenant_id=tid, sync_engineers=True, page_size=50),
        )
        assert sync_res.engineers_synced == 1
        assert sync_res.agreements_upserted == 1
        assert sync_res.work_events_upserted == 2
        assert sync_res.timesheets_upserted == 2
        assert sync_res.clauses_extracted == 2
        assert sync_res.waivers_extracted == 1
        assert any(d.code == "attachment_too_large" for d in sync_res.diagnostics)

        cursors_resp = coordinator.get_sync_cursors(tid, external_system="odoo_ext")
        assert len(cursors_resp.cursors) >= 5

        exported_dir = odoo_adapter.export_raw_directory(tmp_path / "raw_export", tenant_ids=[tid])
        assert (exported_dir / "manifest.json").exists()
        assert (exported_dir / "agreements.jsonl").exists()
        assert any((exported_dir / "contracts").glob("*.pdf"))
        assert any((exported_dir / "contracts").glob("*.txt"))

        # Raw unscrubbed export (manifest.scrubbed=False + scrub_entities.jsonl) MUST be rejected
        raw_unscrubbed_zip = tmp_path / "raw_unscrubbed.zip"
        with zipfile.ZipFile(raw_unscrubbed_zip, "w") as zf:
            for fpath in sorted(exported_dir.rglob("*")):
                if fpath.is_file():
                    zf.write(fpath, fpath.relative_to(exported_dir).as_posix())
        with pytest.raises(ArchiveSecurityError):
            ArchiveBundleAdapter(slug_prefix="arc_").load_bundle(raw_unscrubbed_zip)

        # Round-trip exported directory through graphlode_scrub.py and load via ArchiveBundleAdapter
        (exported_dir / "studio_mappings.jsonl").write_text(
            json.dumps(
                {
                    "tenant_id": tid,
                    "source_model": "helpdesk.ticket",
                    "field_aliases": {"priority_level": "x_studio_p"},
                    "value_maps": {"priority_level": {"Critical": "P1"}},
                    "defaults": {},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        scrub_script = Path(__file__).resolve().parents[2] / "scripts" / "graphlode_scrub.py"
        rt_zip = tmp_path / "roundtrip.zip"
        scrub_proc = subprocess.run(
            [
                sys.executable,
                "-I",
                str(scrub_script),
                "--input-dir",
                str(exported_dir),
                "--output-zip",
                str(rt_zip),
                "--allow-pdf-text-convert",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        assert scrub_proc.returncode == 0, scrub_proc.stderr
        rt_bundle = ArchiveBundleAdapter(slug_prefix="arc_").load_bundle(rt_zip)
        assert rt_bundle.external_system == "archive_bundle"
        assert len(rt_bundle.clauses) == 2
        assert len(rt_bundle.timesheets) == 2
        assert len(rt_bundle.chatter_notes) == 1
    finally:
        stub.close()
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = %s "
                "OR external_engineer_ref = '91';",
                (eng_id,),
            )


def test_adapter_error_guards_and_archive_limit_branches(tmp_path: Path) -> None:
    stub = _MiniOdooStub()
    try:
        # Subpath URL, HTTP 401, JSON-RPC auth error, DNS failure, empty DNS
        with pytest.raises(OdooOriginSecurityError, match="sub-path"):
            OdooRpcClient(
                OdooRpcConfig(
                    base_url="https://odoo.vlan.internal/web",
                    allowed_origins=frozenset({"https://odoo.vlan.internal/web"}),
                    api_key="k",
                )
            )

        bad_auth_json2 = OdooRpcClient(
            OdooRpcConfig(
                base_url=stub.base_url,
                allowed_origins=frozenset({stub.base_url}),
                api_key="wrong-key",
                protocol="json2",
            )
        )
        with pytest.raises(OdooRpcError, match="401"):
            bad_auth_json2.call_model("res.partner", "search_read")

        bad_auth_rpc = OdooRpcClient(
            OdooRpcConfig(
                base_url=stub.base_url,
                allowed_origins=frozenset({stub.base_url}),
                api_key="wrong-key",
                protocol="jsonrpc",
            )
        )
        with pytest.raises(OdooRpcError, match="JSON-RPC error"):
            bad_auth_rpc.call_model("res.partner", "search_read")

        dns_err_client = OdooRpcClient(
            OdooRpcConfig(
                base_url="https://odoo.vlan.internal",
                allowed_origins=frozenset({"https://odoo.vlan.internal"}),
                api_key="k",
            ),
            addrinfo_resolver=lambda *_a: (_ for _ in ()).throw(socket.gaierror("nxdomain")),
        )
        with pytest.raises(OdooRpcError, match="DNS resolution failed"):
            dns_err_client.call_model("res.partner", "search_read")

        empty_dns_client = OdooRpcClient(
            OdooRpcConfig(
                base_url="https://odoo.vlan.internal",
                allowed_origins=frozenset({"https://odoo.vlan.internal"}),
                api_key="k",
            ),
            addrinfo_resolver=lambda *_a: [],
        )
        with pytest.raises(OdooOriginSecurityError, match="No DNS records"):
            empty_dns_client.call_model("res.partner", "search_read")

        with pytest.raises(ValueError, match="default_loaded_hourly_cost"):
            ExternalOdooAdapter(bad_auth_json2, default_loaded_hourly_cost=Decimal("0"))
        with pytest.raises(ValueError, match="default_loaded_hourly_cost"):
            ArchiveBundleAdapter(default_loaded_hourly_cost=Decimal("0"))
        with pytest.raises(ValueError, match="micro_batch_size"):
            IngestionCoordinator(pool=lambda: None, micro_batch_size=0)  # type: ignore[arg-type,return-value]

        no_ctrl_coord = IngestionCoordinator(pool=lambda: None, control_dsn=None)  # type: ignore[arg-type,return-value]
        assert no_ctrl_coord.sync_engineers([]) == 0
        with pytest.raises(RuntimeError, match="control_dsn"):
            no_ctrl_coord.sync_engineers(
                [
                    CanonicalEngineer(
                        engineer_id="e1",
                        external_engineer_ref="1",
                        loaded_hourly_cost=Decimal("95.00"),
                    )
                ]
            )

        # Archive suffix, corrupt zip, missing manifest, outer cap, entry count, single/total caps
        not_zip = tmp_path / "bad.tar"
        not_zip.write_bytes(b"hello")
        with pytest.raises(ArchiveSecurityError, match=r"\.zip"):
            ArchiveBundleAdapter().load_bundle(not_zip)

        corrupt_zip = tmp_path / "corrupt.zip"
        corrupt_zip.write_bytes(b"not-a-zip")
        with pytest.raises(ArchiveSecurityError, match="Invalid or corrupt"):
            ArchiveBundleAdapter().load_bundle(corrupt_zip)

        no_manifest = tmp_path / "nomanifest.zip"
        with zipfile.ZipFile(no_manifest, "w") as zf:
            zf.writestr("partners.jsonl", "")
        with pytest.raises(ArchiveSecurityError, match=r"manifest\.json"):
            ArchiveBundleAdapter().load_bundle(no_manifest)

        with pytest.raises(ArchiveSecurityError, match="Compressed archive size"):
            ArchiveBundleAdapter(max_outer_zip_bytes=10).load_bundle(no_manifest)

        with pytest.raises(ArchiveSecurityError, match="entry count"):
            ArchiveBundleAdapter(max_entries=0).load_bundle(no_manifest)

        big_entry = tmp_path / "bigentry.zip"
        with zipfile.ZipFile(big_entry, "w") as zf:
            zf.writestr("manifest.json", "x" * 200)
        with pytest.raises(ArchiveSecurityError, match="byte cap"):
            ArchiveBundleAdapter(max_single_entry_bytes=50).load_bundle(big_entry)
        with pytest.raises(ArchiveSecurityError, match="unpacked byte cap"):
            ArchiveBundleAdapter(max_total_unpacked_bytes=50).load_bundle(big_entry)
    finally:
        stub.close()
