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
            graphlode-db:latest rm -rf /w/sock_src /w/sock_dst /w/skills_blank >/dev/null 2>&1 || true
        rm -rf "${ROUNDTRIP_WORK_DIR}" >/dev/null 2>&1 || true
    fi
}

run_python_verify() {
    local work_dir_mount="$1"
    shift
    if "${PYTHON_BIN}" -c "import psycopg, graphlode" >/dev/null 2>&1; then
        "${PYTHON_BIN}" - "$@"
    else
        docker run --rm -i --network none \
            --user "$(id -u):$(id -g)" \
            -e HOME=/tmp \
            -v "${work_dir_mount}:${work_dir_mount}" \
            -v "${ROOT_DIR}/sql/migrations:/app/sql/migrations:ro" \
            -v "${ROOT_DIR}/graphlode:/app/graphlode:ro" \
            --entrypoint python \
            graphlode-app:latest - "$@"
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

    echo "[2/5] Applying all migrations and seeding relational, outbox_queue, rule_revision, vector, and AGE state..."
    run_python_verify "${work_dir}" "${work_dir}/sock_src" "${mig_pw}" "${ctrl_pw}" "${app_pw}" <<'PY'
import json
import sys
import time
import uuid
import psycopg
from graphlode.db.migrate import discover_migrations, run_migrations
from graphlode.sandbox.models import CandidateRuleSpec
from graphlode.sandbox.skill_store import compute_rule_revision_sha256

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

expected_count = len(discover_migrations())
assert expected_count >= 13, f"Expected >= 13 migrations, discovered={expected_count}"
applied = run_migrations(mig_dsn, app_password=app_pw, control_password=ctrl_pw)
assert len(applied) == expected_count, f"Expected {expected_count} migrations, applied={applied}"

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

        rule_obj = CandidateRuleSpec(
            rule_slug="backup_goodwill_rule",
            priority_levels=["P2"],
            target_bucket="QBR_GOODWILL_LEDGER",
            target_realization_class="QBR_GOODWILL_MEMO",
            markdown_doc=f"# Backup Rule for {tid}",
        )
        rule_sha = compute_rule_revision_sha256(rule_obj)
        rule_payload = {
            "revision_sha256": rule_sha,
            "parent_entity_uid": None,
            "rule_slug": rule_obj.rule_slug,
            "rule_spec": rule_obj.model_dump(mode="json", exclude={"markdown_doc"}),
            "markdown_doc": rule_obj.markdown_doc,
        }
        cur.execute(
            """
            INSERT INTO graphlode.domain_entities (
                tenant_id, external_system, external_entity_ref, entity_type,
                schema_version, canonical_payload, valid_window
            ) VALUES (
                %s, 'graphlode_local', %s, 'rule_revision',
                '1.0.0', %s::jsonb, '[-infinity,infinity)'::tstzrange
            ) RETURNING entity_uid;
            """,
            (tid, rule_obj.rule_slug, json.dumps(rule_payload, sort_keys=True)),
        )
        rule_uid = cur.fetchone()[0]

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

        # Seed PENDING and DISPATCHED outbox_queue rows in graphlode_ops
        cur.execute(
            """
            INSERT INTO graphlode_ops.outbox_queue (
                tenant_id, event_id, agreement_id, tx_batch_id, rule_entity_uid,
                idempotency_key, target_system, target_model, target_record_ref,
                subtype_xmlid, is_internal, recipient_partner_ids, email_to,
                note_body_md, status, external_receipt_ref, dispatched_at
            ) VALUES
                (%s, %s, %s, %s, %s, 'obx-pending-1', 'odoo_ext', 'helpdesk.ticket', 'tkt-1',
                 'mail.mt_note', true, '{}'::bigint[], NULL, 'Pending internal note',
                 'PENDING', NULL, NULL),
                (%s, %s, %s, %s, %s, 'obx-dispatched-1', 'odoo_ext', 'helpdesk.ticket', 'tkt-1',
                 'mail.mt_note', true, '{}'::bigint[], NULL, 'Dispatched internal note',
                 'DISPATCHED', 'spool://receipt-1', now());
            """,
            (
                tid, evt_id, agr_id, batch_id, rule_uid,
                tid, evt_id, agr_id, batch_id, rule_uid,
            ),
        )

        # Seed sync_cursors row in graphlode_ops
        cur.execute(
            """
            INSERT INTO graphlode_ops.sync_cursors (
                tenant_id, external_system, source_model,
                last_write_date, last_external_id, synced_count
            ) VALUES (
                %s, 'odoo_ext', 'helpdesk.ticket',
                '2026-06-15T10:20:30Z', '105', 4
            );
            """,
            (tid,),
        )

        # Seed triage_queue rows across all 3 queue_kinds in graphlode_ops
        cur.execute(
            """
            INSERT INTO graphlode_ops.triage_queue (
                tenant_id, queue_kind, status, idempotency_key,
                event_id, agreement_id, rule_slug, proposed_payload
            ) VALUES
                (%s, 'P1_P2_DEFERRED_SETTLEMENT', 'OPEN', 'p1p2:tkt-1',
                 %s, %s, NULL, '{"priority_level":"P2"}'::jsonb),
                (%s, 'EGM_CHECK_REQUIRED', 'OPEN', 'egm:tkt-1',
                 %s, %s, NULL, '{"reason":"critic_review"}'::jsonb),
                (%s, 'HARNESS2_RULE_PROPOSAL', 'OPEN', 'h2:backup_goodwill_rule:v2',
                 NULL, NULL, 'backup_goodwill_rule', '{"rule":{}}'::jsonb);
            """,
            (tid, evt_id, agr_id, tid, evt_id, agr_id, tid),
        )

        # Seed 0013 tenant_sop_predicates row (SDM_SIGNED_OFF)
        cur.execute(
            """
            INSERT INTO graphlode.tenant_sop_predicates (
                tenant_id, agreement_id, sop_rule_code, status,
                source_doc_sha256, signed_off_by, applies_to_buckets,
                condition_ast, effect, effect_params, remediation_hint
            ) VALUES (
                %s, %s, 'SOP-BAK-ROUTINE', 'SDM_SIGNED_OFF',
                repeat('a', 64), 'sdm@bak', ARRAY['VARIATION_DRAFT_OR_APPROVED']::text[],
                '{"op":"field_eq","source":"custom_fields","key":"work_scope","value":"in_scope_routine"}'::jsonb,
                'FORBID_BUCKET', '{}'::jsonb,
                'Routine scope must not bill variation.'
            );
            """,
            (tid, agr_id),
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

    run_python_verify "${work_dir}" "${work_dir}/sock_dst" "${mig_pw}" <<'PY'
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

    echo "[5/5] Verifying restored hash chains, outbox_queue RLS/GL009, 0010 GL005 rate trigger, probe ACLs, .md skill recovery, and offboarding..."
    run_python_verify "${work_dir}" "${work_dir}/sock_dst" "${app_pw}" "${ctrl_pw}" "${work_dir}/skills_blank" "${mig_pw}" <<'PY'
import json
import sys
import uuid
from pathlib import Path
import psycopg
from graphlode.db.errors import (
    ClearanceMismatchError,
    EntitlementMismatchError,
    PublicChatterLeakError,
    SopPolicyViolationError,
    TenantContextError,
    WaiverExpiredError,
    map_psycopg_error,
)
from graphlode.sandbox.skill_store import SkillProjectionStore

sock, app_pw, ctrl_pw, blank_skills_dir, mig_pw = sys.argv[1:6]
mig_dsn = f"postgresql://graphlode_migrator:{mig_pw}@/graphlode?host={sock}"
app_dsn = f"postgresql://graphlode_app:{app_pw}@/graphlode?host={sock}"
ctrl_dsn = f"postgresql://graphlode_control:{ctrl_pw}@/graphlode?host={sock}"
vec_lit = "[" + ",".join(["0.500000"] + ["0.001000"] * 1023) + "]"

with psycopg.connect(mig_dsn, autocommit=True) as mc, mc.cursor() as mcur:
    mcur.execute("SELECT count(*) FROM graphlode.schema_migrations;")
    mig_cnt = int(mcur.fetchone()[0])
    assert mig_cnt >= 13, f"Expected >= 13 restored schema_migrations rows, got {mig_cnt}"

skill_store = SkillProjectionStore(runtime_dir=Path(blank_skills_dir))

# Verify 0009 list_tenant_directory() ACLs & FORCE RLS non-bypass before tenant_id GUC is bound
with psycopg.connect(app_dsn, autocommit=False) as dir_ac, dir_ac.cursor() as dcur:
    dcur.execute(
        """
        SELECT tenant_id,
               unsigned_agreements_count,
               open_triage_count,
               pending_outbox_count,
               active_diagnostics_count
          FROM graphlode_ops.list_tenant_directory();
        """
    )
    dir_rows = dcur.fetchall()
    assert [r[0] for r in dir_rows] == ["tenant_bak_au", "tenant_bak_sa"], (
        f"Unexpected restored directory rows: {dir_rows}"
    )
    for drow in dir_rows:
        assert all(isinstance(v, int) and v >= 0 for v in drow[1:]), (
            f"Invalid directory badge counts: {drow}"
        )
    dcur.execute("SET LOCAL graphlode.directory_lookup = '1';")
    dcur.execute("SELECT count(*) FROM graphlode.tenants;")
    assert dcur.fetchone() == (0,), "graphlode_app bypassed FORCE RLS via manual directory_lookup!"
    dir_ac.rollback()

with psycopg.connect(ctrl_dsn, autocommit=False) as ctrl_dir_c, ctrl_dir_c.cursor() as cdcur:
    try:
        cdcur.execute("SELECT * FROM graphlode_ops.list_tenant_directory();")
        raise SystemExit("Expected graphlode_control EXECUTE denial on list_tenant_directory()")
    except psycopg.errors.InsufficientPrivilege:
        pass
    ctrl_dir_c.rollback()

with psycopg.connect(app_dsn, autocommit=False) as ac:
    with ac.cursor() as cur:
        for tid in ("tenant_bak_au", "tenant_bak_sa"):
            cur.execute("SELECT set_config('graphlode.tenant_id', %s, true);", (tid,))
            cur.execute("SELECT * FROM graphlode.verify_chain_integrity(%s);", (tid,))
            res = cur.fetchone()
            assert res == (True, 2, None, None, None), f"Chain integrity failed for {tid}: {res}"

            # Verify outbox_queue rows & FORCE RLS isolation
            cur.execute(
                "SELECT status FROM graphlode_ops.outbox_queue ORDER BY status ASC;"
            )
            assert cur.fetchall() == [("DISPATCHED",), ("PENDING",)]

            cur.execute("SELECT event_id, agreement_id FROM graphlode.work_events LIMIT 1;")
            ev_id, ag_id = cur.fetchone()

            # Verify GL009 trigger rejection survived pg_restore
            cur.execute("SAVEPOINT sp_gl009_bak;")
            try:
                cur.execute(
                    """
                    INSERT INTO graphlode_ops.outbox_queue (
                        tenant_id, event_id, agreement_id, idempotency_key,
                        target_system, target_model, target_record_ref,
                        subtype_xmlid, is_internal, note_body_md
                    ) VALUES (
                        %s, %s, %s, 'leak-bak',
                        'odoo_ext', 'helpdesk.ticket', 'tkt-1',
                        'mail.mt_comment', false, 'leak'
                    );
                    """,
                    (tid, ev_id, ag_id),
                )
                raise SystemExit("Expected GL009 trigger rejection on restored outbox_queue")
            except psycopg.Error as exc:
                mapped = map_psycopg_error(exc)
                assert isinstance(mapped, PublicChatterLeakError), f"Expected GL009, got {exc}"
            cur.execute("ROLLBACK TO SAVEPOINT sp_gl009_bak; RELEASE SAVEPOINT sp_gl009_bak;")

            # Verify DELETE privilege revocation on outbox_queue for graphlode_app
            cur.execute("SAVEPOINT sp_del_bak;")
            try:
                cur.execute("DELETE FROM graphlode_ops.outbox_queue;")
                raise SystemExit("Expected InsufficientPrivilege on graphlode_app DELETE")
            except psycopg.errors.InsufficientPrivilege:
                pass
            cur.execute("ROLLBACK TO SAVEPOINT sp_del_bak; RELEASE SAVEPOINT sp_del_bak;")

            # Verify 0010/0011 GL005 economic_value trigger survived pg_restore (both DEFERRED and pre-INSERT IMMEDIATE)
            cur.execute(
                "SELECT entity_uid FROM graphlode.domain_entities "
                "WHERE entity_type = 'contract_clause' AND tx_superseded_at IS NULL LIMIT 1;"
            )
            cl_uid_bak = cur.fetchone()[0]
            for imm_before in (False, True):
                fab_batch = uuid.uuid4()
                cur.execute("SAVEPOINT sp_gl005_rate_bak;")
                try:
                    if imm_before:
                        cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
                    cur.execute(
                        """
                        INSERT INTO graphlode.conservation_ledger (
                            tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                            engineer_id, bucket, realization_class, debit_hours, credit_hours,
                            economic_value, provenance_entity_uid, prev_hash, row_hash
                        ) VALUES
                            (%s, %s, 0, %s, %s, 'eng_bak_1', 'ENGINEER_CAPACITY_SOURCE', NULL,
                             0.00, 1.00, 0.00, NULL, repeat('0', 64), repeat('0', 64)),
                            (%s, %s, 0, %s, %s, 'eng_bak_1', 'VARIATION_DRAFT_OR_APPROVED', 'HARD_EXTERNAL_CASH',
                             1.00, 0.00, 999999.00, %s, repeat('0', 64), repeat('0', 64));
                        """,
                        (fab_batch, tid, ev_id, ag_id, fab_batch, tid, ev_id, ag_id, cl_uid_bak),
                    )
                    if not imm_before:
                        cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
                    raise SystemExit(
                        f"Expected GL005 rejection on fabricated economic_value (imm_before={imm_before})"
                    )
                except psycopg.Error as exc:
                    mapped_rate = map_psycopg_error(exc)
                    assert isinstance(mapped_rate, EntitlementMismatchError), f"Expected GL005, got {exc}"
                cur.execute(
                    "ROLLBACK TO SAVEPOINT sp_gl005_rate_bak; "
                    "RELEASE SAVEPOINT sp_gl005_rate_bak; "
                    "SET CONSTRAINTS ALL DEFERRED;"
                )

            # Verify probe_candidate_batches EXECUTE accepted for graphlode_app
            cur.execute("SELECT * FROM graphlode_ops.probe_candidate_batches('[]'::jsonb);")
            assert cur.fetchall() == []

            # Verify sync_cursors rows & FORCE RLS isolation survived pg_restore
            cur.execute(
                """
                SELECT source_model, last_external_id, synced_count
                  FROM graphlode_ops.sync_cursors;
                """
            )
            assert cur.fetchall() == [("helpdesk.ticket", "105", 4)]

            # Verify GL007 trigger rejection on sync_cursors survived pg_restore
            cur.execute("SAVEPOINT sp_gl007_sc_bak;")
            try:
                cur.execute(
                    """
                    INSERT INTO graphlode_ops.sync_cursors (
                        tenant_id, external_system, source_model,
                        last_write_date, last_external_id, synced_count
                    ) VALUES (
                        'tenant_wrong_ctx', 'odoo_ext', 'sale.order',
                        '2026-06-15T10:00:00Z', '1', 1
                    );
                    """
                )
                raise SystemExit("Expected GL007 trigger rejection on restored sync_cursors")
            except psycopg.Error as exc:
                mapped_sc = map_psycopg_error(exc)
                assert isinstance(mapped_sc, TenantContextError), f"Expected GL007, got {exc}"
            cur.execute("ROLLBACK TO SAVEPOINT sp_gl007_sc_bak; RELEASE SAVEPOINT sp_gl007_sc_bak;")

            # Verify DELETE privilege revocation on sync_cursors for graphlode_app
            cur.execute("SAVEPOINT sp_del_sc_bak;")
            try:
                cur.execute("DELETE FROM graphlode_ops.sync_cursors;")
                raise SystemExit("Expected InsufficientPrivilege on graphlode_app sync_cursors DELETE")
            except psycopg.errors.InsufficientPrivilege:
                pass
            cur.execute("ROLLBACK TO SAVEPOINT sp_del_sc_bak; RELEASE SAVEPOINT sp_del_sc_bak;")

            # Verify triage_queue rows & FORCE RLS isolation survived pg_restore
            cur.execute(
                """
                SELECT queue_kind, status
                  FROM graphlode_ops.triage_queue
                 ORDER BY queue_kind ASC;
                """
            )
            assert cur.fetchall() == [
                ("EGM_CHECK_REQUIRED", "OPEN"),
                ("HARNESS2_RULE_PROPOSAL", "OPEN"),
                ("P1_P2_DEFERRED_SETTLEMENT", "OPEN"),
            ]

            # Verify GL007 trigger rejection on triage_queue survived pg_restore
            cur.execute("SAVEPOINT sp_gl007_tq_bak;")
            try:
                cur.execute(
                    """
                    INSERT INTO graphlode_ops.triage_queue (
                        tenant_id, queue_kind, idempotency_key, rule_slug, proposed_payload
                    ) VALUES (
                        'tenant_wrong_ctx', 'HARNESS2_RULE_PROPOSAL', 'h2:wrong',
                        'wrong_rule', '{}'::jsonb
                    );
                    """
                )
                raise SystemExit("Expected GL007 trigger rejection on restored triage_queue")
            except psycopg.Error as exc:
                mapped_tq = map_psycopg_error(exc)
                assert isinstance(mapped_tq, TenantContextError), f"Expected GL007, got {exc}"
            cur.execute("ROLLBACK TO SAVEPOINT sp_gl007_tq_bak; RELEASE SAVEPOINT sp_gl007_tq_bak;")

            # Verify DELETE privilege revocation on triage_queue for graphlode_app
            cur.execute("SAVEPOINT sp_del_tq_bak;")
            try:
                cur.execute("DELETE FROM graphlode_ops.triage_queue;")
                raise SystemExit("Expected InsufficientPrivilege on graphlode_app triage_queue DELETE")
            except psycopg.errors.InsufficientPrivilege:
                pass
            cur.execute("ROLLBACK TO SAVEPOINT sp_del_tq_bak; RELEASE SAVEPOINT sp_del_tq_bak;")

            # Verify 0013 tenant_sop_predicates survived pg_restore with FORCE RLS, no DELETE, & live GL010
            cur.execute(
                "SELECT sop_rule_code, status FROM graphlode.tenant_sop_predicates;"
            )
            assert cur.fetchall() == [("SOP-BAK-ROUTINE", "SDM_SIGNED_OFF")]

            cur.execute("SAVEPOINT sp_del_sop_bak;")
            try:
                cur.execute("DELETE FROM graphlode.tenant_sop_predicates;")
                raise SystemExit("Expected InsufficientPrivilege on graphlode_app tenant_sop_predicates DELETE")
            except psycopg.errors.InsufficientPrivilege:
                pass
            cur.execute("ROLLBACK TO SAVEPOINT sp_del_sop_bak; RELEASE SAVEPOINT sp_del_sop_bak;")

            cur.execute("SAVEPOINT sp_gl010_bak;")
            try:
                cur.execute(
                    """
                    INSERT INTO graphlode.work_events (
                        tenant_id, agreement_id, external_system, external_source_model,
                        external_event_ref, priority_level, service_timestamp, custom_fields
                    ) VALUES (
                        %s, %s, 'odoo_ext', 'helpdesk.ticket',
                        'tkt-sop-bak', 'P3', '2026-05-11T04:00:00Z',
                        '{"work_scope":"in_scope_routine"}'::jsonb
                    ) RETURNING event_id;
                    """,
                    (tid, ag_id),
                )
                sop_ev = cur.fetchone()[0]
                sop_batch = uuid.uuid4()
                cur.execute(
                    """
                    INSERT INTO graphlode.conservation_ledger (
                        tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                        engineer_id, bucket, realization_class, debit_hours, credit_hours,
                        economic_value, provenance_entity_uid, prev_hash, row_hash
                    ) VALUES
                        (%s, %s, 0, %s, %s, 'eng_bak_1', 'ENGINEER_CAPACITY_SOURCE', NULL,
                         0.00, 1.00, 0.00, NULL, repeat('0', 64), repeat('0', 64)),
                        (%s, %s, 0, %s, %s, 'eng_bak_1', 'VARIATION_DRAFT_OR_APPROVED', 'HARD_EXTERNAL_CASH',
                         1.00, 0.00, 220.00, %s, repeat('0', 64), repeat('0', 64));
                    """,
                    (sop_batch, tid, sop_ev, ag_id, sop_batch, tid, sop_ev, ag_id, cl_uid_bak),
                )
                cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
                raise SystemExit("Expected GL010 rejection on restored tenant_sop_predicates")
            except psycopg.Error as exc:
                mapped_g10 = map_psycopg_error(exc)
                assert isinstance(mapped_g10, SopPolicyViolationError), f"Expected GL010, got {exc}"
            cur.execute(
                "ROLLBACK TO SAVEPOINT sp_gl010_bak; "
                "RELEASE SAVEPOINT sp_gl010_bak; "
                "SET CONSTRAINTS ALL DEFERRED;"
            )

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

    # Verify blank-volume .graphlode/skills/ .md recovery directly from restored domain_entities
    recovered = skill_store.reconcile_tenant_skills(ac, "tenant_bak_au")
    assert len(recovered) == 1 and recovered[0].exists()
    proj = skill_store.read_projected_skill("tenant_bak_au", "backup_goodwill_rule")
    assert proj is not None and "Backup Rule for tenant_bak_au" in proj.markdown_doc

    with ac.cursor() as cur:
        # Provision 3rd tenant post-restore with an outbox_queue row, then deprovision cleanly!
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
            """
            INSERT INTO graphlode.agreements (
                tenant_id, external_system, external_agreement_ref, archetype,
                valid_window, monthly_mrr, target_ehr_floor, prepaid_hours_cap,
                rate_card_matrix, ruleset_status
            ) VALUES (
                'tenant_post_restore', 'odoo_ext', 'agr-post', 'AYCE',
                '[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)'::tstzrange,
                5000.00, 150.00, 10.00, '{"STANDARD":200}'::jsonb, 'SDM_SIGNED_OFF'
            ) RETURNING agreement_id;
            """
        )
        post_agr = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO graphlode.agreements (
                tenant_id, external_system, external_agreement_ref, archetype,
                valid_window, monthly_mrr, target_ehr_floor, prepaid_hours_cap,
                rate_card_matrix, ruleset_status, supersedes_agreement_id
            ) VALUES (
                'tenant_post_restore', 'odoo_ext', 'agr-post-v2', 'AYCE',
                '[2026-07-01T00:00:00Z,2027-07-01T00:00:00Z)'::tstzrange,
                5500.00, 160.00, 10.00, '{"STANDARD":220}'::jsonb, 'SDM_SIGNED_OFF', %s
            );
            """,
            (post_agr,),
        )
        cur.execute(
            """
            INSERT INTO graphlode.work_events (
                tenant_id, agreement_id, external_system, external_source_model,
                external_event_ref, priority_level, service_timestamp
            ) VALUES (
                'tenant_post_restore', %s, 'odoo_ext', 'helpdesk.ticket',
                'tkt-post', 'P3', '2026-06-01T00:00:00Z'
            ) RETURNING event_id;
            """,
            (post_agr,),
        )
        post_ev = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO graphlode_ops.outbox_queue (
                tenant_id, event_id, agreement_id, idempotency_key,
                target_system, target_model, target_record_ref, note_body_md
            ) VALUES (
                'tenant_post_restore', %s, %s, 'obx-post-1',
                'odoo_ext', 'helpdesk.ticket', 'tkt-post', 'Internal post-restore note'
            );
            """,
            (post_ev, post_agr),
        )
        cur.execute(
            """
            INSERT INTO graphlode_ops.sync_cursors (
                tenant_id, external_system, source_model,
                last_write_date, last_external_id, synced_count
            ) VALUES (
                'tenant_post_restore', 'odoo_ext', 'helpdesk.ticket',
                '2026-06-01T00:00:00Z', '12', 1
            );
            """
        )
        cur.execute(
            """
            INSERT INTO graphlode_ops.triage_queue (
                tenant_id, queue_kind, status, idempotency_key,
                event_id, agreement_id, proposed_payload
            ) VALUES (
                'tenant_post_restore', 'EGM_CHECK_REQUIRED', 'OPEN', 'egm:post-1',
                %s, %s, '{"reason":"post_restore_check"}'::jsonb
            );
            """,
            (post_ev, post_agr),
        )
        cur.execute(
            """
            INSERT INTO graphlode.tenant_sop_predicates (
                tenant_id, agreement_id, sop_rule_code, status,
                source_doc_sha256, applies_to_buckets,
                condition_ast, effect, effect_params, remediation_hint
            ) VALUES (
                'tenant_post_restore', %s, 'SOP-POST-RESTORE', 'DRAFT',
                repeat('b', 64), ARRAY['VARIATION_DRAFT_OR_APPROVED']::text[],
                '{"op":"field_truthy","source":"custom_fields","key":"evidence_hold"}'::jsonb,
                'FORBID_BUCKET', '{}'::jsonb,
                'Evidence hold active.'
            );
            """,
            (post_agr,),
        )
        cur.execute(
            "SELECT * FROM graphlode.exec_cypher('CREATE (w:Waiver {id: 1}) RETURN w.id');"
        )
        assert cur.fetchone() is not None
    ac.commit()

# Verify 0012 COMMERCIAL_APPROVER registration, customer-partner GL004 trigger, GL003 rejection, and probe coexistence
with psycopg.connect(ctrl_dsn, autocommit=False) as cc, cc.cursor() as ccur:
    # 1. Seed a valid non-engineer COMMERCIAL_APPROVER sorting before eng_bak_1
    ccur.execute(
        """
        INSERT INTO graphlode.capacity_allocations (
            engineer_id, external_system, external_engineer_ref,
            staff_role, partner_ref, commercial_partner_ref,
            held_clearances, skill_tags, shift_minutes_free, loaded_hourly_cost
        ) VALUES (
            'aa_approver_bak', 'odoo_ext', 'approver:99',
            'COMMERCIAL_APPROVER', 'res.partner:99', 'res.partner:900',
            '{}'::text[], '{}'::text[], 0, 1.00
        );
        """
    )
    # 2. Verify customer-tenant partner is rejected with GL004
    ccur.execute("SAVEPOINT sp_0012_cust_partner;")
    try:
        ccur.execute(
            """
            INSERT INTO graphlode.capacity_allocations (
                engineer_id, external_system, external_engineer_ref,
                staff_role, partner_ref, commercial_partner_ref,
                held_clearances, skill_tags, shift_minutes_free, loaded_hourly_cost
            ) VALUES (
                'aa_bad_cust_bak', 'odoo_ext', 'approver:bad',
                'COMMERCIAL_APPROVER', 'res.partner:501', 'p:tenant_bak_au',
                '{}'::text[], '{}'::text[], 0, 1.00
            );
            """
        )
        raise SystemExit("Expected GL004 rejection for customer-tenant partner in staff roster")
    except psycopg.Error as exc:
        mapped_c = map_psycopg_error(exc)
        assert isinstance(mapped_c, WaiverExpiredError), f"Expected GL004, got {exc}"
    ccur.execute("ROLLBACK TO SAVEPOINT sp_0012_cust_partner; RELEASE SAVEPOINT sp_0012_cust_partner;")
    cc.commit()

with psycopg.connect(app_dsn, autocommit=False) as ac_0012, ac_0012.cursor() as cur_0012:
    cur_0012.execute("SELECT set_config('graphlode.tenant_id', 'tenant_post_restore', true);")
    cur_0012.execute("SELECT event_id, agreement_id FROM graphlode.work_events LIMIT 1;")
    ev_post, ag_post = cur_0012.fetchone()
    # Verify COMMERCIAL_APPROVER rejected by GL003 under both DEFERRED and pre-INSERT IMMEDIATE
    for imm_before in (False, True):
        bad_eng_batch = uuid.uuid4()
        cur_0012.execute("SAVEPOINT sp_0012_gl003;")
        try:
            if imm_before:
                cur_0012.execute("SET CONSTRAINTS ALL IMMEDIATE;")
            cur_0012.execute(
                """
                INSERT INTO graphlode.conservation_ledger (
                    tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                    engineer_id, bucket, realization_class, debit_hours, credit_hours,
                    economic_value, provenance_entity_uid, prev_hash, row_hash
                ) VALUES
                    (%s, 'tenant_post_restore', 0, %s, %s, 'aa_approver_bak', 'ENGINEER_CAPACITY_SOURCE', NULL,
                     0.00, 1.00, 0.00, NULL, repeat('0', 64), repeat('0', 64)),
                    (%s, 'tenant_post_restore', 0, %s, %s, 'aa_approver_bak', 'COVERED_AYCE_DELIVERY', NULL,
                     1.00, 0.00, 0.00, NULL, repeat('0', 64), repeat('0', 64));
                """,
                (bad_eng_batch, ev_post, ag_post, bad_eng_batch, ev_post, ag_post),
            )
            if not imm_before:
                cur_0012.execute("SET CONSTRAINTS ALL IMMEDIATE;")
            raise SystemExit(
                f"Expected GL003 rejection for COMMERCIAL_APPROVER engineer_id (imm_before={imm_before})"
            )
        except psycopg.Error as exc:
            mapped_g3 = map_psycopg_error(exc)
            assert isinstance(mapped_g3, ClearanceMismatchError), f"Expected GL003, got {exc}"
        cur_0012.execute(
            "ROLLBACK TO SAVEPOINT sp_0012_gl003; "
            "RELEASE SAVEPOINT sp_0012_gl003; "
            "SET CONSTRAINTS ALL DEFERRED;"
        )

    # Verify probe_candidate_batches succeeds on required_clearances='{}' tenant with aa_approver_bak present!
    probe_payload = json.dumps(
        [
            {
                "event_id": str(ev_post),
                "agreement_id": str(ag_post),
                "baseline_engineer_id": "eng_bak_1",
                "baseline_prepaid_net_hours": "0.00",
                "legs": [
                    {
                        "event_id": str(ev_post),
                        "agreement_id": str(ag_post),
                        "engineer_id": "eng_bak_1",
                        "bucket": "ENGINEER_CAPACITY_SOURCE",
                        "debit_hours": "0.00",
                        "credit_hours": "1.00",
                    },
                    {
                        "event_id": str(ev_post),
                        "agreement_id": str(ag_post),
                        "engineer_id": "eng_bak_1",
                        "bucket": "COVERED_AYCE_DELIVERY",
                        "debit_hours": "1.00",
                        "credit_hours": "0.00",
                    },
                ],
            }
        ]
    )
    cur_0012.execute("SELECT event_id, passed, gl_code FROM graphlode_ops.probe_candidate_batches(%s::jsonb);", (probe_payload,))
    probe_res = cur_0012.fetchall()
    assert len(probe_res) == 1 and probe_res[0][1] is True, (
        f"Expected probe_candidate_batches to ignore aa_approver_bak and pass, got {probe_res}"
    )
    ac_0012.rollback()

# Verify probe_candidate_batches EXECUTE denied to graphlode_control and deprovision works cleanly
with psycopg.connect(ctrl_dsn, autocommit=False) as cc, cc.cursor() as ccur:
    ccur.execute("SAVEPOINT sp_ctrl_probe;")
    try:
        ccur.execute("SELECT * FROM graphlode_ops.probe_candidate_batches('[]'::jsonb);")
        raise SystemExit("Expected InsufficientPrivilege on graphlode_control probe_candidate_batches")
    except psycopg.errors.InsufficientPrivilege:
        pass
    ccur.execute("ROLLBACK TO SAVEPOINT sp_ctrl_probe; RELEASE SAVEPOINT sp_ctrl_probe;")

    ccur.execute("SAVEPOINT sp_ctrl_sc_bak;")
    try:
        ccur.execute("SELECT count(*) FROM graphlode_ops.sync_cursors;")
        raise SystemExit("Expected InsufficientPrivilege on graphlode_control sync_cursors")
    except psycopg.errors.InsufficientPrivilege:
        pass
    ccur.execute("ROLLBACK TO SAVEPOINT sp_ctrl_sc_bak; RELEASE SAVEPOINT sp_ctrl_sc_bak;")

    ccur.execute("SAVEPOINT sp_ctrl_tq_bak;")
    try:
        ccur.execute("SELECT count(*) FROM graphlode_ops.triage_queue;")
        raise SystemExit("Expected InsufficientPrivilege on graphlode_control triage_queue")
    except psycopg.errors.InsufficientPrivilege:
        pass
    ccur.execute("ROLLBACK TO SAVEPOINT sp_ctrl_tq_bak; RELEASE SAVEPOINT sp_ctrl_tq_bak;")

    ccur.execute("SELECT graphlode.deprovision_tenant_graph('tenant_post_restore');")
    cc.commit()

print("  OK: Restored SHA-256 chains, outbox_queue RLS/GL009, probe ACLs, .md skill projections, AGE graphs, and offboarding verified.")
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
