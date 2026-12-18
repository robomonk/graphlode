"""Background outbox worker (`graphlode-worker`) and offboarding CLI (`graphlode-offboard`)."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import threading
from pathlib import Path
from typing import Any

import psycopg

from graphlode.adapters.odoo_rpc import (
    ExternalOdooRpcTransport,
    OdooRpcClient,
    OdooRpcConfig,
)
from graphlode.db.tx import (
    audit_log,
    configure_json_logging,
    read_env_or_file,
    resolve_role_dsn,
    validate_cli_dsn,
)
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.outbox import (
    CompositeOutboxTransport,
    LocalSpoolTransport,
    OutboxTransport,
    OutboxWorker,
    validate_tenant_slug,
)
from graphlode.sandbox.trajectory import purge_tenant_runtime_artifacts

_LOGGER = logging.getLogger("graphlode.worker")


def _build_worker_transport(runtime_dir: Path) -> OutboxTransport:
    env_odoo_url = os.environ.get("GRAPHLODE_ODOO_BASE_URL", "").strip()
    if not env_odoo_url:
        return LocalSpoolTransport(runtime_dir=runtime_dir)
    raw_origins = os.environ.get("GRAPHLODE_ODOO_ALLOWED_ORIGINS", "")
    origins = frozenset(part.strip() for part in raw_origins.split(",") if part.strip())
    proto_raw = os.environ.get("GRAPHLODE_ODOO_PROTOCOL", "json2").strip().lower()
    if proto_raw not in {"json2", "jsonrpc"}:
        raise ValueError(
            f"Unsupported GRAPHLODE_ODOO_PROTOCOL {proto_raw!r}; expected 'json2' or 'jsonrpc'"
        )
    uid_raw = os.environ.get("GRAPHLODE_ODOO_UID", "").strip()
    ca_raw = os.environ.get("GRAPHLODE_ODOO_CA_BUNDLE", "").strip()
    client = OdooRpcClient(
        OdooRpcConfig(
            base_url=env_odoo_url,
            allowed_origins=origins,
            api_key=read_env_or_file("GRAPHLODE_ODOO_API_KEY", ""),
            protocol=proto_raw,  # type: ignore[arg-type]
            db_name=os.environ.get("GRAPHLODE_ODOO_DB", "").strip() or None,
            uid=int(uid_raw) if uid_raw else None,
            ca_bundle_path=Path(ca_raw) if ca_raw else None,
        )
    )
    return CompositeOutboxTransport(
        odoo_transport=ExternalOdooRpcTransport(client),
        spool_transport=LocalSpoolTransport(runtime_dir=runtime_dir),
    )


def run_worker_cycle(
    pool: ConnectionCheckoutPool,
    *,
    transport: OutboxTransport,
    batch_limit: int = 25,
) -> dict[str, int]:
    """Drain due outbox items across all registered tenants in one safe pass."""
    worker = OutboxWorker(app_dsn=pool.dsn, transport=transport, pool=pool)
    tenants: list[str] = []
    with pool.connection() as conn, conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout = '2s';")
        cur.execute("SELECT tenant_id FROM graphlode_ops.list_tenant_directory();")
        tenants = [str(r[0]) for r in cur.fetchall() if r and r[0]]
        conn.rollback()

    totals = {"tenants": len(tenants), "claimed": 0, "dispatched": 0, "dead_lettered": 0}
    for tid in tenants:
        try:
            res = worker.drain_tenant_batch(tid, limit=batch_limit)
            totals["claimed"] += res.claimed_count
            totals["dispatched"] += res.dispatched_count
            totals["dead_lettered"] += res.dead_lettered_count
        except Exception:
            _LOGGER.exception("Worker outbox drain failed for tenant %s", tid)
    return totals


def main(argv: list[str] | None = None) -> int:
    """Periodic background outbox drain daemon (runs on worker-vlan)."""
    configure_json_logging()
    parser = argparse.ArgumentParser(prog="graphlode-worker")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run one drain cycle across all tenants and exit",
    )
    parser.add_argument(
        "--poll-seconds",
        type=float,
        default=float(os.environ.get("GRAPHLODE_WORKER_POLL_SECONDS", "5")),
        help="Polling interval in seconds (default 5.0)",
    )
    parser.add_argument(
        "--batch-limit",
        type=int,
        default=int(os.environ.get("GRAPHLODE_WORKER_BATCH_LIMIT", "25")),
        help="Max outbox rows claimed per tenant per cycle (default 25)",
    )
    args = parser.parse_args(argv)

    app_dsn = resolve_role_dsn(
        "GRAPHLODE_APP_DSN",
        role_user="graphlode_app",
        password_env="GRAPHLODE_APP_PASSWORD",
    )
    validate_cli_dsn(app_dsn, env_name="GRAPHLODE_APP_DSN")
    runtime_dir = Path(os.environ.get("GRAPHLODE_RUNTIME_DIR", "/var/lib/graphlode"))
    transport = _build_worker_transport(runtime_dir)

    stop_event = threading.Event()

    def _handle_stop(_signum: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    pool = ConnectionCheckoutPool(dsn=app_dsn, min_size=1, max_size=4)
    try:
        audit_log(_LOGGER, "worker_started", poll_seconds=args.poll_seconds, once=args.once)
        while not stop_event.is_set():
            totals = run_worker_cycle(pool, transport=transport, batch_limit=args.batch_limit)
            if totals["claimed"] > 0 or totals["dead_lettered"] > 0:
                audit_log(_LOGGER, "worker_cycle_completed", **totals)
            if args.once:
                break
            stop_event.wait(timeout=max(0.5, args.poll_seconds))
    finally:
        pool.close()
        audit_log(_LOGGER, "worker_stopped")
    return 0


def offboard_tenant(
    *,
    control_dsn: str,
    tenant_id: str,
    runtime_dir: Path | None = None,
) -> bool:
    """Deprovision a tenant's relational rows, AGE graph, and local skill projections."""
    validate_cli_dsn(control_dsn, env_name="GRAPHLODE_CONTROL_DSN")
    tid = validate_tenant_slug(tenant_id)
    with psycopg.connect(control_dsn, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
    if runtime_dir is not None:
        purge_tenant_runtime_artifacts(runtime_dir, tid)
    audit_log(_LOGGER, "tenant_offboarded_cli", tenant_id=tid)
    return True


def offboard_main(argv: list[str] | None = None) -> int:
    """Zero-SSH CLI wrapper for deprovisioning a tenant via GRAPHLODE_CONTROL_DSN."""
    configure_json_logging()
    parser = argparse.ArgumentParser(prog="graphlode-offboard")
    parser.add_argument("tenant_id", help="Tenant slug to permanently deprovision")
    args = parser.parse_args(argv)
    ctrl_dsn = resolve_role_dsn(
        "GRAPHLODE_CONTROL_DSN",
        role_user="graphlode_control",
        password_env="GRAPHLODE_CONTROL_PASSWORD",
    )
    runtime_dir = Path(os.environ.get("GRAPHLODE_RUNTIME_DIR", "/var/lib/graphlode"))
    offboard_tenant(control_dsn=ctrl_dsn, tenant_id=args.tenant_id, runtime_dir=runtime_dir)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
