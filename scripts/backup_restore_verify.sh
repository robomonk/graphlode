#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT_DIR}"

PYTHON_BIN="${PYTHON_BIN:-${ROOT_DIR}/.venv/bin/python3}"
if [[ ! -x "${PYTHON_BIN}" ]]; then
    PYTHON_BIN="python3"
fi

usage() {
    cat <<'EOF'
Usage:
  scripts/backup_restore_verify.sh --snapshot <outfile.dump> [--container <db_container>]
  scripts/backup_restore_verify.sh --verify-roundtrip
EOF
}

resync_age_post_restore_sql() {
    cat <<'SQL'
-- Re-apply non-superuser ag_catalog grants stripped by CREATE EXTENSION during pg_restore
REVOKE ALL ON SCHEMA ag_catalog FROM PUBLIC, graphlode_control;
GRANT USAGE ON SCHEMA ag_catalog TO graphlode_owner, graphlode_app;
REVOKE ALL ON ALL TABLES IN SCHEMA ag_catalog FROM PUBLIC, graphlode_app, graphlode_control;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA ag_catalog FROM PUBLIC, graphlode_app, graphlode_control;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA ag_catalog TO graphlode_owner;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA ag_catalog TO graphlode_owner;

DO $$
DECLARE
    fn RECORD;
    db_name TEXT := current_database();
BEGIN
    EXECUTE format('REVOKE CREATE ON DATABASE %I FROM PUBLIC', db_name);
    EXECUTE format('GRANT CREATE ON DATABASE %I TO graphlode_owner', db_name);
    EXECUTE format(
        'ALTER DATABASE %I SET search_path = pg_catalog, ag_catalog, graphlode, extensions',
        db_name
    );

    FOR fn IN
        SELECT p.oid::regprocedure AS sig
        FROM pg_catalog.pg_proc p
        JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'ag_catalog'
          AND p.oid NOT IN (
              SELECT typinput FROM pg_catalog.pg_type WHERE typnamespace = n.oid
              UNION SELECT typoutput FROM pg_catalog.pg_type WHERE typnamespace = n.oid
              UNION SELECT typreceive FROM pg_catalog.pg_type WHERE typnamespace = n.oid
              UNION SELECT typsend FROM pg_catalog.pg_type WHERE typnamespace = n.oid
              UNION SELECT castfunc FROM pg_catalog.pg_cast WHERE castfunc <> 0
          )
    LOOP
        EXECUTE format(
            'REVOKE ALL ON FUNCTION %s FROM PUBLIC, graphlode_app, graphlode_control',
            fn.sig
        );
        EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO graphlode_owner', fn.sig);
    END LOOP;
END $$;

-- Synchronize ag_graph.graphid / ag_label.graph with restored pg_namespace OIDs if drifted
ALTER TABLE ag_catalog.ag_label DROP CONSTRAINT IF EXISTS fk_graph_oid;
UPDATE ag_catalog.ag_label l
   SET graph = g.namespace::oid
  FROM ag_catalog.ag_graph g
 WHERE l.graph = g.graphid
   AND g.graphid <> g.namespace::oid;
UPDATE ag_catalog.ag_graph
   SET graphid = namespace::oid
 WHERE graphid <> namespace::oid;
ALTER TABLE ag_catalog.ag_label
   ADD CONSTRAINT fk_graph_oid FOREIGN KEY (graph) REFERENCES ag_catalog.ag_graph(graphid);
SQL
}

take_snapshot() {
    local out_file="$1"
    local container="${2:-}"
    mkdir -p "$(dirname "${out_file}")"

    if [[ -n "${container}" ]]; then
        local pg_user="${POSTGRES_USER:-graphlode_migrator}"
        local pg_db="${POSTGRES_DB:-graphlode}"
        docker exec -e PGPASSWORD="${POSTGRES_PASSWORD:-}" "${container}" \
            pg_dump -h /var/run/postgresql -U "${pg_user}" -d "${pg_db}" --format=custom \
            >"${out_file}"
    elif command -v pg_dump >/dev/null 2>&1 && [[ -n "${GRAPHLODE_MIGRATOR_DSN:-}" ]]; then
        pg_dump "${GRAPHLODE_MIGRATOR_DSN}" --format=custom -f "${out_file}"
    else
        echo "ERROR: specify --container <db_container> or set GRAPHLODE_MIGRATOR_DSN with pg_dump installed." >&2
        exit 1
    fi
    echo "Snapshot written to ${out_file} ($(wc -c <"${out_file}") bytes)."
}

ROUNDTRIP_WORK_DIR=""
ROUNDTRIP_SRC_CID=""
ROUNDTRIP_DST_CID=""

cleanup_roundtrip() {
    if [[ -n "${ROUNDTRIP_SRC_CID:-}" ]]; then
        docker rm -f "${ROUNDTRIP_SRC_CID}" >/dev/null 2>&1 || true
    fi
    if [[ -n "${ROUNDTRIP_DST_CID:-}" ]]; then
        docker rm -f "${ROUNDTRIP_DST_CID}" >/dev/null 2>&1 || true
    fi
    if [[ -n "${ROUNDTRIP_WORK_DIR:-}" && -d "${ROUNDTRIP_WORK_DIR}" ]]; then
        docker run --rm --network none -v "${ROUNDTRIP_WORK_DIR}:/w" \
            graphlode-db:latest rm -rf /w/sock_src /w/sock_dst >/dev/null 2>&1 || true
        rm -rf "${ROUNDTRIP_WORK_DIR}" >/dev/null 2>&1 || true
    fi
}

verify_roundtrip() {
    mkdir -p "${ROOT_DIR}/artifacts"
    ROUNDTRIP_WORK_DIR="$(mktemp -d "${ROOT_DIR}/artifacts/backup-roundtrip-XXXXXX")"
    local work_dir="${ROUNDTRIP_WORK_DIR}"
    chmod 0777 "${work_dir}"
    mkdir -p "${work_dir}/sock_src" "${work_dir}/sock_dst"
    chmod 0777 "${work_dir}/sock_src" "${work_dir}/sock_dst"

    ROUNDTRIP_SRC_CID="graphlode-bak-src-$$"
    ROUNDTRIP_DST_CID="graphlode-bak-dst-$$"
    local src_cid="${ROUNDTRIP_SRC_CID}"
    local dst_cid="${ROUNDTRIP_DST_CID}"
    local mig_pw="roundtrip_migrator_pw"
    local ctrl_pw="roundtrip_control_pw"
    local app_pw="roundtrip_app_pw"

    trap cleanup_roundtrip EXIT

    echo "[1/5] Starting source graphlode-db container (network_mode=='none')..."
    docker run -d --rm --name "${src_cid}" --network none \
        -e POSTGRES_USER=graphlode_migrator \
        -e POSTGRES_PASSWORD="${mig_pw}" \
        -e POSTGRES_DB=graphlode \
        -v "${work_dir}/sock_src:/var/run/postgresql" \
        graphlode-db:latest >/dev/null

    echo "[2/5] Applying migrations 0001-0005 and seeding relational, vector, and AGE graph state..."
    "${PYTHON_BIN}" - "${work_dir}/sock_src" "${mig_pw}" "${ctrl_pw}" "${app_pw}" <<'PY'
import json
import sys
import time
import uuid
import psycopg
from graphlode.db.migrate import run_migrations

sock, mig_pw, ctrl_pw, app_pw = sys.argv[1:5]
mig_dsn = f"postgresql://graphlode_migrator:{mig_pw}@/graphlode?host={sock}"
ctrl_dsn = f"postgresql://graphlode_control:{ctrl_pw}@/graphlode?host={sock}"
app_dsn = f"postgresql://graphlode_app:{app_pw}@/graphlode?host={sock}"

ok = 0
for _ in range(80):
    try:
        with psycopg.connect(mig_dsn, connect_timeout=2) as c, c.cursor() as cur:
            cur.execute("SELECT 1;")
            ok += 1
            if ok >= 3:
                break
    except Exception:
        ok = 0
    time.sleep(0.25)
else:
    raise SystemExit("Source PostgreSQL failed to start")

applied = run_migrations(mig_dsn, app_password=app_pw, control_password=ctrl_pw)
assert len(applied) == 5, f"Expected 5 migrations, applied={applied}"

with psycopg.connect(ctrl_dsn, autocommit=True) as cc, cc.cursor() as ccur:
    ccur.execute(
        """
        INSERT INTO graphlode.capacity_allocations (
            engineer_id, external_system, external_engineer_ref,
            held_clearances, skill_tags, shift_minutes_free, loaded_hourly_cost
        ) VALUES ('eng_bak_1', 'odoo_ext', 'emp:1', ARRAY['DISP','NCA_CLEARED'], ARRAY['iam'], 480, 110.00);
        """
    )

vec_lit = "[" + ",".join(["0.500000"] + ["0.001000"] * 1023) + "]"

with psycopg.connect(app_dsn, autocommit=False) as ac, ac.cursor() as cur:
    for tid, curr, cal, tz in [
        ("tenant_bak_au", "AUD", "ANZ_MON_FRI", "Australia/Sydney"),
        ("tenant_bak_sa", "SAR", "KSA_SUN_THU", "Asia/Riyadh"),
    ]:
        cur.execute("SELECT set_config('graphlode.tenant_id', %s, true);", (tid,))
        cur.execute(
            """
            INSERT INTO graphlode.tenants (
                tenant_id, external_system, external_tenant_ref,
                currency_code, work_calendar_code, timezone_iana, required_clearances
            ) VALUES (%s, 'odoo_ext', %s, %s, %s, %s, ARRAY['DISP']);
            """,
            (tid, f"p:{tid}", curr, cal, tz),
        )
        cur.execute(
            """
            INSERT INTO graphlode.agreements (
                tenant_id, external_system, external_agreement_ref, archetype,
                valid_window, monthly_mrr, target_ehr_floor, prepaid_hours_cap,
                rate_card_matrix, ruleset_status
            ) VALUES (
                %s, 'odoo_ext', 'agr-1', 'AYCE',
                '[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)'::tstzrange,
                9000.00, 175.00, 20.00, '{"STANDARD":220}'::jsonb, 'SDM_SIGNED_OFF'
            ) RETURNING agreement_id;
            """,
            (tid,),
        )
        agr_id = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO graphlode.work_events (
                tenant_id, agreement_id, external_system, external_source_model,
                external_event_ref, priority_level, service_timestamp
            ) VALUES (%s, %s, 'odoo_ext', 'helpdesk.ticket', 'tkt-1', 'P2', '2026-05-10T04:00:00Z')
            RETURNING event_id;
            """,
            (tid, agr_id),
        )
        evt_id = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO graphlode.domain_entities (
                tenant_id, external_system, external_entity_ref, entity_type,
                schema_version, canonical_payload, valid_window, embedding
            ) VALUES (
                %s, 'odoo_ext', 'cl-1', 'contract_clause',
                '1.0.0', '{"title":"Out of scope AD migration"}'::jsonb,
                '[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)'::tstzrange,
                %s::extensions.vector(1024)
            ) RETURNING entity_uid;
            """,
            (tid, vec_lit),
        )
        ent_id = cur.fetchone()[0]
        batch_id = uuid.uuid4()
        cur.execute(
            """
            INSERT INTO graphlode.conservation_ledger (
                tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                engineer_id, bucket, realization_class, debit_hours, credit_hours,
                economic_value, provenance_entity_uid, prev_hash, row_hash
            ) VALUES
                (%s, %s, 0, %s, %s, 'eng_bak_1', 'ENGINEER_CAPACITY_SOURCE', NULL,
                 0.00, 2.50, 0.00, NULL, repeat('0', 64), repeat('0', 64)),
                (%s, %s, 0, %s, %s, 'eng_bak_1', 'VARIATION_DRAFT_OR_APPROVED', 'HARD_EXTERNAL_CASH',
                 2.50, 0.00, 550.00, %s, repeat('0', 64), repeat('0', 64));
            """,
            (batch_id, tid, evt_id, agr_id, batch_id, tid, evt_id, agr_id, ent_id),
        )
        cur.execute(
            """
            SELECT * FROM graphlode.exec_cypher(
                'CREATE (e:WorkEvent {ref: $ref})-[:CITES_PROVENANCE]->(c:ContractClause {code: $code}) RETURN e.ref',
                %s::ag_catalog.agtype
            );
            """,
            (json.dumps({"ref": f"evt-{tid}", "code": f"cl-{tid}"}),),
        )
        assert cur.fetchone() is not None
    ac.commit()
PY

    echo "[3/5] Dumping roles and pg_dump --format=custom snapshot..."
    docker exec -e PGPASSWORD="${mig_pw}" "${src_cid}" \
        pg_dumpall -h /var/run/postgresql -U graphlode_migrator --roles-only \
        | grep -v "ROLE graphlode_migrator" >"${work_dir}/roles.sql"
    POSTGRES_PASSWORD="${mig_pw}" take_snapshot "${work_dir}/graphlode.dump" "${src_cid}"

    echo "[4/5] Starting clean target graphlode-db container and executing pg_restore..."
    docker run -d --rm --name "${dst_cid}" --network none \
        -e POSTGRES_USER=graphlode_migrator \
        -e POSTGRES_PASSWORD="${mig_pw}" \
        -e POSTGRES_DB=graphlode \
        -v "${work_dir}/sock_dst:/var/run/postgresql" \
        graphlode-db:latest >/dev/null

    "${PYTHON_BIN}" - "${work_dir}/sock_dst" "${mig_pw}" <<'PY'
import sys, time, psycopg
sock, mig_pw = sys.argv[1:3]
dsn = f"postgresql://graphlode_migrator:{mig_pw}@/graphlode?host={sock}"
ok = 0
for _ in range(80):
    try:
        with psycopg.connect(dsn, connect_timeout=2) as c, c.cursor() as cur:
            cur.execute("SELECT 1;")
            ok += 1
            if ok >= 3:
                break
    except Exception:
        ok = 0
    time.sleep(0.25)
else:
    raise SystemExit("Target PostgreSQL failed to start")
PY

    docker exec -i -e PGPASSWORD="${mig_pw}" "${dst_cid}" \
        psql -v ON_ERROR_STOP=1 -h /var/run/postgresql -U graphlode_migrator -d graphlode \
        <"${work_dir}/roles.sql" >/dev/null

    docker exec -i -e PGPASSWORD="${mig_pw}" "${dst_cid}" \
        pg_restore -h /var/run/postgresql -U graphlode_migrator -d graphlode \
        --exit-on-error --single-transaction <"${work_dir}/graphlode.dump"

    resync_age_post_restore_sql | docker exec -i -e PGPASSWORD="${mig_pw}" "${dst_cid}" \
        psql -v ON_ERROR_STOP=1 -h /var/run/postgresql -U graphlode_migrator -d graphlode >/dev/null

    echo "[5/5] Verifying restored hash chains, vector HNSW recall, OpenCypher paths, and post-restore writes..."
    "${PYTHON_BIN}" - "${work_dir}/sock_dst" "${app_pw}" <<'PY'
import json
import sys
import psycopg

sock, app_pw = sys.argv[1:3]
app_dsn = f"postgresql://graphlode_app:{app_pw}@/graphlode?host={sock}"
vec_lit = "[" + ",".join(["0.500000"] + ["0.001000"] * 1023) + "]"

with psycopg.connect(app_dsn, autocommit=False) as ac, ac.cursor() as cur:
    for tid in ("tenant_bak_au", "tenant_bak_sa"):
        cur.execute("SELECT set_config('graphlode.tenant_id', %s, true);", (tid,))
        cur.execute("SELECT * FROM graphlode.verify_chain_integrity(%s);", (tid,))
        res = cur.fetchone()
        assert res == (True, 2, None, None, None), f"Chain integrity failed for {tid}: {res}"

        cur.execute(
            """
            SELECT external_entity_ref
            FROM graphlode.domain_entities
            WHERE embedding IS NOT NULL AND tx_superseded_at IS NULL
            ORDER BY embedding <=> %s::extensions.vector(1024)
            LIMIT 1;
            """,
            (vec_lit,),
        )
        assert cur.fetchone() == ("cl-1",)

        cur.execute(
            """
            SELECT * FROM graphlode.exec_cypher(
                'MATCH (e:WorkEvent)-[:CITES_PROVENANCE]->(c:ContractClause) RETURN {ref: e.ref, code: c.code}'
            );
            """
        )
        cypher_rows = cur.fetchall()
        assert len(cypher_rows) == 1, f"Expected 1 restored edge for {tid}, got {cypher_rows}"
        assert f"evt-{tid}" in str(cypher_rows[0][0])

        # Verify new post-restore OpenCypher vertex/edge writes succeed on restored graph
        cur.execute(
            """
            SELECT * FROM graphlode.exec_cypher(
                'CREATE (r:Runbook {slug: $slug}) RETURN r.slug',
                %s::ag_catalog.agtype
            );
            """,
            (json.dumps({"slug": f"rb-post-{tid}"}),),
        )
        assert cur.fetchone() is not None

    # Verify provisioning a brand-new 3rd tenant post-restore succeeds cleanly
    cur.execute("SELECT set_config('graphlode.tenant_id', 'tenant_post_restore', true);")
    cur.execute(
        """
        INSERT INTO graphlode.tenants (
            tenant_id, external_system, external_tenant_ref,
            currency_code, work_calendar_code, timezone_iana
        ) VALUES ('tenant_post_restore', 'odoo_ext', 'p:post', 'NZD', 'ANZ_MON_FRI', 'Pacific/Auckland');
        """
    )
    cur.execute(
        "SELECT * FROM graphlode.exec_cypher('CREATE (w:Waiver {id: 1}) RETURN w.id');"
    )
    assert cur.fetchone() is not None
    ac.commit()
print("  OK: Restored SHA-256 chains, vector(1024) HNSW, AGE graphs, and post-restore writes verified.")
PY

    echo "BACKUP & APACHE AGE RESTORE ROUND-TRIP VERIFICATION PASSED."
}

if [[ $# -lt 1 ]]; then
    usage
    exit 1
fi

case "$1" in
    --snapshot)
        if [[ $# -lt 2 ]]; then
            usage
            exit 1
        fi
        OUT_FILE="$2"
        CONTAINER_ARG=""
        if [[ "${3:-}" == "--container" && -n "${4:-}" ]]; then
            CONTAINER_ARG="$4"
        fi
        take_snapshot "${OUT_FILE}" "${CONTAINER_ARG}"
        ;;
    --verify-roundtrip)
        verify_roundtrip
        ;;
    *)
        usage
        exit 1
        ;;
esac
