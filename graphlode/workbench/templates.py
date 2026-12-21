"""Jinja2 auto-escaped server-side Workbench HTML builders (CSP-safe, offline, zero inline JS)."""

from __future__ import annotations

import difflib
import json
import re
from typing import Any
from urllib.parse import quote

from jinja2 import Environment, StrictUndefined

from graphlode.brain.models import BrainWorkbenchStateResponse, DomainSkillRecord
from graphlode.workbench.models import (
    DualColumnScorecardResponse,
    OnboardingStateResponse,
    TenantDirectoryResponse,
    TriageWorkbenchStateResponse,
)
from graphlode.workbench.scorecard import QBR_REPORT_STYLE_CSS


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


def _urlencode_path(value: Any) -> str:
    return quote(str(value), safe="")


def _to_pretty_json(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True)


def _to_compact_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


_JINJA_ENV = Environment(
    autoescape=True,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)
_JINJA_ENV.filters["urlq"] = _urlencode_path
_JINJA_ENV.filters["pretty_json"] = _to_pretty_json
_JINJA_ENV.filters["compact_json"] = _to_compact_json

_DEFAULT_SOP_DRAFT_JSON = json.dumps(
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
            "Ticket scope is routine in-scope maintenance; book COVERED_AYCE_DELIVERY or abstain."
        ),
    },
    indent=2,
)

_SHELL_HEAD = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{{ title }} — Graphlode Company Brain</title>
  <link rel="stylesheet" href="/workbench/static/workbench.css">
  <script src="/workbench/static/htmx.min.js" defer></script>
  <script src="/workbench/static/workbench.js" defer></script>
</head>
<body>
  <header class="topbar">
    <div><span class="brand">Graphlode Company Brain</span></div>
    <nav>
      <a href="/workbench" class="{{ 'active' if active_tab == 'directory' else '' }}">Directory</a>
      {% if tenant_id is not none %}
      <a href="/workbench/tenants/{{ tenant_id | urlq }}/brain" class="{{ 'active' if active_tab == 'brain' else '' }}">Company Brain ({{ tenant_id }})</a>
      <a href="/workbench/tenants/{{ tenant_id | urlq }}/scorecard" class="{{ 'active' if active_tab == 'scorecard' else '' }}">Legacy: Scorecard</a>
      <a href="/workbench/tenants/{{ tenant_id | urlq }}/onboarding" class="{{ 'active' if active_tab == 'onboarding' else '' }}">Legacy: Onboarding</a>
      <a href="/workbench/tenants/{{ tenant_id | urlq }}/triage" class="{{ 'active' if active_tab == 'triage' else '' }}">Legacy: Triage &amp; Undo</a>
      {% endif %}
    </nav>
    <div>
      {% if operator_actor %}
      <span class="badge">{{ operator_actor }} ({{ operator_role }})</span>
      {% endif %}
      {% if auth_required %}
      <button type="button" class="btn no-print" data-action="logout-btn">Sign Out</button>
      {% endif %}
    </div>
  </header>
  <main class="container">
    <div id="wb-status" class="status-toast" aria-live="polite"></div>
"""

_SHELL_FOOT = """  </main>
</body>
</html>
"""

_LOGIN_TEMPLATE = _JINJA_ENV.from_string(
    _SHELL_HEAD
    + """    <section class="card login-box">
      <h1>Graphlode Operator Authentication</h1>
      <p class="muted">Sign in with your operator credentials or internal RPC token to establish an HttpOnly SameSite=Strict session cookie (zero URL query tokens).</p>
      <form data-action="login-form" data-next-path="{{ safe_next }}">
        <div class="form-row">
          <label for="wb-username-input">Operator Username (optional if using RPC token)</label>
          <input id="wb-username-input" name="username" type="text" autocomplete="username">
        </div>
        <div class="form-row">
          <label for="wb-password-input">Operator Password</label>
          <input id="wb-password-input" name="password" type="password" autocomplete="current-password">
        </div>
        <div class="form-row">
          <label for="wb-token-input">Or X-Graphlode-Internal-Token</label>
          <input id="wb-token-input" name="token" type="password" autocomplete="off">
        </div>
        <button type="submit" class="btn btn-primary">Authenticate Session</button>
      </form>
    </section>
"""
    + _SHELL_FOOT
)

_DIRECTORY_TEMPLATE = _JINJA_ENV.from_string(
    _SHELL_HEAD
    + """    <section class="card">
      <h1>Company Brain Workspace Directory</h1>
      <p class="muted">Isolated per-tenant PostgreSQL 17 FORCE RLS Two-Tier Hybrid Graphs, Policy Firewalls &amp; Legacy Commercial Ledgers.</p>
      <table>
        <thead><tr>
          <th>Tenant</th><th>Source</th><th>Locale</th>
          <th class="num">Unsigned (GL002)</th><th class="num">Open Triage</th>
          <th class="num">Pending Outbox</th><th class="num">Diagnostics</th>
          <th>Workspaces</th>
        </tr></thead>
        <tbody>
          {% if directory.tenants %}
          {% for item in directory.tenants %}
          <tr>
            <td class="mono">{{ item.tenant_id }}</td>
            <td>{{ item.external_system }} / {{ item.external_tenant_ref }}</td>
            <td>{{ item.currency_code }} · {{ item.timezone_iana }}</td>
            <td class="num"><span class="badge {{ 'badge-warn' if item.unsigned_agreements_count > 0 else 'badge-ok' }}">{{ item.unsigned_agreements_count }}</span></td>
            <td class="num"><span class="badge">{{ item.open_triage_count }}</span></td>
            <td class="num"><span class="badge">{{ item.pending_outbox_count }}</span></td>
            <td class="num"><span class="badge {{ 'badge-danger' if item.active_diagnostics_count > 0 else 'badge-ok' }}">{{ item.active_diagnostics_count }}</span></td>
            <td>
              <a class="btn btn-primary" href="/workbench/tenants/{{ item.tenant_id | urlq }}/brain">Company Brain</a>
              <a class="btn" href="/workbench/tenants/{{ item.tenant_id | urlq }}/scorecard">Scorecard</a>
              <a class="btn" href="/workbench/tenants/{{ item.tenant_id | urlq }}/onboarding">Onboarding</a>
              <a class="btn" href="/workbench/tenants/{{ item.tenant_id | urlq }}/triage">Triage</a>
            </td>
          </tr>
          {% endfor %}
          {% else %}
          <tr><td colspan="8" class="muted">No tenants ingested yet.</td></tr>
          {% endif %}
        </tbody>
      </table>
    </section>
"""
    + _SHELL_FOOT
)

_SCORECARD_TEMPLATE = _JINJA_ENV.from_string(
    _SHELL_HEAD
    + """    {% macro render_items(items, ccy) %}
      {% if not items %}
      <p class="muted">No non-zero settled items in this period.</p>
      {% else %}
      <table>
        <thead><tr>
          <th>Event</th><th>Agreement</th><th>Service Timestamp</th>
          <th class="num">Net Hours</th><th class="num">Net Value</th><th>Provenance</th>
        </tr></thead>
        <tbody>
          {% for it in items %}
          <tr>
            <td class="mono">{{ it.external_event_ref }}</td>
            <td>{{ it.external_agreement_ref }} ({{ it.priority_level }})</td>
            <td>{{ it.service_timestamp.isoformat() }}</td>
            <td class="num">{{ it.net_hours }}h</td>
            <td class="num">{{ ccy }} {{ it.net_economic_value }}</td>
            <td><strong>{{ it.provenance_ref_label or it.provenance_entity_type or '-' }}</strong><div class="muted">{{ it.provenance_excerpt }}</div></td>
          </tr>
          {% endfor %}
        </tbody>
      </table>
      {% endif %}
    {% endmacro %}
    <section class="card">
      <div class="toolbar">
        <h1>Screen A: Dual-Column Executive ROI Scorecard ({{ scorecard.tenant_id }})</h1>
        <a class="btn no-print" href="/rpc/v1/workbench/tenants/{{ scorecard.tenant_id | urlq }}/qbr_pack.html{{ qs }}">Download Printable QBR HTML</a>
        <a class="btn no-print" href="/rpc/v1/workbench/tenants/{{ scorecard.tenant_id | urlq }}/qbr_pack.json{{ qs }}">Download SHA-256 QBR JSON</a>
      </div>
      <p class="muted">Window: {{ scorecard.period_start.isoformat() }} to {{ scorecard.period_end.isoformat() }} ({{ scorecard.window_days }} days, {{ scorecard.timezone_iana }}) · Prorated Charter Fee: {{ ccy }} {{ scorecard.prorated_charter_fee }} · Hash Chain: <span class="badge {{ 'badge-ok' if scorecard.chain_proof.valid else 'badge-danger' }}">{{ 'VERIFIED' if scorecard.chain_proof.valid else 'BROKEN' }} ({{ scorecard.chain_proof.checked_rows }} rows)</span></p>
    </section>
    <div class="grid-2">
      <section class="card card-cash">
        <div class="metric-label">Column A — Hard External Cash Recovery</div>
        <div class="metric-value">{{ ccy }} {{ scorecard.column_a_hard_external_cash }}</div>
        <div class="muted">{{ scorecard.column_a_hard_cash_hours }}h billable variations · Pure Cash Multiple: {{ pure_mult }}</div>
      </section>
      <section class="card card-ops">
        <div class="metric-label">Column B — Non-Cash Operational &amp; Retention Value</div>
        <div class="metric-value">{{ ccy }} {{ scorecard.column_b_total_non_cash_value }}</div>
        <div class="muted">B1 Salaried Payroll Intercepted (Out-of-Scope): {{ ccy }} {{ scorecard.column_b1_intercepted_salaried_value }} ({{ scorecard.column_b1_intercepted_salaried_hours }}h) · B2 Paper QBR Goodwill: {{ ccy }} {{ scorecard.column_b2_qbr_goodwill_value }} ({{ scorecard.column_b2_qbr_goodwill_hours }}h, excluded from 3x guarantee)</div>
      </section>
    </div>
    <section class="card">
      <div class="metric-label">Auditable 3x Charter Guarantee (Column A + Column B1 Out-of-Scope Only; 0.00 Paper Goodwill)</div>
      <div class="metric-value">{{ ccy }} {{ scorecard.auditable_3x_guarantee_value }} ({{ guar_mult }})</div>
      <div class="muted">Covered AYCE Delivery: {{ scorecard.covered_ayce_net_hours }}h · Period Prepaid Burndown: {{ scorecard.prepaid_burndown_net_hours }}h · Opt-In Covered Delivery Salaried Memo (excluded from 3x guarantee): {{ ccy }} {{ scorecard.covered_delivery_salaried_memo_value }} ({{ scorecard.covered_delivery_salaried_memo_hours }}h)</div>
    </section>
    <section class="card">
      <h2>Agreement Effective Hourly Rate (EHR) &amp; Prepaid Block Health</h2>
      <table>
        <thead><tr>
          <th>Agreement</th><th>GL002 Status</th><th class="num">Prorated MRR</th>
          <th class="num">Absorbed Hours</th><th class="num">Actual EHR</th>
          <th class="num">Cumulative Prepaid</th><th class="num">Hard Cash</th>
        </tr></thead>
        <tbody>
          {% if scorecard.agreements %}
          {% for ag in scorecard.agreements %}
          <tr>
            <td>{{ ag.external_agreement_ref }} ({{ ag.archetype }})</td>
            <td>{{ ag.ruleset_status }}</td>
            <td class="num">{{ ccy }} {{ ag.prorated_mrr }}</td>
            <td class="num">{{ ag.absorbed_hours }}h</td>
            <td class="num">{% if ag.actual_ehr is not none %}{{ ccy }} {{ ag.actual_ehr }}/hr{% else %}N/A{% endif %} <span class="badge {{ 'badge-danger' if ag.below_target_ehr_floor else 'badge-ok' }}">{{ 'BELOW FLOOR' if ag.below_target_ehr_floor else 'OK' }}</span></td>
            <td class="num">{{ ag.net_prepaid_burndown_hours }} / {{ ag.prepaid_hours_cap }}h</td>
            <td class="num">{{ ccy }} {{ ag.variation_hard_cash_value }}</td>
          </tr>
          {% endfor %}
          {% else %}
          <tr><td colspan="7" class="muted">No agreements found.</td></tr>
          {% endif %}
        </tbody>
      </table>
    </section>
    <section class="card">
      <h2>Column A — Hard External Cash Line Items</h2>
      {{ render_items(scorecard.column_a_items, ccy) }}
    </section>
    <section class="card">
      <h2>Column B1 — Intercepted Salaried Hours &amp; Column B2 — QBR Goodwill Memos</h2>
      {{ render_items(b1_b2_items, ccy) }}
    </section>
"""
    + _SHELL_FOOT
)

_ONBOARDING_TEMPLATE = _JINJA_ENV.from_string(
    _SHELL_HEAD
    + """    {% if state.diagnostics %}
    <section class="banner-warn">
      <strong>Active Ingestion Diagnostics</strong>
      <ul>
        {% for d in state.diagnostics %}
        <li><strong>{{ d.code }}</strong> ({{ d.attachment_ref or '-' }}): {{ d.message }}</li>
        {% endfor %}
      </ul>
      {% if is_admin %}
      <button type="button" class="btn" data-action="dismiss-diagnostics-btn" data-tenant-id="{{ state.tenant_id }}">Dismiss Resolved Warnings</button>
      {% endif %}
    </section>
    {% endif %}
    <section class="card">
      <div class="toolbar">
        <h1>Screen B: Zero-SSH Onboarding &amp; GL002 Sign-Off ({{ state.tenant_id }})</h1>
        <label for="wb-actor-input">SDM Actor:</label>
        <input id="wb-actor-input" type="text" value="{{ actor_default }}" class="mono"{% if actor_readonly %} readonly{% endif %}>
      </div>
      <p class="muted">Calendar: {{ state.work_calendar_code }} · Timezone: {{ state.timezone_iana }} · Required Clearances: {{ required_clearances_label }}</p>
      <table>
        <thead><tr>
          <th>Agreement</th><th>Archetype</th><th class="num">MRR</th>
          <th class="num">Clauses</th><th>Status</th><th>Action</th>
        </tr></thead>
        <tbody>
          {% for ag in state.agreements %}
          <tr>
            <td>{{ ag.external_agreement_ref }}</td>
            <td>{{ ag.archetype }}</td>
            <td class="num">{{ state.currency_code }} {{ ag.monthly_mrr }}</td>
            <td class="num">{{ ag.clause_count }}</td>
            <td><span class="badge {{ 'badge-ok' if ag.ruleset_status == 'SDM_SIGNED_OFF' else 'badge-warn' }}">{{ ag.ruleset_status }}</span></td>
            <td>
              {% if ag.ruleset_status != 'SDM_SIGNED_OFF' and is_admin %}
              <button type="button" class="btn btn-primary" data-action="sign-off-agreement-btn" data-tenant-id="{{ state.tenant_id }}" data-agreement-id="{{ ag.agreement_id }}">Sign Off (Unlock GL002)</button>
              {% elif ag.ruleset_status != 'SDM_SIGNED_OFF' %}
              <span class="muted">Pending SDM_ADMIN Sign-Off</span>
              {% else %}
              <span class="muted">Signed by {{ ag.signed_off_by or '-' }}</span>
              {% endif %}
            </td>
          </tr>
          {% endfor %}
        </tbody>
      </table>
    </section>
    {% if first_ag is not none %}
    <section class="card">
      <h2>Verify / Edit Agreement Commercial Terms &amp; Rate Card</h2>
      <form data-action="agreement-terms-form" data-tenant-id="{{ state.tenant_id }}">
        <div class="form-row"><label>Target Agreement</label>
          <select name="agreement_id">
            {% for ag in agreements_view %}
            <option value="{{ ag.agreement_id }}" data-archetype="{{ ag.archetype }}" data-mrr="{{ ag.monthly_mrr }}" data-ehr-floor="{{ ag.target_ehr_floor }}" data-prepaid-cap="{{ ag.prepaid_hours_cap }}" data-rate-card="{{ ag.rc_json }}" data-rate-schedule="{{ ag.sched_json }}" data-realization-routing="{{ ag.routing_json }}" data-prepaid-cadence="{{ ag.prepaid_reset_cadence }}" data-b1-covered="{{ 'true' if ag.b1_value_covered_delivery else 'false' }}" data-b1-salaried-rate="{{ ag.b1_covered_salaried_rate }}">{{ ag.external_agreement_ref }} ({{ ag.archetype }})</option>
            {% endfor %}
          </select>
        </div>
        <div class="form-row"><label>Archetype</label>
          <select name="archetype">
            {% for a in archetypes %}
            <option value="{{ a }}"{% if a == first_ag.archetype %} selected{% endif %}>{{ a }}</option>
            {% endfor %}
          </select>
        </div>
        <div class="form-row"><label>Prepaid Hours Cap</label><input type="text" name="prepaid_hours_cap" class="mono" value="{{ first_ag.prepaid_hours_cap }}"></div>
        <div class="form-row"><label>Prepaid Reset Cadence</label>
          <select name="prepaid_reset_cadence">
            {% for c in cadences %}
            <option value="{{ c }}"{% if c == first_ag.prepaid_reset_cadence %} selected{% endif %}>{{ c }}</option>
            {% endfor %}
          </select>
        </div>
        <div class="form-row"><label>Monthly MRR</label><input type="text" name="monthly_mrr" class="mono" value="{{ first_ag.monthly_mrr }}"></div>
        <div class="form-row"><label>Target EHR Floor</label><input type="text" name="target_ehr_floor" class="mono" value="{{ first_ag.target_ehr_floor }}"></div>
        <div class="form-row"><label><input type="checkbox" name="b1_value_covered_delivery"{% if first_ag.b1_value_covered_delivery %} checked{% endif %}> Opt-in salaried delivery memo accounting on covered/prepaid delivery</label></div>
        <div class="form-row"><label>B1 Covered Salaried Rate Override (optional)</label><input type="text" name="b1_covered_salaried_rate" class="mono" value="{{ first_ag.b1_covered_salaried_rate or '' }}"></div>
        <div class="form-row"><label>Rate Card Matrix JSON</label><textarea name="rate_card_json" class="mono">{{ first_rc }}</textarea></div>
        <div class="form-row"><label>Time-Windowed Rate Schedule JSON Array</label><textarea name="rate_schedule_json" class="mono">{{ first_sched }}</textarea></div>
        <div class="form-row"><label>Realization Routing JSON</label><textarea name="realization_routing_json" class="mono">{{ first_routing }}</textarea></div>
        {% if is_admin %}
        <button type="submit" class="btn btn-primary">Save Verified Terms (Demotes Sign-Off on Change)</button>
        {% endif %}
      </form>
    </section>
    {% endif %}
    <div class="grid-2">
      <section class="card">
        <h2>Upload Bilingual (.txt/.md) Contract Rider or Supersede Clauses</h2>
        <form data-action="rider-upload-form" data-tenant-id="{{ state.tenant_id }}">
          <div class="form-row"><label>Target Agreement</label>
            <select name="agreement_id">
              {% for ag in state.agreements %}
              <option value="{{ ag.agreement_id }}">{{ ag.external_agreement_ref }} ({{ ag.archetype }})</option>
              {% endfor %}
            </select>
          </div>
          <div class="form-row"><label>Rider Slug</label><input type="text" name="rider_slug" value="rider_01"></div>
          <div class="form-row"><label>Local .txt/.md File (&lt;= 512 KiB)</label><input type="file" accept=".txt,.md"></div>
          <div class="form-row"><label>Or Paste Rider Text</label><textarea name="raw_text"></textarea></div>
          <div class="form-row"><label><input type="checkbox" name="override_matching_clause_codes"> Override base-MSA clauses with matching clause_code</label></div>
          <div class="form-row"><label><input type="checkbox" name="clear_pdf_diagnostics" checked> Clear scanned-PDF warnings</label></div>
          <input type="hidden" name="attachment_ref" value="">
          {% if is_admin %}
          <button type="submit" class="btn btn-primary">Ingest Rider JSON</button>
          {% endif %}
        </form>
      </section>
      <section class="card">
        <h2>Declarative x_studio_* Field Mapper &amp; Runbook Seeder</h2>
        <form data-action="studio-mapping-form" data-tenant-id="{{ state.tenant_id }}">
          <div class="form-row"><label>StudioMappingSpec JSON</label><textarea name="mapping_json" class="mono">{{ default_mapping | pretty_json }}</textarea></div>
          {% if is_admin %}
          <button type="submit" class="btn">Save Studio Mapping</button>
          {% endif %}
        </form>
        <form data-action="runbook-upload-form" data-tenant-id="{{ state.tenant_id }}">
          <div class="form-row"><label>Runbooks JSON Array (&lt;= 512 KiB)</label><input type="file" accept=".json"><textarea name="runbooks_json" class="mono">[]</textarea></div>
          {% if is_admin %}
          <button type="submit" class="btn">Upsert Runbooks</button>
          {% endif %}
        </form>
      </section>
    </div>
    <section class="card">
      <h2>Declarative SOP Predicates (GL010 SAVEPOINT Rules)</h2>
      <table>
        <thead><tr>
          <th>Rule Code</th><th>Scope</th><th>Status</th><th>Effect</th>
          <th>Buckets</th><th>Remediation Hint</th><th>Action</th>
        </tr></thead>
        <tbody>
          {% if state.sop_predicates %}
          {% for sp in state.sop_predicates %}
          <tr>
            <td class="mono">{{ sp.sop_rule_code }}</td>
            <td class="mono">{{ sp.agreement_id or 'TENANT-WIDE' }}</td>
            <td><span class="badge {{ 'badge-ok' if sp.status == 'SDM_SIGNED_OFF' else ('badge-danger' if sp.status == 'REVOKED' else 'badge-warn') }}">{{ sp.status }}</span></td>
            <td class="mono">{{ sp.effect }}</td>
            <td class="mono">{{ sp.applies_to_buckets | join(', ') }}</td>
            <td>{{ sp.remediation_hint }}</td>
            <td>
              {% if is_admin and sp.status == 'DRAFT' %}
              <button type="button" class="btn btn-primary" data-action="approve-sop-predicate-btn" data-tenant-id="{{ state.tenant_id }}" data-predicate-id="{{ sp.predicate_id }}">Approve (Arm GL010)</button>
              {% endif %}
              {% if is_admin and sp.status != 'REVOKED' %}
              <button type="button" class="btn" data-action="revoke-sop-predicate-btn" data-tenant-id="{{ state.tenant_id }}" data-predicate-id="{{ sp.predicate_id }}">Revoke</button>
              {% elif sp.status == 'REVOKED' %}
              <span class="muted">Revoked</span>
              {% endif %}
            </td>
          </tr>
          {% endfor %}
          {% else %}
          <tr><td colspan="7" class="muted">No declarative SOP predicates configured.</td></tr>
          {% endif %}
        </tbody>
      </table>
      <h3>Guided SOP Rule Builder</h3>
      <form data-action="sop-preset-form" data-tenant-id="{{ state.tenant_id }}">
        <div class="form-row"><label>Preset Template</label>
          <select name="preset_kind" data-action="sop-preset-select">
            <option value="routine_scope">Forbid Billable Variation on Routine In-Scope Maintenance</option>
            <option value="maintenance_window">Forbid Billable Variation Within 24h After Maintenance Window</option>
            <option value="vendor_fault">Require Covered/Goodwill When Vendor Fault Unconfirmed</option>
            <option value="cap_hours">Cap Per-Ticket Debit Hours</option>
          </select>
        </div>
        <div class="form-row"><label>Rule Code</label><input type="text" name="sop_rule_code" class="mono" value="SOP-SCOPE-ROUTINE"></div>
        <div class="form-row"><label>Target Field / Parameter Value</label><input type="text" name="preset_param" class="mono" value="in_scope_routine"></div>
        <button type="button" class="btn" data-action="apply-sop-preset-btn">Populate JSON Editor from Preset</button>
      </form>
      <form data-action="sop-predicate-form" data-tenant-id="{{ state.tenant_id }}">
        <div class="form-row"><label>Upsert Draft SOP Predicate JSON</label><textarea name="sop_predicate_json" class="mono">{{ default_sop_json }}</textarea></div>
        {% if is_admin %}
        <button type="submit" class="btn">Upsert Draft SOP Predicate</button>
        {% endif %}
      </form>
    </section>
    <section class="card">
      <h2>Active Contract Clauses (Check rows to supersede on next Rider submission)</h2>
      <table>
        <thead><tr><th>Supersede</th><th>Code</th><th>Category</th><th>Sanitized Text</th></tr></thead>
        <tbody>
          {% if state.clauses %}
          {% for cl in state.clauses %}
          <tr>
            <td><input type="checkbox" class="supersede-clause-box" value="{{ cl.entity_uid }}"></td>
            <td>{{ cl.clause_code }}</td>
            <td>{{ cl.clause_category }} ({{ cl.language }})</td>
            <td>{{ cl.sanitized_text }}</td>
          </tr>
          {% endfor %}
          {% else %}
          <tr><td colspan="4" class="muted">No active clauses extracted yet.</td></tr>
          {% endif %}
        </tbody>
      </table>
    </section>
"""
    + _SHELL_FOOT
)

_TRIAGE_TEMPLATE = _JINJA_ENV.from_string(
    _SHELL_HEAD
    + """    {% if state.spike_status.sla_review_paused_spike %}
    <section class="banner-danger">
      <strong>&gt;2-Sigma Ticket Volume Spike — SLA Review Paused</strong>
      <div>Local Date {{ state.spike_status.anchor_local_date }} ({{ state.spike_status.timezone_iana }}): {{ state.spike_status.today_ticket_count }} tickets vs threshold {{ state.spike_status.spike_threshold_count }} (mean {{ spike_mean }}, stddev {{ spike_stddev }}).</div>
    </section>
    {% endif %}
    {% for ur in state.undoable_rules %}
    <div class="banner-warn toolbar">
      <strong>Active Rule: {{ ur.rule_slug }}</strong>
      ({{ ur.target_bucket }} · {{ ur.active_batch_count }} batches · {{ ur.pending_outbox_count }} pending notes)
      {% if ur.min_seconds_until_dispatch is not none %}
      <span class="badge badge-warn" data-countdown-seconds="{{ ur.min_seconds_until_dispatch }}">{{ ur.min_seconds_until_dispatch }}s grace remaining</span>
      {% else %}
      <span class="badge">Post-grace (retraction note on undo)</span>
      {% endif %}
      <span class="badge">60s Outbox Cancel Grace · Post-Dispatch Retraction &amp; Ledger Reversal</span>
      {% if is_admin %}
      <button type="button" class="btn btn-danger" data-action="undo-rule-btn" data-tenant-id="{{ state.tenant_id }}" data-rule-slug="{{ ur.rule_slug }}" data-rule-uid="{{ ur.rule_entity_uid }}">[60-Second Undo Last Rule]</button>
      {% endif %}
    </div>
    {% endfor %}
    <section class="card">
      <div class="toolbar">
        <h1>Screen C: Daily Batch Triage &amp; Auto-Discovery ({{ state.tenant_id }})</h1>
        <input id="wb-actor-input" type="text" value="{{ actor_default }}" class="mono"{% if actor_readonly %} readonly{% endif %}>
        {% if is_admin %}
        <button type="button" class="btn btn-primary" data-action="batch-approve-btn" data-tenant-id="{{ state.tenant_id }}">Batch Approve Selected</button>
        <button type="button" class="btn" data-action="batch-reject-btn" data-tenant-id="{{ state.tenant_id }}">Batch Reject Selected</button>
        <button type="button" class="btn" data-action="run-discovery-btn" data-tenant-id="{{ state.tenant_id }}">Mine Legacy Triage Proposals</button>
        <button type="button" class="btn" data-action="drain-outbox-btn" data-tenant-id="{{ state.tenant_id }}">Drain Outbox ({{ state.pending_outbox_total }} pending)</button>
        {% endif %}
      </div>
      <table>
        <thead><tr>
          <th><input type="checkbox" data-action="select-all-triage"></th>
          <th>Kind</th><th>Escaped Evidence &amp; Proposal</th><th>Status</th><th>Action</th>
        </tr></thead>
        <tbody>
          {% if triage_rows %}
          {% for row in triage_rows %}
          <tr>
            <td><input type="checkbox" class="triage-select-box" value="{{ row.triage_id }}"></td>
            <td><span class="badge">{{ row.queue_kind }}</span></td>
            <td><strong>{{ row.label }}</strong><div class="mono muted">{{ row.payload_json }}</div></td>
            <td>{{ row.status }}</td>
            <td>
              {% if is_admin %}
              <button type="button" class="btn btn-primary" data-action="single-approve-btn" data-tenant-id="{{ state.tenant_id }}" data-triage-id="{{ row.triage_id }}">Approve</button>
              <button type="button" class="btn" data-action="single-reject-btn" data-tenant-id="{{ state.tenant_id }}" data-triage-id="{{ row.triage_id }}">Reject</button>
              {% else %}
              <span class="muted">Read-Only</span>
              {% endif %}
            </td>
          </tr>
          {% endfor %}
          {% else %}
          <tr><td colspan="5" class="muted">No open triage items.</td></tr>
          {% endif %}
        </tbody>
      </table>
    </section>
"""
    + _SHELL_FOOT
)


_BRAIN_TEMPLATE = _JINJA_ENV.from_string(
    _SHELL_HEAD
    + """    <section class="card">
      <div class="toolbar">
        <h1>Company Brain Validation Workbench ({{ state.tenant_id }})</h1>
        <a class="btn no-print" href="/workbench/tenants/{{ state.tenant_id | urlq }}/brain/skill.md">Download Approved SKILL.md</a>
        <a class="btn no-print" href="/workbench/tenants/{{ state.tenant_id | urlq }}/brain/diagnostic_report.html">Diagnostic Report (HTML)</a>
        <a class="btn no-print" href="/workbench/tenants/{{ state.tenant_id | urlq }}/brain/diagnostic_report.md">Diagnostic Report (MD)</a>
        {% if is_admin %}
        <button type="button" class="btn btn-primary" data-action="brain-mine-backtest-btn" data-tenant-id="{{ state.tenant_id }}">Run Miner &amp; Historical SAVEPOINT Backtest</button>
        {% endif %}
      </div>
      <p class="muted">Mandatory Customer Validation Sign-Off Gate (GL010 / ESC-09). Auto-mined rules and process maps remain non-enforcing DRAFT until explicitly approved; Tier-2 documents default fail-closed to Internal-Only until confirmed Public.</p>
    </section>

    <div class="grid-3">
      <section class="card card-ops">
        <div class="metric-label">Tier-1 Structured Graph</div>
        <div class="metric-value">{{ state.kpis.nodes_count }} nodes · {{ state.kpis.edges_count }} edges</div>
        <div class="muted">Tenant-isolated PostgreSQL 17 FORCE RLS relational graph</div>
      </section>
      <section class="card">
        <div class="metric-label">Tier-2 Evidence &amp; Confidentiality</div>
        <div class="metric-value">{{ state.kpis.evidence_docs_count }} docs</div>
        <div class="muted">Customer-Confirmed Public: <span class="badge badge-ok">{{ state.kpis.public_confirmed_docs_count }}</span> · Internal-Only (Fail-Closed): <span class="badge badge-warn">{{ internal_docs_count }}</span></div>
      </section>
      <section class="card card-cash">
        <div class="metric-label">SAVEPOINT Compiler &amp; Audit Chain</div>
        <div class="metric-value">p50 {{ p50_label }} · p95 {{ p95_label }}</div>
        <div class="muted">SHA-256 Chain: <span class="badge {{ 'badge-ok' if state.kpis.audit_chain_valid else 'badge-danger' }}">{{ 'VERIFIED' if state.kpis.audit_chain_valid else 'BROKEN' }} ({{ state.kpis.audit_tail_checked_rows }} tail rows)</span></div>
      </section>
    </div>

    <section class="card">
      <h2>Candidate &amp; Approved SAVEPOINT Rules ({{ state.kpis.approved_rules_count }} approved · {{ state.kpis.draft_rules_count }} draft · {{ state.kpis.unresolved_conflicts_count }} unresolved conflicts)</h2>
      {% if state.rules %}
      {% for rule in state.rules %}
      <article class="card">
        <div class="toolbar">
          <strong>{{ rule.rule_title }}</strong>
          <span class="mono">{{ rule.rule_id }}</span>
          <span class="badge">{{ rule.rule_kind }} · {{ rule.severity }} · {{ rule.rule_tag }}</span>
          <span class="badge">{{ rule.access_scope }}</span>
          <span class="badge {{ 'badge-ok' if rule.status == 'CUSTOMER_APPROVED' else ('badge-danger' if rule.status == 'CUSTOMER_REJECTED' else 'badge-warn') }}">{{ rule.status }}</span>
        </div>
        <p>{{ rule.plain_english }}</p>
        {% if rule.backtest_summary and rule.backtest_summary.get('drift_warning') %}
        <div class="banner-warn">
          <strong>HIGH_HISTORICAL_DRIFT Warning:</strong> {{ rule.backtest_summary.get('approved_or_accepted_flagged', 0) }} accepted/approved historical records out of {{ rule.backtest_summary.get('records_probed', 0) }} probed would be flagged ({{ rule.backtest_summary.get('violation_rate_pct', 0) }}%; {{ rule.backtest_summary.get('waiver_linked_count', 0) }} covered by internal waivers).
        </div>
        {% endif %}
        {% if rule.prose_vs_data_conflict %}
        <div class="banner-danger">
          <strong>PROSE_VS_DATA_CONFLICT ({{ rule.prose_vs_data_conflict.get('resolution_status', 'UNRESOLVED') }}):</strong>
          Document prose fit {{ rule.prose_vs_data_conflict.get('prose_fit_pct', 0) }}% vs empirical Tier-1 data fit {{ rule.prose_vs_data_conflict.get('empirical_fit_pct', 0) }}% (n={{ rule.prose_vs_data_conflict.get('sample_size', 0) }}).
          Human resolution is mandatory before CUSTOMER_APPROVED (GL010).
        </div>
        {% endif %}
        <details>
          <summary>Inspect Closed-AST Predicate, Verbatim Provenance &amp; Backtest Evidence</summary>
          <p class="muted">Source Kind: {{ rule.source_kind }} · Source Doc: {{ rule.source_doc_id or 'empirical' }}</p>
          {% if rule.evidence_refs %}
          <ul>
            {% for ref in rule.evidence_refs %}
            <li><span class="mono">{{ ref.get('evidence_id', ref.get('doc_id', '-')) }}</span>: {{ ref.get('quote', ref.get('excerpt', '')) }}</li>
            {% endfor %}
          </ul>
          {% endif %}
          <pre class="brain-pre mono">{{ rule.ast_predicate | pretty_json }}</pre>
          {% if rule.prose_vs_data_conflict %}
          <p class="muted"><strong>Candidate A — Document Prose Predicate (ENFORCE_PROSE):</strong></p>
          <pre class="brain-pre mono">{{ rule.prose_vs_data_conflict.get('prose_predicate', {}) | pretty_json }}</pre>
          <p class="muted"><strong>Candidate B — Empirical Tier-1 Data Predicate (ADOPT_EMPIRICAL):</strong></p>
          <pre class="brain-pre mono">{{ rule.prose_vs_data_conflict.get('empirical_predicate', {}) | pretty_json }}</pre>
          {% endif %}
          {% if rule.backtest_summary %}
          <pre class="brain-pre mono">{{ rule.backtest_summary | pretty_json }}</pre>
          {% endif %}
        </details>
        {% if is_admin %}
        <form class="brain-rule-form" data-tenant-id="{{ state.tenant_id }}" data-rule-id="{{ rule.rule_id }}">
          {% if rule.prose_vs_data_conflict %}
          <div class="form-row">
            <label>Conflict Resolution Choice (required for approval)</label>
            <label><input type="radio" name="conflict_resolution" value="ADOPT_EMPIRICAL"{% if rule.prose_vs_data_conflict.get('resolution_status') == 'ADOPT_EMPIRICAL' %} checked{% endif %}> ADOPT_EMPIRICAL (align rule to verified Tier-1 data)</label>
            <label><input type="radio" name="conflict_resolution" value="ENFORCE_PROSE"{% if rule.prose_vs_data_conflict.get('resolution_status') == 'ENFORCE_PROSE' %} checked{% endif %}> ENFORCE_PROSE (enforce written policy document strictly)</label>
            <label><input type="radio" name="conflict_resolution" value="CUSTOM_OVERRIDE"{% if rule.prose_vs_data_conflict.get('resolution_status') == 'CUSTOM_OVERRIDE' %} checked{% endif %}> CUSTOM_OVERRIDE (supply custom closed-AST JSON below)</label>
          </div>
          <div class="form-row">
            <label>Optional Custom Closed-AST JSON (for CUSTOM_OVERRIDE)</label>
            <textarea name="custom_ast_json" class="mono"></textarea>
          </div>
          {% endif %}
          <div class="form-row">
            <label>Audit Note</label>
            <input type="text" name="note" value="" placeholder="Sign-off rationale recorded in append-only SHA-256 audit_trail">
          </div>
          <div class="toolbar">
            <button type="button" class="btn btn-primary" data-action="brain-rule-decision-btn" data-decision="CUSTOMER_APPROVED">Approve Rule</button>
            <button type="button" class="btn btn-danger" data-action="brain-rule-decision-btn" data-decision="CUSTOMER_REJECTED">Reject Rule</button>
            <button type="button" class="btn" data-action="brain-rule-decision-btn" data-decision="DRAFT">Return to Draft</button>
          </div>
        </form>
        {% else %}
        <p class="muted">Read-Only (AUDITOR): {% if rule.approved_by %}Approved by {{ rule.approved_by }}{% else %}Pending SDM_ADMIN review{% endif %}</p>
        {% endif %}
      </article>
      {% endfor %}
      {% else %}
      <p class="muted">No candidate rules mined yet. Ingest company data and run the Two-Tier Hybrid Miner.</p>
      {% endif %}
    </section>

    <section class="card">
      <h2>Mined Operational Process Maps &amp; FIELD_CONTRADICTION Alerts ({{ state.kpis.approved_processes_count }} approved · {{ state.kpis.draft_processes_count }} draft)</h2>
      {% if state.processes %}
      {% for proc in state.processes %}
      <article class="card">
        <div class="toolbar">
          <strong>{{ proc.process_name }}</strong>
          <span class="mono">{{ proc.process_id }}</span>
          <span class="badge">{{ proc.process_type }}</span>
          <span class="badge">Support: {{ proc.empirical_support }}</span>
          <span class="badge {{ 'badge-ok' if proc.status == 'CUSTOMER_APPROVED' else ('badge-danger' if proc.status == 'CUSTOMER_REJECTED' else 'badge-warn') }}">{{ proc.status }}</span>
        </div>
        <p>{{ proc.plain_english }}</p>
        {% if proc.anomalies %}
        <div class="banner-warn">
          <strong>Detected Process Anomalies ({{ proc.anomalies_detected }}):</strong>
          <ul>
            {% for anom in proc.anomalies %}
            {% if anom.get('anomaly_kind') == 'FIELD_CONTRADICTION' %}
            <li>
              <strong>FIELD_CONTRADICTION · {{ anom.get('node_type', '?') }}: {{ anom.get('field_a', '?') }} vs {{ anom.get('field_b', '?') }}</strong>
              ({{ anom.get('contradiction_count', 0) }} records, samples: {{ anom.get('sample_external_ids', []) | join(', ') }}) —
              {{ anom.get('prompt_for_customer', '') }}
              {% if anom.get('customer_resolution') %}
              <span class="badge badge-ok">Resolved: {{ anom.get('customer_resolution') }}</span>
              {% endif %}
            </li>
            {% else %}
            <li>
              <strong>{{ anom.get('anomaly_kind', 'STAGE_ACTIVITY_MISMATCH') }} · {{ anom.get('opportunity_id', anom.get('record_id', '-')) }}</strong>:
              recorded <span class="mono">{{ anom.get('recorded_stage', '?') }}</span> vs inferred <span class="mono">{{ anom.get('inferred_stage', '?') }}</span>
              (log-odds margin {{ anom.get('log_odds_margin', 0) }})
            </li>
            {% endif %}
            {% endfor %}
          </ul>
        </div>
        {% endif %}
        <details>
          <summary>Inspect Observed Stages &amp; Transitions</summary>
          <pre class="brain-pre mono">{{ proc.stages | pretty_json }}</pre>
          <pre class="brain-pre mono">{{ proc.transitions | pretty_json }}</pre>
        </details>
        {% if is_admin %}
        <form class="brain-process-form" data-tenant-id="{{ state.tenant_id }}" data-process-id="{{ proc.process_id }}">
          {% for anom in proc.anomalies %}
          {% if anom.get('anomaly_kind') == 'FIELD_CONTRADICTION' %}
          <div class="form-row">
            <label>Resolution for {{ anom.get('node_type', '') }}:{{ anom.get('field_a', '') }}:{{ anom.get('field_b', '') }}</label>
            <select class="brain-contradiction-select" data-contradiction-key="{{ anom.get('node_type', '') }}:{{ anom.get('field_a', '') }}:{{ anom.get('field_b', '') }}">
              <option value="">-- Leave unresolved --</option>
              <option value="status_is_authoritative"{% if anom.get('customer_resolution') == 'status_is_authoritative' %} selected{% endif %}>status_is_authoritative</option>
              <option value="boolean_is_authoritative"{% if anom.get('customer_resolution') == 'boolean_is_authoritative' %} selected{% endif %}>boolean_is_authoritative</option>
              <option value="requires_crm_cleanup"{% if anom.get('customer_resolution') == 'requires_crm_cleanup' %} selected{% endif %}>requires_crm_cleanup</option>
            </select>
          </div>
          {% endif %}
          {% endfor %}
          <div class="form-row">
            <label>Audit Note</label>
            <input type="text" name="note" value="" placeholder="Process map sign-off note">
          </div>
          <div class="toolbar">
            <button type="button" class="btn btn-primary" data-action="brain-process-decision-btn" data-decision="CUSTOMER_APPROVED">Approve Process Map</button>
            <button type="button" class="btn btn-danger" data-action="brain-process-decision-btn" data-decision="CUSTOMER_REJECTED">Reject Process Map</button>
            <button type="button" class="btn" data-action="brain-process-decision-btn" data-decision="DRAFT">Return to Draft</button>
          </div>
        </form>
        {% else %}
        <p class="muted">Read-Only (AUDITOR): {% if proc.approved_by %}Approved by {{ proc.approved_by }}{% else %}Pending SDM_ADMIN review{% endif %}</p>
        {% endif %}
      </article>
      {% endfor %}
      {% else %}
      <p class="muted">No process maps discovered yet.</p>
      {% endif %}
    </section>

    <section class="card">
      <h2>Whole-Company Domain Skills — Harness² Playbooks &amp; Graduated Autonomy ({{ state.kpis.approved_skills_count }} approved · {{ state.kpis.draft_skills_count }} draft)</h2>
      <p class="muted">Active Tenant Policy Fingerprint SHA-256: <span class="mono">{{ state.policy_fingerprint_sha256 or 'N/A' }}</span> · Approved versions remain live with zero downtime while evolved v+1 DRAFT candidates await diff sign-off (ESC-09).</p>
      {% if skills_view %}
      {% for item in skills_view %}
      <article class="card">
        <div class="toolbar">
          <strong>{{ item.skill.skill_title }}</strong>
          <span class="mono">{{ item.skill.skill_id }}</span>
          <span class="badge">v{{ item.skill.version }}</span>
          <span class="badge {{ 'badge-ok' if item.skill.status == 'CUSTOMER_APPROVED' else ('badge-danger' if item.skill.status == 'CUSTOMER_REJECTED' else 'badge-warn') }}">{{ item.skill.status }}</span>
          <span class="badge">{{ item.skill.source_kind }}</span>
          <span class="badge {{ 'badge-ok' if item.skill.autonomy_tier == 'BOUNDED_AUTO_EXECUTE' else 'badge-warn' }}">{{ item.skill.autonomy_tier }}</span>
          <span class="badge mono">LoRA: {{ item.skill.lora_adapter_id or 'none' }}</span>
          <span class="badge {{ 'badge-ok' if item.skill.is_external_safe else 'badge-warn' }}">{{ 'EXTERNAL_SAFE' if item.skill.is_external_safe else 'INTERNAL_ONLY' }}</span>
          {% if item.diff_label %}
          <span class="badge badge-warn">{{ item.diff_label }} Diff</span>
          {% endif %}
          {% if item.has_policy_drift %}
          <span class="badge badge-danger">POLICY_DRIFT_DETECTED</span>
          {% endif %}
        </div>
        {% if item.skill.domain_summary %}
        <p>{{ item.skill.domain_summary }}</p>
        {% endif %}
        <p class="muted">
          Scope: <span class="mono">{{ item.skill.access_scope }}</span> ·
          External Safe: <span class="mono">{{ 'true' if item.skill.is_external_safe else 'false' }}</span> ·
          Evolution Round: <span class="mono">{{ item.skill.evolution_round }}</span> ·
          Content SHA-256: <span class="mono">{{ item.skill.content_sha256 }}</span>
          {% if item.has_parent %} · Parent SHA-256: <span class="mono">{{ item.skill.parent_sha256 }}</span>{% endif %}
        </p>
        {% if item.has_policy_drift %}
        <div class="banner-danger">
          <strong>POLICY_DRIFT_DETECTED:</strong> Skill policy fingerprint (<span class="mono">{{ item.skill.policy_fingerprint_sha256 }}</span>) differs from current tenant policy fingerprint (<span class="mono">{{ state.policy_fingerprint_sha256 or 'updated' }}</span>). BOUNDED_AUTO_EXECUTE automatically fails safe to ASSISTED_APPROVAL at runtime until re-verified.
        </div>
        {% endif %}
        {% if item.has_parent %}
        <div class="banner-warn">
          <strong>Version Lineage ({{ item.diff_label }}):</strong>
          Parent SHA-256 <span class="mono">{{ item.skill.parent_sha256 }}</span>
          {% if item.changed_section_names %}
          · Changed sections: {{ item.changed_section_names | join(', ') }}
          {% endif %}
          {% if item.meta_changes %}
          · Governance changes: {{ item.meta_changes | join('; ') }}
          {% endif %}
          {% if item.parent_skill is not none %}
          <details>
            <summary>Inspect {{ item.diff_label }} Side-by-Side &amp; Unified Section Diff</summary>
            {% for sdiff in item.section_diffs %}
            {% if sdiff.changed %}
            <p class="muted"><strong>{{ sdiff.label }}</strong></p>
            <div class="grid-2">
              <div>
                <div class="muted">Parent (v{{ item.parent_skill.version }})</div>
                <pre class="brain-pre mono">{{ sdiff.old_text }}</pre>
              </div>
              <div>
                <div class="muted">Version v{{ item.skill.version }}</div>
                <pre class="brain-pre mono">{{ sdiff.new_text }}</pre>
              </div>
            </div>
            <pre class="brain-pre mono">{{ sdiff.unified_diff }}</pre>
            {% endif %}
            {% endfor %}
          </details>
          {% endif %}
        </div>
        {% endif %}
        <div class="grid-2">
          <div>
            <div class="metric-label">1. Operating SOP (operating_sop)</div>
            <pre class="brain-pre mono">{{ item.skill.operating_sop }}</pre>
          </div>
          <div>
            <div class="metric-label">2. Context &amp; Tool Playbook (context_tool_playbook)</div>
            <pre class="brain-pre mono">{{ item.skill.context_tool_playbook }}</pre>
          </div>
          <div>
            <div class="metric-label">3. Common Pitfalls &amp; Anti-Patterns (common_pitfalls)</div>
            <pre class="brain-pre mono">{{ item.skill.common_pitfalls }}</pre>
          </div>
          <div>
            <div class="metric-label">4. Validator Checklist &amp; Escalation Criteria (validator_checklist)</div>
            <pre class="brain-pre mono">{{ item.skill.validator_checklist }}</pre>
          </div>
        </div>
        {% if is_admin %}
        <form class="brain-skill-form" data-tenant-id="{{ state.tenant_id }}" data-skill-id="{{ item.skill.skill_id }}" data-skill-version="{{ item.skill.version }}" data-skill-status="{{ item.skill.status }}">
          <div class="grid-3">
            <div class="form-row">
              <label>Graduated Autonomy Tier</label>
              <select name="autonomy_tier"{% if item.skill.status == 'CUSTOMER_APPROVED' %} disabled{% endif %}>
                {% for tier in autonomy_tiers %}
                <option value="{{ tier }}"{% if tier == item.skill.autonomy_tier %} selected{% endif %}>{{ tier }}</option>
                {% endfor %}
              </select>
            </div>
            <div class="form-row">
              <label>Specialist Multi-LoRA Adapter ID (optional)</label>
              <input type="text" name="lora_adapter_id" class="mono" value="{{ item.skill.lora_adapter_id or '' }}" placeholder="e.g. lora_p2p_opd:v1"{% if item.skill.status == 'CUSTOMER_APPROVED' %} disabled{% endif %}>
            </div>
            <div class="form-row">
              <label>Audit Sign-Off Note</label>
              <input type="text" name="note" value="" placeholder="Skill governance rationale">
            </div>
          </div>
          {% if item.skill.status == 'CUSTOMER_APPROVED' %}
          <p class="muted">Approved skill versions are immutable (GL010); stage v+1 Draft to change Autonomy Tier, LoRA Adapter, or SOP sections.</p>
          {% endif %}
          <div class="toolbar">
            <button type="button" class="btn btn-primary" data-action="brain-skill-decision-btn" data-decision="CUSTOMER_APPROVED"{% if item.skill.status != 'DRAFT' %} disabled{% endif %}>Approve Skill</button>
            <button type="button" class="btn btn-danger" data-action="brain-skill-decision-btn" data-decision="CUSTOMER_REJECTED"{% if item.skill.status == 'SUPERSEDED' %} disabled{% endif %}>Reject Skill</button>
            {% if item.skill.status not in ('CUSTOMER_APPROVED', 'SUPERSEDED') %}
            <button type="button" class="btn" data-action="brain-skill-decision-btn" data-decision="DRAFT">Return to Draft</button>
            {% endif %}
          </div>
        </form>
        {% else %}
        <p class="muted">Read-Only (AUDITOR): {% if item.skill.approved_by %}Approved by {{ item.skill.approved_by }}{% else %}Pending SDM_ADMIN review{% endif %}</p>
        {% endif %}
      </article>
      {% endfor %}
      {% else %}
      <p class="muted">No whole-company domain skills staged yet. Run the Two-Tier Hybrid Miner or stage an operator skill draft below.</p>
      {% endif %}

      {% if is_admin %}
      <details>
        <summary><strong>Stage New / Evolved Domain Skill Draft (v+1 Zero-Downtime Staging)</strong></summary>
        <form data-action="brain-skill-upsert-form" data-tenant-id="{{ state.tenant_id }}">
          <div class="grid-3">
            <div class="form-row"><label>Skill ID (^[a-z0-9_]{3,96}$)</label><input type="text" name="skill_id" class="mono" placeholder="skill_custom_capa_gate"></div>
            <div class="form-row"><label>Skill Title</label><input type="text" name="skill_title" placeholder="Quality CAPA Containment Playbook"></div>
            <div class="form-row"><label>Autonomy Tier</label>
              <select name="autonomy_tier">
                {% for tier in autonomy_tiers %}
                <option value="{{ tier }}"{% if tier == 'ASSISTED_APPROVAL' %} selected{% endif %}>{{ tier }}</option>
                {% endfor %}
              </select>
            </div>
          </div>
          <div class="grid-3">
            <div class="form-row"><label>LoRA Adapter ID (optional)</label><input type="text" name="lora_adapter_id" class="mono" placeholder="lora_qa_capa:v1"></div>
            <div class="form-row"><label>Domain Summary</label><input type="text" name="domain_summary" placeholder="Short operational summary"></div>
            <div class="form-row"><label><input type="checkbox" name="is_external_safe"> Confirm External-Caller Safe (is_external_safe)</label></div>
          </div>
          <div class="grid-2">
            <div class="form-row"><label>1. Operating SOP</label><textarea name="operating_sop" class="mono"></textarea></div>
            <div class="form-row"><label>2. Context &amp; Tool Playbook</label><textarea name="context_tool_playbook" class="mono"></textarea></div>
            <div class="form-row"><label>3. Common Pitfalls &amp; Anti-Patterns</label><textarea name="common_pitfalls" class="mono"></textarea></div>
            <div class="form-row"><label>4. Validator Checklist &amp; Escalation Criteria</label><textarea name="validator_checklist" class="mono"></textarea></div>
          </div>
          <div class="form-row"><label>Audit Note</label><input type="text" name="note" value="" placeholder="Staging note"></div>
          <button type="submit" class="btn btn-primary">Stage Domain Skill Draft</button>
        </form>
      </details>
      <details>
        <summary><strong>Capture Verified Human Correction / False-Hold Override (Slow-Loop Trajectory Factory)</strong></summary>
        <form data-action="brain-correction-form" data-tenant-id="{{ state.tenant_id }}">
          <div class="grid-3">
            <div class="form-row"><label>Source Episode ID (optional)</label><input type="text" name="source_episode_id" class="mono" placeholder="ep_hold_01"></div>
            <div class="form-row"><label>Target Skill ID (optional)</label><input type="text" name="skill_id" class="mono" placeholder="skill_company_ops_analytics"></div>
            <div class="form-row"><label><input type="checkbox" name="was_false_hold"> Mark as False-Hold Override</label></div>
          </div>
          <div class="form-row"><label>Employee / Customer Query</label><input type="text" name="query" placeholder="Original operational query"></div>
          <div class="form-row"><label>Verified Corrected Response</label><textarea name="corrected_response"></textarea></div>
          <div class="form-row"><label>Verified Candidate Payload JSON</label><textarea name="corrected_payload_json" class="mono">{}</textarea></div>
          <div class="form-row"><label>Operator Rationale / Audit Note</label><input type="text" name="note" value="" placeholder="Why this resolution is policy-compliant"></div>
          <button type="submit" class="btn btn-primary">Verify via SAVEPOINT + HardGateway &amp; Record Trajectory</button>
        </form>
      </details>
      {% endif %}
    </section>

    <section class="card">
      <h2>Tier-2 Document Confidentiality Gate (Fail-Closed Internal-Only Default)</h2>
      {% if state.kpis.evidence_docs_count > (state.evidence_docs | length) %}
      <div class="banner-warn">
        Showing top {{ state.evidence_docs | length }} of {{ state.kpis.evidence_docs_count }} Tier-2 documents (PolicyDoc &amp; KnowledgeDoc prioritized first). All remaining unconfirmed documents stay fail-closed INTERNAL_ONLY.
      </div>
      {% endif %}
      <table>
        <thead><tr>
          <th>Evidence ID</th><th>Type</th><th>Title</th><th>Scope</th><th>Status</th><th>Visibility</th><th>Action</th>
        </tr></thead>
        <tbody>
          {% if state.evidence_docs %}
          {% for doc in state.evidence_docs %}
          <tr>
            <td class="mono">{{ doc.evidence_id }}</td>
            <td>{{ doc.doc_type }}</td>
            <td>{{ doc.title }}</td>
            <td><span class="badge">{{ doc.access_scope }}</span></td>
            <td>{{ doc.classification_status }}</td>
            <td><span class="badge {{ 'badge-warn' if doc.is_internal_only else 'badge-ok' }}">{{ 'INTERNAL_ONLY' if doc.is_internal_only else 'PUBLIC' }}</span></td>
            <td>
              {% if is_admin %}
              <button type="button" class="btn" data-action="brain-doc-classify-btn" data-tenant-id="{{ state.tenant_id }}" data-evidence-id="{{ doc.evidence_id }}" data-is-internal="false">Confirm Public</button>
              <button type="button" class="btn" data-action="brain-doc-classify-btn" data-tenant-id="{{ state.tenant_id }}" data-evidence-id="{{ doc.evidence_id }}" data-is-internal="true">Lock Internal-Only</button>
              {% else %}
              <span class="muted">Read-Only</span>
              {% endif %}
            </td>
          </tr>
          {% endfor %}
          {% else %}
          <tr><td colspan="7" class="muted">No Tier-2 evidence documents ingested yet.</td></tr>
          {% endif %}
        </tbody>
      </table>
    </section>
"""
    + _SHELL_FOOT
)


def render_login_page(*, next_path: str = "/workbench") -> str:
    """Render air-gapped operator / internal token login screen."""
    return str(
        _LOGIN_TEMPLATE.render(
            title="Authenticate",
            tenant_id=None,
            active_tab="directory",
            auth_required=False,
            operator_actor=None,
            operator_role="SDM_ADMIN",
            safe_next=_safe_next_path(next_path),
        )
    )


def render_directory_page(
    directory: TenantDirectoryResponse,
    *,
    auth_required: bool = False,
    operator_actor: str | None = None,
    operator_role: str = "SDM_ADMIN",
) -> str:
    """Render single-round-trip Tenant Directory & live operational badge counts."""
    return str(
        _DIRECTORY_TEMPLATE.render(
            title="Tenant Directory",
            tenant_id=None,
            active_tab="directory",
            auth_required=auth_required,
            operator_actor=operator_actor,
            operator_role=operator_role,
            directory=directory,
        )
    )


def render_scorecard_page(
    scorecard: DualColumnScorecardResponse,
    *,
    auth_required: bool = False,
    operator_actor: str | None = None,
    operator_role: str = "SDM_ADMIN",
) -> str:
    """Render Screen A: Dual-Column Executive ROI & QBR Scorecard."""
    p_start = quote(scorecard.period_start.isoformat(), safe="")
    p_end = quote(scorecard.period_end.isoformat(), safe="")
    fee_q = quote(str(scorecard.monthly_charter_fee), safe="")
    qs = f"?period_start={p_start}&period_end={p_end}&monthly_charter_fee={fee_q}"
    pure_mult = (
        f"{scorecard.pure_cash_fee_multiple}x"
        if scorecard.pure_cash_fee_multiple is not None
        else "N/A"
    )
    guar_mult = (
        f"{scorecard.auditable_3x_guarantee_multiple}x"
        if scorecard.auditable_3x_guarantee_multiple is not None
        else "N/A"
    )
    return str(
        _SCORECARD_TEMPLATE.render(
            title=f"Scorecard {scorecard.tenant_id}",
            tenant_id=scorecard.tenant_id,
            active_tab="scorecard",
            auth_required=auth_required,
            operator_actor=operator_actor,
            operator_role=operator_role,
            scorecard=scorecard,
            ccy=scorecard.currency_code,
            qs=qs,
            pure_mult=pure_mult,
            guar_mult=guar_mult,
            b1_b2_items=scorecard.column_b1_items + scorecard.column_b2_items,
        )
    )


def render_onboarding_page(
    state: OnboardingStateResponse,
    *,
    auth_required: bool = False,
    operator_actor: str | None = None,
    operator_role: str = "SDM_ADMIN",
) -> str:
    """Render Screen B: Zero-SSH Onboarding, Clause Override, Studio Mapper & GL002 Sign-Off."""
    agreements_view = [
        {
            "agreement_id": ag.agreement_id,
            "external_agreement_ref": ag.external_agreement_ref,
            "archetype": ag.archetype,
            "monthly_mrr": ag.monthly_mrr,
            "target_ehr_floor": ag.target_ehr_floor,
            "prepaid_hours_cap": ag.prepaid_hours_cap,
            "prepaid_reset_cadence": ag.prepaid_reset_cadence,
            "b1_value_covered_delivery": ag.b1_value_covered_delivery,
            "b1_covered_salaried_rate": (
                str(ag.b1_covered_salaried_rate) if ag.b1_covered_salaried_rate is not None else ""
            ),
            "rc_json": json.dumps(
                {k: f"{v:.2f}" for k, v in sorted(ag.rate_card_matrix.items())},
                sort_keys=True,
            ),
            "sched_json": json.dumps(ag.rate_schedule, sort_keys=True),
            "routing_json": json.dumps(ag.realization_routing, sort_keys=True),
        }
        for ag in state.agreements
    ]
    first_ag = state.agreements[0] if state.agreements else None
    first_rc = (
        json.dumps(
            {k: f"{v:.2f}" for k, v in sorted(first_ag.rate_card_matrix.items())},
            indent=2,
            sort_keys=True,
        )
        if first_ag is not None
        else "{}"
    )
    first_sched = (
        json.dumps(first_ag.rate_schedule, indent=2, sort_keys=True)
        if first_ag is not None
        else "[]"
    )
    first_routing = (
        json.dumps(first_ag.realization_routing, indent=2, sort_keys=True)
        if first_ag is not None
        else "{}"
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
    is_admin = operator_role == "SDM_ADMIN"
    return str(
        _ONBOARDING_TEMPLATE.render(
            title=f"Onboarding {state.tenant_id}",
            tenant_id=state.tenant_id,
            active_tab="onboarding",
            auth_required=auth_required,
            operator_actor=operator_actor,
            operator_role=operator_role,
            is_admin=is_admin,
            actor_default=operator_actor or "sdm@msp",
            actor_readonly=bool(operator_actor),
            state=state,
            required_clearances_label=", ".join(state.required_clearances) or "None",
            agreements_view=agreements_view,
            first_ag=first_ag,
            first_rc=first_rc,
            first_sched=first_sched,
            first_routing=first_routing,
            archetypes=("AYCE", "PREPAID_BLOCK", "RETAINER", "TM"),
            cadences=("MONTHLY", "AGREEMENT_TERM"),
            default_mapping=default_mapping,
            default_sop_json=_DEFAULT_SOP_DRAFT_JSON,
        )
    )


def render_triage_page(
    state: TriageWorkbenchStateResponse,
    *,
    auth_required: bool = False,
    operator_actor: str | None = None,
    operator_role: str = "SDM_ADMIN",
) -> str:
    """Render Screen C: <10-Minute Batch Triage, Auto-Discovery & [60-Second Undo] Bar."""
    triage_rows = [
        {
            "triage_id": str(item.triage_id),
            "queue_kind": item.queue_kind,
            "label": item.rule_slug or item.episode_id or str(item.event_id or item.triage_id),
            "payload_json": json.dumps(item.proposed_payload),
            "status": item.status,
        }
        for item in state.triage_items
    ]
    is_admin = operator_role == "SDM_ADMIN"
    return str(
        _TRIAGE_TEMPLATE.render(
            title=f"Triage {state.tenant_id}",
            tenant_id=state.tenant_id,
            active_tab="triage",
            auth_required=auth_required,
            operator_actor=operator_actor,
            operator_role=operator_role,
            is_admin=is_admin,
            actor_default=operator_actor or "sdm@msp",
            actor_readonly=bool(operator_actor),
            state=state,
            spike_mean=round(state.spike_status.baseline_mean_daily, 2),
            spike_stddev=round(state.spike_status.baseline_stddev_daily, 2),
            triage_rows=triage_rows,
        )
    )


_BRAIN_DIAGNOSTIC_HTML_TEMPLATE = _JINJA_ENV.from_string(
    """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Graphlode Sovereign Process Diagnostic — {{ state.tenant_id }}</title>
  <style>{{ style_css }}</style>
</head>
<body>
  <h1>Graphlode Sovereign Process Diagnostic Report</h1>
  <p><strong>Tenant:</strong> <code>{{ state.tenant_id }}</code> · <strong>Audit Chain:</strong> {{ 'VERIFIED' if state.kpis.audit_chain_valid else 'BROKEN' }} ({{ state.kpis.audit_tail_checked_rows }} tail rows)</p>
  <h2>1. Two-Tier Hybrid Graph &amp; SAVEPOINT Summary</h2>
  <table>
    <thead><tr><th>Metric</th><th>Value</th></tr></thead>
    <tbody>
      <tr><td>Tier-1 Structured Graph</td><td>{{ state.kpis.nodes_count }} nodes · {{ state.kpis.edges_count }} edges</td></tr>
      <tr><td>Tier-2 Evidence Docs</td><td>{{ state.kpis.evidence_docs_count }} total ({{ state.kpis.public_confirmed_docs_count }} Public confirmed · {{ internal_docs_count }} Internal-Only fail-closed)</td></tr>
      <tr><td>Mined SAVEPOINT Rules</td><td>{{ state.kpis.approved_rules_count }} approved · {{ state.kpis.draft_rules_count }} draft · {{ state.kpis.unresolved_conflicts_count }} unresolved conflicts</td></tr>
      <tr><td>Whole-Company Domain Skills</td><td>{{ state.kpis.approved_skills_count }} approved · {{ state.kpis.draft_skills_count }} draft</td></tr>
      <tr><td>SAVEPOINT Latency</td><td>p50 {{ p50_label }} · p95 {{ p95_label }}</td></tr>
    </tbody>
  </table>
  <h2>2. Candidate &amp; Approved Policy Rules</h2>
  {% if state.rules %}
  <table>
    <thead><tr><th>Rule</th><th>Kind / Tag</th><th>Status</th><th>Alerts &amp; Backtest Impact</th></tr></thead>
    <tbody>
      {% for rule in state.rules %}
      <tr>
        <td><strong>{{ rule.rule_title }}</strong><br><code>{{ rule.rule_id }}</code><br>{{ rule.plain_english }}</td>
        <td>{{ rule.rule_kind }} · {{ rule.severity }} · <code>{{ rule.rule_tag }}</code></td>
        <td>{{ rule.status }}</td>
        <td>
          {% if rule.prose_vs_data_conflict %}PROSE_VS_DATA_CONFLICT ({{ rule.prose_vs_data_conflict.get('resolution_status', 'UNRESOLVED') }}): prose {{ rule.prose_vs_data_conflict.get('prose_fit_pct', 0) }}% vs data {{ rule.prose_vs_data_conflict.get('empirical_fit_pct', 0) }}%. {% endif %}
          {% if rule.backtest_summary %}Flagged {{ rule.backtest_summary.get('violations_flagged', 0) }}/{{ rule.backtest_summary.get('records_probed', 0) }} ({{ rule.backtest_summary.get('approved_or_accepted_flagged', 0) }} historically approved; drift={{ rule.backtest_summary.get('drift_warning', False) }}).{% else %}Not backtested.{% endif %}
        </td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% else %}
  <p>No mined rules yet.</p>
  {% endif %}
  <h2>3. Mined Operational Process Maps &amp; Field Contradictions</h2>
  {% if state.processes %}
  <table>
    <thead><tr><th>Process</th><th>Type / Status</th><th>Support &amp; Anomalies</th></tr></thead>
    <tbody>
      {% for pm in state.processes %}
      <tr>
        <td><strong>{{ pm.process_name }}</strong> (<code>{{ pm.process_id }}</code>)<br>{{ pm.plain_english }}</td>
        <td>{{ pm.process_type }} · {{ pm.status }}</td>
        <td>Support: {{ pm.empirical_support }} · Anomalies: {{ pm.anomalies_detected }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% else %}
  <p>No mined process maps yet.</p>
  {% endif %}
  <h2>4. Domain Skills &amp; Graduated Autonomy</h2>
  {% if skills_view %}
  <table>
    <thead><tr><th>Skill</th><th>Status &amp; Lineage</th><th>Autonomy &amp; LoRA</th><th>Content SHA-256</th></tr></thead>
    <tbody>
      {% for item in skills_view %}
      <tr>
        <td><strong>{{ item.skill.skill_title }}</strong><br><code>{{ item.skill.skill_id }}</code> (v{{ item.skill.version }} · {{ item.skill.source_kind }})</td>
        <td>
          {{ item.skill.status }}
          {% if item.diff_label %}<br>{{ item.diff_label }}{% endif %}
          {% if item.has_policy_drift %}<br><strong>POLICY_DRIFT_DETECTED</strong>{% endif %}
        </td>
        <td>
          {{ item.skill.autonomy_tier }}<br>
          LoRA: <code>{{ item.skill.lora_adapter_id or 'none' }}</code><br>
          External Safe: <code>{{ 'true' if item.skill.is_external_safe else 'false' }}</code>
        </td>
        <td><code>{{ item.skill.content_sha256 }}</code></td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% if approved_skills %}
  <h3>Approved Domain Skill Playbook Sections</h3>
  {% for sk in approved_skills %}
  <div class="card card-mb">
    <h3>{{ sk.skill_title }} (<code>{{ sk.skill_id }}</code> v{{ sk.version }})</h3>
    <p class="meta">Status: <code>{{ sk.status }}</code> · Autonomy: <code>{{ sk.autonomy_tier }}</code> · LoRA: <code>{{ sk.lora_adapter_id or 'none' }}</code> · External Safe: <code>{{ 'true' if sk.is_external_safe else 'false' }}</code> · SHA-256: <code>{{ sk.content_sha256 }}</code></p>
    <p><strong>1. Operating SOP:</strong> {{ sk.operating_sop }}</p>
    <p><strong>2. Context &amp; Tool Playbook:</strong> {{ sk.context_tool_playbook }}</p>
    <p><strong>3. Common Pitfalls:</strong> {{ sk.common_pitfalls }}</p>
    <p><strong>4. Validator Checklist:</strong> {{ sk.validator_checklist }}</p>
  </div>
  {% endfor %}
  {% endif %}
  {% else %}
  <p>No domain skills staged yet.</p>
  {% endif %}
</body>
</html>
"""
)


_DIAG_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_GENESIS_SHA256 = "0" * 64
_AUTONOMY_TIERS: tuple[str, ...] = (
    "SHADOW_OBSERVE",
    "ASSISTED_APPROVAL",
    "BOUNDED_AUTO_EXECUTE",
)


def _clean_diag_md(text: str) -> str:
    return _DIAG_CTRL_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n")).replace(
        "```", "'''"
    )


def _build_domain_skills_view(state: BrainWorkbenchStateResponse) -> list[dict[str, Any]]:
    all_known: list[DomainSkillRecord] = [
        *state.domain_skills,
        *state.superseded_domain_skills,
    ]
    by_sha: dict[tuple[str, str], list[DomainSkillRecord]] = {}
    by_ver: dict[tuple[str, int], DomainSkillRecord] = {}
    for cand in all_known:
        by_sha.setdefault((cand.skill_id, cand.content_sha256), []).append(cand)
        by_ver[(cand.skill_id, cand.version)] = cand

    current_fp = state.policy_fingerprint_sha256.strip()
    view_items: list[dict[str, Any]] = []
    for sk in state.domain_skills:
        has_drift = bool(
            sk.policy_drift_detected
            or (bool(current_fp) and sk.policy_fingerprint_sha256 != current_fp)
        )
        has_parent = sk.version > 1 or sk.parent_sha256 != _GENESIS_SHA256
        parent_sk: DomainSkillRecord | None = None
        if sk.parent_sha256 != _GENESIS_SHA256:
            matches = [
                c
                for c in by_sha.get((sk.skill_id, sk.parent_sha256), ())
                if c.version != sk.version
            ]
            if matches:
                parent_sk = sorted(matches, key=lambda c: c.version, reverse=True)[0]
        if parent_sk is None and sk.version > 1:
            cand_prev = by_ver.get((sk.skill_id, sk.version - 1))
            if cand_prev is not None and (
                sk.parent_sha256 == _GENESIS_SHA256 or cand_prev.content_sha256 == sk.parent_sha256
            ):
                parent_sk = cand_prev

        diff_label: str | None = None
        if parent_sk is not None:
            diff_label = f"v{parent_sk.version} -> v{sk.version}"
        elif has_parent:
            diff_label = f"parent {sk.parent_sha256[:12]} -> v{sk.version}"

        section_diffs: list[dict[str, Any]] = []
        changed_names: list[str] = []
        meta_changes: list[str] = []
        if parent_sk is not None:
            pairs = (
                ("Operating SOP", parent_sk.operating_sop, sk.operating_sop),
                (
                    "Context & Tool Playbook",
                    parent_sk.context_tool_playbook,
                    sk.context_tool_playbook,
                ),
                ("Common Pitfalls", parent_sk.common_pitfalls, sk.common_pitfalls),
                ("Validator Checklist", parent_sk.validator_checklist, sk.validator_checklist),
            )
            for label, old_txt, new_txt in pairs:
                changed = old_txt != new_txt
                udiff = ""
                if changed:
                    changed_names.append(label)
                    udiff = "\n".join(
                        difflib.unified_diff(
                            old_txt.splitlines(),
                            new_txt.splitlines(),
                            fromfile=f"v{parent_sk.version}",
                            tofile=f"v{sk.version}",
                            lineterm="",
                        )
                    )
                section_diffs.append(
                    {
                        "label": label,
                        "changed": changed,
                        "old_text": old_txt,
                        "new_text": new_txt,
                        "unified_diff": udiff,
                    }
                )
            if parent_sk.autonomy_tier != sk.autonomy_tier:
                meta_changes.append(
                    f"autonomy_tier: {parent_sk.autonomy_tier} -> {sk.autonomy_tier}"
                )
            if (parent_sk.lora_adapter_id or None) != (sk.lora_adapter_id or None):
                meta_changes.append(
                    f"lora_adapter_id: {parent_sk.lora_adapter_id or 'none'} -> "
                    f"{sk.lora_adapter_id or 'none'}"
                )
            if parent_sk.is_external_safe != sk.is_external_safe:
                meta_changes.append(
                    f"is_external_safe: {parent_sk.is_external_safe} -> {sk.is_external_safe}"
                )

        view_items.append(
            {
                "skill": sk,
                "has_policy_drift": has_drift,
                "has_parent": has_parent,
                "parent_skill": parent_sk,
                "diff_label": diff_label,
                "section_diffs": section_diffs,
                "changed_section_names": changed_names,
                "meta_changes": meta_changes,
            }
        )
    return view_items


def render_brain_diagnostic_html(state: BrainWorkbenchStateResponse) -> str:
    """Render standalone printable zero-JS HTML Diagnostic Pack (strict QBR_EXPORT_HTML_CSP)."""
    p50_label = (
        f"{state.kpis.savepoint_p50_ms:.2f} ms"
        if state.kpis.savepoint_p50_ms is not None
        else "N/A"
    )
    p95_label = (
        f"{state.kpis.savepoint_p95_ms:.2f} ms"
        if state.kpis.savepoint_p95_ms is not None
        else "N/A"
    )
    internal_docs_count = max(
        0, state.kpis.evidence_docs_count - state.kpis.public_confirmed_docs_count
    )
    skills_view = _build_domain_skills_view(state)
    approved_skills = [s for s in state.domain_skills if s.status == "CUSTOMER_APPROVED"]
    return str(
        _BRAIN_DIAGNOSTIC_HTML_TEMPLATE.render(
            state=state,
            style_css=QBR_REPORT_STYLE_CSS,
            p50_label=p50_label,
            p95_label=p95_label,
            internal_docs_count=internal_docs_count,
            skills_view=skills_view,
            approved_skills=approved_skills,
        )
    )


def render_brain_diagnostic_markdown(state: BrainWorkbenchStateResponse) -> str:
    """Render standalone Markdown Sovereign Process Diagnostic Report for buyer handoff."""
    p50_label = (
        f"{state.kpis.savepoint_p50_ms:.2f} ms"
        if state.kpis.savepoint_p50_ms is not None
        else "N/A"
    )
    p95_label = (
        f"{state.kpis.savepoint_p95_ms:.2f} ms"
        if state.kpis.savepoint_p95_ms is not None
        else "N/A"
    )
    internal_docs_count = max(
        0, state.kpis.evidence_docs_count - state.kpis.public_confirmed_docs_count
    )
    skills_view = _build_domain_skills_view(state)
    approved_skills = [s for s in state.domain_skills if s.status == "CUSTOMER_APPROVED"]
    lines = [
        f"# Graphlode Sovereign Process Diagnostic Report — `{state.tenant_id}`",
        "",
        "## 1. Executive Summary",
        f"- **Tier-1 Structured Graph:** {state.kpis.nodes_count} nodes · {state.kpis.edges_count} edges",
        f"- **Tier-2 Evidence Docs:** {state.kpis.evidence_docs_count} total ({state.kpis.public_confirmed_docs_count} Public confirmed · {internal_docs_count} Internal-Only fail-closed)",
        f"- **Mined SAVEPOINT Rules:** {state.kpis.approved_rules_count} approved · {state.kpis.draft_rules_count} draft · {state.kpis.unresolved_conflicts_count} unresolved conflicts",
        f"- **Whole-Company Domain Skills:** {state.kpis.approved_skills_count} approved · {state.kpis.draft_skills_count} draft",
        f"- **SAVEPOINT Latency:** p50 `{p50_label}` · p95 `{p95_label}`",
        f"- **SHA-256 Audit Chain:** {'VERIFIED' if state.kpis.audit_chain_valid else 'BROKEN'} ({state.kpis.audit_tail_checked_rows} tail rows)",
        "",
        "## 2. Mined & Approved SAVEPOINT Rules",
    ]
    if not state.rules:
        lines.append("_No mined rules yet._")
    for rule in state.rules:
        lines.append(
            f"- **`{rule.rule_id}`** ({rule.rule_kind} / {rule.severity} / `{rule.rule_tag}` / **{rule.status}**): {rule.plain_english}"
        )
        if rule.prose_vs_data_conflict:
            c = rule.prose_vs_data_conflict
            lines.append(
                f"  - **PROSE_VS_DATA_CONFLICT ({c.get('resolution_status', 'UNRESOLVED')}):** "
                f"prose fit {c.get('prose_fit_pct', 0)}% vs empirical fit {c.get('empirical_fit_pct', 0)}%."
            )
        if rule.backtest_summary:
            bt = rule.backtest_summary
            lines.append(
                f"  - **Backtest:** {bt.get('violations_flagged', 0)}/{bt.get('records_probed', 0)} flagged "
                f"({bt.get('approved_or_accepted_flagged', 0)} approved; drift={bt.get('drift_warning', False)})."
            )
    lines.extend(["", "## 3. Mined Operational Process Maps & Contradictions"])
    if not state.processes:
        lines.append("_No mined process maps yet._")
    for pm in state.processes:
        lines.append(
            f"- **`{pm.process_id}`** ({pm.process_type} / **{pm.status}**): {pm.plain_english} "
            f"(support={pm.empirical_support}, anomalies={pm.anomalies_detected})"
        )
        for anom in pm.anomalies[:5]:
            if anom.get("anomaly_kind") == "FIELD_CONTRADICTION":
                lines.append(f"  - **FIELD_CONTRADICTION:** {anom.get('prompt_for_customer', '')}")
    lines.extend(["", "## 4. Domain Skills & Graduated Autonomy"])
    if not skills_view:
        lines.append("_No domain skills staged yet._")
    else:
        lines.append(
            "| Skill ID | Version | Status | Autonomy Tier | LoRA Adapter | External Safe | Content SHA-256 |"
        )
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for item in skills_view:
            sk = item["skill"]
            ext_flag = "true" if sk.is_external_safe else "false"
            lora_val = _clean_diag_md(sk.lora_adapter_id) if sk.lora_adapter_id else "none"
            drift_tag = " (`POLICY_DRIFT_DETECTED`)" if item["has_policy_drift"] else ""
            lines.append(
                f"| `{sk.skill_id}` | v{sk.version} | **{sk.status}**{drift_tag} | "
                f"`{sk.autonomy_tier}` | `{lora_val}` | `{ext_flag}` | `{sk.content_sha256}` |"
            )
        if approved_skills:
            lines.extend(["", "### Approved Domain Skill Playbook Sections"])
            for sk in approved_skills:
                ext_flag = "true" if sk.is_external_safe else "false"
                lora_val = _clean_diag_md(sk.lora_adapter_id) if sk.lora_adapter_id else "none"
                title_clean = " ".join(_clean_diag_md(sk.skill_title).splitlines()).strip()
                lines.extend(
                    [
                        "",
                        f"#### `{sk.skill_id}` (v{sk.version}) — {title_clean}",
                        (
                            f"- **Status:** `{sk.status}` · **Autonomy Tier:** `{sk.autonomy_tier}` · "
                            f"**LoRA Adapter:** `{lora_val}` · **External Safe:** `{ext_flag}` · "
                            f"**Content SHA-256:** `{sk.content_sha256}`"
                        ),
                        f"- **1. Operating SOP:** {_clean_diag_md(sk.operating_sop)}",
                        f"- **2. Context & Tool Playbook:** {_clean_diag_md(sk.context_tool_playbook)}",
                        f"- **3. Common Pitfalls:** {_clean_diag_md(sk.common_pitfalls)}",
                        f"- **4. Validator Checklist:** {_clean_diag_md(sk.validator_checklist)}",
                    ]
                )
    return "\n".join(lines) + "\n"


def render_brain_page(
    state: BrainWorkbenchStateResponse,
    *,
    auth_required: bool = False,
    operator_actor: str | None = None,
    operator_role: str = "SDM_ADMIN",
) -> str:
    """Render Screen D: v2.0.0 Sovereign Company Brain Customer Validation Workbench."""
    is_admin = operator_role == "SDM_ADMIN"
    p50_label = (
        f"{state.kpis.savepoint_p50_ms:.2f} ms"
        if state.kpis.savepoint_p50_ms is not None
        else "N/A"
    )
    p95_label = (
        f"{state.kpis.savepoint_p95_ms:.2f} ms"
        if state.kpis.savepoint_p95_ms is not None
        else "N/A"
    )
    internal_docs_count = max(
        0, state.kpis.evidence_docs_count - state.kpis.public_confirmed_docs_count
    )
    skills_view = _build_domain_skills_view(state)
    return str(
        _BRAIN_TEMPLATE.render(
            title=f"Company Brain {state.tenant_id}",
            tenant_id=state.tenant_id,
            active_tab="brain",
            auth_required=auth_required,
            operator_actor=operator_actor,
            operator_role=operator_role,
            is_admin=is_admin,
            state=state,
            p50_label=p50_label,
            p95_label=p95_label,
            internal_docs_count=internal_docs_count,
            skills_view=skills_view,
            autonomy_tiers=_AUTONOMY_TIERS,
        )
    )
