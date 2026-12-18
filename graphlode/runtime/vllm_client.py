"""Stdlib-only SSRF-pinned HTTP/HTTPS and lstat-validated AF_UNIX vLLM chat & embedding clients."""

from __future__ import annotations

import concurrent.futures
import http.client
import ipaddress
import json
import math
import os
import re
import socket
import ssl
import stat
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from graphlode.adapters.embeddings import EmbeddingTransportError
from graphlode.adapters.odoo_rpc import (
    OdooOriginSecurityError,
    PinnedHTTPConnection,
    PinnedHTTPSConnection,
    assert_ip_permitted,
    normalize_origin_string,
    read_bounded_http_response,
)
from graphlode.db.tx import read_env_or_file

_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", flags=re.DOTALL | re.IGNORECASE)
_MAX_SUN_PATH_BYTES = 108
_DNS_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=4,
    thread_name_prefix="graphlode-vllm-dns",
)
_DNS_SEM = threading.BoundedSemaphore(4)


class VllmOriginSecurityError(Exception):
    """Raised when a vLLM origin, resolved IP, redirect, or UDS path violates security policy."""


class VllmTransportError(EmbeddingTransportError):
    """Raised when a vLLM HTTP/UDS request times out, fails I/O, or returns invalid payloads."""


@dataclass(frozen=True)
class VllmConfig:
    """Immutable connection and SSRF/UDS policy configuration for Node 2 / local UDS vLLM."""

    base_url: str | None = None
    uds_path: Path | None = None
    allowed_origins: frozenset[str] = frozenset()
    allowed_uds_root: Path = Path("/var/lib/graphlode")
    api_key: str | None = None
    chat_model: str = "Qwen/Qwen2.5-14B-Instruct-AWQ"
    embed_model: str = "bge-m3"
    ca_bundle_path: Path | None = None
    chat_timeout_sec: float = 8.0
    embed_timeout_sec: float = 2.0
    max_response_bytes: int = 4 * 1024 * 1024

    @classmethod
    def from_env(cls, *, runtime_dir: Path | None = None) -> VllmConfig | None:
        raw_uds = os.environ.get("GRAPHLODE_VLLM_UDS", "").strip()
        raw_base = os.environ.get("GRAPHLODE_VLLM_BASE_URL", "").strip()
        if not raw_uds and not raw_base:
            return None

        raw_allowed = os.environ.get("GRAPHLODE_VLLM_ALLOWED_ORIGINS", "")
        allowed = frozenset(part.strip() for part in raw_allowed.split(",") if part.strip())
        raw_key = read_env_or_file("GRAPHLODE_VLLM_API_KEY", "") or None
        chat_mod = (
            os.environ.get("GRAPHLODE_VLLM_CHAT_MODEL", "").strip()
            or "Qwen/Qwen2.5-14B-Instruct-AWQ"
        )
        emb_mod = os.environ.get("GRAPHLODE_VLLM_EMBED_MODEL", "").strip() or "bge-m3"
        raw_ca = os.environ.get("GRAPHLODE_VLLM_CA_BUNDLE", "").strip()
        ca_path = Path(raw_ca) if raw_ca else None
        uds_root = (
            runtime_dir
            if runtime_dir is not None
            else Path(os.environ.get("GRAPHLODE_RUNTIME_DIR", "/var/lib/graphlode"))
        )
        return cls(
            base_url=raw_base or None,
            uds_path=Path(raw_uds) if raw_uds else None,
            allowed_origins=allowed,
            allowed_uds_root=uds_root,
            api_key=raw_key,
            chat_model=chat_mod,
            embed_model=emb_mod,
            ca_bundle_path=ca_path,
        )


def _reject_nonfinite_json_constant(token: str) -> Any:
    raise VllmTransportError(f"Non-finite JSON constant {token!r} rejected in vLLM response")


def _validate_uds_lexical(uds_path: Path, *, allowed_uds_root: Path) -> None:
    if not uds_path.is_absolute():
        raise VllmOriginSecurityError(f"UDS path {str(uds_path)!r} must be absolute")
    if ".." in uds_path.parts:
        raise VllmOriginSecurityError("Parent directory traversal prohibited in UDS path")
    if uds_path.name == "sandbox.sock":
        raise VllmOriginSecurityError("UDS leaf 'sandbox.sock' is reserved and prohibited")
    if len(os.fsencode(str(uds_path))) >= _MAX_SUN_PATH_BYTES:
        raise VllmOriginSecurityError(
            f"UDS sun_path {str(uds_path)!r} exceeds <108-byte AF_UNIX limit"
        )
    if os.path.islink(allowed_uds_root):
        raise VllmOriginSecurityError("allowed_uds_root must not be a symlink")

    abs_root = Path(os.path.abspath(allowed_uds_root))
    abs_target = Path(os.path.abspath(uds_path))
    try:
        rel = abs_target.relative_to(abs_root)
    except ValueError as exc:
        raise VllmOriginSecurityError(
            f"UDS socket {str(uds_path)!r} lies outside allowed_uds_root {str(allowed_uds_root)!r}"
        ) from exc
    if not rel.parts:
        raise VllmOriginSecurityError("UDS target cannot be allowed_uds_root directory itself")


def _validate_uds_lstat_target(uds_path: Path, *, allowed_uds_root: Path) -> str:
    _validate_uds_lexical(uds_path, allowed_uds_root=allowed_uds_root)
    try:
        resolved_root = allowed_uds_root.resolve(strict=True)
    except OSError as exc:
        raise VllmOriginSecurityError(
            f"allowed_uds_root {str(allowed_uds_root)!r} does not exist: {exc}"
        ) from exc

    abs_root = Path(os.path.abspath(allowed_uds_root))
    abs_target = Path(os.path.abspath(uds_path))
    rel_parts = abs_target.relative_to(abs_root).parts

    cur = resolved_root
    for idx, part in enumerate(rel_parts):
        cur = cur / part
        try:
            st = os.lstat(cur)
        except OSError as exc:
            raise VllmOriginSecurityError(
                f"UDS path component {str(cur)!r} inaccessible: {exc}"
            ) from exc
        if stat.S_ISLNK(st.st_mode):
            raise VllmOriginSecurityError(f"Symlink prohibited in UDS path: {str(cur)!r}")
        if idx == len(rel_parts) - 1:
            if not stat.S_ISSOCK(st.st_mode):
                raise VllmOriginSecurityError(f"UDS target {str(cur)!r} is not an AF_UNIX socket")
        elif not stat.S_ISDIR(st.st_mode):
            raise VllmOriginSecurityError(f"UDS ancestor {str(cur)!r} is not a directory")

    target_str = str(cur)
    if len(os.fsencode(target_str)) >= _MAX_SUN_PATH_BYTES:
        raise VllmOriginSecurityError("Resolved UDS sun_path exceeds <108-byte AF_UNIX limit")
    return target_str


class SafeUnixHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection over AF_UNIX enforcing <108-byte sun_path, sandbox.sock block, and lstat."""

    def __init__(self, uds_path: Path, *, allowed_uds_root: Path, timeout: float) -> None:
        super().__init__("localhost", 80, timeout=timeout)
        _validate_uds_lexical(uds_path, allowed_uds_root=allowed_uds_root)
        self._uds_path = uds_path
        self._allowed_uds_root = allowed_uds_root

    def connect(self) -> None:
        target_str = _validate_uds_lstat_target(
            self._uds_path,
            allowed_uds_root=self._allowed_uds_root,
        )
        raw_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            if self.timeout is not None:
                raw_sock.settimeout(float(self.timeout))
            raw_sock.connect(target_str)
            self.sock = raw_sock
        except OSError as exc:
            raw_sock.close()
            raise VllmTransportError(f"vLLM AF_UNIX connect failed: {exc}") from exc
        except BaseException:
            raw_sock.close()
            raise


class _VllmHttpTransport:
    """Shared SSRF-pinned TCP and lstat-verified AF_UNIX JSON POST helper with monotonic budgets."""

    def __init__(
        self,
        config: VllmConfig,
        *,
        ssl_context: ssl.SSLContext | None = None,
        addrinfo_resolver: Callable[..., list[Any]] = socket.getaddrinfo,
    ) -> None:
        if config.max_response_bytes < 64:
            raise ValueError("max_response_bytes must be >= 64")
        self._config = config
        self._resolver = addrinfo_resolver
        self._use_uds = config.uds_path is not None
        self._scheme = "http"
        self._host = "localhost"
        self._port = 80
        self._literal_ip: str | None = None
        self._ssl_context: ssl.SSLContext | None = None

        if self._use_uds:
            assert config.uds_path is not None
            _validate_uds_lexical(config.uds_path, allowed_uds_root=config.allowed_uds_root)
        else:
            if not config.base_url:
                raise VllmOriginSecurityError(
                    "Either VllmConfig.uds_path or VllmConfig.base_url must be configured"
                )
            try:
                scheme, host, port, canonical = normalize_origin_string(config.base_url)
                normalized_allowlist: set[str] = set()
                for entry in config.allowed_origins:
                    if not entry.strip():
                        continue
                    _, _, _, norm_entry = normalize_origin_string(entry)
                    normalized_allowlist.add(norm_entry)
            except OdooOriginSecurityError as exc:
                raise VllmOriginSecurityError(str(exc)) from exc

            if canonical not in normalized_allowlist:
                raise VllmOriginSecurityError(
                    f"vLLM origin {canonical!r} is not in allowed_origins"
                )

            is_loopback_host = host.lower() in ("localhost", "127.0.0.1", "::1")
            if (
                scheme == "http"
                and not is_loopback_host
                and os.environ.get("GRAPHLODE_ALLOW_INSECURE_HTTP", "0").strip().lower()
                not in ("1", "true", "yes")
            ):
                raise VllmOriginSecurityError(
                    f"Cleartext http:// is prohibited for non-loopback vLLM origin {canonical!r}; "
                    "use https:// or explicitly set GRAPHLODE_ALLOW_INSECURE_HTTP=1."
                )

            self._scheme = scheme
            self._host = host
            self._port = port
            self._dns_cache_lock = threading.Lock()
            self._dns_cache: tuple[str, float] | None = None
            self._is_default_resolver = addrinfo_resolver is socket.getaddrinfo

            clean_host = host.split("%", 1)[0]
            try:
                ipaddress.ip_address(clean_host)
            except ValueError:
                self._literal_ip = None
            else:
                try:
                    self._literal_ip = assert_ip_permitted(clean_host, host=host)
                except OdooOriginSecurityError as exc:
                    raise VllmOriginSecurityError(str(exc)) from exc

            if ssl_context is not None:
                self._ssl_context = ssl_context
            elif scheme == "https":
                cafile = str(config.ca_bundle_path) if config.ca_bundle_path is not None else None
                ctx = ssl.create_default_context(cafile=cafile)
                ctx.minimum_version = ssl.TLSVersion.TLSv1_2
                self._ssl_context = ctx

    @property
    def config(self) -> VllmConfig:
        return self._config

    def _resolve_pinned_ip(self, *, deadline: float, effective_timeout: float) -> str:
        if self._literal_ip is not None:
            return self._literal_ip

        now_mono = time.monotonic()
        if self._is_default_resolver:
            with self._dns_cache_lock:
                if self._dns_cache is not None and self._dns_cache[1] > now_mono:
                    return self._dns_cache[0]

        remaining = deadline - now_mono
        if remaining <= 0.0:
            raise VllmTransportError("vLLM deadline expired prior to DNS lookup")

        if effective_timeout <= 0.1:
            if not _DNS_SEM.acquire(blocking=False):
                raise VllmTransportError(
                    f"vLLM bounded DNS pool saturated for {self._host!r}; shedding request"
                )
            fut = _DNS_EXECUTOR.submit(
                self._resolver, self._host, self._port, 0, socket.SOCK_STREAM
            )
            fut.add_done_callback(lambda _f: _DNS_SEM.release())
            try:
                infos = fut.result(timeout=max(0.001, remaining))
            except concurrent.futures.TimeoutError as exc:
                raise VllmTransportError(
                    f"vLLM DNS lookup exceeded {effective_timeout:.3f}s deadline for {self._host!r}"
                ) from exc
            except OSError as exc:
                raise VllmTransportError(
                    f"vLLM DNS lookup failed for {self._host!r}: {exc}"
                ) from exc
        else:
            try:
                infos = self._resolver(self._host, self._port, 0, socket.SOCK_STREAM)
            except OSError as exc:
                raise VllmTransportError(
                    f"vLLM DNS lookup failed for {self._host!r}: {exc}"
                ) from exc

        if not infos:
            raise VllmOriginSecurityError(f"No DNS records returned for {self._host!r}")

        validated_ips: list[str] = []
        for info in infos:
            sockaddr = info[4]
            ip_str = str(sockaddr[0])
            try:
                validated_ips.append(assert_ip_permitted(ip_str, host=self._host))
            except OdooOriginSecurityError as exc:
                raise VllmOriginSecurityError(str(exc)) from exc
        pinned = validated_ips[0]
        if self._is_default_resolver:
            with self._dns_cache_lock:
                self._dns_cache = (pinned, time.monotonic() + 30.0)
        return pinned

    def post_json(
        self,
        path: str,
        payload: Mapping[str, Any],
        *,
        timeout_sec: float,
    ) -> dict[str, Any]:
        if timeout_sec <= 0.0:
            raise VllmTransportError("timeout_sec must be > 0")
        deadline = time.monotonic() + timeout_sec
        body_bytes = json.dumps(payload).encode("utf-8")
        headers: dict[str, str] = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        }
        if self._config.api_key:
            headers["Authorization"] = f"Bearer {self._config.api_key}"

        conn: http.client.HTTPConnection
        if self._use_uds:
            assert self._config.uds_path is not None
            rem_connect = deadline - time.monotonic()
            if rem_connect <= 0.0:
                raise VllmTransportError("vLLM deadline expired before UDS connect")
            conn = SafeUnixHTTPConnection(
                self._config.uds_path,
                allowed_uds_root=self._config.allowed_uds_root,
                timeout=max(0.001, rem_connect),
            )
        else:
            pinned_ip = self._resolve_pinned_ip(
                deadline=deadline,
                effective_timeout=timeout_sec,
            )
            rem_connect = deadline - time.monotonic()
            if rem_connect <= 0.0:
                raise VllmTransportError("vLLM deadline expired before TCP connect")
            if self._scheme == "https":
                assert self._ssl_context is not None
                conn = PinnedHTTPSConnection(
                    self._host,
                    self._port,
                    pinned_ip=pinned_ip,
                    timeout=max(0.001, rem_connect),
                    ssl_context=self._ssl_context,
                )
            else:
                conn = PinnedHTTPConnection(
                    self._host,
                    self._port,
                    pinned_ip=pinned_ip,
                    timeout=max(0.001, rem_connect),
                )

        try:
            conn.request("POST", path, body=body_bytes, headers=headers)
            if conn.sock is not None:
                rem_resp = deadline - time.monotonic()
                if rem_resp <= 0.0:
                    raise VllmTransportError("vLLM deadline expired awaiting HTTP response")
                conn.sock.settimeout(max(0.001, rem_resp))

            resp = conn.getresponse()
            if 300 <= resp.status < 400:
                raise VllmOriginSecurityError(
                    f"Automatic HTTP redirect blocked on vLLM endpoint (status={resp.status})"
                )

            if conn.sock is not None:
                rem_body = deadline - time.monotonic()
                if rem_body <= 0.0:
                    raise VllmTransportError("vLLM deadline expired reading HTTP body")
                conn.sock.settimeout(max(0.001, rem_body))

            raw_resp = read_bounded_http_response(
                resp,
                max_response_bytes=self._config.max_response_bytes,
                error_cls=VllmTransportError,
            )
            if time.monotonic() > deadline:
                raise VllmTransportError("vLLM response exceeded monotonic deadline")

            if resp.status >= 400:
                snippet = raw_resp[:300].decode("utf-8", errors="replace")
                raise VllmTransportError(f"vLLM HTTP {resp.status}: {snippet}")
        except (VllmOriginSecurityError, VllmTransportError):
            raise
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            raise VllmTransportError(f"vLLM transport error: {exc}") from exc
        finally:
            conn.close()

        try:
            decoded = json.loads(
                raw_resp.decode("utf-8"),
                parse_constant=_reject_nonfinite_json_constant,
            )
        except VllmTransportError:
            raise
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise VllmTransportError("Malformed JSON envelope from vLLM") from exc

        if not isinstance(decoded, dict):
            raise VllmTransportError("Expected top-level JSON object from vLLM")
        return decoded


class VllmInferenceClient:
    """OpenAI-compatible /v1/chat/completions JSON client over SSRF-pinned HTTP/HTTPS or UDS."""

    def __init__(
        self,
        config: VllmConfig,
        *,
        ssl_context: ssl.SSLContext | None = None,
        addrinfo_resolver: Callable[..., list[Any]] = socket.getaddrinfo,
    ) -> None:
        self._transport = _VllmHttpTransport(
            config,
            ssl_context=ssl_context,
            addrinfo_resolver=addrinfo_resolver,
        )

    @property
    def config(self) -> VllmConfig:
        return self._transport.config

    def chat_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 1024,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        eff_timeout = timeout_sec if timeout_sec is not None else self.config.chat_timeout_sec
        payload: dict[str, Any] = {
            "model": self.config.chat_model,
            "temperature": 0.0,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        envelope = self._transport.post_json(
            "/v1/chat/completions",
            payload,
            timeout_sec=eff_timeout,
        )
        choices = envelope.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
            raise VllmTransportError("Missing choices[0] in vLLM /v1/chat/completions response")
        msg = choices[0].get("message")
        if not isinstance(msg, Mapping) or not isinstance(msg.get("content"), str):
            raise VllmTransportError("Missing choices[0].message.content string in vLLM response")

        content_str = msg["content"].strip()
        fence_match = _JSON_FENCE_RE.match(content_str)
        if fence_match is not None:
            content_str = fence_match.group(1).strip()

        try:
            parsed = json.loads(content_str, parse_constant=_reject_nonfinite_json_constant)
        except VllmTransportError:
            raise
        except json.JSONDecodeError as exc:
            raise VllmTransportError(f"vLLM content is not valid JSON: {exc}") from exc

        if not isinstance(parsed, dict):
            raise VllmTransportError("vLLM chat_json output must be a JSON object")
        return parsed


class VllmEmbeddingProvider:
    """OpenAI-compatible /v1/embeddings 1024-dim client over SSRF-pinned HTTP/HTTPS or UDS."""

    def __init__(
        self,
        config: VllmConfig,
        *,
        ssl_context: ssl.SSLContext | None = None,
        addrinfo_resolver: Callable[..., list[Any]] = socket.getaddrinfo,
    ) -> None:
        self._transport = _VllmHttpTransport(
            config,
            ssl_context=ssl_context,
            addrinfo_resolver=addrinfo_resolver,
        )

    @property
    def config(self) -> VllmConfig:
        return self._transport.config

    @property
    def dimension(self) -> int:
        return 1024

    @property
    def model_id(self) -> str:
        return self.config.embed_model

    def embed_texts(
        self,
        texts: Sequence[str],
        *,
        timeout_sec: float | None = None,
    ) -> list[list[float]]:
        if not texts:
            return []
        eff_timeout = timeout_sec if timeout_sec is not None else self.config.embed_timeout_sec
        payload: dict[str, Any] = {
            "model": self.config.embed_model,
            "input": list(texts),
        }
        envelope = self._transport.post_json(
            "/v1/embeddings",
            payload,
            timeout_sec=eff_timeout,
        )
        raw_data = envelope.get("data")
        if not isinstance(raw_data, list) or len(raw_data) != len(texts):
            got = len(raw_data) if isinstance(raw_data, list) else "non-list"
            raise VllmTransportError(
                f"vLLM /v1/embeddings returned {got} items for {len(texts)} inputs"
            )

        indexed_items: list[tuple[int, Sequence[Any]]] = []
        for pos, item in enumerate(raw_data):
            if not isinstance(item, Mapping):
                raise VllmTransportError("Malformed item in vLLM /v1/embeddings data list")
            raw_idx = item.get("index", pos)
            if isinstance(raw_idx, bool) or not isinstance(raw_idx, int):
                raise VllmTransportError("Invalid embedding index in vLLM response")
            raw_vec = item.get("embedding")
            if not isinstance(raw_vec, list) or len(raw_vec) != 1024:
                got_dim = len(raw_vec) if isinstance(raw_vec, list) else "non-list"
                raise VllmTransportError(f"Expected 1024-dim embedding vector, got {got_dim}")
            indexed_items.append((raw_idx, raw_vec))

        indexed_items.sort(key=lambda pair: pair[0])
        if [pair[0] for pair in indexed_items] != list(range(len(texts))):
            raise VllmTransportError("Non-contiguous embedding indices in vLLM response")

        normalized: list[list[float]] = []
        for _, raw_vec in indexed_items:
            floats: list[float] = []
            for val in raw_vec:
                if isinstance(val, bool) or not isinstance(val, (int, float)):
                    raise VllmTransportError("Non-numeric element in vLLM embedding vector")
                fval = float(val)
                if not math.isfinite(fval):
                    raise VllmTransportError("Non-finite float in vLLM embedding vector")
                floats.append(fval)

            norm_sq = sum(v * v for v in floats)
            if norm_sq <= 0.0 or not math.isfinite(norm_sq):
                normalized.append([1.0] + [0.0] * 1023)
            else:
                inv_norm = 1.0 / math.sqrt(norm_sq)
                normalized.append([round(v * inv_norm, 8) for v in floats])
        return normalized
