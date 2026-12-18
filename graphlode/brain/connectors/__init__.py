"""Zero-new-dependency connectors projecting normalized records into `graphlode_brain`."""

from graphlode.brain.connectors.odoo_projector import (
    ingest_odoo_bundle_into_brain,
    project_odoo_bundle_to_brain,
)

__all__ = ["ingest_odoo_bundle_into_brain", "project_odoo_bundle_to_brain"]
