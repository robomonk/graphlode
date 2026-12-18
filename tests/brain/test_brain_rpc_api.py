"""Wave 2 tests: FastAPI `/rpc/v1/brain/*` Firewall RPCs, sidecar token isolation & DoS guards."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from graphlode.brain.models import MAX_BRAIN_INGEST_BYTES
from graphlode.sandbox.api import create_sandbox_app
from tests.conftest import DbEndpoints, seed_tenant


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def test_brain_firewall_rpcs_sidecar_isolation_scopes_status_codes_and_streaming_cap(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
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

    try:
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

            # 1. Strict sidecar token isolation (401 on wrong token OR wrong header!)
            assert client.post("/rpc/v1/brain/ingest", json=valid_bundle).status_code == 401
            assert (
                client.post(
                    "/rpc/v1/brain/ingest",
                    json=valid_bundle,
                    headers={"X-Graphlode-Internal-Token": internal_tok},
                ).status_code
                == 401
            )
            # Passing sidecar token via X-Graphlode-Internal-Token MUST ALSO be rejected!
            assert (
                client.post(
                    "/rpc/v1/brain/ingest",
                    json=valid_bundle,
                    headers={"X-Graphlode-Internal-Token": sidecar_tok},
                ).status_code
                == 401
            )

            # Sidecar token MUST NOT work on /verify, /access_check, /retrieve, /sandbox, /workbench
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
                assert (
                    client.post(
                        path,
                        json=body,
                        headers={"X-Graphlode-Internal-Token": sidecar_tok},
                    ).status_code
                    == 401
                )
            assert (
                client.get(
                    "/rpc/v1/sandbox/health",
                    headers={"X-Graphlode-Internal-Token": sidecar_tok},
                ).status_code
                == 401
            )
            assert (
                client.post(
                    "/rpc/v1/workbench/session",
                    json={"token": sidecar_tok},
                    headers={"X-Graphlode-Request": "1"},
                ).status_code
                == 401
            )

            # 2. Unauthorized access_scope in sidecar bundle rejected with 403 (defeats RLS bypass!)
            escalated_bundle = {
                **valid_bundle,
                "nodes": [{**valid_bundle["nodes"][0], "access_scope": "dept:hr"}],
            }
            assert (
                client.post(
                    "/rpc/v1/brain/ingest",
                    json=escalated_bundle,
                    headers={"X-Graphlode-Ingest-Token": sidecar_tok},
                ).status_code
                == 403
            )

            # 3. Missing scrub_attestation -> 400; unknown tenant -> 404; dangling FK -> 400
            no_scrub = {k: v for k, v in valid_bundle.items() if k != "scrub_attestation"}
            assert (
                client.post(
                    "/rpc/v1/brain/ingest",
                    json=no_scrub,
                    headers={"X-Graphlode-Ingest-Token": sidecar_tok},
                ).status_code
                == 400
            )
            assert (
                client.post(
                    "/rpc/v1/brain/ingest",
                    json={**valid_bundle, "tenant_id": "missing_tenant_999"},
                    headers={"X-Graphlode-Ingest-Token": sidecar_tok},
                ).status_code
                == 404
            )
            bad_edge_bundle = {
                **valid_bundle,
                "edges": [
                    {
                        "edge_id": "e:dangling",
                        "src_node_id": "account:A1",
                        "dst_node_id": "node:does_not_exist",
                        "edge_type": "LINKS",
                        "source_system": "sidecar_crm",
                    }
                ],
            }
            assert (
                client.post(
                    "/rpc/v1/brain/ingest",
                    json=bad_edge_bundle,
                    headers={"X-Graphlode-Ingest-Token": sidecar_tok},
                ).status_code
                == 400
            )

            # 4. Streaming chunked >5 MiB request (no Content-Length) rejected with 413!
            def _chunked_oversized() -> Iterator[bytes]:
                yield b'{"tenant_id":"' + tid.encode() + b'","pad":"'
                block = b"x" * (512 * 1024)
                for _ in range(11):
                    yield block
                yield b'"}'

            assert (
                client.post(
                    "/rpc/v1/brain/ingest",
                    content=_chunked_oversized(),
                    headers={
                        "X-Graphlode-Ingest-Token": sidecar_tok,
                        "Content-Type": "application/json",
                    },
                ).status_code
                == 413
            )
            assert (
                client.post(
                    "/rpc/v1/brain/ingest",
                    content=b"{}",
                    headers={
                        "X-Graphlode-Ingest-Token": sidecar_tok,
                        "Content-Length": "-5",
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

            # 5. Valid ingest -> 200; colliding natural key on different node_id -> 409!
            r_ing = client.post(
                "/rpc/v1/brain/ingest",
                json=valid_bundle,
                headers={"X-Graphlode-Ingest-Token": sidecar_tok},
            )
            assert r_ing.status_code == 200
            assert r_ing.json()["nodes_upserted"] == 1

            conflict_bundle = {
                **valid_bundle,
                "nodes": [{**valid_bundle["nodes"][0], "node_id": "account:DIFF_PK_SAME_EXT"}],
                "evidence_docs": [],
            }
            assert (
                client.post(
                    "/rpc/v1/brain/ingest",
                    json=conflict_bundle,
                    headers={"X-Graphlode-Ingest-Token": sidecar_tok},
                ).status_code
                == 409
            )

            # 6. Unknown tenant on /verify returns 400 GL007 (fail-closed, never allowed:true!)
            r_missing_ver = client.post(
                "/rpc/v1/brain/verify",
                json={"tenant_id": "missing_tenant_999", "payload": {}},
                headers={"X-Graphlode-Internal-Token": internal_tok},
            )
            assert r_missing_ver.status_code == 400
            assert r_missing_ver.json()["detail"]["code"] == "GL007"

            # Valid /verify -> 200; invalid payload / NaN / non-object / bad length -> 400
            r_ok_ver = client.post(
                "/rpc/v1/brain/verify",
                json={"tenant_id": tid, "payload": {"total_amount": 100}},
                headers={"X-Graphlode-Internal-Token": internal_tok},
            )
            assert r_ok_ver.status_code == 200
            assert r_ok_ver.json()["allowed"] is True
            assert (
                client.post(
                    "/rpc/v1/brain/verify",
                    json={"tenant_id": "BAD TENANT!", "payload": {}},
                    headers={"X-Graphlode-Internal-Token": internal_tok},
                ).status_code
                == 400
            )
            assert (
                client.post(
                    "/rpc/v1/brain/verify",
                    content=b'{"tenant_id": "' + tid.encode() + b'", "payload": {"x": NaN}}',
                    headers={
                        "X-Graphlode-Internal-Token": internal_tok,
                        "Content-Type": "application/json",
                    },
                ).status_code
                == 400
            )
            assert (
                client.post(
                    "/rpc/v1/brain/verify",
                    content=b"[1, 2, 3]",
                    headers={
                        "X-Graphlode-Internal-Token": internal_tok,
                        "Content-Type": "application/json",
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
                        "Content-Length": "not_an_int",
                    },
                ).status_code
                == 400
            )
            assert (
                client.post(
                    "/rpc/v1/brain/ingest",
                    json={"tenant_id": "BAD TENANT!", "source_system": "sidecar_crm"},
                    headers={"X-Graphlode-Ingest-Token": sidecar_tok},
                ).status_code
                == 400
            )

            # Valid /access_check -> 200 (blocks internal doc); unknown/bad req -> 400
            r_acc_ok = client.post(
                "/rpc/v1/brain/access_check",
                json={
                    "tenant_id": tid,
                    "requester_role": "EXTERNAL_CUSTOMER",
                    "requester_contact": "CONT-1",
                    "target_kind": "EVIDENCE_DOC",
                    "target_id": "ev:doc:1",
                },
                headers={"X-Graphlode-Internal-Token": internal_tok},
            )
            assert r_acc_ok.status_code == 200
            assert r_acc_ok.json()["allowed"] is False
            assert (
                client.post(
                    "/rpc/v1/brain/access_check",
                    json={
                        "tenant_id": "missing_tenant_999",
                        "requester_role": "EXTERNAL_CUSTOMER",
                        "target_kind": "EVIDENCE_DOC",
                        "target_id": "ev:doc:1",
                    },
                    headers={"X-Graphlode-Internal-Token": internal_tok},
                ).status_code
                == 400
            )
            assert (
                client.post(
                    "/rpc/v1/brain/access_check",
                    json={"tenant_id": tid, "requester_role": "   ", "target_id": "ev:doc:1"},
                    headers={"X-Graphlode-Internal-Token": internal_tok},
                ).status_code
                == 400
            )

            # 7. Default requester_role on /retrieve is EXTERNAL_CUSTOMER (fail-closed -> 0 hits!)
            r_ret_default = client.post(
                "/rpc/v1/brain/retrieve",
                json={"tenant_id": tid, "query": "refund"},
                headers={"X-Graphlode-Internal-Token": internal_tok},
            )
            assert r_ret_default.status_code == 200
            assert r_ret_default.json()["hits"] == []
            assert (
                client.post(
                    "/rpc/v1/brain/retrieve",
                    json={"tenant_id": tid, "query": "   "},
                    headers={"X-Graphlode-Internal-Token": internal_tok},
                ).status_code
                == 400
            )
            assert (
                client.post(
                    "/rpc/v1/brain/retrieve",
                    content=b"not-json",
                    headers={"X-Graphlode-Internal-Token": internal_tok},
                ).status_code
                == 400
            )

            r_ret_int = client.post(
                "/rpc/v1/brain/retrieve",
                json={"tenant_id": tid, "query": "refund", "requester_role": "INTERNAL_STAFF"},
                headers={"X-Graphlode-Internal-Token": internal_tok},
            )
            assert r_ret_int.status_code == 200
            assert "&lt;img src=x&gt;" in r_ret_int.json()["hits"][0]["title"]

        # 8. In private-vlan without GRAPHLODE_INGEST_SIDECAR_TOKEN, /ingest fails closed (401)!
        app_no_sidecar = create_sandbox_app(
            app_dsn=db_endpoints.app_dsn,
            runtime_dir=tmp_path / "rt2",
            internal_rpc_token=internal_tok,
            ingest_sidecar_token="",
        )
        with TestClient(app_no_sidecar) as client2:
            assert (
                client2.post(
                    "/rpc/v1/brain/ingest",
                    json={"tenant_id": tid, "source_system": "sidecar_crm"},
                    headers={"X-Graphlode-Internal-Token": internal_tok},
                ).status_code
                == 401
            )

        # 9. In archive-pov profile, fallback internal token works for offline archive ingestion
        monkeypatch.setenv("GRAPHLODE_NETWORK_PROFILE", "archive-pov")
        app_archive = create_sandbox_app(
            app_dsn=db_endpoints.app_dsn,
            runtime_dir=tmp_path / "rt3",
            internal_rpc_token=internal_tok,
            ingest_sidecar_token="",
        )
        with TestClient(app_archive) as client3:
            assert (
                client3.post(
                    "/rpc/v1/brain/ingest",
                    json={"tenant_id": tid, "source_system": "archive_zip"},
                    headers={"X-Graphlode-Internal-Token": "wrong_token"},
                ).status_code
                == 401
            )
            # archive-pov requires scrub_attestation by default -> 400 without, 200 with!
            assert (
                client3.post(
                    "/rpc/v1/brain/ingest",
                    json={"tenant_id": tid, "source_system": "archive_zip"},
                    headers={"X-Graphlode-Internal-Token": internal_tok},
                ).status_code
                == 400
            )
            assert (
                client3.post(
                    "/rpc/v1/brain/ingest",
                    json={
                        "tenant_id": tid,
                        "source_system": "archive_zip",
                        "scrub_attestation": valid_bundle["scrub_attestation"],
                    },
                    headers={"X-Graphlode-Internal-Token": internal_tok},
                ).status_code
                == 200
            )
        monkeypatch.delenv("GRAPHLODE_NETWORK_PROFILE", raising=False)

        # 10. Explicit allow_unauthenticated_uds_dev permits local unauthenticated smoke tests
        app_dev = create_sandbox_app(
            app_dsn=db_endpoints.app_dsn,
            runtime_dir=tmp_path / "rt4",
            internal_rpc_token="",
            ingest_sidecar_token="",
            allow_unauthenticated_uds_dev=True,
        )
        with TestClient(app_dev) as client4:
            assert (
                client4.post(
                    "/rpc/v1/brain/ingest",
                    json={"tenant_id": tid, "source_system": "dev_local"},
                ).status_code
                == 200
            )
    finally:
        with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            conn.commit()
