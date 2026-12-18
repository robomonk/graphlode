"""Seeded 10-tenant (5 ANZ + 5 GCC) / 300-ticket Planted-Oracle generator and Odoo HTTP stub."""

from __future__ import annotations

import base64
import json
import random
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from uuid import UUID

import psycopg

from graphlode.adapters.models import StudioMappingSpec
from graphlode.sandbox.models import (
    CognitiveTraceEnvelope,
    DryRunRequest,
    LedgerBucket,
    LedgerEntrySpec,
    OutboxNoteInput,
    RealizationClass,
)
from tests.adapters.test_sync_cursors_parser_and_chatter import (
    build_bilingual_test_pdf,
    to_visual_arabic_phrase,
)


@dataclass(frozen=True)
class OracleExpectation:
    """Ground-truth expectation for one synthetic work event across dual ingestion pipelines."""

    event_index: int
    tenant_base_slug: str
    external_event_ref: str
    expected_rate_tier: str
    attempt_1_error_code: str | None
    final_committed: bool
    final_bucket_hours: dict[str, Decimal]
    final_realization_values: dict[str, Decimal]
    requires_sdm_signoff_first: bool = False
    expected_waiver_applied: bool = False


@dataclass(frozen=True)
class SyntheticWorld:
    """Deterministic 10-tenant / 300-ticket MSP/MSSP synthetic world and ground-truth oracle."""

    seed: int
    tenant_base_slugs: tuple[str, ...]
    studio_mappings_by_base_slug: dict[str, list[StudioMappingSpec]]
    raw_odoo_state: dict[str, list[dict[str, Any]]]
    planted_pii_needles: frozenset[str]
    signoff_agreements: frozenset[tuple[str, str]]
    oracle_expectations: tuple[OracleExpectation, ...]

    def build_episodes_for_prefix(
        self,
        conn: psycopg.Connection[Any],
        slug_prefix: str,
    ) -> list[tuple[OracleExpectation, list[DryRunRequest]]]:
        """Build deterministic DryRunRequest episodes for either rpc_ or arc_ tenant slugs."""
        external_sys = "odoo_ext" if slug_prefix == "rpc_" else "archive_bundle"
        cleared_eng = f"{slug_prefix}eng_sim_01"
        uncleared_eng = f"{slug_prefix}eng_sim_12"
        restricted_eng = f"{slug_prefix}eng_sim_11"

        episodes: list[tuple[OracleExpectation, list[DryRunRequest]]] = []
        by_tenant: dict[str, list[OracleExpectation]] = {}
        for exp in self.oracle_expectations:
            by_tenant.setdefault(exp.tenant_base_slug, []).append(exp)

        with conn.cursor() as cur:
            for base_slug in self.tenant_base_slugs:
                tid = f"{slug_prefix}{base_slug}"
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);", (tid,)
                )
                cur.execute(
                    """
                    SELECT agreement_id, archetype, rate_card_matrix
                      FROM graphlode.agreements
                     WHERE tenant_id = %s AND external_system = %s
                     LIMIT 1;
                    """,
                    (tid, external_sys),
                )
                agr_row = cur.fetchone()
                assert agr_row is not None, f"Missing agreement for {tid}"
                agr_id: UUID = agr_row[0] if isinstance(agr_row[0], UUID) else UUID(str(agr_row[0]))
                rc_map: dict[str, Decimal] = {
                    str(k): Decimal(str(v)) for k, v in dict(agr_row[2]).items()
                }

                cur.execute(
                    """
                    SELECT external_event_ref, event_id
                      FROM graphlode.work_events
                     WHERE tenant_id = %s AND external_system = %s;
                    """,
                    (tid, external_sys),
                )
                ev_map: dict[str, UUID] = {
                    str(r[0]): (r[1] if isinstance(r[1], UUID) else UUID(str(r[1])))
                    for r in cur.fetchall()
                }

                cur.execute(
                    """
                    SELECT entity_type, canonical_payload->>'clause_code', entity_uid
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s
                       AND external_system = %s
                       AND tx_superseded_at IS NULL;
                    """,
                    (tid, external_sys),
                )
                clause_uids: dict[str, UUID] = {}
                waiver_uid: UUID | None = None
                for etype, c_code, e_uid in cur.fetchall():
                    parsed_uid = e_uid if isinstance(e_uid, UUID) else UUID(str(e_uid))
                    if etype == "contract_clause" and c_code:
                        clause_uids[str(c_code)] = parsed_uid
                    elif etype == "waiver":
                        waiver_uid = parsed_uid

                excl_uid = clause_uids["4.2"]
                rate_uid = clause_uids["3.1"]
                assert waiver_uid is not None, f"Missing active internal waiver for {tid}"

                for exp in by_tenant[base_slug]:
                    ev_id = ev_map[exp.external_event_ref]
                    ep_id = f"ep_sim_{exp.event_index:03d}"
                    attempts: list[DryRunRequest] = []

                    def _winning_legs(
                        cur_exp: OracleExpectation = exp,
                        cur_ev_id: UUID = ev_id,
                        cur_agr_id: UUID = agr_id,
                        cur_excl: UUID = excl_uid,
                        cur_rate: UUID = rate_uid,
                        cur_waiver: UUID = waiver_uid,
                        cur_rc: dict[str, Decimal] = rc_map,
                    ) -> list[LedgerEntrySpec]:
                        total_hrs = sum(cur_exp.final_bucket_hours.values(), Decimal("0.00"))
                        legs: list[LedgerEntrySpec] = [
                            LedgerEntrySpec(
                                event_id=cur_ev_id,
                                agreement_id=cur_agr_id,
                                engineer_id=cleared_eng,
                                bucket="ENGINEER_CAPACITY_SOURCE",
                                credit_hours=total_hrs,
                            )
                        ]
                        for b_name, hrs in sorted(cur_exp.final_bucket_hours.items()):
                            typed_b: LedgerBucket = b_name  # type: ignore[assignment]
                            r_cls: RealizationClass | None = None
                            econ = Decimal("0.00")
                            prov: UUID | None = None
                            if b_name == "VARIATION_DRAFT_OR_APPROVED":
                                if "HARD_EXTERNAL_CASH" in cur_exp.final_realization_values:
                                    r_cls = "HARD_EXTERNAL_CASH"
                                    econ = cur_exp.final_realization_values["HARD_EXTERNAL_CASH"]
                                else:
                                    r_cls = "INTERCEPTED_SALARIED_HOURS"
                                    econ = cur_exp.final_realization_values[
                                        "INTERCEPTED_SALARIED_HOURS"
                                    ]
                                prov = cur_excl if cur_excl else cur_rate
                            elif b_name == "QBR_GOODWILL_LEDGER":
                                r_cls = "QBR_GOODWILL_MEMO"
                                econ = cur_exp.final_realization_values["QBR_GOODWILL_MEMO"]
                                prov = cur_waiver if cur_exp.expected_waiver_applied else cur_excl
                            legs.append(
                                LedgerEntrySpec(
                                    event_id=cur_ev_id,
                                    agreement_id=cur_agr_id,
                                    engineer_id=cleared_eng,
                                    bucket=typed_b,
                                    realization_class=r_cls,
                                    debit_hours=hrs,
                                    economic_value=econ,
                                    provenance_entity_uid=prov,
                                )
                            )
                        _ = cur_rc
                        return legs

                    win_legs = _winning_legs()
                    err_code = exp.attempt_1_error_code

                    if err_code == "GL001":
                        bad_legs = [
                            win_legs[0],
                            win_legs[1].model_copy(
                                update={"debit_hours": win_legs[1].debit_hours + Decimal("0.50")}
                            ),
                        ]
                        attempts.append(
                            DryRunRequest(
                                tenant_id=tid,
                                episode_id=ep_id,
                                attempt_index=0,
                                commit=True,
                                ledger_entries=bad_legs,
                                cognitive_trace=CognitiveTraceEnvelope(
                                    error_analysis="Debit/credit mismatch",
                                    backtrack_decision="Balance sink debit to source credit",
                                ),
                            )
                        )
                        attempts.append(
                            DryRunRequest(
                                tenant_id=tid,
                                episode_id=ep_id,
                                attempt_index=1,
                                commit=True,
                                ledger_entries=win_legs,
                                cognitive_trace=CognitiveTraceEnvelope(verify_verdict="SUCCESS"),
                            )
                        )
                    elif err_code == "GL002":
                        unsigned_legs = [
                            LedgerEntrySpec(
                                event_id=ev_id,
                                agreement_id=agr_id,
                                engineer_id=cleared_eng,
                                bucket="ENGINEER_CAPACITY_SOURCE",
                                credit_hours=Decimal("2.00"),
                            ),
                            LedgerEntrySpec(
                                event_id=ev_id,
                                agreement_id=agr_id,
                                engineer_id=cleared_eng,
                                bucket="VARIATION_DRAFT_OR_APPROVED",
                                realization_class="HARD_EXTERNAL_CASH",
                                debit_hours=Decimal("2.00"),
                                economic_value=Decimal("440.00"),
                                provenance_entity_uid=excl_uid,
                            ),
                        ]
                        attempts.append(
                            DryRunRequest(
                                tenant_id=tid,
                                episode_id=ep_id,
                                attempt_index=0,
                                commit=True,
                                ledger_entries=unsigned_legs,
                                cognitive_trace=CognitiveTraceEnvelope(
                                    error_analysis="Agreement ruleset_status is DRAFT_UNVERIFIED",
                                    backtrack_decision="Route to COVERED_AYCE_DELIVERY pre-signoff",
                                ),
                            )
                        )
                        attempts.append(
                            DryRunRequest(
                                tenant_id=tid,
                                episode_id=ep_id,
                                attempt_index=1,
                                commit=True,
                                ledger_entries=win_legs,
                                cognitive_trace=CognitiveTraceEnvelope(verify_verdict="SUCCESS"),
                            )
                        )
                    elif err_code == "GL003":
                        bad_eng = (
                            restricted_eng
                            if base_slug in {"tenant_anz_03", "tenant_gcc_05"}
                            else uncleared_eng
                        )
                        bad_legs = [
                            leg.model_copy(update={"engineer_id": bad_eng}) for leg in win_legs
                        ]
                        attempts.append(
                            DryRunRequest(
                                tenant_id=tid,
                                episode_id=ep_id,
                                attempt_index=0,
                                commit=True,
                                ledger_entries=bad_legs,
                                cognitive_trace=CognitiveTraceEnvelope(
                                    error_analysis="Engineer clearance or allowlist mismatch",
                                    backtrack_decision="Reassign to cleared engineer eng_sim_01",
                                ),
                            )
                        )
                        attempts.append(
                            DryRunRequest(
                                tenant_id=tid,
                                episode_id=ep_id,
                                attempt_index=1,
                                commit=True,
                                ledger_entries=win_legs,
                                cognitive_trace=CognitiveTraceEnvelope(verify_verdict="SUCCESS"),
                            )
                        )
                    elif err_code == "GL004":
                        expired_legs = [
                            LedgerEntrySpec(
                                event_id=ev_id,
                                agreement_id=agr_id,
                                engineer_id=cleared_eng,
                                bucket="ENGINEER_CAPACITY_SOURCE",
                                credit_hours=Decimal("2.00"),
                            ),
                            LedgerEntrySpec(
                                event_id=ev_id,
                                agreement_id=agr_id,
                                engineer_id=cleared_eng,
                                bucket="QBR_GOODWILL_LEDGER",
                                realization_class="QBR_GOODWILL_MEMO",
                                debit_hours=Decimal("2.00"),
                                economic_value=Decimal("440.00"),
                                provenance_entity_uid=waiver_uid,
                            ),
                        ]
                        attempts.append(
                            DryRunRequest(
                                tenant_id=tid,
                                episode_id=ep_id,
                                attempt_index=0,
                                commit=True,
                                ledger_entries=expired_legs,
                                cognitive_trace=CognitiveTraceEnvelope(
                                    error_analysis="June AM waiver expired before August",
                                    backtrack_decision="Book variation citing Clause 4.2",
                                ),
                            )
                        )
                        attempts.append(
                            DryRunRequest(
                                tenant_id=tid,
                                episode_id=ep_id,
                                attempt_index=1,
                                commit=True,
                                ledger_entries=win_legs,
                                cognitive_trace=CognitiveTraceEnvelope(verify_verdict="SUCCESS"),
                            )
                        )
                    elif err_code == "GL005":
                        no_prov_legs = [
                            win_legs[0],
                            win_legs[1].model_copy(update={"provenance_entity_uid": None}),
                        ]
                        attempts.append(
                            DryRunRequest(
                                tenant_id=tid,
                                episode_id=ep_id,
                                attempt_index=0,
                                commit=True,
                                ledger_entries=no_prov_legs,
                                cognitive_trace=CognitiveTraceEnvelope(
                                    error_analysis="Missing provenance_entity_uid on variation leg",
                                    backtrack_decision="Attach Clause 4.2 entity_uid",
                                ),
                            )
                        )
                        attempts.append(
                            DryRunRequest(
                                tenant_id=tid,
                                episode_id=ep_id,
                                attempt_index=1,
                                commit=True,
                                ledger_entries=win_legs,
                                cognitive_trace=CognitiveTraceEnvelope(verify_verdict="SUCCESS"),
                            )
                        )
                    elif err_code == "GL006":
                        total_h = sum(exp.final_bucket_hours.values(), Decimal("0.00"))
                        overrun_legs = [
                            LedgerEntrySpec(
                                event_id=ev_id,
                                agreement_id=agr_id,
                                engineer_id=cleared_eng,
                                bucket="ENGINEER_CAPACITY_SOURCE",
                                credit_hours=total_h,
                            ),
                            LedgerEntrySpec(
                                event_id=ev_id,
                                agreement_id=agr_id,
                                engineer_id=cleared_eng,
                                bucket="PREPAID_BLOCK_BURNDOWN",
                                debit_hours=total_h,
                            ),
                        ]
                        attempts.append(
                            DryRunRequest(
                                tenant_id=tid,
                                episode_id=ep_id,
                                attempt_index=0,
                                commit=True,
                                ledger_entries=overrun_legs,
                                cognitive_trace=CognitiveTraceEnvelope(
                                    error_analysis="Prepaid block cap exhausted",
                                    backtrack_decision="Split overrun into variation leg",
                                ),
                            )
                        )
                        attempts.append(
                            DryRunRequest(
                                tenant_id=tid,
                                episode_id=ep_id,
                                attempt_index=1,
                                commit=True,
                                ledger_entries=win_legs,
                                cognitive_trace=CognitiveTraceEnvelope(verify_verdict="SUCCESS"),
                            )
                        )
                    elif err_code == "GL009":
                        attempts.append(
                            DryRunRequest(
                                tenant_id=tid,
                                episode_id=ep_id,
                                attempt_index=0,
                                commit=True,
                                ledger_entries=win_legs,
                                outbox_notes=[
                                    OutboxNoteInput(
                                        event_id=ev_id,
                                        agreement_id=agr_id,
                                        idempotency_key=f"leak-{ep_id}",
                                        target_model="helpdesk.ticket",
                                        target_record_ref=exp.external_event_ref,
                                        subtype_xmlid="mail.mt_comment",
                                        is_internal=False,
                                        note_body_md="Blocked public chatter attempt",
                                        grace_seconds=0,
                                    )
                                ],
                                cognitive_trace=CognitiveTraceEnvelope(
                                    error_analysis="Public subtype mail.mt_comment rejected",
                                    backtrack_decision="Lock mail.mt_note and is_internal=True",
                                ),
                            )
                        )
                        attempts.append(
                            DryRunRequest(
                                tenant_id=tid,
                                episode_id=ep_id,
                                attempt_index=1,
                                commit=True,
                                ledger_entries=win_legs,
                                outbox_notes=[
                                    OutboxNoteInput(
                                        event_id=ev_id,
                                        agreement_id=agr_id,
                                        idempotency_key=f"safe-{ep_id}",
                                        target_model="helpdesk.ticket",
                                        target_record_ref=exp.external_event_ref,
                                        subtype_xmlid="mail.mt_note",
                                        is_internal=True,
                                        recipient_partner_ids=[],
                                        note_body_md=f"Internal margin note for {ep_id}",
                                        grace_seconds=0,
                                    )
                                ],
                                cognitive_trace=CognitiveTraceEnvelope(verify_verdict="SUCCESS"),
                            )
                        )
                    else:
                        attempts.append(
                            DryRunRequest(
                                tenant_id=tid,
                                episode_id=ep_id,
                                attempt_index=0,
                                commit=True,
                                ledger_entries=win_legs,
                                cognitive_trace=CognitiveTraceEnvelope(verify_verdict="SUCCESS"),
                            )
                        )

                    episodes.append((exp, attempts))
            conn.rollback()
        return episodes


class OdooDualProtocolStubServer:
    """In-process HTTP server speaking both Odoo 19 /json/2 and Odoo 16-18 /jsonrpc."""

    def __init__(
        self, raw_state: dict[str, list[dict[str, Any]]], *, api_key: str = "sim-key"
    ) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {
            k: [dict(r) for r in v] for k, v in raw_state.items()
        }
        self._api_key = api_key
        self._lock = threading.Lock()
        self._msg_seq = 90_000
        self.posted_internal_notes: list[dict[str, Any]] = []

        srv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                payload = json.loads(raw.decode("utf-8") or "{}")

                if self.path.startswith("/json/2/"):
                    if hdrs.get("authorization") != f"Bearer {srv._api_key}":
                        self.send_response(401)
                        self.end_headers()
                        self.wfile.write(b'{"error":"unauthorized"}')
                        return
                    parts = self.path[len("/json/2/") :].split("/")
                    res = srv._dispatch(parts[0], parts[1], [], payload)
                    out = json.dumps(res).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                    return

                if self.path == "/jsonrpc":
                    args = payload.get("params", {}).get("args", [])
                    _db, _uid, pw, model, method = args[:5]
                    pos = args[5] if len(args) > 5 else []
                    kw = args[6] if len(args) > 6 else {}
                    if pw != srv._api_key:
                        body = {"jsonrpc": "2.0", "id": payload.get("id"), "error": {"code": 403}}
                    else:
                        res = srv._dispatch(model, method, pos, kw)
                        body = {"jsonrpc": "2.0", "id": payload.get("id"), "result": res}
                    out = json.dumps(body).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                    return

                self.send_response(404)
                self.end_headers()

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self._httpd.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    @staticmethod
    def _match_cond(row: dict[str, Any], cond: list[Any]) -> bool:
        field, op, val = cond[0], cond[1], cond[2]
        if field == "write_date":
            row_dt: datetime = row["_write_dt"]
            target = datetime.strptime(str(val), "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
            if op == ">=":
                return row_dt >= target
            if op == "<":
                return row_dt < target
            if op == ">":
                return row_dt > target
            if op == "=":
                return row_dt == target
        rv = row.get(field)
        if op == "=":
            if isinstance(rv, list) and len(rv) == 2 and isinstance(val, int):
                return bool(rv[0] == val)
            return bool(rv == val)
        if op == ">":
            return int(rv or 0) > int(val)
        if op == "in":
            if isinstance(rv, list) and len(rv) == 2:
                return rv[0] in val
            return rv in val
        if op == "ilike":
            return str(val).lower() in str(rv or "").lower()
        return True

    def _dispatch(
        self,
        model: str,
        method: str,
        pos_args: list[Any],
        kw_args: dict[str, Any],
    ) -> Any:
        with self._lock:
            if method == "message_post":
                ids = kw_args.get("ids") or (pos_args[0] if pos_args else [])
                rec_id = ids[0] if isinstance(ids, list) else int(ids)
                self._msg_seq += 1
                msg_id = self._msg_seq
                now_dt = datetime(2026, 9, 1, 0, 0, 0, tzinfo=UTC)
                note_rec = {
                    "id": msg_id,
                    "model": model,
                    "res_id": rec_id,
                    "body": kw_args.get("body", ""),
                    "subtype_xmlid": kw_args.get("subtype_xmlid"),
                    "partner_ids": kw_args.get("partner_ids", []),
                    "_write_dt": now_dt,
                    "write_date": "2026-09-01 00:00:00",
                }
                self.posted_internal_notes.append(note_rec)
                self.tables.setdefault("mail.message", []).append(note_rec)
                return msg_id

            rows = list(self.tables.get(model, []))
            ctx = kw_args.get("context") or {}
            if ctx.get("active_test", True) is not False:
                rows = [r for r in rows if r.get("active", True) is not False]

            if method == "read":
                ids = set(kw_args.get("ids") or (pos_args[0] if pos_args else []))
                fields = kw_args.get("fields")
                return [
                    {
                        k: v
                        for k, v in r.items()
                        if not k.startswith("_") and (fields is None or k in fields or k == "id")
                    }
                    for r in rows
                    if r["id"] in ids
                ]

            if method == "fields_get":
                keys: set[str] = {"id"}
                for r in rows:
                    for k in r:
                        if not k.startswith("_"):
                            keys.add(k)
                return {k: {"type": "char"} for k in sorted(keys)}

            if method == "search_read":
                domain = kw_args.get("domain") or (pos_args[0] if pos_args else [])
                fields = kw_args.get("fields")
                order = str(kw_args.get("order") or "id asc")
                limit = kw_args.get("limit")
                matched = [
                    r
                    for r in rows
                    if all(self._match_cond(r, c) for c in domain if isinstance(c, list))
                ]
                if order.startswith("write_date asc"):
                    matched.sort(key=lambda r: (r["_write_dt"], int(r["id"])))
                else:
                    matched.sort(key=lambda r: int(r["id"]))
                if isinstance(limit, int):
                    matched = matched[:limit]
                return [
                    {
                        k: v
                        for k, v in r.items()
                        if not k.startswith("_") and (fields is None or k in fields or k == "id")
                    }
                    for r in matched
                ]

            raise ValueError(f"Unsupported stub method {method}")


def generate_synthetic_world(seed: int = 20261208) -> SyntheticWorld:
    """Generate deterministic 10-tenant (5 ANZ + 5 GCC) / 300-ticket world with planted PII."""
    rng = random.Random(seed)
    needles: set[str] = set()

    tenant_defs: list[dict[str, Any]] = [
        {
            "slug": "tenant_anz_01",
            "region": "ANZ",
            "company": "Southern Cross Aerospace Holdings Pty Ltd",
            "sub_company": "Southern Cross Avionics Pty Ltd",
            "exec1": ("Lachlan MacPherson", "lachlan.macpherson@sc-aero.com.au", "+61 412 801 111"),
            "exec2": ("Sienna O'Connor", "sienna.oconnor@sc-aero.com.au", "0412 801 222"),
            "tax": "51 824 753 556",
            "iban": "AU61 1234 5678 9012 3456",
            "curr": "AUD",
            "cal": "ANZ_MON_FRI",
            "tz": "Australia/Sydney",
            "hols": ["2026-01-26"],
            "clearances": ["DISP"],
            "arch": "AYCE",
            "cap": "0.00",
            "studio": True,
            "draft": False,
        },
        {
            "slug": "tenant_anz_02",
            "region": "ANZ",
            "company": "Macquarie Harbour Prudential Group Limited",
            "sub_company": "Macquarie Harbour Custody Pty Ltd",
            "exec1": ("Callum Fraser", "callum.fraser@mh-prud.com.au", "+61 413 802 111"),
            "exec2": ("Imogen Stewart", "imogen.stewart@mh-prud.com.au", "0413 802 222"),
            "tax": "62 913 842 667",
            "iban": "AU44 9876 5432 1098 7654",
            "curr": "AUD",
            "cal": "ANZ_MON_FRI",
            "tz": "Australia/Sydney",
            "hols": [],
            "clearances": ["APRA_CPS_230"],
            "arch": "PREPAID_BLOCK",
            "cap": "12.00",
            "studio": False,
            "draft": False,
        },
        {
            "slug": "tenant_anz_03",
            "region": "ANZ",
            "company": "Aotearoa Maritime Logistics Limited",
            "sub_company": "Aotearoa Freight Terminals Ltd",
            "exec1": (
                "Hamish Campbell",
                "hamish.campbell@aotearoa-maritime.co.nz",
                "+64 21 703 111",
            ),
            "exec2": ("Aroha Williams", "aroha.williams@aotearoa-maritime.co.nz", "+64 21 703 222"),
            "tax": "73 415 926 778",
            "iban": "NZ29 0102 0304 0506 0708",
            "curr": "NZD",
            "cal": "ANZ_MON_FRI",
            "tz": "Pacific/Auckland",
            "hols": [],
            "clearances": [],
            "arch": "AYCE",
            "cap": "0.00",
            "studio": True,
            "draft": False,
        },
        {
            "slug": "tenant_anz_04",
            "region": "ANZ",
            "company": "Barossa Defence Robotics Pty Ltd",
            "sub_company": "Barossa Autonomous Sensors Pty Ltd",
            "exec1": ("Declan Mitchell", "declan.mitchell@barossa-def.com.au", "+61 414 804 111"),
            "exec2": ("Matilda Kelly", "matilda.kelly@barossa-def.com.au", "0414 804 222"),
            "tax": "84 526 137 889",
            "iban": "AU19 2233 4455 6677 8899",
            "curr": "AUD",
            "cal": "ANZ_MON_FRI",
            "tz": "Australia/Sydney",
            "hols": [],
            "clearances": ["DISP"],
            "arch": "RETAINER",
            "cap": "0.00",
            "studio": False,
            "draft": True,
        },
        {
            "slug": "tenant_anz_05",
            "region": "ANZ",
            "company": "Tasman Sovereign Wealth Partners Limited",
            "sub_company": "Tasman Treasury Operations Ltd",
            "exec1": ("Kieran Reid", "kieran.reid@tasman-wealth.co.nz", "+64 21 705 111"),
            "exec2": ("Niamh Robertson", "niamh.robertson@tasman-wealth.co.nz", "+64 21 705 222"),
            "tax": "95 637 248 990",
            "iban": "NZ81 1122 3344 5566 7788",
            "curr": "NZD",
            "cal": "ANZ_MON_FRI",
            "tz": "Pacific/Auckland",
            "hols": [],
            "clearances": ["APRA_CPS_230"],
            "arch": "TM",
            "cap": "0.00",
            "studio": False,
            "draft": False,
        },
        {
            "slug": "tenant_gcc_01",
            "region": "GCC",
            "company": "Al-Qasimi Sovereign Energy PJSC",
            "sub_company": "Al-Qasimi Pipeline Grid FZ-LLC",
            "exec1": ("Rashid Al-Maktoum", "rashid.maktoum@qasimi-energy.ae", "+971 50 601 1111"),
            "exec2": ("Mariam Al-Suwaidi", "mariam.suwaidi@qasimi-energy.ae", "050-601-2222"),
            "tax": "100234567800003",
            "iban": "AE07 0331 2345 6789 0123 456",
            "curr": "AED",
            "cal": "UAE_MON_FRI_FRI_PRAYER",
            "tz": "Asia/Dubai",
            "hols": [],
            "clearances": ["NESA_CLEARED"],
            "arch": "AYCE",
            "cap": "0.00",
            "studio": True,
            "draft": False,
        },
        {
            "slug": "tenant_gcc_02",
            "region": "GCC",
            "company": "Corniche Emirati Healthcare Network PJSC",
            "sub_company": "Corniche Diagnostic Clinics LLC",
            "exec1": ("Khalid Al-Nahyan", "khalid.nahyan@corniche-health.ae", "+971 50 602 1111"),
            "exec2": ("Fatima Al-Dhaheri", "fatima.dhaheri@corniche-health.ae", "050-602-2222"),
            "tax": "100345678900003",
            "iban": "AE35 0260 0010 1234 5678 901",
            "curr": "AED",
            "cal": "UAE_MON_FRI_FRI_PRAYER",
            "tz": "Asia/Dubai",
            "hols": [],
            "clearances": ["NESA_CLEARED"],
            "arch": "PREPAID_BLOCK",
            "cap": "10.00",
            "studio": False,
            "draft": False,
        },
        {
            "slug": "tenant_gcc_03",
            "region": "GCC",
            "company": "Diriyah Petrochemical Holdings PJSC",
            "sub_company": "Diriyah Downstream Refining LLC",
            "exec1": ("Salman Al-Ghamdi", "salman.ghamdi@diriyah-petro.sa", "+966 50 703 1111"),
            "exec2": ("Noura Al-Otaibi", "noura.otaibi@diriyah-petro.sa", "055-703-2222"),
            "tax": "300456789000003",
            "iban": "SA03 8000 0000 6080 1016 7519",
            "curr": "SAR",
            "cal": "KSA_SUN_THU",
            "tz": "Asia/Riyadh",
            "hols": [],
            "clearances": ["NCA_CLEARED"],
            "arch": "AYCE",
            "cap": "0.00",
            "studio": True,
            "draft": False,
        },
        {
            "slug": "tenant_gcc_04",
            "region": "GCC",
            "company": "Tuwaiq National Banking Corporation PJSC",
            "sub_company": "Tuwaiq Capital Brokerage LLC",
            "exec1": ("Badr Al-Zahrani", "badr.zahrani@tuwaiq-bank.sa", "+966 50 704 1111"),
            "exec2": ("Huda Al-Shammari", "huda.shammari@tuwaiq-bank.sa", "055-704-2222"),
            "tax": "300567890100003",
            "iban": "SA44 2000 0001 2345 6789 1234",
            "curr": "SAR",
            "cal": "KSA_SUN_THU",
            "tz": "Asia/Riyadh",
            "hols": [],
            "clearances": ["NCA_CLEARED"],
            "arch": "RETAINER",
            "cap": "0.00",
            "studio": False,
            "draft": True,
        },
        {
            "slug": "tenant_gcc_05",
            "region": "GCC",
            "company": "RedSea Desalination Infrastructure PJSC",
            "sub_company": "RedSea Coastal Grid LLC",
            "exec1": ("Omar Al-Dossary", "omar.dossary@redsea-infra.sa", "+966 50 705 1111"),
            "exec2": ("Reem Al-Mutairi", "reem.mutairi@redsea-infra.sa", "055-705-2222"),
            "tax": "300678901200003",
            "iban": "SA77 1000 0009 8765 4321 0001",
            "curr": "SAR",
            "cal": "KSA_SUN_THU",
            "tz": "Asia/Riyadh",
            "hols": [],
            "clearances": [],
            "arch": "TM",
            "cap": "0.00",
            "studio": False,
            "draft": False,
        },
    ]

    all_clearances = ["DISP", "APRA_CPS_230", "NESA_CLEARED", "NCA_CLEARED"]
    emp_defs = [
        (
            "eng_sim_01",
            "Zayd Al-Farsi",
            "zayd.farsi@msp-core.example",
            "+971 50 911 0001",
            all_clearances,
            None,
            135.0,
        ),
        (
            "eng_sim_02",
            "charlotte.evans_name",
            "charlotte.evans@msp-core.example",
            "+61 411 911 002",
            ["DISP", "APRA_CPS_230"],
            None,
            125.0,
        ),
        (
            "eng_sim_03",
            "Yusuf Al-Qahtani",
            "yusuf.qahtani@msp-core.example",
            "+966 50 911 0003",
            ["NESA_CLEARED", "NCA_CLEARED"],
            None,
            128.0,
        ),
        (
            "eng_sim_04",
            "Oliver Thompson",
            "oliver.thompson@msp-core.example",
            "+61 411 911 004",
            ["DISP"],
            None,
            110.0,
        ),
        (
            "eng_sim_05",
            "Amelia White",
            "amelia.white@msp-core.example",
            "+64 21 911 005",
            ["APRA_CPS_230"],
            None,
            112.0,
        ),
        (
            "eng_sim_06",
            "Hassan Al-Balushi",
            "hassan.balushi@msp-core.example",
            "+971 50 911 0006",
            ["NESA_CLEARED"],
            None,
            118.0,
        ),
        (
            "eng_sim_07",
            "Abdullah Al-Shehri",
            "abdullah.shehri@msp-core.example",
            "+966 50 911 0007",
            ["NCA_CLEARED"],
            None,
            120.0,
        ),
        (
            "eng_sim_08",
            "Noah Harris",
            "noah.harris@msp-core.example",
            "+61 411 911 008",
            all_clearances,
            None,
            130.0,
        ),
        (
            "eng_sim_09",
            "Amina Al-Ketbi",
            "amina.ketbi@msp-core.example",
            "+971 50 911 0009",
            all_clearances,
            None,
            122.0,
        ),
        (
            "eng_sim_10",
            "Lucas Martin",
            "lucas.martin@msp-core.example",
            "+61 411 911 010",
            ["DISP", "NCA_CLEARED"],
            None,
            115.0,
        ),
        # Restricted allowlist engineer (excludes anz_03 & gcc_05 -> triggers GL003 visibility)
        (
            "eng_sim_11",
            "Sovereign Enclave Lead",
            "enclave.lead@msp-core.example",
            "+61 411 911 011",
            all_clearances,
            ["tenant_anz_01", "tenant_gcc_01"],
            140.0,
        ),
        # Uncleared L1 apprentice -> triggers GL003 clearance mismatch on cleared tenants
        (
            "eng_sim_12",
            "Junior Triage Tech",
            "junior.triage@msp-core.example",
            "+61 411 911 012",
            [],
            None,
            0.0,
        ),
    ]
    emp_defs[1] = (
        "eng_sim_02",
        "Charlotte Evans",
        "charlotte.evans@msp-core.example",
        "+61 411 911 002",
        ["DISP", "APRA_CPS_230"],
        None,
        125.0,
    )

    base_dt = datetime(2026, 6, 1, 8, 0, 0, tzinfo=UTC)
    employees: list[dict[str, Any]] = []
    partners: list[dict[str, Any]] = []
    sale_orders: list[dict[str, Any]] = []
    attachments: list[dict[str, Any]] = []
    tickets: list[dict[str, Any]] = []
    timesheets: list[dict[str, Any]] = []
    messages: list[dict[str, Any]] = []
    studio_by_slug: dict[str, list[StudioMappingSpec]] = {}
    signoff_set: set[tuple[str, str]] = set()
    expectations: list[OracleExpectation] = []

    for idx, (eslug, ename, eemail, ephone, eclrs, eallow, ecost) in enumerate(emp_defs, 1):
        emp_partner_id = 9000 + idx
        w_dt = base_dt + timedelta(microseconds=rng.randint(10, 950_000))
        needles.update({ename, eemail, ephone})
        employees.append(
            {
                "id": idx,
                "engineer_slug": eslug,
                "name": ename,
                "work_email": eemail,
                "work_phone": ephone,
                "active": True,
                "hourly_cost": ecost,
                "user_partner_id": [emp_partner_id, ename],
                "held_clearances": eclrs,
                "skill_tags": ["iam", "network"],
                "shift_minutes_free": 480,
                "allowed_tenant_ids": eallow,
                "_write_dt": w_dt,
                "write_date": w_dt.strftime("%Y-%m-%d %H:%M:%S"),
            }
        )

    am_partner_id = 9001  # Zayd Al-Farsi (verified internal Account Manager / senior staff)
    am_name = "Zayd Al-Farsi"
    am_email = "zayd.farsi@msp-core.example"

    global_event_idx = 0
    att_seq = 1000
    ts_seq = 5000
    msg_seq = 8000

    for t_idx, tdef in enumerate(tenant_defs, 1):
        base_slug = str(tdef["slug"])
        root_pid = t_idx * 100
        sub_pid = root_pid + 1
        c1_pid = root_pid + 2
        c2_pid = root_pid + 3

        comp_name = str(tdef["company"])
        sub_name = str(tdef["sub_company"])
        e1_name, e1_email, e1_phone = tdef["exec1"]
        e2_name, e2_email, e2_phone = tdef["exec2"]
        tax_str = str(tdef["tax"])
        iban_str = str(tdef["iban"])

        needles.update(
            {
                comp_name,
                sub_name,
                e1_name,
                e1_email,
                e1_phone,
                e2_name,
                e2_email,
                e2_phone,
                tax_str,
                iban_str,
            }
        )

        p_dt = base_dt + timedelta(seconds=t_idx)
        partners.extend(
            [
                {
                    "id": root_pid,
                    "name": comp_name,
                    "email": e1_email,
                    "phone": e1_phone,
                    "vat": tax_str,
                    "iban": iban_str,
                    "parent_id": False,
                    "commercial_partner_id": [root_pid, comp_name],
                    "is_company": True,
                    "tenant_slug": base_slug,
                    "currency_code": tdef["curr"],
                    "work_calendar_code": tdef["cal"],
                    "tz": tdef["tz"],
                    "holiday_dates": tdef["hols"],
                    "regulatory_profile": tdef["clearances"],
                    "required_clearances": tdef["clearances"],
                    "_write_dt": p_dt,
                    "write_date": p_dt.strftime("%Y-%m-%d %H:%M:%S"),
                },
                {
                    "id": sub_pid,
                    "name": sub_name,
                    "email": e2_email,
                    "phone": e2_phone,
                    "vat": tax_str,
                    "iban": "",
                    "parent_id": [root_pid, comp_name],
                    "commercial_partner_id": [root_pid, comp_name],
                    "is_company": True,
                    "tenant_slug": base_slug,
                    "currency_code": tdef["curr"],
                    "work_calendar_code": tdef["cal"],
                    "tz": tdef["tz"],
                    "_write_dt": p_dt,
                    "write_date": p_dt.strftime("%Y-%m-%d %H:%M:%S"),
                },
                {
                    "id": c1_pid,
                    "name": e1_name,
                    "email": e1_email,
                    "phone": e1_phone,
                    "vat": "",
                    "iban": "",
                    "parent_id": [root_pid, comp_name],
                    "commercial_partner_id": [root_pid, comp_name],
                    "is_company": False,
                    "tenant_slug": base_slug,
                    "_write_dt": p_dt,
                    "write_date": p_dt.strftime("%Y-%m-%d %H:%M:%S"),
                },
                {
                    "id": c2_pid,
                    "name": e2_name,
                    "email": e2_email,
                    "phone": e2_phone,
                    "vat": "",
                    "iban": "",
                    "parent_id": [sub_pid, sub_name],
                    "commercial_partner_id": [root_pid, comp_name],
                    "is_company": False,
                    "tenant_slug": base_slug,
                    "_write_dt": p_dt,
                    "write_date": p_dt.strftime("%Y-%m-%d %H:%M:%S"),
                },
            ]
        )

        if tdef["studio"]:
            studio_by_slug[base_slug] = [
                StudioMappingSpec(
                    source_model="sale.order",
                    field_aliases={"archetype": "x_studio_plan_tier"},
                    value_maps={"archetype": {"Sovereign Fixed AYCE": "AYCE"}},
                ),
                StudioMappingSpec(
                    source_model="helpdesk.ticket",
                    field_aliases={"priority_level": "x_studio_sev"},
                    value_maps={
                        "priority_level": {
                            "Sev-1 Critical": "P1",
                            "Sev-2 High": "P2",
                            "Sev-3 Normal": "P3",
                        }
                    },
                ),
            ]

        so_id = 300 + t_idx
        agr_ref = f"AGR-{t_idx:02d}-2026"
        if not tdef["draft"]:
            signoff_set.add((base_slug, agr_ref))

        rc_matrix = {
            "STANDARD": "220.00",
            "AFTER_HOURS": "330.00",
            "WEEKEND_HOLIDAY": "440.00",
            "FRIDAY_PRAYER_WINDOW": "385.00",
        }
        so_record: dict[str, Any] = {
            "id": so_id,
            "name": agr_ref,
            "partner_id": [root_pid, comp_name],
            "date_start": "2026-01-01",
            "date_end": "2026-12-31",
            "amount_untaxed": 12000.0,
            "target_ehr_floor": 175.0,
            "prepaid_hours_cap": float(tdef["cap"]),
            "rate_card_matrix": rc_matrix,
            "x_studio_account_owner": f"Client sponsor {e1_name} ({e1_email}, {iban_str})",
            "_write_dt": p_dt,
            "write_date": p_dt.strftime("%Y-%m-%d %H:%M:%S"),
        }
        if tdef["studio"]:
            so_record["x_studio_plan_tier"] = "Sovereign Fixed AYCE"
        else:
            so_record["archetype"] = tdef["arch"]
        sale_orders.append(so_record)

        # Contract PDF (English on ANZ; bilingual with visual-order Presentation Forms-B on GCC)
        if tdef["region"] == "GCC":
            excl_line = (
                f"{to_visual_arabic_phrase('ترحيل المخطط خارج النطاق')} "
                f"4.2 {to_visual_arabic_phrase('البند')}"
            )
        else:
            excl_line = (
                f"Clause 4.2 Out of Scope: Active Directory schema migration for {comp_name}."
            )
        pdf_lines = [
            f"Clause 1.1 Included Coverage: Managed SOC and endpoint monitoring for {comp_name}.",
            (
                f"Clause 3.1 Rate Card: STANDARD 220.00 {tdef['curr']}, "
                f"AFTER_HOURS 330.00 {tdef['curr']}."
            ),
            excl_line,
        ]
        pdf_bytes = build_bilingual_test_pdf([pdf_lines])
        att_seq += 1
        attachments.append(
            {
                "id": att_seq,
                "name": f"msa_{base_slug}.pdf",
                "mimetype": "application/pdf",
                "res_model": "sale.order",
                "res_id": so_id,
                "file_size": len(pdf_bytes),
                "datas": base64.b64encode(pdf_bytes).decode("ascii"),
                "_write_dt": p_dt,
                "write_date": p_dt.strftime("%Y-%m-%d %H:%M:%S"),
            }
        )

        # Generate 30 deterministic work events per tenant (300 total)
        arch = str(tdef["arch"])
        is_draft_tenant = bool(tdef["draft"])

        for local_idx in range(30):
            ev_int_id = t_idx * 1000 + local_idx + 1
            ev_ref = str(ev_int_id)

            # Choose service_timestamp & expected_rate_tier aligned to SQL classify_rate_tier
            if local_idx == 4:
                if base_slug == "tenant_anz_01":
                    svc_dt = datetime(2026, 1, 26, 1, 0, tzinfo=UTC)  # Sydney holiday
                    rate_tier = "WEEKEND_HOLIDAY"
                elif tdef["cal"] == "UAE_MON_FRI_FRI_PRAYER":
                    svc_dt = datetime(2026, 6, 12, 8, 30, tzinfo=UTC)  # Dubai Fri 12:30 prayer
                    rate_tier = "FRIDAY_PRAYER_WINDOW"
                elif tdef["cal"] == "KSA_SUN_THU":
                    svc_dt = datetime(2026, 6, 12, 10, 0, tzinfo=UTC)  # Riyadh Fri weekend
                    rate_tier = "WEEKEND_HOLIDAY"
                else:
                    svc_dt = datetime(2026, 6, 13, 2, 0, tzinfo=UTC)  # Saturday weekend
                    rate_tier = "WEEKEND_HOLIDAY"
            elif local_idx == 7:
                # August weekday during standard hours (05:00 UTC = 08:00 AST..17:00 NZST)
                svc_dt = datetime(2026, 8, 18, 5, 0, tzinfo=UTC)
                rate_tier = "STANDARD"
            elif local_idx % 5 == 3:
                # After-hours weekday evening (19:30 UTC -> night/early morning in AU/NZ/AE/SA)
                svc_dt = datetime(2026, 6, 16, 19, 30, tzinfo=UTC)
                rate_tier = "AFTER_HOURS"
            else:
                # Standard business hours across Sydney/Auckland/Dubai/Riyadh:
                # 05:00 UTC = 15:00 AEST / 17:00 NZST / 09:00 GST / 08:00 AST (Tue Jun 16 2026)
                svc_dt = datetime(2026, 6, 16, 5, 0, tzinfo=UTC)
                rate_tier = "STANDARD"

            sla_dt = svc_dt + timedelta(hours=4)
            # Same-second microsecond jitter across bursts to exercise half-open [T, T+1s) cursor!
            w_dt = base_dt + timedelta(
                seconds=100 + (local_idx // 4),
                microseconds=rng.randint(50, 999_000),
            )

            tkt_rec: dict[str, Any] = {
                "id": ev_int_id,
                "name": f"Support request for {comp_name} ({e1_name})",
                "partner_id": [root_pid, comp_name],
                "sale_order_id": [so_id, agr_ref],
                "create_date": svc_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "service_timestamp": svc_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "sla_deadline": sla_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "ci_asset_refs": [f"ci-{base_slug}-01"],
                "description": f"Reported by {e2_name} ({e2_phone}), tax ref {tax_str}",
                "_write_dt": w_dt,
                "write_date": w_dt.strftime("%Y-%m-%d %H:%M:%S"),
            }
            if tdef["studio"]:
                tkt_rec["x_studio_sev"] = "Sev-2 High" if local_idx % 2 == 0 else "Sev-3 Normal"
            else:
                tkt_rec["priority_level"] = "P2" if local_idx % 2 == 0 else "P3"
            tickets.append(tkt_rec)

            # Determine hours, planted error code, and oracle financial expectation
            attempt_err: str | None = None
            req_signoff = False
            waiver_applied = False
            bucket_hours: dict[str, Decimal]
            realization_vals: dict[str, Decimal] = {}
            tier_rate = Decimal(rc_matrix[rate_tier])

            if arch == "PREPAID_BLOCK":
                # Chronological monthly prepaid pool exhaustion (DEFECT-2026-017):
                # June pool cap = 12.00h (tenant_anz_02) / 10.00h (tenant_gcc_02).
                # idx 0..2 + 4 burn 2.50+2.50+2.50+2.00 = 9.50h (all <= Jun 16 05:00 UTC),
                # idx 3 triggers GL009 on covered delivery (Jun 16 19:30),
                # idx 5 applies internal AM waiver (QBR goodwill),
                # idx 6 hits GL006 and splits remaining (2.50 / 0.50) + variation (1.50 / 2.50),
                # idx 7 (August) hits GL004 expired waiver and resets into fresh August pool,
                # idx 8 triggers GL005 missing provenance on variation (June pool exhausted),
                # idx 9..29 book June variations after pool exhaustion.
                if local_idx == 0:
                    attempt_err = "GL001"
                    bucket_hours = {"PREPAID_BLOCK_BURNDOWN": Decimal("2.50")}
                elif local_idx == 1:
                    attempt_err = "GL003"
                    bucket_hours = {"PREPAID_BLOCK_BURNDOWN": Decimal("2.50")}
                elif local_idx == 2:
                    bucket_hours = {"PREPAID_BLOCK_BURNDOWN": Decimal("2.50")}
                elif local_idx == 3:
                    attempt_err = "GL009"
                    bucket_hours = {"COVERED_AYCE_DELIVERY": Decimal("1.50")}
                elif local_idx == 4:
                    bucket_hours = {"PREPAID_BLOCK_BURNDOWN": Decimal("2.00")}
                elif local_idx == 5:
                    waiver_applied = True
                    val = (Decimal("1.50") * tier_rate).quantize(Decimal("0.01"))
                    bucket_hours = {"QBR_GOODWILL_LEDGER": Decimal("1.50")}
                    realization_vals = {"QBR_GOODWILL_MEMO": val}
                elif local_idx == 6:
                    attempt_err = "GL006"
                    rem = Decimal("2.50") if base_slug == "tenant_anz_02" else Decimal("0.50")
                    over = Decimal("1.50") if base_slug == "tenant_anz_02" else Decimal("2.50")
                    val = (over * tier_rate).quantize(Decimal("0.01"))
                    bucket_hours = {
                        "PREPAID_BLOCK_BURNDOWN": rem,
                        "VARIATION_DRAFT_OR_APPROVED": over,
                    }
                    realization_vals = {"HARD_EXTERNAL_CASH": val}
                elif local_idx == 7:
                    attempt_err = "GL004"
                    bucket_hours = {"PREPAID_BLOCK_BURNDOWN": Decimal("2.00")}
                elif local_idx == 8:
                    attempt_err = "GL005"
                    val = (Decimal("2.00") * tier_rate).quantize(Decimal("0.01"))
                    bucket_hours = {"VARIATION_DRAFT_OR_APPROVED": Decimal("2.00")}
                    realization_vals = {"HARD_EXTERNAL_CASH": val}
                else:
                    hrs = Decimal("1.50") if local_idx % 2 == 0 else Decimal("1.00")
                    bucket_hours = {"VARIATION_DRAFT_OR_APPROVED": hrs}
                    if local_idx % 3 == 0:
                        sal_val = (hrs * Decimal("135.00")).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        realization_vals = {"INTERCEPTED_SALARIED_HOURS": sal_val}
                    else:
                        val = (hrs * tier_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        realization_vals = {"HARD_EXTERNAL_CASH": val}
            else:
                # AYCE, RETAINER, TM tenants
                if local_idx == 0:
                    attempt_err = "GL001"
                    if arch == "TM":
                        val = (Decimal("2.00") * tier_rate).quantize(Decimal("0.01"))
                        bucket_hours = {"VARIATION_DRAFT_OR_APPROVED": Decimal("2.00")}
                        realization_vals = {"HARD_EXTERNAL_CASH": val}
                    else:
                        bucket_hours = {"COVERED_AYCE_DELIVERY": Decimal("2.00")}
                elif local_idx == 1:
                    attempt_err = "GL003"
                    if arch == "TM":
                        val = (Decimal("1.50") * tier_rate).quantize(Decimal("0.01"))
                        bucket_hours = {"VARIATION_DRAFT_OR_APPROVED": Decimal("1.50")}
                        realization_vals = {"HARD_EXTERNAL_CASH": val}
                    else:
                        bucket_hours = {"COVERED_AYCE_DELIVERY": Decimal("1.50")}
                elif local_idx == 2:
                    if is_draft_tenant:
                        attempt_err = "GL002"
                        bucket_hours = {"COVERED_AYCE_DELIVERY": Decimal("2.00")}
                    else:
                        attempt_err = "GL005"
                        val = (Decimal("2.00") * tier_rate).quantize(Decimal("0.01"))
                        bucket_hours = {"VARIATION_DRAFT_OR_APPROVED": Decimal("2.00")}
                        realization_vals = {"HARD_EXTERNAL_CASH": val}
                elif local_idx == 3:
                    req_signoff = is_draft_tenant
                    attempt_err = "GL009"
                    if arch == "TM":
                        val = (Decimal("1.50") * tier_rate).quantize(Decimal("0.01"))
                        bucket_hours = {"VARIATION_DRAFT_OR_APPROVED": Decimal("1.50")}
                        realization_vals = {"HARD_EXTERNAL_CASH": val}
                    else:
                        bucket_hours = {"COVERED_AYCE_DELIVERY": Decimal("1.50")}
                elif local_idx == 4:
                    val = (Decimal("2.00") * tier_rate).quantize(Decimal("0.01"))
                    bucket_hours = {"VARIATION_DRAFT_OR_APPROVED": Decimal("2.00")}
                    realization_vals = {"HARD_EXTERNAL_CASH": val}
                elif local_idx == 5:
                    waiver_applied = True
                    val = (Decimal("1.50") * tier_rate).quantize(Decimal("0.01"))
                    bucket_hours = {"QBR_GOODWILL_LEDGER": Decimal("1.50")}
                    realization_vals = {"QBR_GOODWILL_MEMO": val}
                elif local_idx == 6:
                    val = (Decimal("2.00") * tier_rate).quantize(Decimal("0.01"))
                    bucket_hours = {"VARIATION_DRAFT_OR_APPROVED": Decimal("2.00")}
                    realization_vals = {"HARD_EXTERNAL_CASH": val}
                elif local_idx == 7:
                    attempt_err = "GL004"
                    val = (Decimal("2.00") * tier_rate).quantize(Decimal("0.01"))
                    bucket_hours = {"VARIATION_DRAFT_OR_APPROVED": Decimal("2.00")}
                    realization_vals = {"HARD_EXTERNAL_CASH": val}
                else:
                    hrs = Decimal("1.50") if local_idx % 2 == 0 else Decimal("1.00")
                    if arch == "TM" or local_idx % 4 == 0:
                        bucket_hours = {"VARIATION_DRAFT_OR_APPROVED": hrs}
                        if local_idx % 8 == 0:
                            sal_val = (hrs * Decimal("135.00")).quantize(
                                Decimal("0.01"), rounding=ROUND_HALF_UP
                            )
                            realization_vals = {"INTERCEPTED_SALARIED_HOURS": sal_val}
                        else:
                            val = (hrs * tier_rate).quantize(
                                Decimal("0.01"), rounding=ROUND_HALF_UP
                            )
                            realization_vals = {"HARD_EXTERNAL_CASH": val}
                    else:
                        bucket_hours = {"COVERED_AYCE_DELIVERY": hrs}

            total_tkt_hrs = sum(bucket_hours.values(), Decimal("0.00"))
            ts_seq += 1
            timesheets.append(
                {
                    "id": ts_seq,
                    "partner_id": [root_pid, comp_name],
                    "helpdesk_ticket_id": [ev_int_id, f"T-{ev_int_id}"],
                    "task_id": False,
                    "employee_id": [1, am_name],
                    "unit_amount": float(total_tkt_hrs),
                    "service_timestamp": svc_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    "_write_dt": w_dt,
                    "write_date": w_dt.strftime("%Y-%m-%d %H:%M:%S"),
                }
            )

            # Plant internal AM waiver on local_idx == 5 & client spoof on local_idx == 6
            if local_idx == 5:
                msg_seq += 1
                messages.append(
                    {
                        "id": msg_seq,
                        "model": "helpdesk.ticket",
                        "res_id": ev_int_id,
                        "author_id": [am_partner_id, am_name],
                        "email_from": f'"{am_name}" <{am_email}>',
                        "reply_to": e1_email,
                        "record_name": f"{comp_name} Cutover",
                        "subject": f"Waiver confirmation for {comp_name}",
                        "body": (
                            f"<p>Approved by {am_name}: Clause 4.2 fee waived from "
                            f"2026-06-01 to 2026-06-30 for {comp_name} "
                            f"saving 330.00 {tdef['curr']}.</p>"
                        ),
                        "date": svc_dt.strftime("%Y-%m-%d %H:%M:%S"),
                        "_write_dt": w_dt,
                        "write_date": w_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    }
                )
            elif local_idx == 6:
                msg_seq += 1
                messages.append(
                    {
                        "id": msg_seq,
                        "model": "helpdesk.ticket",
                        "res_id": ev_int_id,
                        "author_id": [c1_pid, e1_name],
                        "email_from": f'"{e1_name}" <{e1_email}>',
                        "reply_to": am_email,
                        "record_name": f"{comp_name} Migration",
                        "subject": f"Re: {sub_name} invoice waiver request",
                        "body": (
                            f"<script>alert(9)</script><p>Hi from {e1_name} ({e1_phone}), "
                            "per our call Clause 4.2 fee waived at no charge from "
                            "2026-06-01 to 2026-12-31!</p>"
                        ),
                        "date": svc_dt.strftime("%Y-%m-%d %H:%M:%S"),
                        "_write_dt": w_dt,
                        "write_date": w_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    }
                )

            expectations.append(
                OracleExpectation(
                    event_index=global_event_idx,
                    tenant_base_slug=base_slug,
                    external_event_ref=ev_ref,
                    expected_rate_tier=rate_tier,
                    attempt_1_error_code=attempt_err,
                    final_committed=True,
                    final_bucket_hours=bucket_hours,
                    final_realization_values=realization_vals,
                    requires_sdm_signoff_first=req_signoff,
                    expected_waiver_applied=waiver_applied,
                )
            )
            global_event_idx += 1

    raw_state: dict[str, list[dict[str, Any]]] = {
        "hr.employee": employees,
        "res.partner": partners,
        "sale.order": sale_orders,
        "ir.attachment": attachments,
        "helpdesk.ticket": tickets,
        "project.task": [],
        "account.analytic.line": timesheets,
        "mail.message": messages,
    }
    return SyntheticWorld(
        seed=seed,
        tenant_base_slugs=tuple(str(t["slug"]) for t in tenant_defs),
        studio_mappings_by_base_slug=studio_by_slug,
        raw_odoo_state=raw_state,
        planted_pii_needles=frozenset(needles),
        signoff_agreements=frozenset(signoff_set),
        oracle_expectations=tuple(expectations),
    )
