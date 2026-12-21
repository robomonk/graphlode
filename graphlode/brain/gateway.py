"""Cryptographic `/route` verification tokens and Company Brain gateway primitives.

Provides domain-separated HMAC-SHA256 route tokens (`issue_route_token`, `verify_route_token`)
binding `(tenant_id, route_kind, process_id, recommended_target, subject_ref,
policy_fingerprint_sha256, exp_epoch)` so governed stage/queue/approver handoffs cannot be
forged, replayed across tenants, or reused after a Screen D policy change.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from graphlode.brain.models import (
    compute_policy_fingerprint,
    is_valid_sha256_hex,
    validate_route_kind,
    validate_rule_or_process_id,
)
from graphlode.db.tx import read_env_or_file, tenant_transaction, validate_access_scopes
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.outbox import validate_tenant_slug

_ROUTE_TOKEN_KDF_DOMAIN: Final[bytes] = b"graphlode-route-token-v1"
_ROUTE_TOKEN_PREFIX: Final[str] = "glrt1"
_ROUTE_TOKEN_VERSION: Final[int] = 1
_MAX_ROUTE_TOKEN_TTL_SECONDS: Final[int] = 86_400
_MAX_CLAIM_FIELD_CHARS: Final[int] = 256
_B64URL_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_-]+$")
_EXPECTED_PAYLOAD_KEYS: Final[frozenset[str]] = frozenset(
    {"v", "tid", "rk", "pid", "tgt", "sub", "fp", "exp"}
)
_EPHEMERAL_PROCESS_SECRET: Final[bytes] = secrets.token_bytes(32)


@dataclass(frozen=True, slots=True)
class VerifiedRouteTokenClaims:
    """Verified cryptographic claims extracted from a `/rpc/v1/brain/route` HMAC token."""

    tenant_id: str
    route_kind: str
    process_id: str
    recommended_target: str
    subject_ref: str
    policy_fingerprint_sha256: str
    exp_epoch: int


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    rem = len(encoded) % 4
    if rem == 1:
        raise ValueError("Malformed base64url length in route token")
    padded = encoded + ("=" * ((4 - rem) % 4))
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _validate_claim_text(value: str, *, field_name: str, allow_empty: bool) -> str:
    cleaned = value.strip()
    if not allow_empty and not cleaned:
        raise ValueError(f"{field_name} must be non-empty")
    if len(cleaned) > _MAX_CLAIM_FIELD_CHARS:
        raise ValueError(f"{field_name} exceeds {_MAX_CLAIM_FIELD_CHARS} characters")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(f"{field_name} must not contain control characters")
    return cleaned


def _derive_route_token_subkey(secret: bytes | None) -> bytes:
    if secret is not None:
        raw_secret = bytes(secret)
        if not raw_secret:
            raise ValueError("Route token secret must be non-empty")
    else:
        configured = (
            read_env_or_file("GRAPHLODE_INTERNAL_RPC_TOKEN", "")
            or read_env_or_file("GRAPHLODE_WORKBENCH_SECRET", "")
            or read_env_or_file("GRAPHLODE_WORKBENCH_SESSION_SECRET", "")
        )
        raw_secret = configured.encode("utf-8") if configured else _EPHEMERAL_PROCESS_SECRET
    return hmac.new(raw_secret, _ROUTE_TOKEN_KDF_DOMAIN, hashlib.sha256).digest()


def issue_route_token(
    *,
    tenant_id: str,
    route_kind: str,
    process_id: str,
    recommended_target: str,
    subject_ref: str,
    policy_fingerprint_sha256: str,
    secret: bytes | None = None,
    ttl_seconds: int = 900,
) -> tuple[str, datetime]:
    """Mint a domain-separated HMAC-SHA256 `/route` token and its UTC expiry timestamp."""
    tid = validate_tenant_slug(tenant_id)
    rk = validate_route_kind(route_kind)
    pid = validate_rule_or_process_id(process_id)
    target = _validate_claim_text(
        recommended_target,
        field_name="recommended_target",
        allow_empty=False,
    )
    subj = _validate_claim_text(subject_ref, field_name="subject_ref", allow_empty=True)
    fp = policy_fingerprint_sha256.strip()
    if not is_valid_sha256_hex(fp):
        raise ValueError("policy_fingerprint_sha256 must be a 64-character lowercase hex SHA-256")
    if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int):
        raise ValueError("ttl_seconds must be an integer")
    if ttl_seconds < -_MAX_ROUTE_TOKEN_TTL_SECONDS or ttl_seconds > _MAX_ROUTE_TOKEN_TTL_SECONDS:
        raise ValueError(
            f"ttl_seconds must be within [-{_MAX_ROUTE_TOKEN_TTL_SECONDS}, "
            f"{_MAX_ROUTE_TOKEN_TTL_SECONDS}]"
        )

    exp_epoch = int(time.time()) + ttl_seconds
    payload_obj: dict[str, Any] = {
        "exp": exp_epoch,
        "fp": fp,
        "pid": pid,
        "rk": rk,
        "sub": subj,
        "tgt": target,
        "tid": tid,
        "v": _ROUTE_TOKEN_VERSION,
    }
    payload_bytes = json.dumps(
        payload_obj,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)
    signing_input = f"{_ROUTE_TOKEN_PREFIX}.{payload_b64}".encode("ascii")
    subkey = _derive_route_token_subkey(secret)
    sig_b64 = _b64url_encode(hmac.new(subkey, signing_input, hashlib.sha256).digest())
    return f"{_ROUTE_TOKEN_PREFIX}.{payload_b64}.{sig_b64}", datetime.fromtimestamp(
        exp_epoch, tz=UTC
    )


def verify_route_token(
    token: str,
    *,
    tenant_id: str,
    policy_fingerprint_sha256: str | None = None,
    secret: bytes | None = None,
    now_epoch: int | None = None,
) -> VerifiedRouteTokenClaims:
    """Verify a `/route` HMAC token in constant time and validate tenant, expiry, and policy FP."""
    if not isinstance(token, str):
        raise ValueError("Route token must be a string")
    expected_tid = validate_tenant_slug(tenant_id)
    expected_fp: str | None = None
    if policy_fingerprint_sha256 is not None:
        cleaned_fp = policy_fingerprint_sha256.strip()
        if not is_valid_sha256_hex(cleaned_fp):
            raise ValueError(
                "policy_fingerprint_sha256 must be a 64-character lowercase hex SHA-256"
            )
        expected_fp = cleaned_fp

    if now_epoch is None:
        effective_now = int(time.time())
    else:
        if isinstance(now_epoch, bool) or not isinstance(now_epoch, int):
            raise ValueError("now_epoch must be an integer")
        effective_now = now_epoch

    cleaned_tok = token.strip()
    if len(cleaned_tok) > 4096 or not cleaned_tok.isascii():
        raise ValueError("Malformed route token")
    parts = cleaned_tok.split(".")
    if len(parts) != 3:
        raise ValueError("Malformed route token structure")
    prefix, payload_b64, supplied_sig_b64 = parts
    if prefix != _ROUTE_TOKEN_PREFIX:
        raise ValueError("Unsupported route token version prefix")
    if not payload_b64 or not _B64URL_RE.fullmatch(payload_b64):
        raise ValueError("Malformed route token payload encoding")
    if not supplied_sig_b64 or not _B64URL_RE.fullmatch(supplied_sig_b64):
        raise ValueError("Malformed route token signature encoding")

    subkey = _derive_route_token_subkey(secret)
    signing_input = f"{_ROUTE_TOKEN_PREFIX}.{payload_b64}".encode("ascii")
    expected_sig_b64 = _b64url_encode(hmac.new(subkey, signing_input, hashlib.sha256).digest())
    if not hmac.compare_digest(
        expected_sig_b64.encode("ascii"),
        supplied_sig_b64.encode("ascii"),
    ):
        raise ValueError("Invalid route token HMAC signature")

    raw_payload = _b64url_decode(payload_b64)
    try:
        decoded: Any = json.loads(raw_payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Malformed route token JSON claims") from exc

    if not isinstance(decoded, dict) or set(decoded.keys()) != _EXPECTED_PAYLOAD_KEYS:
        raise ValueError("Malformed route token claims keyset")
    if decoded.get("v") != _ROUTE_TOKEN_VERSION or isinstance(decoded.get("v"), bool):
        raise ValueError("Unsupported route token claims version")

    exp_raw = decoded.get("exp")
    if isinstance(exp_raw, bool) or not isinstance(exp_raw, int):
        raise ValueError("Malformed route token exp claim")
    if not all(isinstance(decoded.get(k), str) for k in ("tid", "rk", "pid", "tgt", "sub", "fp")):
        raise ValueError("Malformed route token string claims")

    claim_tid = validate_tenant_slug(str(decoded["tid"]))
    claim_rk = validate_route_kind(str(decoded["rk"]))
    claim_pid = validate_rule_or_process_id(str(decoded["pid"]))
    claim_tgt = _validate_claim_text(
        str(decoded["tgt"]),
        field_name="recommended_target",
        allow_empty=False,
    )
    claim_sub = _validate_claim_text(
        str(decoded["sub"]),
        field_name="subject_ref",
        allow_empty=True,
    )
    claim_fp = str(decoded["fp"]).strip()
    if not is_valid_sha256_hex(claim_fp):
        raise ValueError("Malformed route token policy_fingerprint_sha256 claim")

    if not hmac.compare_digest(claim_tid.encode("utf-8"), expected_tid.encode("utf-8")):
        raise ValueError(
            f"Route token tenant_id mismatch: token belongs to {claim_tid!r}, "
            f"expected {expected_tid!r}"
        )
    if effective_now > exp_raw:
        raise ValueError("Route token has expired")
    if expected_fp is not None and not hmac.compare_digest(
        claim_fp.encode("ascii"),
        expected_fp.encode("ascii"),
    ):
        raise ValueError("Route token policy_fingerprint_sha256 does not match active policy")

    return VerifiedRouteTokenClaims(
        tenant_id=claim_tid,
        route_kind=claim_rk,
        process_id=claim_pid,
        recommended_target=claim_tgt,
        subject_ref=claim_sub,
        policy_fingerprint_sha256=claim_fp,
        exp_epoch=exp_raw,
    )


def compute_tenant_policy_fingerprint(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    access_scopes: Sequence[str] = ("org:default",),
    include_draft: bool = False,
) -> str:
    """Compute canonical SHA-256 fingerprint over active tenant rules in `mined_rules`."""
    tid = validate_tenant_slug(tenant_id)
    scopes = validate_access_scopes(access_scopes)
    with tenant_transaction(pool, tid, read_only=True, access_scopes=scopes) as (_, cur):
        cur.execute(
            """
            SELECT rule_id, rule_kind, rule_tag, severity, ast_predicate
              FROM graphlode_brain.mined_rules
             WHERE tenant_id = %s
               AND (status = 'CUSTOMER_APPROVED' OR (%s::BOOLEAN AND status = 'DRAFT'))
             ORDER BY rule_id ASC;
            """,
            (tid, include_draft),
        )
        rows = [(str(r[0]), str(r[1]), str(r[2]), str(r[3]), r[4]) for r in cur.fetchall()]
    return compute_policy_fingerprint(rows)


__all__ = [
    "VerifiedRouteTokenClaims",
    "compute_tenant_policy_fingerprint",
    "issue_route_token",
    "verify_route_token",
]
