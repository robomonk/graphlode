"""DNS-pinned stdlib http.client dual-protocol Odoo client, adapter, and mail.mt_note transport."""

from __future__ import annotations

import base64
import contextlib
import html
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import threading
import time
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from graphlode.adapters.chatter import ChatterSanitizer
from graphlode.adapters.models import (
    AgreementArchetype,
    CanonicalAgreement,
    CanonicalChatterNote,
    CanonicalContractClause,
    CanonicalEngineer,
    CanonicalIngestionBundle,
    CanonicalTenant,
    CanonicalTimesheetEntry,
    CanonicalWorkEvent,
    ControlEmployeeMappingSpec,
    ControlStaffRosterItem,
    EscalationTier,
    IngestionDiagnostic,
    PrepaidResetCadence,
    PriorityLevel,
    StudioMappingSpec,
    SyncCursorRecord,
    WorkCalendarCode,
    WorkEventSourceModel,
    extract_work_event_custom_fields,
    normalize_partner_ref,
    resolve_positive_hourly_cost,
)
from graphlode.adapters.msa_parser import BilingualMsaParser, anchor_local_date_window
from graphlode.adapters.studio_mapper import StudioFieldMapper
from graphlode.sandbox.models import OutboxClaimedItem
from graphlode.sandbox.outbox import (
    PermanentOutboxDeliveryError,
    assert_internal_chatter_safe,
)

_MODEL_RE = re.compile(r"^[a-z][a-z0-9_.]*$")
_METHOD_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_ALLOWED_OUTBOX_MODELS = frozenset({"helpdesk.ticket", "project.task", "sale.order"})

_BLOCKED_IPV4_NETS = (
    ipaddress.IPv4Network("0.0.0.0/8"),
    ipaddress.IPv4Network("169.254.0.0/16"),
    ipaddress.IPv4Network("100.100.100.200/32"),
    ipaddress.IPv4Network("224.0.0.0/4"),
)
_BLOCKED_IPV6_NETS = (
    ipaddress.IPv6Network("::/96"),
    ipaddress.IPv6Network("64:ff9b:1::/48"),
    ipaddress.IPv6Network("fe80::/10"),
    ipaddress.IPv6Network("fd00:ec2::254/128"),
    ipaddress.IPv6Network("ff00::/8"),
)
_NAT64_NET = ipaddress.IPv6Network("64:ff9b::/96")
_MAX_CONTRACT_ATTACHMENT_BYTES = 10 * 1024 * 1024
_DEFAULT_STAFF_CACHE_TTL_SEC = 300.0
_MAIL_MESSAGE_RES_ID_CHUNK_SIZE = 200


class OdooOriginSecurityError(Exception):
    """Raised when an Odoo URL, DNS resolution, redirect, or model violates SSRF rules."""


class OdooPayloadTooLargeError(Exception):
    """Raised when an External-Odoo HTTP response exceeds max_response_bytes."""


class OdooRpcError(Exception):
    """Raised when External Odoo returns an HTTP 4xx/5xx or JSON-RPC fault."""


@dataclass(frozen=True)
class OdooRpcConfig:
    """Immutable connection and SSRF-allowlist configuration for OdooRpcClient."""

    base_url: str
    allowed_origins: frozenset[str]
    api_key: str
    protocol: Literal["json2", "jsonrpc"] = "json2"
    db_name: str | None = None
    uid: int | None = None
    ca_bundle_path: Path | None = None
    timeout_sec: float = 15.0
    max_response_bytes: int = 16 * 1024 * 1024
    allow_insecure_http: bool = False


def _normalize_origin_string(url: str) -> tuple[str, str, int, str]:
    parsed = urllib.parse.urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise OdooOriginSecurityError(f"Unsupported URL scheme {scheme!r}")
    if parsed.username is not None or parsed.password is not None:
        raise OdooOriginSecurityError("Embedded URL userinfo is prohibited")
    if parsed.query or parsed.fragment:
        raise OdooOriginSecurityError("Query strings and fragments are prohibited in base_url")
    if parsed.path not in {"", "/"}:
        raise OdooOriginSecurityError("base_url must be a bare origin without a sub-path")
    host = parsed.hostname
    if not host:
        raise OdooOriginSecurityError("Missing hostname in Odoo origin")
    try:
        explicit_port = parsed.port
    except ValueError as exc:
        raise OdooOriginSecurityError("Invalid port in Odoo origin") from exc
    default_port = 443 if scheme == "https" else 80
    port = explicit_port if explicit_port is not None else default_port
    host_fmt = f"[{host}]" if ":" in host else host
    canonical = (
        f"{scheme}://{host_fmt}"
        if port == default_port and explicit_port is None
        else f"{scheme}://{host_fmt}:{port}"
    )
    return scheme, host, port, canonical


def _unwrap_ip_transition(
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return addr.ipv4_mapped
        if addr.sixtofour is not None:
            return addr.sixtofour
        if addr.teredo is not None:
            return addr.teredo[1]
        if addr in _NAT64_NET:
            return ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
    return addr


def _unwrap_all_ip_transitions(
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
    out: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [addr]
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            out.append(addr.ipv4_mapped)
        if addr.sixtofour is not None:
            out.append(addr.sixtofour)
        if addr.teredo is not None:
            out.append(addr.teredo[0])
            out.append(addr.teredo[1])
        if addr in _NAT64_NET:
            out.append(ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF))
    return tuple(out)


def _assert_ip_permitted(raw_ip: str, *, host: str) -> str:
    clean_ip = raw_ip.split("%", 1)[0]
    try:
        parsed_ip = ipaddress.ip_address(clean_ip)
    except ValueError as exc:
        raise OdooOriginSecurityError(f"Invalid resolved IP literal {raw_ip!r}") from exc

    candidates = _unwrap_all_ip_transitions(parsed_ip)
    is_loopback_host = host.lower() in _LOOPBACK_HOSTS

    for candidate in candidates:
        if candidate.is_loopback:
            if not is_loopback_host:
                raise OdooOriginSecurityError(
                    f"DNS rebinding blocked: non-loopback host {host!r} resolved to {raw_ip!r}"
                )
            continue
        if candidate.is_unspecified or candidate.is_link_local or candidate.is_multicast:
            raise OdooOriginSecurityError(
                f"Blocked special/link-local IP {raw_ip!r} for host {host!r}"
            )
        if isinstance(candidate, ipaddress.IPv4Address):
            if any(candidate in net for net in _BLOCKED_IPV4_NETS):
                raise OdooOriginSecurityError(f"Blocked IPv4 metadata/reserved address {raw_ip!r}")
        elif any(candidate in net for net in _BLOCKED_IPV6_NETS):
            raise OdooOriginSecurityError(f"Blocked IPv6 metadata/reserved address {raw_ip!r}")

    return clean_ip


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection dialing a DNS-validated IP while preserving Host: <host>[:<port>]."""

    def __init__(self, host: str, port: int, *, pinned_ip: str, timeout: float) -> None:
        super().__init__(host, port, timeout=timeout)
        self._pinned_ip = pinned_ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection dialing a DNS-validated IP with clean socket close on TLS failure."""

    def __init__(
        self,
        host: str,
        port: int,
        *,
        pinned_ip: str,
        timeout: float,
        ssl_context: ssl.SSLContext,
    ) -> None:
        super().__init__(host, port, timeout=timeout, context=ssl_context)
        self._pinned_ip = pinned_ip
        self._ssl_context = ssl_context

    def connect(self) -> None:
        raw_sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        try:
            self.sock = self._ssl_context.wrap_socket(raw_sock, server_hostname=self.host)
        except BaseException:
            raw_sock.close()
            raise


def read_bounded_http_response(
    resp: http.client.HTTPResponse,
    *,
    max_response_bytes: int,
    error_cls: type[Exception],
) -> bytes:
    """Read an HTTPResponse body in bounded 64 KiB chunks, raising error_cls on byte overflow."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = resp.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_response_bytes:
            raise error_cls(f"HTTP response exceeded {max_response_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


# Public SSRF & DNS-pinning helpers shared with graphlode.runtime.vllm_client
normalize_origin_string = _normalize_origin_string
unwrap_ip_transition = _unwrap_ip_transition
assert_ip_permitted = _assert_ip_permitted
PinnedHTTPConnection = _PinnedHTTPConnection
PinnedHTTPSConnection = _PinnedHTTPSConnection


def _parse_odoo_utc(val: Any) -> datetime:
    if isinstance(val, datetime):
        return val.astimezone(UTC) if val.tzinfo else val.replace(tzinfo=UTC)
    text = str(val).strip()
    if "T" in text:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)


def _format_odoo_utc(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


class OdooRpcClient:
    """Zero-dependency stdlib http.client client for Odoo 19 (/json/2) and 16-18 (/jsonrpc)."""

    def __init__(
        self,
        config: OdooRpcConfig,
        *,
        ssl_context: ssl.SSLContext | None = None,
        addrinfo_resolver: Callable[..., list[Any]] = socket.getaddrinfo,
    ) -> None:
        scheme, host, port, canonical = _normalize_origin_string(config.base_url)
        normalized_allowlist: set[str] = set()
        for entry in config.allowed_origins:
            if not entry.strip():
                continue
            _, _, _, norm_entry = _normalize_origin_string(entry)
            normalized_allowlist.add(norm_entry)

        if canonical not in normalized_allowlist:
            raise OdooOriginSecurityError(f"Origin {canonical!r} is not in allowed_origins")

        allow_http = config.allow_insecure_http or (
            os.environ.get("GRAPHLODE_ALLOW_INSECURE_HTTP", "").strip() == "1"
        )
        if scheme == "http" and host.lower() not in _LOOPBACK_HOSTS and not allow_http:
            raise OdooOriginSecurityError(
                "Cleartext http:// is prohibited for non-loopback External Odoo hosts; "
                "use https:// or explicitly set GRAPHLODE_ALLOW_INSECURE_HTTP=1."
            )

        self._config = config
        self._scheme = scheme
        self._host = host
        self._port = port
        self._resolver = addrinfo_resolver
        self._req_seq = 0
        self._lock = threading.RLock()
        self._conn: http.client.HTTPConnection | None = None
        self._conn_ip: str | None = None

        if ssl_context is not None:
            self._ssl_context = ssl_context
        else:
            cafile = str(config.ca_bundle_path) if config.ca_bundle_path is not None else None
            ctx = ssl.create_default_context(cafile=cafile)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            self._ssl_context = ctx

    @property
    def config(self) -> OdooRpcConfig:
        return self._config

    def _resolve_pinned_ip(self) -> str:
        try:
            infos = self._resolver(self._host, self._port, 0, socket.SOCK_STREAM)
        except OSError as exc:
            raise OdooRpcError(f"DNS resolution failed for {self._host!r}: {exc}") from exc
        if not infos:
            raise OdooOriginSecurityError(f"No DNS records returned for {self._host!r}")

        validated_ips: list[str] = []
        for info in infos:
            sockaddr = info[4]
            ip_str = str(sockaddr[0])
            validated_ips.append(_assert_ip_permitted(ip_str, host=self._host))
        return validated_ips[0]

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                with contextlib.suppress(Exception):
                    self._conn.close()
                self._conn = None
                self._conn_ip = None

    def _new_connection(self, pinned_ip: str) -> http.client.HTTPConnection:
        if self._scheme == "https":
            return _PinnedHTTPSConnection(
                self._host,
                self._port,
                pinned_ip=pinned_ip,
                timeout=self._config.timeout_sec,
                ssl_context=self._ssl_context,
            )
        return _PinnedHTTPConnection(
            self._host,
            self._port,
            pinned_ip=pinned_ip,
            timeout=self._config.timeout_sec,
        )

    def _post_json(self, path: str, payload: dict[str, Any], headers: dict[str, str]) -> Any:
        pinned_ip = self._resolve_pinned_ip()
        body_bytes = json.dumps(payload).encode("utf-8")
        req_headers = dict(headers)
        req_headers.setdefault("Connection", "keep-alive")

        with self._lock:
            for attempt in range(2):
                reused = False
                if self._conn is not None and self._conn_ip == pinned_ip:
                    conn = self._conn
                    reused = True
                else:
                    self.close()
                    conn = self._new_connection(pinned_ip)
                    self._conn = conn
                    self._conn_ip = pinned_ip

                try:
                    conn.request("POST", path, body=body_bytes, headers=req_headers)
                    resp = conn.getresponse()
                except (http.client.HTTPException, OSError) as exc:
                    self.close()
                    if reused and attempt == 0:
                        continue
                    raise OdooRpcError(f"External Odoo transport failure: {exc}") from exc

                try:
                    if 300 <= resp.status < 400:
                        self.close()
                        raise OdooOriginSecurityError(
                            f"Automatic HTTP redirect blocked (status={resp.status})"
                        )

                    raw_resp = read_bounded_http_response(
                        resp,
                        max_response_bytes=self._config.max_response_bytes,
                        error_cls=OdooPayloadTooLargeError,
                    )
                    if resp.will_close:
                        self.close()
                    if resp.status >= 400:
                        snippet = raw_resp[:300].decode("utf-8", errors="replace")
                        raise OdooRpcError(f"External Odoo HTTP {resp.status}: {snippet}")
                    break
                except (OdooOriginSecurityError, OdooPayloadTooLargeError):
                    self.close()
                    raise
                except (http.client.HTTPException, OSError) as exc:
                    self.close()
                    if reused and attempt == 0:
                        continue
                    raise OdooRpcError(f"External Odoo read failure: {exc}") from exc

        try:
            return json.loads(raw_resp.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OdooRpcError("Malformed JSON payload from External Odoo") from exc

    def call_model(
        self,
        model: str,
        method: str,
        *,
        positional_args: list[Any] | None = None,
        **keyword_args: Any,
    ) -> Any:
        if not _MODEL_RE.match(model):
            raise OdooOriginSecurityError(f"Invalid Odoo model identifier {model!r}")
        if not _METHOD_RE.match(method):
            raise OdooOriginSecurityError(f"Invalid Odoo method identifier {method!r}")

        headers: dict[str, str] = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        }
        if self._config.protocol == "json2":
            headers["Authorization"] = f"Bearer {self._config.api_key}"
            if self._config.db_name:
                headers["X-Odoo-Database"] = self._config.db_name
            payload = dict(keyword_args)
            if positional_args:
                payload.setdefault("ids", positional_args[0])
            return self._post_json(f"/json/2/{model}/{method}", payload, headers)

        with self._lock:
            self._req_seq += 1
            req_id = self._req_seq
        envelope = {
            "jsonrpc": "2.0",
            "method": "call",
            "id": req_id,
            "params": {
                "service": "object",
                "method": "execute_kw",
                "args": [
                    self._config.db_name or "",
                    self._config.uid or 0,
                    self._config.api_key,
                    model,
                    method,
                    list(positional_args or []),
                    dict(keyword_args),
                ],
            },
        }
        decoded = self._post_json("/jsonrpc", envelope, headers)
        if not isinstance(decoded, Mapping):
            raise OdooRpcError("Invalid JSON-RPC response object")
        if "error" in decoded and decoded["error"] is not None:
            raise OdooRpcError(f"Odoo JSON-RPC error: {decoded['error']}")
        return decoded.get("result")

    def _drain_single_second(
        self,
        model: str,
        *,
        base_domain: list[Any],
        fields: list[str],
        sec_dt: datetime,
        start_after_id: int,
        page_size: int,
        context: dict[str, Any],
    ) -> list[dict[str, Any]]:
        sec_str = _format_odoo_utc(sec_dt)
        next_str = _format_odoo_utc(sec_dt + timedelta(seconds=1))
        collected: list[dict[str, Any]] = []
        cursor_id = start_after_id

        while True:
            dom = [
                *base_domain,
                ["write_date", ">=", sec_str],
                ["write_date", "<", next_str],
                ["id", ">", cursor_id],
            ]
            page = self.call_model(
                model,
                "search_read",
                domain=dom,
                fields=fields,
                order="id asc",
                limit=page_size,
                context=context,
            )
            if not isinstance(page, list) or not page:
                break
            for item in page:
                collected.append(item)
                rec_id = int(item["id"])
                if rec_id > cursor_id:
                    cursor_id = rec_id
            if len(page) < page_size:
                break
        return collected

    def search_read_paginated(
        self,
        model: str,
        *,
        domain: list[Any],
        fields: list[str],
        last_write_date: datetime | None = None,
        last_external_id: str | None = None,
        page_size: int = 200,
        context: Mapping[str, Any] | None = None,
        resume_mid_second: bool = False,
    ) -> tuple[list[dict[str, Any]], datetime | None, str | None]:
        """Clock-free half-open [T, T+1s) cursor pagination immune to microsecond truncation."""
        req_fields = list(fields)
        if "id" not in req_fields:
            req_fields.append("id")
        if "write_date" not in req_fields:
            req_fields.append("write_date")
        ctx = dict(context) if context is not None else {"active_test": False}

        all_rows: list[dict[str, Any]] = []
        forward_dt: datetime | None = None

        if last_write_date is not None:
            boundary_sec = last_write_date.astimezone(UTC).replace(microsecond=0)
            start_id = (
                int(last_external_id) if (resume_mid_second and last_external_id is not None) else 0
            )
            boundary_rows = self._drain_single_second(
                model,
                base_domain=domain,
                fields=req_fields,
                sec_dt=boundary_sec,
                start_after_id=start_id,
                page_size=page_size,
                context=ctx,
            )
            all_rows.extend(boundary_rows)
            forward_dt = boundary_sec + timedelta(seconds=1)

        while True:
            fwd_domain = list(domain)
            if forward_dt is not None:
                fwd_domain.append(["write_date", ">=", _format_odoo_utc(forward_dt)])
            page = self.call_model(
                model,
                "search_read",
                domain=fwd_domain,
                fields=req_fields,
                order="write_date asc, id asc",
                limit=page_size,
                context=ctx,
            )
            if not isinstance(page, list) or not page:
                break

            tail_sec = _parse_odoo_utc(page[-1]["write_date"]).replace(microsecond=0)
            # Keep strictly earlier seconds from the forward page and drain tail_sec
            # in id asc order from id > 0 so microsecond-vs-id inversions never drop rows.
            for row in page:
                row_sec = _parse_odoo_utc(row["write_date"]).replace(microsecond=0)
                if row_sec < tail_sec:
                    all_rows.append(row)

            tail_rows = self._drain_single_second(
                model,
                base_domain=domain,
                fields=req_fields,
                sec_dt=tail_sec,
                start_after_id=0,
                page_size=page_size,
                context=ctx,
            )
            all_rows.extend(tail_rows)
            forward_dt = tail_sec + timedelta(seconds=1)

        if not all_rows:
            return [], last_write_date, last_external_id

        final_dt = _parse_odoo_utc(all_rows[-1]["write_date"]).replace(microsecond=0)
        final_id = str(all_rows[-1]["id"])
        return all_rows, final_dt, final_id


def _m2o_id(val: Any) -> str | None:
    if val is None or val is False:
        return None
    if isinstance(val, (list, tuple)) and len(val) >= 1:
        return str(val[0])
    return str(val)


def _as_str_list(val: Any) -> list[str]:
    if val is None or val is False:
        return []
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    if isinstance(val, str):
        return [part.strip() for part in val.split(",") if part.strip()]
    return [str(val)]


class ExternalOdooAdapter:
    """Stage-1 lock-free External-Odoo 16-19 adapter producing CanonicalIngestionBundle."""

    def __init__(
        self,
        client: OdooRpcClient,
        *,
        default_loaded_hourly_cost: Decimal = Decimal("95.00"),
        employee_field_aliases: Mapping[str, str] | None = None,
        slug_prefix: str = "",
        msa_parser: BilingualMsaParser | None = None,
        chatter_sanitizer: ChatterSanitizer | None = None,
    ) -> None:
        if default_loaded_hourly_cost <= Decimal("0.00"):
            raise ValueError("default_loaded_hourly_cost must be > 0")
        self._client = client
        self._default_cost = default_loaded_hourly_cost
        self._emp_mapping: StudioMappingSpec | None = (
            ControlEmployeeMappingSpec(
                field_aliases=dict(employee_field_aliases)
            ).to_studio_mapping_spec()
            if employee_field_aliases
            else None
        )
        self._slug_prefix = slug_prefix
        self._parser = msa_parser or BilingualMsaParser()
        self._sanitizer = chatter_sanitizer or ChatterSanitizer()
        self._state_lock = threading.RLock()
        self._emp_last_wd: datetime | None = None
        self._emp_last_id: str | None = None
        self._staff_partner_to_emp: dict[str, str] = {}
        self._emp_ref_to_eng_id: dict[str, str] = {}
        self._staff_cache_loaded_at: float | None = None
        self._staff_cache_ttl_sec: float = _DEFAULT_STAFF_CACHE_TTL_SEC
        self._model_fields_cache: dict[str, tuple[float, frozenset[str] | None]] = {}

    @property
    def client(self) -> OdooRpcClient:
        return self._client

    def _get_available_fields(self, model: str) -> frozenset[str] | None:
        """Query & cache Odoo model schema via fields_get so missing custom fields never crash."""
        now = time.monotonic()
        with self._state_lock:
            cached = self._model_fields_cache.get(model)
            if cached is not None and (now - cached[0]) < self._staff_cache_ttl_sec:
                return cached[1]
        available: frozenset[str] | None = None
        try:
            res = self._client.call_model(model, "fields_get", attributes=["type"])
            if isinstance(res, Mapping) and res:
                available = frozenset(str(k) for k in res)
        except (OdooRpcError, OdooOriginSecurityError):
            available = None
        with self._state_lock:
            self._model_fields_cache[model] = (now, available)
        return available

    def _filter_fields(
        self,
        model: str,
        requested: Sequence[str],
        *,
        always_keep: Sequence[str] = (),
    ) -> list[str]:
        deduped = list(dict.fromkeys(requested))
        available = self._get_available_fields(model)
        if available is None:
            return deduped
        keep_set = set(always_keep) | {"id", "write_date"}
        return [f for f in deduped if f in available or f in keep_set]

    def _prefixed_slug(self, raw_slug: str) -> str:
        if self._slug_prefix and not raw_slug.startswith(self._slug_prefix):
            return f"{self._slug_prefix}{raw_slug}"
        return raw_slug

    def fetch_engineers(
        self,
        *,
        page_size: int = 200,
        reset_watermark: bool = False,
    ) -> list[CanonicalEngineer]:
        with self._state_lock:
            if reset_watermark:
                self._emp_last_wd = None
                self._emp_last_id = None
            prev_wd = self._emp_last_wd
            prev_id = self._emp_last_id

        extra_fields = list(self._emp_mapping.field_aliases.values()) if self._emp_mapping else []
        fields = self._filter_fields(
            "hr.employee",
            [
                "id",
                "name",
                "active",
                "hourly_cost",
                "user_partner_id",
                "work_contact_id",
                "held_clearances",
                "skill_tags",
                "shift_minutes_free",
                "allowed_tenant_ids",
                "engineer_slug",
                "write_date",
                *extra_fields,
            ],
            always_keep=extra_fields,
        )
        rows, new_wd, new_id = self._client.search_read_paginated(
            "hr.employee",
            domain=[],
            fields=fields,
            last_write_date=prev_wd,
            last_external_id=prev_id,
            page_size=page_size,
            context={"active_test": False},
        )
        with self._state_lock:
            self._emp_last_wd = new_wd
            self._emp_last_id = new_id

        engineers: list[CanonicalEngineer] = []
        for raw in rows:
            rec = StudioFieldMapper.apply_record_mapping(raw, self._emp_mapping)
            ext_ref = str(rec["id"])
            base_eng_slug = str(rec.get("engineer_slug") or f"eng_odoo_{ext_ref}")
            eng_id = self._prefixed_slug(base_eng_slug)
            cost = resolve_positive_hourly_cost(rec, self._default_cost)
            is_active = rec.get("active", True) is not False
            shift_mins = 0 if not is_active else int(rec.get("shift_minutes_free", 480))

            partner_ref = _m2o_id(rec.get("user_partner_id")) or _m2o_id(rec.get("work_contact_id"))
            with self._state_lock:
                if partner_ref is not None:
                    self._staff_partner_to_emp[partner_ref] = ext_ref
                self._emp_ref_to_eng_id[ext_ref] = eng_id
                self._staff_cache_loaded_at = time.monotonic()

            raw_allowed = rec.get("allowed_tenant_ids")
            allowed_list = (
                [self._prefixed_slug(t) for t in _as_str_list(raw_allowed)]
                if raw_allowed is not None and raw_allowed is not False
                else None
            )

            engineers.append(
                CanonicalEngineer(
                    engineer_id=eng_id,
                    external_system="odoo_ext",
                    external_engineer_ref=ext_ref,
                    partner_ref=partner_ref,
                    held_clearances=_as_str_list(rec.get("held_clearances")),
                    skill_tags=_as_str_list(rec.get("skill_tags")),
                    shift_minutes_free=shift_mins,
                    loaded_hourly_cost=cost.quantize(Decimal("0.01")),
                    allowed_tenant_ids=allowed_list,
                    write_date=_parse_odoo_utc(rec["write_date"]),
                )
            )
        return engineers

    def _ensure_staff_roster_cache(self) -> tuple[dict[str, str], dict[str, str]]:
        now = time.monotonic()
        with self._state_lock:
            if (
                self._staff_partner_to_emp
                and self._staff_cache_loaded_at is not None
                and (now - self._staff_cache_loaded_at) < self._staff_cache_ttl_sec
            ):
                return dict(self._staff_partner_to_emp), dict(self._emp_ref_to_eng_id)

        emp_fields = self._filter_fields(
            "hr.employee",
            ["id", "engineer_slug", "user_partner_id", "work_contact_id"],
        )
        rows = self._client.call_model(
            "hr.employee",
            "search_read",
            domain=[],
            fields=emp_fields,
            order="id asc",
            context={"active_test": False},
        )
        fresh_staff: dict[str, str] = {}
        fresh_eng: dict[str, str] = {}
        for raw in rows if isinstance(rows, list) else []:
            ext_ref = str(raw["id"])
            base_slug = str(raw.get("engineer_slug") or f"eng_odoo_{ext_ref}")
            fresh_eng[ext_ref] = self._prefixed_slug(base_slug)
            partner_ref = _m2o_id(raw.get("user_partner_id")) or _m2o_id(raw.get("work_contact_id"))
            if partner_ref is not None:
                fresh_staff[partner_ref] = ext_ref
        with self._state_lock:
            self._staff_partner_to_emp = fresh_staff
            self._emp_ref_to_eng_id.update(fresh_eng)
            self._staff_cache_loaded_at = time.monotonic()
            return dict(self._staff_partner_to_emp), dict(self._emp_ref_to_eng_id)

    def fetch_tenant_delta(
        self,
        tenant_id: str,
        *,
        existing_cursors: Mapping[str, SyncCursorRecord] | None = None,
        studio_mappings: Mapping[str, StudioMappingSpec] | None = None,
        verified_staff_approvers: Sequence[ControlStaffRosterItem] | None = None,
        known_event_refs: Mapping[str, Sequence[str]] | None = None,
        page_size: int = 200,
    ) -> CanonicalIngestionBundle:
        staff_partner_snapshot, emp_ref_snapshot = self._ensure_staff_roster_cache()
        cursors_map = dict(existing_cursors or {})
        mappings_map = dict(studio_mappings or {})
        diagnostics: list[IngestionDiagnostic] = []
        updated_cursors: list[SyncCursorRecord] = []

        # 1. Resolve matching root commercial partner in res.partner
        partner_extra = list(
            mappings_map["res.partner"].field_aliases.values()
            if "res.partner" in mappings_map
            else []
        )
        partner_fields = self._filter_fields(
            "res.partner",
            [
                "id",
                "name",
                "is_company",
                "commercial_partner_id",
                "tenant_slug",
                "currency_code",
                "work_calendar_code",
                "tz",
                "holiday_dates",
                "regulatory_profile",
                "required_clearances",
                *partner_extra,
            ],
            always_keep=partner_extra,
        )
        partner_rows = self._client.call_model(
            "res.partner",
            "search_read",
            domain=[["is_company", "=", True]],
            fields=partner_fields,
            order="id asc",
            context={"active_test": False},
        )
        matched_partner: dict[str, Any] | None = None
        for prow in partner_rows if isinstance(partner_rows, list) else []:
            prec = StudioFieldMapper.apply_record_mapping(prow, mappings_map.get("res.partner"))
            comm_id = _m2o_id(prec.get("commercial_partner_id")) or str(prec["id"])
            if comm_id != str(prec["id"]):
                continue
            raw_slug = str(prec.get("tenant_slug") or f"tenant_odoo_{prec['id']}")
            cand_slug = self._prefixed_slug(raw_slug)
            if cand_slug == tenant_id or raw_slug == tenant_id:
                matched_partner = prec
                break

        tenants: list[CanonicalTenant] = []
        partner_int_id: int | None = None
        tz_iana = "UTC"
        if matched_partner is not None:
            partner_int_id = int(matched_partner["id"])
            tz_iana = str(matched_partner.get("tz") or "UTC")
            cal_raw = str(matched_partner.get("work_calendar_code") or "ANZ_MON_FRI")
            cal_code: WorkCalendarCode = (
                cal_raw  # type: ignore[assignment]
                if cal_raw in {"ANZ_MON_FRI", "UAE_MON_FRI_FRI_PRAYER", "KSA_SUN_THU"}
                else "ANZ_MON_FRI"
            )
            hols = [
                date.fromisoformat(str(d))
                for d in _as_str_list(matched_partner.get("holiday_dates"))
            ]
            tenants.append(
                CanonicalTenant(
                    tenant_id=tenant_id,
                    external_system="odoo_ext",
                    external_tenant_ref=str(partner_int_id),
                    commercial_partner_id=str(partner_int_id),
                    currency_code=str(matched_partner.get("currency_code") or "AUD")[:3].upper(),
                    work_calendar_code=cal_code,
                    timezone_iana=tz_iana,
                    holiday_dates=hols,
                    regulatory_profile=_as_str_list(matched_partner.get("regulatory_profile")),
                    required_clearances=_as_str_list(matched_partner.get("required_clearances")),
                )
            )

        if partner_int_id is None:
            return CanonicalIngestionBundle(external_system="odoo_ext")

        # Resolve all child contacts sharing commercial_partner_id so tickets/tasks/timesheets
        # assigned to individual customer contacts are never silently dropped (C-B09).
        customer_child_rows = self._client.call_model(
            "res.partner",
            "search_read",
            domain=[["commercial_partner_id", "=", partner_int_id]],
            fields=["id", "commercial_partner_id"],
            order="id asc",
            context={"active_test": False},
        )
        tenant_partner_id_set: set[int] = {partner_int_id}
        for crow_p in customer_child_rows if isinstance(customer_child_rows, list) else []:
            raw_cid = crow_p.get("id")
            if isinstance(raw_cid, int) and not isinstance(raw_cid, bool):
                tenant_partner_id_set.add(raw_cid)
        tenant_partner_ids = sorted(tenant_partner_id_set)
        partner_domain: list[Any] = (
            [["partner_id", "=", partner_int_id]]
            if len(tenant_partner_ids) == 1
            else [["partner_id", "in", tenant_partner_ids]]
        )

        def _poll_model(
            model_name: str,
            dom: list[Any],
            base_fields: list[str],
        ) -> list[dict[str, Any]]:
            spec = mappings_map.get(model_name)
            extra = list(spec.field_aliases.values()) if spec else []
            filtered = self._filter_fields(model_name, [*base_fields, *extra], always_keep=extra)
            prev = cursors_map.get(model_name)
            rows, n_wd, n_id = self._client.search_read_paginated(
                model_name,
                domain=dom,
                fields=filtered,
                last_write_date=prev.last_write_date if prev else None,
                last_external_id=prev.last_external_id if prev else None,
                page_size=page_size,
                context={"active_test": False},
            )
            if rows and n_wd is not None and n_id is not None:
                updated_cursors.append(
                    SyncCursorRecord(
                        tenant_id=tenant_id,
                        external_system="odoo_ext",
                        source_model=model_name,
                        last_write_date=n_wd,
                        last_external_id=n_id,
                        synced_count=(prev.synced_count if prev else 0) + len(rows),
                    )
                )
            return [StudioFieldMapper.apply_record_mapping(r, spec) for r in rows]

        # 2. Agreements (sale.order)
        so_rows = _poll_model(
            "sale.order",
            partner_domain,
            [
                "id",
                "name",
                "partner_id",
                "archetype",
                "date_order",
                "date_start",
                "validity_date",
                "date_end",
                "amount_untaxed",
                "target_ehr_floor",
                "prepaid_hours_cap",
                "rate_card_matrix",
                "rate_schedule",
                "realization_routing",
                "prepaid_reset_cadence",
                "b1_value_covered_delivery",
                "b1_covered_salaried_rate",
                "supersedes_agreement_id",
                "write_date",
            ],
        )
        agreements: list[CanonicalAgreement] = []
        so_id_to_ref: dict[int, CanonicalAgreement] = {}
        for srec in so_rows:
            so_id = int(srec["id"])
            agr_ref = str(srec.get("name") or f"SO-{so_id}")
            raw_start = srec.get("date_start") or srec.get("date_order") or "2026-01-01"
            raw_end = srec.get("date_end") if "date_end" in srec else srec.get("validity_date")
            start_d = date.fromisoformat(str(raw_start)[:10])
            end_d = (
                date.fromisoformat(str(raw_end)[:10]) if raw_end not in (None, False, "") else None
            )
            v_from, v_to = anchor_local_date_window(start_d, end_d, tz_iana)
            arch_raw = str(srec.get("archetype") or "AYCE").upper()
            arch: AgreementArchetype = (
                arch_raw  # type: ignore[assignment]
                if arch_raw in {"AYCE", "PREPAID_BLOCK", "RETAINER", "TM"}
                else "AYCE"
            )
            rc_raw = srec.get("rate_card_matrix")
            rc_matrix = (
                {str(k): Decimal(str(v)).quantize(Decimal("0.01")) for k, v in rc_raw.items()}
                if isinstance(rc_raw, Mapping) and rc_raw
                else {"STANDARD": Decimal("220.00"), "AFTER_HOURS": Decimal("330.00")}
            )
            raw_sched = srec.get("rate_schedule")
            rate_sched = (
                [dict(e) for e in raw_sched if isinstance(e, Mapping)]
                if isinstance(raw_sched, list)
                else []
            )
            raw_routing = srec.get("realization_routing")
            realization_routing = (
                {str(k): str(v) for k, v in raw_routing.items()}
                if isinstance(raw_routing, Mapping)
                else {}
            )
            raw_cadence = str(srec.get("prepaid_reset_cadence") or "MONTHLY").upper()
            cadence: PrepaidResetCadence = (
                "AGREEMENT_TERM" if raw_cadence == "AGREEMENT_TERM" else "MONTHLY"
            )
            b1_opt_in = bool(srec.get("b1_value_covered_delivery", False))
            raw_b1_rate = srec.get("b1_covered_salaried_rate")
            b1_rate = (
                Decimal(str(raw_b1_rate)).quantize(Decimal("0.01"))
                if raw_b1_rate not in (None, False, "")
                else None
            )
            agr = CanonicalAgreement(
                tenant_id=tenant_id,
                external_system="odoo_ext",
                external_agreement_ref=agr_ref,
                archetype=arch,
                valid_from=v_from,
                valid_to=v_to,
                monthly_mrr=Decimal(str(srec.get("amount_untaxed") or "0.00")).quantize(
                    Decimal("0.01")
                ),
                target_ehr_floor=Decimal(str(srec.get("target_ehr_floor") or "165.00")).quantize(
                    Decimal("0.01")
                ),
                prepaid_hours_cap=Decimal(str(srec.get("prepaid_hours_cap") or "0.00")).quantize(
                    Decimal("0.01")
                ),
                rate_card_matrix=rc_matrix,
                rate_schedule=rate_sched,
                realization_routing=realization_routing,
                prepaid_reset_cadence=cadence,
                b1_value_covered_delivery=b1_opt_in,
                b1_covered_salaried_rate=b1_rate,
                write_date=_parse_odoo_utc(srec["write_date"]),
            )
            agreements.append(agr)
            so_id_to_ref[so_id] = agr

        # 3. Metadata-first ir.attachment contract files (<= 10 MiB), including attachment-only
        #    deltas when partner sale.order rows had no write_date advance (DEFECT-2026-003).
        so_attachment_targets: dict[int, tuple[str, datetime, datetime | None]] = {
            so_id: (agr.external_agreement_ref, agr.valid_from, agr.valid_to)
            for so_id, agr in so_id_to_ref.items()
        }
        if cursors_map.get("sale.order") is not None or not so_attachment_targets:
            so_spec = mappings_map.get("sale.order")
            so_extra = list(so_spec.field_aliases.values()) if so_spec else []
            existing_so_rows = self._client.call_model(
                "sale.order",
                "search_read",
                domain=partner_domain,
                fields=self._filter_fields(
                    "sale.order",
                    [
                        "id",
                        "name",
                        "date_order",
                        "date_start",
                        "validity_date",
                        "date_end",
                        *so_extra,
                    ],
                    always_keep=so_extra,
                ),
                order="id asc",
                context={"active_test": False},
            )
            for raw_so in existing_so_rows if isinstance(existing_so_rows, list) else []:
                mapped_so = StudioFieldMapper.apply_record_mapping(raw_so, so_spec)
                ex_so_id = int(mapped_so["id"])
                if ex_so_id in so_attachment_targets:
                    continue
                ex_ref = str(mapped_so.get("name") or f"SO-{ex_so_id}")
                ex_start_raw = (
                    mapped_so.get("date_start") or mapped_so.get("date_order") or "2026-01-01"
                )
                ex_end_raw = (
                    mapped_so.get("date_end")
                    if "date_end" in mapped_so
                    else mapped_so.get("validity_date")
                )
                ex_sd = date.fromisoformat(str(ex_start_raw)[:10])
                ex_ed = (
                    date.fromisoformat(str(ex_end_raw)[:10])
                    if ex_end_raw not in (None, False, "")
                    else None
                )
                ex_vf, ex_vt = anchor_local_date_window(ex_sd, ex_ed, tz_iana)
                so_attachment_targets[ex_so_id] = (ex_ref, ex_vf, ex_vt)

        clauses: list[CanonicalContractClause] = []
        if so_attachment_targets:
            att_meta_rows = _poll_model(
                "ir.attachment",
                [
                    ["res_model", "=", "sale.order"],
                    ["res_id", "in", sorted(so_attachment_targets.keys())],
                ],
                [
                    "id",
                    "name",
                    "mimetype",
                    "res_model",
                    "res_id",
                    "file_size",
                    "checksum",
                    "write_date",
                ],
            )
            for ameta in att_meta_rows:
                att_id = int(ameta["id"])
                att_name = str(ameta.get("name") or f"attachment_{att_id}.pdf")
                lower_name = att_name.lower()
                if not lower_name.endswith((".pdf", ".txt", ".md")):
                    continue
                fsize = int(ameta.get("file_size") or 0)
                if fsize > _MAX_CONTRACT_ATTACHMENT_BYTES:
                    diagnostics.append(
                        IngestionDiagnostic(
                            code="attachment_too_large",
                            message=f"Contract attachment {att_name} ({fsize} bytes) > 10 MiB cap",
                            tenant_id=tenant_id,
                            attachment_ref=att_name,
                            external_record_ref=str(att_id),
                        )
                    )
                    continue
                parent_target = so_attachment_targets.get(int(ameta["res_id"]))
                if parent_target is None:
                    continue
                parent_ext_ref, parent_vf, parent_vt = parent_target
                read_rows = self._client.call_model(
                    "ir.attachment",
                    "read",
                    positional_args=[[att_id]],
                    fields=["id", "datas"],
                    context={"active_test": False},
                )
                if not isinstance(read_rows, list) or not read_rows:
                    continue
                b64_datas = read_rows[0].get("datas")
                if not b64_datas:
                    continue
                raw_bytes = base64.b64decode(str(b64_datas))
                if lower_name.endswith(".pdf"):
                    c_list, c_diags = self._parser.parse_pdf_bytes(
                        pdf_bytes=raw_bytes,
                        tenant_id=tenant_id,
                        external_system="odoo_ext",
                        external_agreement_ref=parent_ext_ref,
                        attachment_ref=att_name,
                        timezone_iana=tz_iana,
                        default_valid_from=parent_vf,
                        default_valid_to=parent_vt,
                    )
                else:
                    c_list, c_diags = self._parser.parse_text(
                        raw_text=raw_bytes.decode("utf-8", errors="replace"),
                        tenant_id=tenant_id,
                        external_system="odoo_ext",
                        external_agreement_ref=parent_ext_ref,
                        attachment_ref=att_name,
                        timezone_iana=tz_iana,
                        default_valid_from=parent_vf,
                        default_valid_to=parent_vt,
                    )
                clauses.extend(c_list)
                diagnostics.extend(c_diags)

        # 4. Work events (helpdesk.ticket + project.task)
        work_events: list[CanonicalWorkEvent] = []
        event_lookup: dict[tuple[str, str], CanonicalWorkEvent] = {}
        for src_model in ("helpdesk.ticket", "project.task"):
            typed_model: WorkEventSourceModel = (
                "project.task" if src_model == "project.task" else "helpdesk.ticket"
            )
            ev_rows = _poll_model(
                src_model,
                partner_domain,
                [
                    "id",
                    "name",
                    "partner_id",
                    "sale_order_id",
                    "priority",
                    "priority_level",
                    "escalation_tier",
                    "create_date",
                    "service_timestamp",
                    "sla_deadline",
                    "date_deadline",
                    "ci_asset_refs",
                    "custom_fields",
                    "shift_start_ts",
                    "shift_end_ts",
                    "write_date",
                ],
            )
            for erec in ev_rows:
                ev_ref = str(erec["id"])
                so_m2o = erec.get("sale_order_id")
                agr_ref_val: str | None = None
                if isinstance(so_m2o, (list, tuple)) and len(so_m2o) >= 2:
                    so_obj = so_id_to_ref.get(int(so_m2o[0]))
                    agr_ref_val = so_obj.external_agreement_ref if so_obj else str(so_m2o[1])
                elif isinstance(so_m2o, int) and so_m2o in so_id_to_ref:
                    agr_ref_val = so_id_to_ref[so_m2o].external_agreement_ref
                elif isinstance(erec.get("agreement_ref"), str):
                    agr_ref_val = str(erec["agreement_ref"])

                prio_raw = str(erec.get("priority_level") or erec.get("priority") or "P3").upper()
                prio_map = {"3": "P1", "2": "P2", "1": "P3", "0": "P4"}
                prio_norm = prio_map.get(prio_raw, prio_raw)
                prio: PriorityLevel = (
                    prio_norm  # type: ignore[assignment]
                    if prio_norm in {"P1", "P2", "P3", "P4"}
                    else "P3"
                )
                tier_raw = str(erec.get("escalation_tier") or "L1").upper()
                tier: EscalationTier = (
                    tier_raw  # type: ignore[assignment]
                    if tier_raw in {"L1", "L2", "L3"}
                    else "L1"
                )
                svc_dt = _parse_odoo_utc(
                    erec.get("service_timestamp") or erec.get("create_date") or erec["write_date"]
                )
                raw_sla = erec.get("sla_deadline") or erec.get("date_deadline")
                sla_dt = _parse_odoo_utc(raw_sla) if raw_sla not in (None, False, "") else None
                raw_s_start = erec.get("shift_start_ts")
                raw_s_end = erec.get("shift_end_ts")
                s_start_dt = (
                    _parse_odoo_utc(raw_s_start) if raw_s_start not in (None, False, "") else None
                )
                s_end_dt = (
                    _parse_odoo_utc(raw_s_end) if raw_s_end not in (None, False, "") else None
                )
                custom_fields = extract_work_event_custom_fields(
                    erec,
                    mappings_map.get(src_model),
                )
                we = CanonicalWorkEvent(
                    tenant_id=tenant_id,
                    external_system="odoo_ext",
                    external_source_model=typed_model,
                    external_event_ref=ev_ref,
                    external_agreement_ref=agr_ref_val,
                    priority_level=prio,
                    service_timestamp=svc_dt,
                    authoritative_sla_due_at=sla_dt,
                    escalation_tier=tier,
                    ci_asset_refs=_as_str_list(erec.get("ci_asset_refs")),
                    custom_fields=custom_fields,
                    shift_start_ts=s_start_dt,
                    shift_end_ts=s_end_dt,
                    write_date=_parse_odoo_utc(erec["write_date"]),
                )
                work_events.append(we)
                event_lookup[(src_model, ev_ref)] = we

        # 5. Timesheets (account.analytic.line with unit_amount > 0)
        ts_rows = _poll_model(
            "account.analytic.line",
            partner_domain,
            [
                "id",
                "partner_id",
                "helpdesk_ticket_id",
                "task_id",
                "employee_id",
                "unit_amount",
                "date",
                "service_timestamp",
                "write_date",
            ],
        )
        timesheets: list[CanonicalTimesheetEntry] = []
        for trec in ts_rows:
            hrs = Decimal(str(trec.get("unit_amount") or "0.00")).quantize(Decimal("0.01"))
            if hrs <= Decimal("0.00"):
                continue
            tkt_ref = _m2o_id(trec.get("helpdesk_ticket_id"))
            tsk_ref = _m2o_id(trec.get("task_id"))
            if tkt_ref is not None:
                ts_src: WorkEventSourceModel = "helpdesk.ticket"
                ts_ev_ref = tkt_ref
            elif tsk_ref is not None:
                ts_src = "project.task"
                ts_ev_ref = tsk_ref
            else:
                continue
            emp_ref = _m2o_id(trec.get("employee_id"))
            if emp_ref is None:
                continue
            eng_slug = emp_ref_snapshot.get(
                emp_ref,
                self._prefixed_slug(f"eng_odoo_{emp_ref}"),
            )
            parent_we = event_lookup.get((ts_src, ts_ev_ref))
            ts_dt = (
                _parse_odoo_utc(trec["service_timestamp"])
                if trec.get("service_timestamp")
                else (
                    parent_we.service_timestamp
                    if parent_we
                    else _parse_odoo_utc(trec["write_date"])
                )
            )
            timesheets.append(
                CanonicalTimesheetEntry(
                    tenant_id=tenant_id,
                    external_system="odoo_ext",
                    external_timesheet_ref=str(trec["id"]),
                    external_source_model=ts_src,
                    external_event_ref=ts_ev_ref,
                    engineer_id=eng_slug,
                    hours=hrs,
                    service_timestamp=ts_dt,
                    write_date=_parse_odoo_utc(trec["write_date"]),
                )
            )

        # 6. Chatter messages (mail.message scoped strictly to this tenant's tickets/tasks, C-B09)
        chatter_notes: list[CanonicalChatterNote] = []
        ticket_id_set: set[int] = {
            int(we.external_event_ref)
            for we in work_events
            if we.external_source_model == "helpdesk.ticket"
        }
        task_id_set: set[int] = {
            int(we.external_event_ref)
            for we in work_events
            if we.external_source_model == "project.task"
        }
        if known_event_refs:
            for ref in known_event_refs.get("helpdesk.ticket", ()):
                if str(ref).isdigit():
                    ticket_id_set.add(int(str(ref)))
            for ref in known_event_refs.get("project.task", ()):
                if str(ref).isdigit():
                    task_id_set.add(int(str(ref)))
        ticket_ids = sorted(ticket_id_set)
        task_ids = sorted(task_id_set)
        if ticket_ids or task_ids:
            msg_spec = mappings_map.get("mail.message")
            msg_extra = list(msg_spec.field_aliases.values()) if msg_spec else []
            msg_fields = self._filter_fields(
                "mail.message",
                ["id", "model", "res_id", "author_id", "body", "date", "write_date", *msg_extra],
                always_keep=msg_extra,
            )
            prev_msg_cur = cursors_map.get("mail.message")
            msg_rows_by_id: dict[int, dict[str, Any]] = {}
            max_msg_wd: datetime | None = prev_msg_cur.last_write_date if prev_msg_cur else None
            max_msg_id_num: int = (
                int(prev_msg_cur.last_external_id)
                if (prev_msg_cur and prev_msg_cur.last_external_id.isdigit())
                else 0
            )
            for src_m, ids_list in (("helpdesk.ticket", ticket_ids), ("project.task", task_ids)):
                for offset in range(0, len(ids_list), _MAIL_MESSAGE_RES_ID_CHUNK_SIZE):
                    chunk = ids_list[offset : offset + _MAIL_MESSAGE_RES_ID_CHUNK_SIZE]
                    chunk_rows, c_wd, c_id = self._client.search_read_paginated(
                        "mail.message",
                        domain=[["model", "=", src_m], ["res_id", "in", chunk]],
                        fields=msg_fields,
                        last_write_date=prev_msg_cur.last_write_date if prev_msg_cur else None,
                        last_external_id=prev_msg_cur.last_external_id if prev_msg_cur else None,
                        page_size=page_size,
                        context={"active_test": False},
                    )
                    for cr in chunk_rows:
                        msg_rows_by_id[int(cr["id"])] = StudioFieldMapper.apply_record_mapping(
                            cr, msg_spec
                        )
                    if chunk_rows and c_wd is not None and c_id is not None:
                        c_id_num = int(c_id) if c_id.isdigit() else 0
                        if (
                            max_msg_wd is None
                            or c_wd > max_msg_wd
                            or (c_wd == max_msg_wd and c_id_num > max_msg_id_num)
                        ):
                            max_msg_wd = c_wd
                            max_msg_id_num = c_id_num

            msg_rows = [
                msg_rows_by_id[k]
                for k in sorted(
                    msg_rows_by_id,
                    key=lambda mid: (_parse_odoo_utc(msg_rows_by_id[mid]["write_date"]), mid),
                )
            ]
            if msg_rows and max_msg_wd is not None:
                updated_cursors.append(
                    SyncCursorRecord(
                        tenant_id=tenant_id,
                        external_system="odoo_ext",
                        source_model="mail.message",
                        last_write_date=max_msg_wd,
                        last_external_id=str(max_msg_id_num),
                        synced_count=(prev_msg_cur.synced_count if prev_msg_cur else 0)
                        + len(msg_rows),
                    )
                )

            allowed_pairs = {("helpdesk.ticket", i) for i in ticket_ids} | {
                ("project.task", i) for i in task_ids
            }

            # Exclude MSP's own res.company partner(s) (e.g. base.main_partner id=1)
            # from customer_root_norms while always keeping matched customer partner_int_id.
            matched_tenant_norm = normalize_partner_ref(partner_int_id)
            msp_company_partner_norms: set[str] = set()
            try:
                company_rows = self._client.call_model(
                    "res.company",
                    "search_read",
                    domain=[],
                    fields=["id", "partner_id"],
                    order="id asc",
                    context={"active_test": False},
                )
            except OdooRpcError:
                company_rows = []
            for comp_row in company_rows if isinstance(company_rows, list) else []:
                comp_p_norm = normalize_partner_ref(comp_row.get("partner_id"))
                if comp_p_norm is not None and comp_p_norm != matched_tenant_norm:
                    msp_company_partner_norms.add(comp_p_norm)

            # Collect customer partner tree & live author commercial_partner_id values
            customer_root_norms: set[str] = set()
            if matched_tenant_norm is not None:
                customer_root_norms.add(matched_tenant_norm)
            for prow in partner_rows if isinstance(partner_rows, list) else []:
                c_id = normalize_partner_ref(prow.get("commercial_partner_id") or prow.get("id"))
                p_id = normalize_partner_ref(prow.get("id"))
                if c_id in msp_company_partner_norms or p_id in msp_company_partner_norms:
                    continue
                if c_id is not None:
                    customer_root_norms.add(c_id)
                if p_id is not None and c_id == p_id:
                    customer_root_norms.add(p_id)

            customer_partner_norms: set[str] = set(customer_root_norms)
            for crow_p in customer_child_rows if isinstance(customer_child_rows, list) else []:
                cp_norm = normalize_partner_ref(crow_p.get("id"))
                if cp_norm is not None:
                    customer_partner_norms.add(cp_norm)

            author_int_ids: set[int] = set()
            for mrec in msg_rows:
                raw_aid = _m2o_id(mrec.get("author_id"))
                if raw_aid is not None and raw_aid.isdigit():
                    author_int_ids.add(int(raw_aid))
            author_comm_by_norm: dict[str, str] = {}
            if author_int_ids:
                author_p_rows = self._client.call_model(
                    "res.partner",
                    "search_read",
                    domain=[["id", "in", sorted(author_int_ids)]],
                    fields=["id", "commercial_partner_id", "parent_id", "is_company"],
                    order="id asc",
                    context={"active_test": False},
                )
                for ap_row in author_p_rows if isinstance(author_p_rows, list) else []:
                    ap_norm = normalize_partner_ref(ap_row.get("id"))
                    ap_comm = normalize_partner_ref(
                        ap_row.get("commercial_partner_id") or ap_row.get("id")
                    )
                    if ap_norm is not None and ap_comm is not None:
                        author_comm_by_norm[ap_norm] = ap_comm
                        if ap_comm in customer_root_norms:
                            customer_partner_norms.add(ap_norm)

            call_staff_map: dict[str, str] = {}
            for raw_p, emp_ref in staff_partner_snapshot.items():
                p_norm = normalize_partner_ref(raw_p)
                if p_norm is not None and p_norm not in customer_partner_norms:
                    call_staff_map[p_norm] = emp_ref

            for appr in verified_staff_approvers or ():
                if appr.staff_role != "COMMERCIAL_APPROVER" or appr.external_system != "odoo_ext":
                    continue
                if appr.allowed_tenant_ids is not None and tenant_id not in appr.allowed_tenant_ids:
                    continue
                a_norm_p = normalize_partner_ref(appr.partner_ref)
                a_norm_c = normalize_partner_ref(appr.commercial_partner_ref)
                if (
                    a_norm_p is None
                    or a_norm_c is None
                    or a_norm_p in customer_partner_norms
                    or a_norm_c in customer_partner_norms
                ):
                    continue
                live_comm = author_comm_by_norm.get(a_norm_p)
                if live_comm != a_norm_c:
                    continue
                call_staff_map.setdefault(a_norm_p, appr.engineer_id)

            for mrec in msg_rows:
                m_model = str(mrec.get("model") or "")
                m_res_id = int(mrec.get("res_id") or 0)
                if (m_model, m_res_id) not in allowed_pairs:
                    continue
                parent_we = event_lookup.get((m_model, str(m_res_id)))
                author_pid = normalize_partner_ref(_m2o_id(mrec.get("author_id")))
                if author_pid is not None and author_pid in customer_partner_norms:
                    author_pid = None
                svc_ts = (
                    parent_we.service_timestamp
                    if parent_we is not None
                    else _parse_odoo_utc(mrec.get("date") or mrec["write_date"])
                )
                raw_msg_ts = mrec.get("date") or mrec.get("write_date")
                msg_ts = (
                    _parse_odoo_utc(raw_msg_ts) if raw_msg_ts not in (None, False, "") else None
                )
                note = self._sanitizer.parse_message(
                    tenant_id=tenant_id,
                    external_system="odoo_ext",
                    external_message_ref=str(mrec["id"]),
                    external_source_model=m_model,
                    raw_body_html=str(mrec.get("body") or ""),
                    author_partner_ref=author_pid,
                    internal_staff_partner_to_emp=call_staff_map,
                    service_timestamp=svc_ts,
                    timezone_iana=tz_iana,
                    external_event_ref=str(m_res_id),
                    external_agreement_ref=(
                        parent_we.external_agreement_ref if parent_we else None
                    ),
                    write_date=_parse_odoo_utc(mrec["write_date"]),
                    message_timestamp=msg_ts,
                )
                chatter_notes.append(note)

        return CanonicalIngestionBundle(
            external_system="odoo_ext",
            tenants=tenants,
            agreements=agreements,
            work_events=work_events,
            timesheets=timesheets,
            clauses=clauses,
            chatter_notes=chatter_notes,
            cursors=updated_cursors,
            diagnostics=diagnostics,
        )

    def export_raw_directory(
        self,
        output_dir: Path,
        *,
        tenant_ids: Sequence[str] | None = None,
        allow_missing_company_lookup: bool = False,
    ) -> Path:
        """Export External-Odoo JSONL records and contract attachments into a jump-box folder."""
        output_dir.mkdir(parents=True, exist_ok=True)
        contracts_dir = output_dir / "contracts"
        contracts_dir.mkdir(parents=True, exist_ok=True)

        try:
            company_rows = self._client.call_model(
                "res.company",
                "search_read",
                domain=[],
                fields=["id", "partner_id"],
                order="id asc",
                context={"active_test": False},
            )
        except OdooRpcError:
            if not allow_missing_company_lookup:
                raise
            company_rows = []

        msp_partner_norms: set[str] = set()
        for comp_row in company_rows if isinstance(company_rows, list) else []:
            comp_p_norm = normalize_partner_ref(comp_row.get("partner_id"))
            if comp_p_norm is not None:
                msp_partner_norms.add(comp_p_norm)

        emp_rows = self._client.call_model(
            "hr.employee",
            "search_read",
            domain=[],
            fields=[
                "id",
                "name",
                "work_email",
                "work_phone",
                "active",
                "hourly_cost",
                "user_partner_id",
                "work_contact_id",
                "held_clearances",
                "skill_tags",
                "shift_minutes_free",
                "allowed_tenant_ids",
                "engineer_slug",
                "write_date",
            ],
            order="id asc",
            context={"active_test": False},
        )
        partner_fields_base = [
            "id",
            "name",
            "email",
            "phone",
            "vat",
            "iban",
            "parent_id",
            "commercial_partner_id",
            "is_company",
            "tenant_slug",
            "currency_code",
            "work_calendar_code",
            "tz",
            "holiday_dates",
            "regulatory_profile",
            "required_clearances",
            "write_date",
        ]
        try:
            partner_rows = self._client.call_model(
                "res.partner",
                "search_read",
                domain=[],
                fields=[*partner_fields_base, "mobile"],
                order="id asc",
                context={"active_test": False},
            )
        except OdooRpcError:
            # Odoo 19+ removed res.partner.mobile; fall back cleanly without losing export.
            partner_rows = self._client.call_model(
                "res.partner",
                "search_read",
                domain=[],
                fields=partner_fields_base,
                order="id asc",
                context={"active_test": False},
            )

        raw_partner_list = partner_rows if isinstance(partner_rows, list) else []

        # Transitively exclude MSP res.company root(s), subsidiaries (parent_id descendants),
        # and MSP staff contacts from customer tenants and partners.jsonl.
        changed = True
        while changed:
            changed = False
            for prow in raw_partner_list:
                p_norm = normalize_partner_ref(prow.get("id"))
                parent_norm = normalize_partner_ref(prow.get("parent_id"))
                comm_norm = normalize_partner_ref(
                    prow.get("commercial_partner_id") or prow.get("id")
                )
                if p_norm is None:
                    continue
                if parent_norm in msp_partner_norms or comm_norm in msp_partner_norms:
                    if p_norm not in msp_partner_norms:
                        msp_partner_norms.add(p_norm)
                        changed = True
                    if (
                        prow.get("is_company")
                        and comm_norm is not None
                        and comm_norm not in msp_partner_norms
                    ):
                        msp_partner_norms.add(comm_norm)
                        changed = True

        allowed_tids = set(tenant_ids) if tenant_ids is not None else None
        candidate_root_id_to_tid: dict[int, str] = {}
        explicit_root_ids: set[int] = set()
        for prow in raw_partner_list:
            pid = int(prow["id"])
            comm = int(_m2o_id(prow.get("commercial_partner_id")) or pid)
            pid_norm = normalize_partner_ref(pid)
            comm_norm = normalize_partner_ref(comm)
            if pid_norm in msp_partner_norms or comm_norm in msp_partner_norms:
                continue
            if prow.get("is_company") and comm == pid:
                raw_slug = str(prow.get("tenant_slug") or "").strip()
                t_slug = raw_slug or f"tenant_odoo_{pid}"
                if allowed_tids is None or t_slug in allowed_tids:
                    candidate_root_id_to_tid[pid] = t_slug
                    if raw_slug or (allowed_tids is not None and t_slug in allowed_tids):
                        explicit_root_ids.add(pid)

        export_employees: list[dict[str, Any]] = []
        for erow in emp_rows if isinstance(emp_rows, list) else []:
            p_id = _m2o_id(erow.get("user_partner_id")) or _m2o_id(erow.get("work_contact_id"))
            export_employees.append(
                {
                    "id": int(erow["id"]),
                    "engineer_id": erow.get("engineer_slug") or f"eng_odoo_{erow['id']}",
                    "name": erow.get("name") or "",
                    "email": erow.get("work_email") or "",
                    "phone": erow.get("work_phone") or "",
                    "active": erow.get("active", True) is not False,
                    "hourly_cost": erow.get("hourly_cost") or 0.0,
                    "partner_id": int(p_id) if p_id is not None else None,
                    "held_clearances": _as_str_list(erow.get("held_clearances")),
                    "skill_tags": _as_str_list(erow.get("skill_tags")),
                    "shift_minutes_free": int(erow.get("shift_minutes_free", 480)),
                    "allowed_tenant_ids": erow.get("allowed_tenant_ids"),
                    "write_date": erow.get("write_date"),
                }
            )

        candidate_root_keys = sorted(candidate_root_id_to_tid.keys())
        so_rows = self._client.call_model(
            "sale.order",
            "search_read",
            domain=[["partner_id", "in", candidate_root_keys]],
            fields=None,
            order="id asc",
            context={"active_test": False},
        )
        raw_so_list = so_rows if isinstance(so_rows, list) else []

        raw_events_by_model: dict[str, list[dict[str, Any]]] = {}
        for src_model in ("helpdesk.ticket", "project.task"):
            erows = self._client.call_model(
                src_model,
                "search_read",
                domain=[["partner_id", "in", candidate_root_keys]],
                fields=None,
                order="id asc",
                context={"active_test": False},
            )
            raw_events_by_model[src_model] = erows if isinstance(erows, list) else []

        active_partner_ids: set[int] = set()
        for srow in raw_so_list:
            spid = int(_m2o_id(srow.get("partner_id")) or 0)
            if spid in candidate_root_id_to_tid:
                active_partner_ids.add(spid)
        for erows_list in raw_events_by_model.values():
            for erow in erows_list:
                epid = int(_m2o_id(erow.get("partner_id")) or 0)
                if epid in candidate_root_id_to_tid:
                    active_partner_ids.add(epid)

        root_id_to_tid: dict[int, str] = {
            pid: t_slug
            for pid, t_slug in candidate_root_id_to_tid.items()
            if pid in explicit_root_ids or pid in active_partner_ids
        }

        export_partners: list[dict[str, Any]] = []
        exported_customer_norms: set[str] = set()
        for prow in raw_partner_list:
            pid = int(prow["id"])
            comm = int(_m2o_id(prow.get("commercial_partner_id")) or pid)
            pid_norm = normalize_partner_ref(pid)
            comm_norm = normalize_partner_ref(comm)
            if comm not in root_id_to_tid or pid_norm in msp_partner_norms:
                continue
            parent_ref = _m2o_id(prow.get("parent_id"))
            export_partners.append(
                {
                    "id": pid,
                    "name": prow.get("name") or "",
                    "email": prow.get("email") or "",
                    "phone": prow.get("phone") or "",
                    "mobile": prow.get("mobile") or "",
                    "vat": prow.get("vat") or "",
                    "iban": prow.get("iban") or "",
                    "parent_id": int(parent_ref) if parent_ref is not None else None,
                    "commercial_partner_id": comm,
                    "is_company": bool(prow.get("is_company", False)),
                    "tenant_id": root_id_to_tid[comm],
                    "currency_code": prow.get("currency_code") or "AUD",
                    "work_calendar_code": prow.get("work_calendar_code") or "ANZ_MON_FRI",
                    "timezone_iana": prow.get("tz") or "UTC",
                    "holiday_dates": _as_str_list(prow.get("holiday_dates")),
                    "regulatory_profile": _as_str_list(prow.get("regulatory_profile")),
                    "required_clearances": _as_str_list(prow.get("required_clearances")),
                }
            )
            if pid_norm is not None:
                exported_customer_norms.add(pid_norm)
            if comm_norm is not None:
                exported_customer_norms.add(comm_norm)
            if parent_ref is not None:
                p_parent_norm = normalize_partner_ref(parent_ref)
                if p_parent_norm is not None:
                    exported_customer_norms.add(p_parent_norm)

        export_scrub_entities: list[dict[str, Any]] = []
        for prow in raw_partner_list:
            pid = int(prow["id"])
            comm = int(_m2o_id(prow.get("commercial_partner_id")) or pid)
            parent_ref = _m2o_id(prow.get("parent_id"))
            pid_norm = normalize_partner_ref(pid)
            comm_norm = normalize_partner_ref(comm)
            parent_norm = normalize_partner_ref(parent_ref)
            if comm in root_id_to_tid and pid_norm not in msp_partner_norms:
                continue
            if (
                pid_norm in exported_customer_norms
                or comm_norm in exported_customer_norms
                or parent_norm in exported_customer_norms
            ):
                continue
            export_scrub_entities.append(
                {
                    "id": pid,
                    "name": prow.get("name") or "",
                    "email": prow.get("email") or "",
                    "phone": prow.get("phone") or "",
                    "mobile": prow.get("mobile") or "",
                    "vat": prow.get("vat") or "",
                    "iban": prow.get("iban") or "",
                    "parent_id": int(parent_ref) if parent_ref is not None else None,
                    "commercial_partner_id": comm,
                    "is_company": bool(prow.get("is_company", False)),
                }
            )

        so_id_to_meta: dict[int, tuple[str, str]] = {}
        filtered_so_list = [
            srow
            for srow in raw_so_list
            if int(_m2o_id(srow.get("partner_id")) or 0) in root_id_to_tid
        ]
        att_meta = self._client.call_model(
            "ir.attachment",
            "search_read",
            domain=[
                ["res_model", "=", "sale.order"],
                ["res_id", "in", [int(s["id"]) for s in filtered_so_list]],
            ],
            fields=["id", "name", "res_id", "file_size"],
            order="id asc",
            context={"active_test": False},
        )
        atts_by_so: dict[int, list[str]] = {}
        contract_files: list[str] = []
        for am in att_meta if isinstance(att_meta, list) else []:
            att_id = int(am["id"])
            aname = str(am.get("name") or f"contract_{att_id}.pdf")
            if not aname.lower().endswith((".pdf", ".txt", ".md")):
                continue
            if int(am.get("file_size") or 0) > _MAX_CONTRACT_ATTACHMENT_BYTES:
                continue
            rd = self._client.call_model(
                "ir.attachment",
                "read",
                positional_args=[[att_id]],
                fields=["id", "datas"],
                context={"active_test": False},
            )
            if isinstance(rd, list) and rd and rd[0].get("datas"):
                rel_p = f"contracts/so_{am['res_id']}_{Path(aname).name}"
                (output_dir / rel_p).write_bytes(base64.b64decode(str(rd[0]["datas"])))
                atts_by_so.setdefault(int(am["res_id"]), []).append(rel_p)
                contract_files.append(rel_p)

        export_agreements: list[dict[str, Any]] = []
        for srow in filtered_so_list:
            so_id = int(srow["id"])
            pid = int(_m2o_id(srow.get("partner_id")) or 0)
            tid = root_id_to_tid[pid]
            agr_ref = str(srow.get("name") or f"SO-{so_id}")
            so_id_to_meta[so_id] = (tid, agr_ref)
            row_copy = {
                k: v for k, v in srow.items() if k not in {"partner_id"} and not k.startswith("_")
            }
            row_copy.update(
                {
                    "id": so_id,
                    "tenant_id": tid,
                    "name": agr_ref,
                    "date_start": srow.get("date_start") or srow.get("date_order") or "2026-01-01",
                    "date_end": (
                        srow.get("date_end")
                        if "date_end" in srow
                        else srow.get("validity_date", False)
                    ),
                    "monthly_mrr": str(srow.get("amount_untaxed") or "0.00"),
                    "target_ehr_floor": str(srow.get("target_ehr_floor") or "165.00"),
                    "prepaid_hours_cap": str(srow.get("prepaid_hours_cap") or "0.00"),
                    "contract_attachments": atts_by_so.get(so_id, []),
                }
            )
            export_agreements.append(row_copy)

        export_events: list[dict[str, Any]] = []
        ev_meta: dict[tuple[str, int], tuple[str, str | None, str]] = {}
        for src_model in ("helpdesk.ticket", "project.task"):
            for erow in raw_events_by_model[src_model]:
                ev_id = int(erow["id"])
                pid = int(_m2o_id(erow.get("partner_id")) or 0)
                if pid not in root_id_to_tid:
                    continue
                tid = root_id_to_tid[pid]
                so_ref_id = _m2o_id(erow.get("sale_order_id"))
                agr_ref_opt = (
                    so_id_to_meta[int(so_ref_id)][1]
                    if so_ref_id is not None and int(so_ref_id) in so_id_to_meta
                    else None
                )
                svc_str = str(
                    erow.get("service_timestamp") or erow.get("create_date") or erow["write_date"]
                )
                raw_sla = erow.get("sla_deadline") or erow.get("date_deadline")
                ev_copy = {
                    k: v
                    for k, v in erow.items()
                    if k not in {"partner_id", "sale_order_id"} and not k.startswith("_")
                }
                ev_copy.update(
                    {
                        "id": ev_id,
                        "tenant_id": tid,
                        "source_model": src_model,
                        "agreement_ref": agr_ref_opt,
                        "service_timestamp": svc_str,
                        "authoritative_sla_due_at": (
                            str(raw_sla) if raw_sla not in (None, False, "") else None
                        ),
                    }
                )
                export_events.append(ev_copy)
                ev_meta[(src_model, ev_id)] = (tid, agr_ref_opt, svc_str)

        ts_rows = self._client.call_model(
            "account.analytic.line",
            "search_read",
            domain=[["partner_id", "in", sorted(root_id_to_tid.keys())]],
            fields=None,
            order="id asc",
            context={"active_test": False},
        )
        export_timesheets: list[dict[str, Any]] = []
        for trow in ts_rows if isinstance(ts_rows, list) else []:
            pid = int(_m2o_id(trow.get("partner_id")) or 0)
            if pid not in root_id_to_tid:
                continue
            tkt_id = _m2o_id(trow.get("helpdesk_ticket_id"))
            tsk_id = _m2o_id(trow.get("task_id"))
            emp_id = _m2o_id(trow.get("employee_id"))
            if emp_id is None or (tkt_id is None and tsk_id is None):
                continue
            s_mod = "helpdesk.ticket" if tkt_id is not None else "project.task"
            e_ref = str(tkt_id if tkt_id is not None else tsk_id)
            parent_info = ev_meta.get((s_mod, int(e_ref)))
            export_timesheets.append(
                {
                    "id": int(trow["id"]),
                    "tenant_id": root_id_to_tid[pid],
                    "source_model": s_mod,
                    "event_ref": e_ref,
                    "employee_id": int(emp_id),
                    "hours": str(trow.get("unit_amount") or "0.00"),
                    "service_timestamp": (
                        str(trow["service_timestamp"])
                        if trow.get("service_timestamp")
                        else (parent_info[2] if parent_info else str(trow["write_date"]))
                    ),
                    "write_date": trow.get("write_date"),
                }
            )

        msg_rows = self._client.call_model(
            "mail.message",
            "search_read",
            domain=[["model", "in", ["helpdesk.ticket", "project.task"]]],
            fields=None,
            order="id asc",
            context={"active_test": False},
        )
        export_chatter: list[dict[str, Any]] = []
        for mrow in msg_rows if isinstance(msg_rows, list) else []:
            key = (str(mrow.get("model") or ""), int(mrow.get("res_id") or 0))
            if key not in ev_meta:
                continue
            tid, agr_ref_opt, svc_str = ev_meta[key]
            author_pid = _m2o_id(mrow.get("author_id"))
            export_chatter.append(
                {
                    "id": int(mrow["id"]),
                    "tenant_id": tid,
                    "model": key[0],
                    "res_id": str(key[1]),
                    "agreement_ref": agr_ref_opt,
                    "author_id": int(author_pid) if author_pid is not None else None,
                    "email_from": mrow.get("email_from") or "",
                    "reply_to": mrow.get("reply_to") or "",
                    "record_name": mrow.get("record_name") or "",
                    "subject": mrow.get("subject") or "",
                    "body": mrow.get("body") or "",
                    "date": mrow.get("date") or mrow.get("write_date") or svc_str,
                    "write_date": mrow.get("write_date"),
                }
            )

        def _write_jsonl(filename: str, items: list[dict[str, Any]]) -> None:
            text = "\n".join(json.dumps(it, sort_keys=True) for it in items)
            (output_dir / filename).write_text((text + "\n") if text else "", encoding="utf-8")

        _write_jsonl("employees.jsonl", export_employees)
        _write_jsonl("partners.jsonl", export_partners)
        _write_jsonl("scrub_entities.jsonl", export_scrub_entities)
        _write_jsonl("agreements.jsonl", export_agreements)
        _write_jsonl("work_events.jsonl", export_events)
        _write_jsonl("timesheets.jsonl", export_timesheets)
        _write_jsonl("chatter.jsonl", export_chatter)
        (output_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "format_version": "1.0",
                    "exported_at": datetime.now(UTC).isoformat(),
                    "scrubbed": False,
                    "tenants": sorted(root_id_to_tid.values()),
                    "contract_files": sorted(contract_files),
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        return output_dir


class ExternalOdooRpcTransport:
    """OutboxTransport posting internal-only mail.mt_note notes to External Odoo."""

    def __init__(self, client: OdooRpcClient) -> None:
        self._client = client

    def deliver(self, item: OutboxClaimedItem) -> str:
        assert_internal_chatter_safe(item)
        if item.target_model not in _ALLOWED_OUTBOX_MODELS:
            raise PermanentOutboxDeliveryError(
                f"Disallowed chatter target_model {item.target_model!r}"
            )
        try:
            record_id = int(item.target_record_ref)
        except ValueError as exc:
            raise PermanentOutboxDeliveryError(
                f"Invalid integer target_record_ref {item.target_record_ref!r}"
            ) from exc
        if record_id <= 0:
            raise PermanentOutboxDeliveryError(
                f"Non-positive target_record_ref {item.target_record_ref!r}"
            )

        marker = f"[graphlode-outbox:{item.outbox_id}]"
        if item.attempt_count > 1:
            existing = self._client.call_model(
                "mail.message",
                "search_read",
                domain=[
                    ["model", "=", item.target_model],
                    ["res_id", "=", record_id],
                    ["body", "ilike", marker],
                ],
                fields=["id"],
                order="id asc",
                limit=1,
            )
            if isinstance(existing, list) and existing:
                found_id = existing[0].get("id")
                if isinstance(found_id, int) and not isinstance(found_id, bool) and found_id > 0:
                    return f"odoo_msg:{found_id}"

        escaped_body = html.escape(item.note_body_md, quote=True).replace("\n", "<br/>")
        safe_html_body = f"<p>{escaped_body}</p><p><small>{html.escape(marker)}</small></p>"

        res = self._client.call_model(
            item.target_model,
            "message_post",
            positional_args=[[record_id]],
            body=safe_html_body,
            message_type="comment",
            subtype_xmlid="mail.mt_note",
            partner_ids=[],
            context={
                "mail_create_nosubscribe": True,
                "mail_post_autofollow": False,
            },
        )

        msg_id: Any = res
        if isinstance(res, list) and len(res) == 1:
            msg_id = res[0]
        if isinstance(msg_id, bool) or not isinstance(msg_id, int) or msg_id <= 0:
            raise OdooRpcError(f"Invalid message_post return value: {res!r}")
        return f"odoo_msg:{msg_id}"
