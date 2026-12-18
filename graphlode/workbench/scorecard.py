"""Event-anchored undo-safe Dual-Column ROI Scorecard & offline QBR Pack generator."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal, cast
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg

from graphlode.adapters.models import AgreementArchetype, PriorityLevel
from graphlode.db.errors import map_psycopg_error
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.outbox import validate_tenant_slug
from graphlode.workbench.models import (
    AgreementEhrSummary,
    ChainIntegrityProof,
    DualColumnScorecardResponse,
    QbrAuditPackResponse,
    ScorecardLineItem,
    ScorecardQuery,
)

_CENT = Decimal("0.01")
_ZERO = Decimal("0.00")
_SECONDS_PER_DAY = Decimal("86400")
_GUARANTEE_HURDLE = Decimal("3.00")

QBR_REPORT_STYLE_CSS = (
    "body{font-family:system-ui,-apple-system,sans-serif;margin:24px;color:#111827;}"
    "h1,h2,h3{margin:0 0 8px 0;} .meta{color:#4b5563;font-size:13px;margin-bottom:18px;}"
    ".grid{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-bottom:20px;}"
    ".card{border:1px solid #d1d5db;border-radius:8px;padding:16px;background:#f9fafb;}"
    ".card-mb{margin-bottom:20px;}"
    ".kpi{font-size:24px;font-weight:700;margin:6px 0;}"
    "table{width:100%;border-collapse:collapse;margin-bottom:20px;font-size:13px;}"
    "th,td{border:1px solid #d1d5db;padding:8px;text-align:left;vertical-align:top;}"
    "th{background:#f3f4f6;} code{font-family:monospace;font-size:12px;}"
    "@media print{body{margin:0;} .card{break-inside:avoid;}}"
)
QBR_REPORT_STYLE_SHA256_B64 = base64.b64encode(
    hashlib.sha256(QBR_REPORT_STYLE_CSS.encode("utf-8")).digest()
).decode("ascii")


def _q2(val: Decimal) -> Decimal:
    return val.quantize(_CENT, rounding=ROUND_HALF_UP)


def _exact_calendar_months(start_utc: datetime, end_utc: datetime, tz: ZoneInfo) -> Decimal:
    """Compute exact fractional local calendar months across [start_utc, end_utc) (C-M17)."""
    if end_utc <= start_utc:
        return _ZERO
    # Whole-month shortcut when start and end fall on identical local day & wall-clock time
    # (e.g. 2026-06-01T00:00Z -> 2026-07-01T00:00Z in Australia/Sydney is 1 exact calendar month).
    start_loc = start_utc.astimezone(tz)
    end_loc = end_utc.astimezone(tz)
    if (
        start_loc.day == end_loc.day
        and start_loc.hour == end_loc.hour
        and start_loc.minute == end_loc.minute
        and start_loc.second == end_loc.second
        and start_loc.microsecond == end_loc.microsecond
    ):
        whole = (end_loc.year - start_loc.year) * 12 + (end_loc.month - start_loc.month)
        if whole >= 0:
            return Decimal(whole)
    total = _ZERO
    cur = start_utc
    while cur < end_utc:
        m_start = _start_of_local_month_utc(cur, tz)
        m_next = _start_of_next_local_month_utc(cur, tz)
        seg_end = min(end_utc, m_next)
        m_secs = Decimal(str((m_next - m_start).total_seconds()))
        seg_secs = Decimal(str((seg_end - cur).total_seconds()))
        if m_secs > _ZERO and seg_secs > _ZERO:
            total += seg_secs / m_secs
        cur = seg_end
    return total


def _esc(val: Any) -> str:
    return html.escape(str(val), quote=True)


def _start_of_local_month_utc(dt_utc: datetime, tz: ZoneInfo) -> datetime:
    local_dt = dt_utc.astimezone(tz)
    local_start = datetime(local_dt.year, local_dt.month, 1, 0, 0, 0, tzinfo=tz)
    return local_start.astimezone(UTC)


def _start_of_next_local_month_utc(dt_utc: datetime, tz: ZoneInfo) -> datetime:
    local_dt = dt_utc.astimezone(tz)
    if local_dt.month == 12:
        next_y, next_m = local_dt.year + 1, 1
    else:
        next_y, next_m = local_dt.year, local_dt.month + 1
    local_next = datetime(next_y, next_m, 1, 0, 0, 0, tzinfo=tz)
    return local_next.astimezone(UTC)


def _extract_provenance_meta(
    entity_type: str | None,
    external_ref: str | None,
    raw_payload: Any,
) -> tuple[str | None, str]:
    payload: dict[str, Any] = {}
    if isinstance(raw_payload, dict):
        payload = raw_payload
    elif isinstance(raw_payload, str):
        parsed = json.loads(raw_payload)
        if isinstance(parsed, dict):
            payload = parsed

    label: str | None = None
    excerpt = ""
    if entity_type == "contract_clause":
        code = str(payload.get("clause_code", "")).strip()
        label = code or external_ref
        excerpt = str(payload.get("sanitized_text", "")).strip()
    elif entity_type in {"waiver", "chatter_promise"}:
        label = external_ref or entity_type
        excerpt = str(payload.get("sanitized_text", "")).strip()
    elif entity_type == "rule_revision":
        raw_spec = payload.get("rule_spec")
        slug = ""
        if isinstance(raw_spec, dict):
            slug = str(raw_spec.get("rule_slug", "")).strip()
        if not slug:
            slug = str(payload.get("rule_slug", "")).strip()
        label = slug or external_ref
        excerpt = str(payload.get("markdown_doc", "")).strip()
    else:
        label = external_ref or entity_type
        excerpt = str(payload.get("sanitized_text", "")).strip()

    if len(excerpt) > 240:
        excerpt = excerpt[:237] + "..."
    return label, excerpt


class ScorecardService:
    """Computes undo-safe Dual-Column Executive ROI Scorecards and offline QBR packs."""

    def __init__(
        self,
        pool: ConnectionCheckoutPool | Callable[[], ConnectionCheckoutPool],
    ) -> None:
        self._pool = pool

    def _get_pool(self) -> ConnectionCheckoutPool:
        return self._pool() if callable(self._pool) else self._pool

    def compute_scorecard(
        self,
        query: ScorecardQuery,
        *,
        full_chain_verify: bool = False,
    ) -> DualColumnScorecardResponse:
        t0 = time.perf_counter_ns()
        tid = validate_tenant_slug(query.tenant_id)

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
                        SELECT currency_code, timezone_iana
                          FROM graphlode.tenants
                         WHERE tenant_id = %s;
                        """,
                        (tid,),
                    )
                    t_row = cur.fetchone()
                    if t_row is None:
                        conn.rollback()
                        raise LookupError(f"Tenant {tid!r} not found")

                    currency_code = str(t_row[0]).strip()
                    timezone_iana = str(t_row[1]).strip()
                    tz = ZoneInfo(timezone_iana)

                    p_start = query.period_start
                    p_end = query.period_end
                    if p_start is None or p_end is None:
                        cur.execute(
                            """
                            SELECT min(service_timestamp), max(service_timestamp)
                              FROM graphlode.work_events
                             WHERE tenant_id = %s;
                            """,
                            (tid,),
                        )
                        bounds_row = cur.fetchone()
                        min_ts = bounds_row[0] if bounds_row is not None else None
                        max_ts = bounds_row[1] if bounds_row is not None else None
                        now_utc = datetime.now(UTC)
                        if p_start is None:
                            p_start = _start_of_local_month_utc(
                                min_ts if min_ts is not None else now_utc,
                                tz,
                            )
                        if p_end is None:
                            candidate_end = _start_of_next_local_month_utc(
                                max_ts if max_ts is not None else p_start,
                                tz,
                            )
                            if candidate_end <= p_start:
                                candidate_end = _start_of_next_local_month_utc(p_start, tz)
                            p_end = candidate_end

                    if p_end <= p_start:
                        conn.rollback()
                        raise ValueError("period_end must be strictly greater than period_start")

                    # 1. Bucket-level signed net hours and values across events in [p_start, p_end)
                    cur.execute(
                        """
                        SELECT cl.bucket,
                               cl.realization_class,
                               COALESCE(SUM(cl.debit_hours - cl.credit_hours), 0)::numeric,
                               COALESCE(
                                   SUM(
                                       CASE
                                           WHEN cl.debit_hours > 0 THEN cl.economic_value
                                           WHEN cl.credit_hours > 0 THEN -cl.economic_value
                                           ELSE 0
                                       END
                                   ),
                                   0
                               )::numeric
                          FROM graphlode.work_events we
                          JOIN graphlode.conservation_ledger cl
                            ON cl.tenant_id = we.tenant_id
                           AND cl.event_id = we.event_id
                         WHERE we.tenant_id = %s
                           AND we.service_timestamp >= %s
                           AND we.service_timestamp < %s
                           AND cl.bucket <> 'ENGINEER_CAPACITY_SOURCE'
                         GROUP BY cl.bucket, cl.realization_class;
                        """,
                        (tid, p_start, p_end),
                    )
                    bucket_rows = cur.fetchall()

                    # 2. Per-agreement EHR & cumulative prepaid burndown (SQL infinity guarded)
                    cur.execute(
                        """
                        WITH period_aggr AS (
                            SELECT we.agreement_id,
                                   COALESCE(
                                       SUM(cl.debit_hours - cl.credit_hours)
                                       FILTER (WHERE cl.bucket = 'COVERED_AYCE_DELIVERY'),
                                       0
                                   )::numeric AS covered_hrs,
                                   COALESCE(
                                       SUM(cl.debit_hours - cl.credit_hours)
                                       FILTER (WHERE cl.bucket = 'QBR_GOODWILL_LEDGER'),
                                       0
                                   )::numeric AS goodwill_hrs,
                                   COALESCE(
                                       SUM(
                                           CASE
                                               WHEN cl.debit_hours > 0 THEN cl.economic_value
                                               WHEN cl.credit_hours > 0 THEN -cl.economic_value
                                               ELSE 0
                                           END
                                       )
                                       FILTER (WHERE cl.bucket = 'QBR_GOODWILL_LEDGER'),
                                       0
                                   )::numeric AS goodwill_val,
                                   COALESCE(
                                       SUM(cl.debit_hours - cl.credit_hours)
                                       FILTER (
                                           WHERE cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                                             AND cl.realization_class = 'HARD_EXTERNAL_CASH'
                                       ),
                                       0
                                   )::numeric AS var_cash_hrs,
                                   COALESCE(
                                       SUM(
                                           CASE
                                               WHEN cl.debit_hours > 0 THEN cl.economic_value
                                               WHEN cl.credit_hours > 0 THEN -cl.economic_value
                                               ELSE 0
                                           END
                                       )
                                       FILTER (
                                           WHERE cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                                             AND cl.realization_class = 'HARD_EXTERNAL_CASH'
                                       ),
                                       0
                                   )::numeric AS var_cash_val,
                                   COALESCE(
                                       SUM(cl.debit_hours - cl.credit_hours)
                                       FILTER (
                                           WHERE cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                                             AND cl.realization_class = 'INTERCEPTED_SALARIED_HOURS'
                                       ),
                                       0
                                   )::numeric AS sal_hrs,
                                   COALESCE(
                                       SUM(
                                           CASE
                                               WHEN cl.debit_hours > 0 THEN cl.economic_value
                                               WHEN cl.credit_hours > 0 THEN -cl.economic_value
                                               ELSE 0
                                           END
                                       )
                                       FILTER (
                                           WHERE cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                                             AND cl.realization_class = 'INTERCEPTED_SALARIED_HOURS'
                                       ),
                                       0
                                   )::numeric AS sal_val,
                                   MAX(we.service_timestamp) FILTER (
                                       WHERE cl.bucket = 'PREPAID_BLOCK_BURNDOWN'
                                   ) AS latest_prepaid_ts
                              FROM graphlode.work_events we
                              JOIN graphlode.conservation_ledger cl
                                ON cl.tenant_id = we.tenant_id
                               AND cl.event_id = we.event_id
                             WHERE we.tenant_id = %s
                               AND we.service_timestamp >= %s
                               AND we.service_timestamp < %s
                             GROUP BY we.agreement_id
                        )
                        SELECT a.agreement_id,
                               a.external_agreement_ref,
                               a.archetype,
                               a.ruleset_status,
                               CASE
                                   WHEN pg_catalog.lower_inf(a.valid_window)
                                     OR pg_catalog.lower(a.valid_window) = '-infinity'::timestamptz
                                   THEN NULL
                                   ELSE pg_catalog.lower(a.valid_window)
                               END AS valid_from,
                               CASE
                                   WHEN pg_catalog.upper_inf(a.valid_window)
                                     OR pg_catalog.upper(a.valid_window) = 'infinity'::timestamptz
                                   THEN NULL
                                   ELSE pg_catalog.upper(a.valid_window)
                               END AS valid_to,
                               a.monthly_mrr,
                               a.target_ehr_floor,
                               a.prepaid_hours_cap,
                               COALESCE(pa.covered_hrs, 0)::numeric,
                               COALESCE(pa.goodwill_hrs, 0)::numeric,
                               COALESCE(pa.goodwill_val, 0)::numeric,
                               COALESCE(pa.var_cash_hrs, 0)::numeric,
                               COALESCE(pa.var_cash_val, 0)::numeric,
                               COALESCE(pa.sal_hrs, 0)::numeric,
                               COALESCE(pa.sal_val, 0)::numeric,
                               graphlode.compute_prepaid_burndown(
                                   a.tenant_id,
                                   a.agreement_id,
                                   CASE
                                       WHEN a.prepaid_reset_cadence = 'MONTHLY'
                                           THEN COALESCE(pa.latest_prepaid_ts, %s::timestamptz)
                                       ELSE %s::timestamptz
                                   END,
                                   NULL,
                                   true
                               )::numeric
                          FROM graphlode.agreements a
                          LEFT JOIN period_aggr pa ON pa.agreement_id = a.agreement_id
                         WHERE a.tenant_id = %s
                         ORDER BY a.external_agreement_ref ASC, a.agreement_id ASC;
                        """,
                        (
                            tid,
                            p_start,
                            p_end,
                            p_end - timedelta(microseconds=1),
                            p_end - timedelta(microseconds=1),
                            tid,
                        ),
                    )
                    agr_rows = cur.fetchall()

                    # 3. Itemized variation & goodwill line-items (zero-netted pruned + deref)
                    cur.execute(
                        """
                        WITH grouped_lines AS (
                            SELECT we.event_id,
                                   we.agreement_id,
                                   a.external_agreement_ref,
                                   we.external_source_model,
                                   we.external_event_ref,
                                   we.priority_level,
                                   we.service_timestamp,
                                   cl.bucket,
                                   cl.realization_class,
                                   SUM(cl.debit_hours - cl.credit_hours)::numeric AS net_hours,
                                   SUM(
                                       CASE
                                           WHEN cl.debit_hours > 0 THEN cl.economic_value
                                           WHEN cl.credit_hours > 0 THEN -cl.economic_value
                                           ELSE 0
                                       END
                                   )::numeric AS net_val,
                                   (
                                       pg_catalog.array_agg(
                                           cl.provenance_entity_uid
                                           ORDER BY (de.tx_superseded_at IS NULL) DESC,
                                                    cl.entry_id DESC
                                       ) FILTER (
                                           WHERE cl.debit_hours > 0
                                             AND cl.provenance_entity_uid IS NOT NULL
                                             AND COALESCE(de.entity_type, '') <> 'rule_undo_receipt'
                                       )
                                   )[1] AS rep_prov_uid
                              FROM graphlode.work_events we
                              JOIN graphlode.agreements a
                                ON a.tenant_id = we.tenant_id
                               AND a.agreement_id = we.agreement_id
                              JOIN graphlode.conservation_ledger cl
                                ON cl.tenant_id = we.tenant_id
                               AND cl.event_id = we.event_id
                              LEFT JOIN graphlode.domain_entities de
                                ON de.tenant_id = cl.tenant_id
                               AND de.entity_uid = cl.provenance_entity_uid
                             WHERE we.tenant_id = %s
                               AND we.service_timestamp >= %s
                               AND we.service_timestamp < %s
                               AND (
                                   cl.bucket IN (
                                       'VARIATION_DRAFT_OR_APPROVED',
                                       'QBR_GOODWILL_LEDGER'
                                   )
                                   OR (
                                       cl.bucket IN (
                                           'COVERED_AYCE_DELIVERY',
                                           'PREPAID_BLOCK_BURNDOWN'
                                       )
                                       AND cl.realization_class = 'INTERCEPTED_SALARIED_HOURS'
                                   )
                               )
                             GROUP BY we.event_id,
                                      we.agreement_id,
                                      a.external_agreement_ref,
                                      we.external_source_model,
                                      we.external_event_ref,
                                      we.priority_level,
                                      we.service_timestamp,
                                      cl.bucket,
                                      cl.realization_class
                            HAVING SUM(cl.debit_hours - cl.credit_hours) > 0
                                OR SUM(
                                       CASE
                                           WHEN cl.debit_hours > 0 THEN cl.economic_value
                                           WHEN cl.credit_hours > 0 THEN -cl.economic_value
                                           ELSE 0
                                       END
                                   ) > 0
                        )
                        SELECT gl.event_id,
                               gl.agreement_id,
                               gl.external_agreement_ref,
                               gl.external_source_model,
                               gl.external_event_ref,
                               gl.priority_level,
                               gl.service_timestamp,
                               gl.bucket,
                               gl.realization_class,
                               gl.net_hours,
                               gl.net_val,
                               COALESCE(parent_de.entity_uid, direct_de.entity_uid) AS eff_uid,
                               COALESCE(parent_de.entity_type, direct_de.entity_type) AS eff_type,
                               COALESCE(
                                   parent_de.external_entity_ref,
                                   direct_de.external_entity_ref
                               ) AS eff_ext_ref,
                               COALESCE(
                                   parent_de.canonical_payload,
                                   direct_de.canonical_payload
                               ) AS eff_payload
                          FROM grouped_lines gl
                          LEFT JOIN graphlode.domain_entities direct_de
                            ON direct_de.tenant_id = %s
                           AND direct_de.entity_uid = gl.rep_prov_uid
                          LEFT JOIN graphlode.domain_entities parent_de
                            ON parent_de.tenant_id = %s
                           AND direct_de.entity_type = 'rule_revision'
                           AND COALESCE(
                                   direct_de.canonical_payload->'rule_spec'->>'provenance_entity_uid',
                                   direct_de.canonical_payload->>'provenance_entity_uid',
                                   ''
                               ) ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                           AND parent_de.entity_uid = COALESCE(
                                   direct_de.canonical_payload->'rule_spec'->>'provenance_entity_uid',
                                   direct_de.canonical_payload->>'provenance_entity_uid'
                               )::uuid
                         ORDER BY gl.service_timestamp ASC, gl.external_event_ref ASC;
                        """,
                        (tid, p_start, p_end, tid, tid),
                    )
                    line_rows = cur.fetchall()

                    # 4. O(delta) checkpoint tail check for Scorecard; full on QBR export (C-B12)
                    verify_fn = (
                        "graphlode.verify_chain_integrity"
                        if full_chain_verify
                        else "graphlode.verify_chain_integrity_tail"
                    )
                    cur.execute(
                        f"""
                        SELECT valid, checked_rows, first_broken_seq, expected_hash, actual_hash
                          FROM {verify_fn}(%s);
                        """,
                        (tid,),
                    )
                    v_row = cur.fetchone()
                    assert v_row is not None

                    cur.execute(
                        """
                        SELECT tenant_seq, row_hash
                          FROM graphlode.conservation_ledger
                         WHERE tenant_id = %s
                         ORDER BY tenant_seq DESC
                         LIMIT 1;
                        """,
                        (tid,),
                    )
                    tail_row = cur.fetchone()
                conn.rollback()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        col_a_val = _ZERO
        col_a_hrs = _ZERO
        col_b1_val = _ZERO
        col_b1_hrs = _ZERO
        col_b2_val = _ZERO
        col_b2_hrs = _ZERO
        covered_hrs = _ZERO
        prepaid_period_hrs = _ZERO
        cov_sal_memo_val = _ZERO
        cov_sal_memo_hrs = _ZERO

        # ESC-02 Option A: opt-in COVERED_AYCE_DELIVERY / PREPAID_BLOCK_BURNDOWN salaried hours
        # are tracked in a dedicated memo field and NEVER inflated into Column B1 or 3x guarantee.
        for b_name, r_cls, n_hrs_raw, n_val_raw in bucket_rows:
            n_hrs = _q2(Decimal(str(n_hrs_raw)))
            n_val = _q2(Decimal(str(n_val_raw)))
            if b_name == "VARIATION_DRAFT_OR_APPROVED" and r_cls == "HARD_EXTERNAL_CASH":
                col_a_hrs += n_hrs
                col_a_val += n_val
            elif b_name == "VARIATION_DRAFT_OR_APPROVED" and r_cls == "INTERCEPTED_SALARIED_HOURS":
                col_b1_hrs += n_hrs
                col_b1_val += n_val
            elif b_name == "QBR_GOODWILL_LEDGER" and r_cls == "QBR_GOODWILL_MEMO":
                col_b2_hrs += n_hrs
                col_b2_val += n_val
            elif b_name == "COVERED_AYCE_DELIVERY":
                covered_hrs += n_hrs
                if r_cls == "INTERCEPTED_SALARIED_HOURS":
                    cov_sal_memo_hrs += n_hrs
                    cov_sal_memo_val += n_val
            elif b_name == "PREPAID_BLOCK_BURNDOWN":
                prepaid_period_hrs += n_hrs
                if r_cls == "INTERCEPTED_SALARIED_HOURS":
                    cov_sal_memo_hrs += n_hrs
                    cov_sal_memo_val += n_val

        win_seconds = Decimal(str((p_end - p_start).total_seconds()))
        win_days_exact = win_seconds / _SECONDS_PER_DAY
        window_days = _q2(win_days_exact)
        win_months_exact = _exact_calendar_months(p_start, p_end, tz)
        monthly_fee = _q2(query.monthly_charter_fee)
        prorated_fee = _q2(monthly_fee * win_months_exact)

        col_b_total = _q2(col_b1_val + col_b2_val)
        auditable_3x_val = _q2(col_a_val + col_b1_val)

        pure_cash_mult: Decimal | None = None
        auditable_mult: Decimal | None = None
        meets_3x: bool | None = None
        if prorated_fee > _ZERO:
            pure_cash_mult = _q2(col_a_val / prorated_fee)
            auditable_mult = _q2(auditable_3x_val / prorated_fee)
            meets_3x = auditable_mult >= _GUARANTEE_HURDLE

        agreements: list[AgreementEhrSummary] = []
        for a_row in agr_rows:
            agr_id = a_row[0] if isinstance(a_row[0], UUID) else UUID(str(a_row[0]))
            ext_ref = str(a_row[1])
            archetype = cast(AgreementArchetype, str(a_row[2]))
            r_status = cast(Literal["DRAFT_UNVERIFIED", "SDM_SIGNED_OFF"], str(a_row[3]))
            v_from: datetime | None = a_row[4]
            v_to: datetime | None = a_row[5]
            m_mrr = _q2(Decimal(str(a_row[6])))
            t_ehr = _q2(Decimal(str(a_row[7])))
            p_cap = _q2(Decimal(str(a_row[8])))
            a_cov_hrs = _q2(Decimal(str(a_row[9])))
            a_gw_hrs = _q2(Decimal(str(a_row[10])))
            a_gw_val = _q2(Decimal(str(a_row[11])))
            a_cash_hrs = _q2(Decimal(str(a_row[12])))
            a_cash_val = _q2(Decimal(str(a_row[13])))
            a_sal_hrs = _q2(Decimal(str(a_row[14])))
            a_sal_val = _q2(Decimal(str(a_row[15])))
            a_cum_prepaid = _q2(Decimal(str(a_row[16])))

            eff_start = max(v_from, p_start) if v_from is not None else p_start
            eff_end = min(v_to, p_end) if v_to is not None else p_end
            ov_sec = max(0.0, (eff_end - eff_start).total_seconds())
            ov_days_exact = Decimal(str(ov_sec)) / _SECONDS_PER_DAY
            ov_days = _q2(ov_days_exact)
            ov_months_exact = _exact_calendar_months(eff_start, eff_end, tz)
            prorated_mrr = _q2(m_mrr * ov_months_exact)

            absorbed = _q2(a_cov_hrs + a_gw_hrs)
            actual_ehr: Decimal | None = None
            below_floor = False
            if prorated_mrr > _ZERO and absorbed > _ZERO:
                actual_ehr = _q2(prorated_mrr / absorbed)
                below_floor = actual_ehr < t_ehr

            agreements.append(
                AgreementEhrSummary(
                    agreement_id=agr_id,
                    external_agreement_ref=ext_ref,
                    archetype=archetype,
                    ruleset_status=r_status,
                    valid_from=v_from,
                    valid_to=v_to,
                    overlap_days=ov_days,
                    monthly_mrr=m_mrr,
                    prorated_mrr=prorated_mrr,
                    target_ehr_floor=t_ehr,
                    covered_ayce_hours=a_cov_hrs,
                    qbr_goodwill_hours=a_gw_hrs,
                    absorbed_hours=absorbed,
                    actual_ehr=actual_ehr,
                    below_target_ehr_floor=below_floor,
                    prepaid_hours_cap=p_cap,
                    net_prepaid_burndown_hours=a_cum_prepaid,
                    variation_hard_cash_hours=a_cash_hrs,
                    variation_hard_cash_value=a_cash_val,
                    intercepted_salaried_hours=a_sal_hrs,
                    intercepted_salaried_value=a_sal_val,
                    qbr_goodwill_value=a_gw_val,
                )
            )

        col_a_items: list[ScorecardLineItem] = []
        col_b1_items: list[ScorecardLineItem] = []
        col_b2_items: list[ScorecardLineItem] = []
        cov_sal_items: list[ScorecardLineItem] = []

        for l_row in line_rows:
            ev_id = l_row[0] if isinstance(l_row[0], UUID) else UUID(str(l_row[0]))
            ag_id = l_row[1] if isinstance(l_row[1], UUID) else UUID(str(l_row[1]))
            b_lit = cast(
                Literal[
                    "VARIATION_DRAFT_OR_APPROVED",
                    "QBR_GOODWILL_LEDGER",
                    "COVERED_AYCE_DELIVERY",
                    "PREPAID_BLOCK_BURNDOWN",
                ],
                str(l_row[7]),
            )
            rc_lit = cast(
                Literal[
                    "HARD_EXTERNAL_CASH",
                    "INTERCEPTED_SALARIED_HOURS",
                    "QBR_GOODWILL_MEMO",
                ],
                str(l_row[8]),
            )
            eff_uid: UUID | None = None
            if l_row[11] is not None:
                eff_uid = l_row[11] if isinstance(l_row[11], UUID) else UUID(str(l_row[11]))
            eff_type = str(l_row[12]) if l_row[12] is not None else None
            eff_ext_ref = str(l_row[13]) if l_row[13] is not None else None
            ref_label, excerpt = _extract_provenance_meta(eff_type, eff_ext_ref, l_row[14])

            item = ScorecardLineItem(
                event_id=ev_id,
                agreement_id=ag_id,
                external_agreement_ref=str(l_row[2]),
                external_source_model=str(l_row[3]),
                external_event_ref=str(l_row[4]),
                priority_level=cast(PriorityLevel, str(l_row[5])),
                service_timestamp=l_row[6],
                bucket=b_lit,
                realization_class=rc_lit,
                net_hours=_q2(Decimal(str(l_row[9]))),
                net_economic_value=_q2(Decimal(str(l_row[10]))),
                provenance_entity_uid=eff_uid,
                provenance_entity_type=eff_type,
                provenance_ref_label=ref_label,
                provenance_excerpt=excerpt,
            )
            if rc_lit == "HARD_EXTERNAL_CASH":
                col_a_items.append(item)
            elif rc_lit == "INTERCEPTED_SALARIED_HOURS":
                if b_lit == "VARIATION_DRAFT_OR_APPROVED":
                    col_b1_items.append(item)
                else:
                    cov_sal_items.append(item)
            else:
                col_b2_items.append(item)

        chain_proof = ChainIntegrityProof(
            valid=bool(v_row[0]),
            checked_rows=int(v_row[1]),
            first_broken_seq=int(v_row[2]) if v_row[2] is not None else None,
            expected_hash=str(v_row[3]).strip() if v_row[3] is not None else None,
            actual_hash=str(v_row[4]).strip() if v_row[4] is not None else None,
            tail_tenant_seq=int(tail_row[0]) if tail_row is not None else 0,
            tail_row_hash=str(tail_row[1]).strip() if tail_row is not None else None,
        )

        elapsed_us = max(1, (time.perf_counter_ns() - t0) // 1000)
        return DualColumnScorecardResponse(
            tenant_id=tid,
            currency_code=currency_code,
            timezone_iana=timezone_iana,
            period_start=p_start,
            period_end=p_end,
            window_days=window_days,
            monthly_charter_fee=monthly_fee,
            prorated_charter_fee=prorated_fee,
            column_a_hard_external_cash=_q2(col_a_val),
            column_a_hard_cash_hours=_q2(col_a_hrs),
            pure_cash_fee_multiple=pure_cash_mult,
            column_b1_intercepted_salaried_value=_q2(col_b1_val),
            column_b1_intercepted_salaried_hours=_q2(col_b1_hrs),
            column_b2_qbr_goodwill_value=_q2(col_b2_val),
            column_b2_qbr_goodwill_hours=_q2(col_b2_hrs),
            column_b_total_non_cash_value=col_b_total,
            auditable_3x_guarantee_value=auditable_3x_val,
            auditable_3x_guarantee_multiple=auditable_mult,
            meets_3x_guarantee=meets_3x,
            covered_ayce_net_hours=_q2(covered_hrs),
            prepaid_burndown_net_hours=_q2(prepaid_period_hrs),
            covered_delivery_salaried_memo_value=_q2(cov_sal_memo_val),
            covered_delivery_salaried_memo_hours=_q2(cov_sal_memo_hrs),
            agreements=agreements,
            column_a_items=col_a_items,
            column_b1_items=col_b1_items,
            column_b2_items=col_b2_items,
            covered_delivery_salaried_items=cov_sal_items,
            chain_proof=chain_proof,
            generated_at=datetime.now(UTC),
            latency_us=elapsed_us,
        )

    def build_qbr_json_pack(
        self,
        target: ScorecardQuery | DualColumnScorecardResponse,
    ) -> QbrAuditPackResponse:
        scorecard = (
            self.compute_scorecard(target, full_chain_verify=True)
            if isinstance(target, ScorecardQuery)
            else target
        )
        canonical_obj = scorecard.model_dump(
            mode="json",
            exclude={"generated_at", "latency_us"},
        )
        canonical_bytes = json.dumps(
            canonical_obj,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        manifest_sha256 = hashlib.sha256(canonical_bytes).hexdigest()
        return QbrAuditPackResponse(
            schema_version="1.0",
            manifest_sha256=manifest_sha256,
            scorecard=scorecard,
        )

    def render_qbr_html_pack(self, pack: QbrAuditPackResponse) -> str:
        sc = pack.scorecard
        ccy = _esc(sc.currency_code)
        mult_a = (
            f"{_esc(sc.pure_cash_fee_multiple)}x"
            if sc.pure_cash_fee_multiple is not None
            else "N/A"
        )
        mult_3x = (
            f"{_esc(sc.auditable_3x_guarantee_multiple)}x"
            if sc.auditable_3x_guarantee_multiple is not None
            else "N/A"
        )
        verdict_3x = (
            "PASS (&gt;= 3.00x)"
            if sc.meets_3x_guarantee is True
            else ("BELOW 3.00x" if sc.meets_3x_guarantee is False else "N/A")
        )

        def _render_items(items: list[ScorecardLineItem]) -> str:
            if not items:
                return "<tr><td colspan='6'>No non-zero items in period.</td></tr>"
            rows_html: list[str] = []
            for it in items:
                rows_html.append(
                    "<tr>"
                    f"<td>{_esc(it.service_timestamp.isoformat())}</td>"
                    f"<td>{_esc(it.external_event_ref)} ({_esc(it.priority_level)})</td>"
                    f"<td>{_esc(it.external_agreement_ref)}</td>"
                    f"<td>{_esc(it.net_hours)}h</td>"
                    f"<td>{ccy} {_esc(it.net_economic_value)}</td>"
                    f"<td><strong>{_esc(it.provenance_ref_label or '-')}</strong>: "
                    f"{_esc(it.provenance_excerpt)}</td>"
                    "</tr>"
                )
            return "".join(rows_html)

        agr_rows_html: list[str] = []
        for ag in sc.agreements:
            ehr_str = f"{ccy} {_esc(ag.actual_ehr)}/h" if ag.actual_ehr is not None else "N/A"
            status_badge = "BELOW FLOOR" if ag.below_target_ehr_floor else "HEALTHY"
            agr_rows_html.append(
                "<tr>"
                f"<td>{_esc(ag.external_agreement_ref)}</td>"
                f"<td>{_esc(ag.archetype)} ({_esc(ag.ruleset_status)})</td>"
                f"<td>{ccy} {_esc(ag.prorated_mrr)} ({_esc(ag.overlap_days)}d)</td>"
                f"<td>{_esc(ag.absorbed_hours)}h</td>"
                f"<td>{ehr_str} (floor {ccy} {_esc(ag.target_ehr_floor)}/h - {status_badge})</td>"
                f"<td>{_esc(ag.net_prepaid_burndown_hours)}h / {_esc(ag.prepaid_hours_cap)}h</td>"
                "</tr>"
            )
        agr_body = (
            "".join(agr_rows_html)
            if agr_rows_html
            else "<tr><td colspan='6'>No agreements.</td></tr>"
        )

        chain_label = "VALID" if sc.chain_proof.valid else "BROKEN"
        return (
            "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
            f"<title>Graphlode QBR Audit Pack - {_esc(sc.tenant_id)}</title>"
            f"<style>{QBR_REPORT_STYLE_CSS}</style></head><body>"
            f"<h1>Executive Dual-Column ROI &amp; QBR Scorecard — {_esc(sc.tenant_id)}</h1>"
            f"<div class='meta'>Period: <code>{_esc(sc.period_start.isoformat())}</code> to "
            f"<code>{_esc(sc.period_end.isoformat())}</code> ({_esc(sc.window_days)} days, "
            f"TZ: {_esc(sc.timezone_iana)}) | Prorated Charter Fee: "
            f"<strong>{ccy} {_esc(sc.prorated_charter_fee)}</strong></div>"
            "<div class='grid'>"
            "<div class='card'><h2>Column A — Hard External Cash Recovery</h2>"
            f"<div class='kpi'>{ccy} {_esc(sc.column_a_hard_external_cash)}</div>"
            f"<div>Billable Variation Hours: {_esc(sc.column_a_hard_cash_hours)}h | "
            f"Pure Cash Fee Multiple: <strong>{mult_a}</strong></div></div>"
            "<div class='card'><h2>Column B — Non-Cash Operational &amp; Retention Value</h2>"
            f"<div class='kpi'>{ccy} {_esc(sc.column_b_total_non_cash_value)}</div>"
            f"<div>B1 Intercepted Salaried Hours: {ccy} "
            f"{_esc(sc.column_b1_intercepted_salaried_value)} "
            f"({_esc(sc.column_b1_intercepted_salaried_hours)}h)</div>"
            f"<div>B2 Contractual QBR Goodwill (Excluded from 3x Hurdle): {ccy} "
            f"{_esc(sc.column_b2_qbr_goodwill_value)} "
            f"({_esc(sc.column_b2_qbr_goodwill_hours)}h)</div>"
            f"<div>Covered Delivery Salaried Memo (Excluded from 3x Hurdle): {ccy} "
            f"{_esc(sc.covered_delivery_salaried_memo_value)} "
            f"({_esc(sc.covered_delivery_salaried_memo_hours)}h)</div></div></div>"
            "<div class='card card-mb'>"
            "<h3>Auditable 3x Hard-Recovery Guarantee (Column A + B1 Only; 0.00 from B2)</h3>"
            f"<div>Auditable Value: <strong>{ccy} {_esc(sc.auditable_3x_guarantee_value)}</strong> "
            f"| Multiple: <strong>{mult_3x}</strong> | Status: <strong>{verdict_3x}</strong></div>"
            "</div>"
            "<h2>Agreement Effective Hourly Rate (EHR) &amp; Prepaid Block Health</h2>"
            "<table><thead><tr><th>Agreement</th><th>Archetype</th><th>Prorated MRR</th>"
            "<th>Absorbed Hours</th><th>Actual EHR</th><th>Cumulative Prepaid</th></tr></thead>"
            f"<tbody>{agr_body}</tbody></table>"
            "<h2>Column A Itemized Hard-Cash Variations</h2>"
            "<table><thead><tr><th>Service Timestamp</th><th>Event</th><th>Agreement</th>"
            "<th>Net Hours</th><th>Net Value</th><th>Governing Provenance</th></tr></thead>"
            f"<tbody>{_render_items(sc.column_a_items)}</tbody></table>"
            "<h2>Column B1 Itemized Intercepted Salaried Engineering Hours</h2>"
            "<table><thead><tr><th>Service Timestamp</th><th>Event</th><th>Agreement</th>"
            "<th>Net Hours</th><th>Loaded Value</th><th>Governing Provenance</th></tr></thead>"
            f"<tbody>{_render_items(sc.column_b1_items)}</tbody></table>"
            "<h2>Column B2 Itemized QBR Renewal Goodwill Defense</h2>"
            "<table><thead><tr><th>Service Timestamp</th><th>Event</th><th>Agreement</th>"
            "<th>Net Hours</th><th>Memo Value</th><th>Waiver / Clause Provenance</th></tr></thead>"
            f"<tbody>{_render_items(sc.column_b2_items)}</tbody></table>"
            "<div class='card'><h3>Cryptographic Conservation Chain &amp; Manifest Proof</h3>"
            f"<div>Ledger Hash Chain: <strong>{chain_label}</strong> "
            f"(checked rows: {_esc(sc.chain_proof.checked_rows)}, "
            f"tail seq: {_esc(sc.chain_proof.tail_tenant_seq)}, "
            f"tail row_hash: <code>{_esc(sc.chain_proof.tail_row_hash or '-')}</code>)</div>"
            f"<div>QBR Pack SHA-256 Manifest: <code>{_esc(pack.manifest_sha256)}</code></div>"
            "</div></body></html>"
        )
