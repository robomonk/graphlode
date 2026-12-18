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
  scripts/backup_restore_verify.sh --snapshot <out_dir_or_file.dump> [--container|--db-container <db_container>]
  scripts/backup_restore_verify.sh --restore <snapshot_dir> [--container|--db-container <db_container>]
  scripts/backup_restore_verify.sh --verify-roundtrip
EOF
}

resync_age_post_restore_sql() {
    cat <<'SQL'
SET statement_timeout = 0;

-- Re-apply non-superuser ag_catalog grants stripped by CREATE EXTENSION during pg_restore.
-- Preserves strict C-B01 least privilege: ONLY graphlode_owner receives full ag_catalog DDL/DML;
-- graphlode_graph_writer receives strictly USAGE, SELECT on ag_graph/ag_label, and non-DDL functions.
REVOKE ALL ON SCHEMA ag_catalog FROM PUBLIC, graphlode_control, graphlode_graph_writer;
REVOKE ALL ON SCHEMA graphlode FROM graphlode_graph_writer;
REVOKE ALL ON SCHEMA graphlode_ops FROM graphlode_graph_writer;
GRANT USAGE ON SCHEMA ag_catalog TO graphlode_owner, graphlode_graph_writer, graphlode_app;
GRANT USAGE ON SCHEMA extensions TO graphlode_graph_writer;
REVOKE ALL ON ALL TABLES IN SCHEMA ag_catalog FROM PUBLIC, graphlode_app, graphlode_control, graphlode_graph_writer;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA ag_catalog FROM PUBLIC, graphlode_app, graphlode_control, graphlode_graph_writer;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA ag_catalog TO graphlode_owner;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA ag_catalog TO graphlode_owner;
GRANT SELECT ON ag_catalog.ag_graph, ag_catalog.ag_label TO graphlode_graph_writer;

DO $$
DECLARE
    fn RECORD;
    db_name TEXT := current_database();
    v_temp_offset BIGINT := 1000000000;
BEGIN
    EXECUTE format('REVOKE CREATE ON DATABASE %I FROM PUBLIC', db_name);
    EXECUTE format('GRANT CREATE ON DATABASE %I TO graphlode_owner', db_name);
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'graphlode_brain') THEN
        EXECUTE 'REVOKE ALL ON SCHEMA graphlode_brain FROM PUBLIC, graphlode_control, graphlode_graph_writer';
    END IF;
    EXECUTE format(
        'ALTER DATABASE %I SET search_path = pg_catalog, ag_catalog, graphlode, extensions',
        db_name
    );

    FOR fn IN
        SELECT p.oid::regprocedure AS sig, p.proname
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
            'REVOKE ALL ON FUNCTION %s FROM PUBLIC, graphlode_app, graphlode_control, graphlode_graph_writer',
            fn.sig
        );
        EXECUTE format(
            'GRANT EXECUTE ON FUNCTION %s TO graphlode_owner',
            fn.sig
        );
        IF fn.proname NOT IN (
            'create_graph',
            'drop_graph',
            'alter_graph',
            'create_vlabel',
            'create_elabel',
            'drop_label',
            'alter_label',
            'load_labels_from_file',
            'load_edges_from_file'
        ) THEN
            EXECUTE format(
                'GRANT EXECUTE ON FUNCTION %s TO graphlode_graph_writer',
                fn.sig
            );
        END IF;
    END LOOP;

    -- Two-phase collision-safe multi-tenant AGE graphid <-> pg_namespace.oid remap (C-B06).
    -- Prevents PK/unique collisions when restored OIDs swap across multiple tenant graphs.
    ALTER TABLE ag_catalog.ag_label DROP CONSTRAINT IF EXISTS fk_graph_oid;

    CREATE TEMP TABLE _age_oid_remap (
        old_gid  OID NOT NULL,
        tmp_gid  OID NOT NULL,
        new_gid  OID NOT NULL
    ) ON COMMIT DROP;

    INSERT INTO _age_oid_remap (old_gid, tmp_gid, new_gid)
    SELECT g.graphid,
           (v_temp_offset + row_number() OVER (ORDER BY g.graphid))::oid,
           g.namespace::oid
      FROM ag_catalog.ag_graph g
     WHERE g.graphid <> g.namespace::oid;

    IF EXISTS (SELECT 1 FROM _age_oid_remap) THEN
        -- Phase 1: shift colliding rows to disjoint temporary OIDs
        UPDATE ag_catalog.ag_label l
           SET graph = m.tmp_gid
          FROM _age_oid_remap m
         WHERE l.graph = m.old_gid;

        UPDATE ag_catalog.ag_graph g
           SET graphid = m.tmp_gid
          FROM _age_oid_remap m
         WHERE g.graphid = m.old_gid;

        -- Phase 2: move temporary OIDs to authoritative restored namespace OIDs
        UPDATE ag_catalog.ag_label l
           SET graph = m.new_gid
          FROM _age_oid_remap m
         WHERE l.graph = m.tmp_gid;

        UPDATE ag_catalog.ag_graph g
           SET graphid = m.new_gid
          FROM _age_oid_remap m
         WHERE g.graphid = m.tmp_gid;
    END IF;

    ALTER TABLE ag_catalog.ag_label
        ADD CONSTRAINT fk_graph_oid FOREIGN KEY (graph) REFERENCES ag_catalog.ag_graph(graphid);
END $$;
SQL
}

take_snapshot() {
    local target="$1"
    local container="${2:-}"
    local pg_user="${POSTGRES_USER:-graphlode_migrator}"
    local pg_db="${POSTGRES_DB:-graphlode}"

    if [[ "${target}" == *.dump ]]; then
        mkdir -p "$(dirname "${target}")"
        local tmp_dump="${target}.tmp.$$"
        if [[ -n "${container}" ]]; then
            docker exec -e PGPASSWORD="${POSTGRES_PASSWORD:-}" "${container}" \
                pg_dump -h /var/run/postgresql -U "${pg_user}" -d "${pg_db}" --format=custom \
                >"${tmp_dump}"
        elif command -v pg_dump >/dev/null 2>&1 && [[ -n "${GRAPHLODE_MIGRATOR_DSN:-}" ]]; then
            pg_dump "${GRAPHLODE_MIGRATOR_DSN}" --format=custom -f "${tmp_dump}"
        else
            echo "ERROR: specify --container <db_container> or set GRAPHLODE_MIGRATOR_DSN with pg_dump." >&2
            exit 1
        fi
        mv -f "${tmp_dump}" "${target}"
        echo "Snapshot written to ${target} ($(wc -c <"${target}") bytes)."
        return 0
    fi

    # Atomic verified snapshot directory (roles.sql + graphlode.dump + SHA256SUMS)
    local tmp_dir="${target}.tmp.$$"
    rm -rf "${tmp_dir}"
    mkdir -p "${tmp_dir}"
    if [[ -n "${container}" ]]; then
        docker exec -e PGPASSWORD="${POSTGRES_PASSWORD:-}" "${container}" \
            pg_dumpall -h /var/run/postgresql -U "${pg_user}" --roles-only \
            | grep -v "ROLE ${pg_user}" >"${tmp_dir}/roles.sql"
        docker exec -e PGPASSWORD="${POSTGRES_PASSWORD:-}" "${container}" \
            pg_dump -h /var/run/postgresql -U "${pg_user}" -d "${pg_db}" --format=custom \
            >"${tmp_dir}/graphlode.dump"
    elif command -v pg_dump >/dev/null 2>&1 && [[ -n "${GRAPHLODE_MIGRATOR_DSN:-}" ]]; then
        pg_dumpall --dbname="${GRAPHLODE_MIGRATOR_DSN}" --roles-only \
            | grep -v "ROLE ${pg_user}" >"${tmp_dir}/roles.sql"
        pg_dump "${GRAPHLODE_MIGRATOR_DSN}" --format=custom -f "${tmp_dir}/graphlode.dump"
    else
        rm -rf "${tmp_dir}"
        echo "ERROR: specify --container <db_container> or set GRAPHLODE_MIGRATOR_DSN with pg_dump." >&2
        exit 1
    fi
    (cd "${tmp_dir}" && sha256sum roles.sql graphlode.dump >SHA256SUMS)
    rm -rf "${target}"
    mv "${tmp_dir}" "${target}"
    echo "Atomic verified snapshot written to ${target}/ (roles.sql, graphlode.dump, SHA256SUMS)."
}

restore_snapshot() {
    local snap_dir="$1"
    local container="${2:-}"
    local pg_user="${POSTGRES_USER:-graphlode_migrator}"
    local pg_db="${POSTGRES_DB:-graphlode}"

    if [[ ! -f "${snap_dir}/SHA256SUMS" || ! -f "${snap_dir}/roles.sql" || ! -f "${snap_dir}/graphlode.dump" ]]; then
        echo "ERROR: snapshot directory ${snap_dir} must contain roles.sql, graphlode.dump, and SHA256SUMS." >&2
        exit 1
    fi
    (cd "${snap_dir}" && sha256sum -c SHA256SUMS >/dev/null)

    if [[ -n "${container}" ]]; then
        docker exec -i -e PGPASSWORD="${POSTGRES_PASSWORD:-}" -e PGOPTIONS="-c statement_timeout=0" "${container}" \
            psql -v ON_ERROR_STOP=1 -h /var/run/postgresql -U "${pg_user}" -d "${pg_db}" \
            <"${snap_dir}/roles.sql" >/dev/null
        docker exec -i -e PGPASSWORD="${POSTGRES_PASSWORD:-}" -e PGOPTIONS="-c statement_timeout=0" "${container}" \
            pg_restore -h /var/run/postgresql -U "${pg_user}" -d "${pg_db}" \
            --exit-on-error --single-transaction <"${snap_dir}/graphlode.dump"
        resync_age_post_restore_sql | docker exec -i -e PGPASSWORD="${POSTGRES_PASSWORD:-}" "${container}" \
            psql -v ON_ERROR_STOP=1 -h /var/run/postgresql -U "${pg_user}" -d "${pg_db}" >/dev/null
    elif command -v pg_restore >/dev/null 2>&1 && [[ -n "${GRAPHLODE_MIGRATOR_DSN:-}" ]]; then
        PGOPTIONS="-c statement_timeout=0" psql -v ON_ERROR_STOP=1 "${GRAPHLODE_MIGRATOR_DSN}" <"${snap_dir}/roles.sql" >/dev/null
        PGOPTIONS="-c statement_timeout=0" pg_restore --dbname="${GRAPHLODE_MIGRATOR_DSN}" \
            --exit-on-error --single-transaction "${snap_dir}/graphlode.dump"
        resync_age_post_restore_sql | psql -v ON_ERROR_STOP=1 "${GRAPHLODE_MIGRATOR_DSN}" >/dev/null
    else
        echo "ERROR: specify --container <db_container> or set GRAPHLODE_MIGRATOR_DSN with pg_restore." >&2
        exit 1
    fi
    echo "Restore from ${snap_dir} completed and Apache AGE OIDs/grants resynchronized."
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
            graphlode-db:latest rm -rf /w/sock_src /w/sock_dst /w/skills_blank >/dev/null 2>&1 || true
        rm -rf "${ROUNDTRIP_WORK_DIR}" >/dev/null 2>&1 || true
    fi
}

run_python_verify() {
    local work_dir_mount="$1"
    shift
    if "${PYTHON_BIN}" -c "import psycopg, graphlode" >/dev/null 2>&1; then
        "${PYTHON_BIN}" "${ROOT_DIR}/scripts/_backup_verify_runtime.py" "$@"
    else
        docker run --rm --network none \
            --user "$(id -u):$(id -g)" \
            -e HOME=/tmp \
            -v "${work_dir_mount}:${work_dir_mount}" \
            -v "${ROOT_DIR}/scripts/_backup_verify_runtime.py:/tmp/_backup_verify_runtime.py:ro" \
            --entrypoint python \
            graphlode-app:latest /tmp/_backup_verify_runtime.py "$@"
    fi
}

verify_roundtrip() {
    mkdir -p "${ROOT_DIR}/artifacts"
    ROUNDTRIP_WORK_DIR="$(mktemp -d "${ROOT_DIR}/artifacts/backup-roundtrip-XXXXXX")"
    local work_dir="${ROUNDTRIP_WORK_DIR}"
    chmod 0777 "${work_dir}"
    mkdir -p "${work_dir}/sock_src" "${work_dir}/sock_dst" "${work_dir}/skills_blank"
    chmod 0777 "${work_dir}/sock_src" "${work_dir}/sock_dst" "${work_dir}/skills_blank"

    ROUNDTRIP_SRC_CID="graphlode-bak-src-$$"
    ROUNDTRIP_DST_CID="graphlode-bak-dst-$$"
    local src_cid="${ROUNDTRIP_SRC_CID}"
    local dst_cid="${ROUNDTRIP_DST_CID}"
    local mig_pw
    local ctrl_pw
    local app_pw
    mig_pw="$(openssl rand -hex 16)"
    ctrl_pw="$(openssl rand -hex 16)"
    app_pw="$(openssl rand -hex 16)"

    trap cleanup_roundtrip EXIT

    echo "[1/5] Starting source graphlode-db container (network_mode=='none')..."
    docker run -d --rm --name "${src_cid}" --network none \
        -e POSTGRES_USER=graphlode_migrator \
        -e POSTGRES_PASSWORD="${mig_pw}" \
        -e POSTGRES_DB=graphlode \
        -e GRAPHLODE_HOST_DEV_SOCKET=1 \
        -v "${work_dir}/sock_src:/var/run/postgresql" \
        graphlode-db:latest >/dev/null

    echo "[2/5] Applying all migrations + repeatable functions and seeding multi-tenant state..."
    run_python_verify "${work_dir}" seed "${work_dir}/sock_src" "${mig_pw}" "${ctrl_pw}" "${app_pw}"

    echo "[3/5] Taking atomic verified snapshot (roles.sql + graphlode.dump + SHA256SUMS)..."
    POSTGRES_PASSWORD="${mig_pw}" take_snapshot "${work_dir}/snapshot" "${src_cid}"

    echo "[4/5] Starting clean target graphlode-db container and executing verified --restore..."
    docker run -d --rm --name "${dst_cid}" --network none \
        -e POSTGRES_USER=graphlode_migrator \
        -e POSTGRES_PASSWORD="${mig_pw}" \
        -e POSTGRES_DB=graphlode \
        -e GRAPHLODE_HOST_DEV_SOCKET=1 \
        -v "${work_dir}/sock_dst:/var/run/postgresql" \
        graphlode-db:latest >/dev/null

    run_python_verify "${work_dir}" wait "${work_dir}/sock_dst" "${mig_pw}"
    POSTGRES_PASSWORD="${mig_pw}" restore_snapshot "${work_dir}/snapshot" "${dst_cid}"

    echo "[5/5] Verifying restored hash chains, tail checkpoints, outbox/GL009, GL005, GL010, AGE writer, .md recovery & offboarding..."
    run_python_verify "${work_dir}" verify \
        "${work_dir}/sock_dst" "${app_pw}" "${ctrl_pw}" "${work_dir}/skills_blank" "${mig_pw}"

    echo "BACKUP & APACHE AGE RESTORE ROUND-TRIP VERIFICATION PASSED."
}

if [[ $# -lt 1 ]]; then
    usage
    exit 1
fi

case "$1" in
    --snapshot)
        if [[ $# -ne 2 && $# -ne 4 ]]; then
            usage
            exit 1
        fi
        OUT_TARGET="$2"
        CONTAINER_ARG=""
        if [[ $# -eq 4 ]]; then
            if [[ ("${3:-}" == "--container" || "${3:-}" == "--db-container") && -n "${4:-}" ]]; then
                CONTAINER_ARG="$4"
            else
                echo "ERROR: unknown option ${3}" >&2
                usage
                exit 1
            fi
        fi
        take_snapshot "${OUT_TARGET}" "${CONTAINER_ARG}"
        ;;
    --restore)
        if [[ $# -ne 2 && $# -ne 4 ]]; then
            usage
            exit 1
        fi
        SNAP_DIR="$2"
        CONTAINER_ARG=""
        if [[ $# -eq 4 ]]; then
            if [[ ("${3:-}" == "--container" || "${3:-}" == "--db-container") && -n "${4:-}" ]]; then
                CONTAINER_ARG="$4"
            else
                echo "ERROR: unknown option ${3}" >&2
                usage
                exit 1
            fi
        fi
        restore_snapshot "${SNAP_DIR}" "${CONTAINER_ARG}"
        ;;
    --verify-roundtrip)
        if [[ $# -ne 1 ]]; then
            usage
            exit 1
        fi
        verify_roundtrip
        ;;
    *)
        usage
        exit 1
        ;;
esac
