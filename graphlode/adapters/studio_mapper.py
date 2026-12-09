"""Declarative zero-SSH x_studio_* field and picklist translator."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import psycopg

from graphlode.adapters.models import StudioMappingSpec
from graphlode.db.errors import map_psycopg_error
from graphlode.sandbox.outbox import validate_tenant_slug


def _is_odoo_empty(val: Any) -> bool:
    """Treat None, empty string, or Odoo's False sentinel on non-boolean fields as missing."""
    return val is None or val is False or (isinstance(val, str) and val.strip() == "")


class StudioFieldMapper:
    """Stateless translator applying tenant StudioMappingSpec rules to raw records."""

    @staticmethod
    def apply_record_mapping(
        raw_record: Mapping[str, Any],
        mapping: StudioMappingSpec | None,
    ) -> dict[str, Any]:
        result = dict(raw_record)
        if mapping is None:
            return result

        for canonical_field, source_field in mapping.field_aliases.items():
            if source_field in raw_record and not _is_odoo_empty(raw_record[source_field]):
                result[canonical_field] = raw_record[source_field]

        for canonical_field, vmap in mapping.value_maps.items():
            if canonical_field in result and not _is_odoo_empty(result[canonical_field]):
                cur_val = result[canonical_field]
                lookup_key = cur_val if isinstance(cur_val, str) else str(cur_val)
                if lookup_key in vmap:
                    result[canonical_field] = vmap[lookup_key]

        for canonical_field, default_val in mapping.defaults.items():
            if canonical_field not in result or _is_odoo_empty(result[canonical_field]):
                result[canonical_field] = default_val

        return result


def load_tenant_mappings(
    conn: psycopg.Connection[Any],
    tenant_id: str,
) -> dict[str, StudioMappingSpec]:
    """Load active (unsuperseded) x_studio_mapping rows for a tenant under FORCE RLS."""
    tid = validate_tenant_slug(tenant_id)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                (tid,),
            )
            cur.execute(
                """
                SELECT external_entity_ref, canonical_payload
                  FROM graphlode.domain_entities
                 WHERE tenant_id = %s
                   AND entity_type = 'x_studio_mapping'
                   AND tx_superseded_at IS NULL
                 ORDER BY tx_recorded_at ASC;
                """,
                (tid,),
            )
            rows = cur.fetchall()
    except psycopg.Error as exc:  # pragma: no cover - defensive GL error translation
        mapped = map_psycopg_error(exc)
        if mapped is not None:
            raise mapped from exc
        raise

    mappings: dict[str, StudioMappingSpec] = {}
    for ext_ref, payload in rows:
        data = dict(payload) if isinstance(payload, Mapping) else {}
        data.pop("content_sha256", None)
        if "source_model" not in data and isinstance(ext_ref, str):
            data["source_model"] = ext_ref
        spec = StudioMappingSpec.model_validate(data)
        mappings[spec.source_model] = spec
    return mappings
