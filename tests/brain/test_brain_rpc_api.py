"""Wave 2 tests: FastAPI `/rpc/v1/brain/*` Firewall RPCs, sidecar token isolation & 5 MiB cap."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from fastapi.testclient import TestClient

from graphlode.brain.models import MAX_BRAIN_INGEST_BYTES
from graphlode.sandbox.api import create_sandbox_app
from tests.conftest import DbEndpoints, seed_tenant


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def test_brain_firewall_rpcs_sidecar_token_isolation_and_body_cap(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    tid = _uid("brain_rpc")
    with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
        seed_tenant(cur, tenant_id=tid)
        conn.commit()

    internal_tok = "int_rpc_token_0123456789_abcdef_xyz"
    sidecar_tok = "sidecar_ingest_token_9876543210_xyz"

    app = create_sandbox_app(
        app_dsn=db_endpoints.app_dsn,
        runtime_dir=tmp_path / "rt",
        internal_rpc_token=internal_tok,
        ingest_sidecar_token=sidecar_tok,
        require_brain_scrub_attestation=True,
    )

    with TestClient(app) as client:
        valid_bundle = {
            "tenant_id": tid,
            "source_system": "sidecar_crm",
            "scrub_attestation": {
                "scrubber_version": "2.0.0",
                "scrubbed_at": datetime.now(UTC).isoformat(),
                "pii_fields_redacted": 3,
                "attestation_sha256": "c" * 64,
            },
            "nodes": [
                {
                    "node_id": "account:A1",
                    "node_type": "Account",
                    "external_id": "A1",
                    "display_name": "Alpha Account",
                    "attributes": {},
                    "source_system": "sidecar_crm",
                }
            ],
            "edges": [],
            "evidence_docs": [
                {
                    "evidence_id": "ev:doc:1",
                    "source_system": "sidecar_crm",
                    "doc_type": "PolicyDoc",
                    "external_id": "POL-1",
                    "title": "Refund Policy <img src=x>",
                    "body_text": "Refund requests require manager sign-off.",
                    "linked_node_id": "account:A1",
                    "is_internal_only": True,
                }
            ],
        }

        # 1. Token separation: missing token or wrong internal token rejected on /ingest (401)
        assert client.post("/rpc/v1/brain/ingest", json=valid_bundle).status_code == 401
        assert (
            client.post(
                "/rpc/v1/brain/ingest",
                json=valid_bundle,
                headers={"X-Graphlode-Internal-Token": internal_tok},
            ).status_code
            == 401
        )

        # Sidecar token MUST NOT work on /verify, /access_check, /retrieve, or /sandbox/health
        for path, body in (
            ("/rpc/v1/brain/verify", {"tenant_id": tid, "payload": {}}),
            (
                "/rpc/v1/brain/access_check",
                {
                    "tenant_id": tid,
                    "requester_role": "EXTERNAL_CUSTOMER",
                    "target_kind": "EVIDENCE_DOC",
                    "target_id": "ev:doc:1",
                },
            ),
            ("/rpc/v1/brain/retrieve", {"tenant_id": tid, "query": "refund"}),
        ):
            r_bad = client.post(
                path,
                json=body,
                headers={"X-Graphlode-Internal-Token": sidecar_tok},
            )
            assert r_bad.status_code == 401
        assert (
            client.get(
                "/rpc/v1/sandbox/health",
                headers={"X-Graphlode-Internal-Token": sidecar_tok},
            ).status_code
            == 401
        )

        # 2. Missing scrub_attestation rejected (400) when require_brain_scrub_attestation=True
        no_scrub = {k: v for k, v in valid_bundle.items() if k != "scrub_attestation"}
        r_noscrub = client.post(
            "/rpc/v1/brain/ingest",
            json=no_scrub,
            headers={"X-Graphlode-Ingest-Token": sidecar_tok},
        )
        assert r_noscrub.status_code == 400
        assert "scrub_attestation" in r_noscrub.json()["detail"]

        # 3. > 5 MiB payload rejected with 413 BEFORE JSON decode
        oversized = b"{" + (b" " * (MAX_BRAIN_INGEST_BYTES + 16)) + b"}"
        r_big = client.post(
            "/rpc/v1/brain/ingest",
            content=oversized,
            headers={
                "X-Graphlode-Ingest-Token": sidecar_tok,
                "Content-Type": "application/json",
            },
        )
        assert r_big.status_code == 413

        # Malformed JSON & non-object JSON rejected with 400
        assert (
            client.post(
                "/rpc/v1/brain/ingest",
                content=b"{not-json",
                headers={"X-Graphlode-Ingest-Token": sidecar_tok},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/rpc/v1/brain/ingest",
                json=["not", "an", "object"],
                headers={"X-Graphlode-Ingest-Token": sidecar_tok},
            ).status_code
            == 400
        )

        # Invalid Pydantic bundle returns 400
        assert (
            client.post(
                "/rpc/v1/brain/ingest",
                json={"tenant_id": tid, "source_system": "INVALID SOURCE!"},
                headers={"X-Graphlode-Ingest-Token": sidecar_tok},
            ).status_code
            == 400
        )

        # Invalid tenant slug on /verify, /access_check, /retrieve returns 400 (GL007)
        for path, body in (
            ("/rpc/v1/brain/verify", {"tenant_id": "BAD-TENANT!", "payload": {}}),
            (
                "/rpc/v1/brain/access_check",
                {
                    "tenant_id": "BAD-TENANT!",
                    "requester_role": "EXTERNAL_CUSTOMER",
                    "target_kind": "NODE",
                    "target_id": "account:A1",
                },
            ),
            ("/rpc/v1/brain/retrieve", {"tenant_id": "BAD-TENANT!", "query": "refund"}),
        ):
            r_bad_tid = client.post(
                path,
                json=body,
                headers={"X-Graphlode-Internal-Token": internal_tok},
            )
            assert r_bad_tid.status_code == 400
            assert r_bad_tid.json()["detail"]["code"] == "GL007"

        # Invalid Content-Length header returns 400; huge Content-Length returns 413 early
        assert (
            client.post(
                "/rpc/v1/brain/ingest",
                content=b"{}",
                headers={
                    "X-Graphlode-Ingest-Token": sidecar_tok,
                    "Content-Length": "not-an-int",
                },
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/rpc/v1/brain/ingest",
                content=b"{}",
                headers={
                    "X-Graphlode-Ingest-Token": sidecar_tok,
                    "Content-Length": str(MAX_BRAIN_INGEST_BYTES + 100),
                },
            ).status_code
            == 413
        )

        # 4. Valid sidecar ingest succeeds (200)
        r_ing = client.post(
            "/rpc/v1/brain/ingest",
            json=valid_bundle,
            headers={"X-Graphlode-Ingest-Token": sidecar_tok},
        )
        assert r_ing.status_code == 200
        ing_data = r_ing.json()
        assert ing_data["nodes_upserted"] == 1
        assert ing_data["docs_upserted"] == 1
        assert ing_data["audit_seq"] == 1

        # 5. Internal RPC token drives /verify, /access_check, and /retrieve cleanly
        r_ver = client.post(
            "/rpc/v1/brain/verify",
            json={"tenant_id": tid, "payload": {"line_items": [{"quantity": -2}]}},
            headers={"X-Graphlode-Internal-Token": internal_tok},
        )
        assert r_ver.status_code == 200
        ver_data = r_ver.json()
        assert ver_data["allowed"] is False
        assert ver_data["violations"][0]["violation_code"] == "CB_INVALID_PAYLOAD"
        assert len(ver_data["policy_fingerprint_sha256"]) == 64

        r_acc = client.post(
            "/rpc/v1/brain/access_check",
            json={
                "tenant_id": tid,
                "requester_role": "EXTERNAL_CUSTOMER",
                "requester_contact": "CONT-X",
                "target_kind": "EVIDENCE_DOC",
                "target_id": "ev:doc:1",
            },
            headers={"X-Graphlode-Internal-Token": internal_tok},
        )
        assert r_acc.status_code == 200
        assert r_acc.json()["allowed"] is False

        r_ret_ext = client.post(
            "/rpc/v1/brain/retrieve",
            json={"tenant_id": tid, "query": "refund", "requester_role": "EXTERNAL_CUSTOMER"},
            headers={"X-Graphlode-Internal-Token": internal_tok},
        )
        assert r_ret_ext.status_code == 200
        assert r_ret_ext.json()["hits"] == []

        r_ret_int = client.post(
            "/rpc/v1/brain/retrieve",
            json={"tenant_id": tid, "query": "refund", "requester_role": "INTERNAL_STAFF"},
            headers={"X-Graphlode-Internal-Token": internal_tok},
        )
        assert r_ret_int.status_code == 200
        hits = r_ret_int.json()["hits"]
        assert len(hits) == 1
        assert "&lt;img src=x&gt;" in hits[0]["title"]
