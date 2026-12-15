"""Typed Python 3.12 html.escape(..., quote=True) server-side Workbench HTML builders."""

from __future__ import annotations

import html
import json
from typing import Any
from urllib.parse import quote

from graphlode.workbench.models import (
    DualColumnScorecardResponse,
    OnboardingStateResponse,
    ScorecardLineItem,
    TenantDirectoryResponse,
    TriageWorkbenchStateResponse,
)


def _esc(val: Any) -> str:
    """Escape every untrusted value for both HTML text nodes and quoted attributes."""
    return html.escape(str(val), quote=True)


def _safe_next_path(raw_path: str) -> str:
    """Restrict post-login redirect target strictly to relative /workbench paths."""
    cleaned = raw_path.strip()
    if (
        not cleaned.startswith("/workbench")
        or cleaned.startswith("//")
        or "://" in cleaned
        or "\r" in cleaned
        or "\n" in cleaned
    ):
        return "/workbench"
    return cleaned


def _render_shell(
    *,
    title: str,
    body_html: str,
    tenant_id: str | None = None,
    active_tab: str = "directory",
    auth_required: bool = False,
) -> str:
    nav_parts = [
        f'<a href="/workbench" class="{"active" if active_tab == "directory" else ""}">'
        "Directory</a>"
    ]
    if tenant_id is not None:
        tid_url = quote(tenant_id, safe="")
        tid_lbl = _esc(tenant_id)
        sc_cls = "active" if active_tab == "scorecard" else ""
        ob_cls = "active" if active_tab == "onboarding" else ""
        tr_cls = "active" if active_tab == "triage" else ""
        nav_parts.append(
            f'<a href="/workbench/tenants/{tid_url}/scorecard" class="{sc_cls}">'
            f"Screen A: Scorecard ({tid_lbl})</a>"
        )
        nav_parts.append(
            f'<a href="/workbench/tenants/{tid_url}/onboarding" class="{ob_cls}">'
            "Screen B: Onboarding &amp; Sign-Off</a>"
        )
        nav_parts.append(
            f'<a href="/workbench/tenants/{tid_url}/triage" class="{tr_cls}">'
            "Screen C: Batch Triage &amp; 60s Undo</a>"
        )

    logout_html = (
        '<button type="button" class="btn no-print" data-action="logout-btn">Sign Out</button>'
        if auth_required
        else ""
    )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"  <title>{_esc(title)} — Graphlode SDM Workbench</title>\n"
        '  <link rel="stylesheet" href="/workbench/static/workbench.css">\n'
        '  <script src="/workbench/static/workbench.js" defer></script>\n'
        "</head>\n"
        "<body>\n"
        '  <header class="topbar">\n'
        '    <div><span class="brand">Graphlode SDM Workbench</span></div>\n'
        f"    <nav>{''.join(nav_parts)}</nav>\n"
        f"    <div>{logout_html}</div>\n"
        "  </header>\n"
        '  <main class="container">\n'
        '    <div id="wb-status" class="status-toast" aria-live="polite"></div>\n'
        f"{body_html}\n"
        "  </main>\n"
        "</body>\n"
        "</html>\n"
    )


def render_login_page(*, next_path: str = "/workbench") -> str:
    """Render air-gapped internal token login screen."""
    safe_next = _safe_next_path(next_path)
    body = (
        '<section class="card login-box">\n'
        "  <h1>Internal SDM Authentication</h1>\n"
        '  <p class="muted">Enter the appliance internal RPC token to establish an '
        "HttpOnly SameSite=Strict session cookie (zero URL query tokens).</p>\n"
        f'  <form data-action="login-form" data-next-path="{_esc(safe_next)}">\n'
        '    <div class="form-row">\n'
        '      <label for="wb-token-input">X-Graphlode-Internal-Token</label>\n'
        '      <input id="wb-token-input" name="token" type="password" '
        'autocomplete="current-password" required>\n'
        "    </div>\n"
        '    <button type="submit" class="btn btn-primary">Authenticate Session</button>\n'
        "  </form>\n"
        "</section>"
    )
    return _render_shell(title="Authenticate", body_html=body, auth_required=False)


def render_directory_page(
    directory: TenantDirectoryResponse,
    *,
    auth_required: bool = False,
) -> str:
    """Render single-round-trip Tenant Directory & live operational badge counts."""
    rows: list[str] = []
    for item in directory.tenants:
        tid_url = quote(item.tenant_id, safe="")
        uns_cls = "badge-warn" if item.unsigned_agreements_count > 0 else "badge-ok"
        diag_cls = "badge-danger" if item.active_diagnostics_count > 0 else "badge-ok"
        rows.append(
            "<tr>"
            f'<td class="mono">{_esc(item.tenant_id)}</td>'
            f"<td>{_esc(item.external_system)} / {_esc(item.external_tenant_ref)}</td>"
            f"<td>{_esc(item.currency_code)} · {_esc(item.timezone_iana)}</td>"
            f'<td class="num"><span class="badge {uns_cls}">'
            f"{_esc(item.unsigned_agreements_count)}</span></td>"
            f'<td class="num"><span class="badge">{_esc(item.open_triage_count)}</span></td>'
            f'<td class="num"><span class="badge">{_esc(item.pending_outbox_count)}</span></td>'
            f'<td class="num"><span class="badge {diag_cls}">'
            f"{_esc(item.active_diagnostics_count)}</span></td>"
            "<td>"
            f'<a class="btn" href="/workbench/tenants/{tid_url}/scorecard">Scorecard</a> '
            f'<a class="btn" href="/workbench/tenants/{tid_url}/onboarding">Onboarding</a> '
            f'<a class="btn btn-primary" href="/workbench/tenants/{tid_url}/triage">Triage</a>'
            "</td>"
            "</tr>"
        )
    tbody = "".join(rows) or (
        '<tr><td colspan="8" class="muted">No tenants ingested yet.</td></tr>'
    )
    body = (
        '<section class="card">\n'
        "  <h1>Tenant Directory</h1>\n"
        '  <p class="muted">Isolated per-tenant PostgreSQL RLS + Apache AGE workbenches.</p>\n'
        "  <table>\n"
        "    <thead><tr>"
        "<th>Tenant</th><th>Source</th><th>Locale</th>"
        '<th class="num">Unsigned (GL002)</th><th class="num">Open Triage</th>'
        '<th class="num">Pending Outbox</th><th class="num">Diagnostics</th>'
        "<th>Screens</th>"
        "</tr></thead>\n"
        f"    <tbody>{tbody}</tbody>\n"
        "  </table>\n"
        "</section>"
    )
    return _render_shell(
        title="Tenant Directory",
        body_html=body,
        active_tab="directory",
        auth_required=auth_required,
    )


def _render_scorecard_items(items: list[ScorecardLineItem], ccy: str) -> str:
    if not items:
        return '<p class="muted">No non-zero settled items in this period.</p>'
    rows = [
        "<tr>"
        f'<td class="mono">{_esc(it.external_event_ref)}</td>'
        f"<td>{_esc(it.external_agreement_ref)} ({_esc(it.priority_level)})</td>"
        f"<td>{_esc(it.service_timestamp.isoformat())}</td>"
        f'<td class="num">{_esc(it.net_hours)}h</td>'
        f'<td class="num">{_esc(ccy)} {_esc(it.net_economic_value)}</td>'
        f"<td><strong>{_esc(it.provenance_ref_label or it.provenance_entity_type or '-')}</strong>"
        f'<div class="muted">{_esc(it.provenance_excerpt)}</div></td>'
        "</tr>"
        for it in items
    ]
    return (
        "<table><thead><tr>"
        "<th>Event</th><th>Agreement</th><th>Service Timestamp</th>"
        '<th class="num">Net Hours</th><th class="num">Net Value</th><th>Provenance</th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


def render_scorecard_page(
    scorecard: DualColumnScorecardResponse,
    *,
    auth_required: bool = False,
) -> str:
    """Render Screen A: Dual-Column Executive ROI & QBR Scorecard."""
    ccy = scorecard.currency_code
    tid_url = quote(scorecard.tenant_id, safe="")
    p_start = quote(scorecard.period_start.isoformat(), safe="")
    p_end = quote(scorecard.period_end.isoformat(), safe="")
    fee_q = quote(str(scorecard.monthly_charter_fee), safe="")
    qs = f"?period_start={p_start}&amp;period_end={p_end}&amp;monthly_charter_fee={fee_q}"

    pure_mult = (
        f"{_esc(scorecard.pure_cash_fee_multiple)}x"
        if scorecard.pure_cash_fee_multiple is not None
        else "N/A"
    )
    guar_mult = (
        f"{_esc(scorecard.auditable_3x_guarantee_multiple)}x"
        if scorecard.auditable_3x_guarantee_multiple is not None
        else "N/A"
    )
    chain_cls = "badge-ok" if scorecard.chain_proof.valid else "badge-danger"
    chain_lbl = "VERIFIED" if scorecard.chain_proof.valid else "BROKEN"

    agr_rows = []
    for ag in scorecard.agreements:
        ehr_txt = f"{_esc(ccy)} {_esc(ag.actual_ehr)}/hr" if ag.actual_ehr is not None else "N/A"
        floor_badge = (
            '<span class="badge badge-danger">BELOW FLOOR</span>'
            if ag.below_target_ehr_floor
            else '<span class="badge badge-ok">OK</span>'
        )
        agr_rows.append(
            "<tr>"
            f"<td>{_esc(ag.external_agreement_ref)} ({_esc(ag.archetype)})</td>"
            f"<td>{_esc(ag.ruleset_status)}</td>"
            f'<td class="num">{_esc(ccy)} {_esc(ag.prorated_mrr)}</td>'
            f'<td class="num">{_esc(ag.absorbed_hours)}h</td>'
            f'<td class="num">{ehr_txt} {floor_badge}</td>'
            f'<td class="num">{_esc(ag.net_prepaid_burndown_hours)} / '
            f"{_esc(ag.prepaid_hours_cap)}h</td>"
            f'<td class="num">{_esc(ccy)} {_esc(ag.variation_hard_cash_value)}</td>'
            "</tr>"
        )
    agr_tbody = "".join(agr_rows) or (
        '<tr><td colspan="7" class="muted">No agreements found.</td></tr>'
    )

    body = (
        '<section class="card">\n'
        '  <div class="toolbar">\n'
        "    <h1>Screen A: Dual-Column Executive ROI Scorecard "
        f"({_esc(scorecard.tenant_id)})</h1>\n"
        f'    <a class="btn no-print" '
        f'href="/rpc/v1/workbench/tenants/{tid_url}/qbr_pack.html{qs}">'
        "Download Printable QBR HTML</a>\n"
        f'    <a class="btn no-print" '
        f'href="/rpc/v1/workbench/tenants/{tid_url}/qbr_pack.json{qs}">'
        "Download SHA-256 QBR JSON</a>\n"
        "  </div>\n"
        f'  <p class="muted">Window: {_esc(scorecard.period_start.isoformat())} to '
        f"{_esc(scorecard.period_end.isoformat())} ({_esc(scorecard.window_days)} days, "
        f"{_esc(scorecard.timezone_iana)}) · Prorated Charter Fee: {_esc(ccy)} "
        f"{_esc(scorecard.prorated_charter_fee)} · Hash Chain: "
        f'<span class="badge {chain_cls}">{chain_lbl} '
        f"({_esc(scorecard.chain_proof.checked_rows)} rows)</span></p>\n"
        "</section>\n"
        '<div class="grid-2">\n'
        '  <section class="card card-cash">\n'
        '    <div class="metric-label">Column A — Hard External Cash Recovery</div>\n'
        f'    <div class="metric-value">{_esc(ccy)} '
        f"{_esc(scorecard.column_a_hard_external_cash)}</div>\n"
        f'    <div class="muted">{_esc(scorecard.column_a_hard_cash_hours)}h billable '
        f"variations · Pure Cash Multiple: {pure_mult}</div>\n"
        "  </section>\n"
        '  <section class="card card-ops">\n'
        '    <div class="metric-label">'
        "Column B — Non-Cash Operational &amp; Retention Value</div>\n"
        f'    <div class="metric-value">{_esc(ccy)} '
        f"{_esc(scorecard.column_b_total_non_cash_value)}</div>\n"
        f'    <div class="muted">B1 Salaried Payroll Intercepted: {_esc(ccy)} '
        f"{_esc(scorecard.column_b1_intercepted_salaried_value)} "
        f"({_esc(scorecard.column_b1_intercepted_salaried_hours)}h) · "
        f"B2 Paper QBR Goodwill: {_esc(ccy)} {_esc(scorecard.column_b2_qbr_goodwill_value)} "
        f"({_esc(scorecard.column_b2_qbr_goodwill_hours)}h, excluded from 3x guarantee)</div>\n"
        "  </section>\n"
        "</div>\n"
        '<section class="card">\n'
        '  <div class="metric-label">Auditable 3x Charter Guarantee (Column A + Column B1 Only; '
        "0.00 Paper Goodwill)</div>\n"
        f'  <div class="metric-value">{_esc(ccy)} '
        f"{_esc(scorecard.auditable_3x_guarantee_value)} ({guar_mult})</div>\n"
        f'  <div class="muted">Covered AYCE Delivery: {_esc(scorecard.covered_ayce_net_hours)}h · '
        f"Period Prepaid Burndown: {_esc(scorecard.prepaid_burndown_net_hours)}h</div>\n"
        "</section>\n"
        '<section class="card">\n'
        "  <h2>Agreement Effective Hourly Rate (EHR) &amp; Prepaid Block Health</h2>\n"
        "  <table><thead><tr>"
        '<th>Agreement</th><th>GL002 Status</th><th class="num">Prorated MRR</th>'
        '<th class="num">Absorbed Hours</th><th class="num">Actual EHR</th>'
        '<th class="num">Cumulative Prepaid</th><th class="num">Hard Cash</th>'
        f"</tr></thead><tbody>{agr_tbody}</tbody></table>\n"
        "</section>\n"
        '<section class="card">\n'
        "  <h2>Column A — Hard External Cash Line Items</h2>\n"
        f"  {_render_scorecard_items(scorecard.column_a_items, ccy)}\n"
        "</section>\n"
        '<section class="card">\n'
        "  <h2>Column B1 — Intercepted Salaried Hours &amp; Column B2 — QBR Goodwill Memos</h2>\n"
        f"  {_render_scorecard_items(scorecard.column_b1_items + scorecard.column_b2_items, ccy)}\n"
        "</section>"
    )
    return _render_shell(
        title=f"Scorecard {scorecard.tenant_id}",
        body_html=body,
        tenant_id=scorecard.tenant_id,
        active_tab="scorecard",
        auth_required=auth_required,
    )


def render_onboarding_page(
    state: OnboardingStateResponse,
    *,
    auth_required: bool = False,
) -> str:
    """Render Screen B: Zero-SSH Onboarding, Clause Override, Studio Mapper & GL002 Sign-Off."""
    tid_esc = _esc(state.tenant_id)
    diag_html = ""
    if state.diagnostics:
        d_items = "".join(
            f"<li><strong>{_esc(d.code)}</strong> ({_esc(d.attachment_ref or '-')}): "
            f"{_esc(d.message)}</li>"
            for d in state.diagnostics
        )
        diag_html = (
            '<section class="banner-warn">\n'
            "  <strong>Active Ingestion Diagnostics</strong>\n"
            f"  <ul>{d_items}</ul>\n"
            '  <button type="button" class="btn" data-action="dismiss-diagnostics-btn" '
            f'data-tenant-id="{tid_esc}">Dismiss Resolved Warnings</button>\n'
            "</section>\n"
        )

    agr_rows = []
    agr_opts = []
    terms_opts = []
    for ag in state.agreements:
        ag_id_esc = _esc(ag.agreement_id)
        rc_json_str = json.dumps(
            {k: f"{v:.2f}" for k, v in sorted(ag.rate_card_matrix.items())},
            sort_keys=True,
        )
        sched_json_str = json.dumps(ag.rate_schedule, sort_keys=True)
        routing_json_str = json.dumps(ag.realization_routing, sort_keys=True)
        agr_opts.append(
            f'<option value="{ag_id_esc}">{_esc(ag.external_agreement_ref)} '
            f"({_esc(ag.archetype)})</option>"
        )
        terms_opts.append(
            f'<option value="{ag_id_esc}" '
            f'data-archetype="{_esc(ag.archetype)}" '
            f'data-mrr="{_esc(ag.monthly_mrr)}" '
            f'data-ehr-floor="{_esc(ag.target_ehr_floor)}" '
            f'data-prepaid-cap="{_esc(ag.prepaid_hours_cap)}" '
            f'data-rate-card="{_esc(rc_json_str)}" '
            f'data-rate-schedule="{_esc(sched_json_str)}" '
            f'data-realization-routing="{_esc(routing_json_str)}" '
            f'data-prepaid-cadence="{_esc(ag.prepaid_reset_cadence)}" '
            f'data-b1-covered="{"true" if ag.b1_value_covered_delivery else "false"}" '
            f'data-b1-salaried-rate="{_esc(ag.b1_covered_salaried_rate or "")}">'
            f"{_esc(ag.external_agreement_ref)} ({_esc(ag.archetype)})</option>"
        )
        status_badge = (
            '<span class="badge badge-ok">SDM_SIGNED_OFF</span>'
            if ag.ruleset_status == "SDM_SIGNED_OFF"
            else '<span class="badge badge-warn">DRAFT_UNVERIFIED</span>'
        )
        btn_html = (
            f'<button type="button" class="btn btn-primary" '
            f'data-action="sign-off-agreement-btn" data-tenant-id="{tid_esc}" '
            f'data-agreement-id="{ag_id_esc}">Sign Off (Unlock GL002)</button>'
            if ag.ruleset_status != "SDM_SIGNED_OFF"
            else f'<span class="muted">Signed by {_esc(ag.signed_off_by or "-")}</span>'
        )
        agr_rows.append(
            "<tr>"
            f"<td>{_esc(ag.external_agreement_ref)}</td>"
            f"<td>{_esc(ag.archetype)}</td>"
            f'<td class="num">{_esc(state.currency_code)} {_esc(ag.monthly_mrr)}</td>'
            f'<td class="num">{_esc(ag.clause_count)}</td>'
            f"<td>{status_badge}</td>"
            f"<td>{btn_html}</td>"
            "</tr>"
        )

    terms_card_html = ""
    if state.agreements:
        first_ag = state.agreements[0]
        first_rc = json.dumps(
            {k: f"{v:.2f}" for k, v in sorted(first_ag.rate_card_matrix.items())},
            indent=2,
            sort_keys=True,
        )
        first_sched = json.dumps(first_ag.rate_schedule, indent=2, sort_keys=True)
        first_routing = json.dumps(first_ag.realization_routing, indent=2, sort_keys=True)
        arch_options = "".join(
            f'<option value="{a}"{" selected" if a == first_ag.archetype else ""}>{a}</option>'
            for a in ("AYCE", "PREPAID_BLOCK", "RETAINER", "TM")
        )
        cadence_options = "".join(
            f'<option value="{c}"{" selected" if c == first_ag.prepaid_reset_cadence else ""}>'
            f"{c}</option>"
            for c in ("MONTHLY", "AGREEMENT_TERM")
        )
        b1_checked = " checked" if first_ag.b1_value_covered_delivery else ""
        terms_card_html = (
            '<section class="card">\n'
            "  <h2>Verify / Edit Agreement Commercial Terms &amp; Rate Card</h2>\n"
            f'  <form data-action="agreement-terms-form" data-tenant-id="{tid_esc}">\n'
            '    <div class="form-row"><label>Target Agreement</label>'
            f'<select name="agreement_id">{"".join(terms_opts)}</select></div>\n'
            '    <div class="form-row"><label>Archetype</label>'
            f'<select name="archetype">{arch_options}</select></div>\n'
            '    <div class="form-row"><label>Prepaid Hours Cap</label>'
            f'<input type="text" name="prepaid_hours_cap" class="mono" '
            f'value="{_esc(first_ag.prepaid_hours_cap)}"></div>\n'
            '    <div class="form-row"><label>Prepaid Reset Cadence</label>'
            f'<select name="prepaid_reset_cadence">{cadence_options}</select></div>\n'
            '    <div class="form-row"><label>Monthly MRR</label>'
            f'<input type="text" name="monthly_mrr" class="mono" '
            f'value="{_esc(first_ag.monthly_mrr)}"></div>\n'
            '    <div class="form-row"><label>Target EHR Floor</label>'
            f'<input type="text" name="target_ehr_floor" class="mono" '
            f'value="{_esc(first_ag.target_ehr_floor)}"></div>\n'
            '    <div class="form-row"><label><input type="checkbox" '
            f'name="b1_value_covered_delivery"{b1_checked}> '
            "Opt-in Column B1 salaried accounting on covered/prepaid delivery</label></div>\n"
            '    <div class="form-row"><label>B1 Covered Salaried Rate Override (optional)</label>'
            f'<input type="text" name="b1_covered_salaried_rate" class="mono" '
            f'value="{_esc(first_ag.b1_covered_salaried_rate or "")}"></div>\n'
            '    <div class="form-row"><label>Rate Card Matrix JSON</label>'
            f'<textarea name="rate_card_json" class="mono">{_esc(first_rc)}</textarea></div>\n'
            '    <div class="form-row"><label>Time-Windowed Rate Schedule JSON Array</label>'
            f'<textarea name="rate_schedule_json" class="mono">'
            f"{_esc(first_sched)}</textarea></div>\n"
            '    <div class="form-row"><label>Realization Routing JSON</label>'
            f'<textarea name="realization_routing_json" class="mono">'
            f"{_esc(first_routing)}</textarea></div>\n"
            '    <button type="submit" class="btn btn-primary">'
            "Save Verified Terms (Demotes Sign-Off on Change)</button>\n"
            "  </form>\n"
            "</section>\n"
        )

    clause_rows = (
        "".join(
            "<tr>"
            f'<td><input type="checkbox" class="supersede-clause-box" '
            f'value="{_esc(cl.entity_uid)}"></td>'
            f"<td>{_esc(cl.clause_code)}</td>"
            f"<td>{_esc(cl.clause_category)} ({_esc(cl.language)})</td>"
            f"<td>{_esc(cl.sanitized_text)}</td>"
            "</tr>"
            for cl in state.clauses
        )
        or '<tr><td colspan="4" class="muted">No active clauses extracted yet.</td></tr>'
    )

    default_mapping = (
        state.studio_mappings[0].model_dump(mode="json")
        if state.studio_mappings
        else {
            "source_model": "helpdesk.ticket",
            "field_aliases": {},
            "value_maps": {},
            "defaults": {},
        }
    )

    body = (
        f"{diag_html}"
        '<section class="card">\n'
        '  <div class="toolbar">\n'
        f"    <h1>Screen B: Zero-SSH Onboarding &amp; GL002 Sign-Off ({tid_esc})</h1>\n"
        '    <label for="wb-actor-input">SDM Actor:</label>\n'
        '    <input id="wb-actor-input" type="text" value="sdm@msp" class="mono">\n'
        "  </div>\n"
        f'  <p class="muted">Calendar: {_esc(state.work_calendar_code)} · '
        f"Timezone: {_esc(state.timezone_iana)} · Required Clearances: "
        f"{_esc(', '.join(state.required_clearances) or 'None')}</p>\n"
        "  <table><thead><tr>"
        '<th>Agreement</th><th>Archetype</th><th class="num">MRR</th>'
        '<th class="num">Clauses</th><th>Status</th><th>Action</th>'
        f"</tr></thead><tbody>{''.join(agr_rows)}</tbody></table>\n"
        "</section>\n"
        f"{terms_card_html}"
        '<div class="grid-2">\n'
        '  <section class="card">\n'
        "    <h2>Upload Bilingual (.txt/.md) Contract Rider or Supersede Clauses</h2>\n"
        f'    <form data-action="rider-upload-form" data-tenant-id="{tid_esc}">\n'
        '      <div class="form-row"><label>Target Agreement</label>'
        f'<select name="agreement_id">{"".join(agr_opts)}</select></div>\n'
        '      <div class="form-row"><label>Rider Slug</label>'
        '<input type="text" name="rider_slug" value="rider_01"></div>\n'
        '      <div class="form-row"><label>Local .txt/.md File (&lt;= 512 KiB)</label>'
        '<input type="file" accept=".txt,.md"></div>\n'
        '      <div class="form-row"><label>Or Paste Rider Text</label>'
        '<textarea name="raw_text"></textarea></div>\n'
        '      <div class="form-row"><label><input type="checkbox" '
        'name="override_matching_clause_codes"> Override base-MSA clauses with matching '
        "clause_code</label></div>\n"
        '      <div class="form-row"><label><input type="checkbox" '
        'name="clear_pdf_diagnostics" checked> Clear scanned-PDF warnings</label></div>\n'
        '      <input type="hidden" name="attachment_ref" value="">\n'
        '      <button type="submit" class="btn btn-primary">Ingest Rider JSON</button>\n'
        "    </form>\n"
        "  </section>\n"
        '  <section class="card">\n'
        "    <h2>Declarative x_studio_* Field Mapper &amp; Runbook Seeder</h2>\n"
        f'    <form data-action="studio-mapping-form" data-tenant-id="{tid_esc}">\n'
        '      <div class="form-row"><label>StudioMappingSpec JSON</label>'
        f'<textarea name="mapping_json" class="mono">'
        f"{_esc(json.dumps(default_mapping, indent=2))}</textarea></div>\n"
        '      <button type="submit" class="btn">Save Studio Mapping</button>\n'
        "    </form>\n"
        f'    <form data-action="runbook-upload-form" data-tenant-id="{tid_esc}">\n'
        '      <div class="form-row"><label>Runbooks JSON Array (&lt;= 512 KiB)</label>'
        '<input type="file" accept=".json"><textarea name="runbooks_json" class="mono">'
        "[]</textarea></div>\n"
        '      <button type="submit" class="btn">Upsert Runbooks</button>\n'
        "    </form>\n"
        "  </section>\n"
        "</div>\n"
        '<section class="card">\n'
        "  <h2>Declarative SOP Predicates (GL010 SAVEPOINT Rules)</h2>\n"
        "  <table><thead><tr>"
        "<th>Rule Code</th><th>Scope</th><th>Status</th><th>Effect</th>"
        "<th>Buckets</th><th>Remediation Hint</th><th>Action</th>"
        "</tr></thead><tbody>"
        + (
            "".join(
                "<tr>"
                f'<td class="mono">{_esc(sp.sop_rule_code)}</td>'
                f'<td class="mono">{_esc(sp.agreement_id or "TENANT-WIDE")}</td>'
                f'<td><span class="badge '
                + (
                    "badge-ok"
                    if sp.status == "SDM_SIGNED_OFF"
                    else ("badge-danger" if sp.status == "REVOKED" else "badge-warn")
                )
                + f'">{_esc(sp.status)}</span></td>'
                f'<td class="mono">{_esc(sp.effect)}</td>'
                f'<td class="mono">{_esc(", ".join(sp.applies_to_buckets))}</td>'
                f"<td>{_esc(sp.remediation_hint)}</td>"
                "<td>"
                + (
                    f'<button type="button" class="btn btn-primary" '
                    f'data-action="approve-sop-predicate-btn" data-tenant-id="{tid_esc}" '
                    f'data-predicate-id="{_esc(sp.predicate_id)}">Approve (Arm GL010)</button> '
                    if sp.status == "DRAFT"
                    else ""
                )
                + (
                    f'<button type="button" class="btn" '
                    f'data-action="revoke-sop-predicate-btn" data-tenant-id="{tid_esc}" '
                    f'data-predicate-id="{_esc(sp.predicate_id)}">Revoke</button>'
                    if sp.status != "REVOKED"
                    else '<span class="muted">Revoked</span>'
                )
                + "</td></tr>"
                for sp in state.sop_predicates
            )
            or (
                '<tr><td colspan="7" class="muted">'
                "No declarative SOP predicates configured.</td></tr>"
            )
        )
        + "</tbody></table>\n"
        f'  <form data-action="sop-predicate-form" data-tenant-id="{tid_esc}">\n'
        '    <div class="form-row"><label>Upsert Draft SOP Predicate JSON</label>'
        '<textarea name="sop_predicate_json" class="mono">'
        + _esc(
            json.dumps(
                {
                    "sop_rule_code": "SOP-SCOPE-ROUTINE",
                    "source_doc_sha256": "0" * 64,
                    "applies_to_buckets": ["VARIATION_DRAFT_OR_APPROVED"],
                    "condition_ast": {
                        "op": "field_eq",
                        "source": "custom_fields",
                        "key": "work_scope",
                        "value": "in_scope_routine",
                    },
                    "effect": "FORBID_BUCKET",
                    "effect_params": {},
                    "remediation_hint": (
                        "Ticket scope is routine in-scope maintenance; "
                        "book COVERED_AYCE_DELIVERY or abstain."
                    ),
                },
                indent=2,
            )
        )
        + "</textarea></div>\n"
        '    <button type="submit" class="btn">Upsert Draft SOP Predicate</button>\n'
        "  </form>\n"
        "</section>\n"
        '<section class="card">\n'
        "  <h2>Active Contract Clauses (Check rows to supersede on next Rider submission)</h2>\n"
        "  <table><thead><tr>"
        "<th>Supersede</th><th>Code</th><th>Category</th><th>Sanitized Text</th>"
        f"</tr></thead><tbody>{clause_rows}</tbody></table>\n"
        "</section>"
    )
    return _render_shell(
        title=f"Onboarding {state.tenant_id}",
        body_html=body,
        tenant_id=state.tenant_id,
        active_tab="onboarding",
        auth_required=auth_required,
    )


def render_triage_page(
    state: TriageWorkbenchStateResponse,
    *,
    auth_required: bool = False,
) -> str:
    """Render Screen C: <10-Minute Batch Triage, Auto-Discovery & [60-Second Undo] Bar."""
    tid_esc = _esc(state.tenant_id)
    spike = state.spike_status
    spike_html = (
        '<section class="banner-danger">\n'
        "  <strong>&gt;2-Sigma Ticket Volume Spike — SLA Review Paused</strong>\n"
        f"  <div>Local Date {_esc(spike.anchor_local_date)} ({_esc(spike.timezone_iana)}): "
        f"{_esc(spike.today_ticket_count)} tickets vs threshold "
        f"{_esc(spike.spike_threshold_count)} (mean {_esc(round(spike.baseline_mean_daily, 2))}, "
        f"stddev {_esc(round(spike.baseline_stddev_daily, 2))}).</div>\n"
        "</section>\n"
        if spike.sla_review_paused_spike
        else ""
    )

    undo_cards = []
    for ur in state.undoable_rules:
        cd_sec = ur.min_seconds_until_dispatch
        cd_html = (
            f'<span class="badge badge-warn" data-countdown-seconds="{_esc(cd_sec)}">'
            f"{_esc(cd_sec)}s grace remaining</span>"
            if cd_sec is not None
            else '<span class="badge">Post-grace (retraction note on undo)</span>'
        )
        undo_cards.append(
            '<div class="banner-warn toolbar">'
            f"<strong>Active Rule: {_esc(ur.rule_slug)}</strong> "
            f"({_esc(ur.target_bucket)} · {_esc(ur.active_batch_count)} batches · "
            f"{_esc(ur.pending_outbox_count)} pending notes) {cd_html} "
            '<span class="badge">'
            "60s Outbox Cancel Grace · Post-Dispatch Retraction &amp; Ledger Reversal"
            "</span> "
            '<button type="button" class="btn btn-danger" data-action="undo-rule-btn" '
            f'data-tenant-id="{tid_esc}" data-rule-slug="{_esc(ur.rule_slug)}" '
            f'data-rule-uid="{_esc(ur.rule_entity_uid)}">'
            "[60-Second Undo Last Rule]</button>"
            "</div>"
        )

    item_rows = []
    for item in state.triage_items:
        tid_item = _esc(item.triage_id)
        item_label = item.rule_slug or item.episode_id or str(item.event_id or item.triage_id)
        item_rows.append(
            "<tr>"
            f'<td><input type="checkbox" class="triage-select-box" value="{tid_item}"></td>'
            f'<td><span class="badge">{_esc(item.queue_kind)}</span></td>'
            f"<td><strong>{_esc(item_label)}</strong>"
            f'<div class="mono muted">{_esc(json.dumps(item.proposed_payload))}</div></td>'
            f"<td>{_esc(item.status)}</td>"
            "<td>"
            f'<button type="button" class="btn btn-primary" data-action="single-approve-btn" '
            f'data-tenant-id="{tid_esc}" data-triage-id="{tid_item}">Approve</button> '
            f'<button type="button" class="btn" data-action="single-reject-btn" '
            f'data-tenant-id="{tid_esc}" data-triage-id="{tid_item}">Reject</button>'
            "</td>"
            "</tr>"
        )
    tbody = "".join(item_rows) or (
        '<tr><td colspan="5" class="muted">No open triage items.</td></tr>'
    )

    body = (
        f"{spike_html}"
        f"{''.join(undo_cards)}"
        '<section class="card">\n'
        '  <div class="toolbar">\n'
        f"    <h1>Screen C: Daily Batch Triage &amp; Auto-Discovery ({tid_esc})</h1>\n"
        '    <input id="wb-actor-input" type="text" value="sdm@msp" class="mono">\n'
        '    <button type="button" class="btn btn-primary" data-action="batch-approve-btn" '
        f'data-tenant-id="{tid_esc}">Batch Approve Selected</button>\n'
        '    <button type="button" class="btn" data-action="batch-reject-btn" '
        f'data-tenant-id="{tid_esc}">Batch Reject Selected</button>\n'
        '    <button type="button" class="btn" data-action="run-discovery-btn" '
        f'data-tenant-id="{tid_esc}">Mine Company Brain Rules</button>\n'
        '    <button type="button" class="btn" data-action="drain-outbox-btn" '
        f'data-tenant-id="{tid_esc}">Drain Outbox '
        f"({_esc(state.pending_outbox_total)} pending)</button>\n"
        "  </div>\n"
        "  <table><thead><tr>"
        '<th><input type="checkbox" data-action="select-all-triage"></th>'
        "<th>Kind</th><th>Escaped Evidence &amp; Proposal</th><th>Status</th><th>Action</th>"
        f"</tr></thead><tbody>{tbody}</tbody></table>\n"
        "</section>"
    )
    return _render_shell(
        title=f"Triage {state.tenant_id}",
        body_html=body,
        tenant_id=state.tenant_id,
        active_tab="triage",
        auth_required=auth_required,
    )
