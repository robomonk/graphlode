"""Typed PostgreSQL GL001-GL010 constraint exceptions and plain-English diagnostics."""

from __future__ import annotations

import json
from typing import Any, ClassVar
from uuid import UUID

import psycopg
from pydantic import BaseModel, ConfigDict, Field


class ConstraintDetail(BaseModel):
    """Structured JSON DETAIL payload emitted by Graphlode PostgreSQL triggers."""

    model_config = ConfigDict(frozen=True)

    code: str
    error: str
    tenant_id: str | None = None
    tx_batch_id: UUID | None = None
    context: dict[str, Any] = Field(default_factory=dict)


class MigrationChecksumDriftError(Exception):
    """Raised when an already-applied SQL migration file fails SHA-256 verification."""


class GraphlodeConstraintError(Exception):
    """Base exception for deterministic GL001-GL010 PostgreSQL constraint failures."""

    CODE: ClassVar[str] = "GL000"
    ERROR_NAME: ClassVar[str] = "GraphlodeConstraintError"
    SUMMARY_TEMPLATE: ClassVar[str] = "Database constraint rejected the candidate transaction."
    REMEDIATION_TEMPLATE: ClassVar[str] = (
        "Inspect detail.context and adjust the candidate parameters."
    )

    def __init__(self, detail: ConstraintDetail, message: str | None = None) -> None:
        self.detail = detail
        super().__init__(message or f"[{detail.code}] {detail.error}")

    def _summary(self) -> str:
        return self.SUMMARY_TEMPLATE

    def _remediation(self) -> str:
        return self.REMEDIATION_TEMPLATE

    def explain(self) -> dict[str, str]:
        """Render plain-English Workbench diagnostic summary and remediation guidance."""
        return {
            "code": self.detail.code,
            "error": self.detail.error,
            "summary": self._summary(),
            "remediation": self._remediation(),
        }


class LedgerImbalanceError(GraphlodeConstraintError):
    """GL001: Double-entry debit_hours and credit_hours do not balance within tx_batch_id."""

    CODE: ClassVar[str] = "GL001"
    ERROR_NAME: ClassVar[str] = "LedgerImbalanceError"
    SUMMARY_TEMPLATE: ClassVar[str] = (
        "Ledger batch debit_hours and credit_hours are unbalanced for the transaction batch."
    )
    REMEDIATION_TEMPLATE: ClassVar[str] = (
        "Balance ENGINEER_CAPACITY_SOURCE hours against sink bucket hours "
        "so SUM(debit_hours) == SUM(credit_hours)."
    )


class RulesetUnsignedError(GraphlodeConstraintError):
    """GL002: Out-of-scope variation booked against an unsigned DRAFT_UNVERIFIED agreement."""

    CODE: ClassVar[str] = "GL002"
    ERROR_NAME: ClassVar[str] = "RulesetUnsignedError"
    SUMMARY_TEMPLATE: ClassVar[str] = (
        "Variation entry requires an agreement whose ruleset_status is SDM_SIGNED_OFF."
    )
    REMEDIATION_TEMPLATE: ClassVar[str] = (
        "Complete Service Delivery Manager contract ruleset sign-off "
        "before booking variation entries."
    )

    def _summary(self) -> str:
        if self.detail.context.get("reason") == "signed_terms_fingerprint_drift":
            return (
                "Agreement commercial terms or governing clauses drifted from "
                "signed_terms_sha256 after SDM sign-off."
            )
        return self.SUMMARY_TEMPLATE

    def _remediation(self) -> str:
        if self.detail.context.get("reason") == "signed_terms_fingerprint_drift":
            return (
                "Review the updated commercial terms and governing clauses in the SDM "
                "Workbench and re-sign the agreement."
            )
        return self.REMEDIATION_TEMPLATE


class ClearanceMismatchError(GraphlodeConstraintError):
    """GL003: Assigned engineer lacks tenant visibility or required security clearances."""

    CODE: ClassVar[str] = "GL003"
    ERROR_NAME: ClassVar[str] = "ClearanceMismatchError"
    REMEDIATION_TEMPLATE: ClassVar[str] = (
        "Reassign the work event to an engineer authorized for this tenant "
        "holding all required clearances."
    )

    def _summary(self) -> str:
        if self.detail.context.get("reason") == "non_engineer_staff_role_ineligible":
            return (
                "Assigned staff record is a non-engineer COMMERCIAL_APPROVER and is "
                "ineligible as a conservation_ledger.engineer_id."
            )
        if self.detail.context.get("tenant_visible") is False:
            return "Assigned engineer is excluded from this tenant's capacity allowlist."
        return "Assigned engineer does not hold every required security clearance for this tenant."

    def _remediation(self) -> str:
        if self.detail.context.get("reason") == "non_engineer_staff_role_ineligible":
            return (
                "Assign an active billable ENGINEER from graphlode.capacity_allocations "
                "for ledger settlement entries."
            )
        return self.REMEDIATION_TEMPLATE


class WaiverExpiredError(GraphlodeConstraintError):
    """GL004: Cited waiver or chatter_promise is superseded or outside valid_window."""

    CODE: ClassVar[str] = "GL004"
    ERROR_NAME: ClassVar[str] = "WaiverExpiredError"
    REMEDIATION_TEMPLATE: ClassVar[str] = (
        "Cite an active, unsuperseded contract clause or route "
        "the out-of-scope work as a variation draft."
    )

    def _summary(self) -> str:
        reason = self.detail.context.get("reason")
        if reason == "customer_tenant_partner_forbidden_in_staff_roster":
            return (
                "Customer-tenant partner or commercial_partner_id cannot be registered "
                "in the internal MSP staff-authority roster."
            )
        if reason == "active_waiver_supersedes_billing":
            return (
                "An active, verified internal-staff waiver or chatter promise governs "
                "this work event and supersedes out-of-scope variation billing."
            )
        if self.detail.context.get("tx_superseded_at") is not None:
            return "Cited chatter waiver or promise has been superseded by a newer contract rule."
        return "Work event service_timestamp falls outside the cited waiver's valid_window."

    def _remediation(self) -> str:
        reason = self.detail.context.get("reason")
        if reason == "customer_tenant_partner_forbidden_in_staff_roster":
            return (
                "Register only internal MSP staff partner_ref and MSP commercial_partner_ref "
                "identifiers that do not belong to any customer tenant."
            )
        if reason == "active_waiver_supersedes_billing":
            hint = self.detail.context.get("remediation_hint")
            if isinstance(hint, str) and hint.strip():
                return hint.strip()
            return (
                "Book the work under QBR_GOODWILL_LEDGER (QBR_GOODWILL_MEMO) citing the "
                "active internal waiver_entity_uid instead of VARIATION_DRAFT_OR_APPROVED."
            )
        return self.REMEDIATION_TEMPLATE


class EntitlementMismatchError(GraphlodeConstraintError):
    """GL005: Event outside agreement window or violates authoritative rate/timesheet rules."""

    CODE: ClassVar[str] = "GL005"
    ERROR_NAME: ClassVar[str] = "EntitlementMismatchError"
    SUMMARY_TEMPLATE: ClassVar[str] = (
        "Entry violates agreement validity bounds or lacks an active, in-window provenance entity."
    )
    REMEDIATION_TEMPLATE: ClassVar[str] = (
        "Verify the agreement valid_window covers service_timestamp "
        "and attach a valid provenance_entity_uid."
    )

    _REASON_SUMMARIES: ClassVar[dict[str, str]] = {
        "economic_value_rate_mismatch": (
            "Supplied economic_value does not match the server-authoritative contract "
            "or payroll rate for this work event."
        ),
        "invalid_reversal_economic_value": (
            "Credit-reversal batch violated homogeneous polarity, active rule_undo_receipt "
            "provenance, bucket non-negativity, or monetized multiset parity."
        ),
        "ineligible_provenance_entity_type": (
            "Cited provenance entity_type is not permitted for a forward settlement debit."
        ),
        "event_timesheet_hours_exceeded": (
            "Cumulative settled hours on this work event exceed its active recorded "
            "timesheet_entry hours."
        ),
        "awaiting_recorded_timesheets": (
            "Settlement commit requires at least one active timesheet_entry with positive hours."
        ),
        "clause_agreement_mismatch": (
            "Cited contract_clause belongs to a different external_agreement_ref than the "
            "target agreement."
        ),
        "untrusted_commit_domain_entities": (
            "Committed settlement requests cannot stage caller-supplied domain_entities."
        ),
        "outbox_idempotency_key_conflict": (
            "Outbox idempotency_key is already bound to a different (event_id, agreement_id)."
        ),
        "engagement_realization_mismatch": (
            "Assigned engineer's engagement tag requires a different realization_class "
            "under this agreement's realization routing rules."
        ),
        "clause_role_mismatch": (
            "Cited contract_clause carries a clause_role incompatible with the "
            "target ledger bucket."
        ),
        "prepaid_pool_not_exhausted": (
            "PREPAID_BLOCK agreement still has unexhausted pool hours for this period "
            "that must be drawn down into PREPAID_BLOCK_BURNDOWN before booking variation overrun."
        ),
        "covered_delivery_salaried_opt_in_required": (
            "COVERED_AYCE_DELIVERY and PREPAID_BLOCK_BURNDOWN only permit "
            "INTERCEPTED_SALARIED_HOURS when agreements.b1_value_covered_delivery is enabled."
        ),
    }

    _REASON_REMEDIATIONS: ClassVar[dict[str, str]] = {
        "economic_value_rate_mismatch": (
            "Omit economic_value (null) so Graphlode computes the authoritative rate, or "
            "supply the exact ROUND_HALF_UP contract/payroll amount."
        ),
        "invalid_reversal_economic_value": (
            "Execute reversals via RuleUndoOrchestrator citing an active rule_undo_receipt "
            "and matching prior unreversed forward legs."
        ),
        "ineligible_provenance_entity_type": (
            "Cite an active contract_clause, waiver, chatter_promise, or rule_revision "
            "on forward settlement debits."
        ),
        "event_timesheet_hours_exceeded": (
            "Ingest or reconcile recorded timesheet_entry rows before settling additional hours."
        ),
        "awaiting_recorded_timesheets": (
            "Ingest recorded timesheets for this work event before committing a settlement."
        ),
        "clause_agreement_mismatch": (
            "Cite a contract_clause belonging to the work event's governing agreement."
        ),
        "untrusted_commit_domain_entities": (
            "Submit domain_entities only on speculative dry_run(commit=False) requests; "
            "ingest authoritative entities via the adapter endpoints."
        ),
        "outbox_idempotency_key_conflict": (
            "Supply a distinct idempotency_key scoped to the target work event and agreement."
        ),
        "engagement_realization_mismatch": (
            "Switch realization_class to match the engineer's engagement tag "
            "(e.g. INTERCEPTED_SALARIED_HOURS for engagement:salaried or "
            "HARD_EXTERNAL_CASH for engagement:subcontractor)."
        ),
        "clause_role_mismatch": (
            "Cite a contract_clause whose clause_role matches the target bucket "
            "(e.g. BILLABLE_VARIATION for VARIATION_DRAFT_OR_APPROVED)."
        ),
        "prepaid_pool_not_exhausted": (
            "Split the event so remaining_pool_hours are booked to PREPAID_BLOCK_BURNDOWN "
            "first and only excess hours are booked to VARIATION_DRAFT_OR_APPROVED."
        ),
        "covered_delivery_salaried_opt_in_required": (
            "Leave realization_class=None (0.00 economic_value) or enable "
            "agreements.b1_value_covered_delivery in the SDM Workbench."
        ),
    }

    def _summary(self) -> str:
        reason = str(self.detail.context.get("reason") or "")
        return self._REASON_SUMMARIES.get(reason, self.SUMMARY_TEMPLATE)

    def _remediation(self) -> str:
        hint = self.detail.context.get("remediation_hint")
        if isinstance(hint, str) and hint.strip():
            return hint.strip()
        reason = str(self.detail.context.get("reason") or "")
        return self._REASON_REMEDIATIONS.get(reason, self.REMEDIATION_TEMPLATE)


class BlockHoursExhaustedError(GraphlodeConstraintError):
    """GL006: Net PREPAID_BLOCK_BURNDOWN hours exceed agreements.prepaid_hours_cap."""

    CODE: ClassVar[str] = "GL006"
    ERROR_NAME: ClassVar[str] = "BlockHoursExhaustedError"
    SUMMARY_TEMPLATE: ClassVar[str] = (
        "Net prepaid block burndown hours exceed the agreement's prepaid_hours_cap."
    )
    REMEDIATION_TEMPLATE: ClassVar[str] = (
        "Split excess hours into VARIATION_DRAFT_OR_APPROVED "
        "or increase the agreement's prepaid cap via variation."
    )


class TenantContextError(GraphlodeConstraintError):
    """GL007: Missing/mismatched graphlode.tenant_id GUC or invalid tenant timezone."""

    CODE: ClassVar[str] = "GL007"
    ERROR_NAME: ClassVar[str] = "TenantContextError"
    SUMMARY_TEMPLATE: ClassVar[str] = (
        "Transaction tenant context (graphlode.tenant_id) is unset, mismatched, "
        "or has an invalid IANA timezone."
    )
    REMEDIATION_TEMPLATE: ClassVar[str] = (
        "Execute SET LOCAL graphlode.tenant_id = '<tenant_id>' "
        "with a valid tenant slug and IANA timezone."
    )


class CypherInjectionError(GraphlodeConstraintError):
    """GL008: OpenCypher input collided with the generated random dollar-quote delimiter."""

    CODE: ClassVar[str] = "GL008"
    ERROR_NAME: ClassVar[str] = "CypherInjectionError"
    SUMMARY_TEMPLATE: ClassVar[str] = (
        "OpenCypher statement collided with the session delimiter guard in graphlode.exec_cypher."
    )
    REMEDIATION_TEMPLATE: ClassVar[str] = (
        "Pass all untrusted runtime values via p_params ($param) "
        "rather than interpolating strings into Cypher."
    )


class PublicChatterLeakError(GraphlodeConstraintError):
    """GL009: Outbound chatter note attempted external/portal visibility or recipient delivery."""

    CODE: ClassVar[str] = "GL009"
    ERROR_NAME: ClassVar[str] = "PublicChatterLeakError"
    SUMMARY_TEMPLATE: ClassVar[str] = (
        "Outbound chatter note violated internal-only mail.mt_note visibility "
        "or included external recipient addressing."
    )
    REMEDIATION_TEMPLATE: ClassVar[str] = (
        "Set subtype_xmlid='mail.mt_note', is_internal=True, "
        "recipient_partner_ids=[], and email_to=None."
    )


class SopPolicyViolationError(GraphlodeConstraintError):
    """GL010: Candidate ledger batch violated a signed-off tenant declarative SOP predicate."""

    CODE: ClassVar[str] = "GL010"
    ERROR_NAME: ClassVar[str] = "SopPolicyViolationError"
    SUMMARY_TEMPLATE: ClassVar[str] = (
        "Candidate ledger batch violated a tenant-approved declarative SOP predicate."
    )
    REMEDIATION_TEMPLATE: ClassVar[str] = (
        "Inspect detail.context.sop_rule_code and remediation_hint, then re-route "
        "or adjust the candidate ledger batch to comply with the signed-off SOP."
    )

    def _summary(self) -> str:
        rule_code = self.detail.context.get("sop_rule_code")
        effect = self.detail.context.get("effect")
        reason = self.detail.context.get("reason")
        if isinstance(rule_code, str) and rule_code.strip():
            if isinstance(effect, str) and effect.strip():
                return (
                    f"Signed-off SOP predicate '{rule_code.strip()}' ({effect.strip()}) "
                    "rejected the candidate ledger batch."
                )
            return f"SOP predicate '{rule_code.strip()}' rejected the candidate operation."
        if isinstance(reason, str) and reason.strip():
            return f"Declarative SOP predicate validation failed ({reason.strip()})."
        return self.SUMMARY_TEMPLATE

    def _remediation(self) -> str:
        hint = self.detail.context.get("remediation_hint")
        if isinstance(hint, str) and hint.strip():
            return hint.strip()
        return self.REMEDIATION_TEMPLATE


_ERROR_BY_CODE: dict[str, type[GraphlodeConstraintError]] = {
    cls.CODE: cls
    for cls in (
        LedgerImbalanceError,
        RulesetUnsignedError,
        ClearanceMismatchError,
        WaiverExpiredError,
        EntitlementMismatchError,
        BlockHoursExhaustedError,
        TenantContextError,
        CypherInjectionError,
        PublicChatterLeakError,
        SopPolicyViolationError,
    )
}


def map_psycopg_error(exc: psycopg.Error) -> GraphlodeConstraintError | None:
    """Translate a psycopg.Error with SQLSTATE GL001-GL010 into a typed domain exception."""
    code = exc.sqlstate
    if code is None or code not in _ERROR_BY_CODE:
        return None

    err_cls = _ERROR_BY_CODE[code]
    raw_detail: str | None = getattr(exc.diag, "message_detail", None)
    detail: ConstraintDetail

    if raw_detail:
        try:
            parsed = json.loads(raw_detail)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            parsed.setdefault("code", code)
            parsed.setdefault("error", err_cls.ERROR_NAME)
            detail = ConstraintDetail.model_validate(parsed)
        else:
            detail = ConstraintDetail(
                code=code,
                error=err_cls.ERROR_NAME,
                context={"raw_detail": raw_detail},
            )
    else:
        detail = ConstraintDetail(code=code, error=err_cls.ERROR_NAME)

    return err_cls(detail=detail, message=str(exc) or None)
