"""Hardened O_NOFOLLOW air-gapped .zip archive bundle reader for archive-pov diagnostics."""

from __future__ import annotations

import json
import os
import re
import stat
import zipfile
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pydantic import ValidationError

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
    WorkCalendarCode,
    WorkEventSourceModel,
    extract_work_event_custom_fields,
    normalize_partner_ref,
    resolve_positive_hourly_cost,
)
from graphlode.adapters.msa_parser import BilingualMsaParser, anchor_local_date_window
from graphlode.adapters.studio_mapper import StudioFieldMapper
from graphlode.sandbox.outbox import validate_tenant_slug

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class ArchiveSecurityError(Exception):
    """Raised on archive path traversal, symlink, O_NOFOLLOW, ratio, or byte-cap violation."""


def _parse_utc(val: Any) -> datetime:
    if isinstance(val, datetime):
        return val.astimezone(UTC) if val.tzinfo else val.replace(tzinfo=UTC)
    text = str(val).strip()
    if "T" in text:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    return datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)


def _as_str_list(val: Any) -> list[str]:
    if val is None or val is False:
        return []
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    if isinstance(val, str):
        return [p.strip() for p in val.split(",") if p.strip()]
    return [str(val)]


def _open_verified_archive_fd(
    archive_path: Path,
    *,
    staging_root: Path | None,
    tenant_id: str | None,
    max_outer_zip_bytes: int,
) -> tuple[int, Path]:
    tid = validate_tenant_slug(tenant_id) if tenant_id is not None else None
    if archive_path.is_symlink():
        raise ArchiveSecurityError("Outer archive symlink is prohibited")

    if staging_root is not None:
        base_root = (staging_root / tid) if tid is not None else staging_root
        resolved_root = base_root.resolve(strict=False)
        candidate = archive_path if archive_path.is_absolute() else (base_root / archive_path)
        if candidate.is_symlink():
            raise ArchiveSecurityError("Staged archive symlink is prohibited")
        try:
            resolved_parent = candidate.parent.resolve(strict=True)
        except OSError as exc:
            raise ArchiveSecurityError("Staged archive directory does not exist") from exc
        if resolved_parent != resolved_root and resolved_root not in resolved_parent.parents:
            raise ArchiveSecurityError(
                "Archive path escapes .graphlode/runtime/staging_archives containment"
            )
        target_path = resolved_parent / candidate.name
    else:
        target_path = archive_path

    if target_path.suffix.lower() != ".zip":
        raise ArchiveSecurityError("Archive file must carry a .zip extension")

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target_path, flags)
    except OSError as exc:
        raise ArchiveSecurityError(
            f"Failed to open staged archive (symlink or missing): {exc}"
        ) from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ArchiveSecurityError("Staged archive descriptor is not a regular file")
        if st.st_size > max_outer_zip_bytes:
            raise ArchiveSecurityError(
                f"Compressed archive size {st.st_size} exceeds {max_outer_zip_bytes} byte cap"
            )
    except BaseException:
        os.close(fd)
        raise

    return fd, target_path


def validate_staged_archive_path(
    archive_path: Path,
    staging_root: Path,
    *,
    tenant_id: str | None = None,
    max_outer_zip_bytes: int = 128 * 1024 * 1024,
) -> Path:
    """Validate staging_archives containment and O_NOFOLLOW regular-file descriptor safety."""
    fd, verified_path = _open_verified_archive_fd(
        archive_path,
        staging_root=staging_root,
        tenant_id=tenant_id,
        max_outer_zip_bytes=max_outer_zip_bytes,
    )
    os.close(fd)
    return verified_path


def _validate_zip_entry_info(info: zipfile.ZipInfo) -> None:
    fname = info.filename
    if "\x00" in fname or fname.startswith(("/", "\\")) or _WIN_DRIVE_RE.match(fname):
        raise ArchiveSecurityError(f"Unsafe archive entry path {fname!r}")
    normalized = fname.replace("\\", "/")
    parts = [p for p in normalized.split("/") if p]
    if any(p == ".." for p in parts):
        raise ArchiveSecurityError(f"Zip-slip traversal entry {fname!r} rejected")
    posix_mode = (info.external_attr >> 16) & 0o170000
    if posix_mode == 0o120000:
        raise ArchiveSecurityError(f"POSIX symbolic-link archive entry {fname!r} rejected")


class ArchiveBundleAdapter:
    """Air-gapped .zip archive reader enforcing O_NOFOLLOW, byte caps, and <=20:1 ratio bounds."""

    def __init__(
        self,
        *,
        default_loaded_hourly_cost: Decimal = Decimal("95.00"),
        slug_prefix: str = "",
        max_outer_zip_bytes: int = 128 * 1024 * 1024,
        max_entries: int = 5_000,
        max_single_entry_bytes: int = 32 * 1024 * 1024,
        max_total_unpacked_bytes: int = 256 * 1024 * 1024,
        max_compression_ratio: float = 20.0,
        require_scrubbed: bool = False,
        msa_parser: BilingualMsaParser | None = None,
        chatter_sanitizer: ChatterSanitizer | None = None,
    ) -> None:
        if default_loaded_hourly_cost <= Decimal("0.00"):
            raise ValueError("default_loaded_hourly_cost must be > 0")
        self._default_cost = default_loaded_hourly_cost
        self._slug_prefix = slug_prefix
        self._max_outer_zip = max_outer_zip_bytes
        self._max_entries = max_entries
        self._max_single = max_single_entry_bytes
        self._max_total = max_total_unpacked_bytes
        self._max_ratio = max_compression_ratio
        self._require_scrubbed = require_scrubbed
        self._parser = msa_parser or BilingualMsaParser()
        self._sanitizer = chatter_sanitizer or ChatterSanitizer()

    def _prefixed_slug(self, raw_slug: str) -> str:
        if self._slug_prefix and not raw_slug.startswith(self._slug_prefix):
            return f"{self._slug_prefix}{raw_slug}"
        return raw_slug

    def _read_entries_safely(self, file_obj: Any) -> dict[str, bytes]:
        try:
            zf = zipfile.ZipFile(file_obj, "r")
        except zipfile.BadZipFile as exc:
            raise ArchiveSecurityError("Invalid or corrupt .zip archive") from exc

        with zf:
            infos = zf.infolist()
            if len(infos) > self._max_entries:
                raise ArchiveSecurityError(
                    f"Archive entry count {len(infos)} exceeds {self._max_entries}"
                )

            entries: dict[str, bytes] = {}
            total_unpacked = 0
            for info in infos:
                _validate_zip_entry_info(info)
                if info.is_dir():
                    continue
                ratio_ceiling = max(
                    1_048_576,
                    int(max(1, info.compress_size) * self._max_ratio),
                )
                chunks: list[bytes] = []
                entry_bytes = 0
                with zf.open(info, "r") as handle:
                    while True:
                        chunk = handle.read(65536)
                        if not chunk:
                            break
                        entry_bytes += len(chunk)
                        total_unpacked += len(chunk)
                        if entry_bytes > self._max_single:
                            raise ArchiveSecurityError(
                                f"Entry {info.filename!r} exceeded {self._max_single} byte cap"
                            )
                        if entry_bytes > ratio_ceiling:
                            raise ArchiveSecurityError(
                                f"Entry {info.filename!r} exceeded compression-ratio cap"
                            )
                        if total_unpacked > self._max_total:
                            raise ArchiveSecurityError(
                                f"Archive exceeded {self._max_total} unpacked byte cap"
                            )
                        chunks.append(chunk)
                norm_name = info.filename.replace("\\", "/").lstrip("./")
                entries[norm_name] = b"".join(chunks)
            return entries

    @staticmethod
    def _parse_json_object(raw_bytes: bytes, filename: str) -> dict[str, Any]:
        try:
            text = raw_bytes.decode("utf-8")
            parsed = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ArchiveSecurityError(f"Malformed UTF-8 or JSON in {filename}: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ArchiveSecurityError(f"Expected JSON object in {filename}")
        return parsed

    @staticmethod
    def _parse_jsonl(
        raw_bytes: bytes | None,
        filename: str = "archive.jsonl",
    ) -> list[dict[str, Any]]:
        if not raw_bytes:
            return []
        try:
            lines = raw_bytes.decode("utf-8").splitlines()
        except UnicodeDecodeError as exc:
            raise ArchiveSecurityError(f"Invalid UTF-8 encoding in {filename}: {exc}") from exc
        rows: list[dict[str, Any]] = []
        for line_no, line in enumerate(lines, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ArchiveSecurityError(
                    f"Malformed JSONL at {filename}:{line_no}: {exc}"
                ) from exc
            if not isinstance(obj, dict):
                raise ArchiveSecurityError(f"Expected JSON object row at {filename}:{line_no}")
            rows.append(obj)
        return rows

    def load_bundle(
        self,
        archive_path: Path,
        *,
        staging_root: Path | None = None,
        expected_tenant_id: str | None = None,
        existing_studio_mappings: Mapping[tuple[str, str], StudioMappingSpec] | None = None,
        control_employee_mapping: ControlEmployeeMappingSpec | None = None,
        verified_staff_approvers: Sequence[ControlStaffRosterItem] | None = None,
        require_scrubbed: bool | None = None,
    ) -> CanonicalIngestionBundle:
        expected_tid = (
            validate_tenant_slug(expected_tenant_id) if expected_tenant_id is not None else None
        )
        eff_require_scrubbed = (
            self._require_scrubbed if require_scrubbed is None else require_scrubbed
        )
        fd, _ = _open_verified_archive_fd(
            archive_path,
            staging_root=staging_root,
            tenant_id=expected_tid,
            max_outer_zip_bytes=self._max_outer_zip,
        )
        with os.fdopen(fd, "rb") as file_obj:
            entries = self._read_entries_safely(file_obj)

        if "manifest.json" not in entries:
            raise ArchiveSecurityError("Archive is missing required manifest.json")
        if "scrub_entities.jsonl" in entries or any(
            Path(entry_name).name.casefold() == "scrub_entities.jsonl" for entry_name in entries
        ):
            raise ArchiveSecurityError(
                "Archive contains prohibited pre-scrub file scrub_entities.jsonl"
            )

        try:
            manifest_obj = self._parse_json_object(entries["manifest.json"], "manifest.json")
            if "scrubbed" in manifest_obj:
                if manifest_obj["scrubbed"] is not True:
                    raise ArchiveSecurityError(
                        "Archive manifest.json marks bundle as unscrubbed or invalid"
                    )
            elif eff_require_scrubbed:
                raise ArchiveSecurityError(
                    "Archive manifest.json must declare scrubbed=true when require_scrubbed=True"
                )
            studio_rows = self._parse_jsonl(
                entries.get("studio_mappings.jsonl"),
                "studio_mappings.jsonl",
            )
            employee_rows = self._parse_jsonl(entries.get("employees.jsonl"), "employees.jsonl")
            partner_rows = self._parse_jsonl(entries.get("partners.jsonl"), "partners.jsonl")
            agreement_rows = self._parse_jsonl(entries.get("agreements.jsonl"), "agreements.jsonl")
            event_rows = self._parse_jsonl(entries.get("work_events.jsonl"), "work_events.jsonl")
            timesheet_rows = self._parse_jsonl(entries.get("timesheets.jsonl"), "timesheets.jsonl")
            chatter_rows = self._parse_jsonl(entries.get("chatter.jsonl"), "chatter.jsonl")

            bundle_tenant_set: set[str] = set()
            if expected_tid is not None:
                bundle_tenant_set.add(expected_tid)
            raw_manifest_tenants = manifest_obj.get("tenants")
            if isinstance(raw_manifest_tenants, list):
                for mt in raw_manifest_tenants:
                    if str(mt).strip():
                        mt_slug = self._prefixed_slug(str(mt).strip())
                        if expected_tid is not None and mt_slug != expected_tid:
                            raise ArchiveSecurityError(
                                f"Archive manifest tenant_id {mt_slug!r} != {expected_tid!r}"
                            )
                        bundle_tenant_set.add(mt_slug)

            in_zip_studio_mappings: dict[tuple[str, str], StudioMappingSpec] = {}
            for mrow in studio_rows:
                src_model = str(mrow["source_model"]).strip()
                if src_model.casefold() == "hr.employee":
                    continue
                m_tid = self._prefixed_slug(str(mrow["tenant_id"]))
                if expected_tid is not None and m_tid != expected_tid:
                    raise ArchiveSecurityError(
                        f"Archive studio_mapping tenant_id {m_tid!r} != {expected_tid!r}"
                    )
                bundle_tenant_set.add(m_tid)
                spec = StudioMappingSpec.model_validate(
                    {
                        "source_model": src_model,
                        "field_aliases": mrow.get("field_aliases", {}),
                        "value_maps": mrow.get("value_maps", {}),
                        "defaults": mrow.get("defaults", {}),
                    }
                )
                in_zip_studio_mappings[(m_tid, src_model)] = spec

            existing_map: dict[tuple[str, str], StudioMappingSpec] = {
                (tid_k, src_k.strip()): spec_v
                for (tid_k, src_k), spec_v in (existing_studio_mappings or {}).items()
                if src_k.strip().casefold() != "hr.employee"
            }
            effective_studio_mappings: dict[tuple[str, str], StudioMappingSpec] = {
                **in_zip_studio_mappings,
                **existing_map,
            }
            persisted_studio_mappings: dict[tuple[str, str], StudioMappingSpec] = {
                k: v
                for k, v in in_zip_studio_mappings.items()
                if k not in existing_map and k[1].strip().casefold() != "hr.employee"
            }

            # Scan ALL partners.jsonl rows (including is_company=False child contacts) FIRST
            # so customer-tenant partners can never enter GL004 staff authority maps.
            customer_partner_norms: set[str] = set()
            tenants: list[CanonicalTenant] = []
            tz_by_tenant: dict[str, str] = {}
            for prow in partner_rows:
                pid_str = str(prow["id"])
                comm_str = str(prow.get("commercial_partner_id") or pid_str)
                raw_row_tid = prow.get("tenant_id") or prow.get("tenant_slug")
                norm_pid = normalize_partner_ref(pid_str)
                norm_comm = normalize_partner_ref(comm_str)
                if norm_pid is not None:
                    customer_partner_norms.add(norm_pid)
                if norm_comm is not None:
                    customer_partner_norms.add(norm_comm)
                if not prow.get("is_company", False) or comm_str != pid_str:
                    continue
                raw_tid = str(raw_row_tid or f"tenant_arc_{pid_str}")
                tid = self._prefixed_slug(raw_tid)
                if expected_tid is not None and tid != expected_tid:
                    raise ArchiveSecurityError(
                        f"Archive partner tenant_id {tid!r} mismatches expected {expected_tid!r}"
                    )
                bundle_tenant_set.add(tid)
                prec = StudioFieldMapper.apply_record_mapping(
                    prow,
                    effective_studio_mappings.get((tid, "res.partner")),
                )
                tz_iana = str(prec.get("timezone_iana") or prec.get("tz") or "UTC")
                tz_by_tenant[tid] = tz_iana
                cal_raw = str(prec.get("work_calendar_code") or "ANZ_MON_FRI")
                cal_code: WorkCalendarCode = (
                    cal_raw  # type: ignore[assignment]
                    if cal_raw in {"ANZ_MON_FRI", "UAE_MON_FRI_FRI_PRAYER", "KSA_SUN_THU"}
                    else "ANZ_MON_FRI"
                )
                hols = [date.fromisoformat(str(d)) for d in _as_str_list(prec.get("holiday_dates"))]
                ext_t_ref = (
                    str(prec["external_tenant_ref"])
                    if prec.get("external_tenant_ref") not in (None, False, "")
                    else f"{tid}:{pid_str}"
                )
                norm_ext_t = normalize_partner_ref(ext_t_ref, tid)
                if norm_ext_t is not None:
                    customer_partner_norms.add(norm_ext_t)
                tenants.append(
                    CanonicalTenant(
                        tenant_id=tid,
                        external_system="archive_bundle",
                        external_tenant_ref=ext_t_ref,
                        commercial_partner_id=comm_str,
                        currency_code=str(prec.get("currency_code") or "AUD")[:3].upper(),
                        work_calendar_code=cal_code,
                        timezone_iana=tz_iana,
                        holiday_dates=hols,
                        regulatory_profile=_as_str_list(prec.get("regulatory_profile")),
                        required_clearances=_as_str_list(prec.get("required_clearances")),
                    )
                )

            pending_engineers: list[
                tuple[
                    dict[str, Any],
                    str,
                    str,
                    str | None,
                    int,
                    Decimal,
                    list[str] | None,
                    datetime | None,
                ]
            ] = []
            emp_ref_to_eng_id: dict[str, str] = {}
            emp_ref_to_partner: dict[str, str] = {}
            base_staff_partner_to_emp: dict[str, str] = {}
            emp_studio_spec = (
                control_employee_mapping.to_studio_mapping_spec()
                if control_employee_mapping is not None
                else None
            )

            for raw_erow in employee_rows:
                erow = (
                    StudioFieldMapper.apply_record_mapping(raw_erow, emp_studio_spec)
                    if emp_studio_spec is not None
                    else raw_erow
                )
                local_emp_ref = str(erow.get("external_engineer_ref") or erow["id"])
                raw_eng_slug = str(erow.get("engineer_id") or f"eng_arc_{local_emp_ref}")
                eng_id = self._prefixed_slug(raw_eng_slug)
                canonical_ext_ref = (
                    str(erow["external_engineer_ref"])
                    if erow.get("external_engineer_ref") not in (None, False, "")
                    else eng_id
                )
                cost = resolve_positive_hourly_cost(erow, self._default_cost)
                is_active = erow.get("active", True) is not False
                shift_mins = 0 if not is_active else int(erow.get("shift_minutes_free", 480))
                raw_p = (
                    raw_erow.get("partner_id")
                    or raw_erow.get("user_partner_id")
                    or raw_erow.get("work_contact_id")
                )
                p_ref: str | None = (
                    str(raw_p[0])
                    if isinstance(raw_p, (list, tuple)) and raw_p
                    else (str(raw_p).strip() if raw_p not in (None, False, "") else None)
                )
                norm_p = normalize_partner_ref(p_ref)
                is_customer_collision = norm_p is not None and norm_p in customer_partner_norms
                if is_customer_collision:
                    p_ref = None
                    norm_p = None
                elif norm_p is not None:
                    base_staff_partner_to_emp[norm_p] = local_emp_ref
                    emp_ref_to_partner[local_emp_ref] = norm_p
                    if "id" in raw_erow:
                        emp_ref_to_partner[str(raw_erow["id"])] = norm_p
                else:
                    synthetic_p = f"emp_partner:{local_emp_ref}"
                    base_staff_partner_to_emp[synthetic_p] = local_emp_ref
                    emp_ref_to_partner[local_emp_ref] = synthetic_p
                    if "id" in raw_erow:
                        emp_ref_to_partner[str(raw_erow["id"])] = synthetic_p

                emp_ref_to_eng_id[local_emp_ref] = eng_id
                if "id" in raw_erow:
                    emp_ref_to_eng_id[str(raw_erow["id"])] = eng_id
                raw_allowed = raw_erow.get("allowed_tenant_ids")
                allowed_list = (
                    [self._prefixed_slug(t) for t in _as_str_list(raw_allowed)]
                    if raw_allowed is not None and raw_allowed is not False
                    else None
                )
                wd = _parse_utc(raw_erow["write_date"]) if raw_erow.get("write_date") else None
                pending_engineers.append(
                    (
                        erow,
                        eng_id,
                        canonical_ext_ref,
                        p_ref,
                        shift_mins,
                        cost,
                        allowed_list,
                        wd,
                    )
                )

            agreements: list[CanonicalAgreement] = []
            clauses: list[CanonicalContractClause] = []
            diagnostics: list[IngestionDiagnostic] = []

            for arow in agreement_rows:
                tid = self._prefixed_slug(str(arow["tenant_id"]))
                if expected_tid is not None and tid != expected_tid:
                    raise ArchiveSecurityError(
                        f"Archive agreement tenant_id {tid!r} mismatches expected {expected_tid!r}"
                    )
                bundle_tenant_set.add(tid)
                arec = StudioFieldMapper.apply_record_mapping(
                    arow,
                    effective_studio_mappings.get((tid, "sale.order")),
                )
                tz_iana = tz_by_tenant.get(tid, "UTC")
                agr_ref = str(arec.get("external_agreement_ref") or arec.get("name") or arec["id"])
                if arec.get("valid_from"):
                    v_from = _parse_utc(arec["valid_from"])
                    v_to = _parse_utc(arec["valid_to"]) if arec.get("valid_to") else None
                else:
                    s_d = date.fromisoformat(str(arec.get("date_start") or "2026-01-01")[:10])
                    raw_end = arec.get("date_end")
                    e_d = (
                        date.fromisoformat(str(raw_end)[:10])
                        if raw_end not in (None, False, "")
                        else None
                    )
                    v_from, v_to = anchor_local_date_window(s_d, e_d, tz_iana)

                arch_raw = str(arec.get("archetype") or "AYCE").upper()
                arch: AgreementArchetype = (
                    arch_raw  # type: ignore[assignment]
                    if arch_raw in {"AYCE", "PREPAID_BLOCK", "RETAINER", "TM"}
                    else "AYCE"
                )
                rc_raw = arec.get("rate_card_matrix")
                rc_matrix = (
                    {str(k): Decimal(str(v)).quantize(Decimal("0.01")) for k, v in rc_raw.items()}
                    if isinstance(rc_raw, Mapping) and rc_raw
                    else {"STANDARD": Decimal("220.00"), "AFTER_HOURS": Decimal("330.00")}
                )
                att_paths = [
                    p.replace("\\", "/").lstrip("./")
                    for p in _as_str_list(arec.get("contract_attachments"))
                ]
                raw_sched = arec.get("rate_schedule")
                rate_sched = (
                    [dict(e) for e in raw_sched if isinstance(e, Mapping)]
                    if isinstance(raw_sched, list)
                    else []
                )
                raw_routing = arec.get("realization_routing")
                realization_routing = (
                    {str(k): str(v) for k, v in raw_routing.items()}
                    if isinstance(raw_routing, Mapping)
                    else {}
                )
                raw_cadence = str(arec.get("prepaid_reset_cadence") or "MONTHLY").upper()
                cadence: PrepaidResetCadence = (
                    "AGREEMENT_TERM" if raw_cadence == "AGREEMENT_TERM" else "MONTHLY"
                )
                b1_opt_in = bool(arec.get("b1_value_covered_delivery", False))
                raw_b1_rate = arec.get("b1_covered_salaried_rate")
                b1_rate = (
                    Decimal(str(raw_b1_rate)).quantize(Decimal("0.01"))
                    if raw_b1_rate not in (None, False, "")
                    else None
                )
                agr = CanonicalAgreement(
                    tenant_id=tid,
                    external_system="archive_bundle",
                    external_agreement_ref=agr_ref,
                    archetype=arch,
                    valid_from=v_from,
                    valid_to=v_to,
                    monthly_mrr=Decimal(str(arec.get("monthly_mrr") or "0.00")).quantize(
                        Decimal("0.01")
                    ),
                    target_ehr_floor=Decimal(
                        str(arec.get("target_ehr_floor") or "165.00")
                    ).quantize(Decimal("0.01")),
                    prepaid_hours_cap=Decimal(
                        str(arec.get("prepaid_hours_cap") or "0.00")
                    ).quantize(Decimal("0.01")),
                    rate_card_matrix=rc_matrix,
                    rate_schedule=rate_sched,
                    realization_routing=realization_routing,
                    prepaid_reset_cadence=cadence,
                    b1_value_covered_delivery=b1_opt_in,
                    b1_covered_salaried_rate=b1_rate,
                    contract_attachments=att_paths,
                    write_date=_parse_utc(arec["write_date"]) if arec.get("write_date") else None,
                )
                agreements.append(agr)

                for att_rel in att_paths:
                    att_bytes = entries.get(att_rel)
                    if att_bytes is None:
                        continue
                    if att_rel.lower().endswith(".pdf"):
                        c_list, c_diags = self._parser.parse_pdf_bytes(
                            pdf_bytes=att_bytes,
                            tenant_id=tid,
                            external_system="archive_bundle",
                            external_agreement_ref=agr_ref,
                            attachment_ref=att_rel,
                            timezone_iana=tz_iana,
                            default_valid_from=v_from,
                            default_valid_to=v_to,
                        )
                    else:
                        c_list, c_diags = self._parser.parse_text(
                            raw_text=att_bytes.decode("utf-8"),
                            tenant_id=tid,
                            external_system="archive_bundle",
                            external_agreement_ref=agr_ref,
                            attachment_ref=att_rel,
                            timezone_iana=tz_iana,
                            default_valid_from=v_from,
                            default_valid_to=v_to,
                        )
                    clauses.extend(c_list)
                    diagnostics.extend(c_diags)

            work_events: list[CanonicalWorkEvent] = []
            event_lookup: dict[tuple[str, str, str], CanonicalWorkEvent] = {}
            for wrow in event_rows:
                tid = self._prefixed_slug(str(wrow["tenant_id"]))
                if expected_tid is not None and tid != expected_tid:
                    raise ArchiveSecurityError(
                        f"Archive work_event tenant_id {tid!r} mismatches expected {expected_tid!r}"
                    )
                bundle_tenant_set.add(tid)
                src_raw = str(
                    wrow.get("external_source_model")
                    or wrow.get("source_model")
                    or "helpdesk.ticket"
                )
                ev_src_model: WorkEventSourceModel = (
                    "project.task" if src_raw == "project.task" else "helpdesk.ticket"
                )
                wrec = StudioFieldMapper.apply_record_mapping(
                    wrow,
                    effective_studio_mappings.get((tid, ev_src_model)),
                )
                ev_ref = str(wrec.get("external_event_ref") or wrec["id"])
                agr_ref_opt = (
                    str(wrec["agreement_ref"])
                    if wrec.get("agreement_ref") not in (None, False, "")
                    else (
                        str(wrec["external_agreement_ref"])
                        if wrec.get("external_agreement_ref") not in (None, False, "")
                        else None
                    )
                )
                prio_raw = str(wrec.get("priority_level") or "P3").upper()
                prio: PriorityLevel = (
                    prio_raw  # type: ignore[assignment]
                    if prio_raw in {"P1", "P2", "P3", "P4"}
                    else "P3"
                )
                tier_raw = str(wrec.get("escalation_tier") or "L1").upper()
                tier: EscalationTier = (
                    tier_raw  # type: ignore[assignment]
                    if tier_raw in {"L1", "L2", "L3"}
                    else "L1"
                )
                svc_dt = _parse_utc(wrec["service_timestamp"])
                raw_sla = wrec.get("authoritative_sla_due_at")
                sla_dt = _parse_utc(raw_sla) if raw_sla not in (None, False, "") else None
                raw_s_start = wrec.get("shift_start_ts")
                raw_s_end = wrec.get("shift_end_ts")
                s_start_dt = (
                    _parse_utc(raw_s_start) if raw_s_start not in (None, False, "") else None
                )
                s_end_dt = _parse_utc(raw_s_end) if raw_s_end not in (None, False, "") else None
                custom_fields = extract_work_event_custom_fields(
                    wrec,
                    effective_studio_mappings.get((tid, ev_src_model)),
                )
                we = CanonicalWorkEvent(
                    tenant_id=tid,
                    external_system="archive_bundle",
                    external_source_model=ev_src_model,
                    external_event_ref=ev_ref,
                    external_agreement_ref=agr_ref_opt,
                    priority_level=prio,
                    service_timestamp=svc_dt,
                    authoritative_sla_due_at=sla_dt,
                    escalation_tier=tier,
                    ci_asset_refs=_as_str_list(wrec.get("ci_asset_refs")),
                    custom_fields=custom_fields,
                    shift_start_ts=s_start_dt,
                    shift_end_ts=s_end_dt,
                    write_date=_parse_utc(wrec["write_date"]) if wrec.get("write_date") else None,
                )
                work_events.append(we)
                event_lookup[(tid, ev_src_model, ev_ref)] = we

            timesheets: list[CanonicalTimesheetEntry] = []
            for trow in timesheet_rows:
                tid = self._prefixed_slug(str(trow["tenant_id"]))
                if expected_tid is not None and tid != expected_tid:
                    raise ArchiveSecurityError(
                        f"Archive timesheet tenant_id {tid!r} mismatches expected {expected_tid!r}"
                    )
                bundle_tenant_set.add(tid)
                hrs = Decimal(str(trow.get("hours") or trow.get("unit_amount") or "0")).quantize(
                    Decimal("0.01")
                )
                if hrs <= Decimal("0.00"):
                    continue
                src_raw = str(
                    trow.get("external_source_model")
                    or trow.get("source_model")
                    or "helpdesk.ticket"
                )
                ts_src_model: WorkEventSourceModel = (
                    "project.task" if src_raw == "project.task" else "helpdesk.ticket"
                )
                ev_ref = str(trow.get("external_event_ref") or trow["event_ref"])
                raw_emp = str(trow.get("employee_id") or trow.get("engineer_id"))
                eng_slug = emp_ref_to_eng_id.get(raw_emp, self._prefixed_slug(raw_emp))
                timesheets.append(
                    CanonicalTimesheetEntry(
                        tenant_id=tid,
                        external_system="archive_bundle",
                        external_timesheet_ref=str(
                            trow.get("external_timesheet_ref") or trow["id"]
                        ),
                        external_source_model=ts_src_model,
                        external_event_ref=ev_ref,
                        engineer_id=eng_slug,
                        hours=hrs,
                        service_timestamp=_parse_utc(trow["service_timestamp"]),
                        write_date=(
                            _parse_utc(trow["write_date"]) if trow.get("write_date") else None
                        ),
                    )
                )

            chatter_notes: list[CanonicalChatterNote] = []
            for crow in chatter_rows:
                tid = self._prefixed_slug(str(crow["tenant_id"]))
                if expected_tid is not None and tid != expected_tid:
                    raise ArchiveSecurityError(
                        f"Archive chatter tenant_id {tid!r} mismatches expected {expected_tid!r}"
                    )
                bundle_tenant_set.add(tid)
                m_model = str(
                    crow.get("external_source_model") or crow.get("model") or "helpdesk.ticket"
                )
                ev_ref_opt = (
                    str(crow["res_id"])
                    if crow.get("res_id") not in (None, False, "")
                    else (
                        str(crow["external_event_ref"])
                        if crow.get("external_event_ref") not in (None, False, "")
                        else None
                    )
                )
                parent_we = (
                    event_lookup.get((tid, m_model, ev_ref_opt)) if ev_ref_opt is not None else None
                )
                agr_ref_opt = (
                    str(crow["agreement_ref"])
                    if crow.get("agreement_ref") not in (None, False, "")
                    else (parent_we.external_agreement_ref if parent_we else None)
                )

                # Per-tenant verified staff map (engineers + permitted COMMERCIAL_APPROVERs)
                tenant_staff_map: dict[str, str] = dict(base_staff_partner_to_emp)
                for appr in verified_staff_approvers or ():
                    if (
                        appr.staff_role != "COMMERCIAL_APPROVER"
                        or appr.external_system != "archive_bundle"
                    ):
                        continue
                    if appr.allowed_tenant_ids is not None and tid not in appr.allowed_tenant_ids:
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
                    tenant_staff_map.setdefault(a_norm_p, appr.engineer_id)

                author_pid: str | None = None
                claimed_emp = (
                    str(crow["author_employee_ref"])
                    if crow.get("author_employee_ref") not in (None, False, "")
                    else None
                )
                norm_author_id = normalize_partner_ref(crow.get("author_id"))
                if norm_author_id is not None and norm_author_id in customer_partner_norms:
                    author_pid = None
                elif claimed_emp is not None and claimed_emp in emp_ref_to_partner:
                    expected_partner = emp_ref_to_partner[claimed_emp]
                    if norm_author_id is None or norm_author_id == expected_partner:
                        author_pid = expected_partner
                elif norm_author_id is not None and norm_author_id in tenant_staff_map:
                    author_pid = norm_author_id

                svc_dt = (
                    parent_we.service_timestamp
                    if parent_we is not None
                    else _parse_utc(
                        crow.get("date") or crow.get("service_timestamp") or "2026-06-15T00:00:00Z"
                    )
                )
                raw_msg_dt = crow.get("date") or crow.get("write_date")
                msg_dt = _parse_utc(raw_msg_dt) if raw_msg_dt not in (None, False, "") else None
                note = self._sanitizer.parse_message(
                    tenant_id=tid,
                    external_system="archive_bundle",
                    external_message_ref=str(crow.get("external_message_ref") or crow["id"]),
                    external_source_model=m_model,
                    raw_body_html=str(crow.get("body") or ""),
                    author_partner_ref=author_pid,
                    internal_staff_partner_to_emp=tenant_staff_map,
                    service_timestamp=svc_dt,
                    timezone_iana=tz_by_tenant.get(tid, "UTC"),
                    external_event_ref=ev_ref_opt,
                    external_agreement_ref=agr_ref_opt,
                    write_date=(_parse_utc(crow["write_date"]) if crow.get("write_date") else None),
                    message_timestamp=msg_dt,
                )
                chatter_notes.append(note)

            default_allowed_tids: list[str] | None = (
                sorted(bundle_tenant_set) if bundle_tenant_set else None
            )
            engineers: list[CanonicalEngineer] = [
                CanonicalEngineer(
                    engineer_id=eng_id,
                    external_system="archive_bundle",
                    external_engineer_ref=canonical_ext_ref,
                    partner_ref=p_ref,
                    held_clearances=_as_str_list(erow.get("held_clearances")),
                    skill_tags=_as_str_list(erow.get("skill_tags")),
                    shift_minutes_free=shift_mins,
                    loaded_hourly_cost=cost,
                    allowed_tenant_ids=(
                        allowed_list
                        if allowed_list is not None
                        else (
                            list(default_allowed_tids) if default_allowed_tids is not None else None
                        )
                    ),
                    write_date=wd,
                )
                for (
                    erow,
                    eng_id,
                    canonical_ext_ref,
                    p_ref,
                    shift_mins,
                    cost,
                    allowed_list,
                    wd,
                ) in pending_engineers
            ]
        except ArchiveSecurityError:
            raise
        except (
            UnicodeDecodeError,
            json.JSONDecodeError,
            KeyError,
            ValueError,
            OverflowError,
            TypeError,
            InvalidOperation,
            ValidationError,
        ) as exc:
            raise ArchiveSecurityError(f"Malformed archive payload: {exc}") from exc

        return CanonicalIngestionBundle(
            external_system="archive_bundle",
            engineers=engineers,
            tenants=tenants,
            agreements=agreements,
            work_events=work_events,
            timesheets=timesheets,
            clauses=clauses,
            chatter_notes=chatter_notes,
            studio_mappings=persisted_studio_mappings,
            diagnostics=diagnostics,
        )
