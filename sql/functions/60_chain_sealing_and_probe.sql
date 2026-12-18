-- sql/functions/60_chain_sealing_and_probe.sql
-- Repeatable module:
--   1. Deferred commit-time hash-chain sealing (`trg_10_prepare_ledger_row` lock-free BEFORE INSERT
--      + `trg_zz_seal_ledger_hash_chain` DEFERRABLE INITIALLY DEFERRED SECURITY DEFINER trigger)
--      so rolled-back speculative `dry_run(commit=False)` and 50-ticket probes take ZERO ledger lock (TRIZ-02 / C-B11)
--   2. Periodic `graphlode_ops.chain_checkpoints` + `verify_chain_integrity_tail(TEXT)` for O(delta)
--      Scorecard & health checks (C-B12)
--   3. Lock-free `probe_candidate_batches(JSONB)` using `SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE`

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, graphlode_ops, extensions;
SET LOCAL ROLE graphlode_owner;

-- 1. Append-only immutability trigger: permits strictly owner offboarding DELETE and commit-time
--    sealing UPDATE of uncommitted negative placeholder rows (`OLD.tenant_seq < 0 -> NEW.tenant_seq > 0`)
--    with zero mutation of any business field. Committed rows (`OLD.tenant_seq > 0`) remain 100% immutable.
CREATE OR REPLACE FUNCTION graphlode.trg_enforce_ledger_immutability()
RETURNS TRIGGER
LANGUAGE plpgsql
STABLE
SET search_path = pg_catalog, graphlode
AS $$
BEGIN
    IF TG_OP = 'DELETE' AND CURRENT_USER = 'graphlode_owner' THEN
        RETURN OLD;
    END IF;

    IF TG_OP = 'UPDATE'
       AND CURRENT_USER = 'graphlode_owner'
       AND OLD.tenant_seq < 0
       AND NEW.tenant_seq > 0
       AND NEW.tx_batch_id = OLD.tx_batch_id
       AND NEW.tenant_id = OLD.tenant_id
       AND NEW.event_id = OLD.event_id
       AND NEW.agreement_id = OLD.agreement_id
       AND NEW.engineer_id = OLD.engineer_id
       AND NEW.bucket = OLD.bucket
       AND NEW.realization_class IS NOT DISTINCT FROM OLD.realization_class
       AND NEW.debit_hours = OLD.debit_hours
       AND NEW.credit_hours = OLD.credit_hours
       AND NEW.economic_value = OLD.economic_value
       AND NEW.provenance_entity_uid IS NOT DISTINCT FROM OLD.provenance_entity_uid
       AND NEW.recorded_at = OLD.recorded_at
    THEN
        RETURN NEW;
    END IF;

    RAISE EXCEPTION USING
        ERRCODE = '55000',
        MESSAGE = 'conservation_ledger is strictly append-only; use offsetting double-entry reversals';
END;
$$;

-- 2. Lock-free BEFORE INSERT placeholder preparation (zero advisory lock on speculative branches!)
CREATE OR REPLACE FUNCTION graphlode.trg_prepare_ledger_row()
RETURNS TRIGGER
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode
AS $$
BEGIN
    NEW.recorded_at := COALESCE(NEW.recorded_at, now());
    NEW.tenant_seq  := -NEW.entry_id;
    NEW.prev_hash   := pg_catalog.repeat('0', 64);
    NEW.row_hash    := pg_catalog.repeat('0', 64);
    PERFORM pg_catalog.set_config('graphlode._verified_batch_key', '', true);
    RETURN NEW;
END;
$$;

-- 3. Commit-time DEFERRABLE INITIALLY DEFERRED hash-chain sealing trigger (`trg_zz_seal_ledger_hash_chain`)
CREATE OR REPLACE FUNCTION graphlode.trg_seal_ledger_hash_chain_deferred()
RETURNS TRIGGER
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, graphlode, graphlode_ops
AS $$
DECLARE
    v_prev_tid  TEXT := COALESCE(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    v_last_seq  BIGINT;
    v_last_hash CHAR(64);
    v_payload   TEXT;
    v_row_hash  CHAR(64);
    r           RECORD;
BEGIN
    PERFORM pg_catalog.set_config('graphlode.tenant_id', NEW.tenant_id, true);

    -- Fast no-op for rows 2..N of an already-sealed transaction batch
    IF NOT EXISTS (
        SELECT 1
          FROM graphlode.conservation_ledger cl0
         WHERE cl0.tenant_id = NEW.tenant_id
           AND cl0.tenant_seq < 0
    ) THEN
        PERFORM pg_catalog.set_config('graphlode.tenant_id', v_prev_tid, true);
        RETURN NULL;
    END IF;

    -- Acquire ledger-domain advisory lock strictly at commit time (domain 0)
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(NEW.tenant_id, 0));

    SELECT cl.tenant_seq, cl.row_hash
      INTO v_last_seq, v_last_hash
      FROM graphlode.conservation_ledger cl
     WHERE cl.tenant_id = NEW.tenant_id
       AND cl.tenant_seq > 0
     ORDER BY cl.tenant_seq DESC
     LIMIT 1;

    v_last_seq  := COALESCE(v_last_seq, 0);
    v_last_hash := COALESCE(v_last_hash, pg_catalog.repeat('0', 64));

    FOR r IN
        SELECT cl.entry_id, cl.tx_batch_id, cl.tenant_id, cl.event_id, cl.agreement_id,
               cl.engineer_id, cl.bucket, cl.realization_class, cl.debit_hours,
               cl.credit_hours, cl.economic_value, cl.provenance_entity_uid, cl.recorded_at
          FROM graphlode.conservation_ledger cl
         WHERE cl.tenant_id = NEW.tenant_id
           AND cl.tenant_seq < 0
         ORDER BY cl.entry_id ASC
         FOR UPDATE
    LOOP
        v_last_seq := v_last_seq + 1;
        v_payload := pg_catalog.concat_ws(
            '|',
            r.tenant_id,
            v_last_seq::TEXT,
            r.tx_batch_id::TEXT,
            r.event_id::TEXT,
            r.agreement_id::TEXT,
            r.engineer_id,
            r.bucket,
            COALESCE(r.realization_class, ''),
            r.debit_hours::NUMERIC(10,2)::TEXT,
            r.credit_hours::NUMERIC(10,2)::TEXT,
            r.economic_value::NUMERIC(14,2)::TEXT,
            COALESCE(r.provenance_entity_uid::TEXT, ''),
            (extract(epoch FROM r.recorded_at)::NUMERIC(20,6))::TEXT,
            v_last_hash
        );
        v_row_hash := pg_catalog.encode(
            pg_catalog.sha256(pg_catalog.convert_to(v_payload, 'UTF8')),
            'hex'
        );

        UPDATE graphlode.conservation_ledger
           SET tenant_seq = v_last_seq,
               prev_hash  = v_last_hash,
               row_hash   = v_row_hash
         WHERE entry_id = r.entry_id;

        IF NOT FOUND THEN
            RAISE EXCEPTION USING
                ERRCODE = '55000',
                MESSAGE = 'Failed to seal uncommitted conservation_ledger row';
        END IF;

        v_last_hash := v_row_hash;

        IF (v_last_seq % 500) = 0 THEN
            INSERT INTO graphlode_ops.chain_checkpoints (
                tenant_id, checkpoint_seq, checkpoint_hash, verified_at
            ) VALUES (
                NEW.tenant_id, v_last_seq, v_last_hash, now()
            )
            ON CONFLICT (tenant_id, checkpoint_seq) DO UPDATE
               SET checkpoint_hash = EXCLUDED.checkpoint_hash,
                   verified_at     = EXCLUDED.verified_at;
        END IF;
    END LOOP;

    PERFORM pg_catalog.set_config('graphlode.tenant_id', v_prev_tid, true);
    RETURN NULL;
EXCEPTION WHEN OTHERS THEN
    PERFORM pg_catalog.set_config('graphlode.tenant_id', v_prev_tid, true);
    RAISE;
END;
$$;

-- 2b. Commit-time DEFERRABLE INITIALLY DEFERRED advisory lock trigger (`trg_aa_lock_ledger_commit`)
--     Sorts alphabetically BEFORE `trg_verify_conservation_batch` and `trg_zz_seal_ledger_hash_chain`
--     so committing transactions serialize on domain 0 BEFORE reading conservation state (eliminating
--     READ COMMITTED write-skew on GL005/GL006/GL010), while speculative `dry_run(commit=False)` and
--     `probe_candidate_batches` (which invoke only `trg_verify_conservation_batch`) stay 100% lock-free.
CREATE OR REPLACE FUNCTION graphlode.trg_lock_ledger_commit_deferred()
RETURNS TRIGGER
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode
AS $$
BEGIN
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(NEW.tenant_id, 0));
    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS trg_10_seal_ledger_hash_chain ON graphlode.conservation_ledger;
DROP TRIGGER IF EXISTS trg_10_prepare_ledger_row ON graphlode.conservation_ledger;
CREATE TRIGGER trg_10_prepare_ledger_row
    BEFORE INSERT ON graphlode.conservation_ledger
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_prepare_ledger_row();

DROP TRIGGER IF EXISTS trg_aa_lock_ledger_commit ON graphlode.conservation_ledger;
CREATE CONSTRAINT TRIGGER trg_aa_lock_ledger_commit
    AFTER INSERT ON graphlode.conservation_ledger
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_lock_ledger_commit_deferred();

DROP TRIGGER IF EXISTS trg_zz_seal_ledger_hash_chain ON graphlode.conservation_ledger;
CREATE CONSTRAINT TRIGGER trg_zz_seal_ledger_hash_chain
    AFTER INSERT ON graphlode.conservation_ledger
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_seal_ledger_hash_chain_deferred();

-- 4. Full genesis-to-tip chain audit (updates chain_checkpoints when valid)
CREATE OR REPLACE FUNCTION graphlode.verify_chain_integrity(p_tenant_id TEXT)
RETURNS TABLE (
    valid            BOOLEAN,
    checked_rows     BIGINT,
    first_broken_seq BIGINT,
    expected_hash    CHAR(64),
    actual_hash      CHAR(64)
)
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode, graphlode_ops
AS $$
DECLARE
    v_session_tid       TEXT;
    v_total             BIGINT;
    v_idx               BIGINT := 0;
    v_running_prev_hash CHAR(64) := pg_catalog.repeat('0', 64);
    v_payload           TEXT;
    v_computed_hash     TEXT;
    v_bad_seq           BIGINT;
    v_bad_hash          CHAR(64);
    r                   RECORD;
BEGIN
    v_session_tid := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_session_tid IS NULL OR p_tenant_id IS DISTINCT FROM v_session_tid THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_session_tid, NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_session_tid,
                'target_tenant_id', p_tenant_id,
                'reason', 'chain_audit_tenant_context_mismatch'
            )
        );
    END IF;

    IF NOT EXISTS (SELECT 1 FROM graphlode.tenants t WHERE t.tenant_id = p_tenant_id) THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_session_tid, NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_session_tid,
                'target_tenant_id', p_tenant_id,
                'reason', 'tenant_not_found'
            )
        );
    END IF;

    SELECT count(*) INTO v_total FROM graphlode.conservation_ledger cl WHERE cl.tenant_id = p_tenant_id;
    IF v_total = 0 THEN
        RETURN QUERY SELECT true, 0::BIGINT, NULL::BIGINT, NULL::CHAR(64), NULL::CHAR(64);
        RETURN;
    END IF;

    FOR r IN
        SELECT cl.tenant_id, cl.tenant_seq, cl.tx_batch_id, cl.event_id, cl.agreement_id,
               cl.engineer_id, cl.bucket, cl.realization_class, cl.debit_hours,
               cl.credit_hours, cl.economic_value, cl.provenance_entity_uid,
               cl.recorded_at, cl.prev_hash, cl.row_hash
          FROM graphlode.conservation_ledger cl
         WHERE cl.tenant_id = p_tenant_id
         ORDER BY cl.tenant_seq ASC, cl.entry_id ASC
    LOOP
        v_idx := v_idx + 1;
        v_payload := pg_catalog.concat_ws(
            '|', r.tenant_id, v_idx::TEXT, r.tx_batch_id::TEXT, r.event_id::TEXT, r.agreement_id::TEXT,
            r.engineer_id, r.bucket, COALESCE(r.realization_class, ''),
            r.debit_hours::NUMERIC(10,2)::TEXT, r.credit_hours::NUMERIC(10,2)::TEXT,
            r.economic_value::NUMERIC(14,2)::TEXT, COALESCE(r.provenance_entity_uid::TEXT, ''),
            (extract(epoch FROM r.recorded_at)::NUMERIC(20,6))::TEXT, v_running_prev_hash
        );
        v_computed_hash := pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(v_payload, 'UTF8')), 'hex');

        IF r.tenant_seq <> v_idx OR r.prev_hash <> v_running_prev_hash OR r.row_hash <> v_computed_hash THEN
            RETURN QUERY SELECT false, v_total, r.tenant_seq, v_computed_hash::CHAR(64), r.row_hash;
            RETURN;
        END IF;
        v_running_prev_hash := r.row_hash;
    END LOOP;

    SELECT bad.first_seq, cl_row.row_hash
      INTO v_bad_seq, v_bad_hash
      FROM (
          SELECT cl.tx_batch_id, min(cl.tenant_seq) AS first_seq
            FROM graphlode.conservation_ledger cl
           WHERE cl.tenant_id = p_tenant_id
           GROUP BY cl.tx_batch_id
          HAVING count(*) < 2
              OR COALESCE(SUM(cl.debit_hours), 0.00) <> COALESCE(SUM(cl.credit_hours), 0.00)
              OR COALESCE(
                     bool_or(
                         (cl.bucket = 'ENGINEER_CAPACITY_SOURCE'
                          OR (cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN') AND cl.realization_class IS NULL))
                         AND cl.economic_value <> 0.00
                     ),
                     false
                 )
           ORDER BY min(cl.tenant_seq) ASC
           LIMIT 1
      ) bad
      JOIN graphlode.conservation_ledger cl_row
        ON cl_row.tenant_id = p_tenant_id AND cl_row.tenant_seq = bad.first_seq
     LIMIT 1;

    IF FOUND THEN
        RETURN QUERY SELECT false, v_total, v_bad_seq, NULL::CHAR(64), v_bad_hash;
        RETURN;
    END IF;

    -- Record fresh verified checkpoint (best-effort; skipped cleanly inside READ ONLY transactions)
    BEGIN
        INSERT INTO graphlode_ops.chain_checkpoints (tenant_id, checkpoint_seq, checkpoint_hash, verified_at)
        VALUES (p_tenant_id, v_total, v_running_prev_hash, now())
        ON CONFLICT (tenant_id, checkpoint_seq) DO UPDATE
           SET checkpoint_hash = EXCLUDED.checkpoint_hash,
               verified_at     = EXCLUDED.verified_at;
    EXCEPTION WHEN read_only_sql_transaction THEN
        NULL;
    END;

    RETURN QUERY SELECT true, v_total, NULL::BIGINT, NULL::CHAR(64), NULL::CHAR(64);
END;
$$;

-- 5. O(delta) incremental tail verification from latest valid checkpoint (C-B12)
CREATE OR REPLACE FUNCTION graphlode.verify_chain_integrity_tail(p_tenant_id TEXT)
RETURNS TABLE (
    valid            BOOLEAN,
    checked_rows     BIGINT,
    first_broken_seq BIGINT,
    expected_hash    CHAR(64),
    actual_hash      CHAR(64)
)
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode, graphlode_ops
AS $$
DECLARE
    v_session_tid       TEXT;
    v_cp_seq            BIGINT := 0;
    v_cp_hash           CHAR(64) := pg_catalog.repeat('0', 64);
    v_actual_cp_hash    CHAR(64);
    v_total             BIGINT := 0;
    v_tail_checked      BIGINT := 0;
    v_idx               BIGINT := 0;
    v_running_prev_hash CHAR(64);
    v_payload           TEXT;
    v_computed_hash     TEXT;
    v_bad_seq           BIGINT;
    v_bad_hash          CHAR(64);
    r                   RECORD;
BEGIN
    v_session_tid := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_session_tid IS NULL OR p_tenant_id IS DISTINCT FROM v_session_tid THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_session_tid, NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_session_tid, 'target_tenant_id', p_tenant_id,
                'reason', 'chain_audit_tenant_context_mismatch'
            )
        );
    END IF;

    IF NOT EXISTS (SELECT 1 FROM graphlode.tenants t WHERE t.tenant_id = p_tenant_id) THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_session_tid, NULL,
            pg_catalog.jsonb_build_object('target_tenant_id', p_tenant_id, 'reason', 'tenant_not_found')
        );
    END IF;

    SELECT COALESCE(MAX(cl.tenant_seq), 0)
      INTO v_total
      FROM graphlode.conservation_ledger cl
     WHERE cl.tenant_id = p_tenant_id
       AND cl.tenant_seq > 0;

    IF v_total = 0 THEN
        RETURN QUERY SELECT true, 0::BIGINT, NULL::BIGINT, NULL::CHAR(64), NULL::CHAR(64);
        RETURN;
    END IF;

    SELECT cp.checkpoint_seq, cp.checkpoint_hash
      INTO v_cp_seq, v_cp_hash
      FROM graphlode_ops.chain_checkpoints cp
     WHERE cp.tenant_id = p_tenant_id
       AND cp.checkpoint_seq <= v_total
     ORDER BY cp.checkpoint_seq DESC
     LIMIT 1;

    IF NOT FOUND THEN
        RETURN QUERY SELECT * FROM graphlode.verify_chain_integrity(p_tenant_id);
        RETURN;
    END IF;

    -- Confirm the checkpoint anchor row still exists and matches its stored hash
    SELECT cl.row_hash
      INTO v_actual_cp_hash
      FROM graphlode.conservation_ledger cl
     WHERE cl.tenant_id = p_tenant_id
       AND cl.tenant_seq = v_cp_seq;

    IF NOT FOUND OR v_actual_cp_hash IS DISTINCT FROM v_cp_hash THEN
        RETURN QUERY SELECT false, v_total, v_cp_seq, v_cp_hash, v_actual_cp_hash;
        RETURN;
    END IF;

    v_idx               := v_cp_seq;
    v_running_prev_hash := v_cp_hash;

    FOR r IN
        SELECT cl.tenant_id, cl.tenant_seq, cl.tx_batch_id, cl.event_id, cl.agreement_id,
               cl.engineer_id, cl.bucket, cl.realization_class, cl.debit_hours,
               cl.credit_hours, cl.economic_value, cl.provenance_entity_uid,
               cl.recorded_at, cl.prev_hash, cl.row_hash
          FROM graphlode.conservation_ledger cl
         WHERE cl.tenant_id = p_tenant_id
           AND cl.tenant_seq > v_cp_seq
         ORDER BY cl.tenant_seq ASC, cl.entry_id ASC
    LOOP
        v_idx          := v_idx + 1;
        v_tail_checked := v_tail_checked + 1;
        v_payload := pg_catalog.concat_ws(
            '|', r.tenant_id, v_idx::TEXT, r.tx_batch_id::TEXT, r.event_id::TEXT, r.agreement_id::TEXT,
            r.engineer_id, r.bucket, COALESCE(r.realization_class, ''),
            r.debit_hours::NUMERIC(10,2)::TEXT, r.credit_hours::NUMERIC(10,2)::TEXT,
            r.economic_value::NUMERIC(14,2)::TEXT, COALESCE(r.provenance_entity_uid::TEXT, ''),
            (extract(epoch FROM r.recorded_at)::NUMERIC(20,6))::TEXT, v_running_prev_hash
        );
        v_computed_hash := pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(v_payload, 'UTF8')), 'hex');

        IF r.tenant_seq <> v_idx OR r.prev_hash <> v_running_prev_hash OR r.row_hash <> v_computed_hash THEN
            RETURN QUERY SELECT false, v_total, r.tenant_seq, v_computed_hash::CHAR(64), r.row_hash;
            RETURN;
        END IF;
        v_running_prev_hash := r.row_hash;
    END LOOP;

    -- Verify batch structural integrity strictly on tail batches touching tenant_seq > v_cp_seq
    IF v_tail_checked > 0 THEN
        SELECT bad.first_seq, cl_row.row_hash
          INTO v_bad_seq, v_bad_hash
          FROM (
              SELECT cl.tx_batch_id, min(cl.tenant_seq) AS first_seq
                FROM graphlode.conservation_ledger cl
               WHERE cl.tenant_id = p_tenant_id
                 AND cl.tx_batch_id IN (
                     SELECT DISTINCT clt.tx_batch_id
                       FROM graphlode.conservation_ledger clt
                      WHERE clt.tenant_id = p_tenant_id
                        AND clt.tenant_seq > v_cp_seq
                 )
               GROUP BY cl.tx_batch_id
              HAVING count(*) < 2
                  OR COALESCE(SUM(cl.debit_hours), 0.00) <> COALESCE(SUM(cl.credit_hours), 0.00)
                  OR COALESCE(
                         bool_or(
                             (cl.bucket = 'ENGINEER_CAPACITY_SOURCE'
                              OR (cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN') AND cl.realization_class IS NULL))
                             AND cl.economic_value <> 0.00
                         ),
                         false
                     )
               ORDER BY min(cl.tenant_seq) ASC
               LIMIT 1
          ) bad
          JOIN graphlode.conservation_ledger cl_row
            ON cl_row.tenant_id = p_tenant_id AND cl_row.tenant_seq = bad.first_seq
         LIMIT 1;

        IF FOUND THEN
            RETURN QUERY SELECT false, v_total, v_bad_seq, NULL::CHAR(64), v_bad_hash;
            RETURN;
        END IF;

        IF v_tail_checked >= 100 THEN
            BEGIN
                INSERT INTO graphlode_ops.chain_checkpoints (tenant_id, checkpoint_seq, checkpoint_hash, verified_at)
                VALUES (p_tenant_id, v_idx, v_running_prev_hash, now())
                ON CONFLICT (tenant_id, checkpoint_seq) DO UPDATE
                   SET checkpoint_hash = EXCLUDED.checkpoint_hash,
                       verified_at     = EXCLUDED.verified_at;
            EXCEPTION WHEN read_only_sql_transaction THEN
                NULL;
            END;
        END IF;
    END IF;

    RETURN QUERY SELECT true, v_total, NULL::BIGINT, NULL::CHAR(64), NULL::CHAR(64);
END;
$$;

REVOKE ALL ON FUNCTION graphlode.verify_chain_integrity(TEXT) FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.verify_chain_integrity(TEXT) TO graphlode_app;
REVOKE ALL ON FUNCTION graphlode.verify_chain_integrity_tail(TEXT) FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode.verify_chain_integrity_tail(TEXT) TO graphlode_app;

-- 6. Lock-free 50-ticket cumulative probe (fires ONLY trg_verify_conservation_batch, skipping trg_zz sealing)
CREATE OR REPLACE FUNCTION graphlode_ops.probe_candidate_batches(
    p_batches JSONB
) RETURNS TABLE (
    event_id           UUID,
    passed             BOOLEAN,
    gl_code            TEXT,
    error_detail       JSONB,
    cand_hard_cash     NUMERIC(14,2),
    cand_salaried_cost NUMERIC(14,2),
    cand_goodwill      NUMERIC(14,2)
)
LANGUAGE plpgsql
VOLATILE
SECURITY INVOKER
SET search_path = pg_catalog, graphlode, graphlode_ops, extensions
AS $$
DECLARE
    v_session_tid       TEXT;
    v_probe_receipt_uid UUID;
    v_seen_events       UUID[] := '{}'::UUID[];
    v_neutral_prepaid   JSONB  := '{}'::JSONB;
    v_item              JSONB;
    v_leg               JSONB;
    v_event_id          UUID;
    v_agreement_id      UUID;
    v_base_eng          TEXT;
    v_eff_eng           TEXT;
    v_neutral_batch     UUID;
    v_cand_batch        UUID;
    v_restore_batch     UUID;
    v_unrev_rec         RECORD;
    v_idx               BIGINT;
    v_neutral_src_hrs   NUMERIC(14,2);
    v_ev_prepaid_hrs    NUMERIC(14,2);
    v_leg_bucket        TEXT;
    v_leg_rclass        TEXT;
    v_leg_debit         NUMERIC(10,2);
    v_leg_credit        NUMERIC(10,2);
    v_leg_val           NUMERIC(14,2);
    v_signed_val        NUMERIC(14,2);
    v_cash_sum          NUMERIC(14,2);
    v_sal_sum           NUMERIC(14,2);
    v_gw_sum            NUMERIC(14,2);
    v_sqlstate          TEXT;
    v_detail_txt        TEXT;
    v_msg_txt           TEXT;
    v_detail_json       JSONB;
BEGIN
    v_session_tid := NULLIF(pg_catalog.current_setting('graphlode.tenant_id', true), '');
    IF v_session_tid IS NULL OR v_session_tid !~ '^[a-z0-9_]{3,48}$' THEN
        PERFORM graphlode.raise_gl_error(
            'GL007', 'TenantContextError', v_session_tid, NULL,
            pg_catalog.jsonb_build_object(
                'session_tenant_id', v_session_tid,
                'reason', 'missing_or_invalid_probe_tenant_context'
            )
        );
    END IF;

    IF p_batches IS NULL
       OR pg_catalog.jsonb_typeof(p_batches) <> 'array'
       OR pg_catalog.jsonb_array_length(p_batches) = 0
    THEN
        RETURN;
    END IF;

    SET CONSTRAINTS ALL DEFERRED;

    v_probe_receipt_uid := pg_catalog.gen_random_uuid();
    INSERT INTO graphlode.domain_entities (
        entity_uid, tenant_id, external_system, external_entity_ref,
        entity_type, schema_version, canonical_payload, valid_window
    ) VALUES (
        v_probe_receipt_uid, v_session_tid, 'graphlode_local',
        'probe_neutralize:' || v_probe_receipt_uid::TEXT,
        'rule_undo_receipt', '1.0.0', '{"probe_ephemeral": true}'::jsonb, '[-infinity,infinity)'::tstzrange
    );

    SELECT ARRAY(SELECT DISTINCT (elem->>'event_id')::UUID FROM pg_catalog.jsonb_array_elements(p_batches) AS elem)
      INTO v_seen_events;

    SELECT ca.engineer_id
      INTO v_eff_eng
      FROM graphlode.capacity_allocations ca
      JOIN graphlode.tenants t ON t.tenant_id = v_session_tid
     WHERE ca.staff_role = 'ENGINEER'
       AND COALESCE(t.required_clearances, '{}'::TEXT[]) <@ COALESCE(ca.held_clearances, '{}'::TEXT[])
     ORDER BY ca.engineer_id ASC
     LIMIT 1;
    v_eff_eng := COALESCE(v_eff_eng, p_batches->0->>'baseline_engineer_id');

    -- Pass 1: Bulk unreversed multiset neutralization (fires ONLY trg_verify_conservation_batch!)
    DECLARE
        v_bulk_ok BOOLEAN := false;
    BEGIN
        BEGIN
            v_neutral_batch := pg_catalog.gen_random_uuid();

            WITH non_mon_sinks AS (
                SELECT cl.event_id, cl.agreement_id, cl.bucket,
                       NULL::TEXT AS realization_class,
                       SUM(cl.debit_hours - cl.credit_hours) AS credit_hrs,
                       0.00::NUMERIC(14,2) AS econ_val
                  FROM graphlode.conservation_ledger cl
                 WHERE cl.tenant_id = v_session_tid
                   AND cl.event_id = ANY(v_seen_events)
                   AND cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                   AND cl.realization_class IS NULL
                 GROUP BY cl.event_id, cl.agreement_id, cl.bucket
                HAVING SUM(cl.debit_hours - cl.credit_hours) > 0.00
            ),
            mon_sinks AS (
                SELECT cl.event_id, cl.agreement_id, cl.bucket, cl.realization_class,
                       (CASE WHEN cl.debit_hours > 0 THEN cl.debit_hours ELSE cl.credit_hours END) AS credit_hrs,
                       cl.economic_value AS econ_val,
                       COUNT(*) FILTER (WHERE cl.debit_hours > 0 AND cl.credit_hours = 0.00)
                       - COUNT(*) FILTER (WHERE cl.credit_hours > 0 AND cl.debit_hours = 0.00) AS unrev_cnt
                  FROM graphlode.conservation_ledger cl
                 WHERE cl.tenant_id = v_session_tid
                   AND cl.event_id = ANY(v_seen_events)
                   AND (
                       cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                       OR (cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN') AND cl.realization_class IS NOT NULL)
                   )
                 GROUP BY cl.event_id, cl.agreement_id, cl.bucket, cl.realization_class,
                          (CASE WHEN cl.debit_hours > 0 THEN cl.debit_hours ELSE cl.credit_hours END),
                          cl.economic_value
                HAVING COUNT(*) FILTER (WHERE cl.debit_hours > 0 AND cl.credit_hours = 0.00)
                     - COUNT(*) FILTER (WHERE cl.credit_hours > 0 AND cl.debit_hours = 0.00) > 0
            ),
            all_rev_sinks AS (
                SELECT event_id, agreement_id, bucket, realization_class, credit_hrs, econ_val FROM non_mon_sinks
                UNION ALL
                SELECT ms.event_id, ms.agreement_id, ms.bucket, ms.realization_class, ms.credit_hrs, ms.econ_val
                  FROM mon_sinks ms CROSS JOIN LATERAL pg_catalog.generate_series(1, ms.unrev_cnt)
            ),
            src_offsets AS (
                SELECT event_id, agreement_id, SUM(credit_hrs) AS debit_hrs
                  FROM all_rev_sinks GROUP BY event_id, agreement_id
            )
            INSERT INTO graphlode.conservation_ledger (
                tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                engineer_id, bucket, realization_class, debit_hours, credit_hours,
                economic_value, provenance_entity_uid, prev_hash, row_hash
            )
            SELECT v_neutral_batch, v_session_tid, 0, ars.event_id, ars.agreement_id,
                   v_eff_eng, ars.bucket, ars.realization_class, 0.00, ars.credit_hrs,
                   ars.econ_val, v_probe_receipt_uid, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
              FROM all_rev_sinks ars
            UNION ALL
            SELECT v_neutral_batch, v_session_tid, 0, so.event_id, so.agreement_id,
                   v_eff_eng, 'ENGINEER_CAPACITY_SOURCE', NULL, so.debit_hrs, 0.00,
                   0.00, v_probe_receipt_uid, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
              FROM src_offsets so;

            IF FOUND THEN
                SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;
                SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;

                SELECT COALESCE(
                           pg_catalog.jsonb_object_agg(
                               sub.event_id::TEXT,
                               pg_catalog.jsonb_build_object(
                                   'hours', sub.tot_hrs::NUMERIC(10,2)::TEXT,
                                   'engineer_id', v_eff_eng,
                                   'realization_class', sub.rc
                               )
                           ),
                           '{}'::jsonb
                       )
                  INTO v_neutral_prepaid
                  FROM (
                      SELECT cl.event_id, SUM(cl.credit_hours) AS tot_hrs, MAX(cl.realization_class) AS rc
                        FROM graphlode.conservation_ledger cl
                       WHERE cl.tenant_id = v_session_tid
                         AND cl.tx_batch_id = v_neutral_batch
                         AND cl.bucket = 'PREPAID_BLOCK_BURNDOWN'
                         AND cl.credit_hours > 0.00
                       GROUP BY cl.event_id
                  ) sub;
            END IF;

            v_bulk_ok := true;
        EXCEPTION WHEN OTHERS THEN
            SET CONSTRAINTS ALL DEFERRED;
            v_bulk_ok := false;
        END;

        IF NOT v_bulk_ok THEN
            v_seen_events := '{}'::UUID[];
            FOR v_item IN SELECT value FROM pg_catalog.jsonb_array_elements(p_batches)
            LOOP
                v_event_id     := (v_item->>'event_id')::UUID;
                v_agreement_id := (v_item->>'agreement_id')::UUID;
                v_base_eng     := COALESCE(v_eff_eng, v_item->>'baseline_engineer_id');
                IF v_event_id = ANY(v_seen_events) THEN CONTINUE; END IF;
                v_seen_events := pg_catalog.array_append(v_seen_events, v_event_id);

                BEGIN
                    v_neutral_batch   := pg_catalog.gen_random_uuid();
                    v_neutral_src_hrs := 0.00;
                    v_ev_prepaid_hrs  := 0.00;
                    v_leg_rclass      := NULL;

                    FOR v_unrev_rec IN
                        SELECT cl.agreement_id, cl.bucket, SUM(cl.debit_hours - cl.credit_hours) AS net_hrs
                          FROM graphlode.conservation_ledger cl
                         WHERE cl.tenant_id = v_session_tid AND cl.event_id = v_event_id
                           AND cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN')
                           AND cl.realization_class IS NULL
                         GROUP BY cl.agreement_id, cl.bucket
                        HAVING SUM(cl.debit_hours - cl.credit_hours) > 0.00
                    LOOP
                        INSERT INTO graphlode.conservation_ledger (
                            tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                            engineer_id, bucket, realization_class, debit_hours, credit_hours,
                            economic_value, provenance_entity_uid, prev_hash, row_hash
                        ) VALUES (
                            v_neutral_batch, v_session_tid, 0, v_event_id, v_unrev_rec.agreement_id,
                            v_base_eng, v_unrev_rec.bucket, NULL, 0.00, v_unrev_rec.net_hrs,
                            0.00, v_probe_receipt_uid, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
                        );
                        v_neutral_src_hrs := v_neutral_src_hrs + v_unrev_rec.net_hrs;
                        IF v_unrev_rec.bucket = 'PREPAID_BLOCK_BURNDOWN' AND v_unrev_rec.agreement_id = v_agreement_id THEN
                            v_ev_prepaid_hrs := v_ev_prepaid_hrs + v_unrev_rec.net_hrs;
                        END IF;
                    END LOOP;

                    FOR v_unrev_rec IN
                        SELECT cl.agreement_id, cl.bucket, cl.realization_class,
                               CASE WHEN cl.debit_hours > 0 THEN cl.debit_hours ELSE cl.credit_hours END AS hrs,
                               cl.economic_value,
                               COUNT(*) FILTER (WHERE cl.debit_hours > 0 AND cl.credit_hours = 0.00)
                               - COUNT(*) FILTER (WHERE cl.credit_hours > 0 AND cl.debit_hours = 0.00) AS unrev_cnt
                          FROM graphlode.conservation_ledger cl
                         WHERE cl.tenant_id = v_session_tid AND cl.event_id = v_event_id
                           AND (
                               cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                               OR (cl.bucket IN ('COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN') AND cl.realization_class IS NOT NULL)
                           )
                         GROUP BY cl.agreement_id, cl.bucket, cl.realization_class,
                                  CASE WHEN cl.debit_hours > 0 THEN cl.debit_hours ELSE cl.credit_hours END,
                                  cl.economic_value
                        HAVING COUNT(*) FILTER (WHERE cl.debit_hours > 0 AND cl.credit_hours = 0.00)
                             - COUNT(*) FILTER (WHERE cl.credit_hours > 0 AND cl.debit_hours = 0.00) > 0
                    LOOP
                        FOR v_idx IN 1..v_unrev_rec.unrev_cnt
                        LOOP
                            INSERT INTO graphlode.conservation_ledger (
                                tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                                engineer_id, bucket, realization_class, debit_hours, credit_hours,
                                economic_value, provenance_entity_uid, prev_hash, row_hash
                            ) VALUES (
                                v_neutral_batch, v_session_tid, 0, v_event_id, v_unrev_rec.agreement_id,
                                v_base_eng, v_unrev_rec.bucket, v_unrev_rec.realization_class,
                                0.00, v_unrev_rec.hrs, v_unrev_rec.economic_value,
                                v_probe_receipt_uid, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
                            );
                            v_neutral_src_hrs := v_neutral_src_hrs + v_unrev_rec.hrs;
                            IF v_unrev_rec.bucket = 'PREPAID_BLOCK_BURNDOWN' AND v_unrev_rec.agreement_id = v_agreement_id THEN
                                v_ev_prepaid_hrs := v_ev_prepaid_hrs + v_unrev_rec.hrs;
                                IF v_unrev_rec.realization_class IS NOT NULL THEN
                                    v_leg_rclass := v_unrev_rec.realization_class;
                                END IF;
                            END IF;
                        END LOOP;
                    END LOOP;

                    IF v_neutral_src_hrs > 0.00 THEN
                        FOR v_unrev_rec IN
                            SELECT cl.agreement_id, SUM(cl.credit_hours) AS agr_rev_hrs
                              FROM graphlode.conservation_ledger cl
                             WHERE cl.tenant_id = v_session_tid AND cl.tx_batch_id = v_neutral_batch
                               AND cl.bucket <> 'ENGINEER_CAPACITY_SOURCE'
                             GROUP BY cl.agreement_id
                        LOOP
                            INSERT INTO graphlode.conservation_ledger (
                                tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                                engineer_id, bucket, realization_class, debit_hours, credit_hours,
                                economic_value, provenance_entity_uid, prev_hash, row_hash
                            ) VALUES (
                                v_neutral_batch, v_session_tid, 0, v_event_id, v_unrev_rec.agreement_id,
                                v_base_eng, 'ENGINEER_CAPACITY_SOURCE', NULL,
                                v_unrev_rec.agr_rev_hrs, 0.00, 0.00,
                                v_probe_receipt_uid, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
                            );
                        END LOOP;
                        SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;
                        SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;
                        IF v_ev_prepaid_hrs > 0.00 THEN
                            v_neutral_prepaid := v_neutral_prepaid || pg_catalog.jsonb_build_object(
                                v_event_id::TEXT,
                                pg_catalog.jsonb_build_object(
                                    'hours', v_ev_prepaid_hrs::NUMERIC(10,2)::TEXT,
                                    'engineer_id', v_base_eng,
                                    'realization_class', v_leg_rclass
                                )
                            );
                        END IF;
                        v_leg_rclass := NULL;
                    END IF;
                EXCEPTION WHEN OTHERS THEN
                    SET CONSTRAINTS ALL DEFERRED;
                END;
            END LOOP;
        END IF;
    END;

    -- Pass 2 Fast Path (bulk insert + trg_verify_conservation_batch IMMEDIATE only -> zero ledger lock!)
    DECLARE
        v_has_rev_cand BOOLEAN;
    BEGIN
        SELECT COALESCE(
                   bool_or(
                       ((leg->>'bucket') = 'ENGINEER_CAPACITY_SOURCE' AND COALESCE((leg->>'debit_hours')::NUMERIC(10,2), 0.00) > 0.00)
                       OR ((leg->>'bucket') <> 'ENGINEER_CAPACITY_SOURCE' AND COALESCE((leg->>'credit_hours')::NUMERIC(10,2), 0.00) > 0.00)
                   ),
                   false
               )
          INTO v_has_rev_cand
          FROM pg_catalog.jsonb_array_elements(p_batches) AS itm,
               pg_catalog.jsonb_array_elements(itm->'legs') AS leg;

        IF NOT v_has_rev_cand THEN
            DECLARE
                v_p2_totals JSONB;
                v_p2_elem   JSONB;
            BEGIN
                WITH numbered_items AS (
                    SELECT ord, pg_catalog.gen_random_uuid() AS batch_id,
                           (itm->>'event_id')::UUID AS item_event_id, itm
                      FROM pg_catalog.jsonb_array_elements(p_batches) WITH ORDINALITY AS t(itm, ord)
                ),
                expanded_legs AS (
                    SELECT ni.ord, l.leg_ord, ni.batch_id, ni.item_event_id,
                           (l.leg->>'event_id')::UUID AS leg_ev_id,
                           (l.leg->>'agreement_id')::UUID AS leg_agr_id,
                           l.leg->>'engineer_id' AS leg_eng,
                           l.leg->>'bucket' AS leg_bucket,
                           NULLIF(l.leg->>'realization_class', '') AS leg_rclass,
                           COALESCE((l.leg->>'debit_hours')::NUMERIC(10,2), 0.00) AS leg_debit,
                           COALESCE((l.leg->>'credit_hours')::NUMERIC(10,2), 0.00) AS leg_credit,
                           (l.leg->>'economic_value')::NUMERIC(14,2) AS leg_supplied_val,
                           NULLIF(l.leg->>'provenance_entity_uid', '')::UUID AS leg_prov
                      FROM numbered_items ni,
                           LATERAL pg_catalog.jsonb_array_elements(ni.itm->'legs') WITH ORDINALITY AS l(leg, leg_ord)
                     ORDER BY ni.ord ASC, l.leg_ord ASC
                ),
                inserted_rows AS (
                    INSERT INTO graphlode.conservation_ledger (
                        tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                        engineer_id, bucket, realization_class, debit_hours, credit_hours,
                        economic_value, provenance_entity_uid, prev_hash, row_hash
                    )
                    SELECT el.batch_id, v_session_tid, 0, el.leg_ev_id, el.leg_agr_id,
                           el.leg_eng, el.leg_bucket, el.leg_rclass, el.leg_debit, el.leg_credit,
                           COALESCE(
                               el.leg_supplied_val,
                               graphlode.compute_expected_ledger_economic_value(
                                   v_session_tid, el.leg_ev_id, el.leg_agr_id, el.leg_eng,
                                   el.leg_bucket, el.leg_rclass, el.leg_debit, el.leg_credit, el.leg_prov
                               )
                           ),
                           el.leg_prov, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
                      FROM expanded_legs el
                    RETURNING tx_batch_id, bucket, realization_class, debit_hours, economic_value
                ),
                per_item_totals AS (
                    SELECT ni.ord, ni.item_event_id AS ev_id,
                           COALESCE(SUM(CASE WHEN ir.debit_hours > 0 THEN ir.economic_value ELSE -ir.economic_value END)
                               FILTER (WHERE ir.bucket <> 'ENGINEER_CAPACITY_SOURCE' AND ir.realization_class = 'HARD_EXTERNAL_CASH'), 0.00) AS cash_val,
                           COALESCE(SUM(CASE WHEN ir.debit_hours > 0 THEN ir.economic_value ELSE -ir.economic_value END)
                               FILTER (WHERE ir.bucket <> 'ENGINEER_CAPACITY_SOURCE' AND ir.realization_class = 'INTERCEPTED_SALARIED_HOURS'), 0.00) AS sal_val,
                           COALESCE(SUM(CASE WHEN ir.debit_hours > 0 THEN ir.economic_value ELSE -ir.economic_value END)
                               FILTER (WHERE ir.bucket <> 'ENGINEER_CAPACITY_SOURCE' AND ir.realization_class = 'QBR_GOODWILL_MEMO'), 0.00) AS gw_val
                      FROM numbered_items ni
                      LEFT JOIN inserted_rows ir ON ir.tx_batch_id = ni.batch_id
                     GROUP BY ni.ord, ni.item_event_id
                )
                SELECT COALESCE(
                           pg_catalog.jsonb_agg(
                               pg_catalog.jsonb_build_object(
                                   'ev_id', pit.ev_id::TEXT,
                                   'cash_val', pit.cash_val::NUMERIC(14,2)::TEXT,
                                   'sal_val', pit.sal_val::NUMERIC(14,2)::TEXT,
                                   'gw_val', pit.gw_val::NUMERIC(14,2)::TEXT
                               )
                               ORDER BY pit.ord ASC
                           ),
                           '[]'::jsonb
                       )
                  INTO v_p2_totals
                  FROM per_item_totals pit;

                SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;
                SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;

                FOR v_p2_elem IN SELECT value FROM pg_catalog.jsonb_array_elements(v_p2_totals)
                LOOP
                    event_id           := (v_p2_elem->>'ev_id')::UUID;
                    passed             := true;
                    gl_code            := NULL;
                    error_detail       := NULL;
                    cand_hard_cash     := (v_p2_elem->>'cash_val')::NUMERIC(14,2);
                    cand_salaried_cost := (v_p2_elem->>'sal_val')::NUMERIC(14,2);
                    cand_goodwill      := (v_p2_elem->>'gw_val')::NUMERIC(14,2);
                    RETURN NEXT;
                END LOOP;
                RETURN;
            EXCEPTION WHEN OTHERS THEN
                SET CONSTRAINTS ALL DEFERRED;
            END;
        END IF;
    END;

    -- Pass 2 Fallback: per-ticket subtransactions (fires ONLY trg_verify_conservation_batch!)
    FOR v_item IN SELECT value FROM pg_catalog.jsonb_array_elements(p_batches)
    LOOP
        v_event_id     := (v_item->>'event_id')::UUID;
        v_agreement_id := (v_item->>'agreement_id')::UUID;
        v_cand_batch   := pg_catalog.gen_random_uuid();
        v_cash_sum     := 0.00;
        v_sal_sum      := 0.00;
        v_gw_sum       := 0.00;

        BEGIN
            FOR v_leg IN SELECT value FROM pg_catalog.jsonb_array_elements(v_item->'legs')
            LOOP
                v_leg_bucket := v_leg->>'bucket';
                v_leg_rclass := NULLIF(v_leg->>'realization_class', '');
                v_leg_debit  := COALESCE((v_leg->>'debit_hours')::NUMERIC(10,2), 0.00);
                v_leg_credit := COALESCE((v_leg->>'credit_hours')::NUMERIC(10,2), 0.00);

                INSERT INTO graphlode.conservation_ledger (
                    tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                    engineer_id, bucket, realization_class, debit_hours, credit_hours,
                    economic_value, provenance_entity_uid, prev_hash, row_hash
                ) VALUES (
                    v_cand_batch, v_session_tid, 0,
                    (v_leg->>'event_id')::UUID, (v_leg->>'agreement_id')::UUID,
                    v_leg->>'engineer_id', v_leg_bucket, v_leg_rclass, v_leg_debit, v_leg_credit,
                    COALESCE(
                        (v_leg->>'economic_value')::NUMERIC(14,2),
                        graphlode.compute_expected_ledger_economic_value(
                            v_session_tid, (v_leg->>'event_id')::UUID, (v_leg->>'agreement_id')::UUID,
                            v_leg->>'engineer_id', v_leg_bucket, v_leg_rclass, v_leg_debit, v_leg_credit,
                            NULLIF(v_leg->>'provenance_entity_uid', '')::UUID
                        )
                    ),
                    NULLIF(v_leg->>'provenance_entity_uid', '')::UUID,
                    pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)
                )
                RETURNING economic_value INTO v_leg_val;

                IF v_leg_bucket <> 'ENGINEER_CAPACITY_SOURCE' THEN
                    v_signed_val := CASE WHEN v_leg_debit > 0 THEN v_leg_val ELSE -v_leg_val END;
                    IF v_leg_rclass = 'HARD_EXTERNAL_CASH' THEN v_cash_sum := v_cash_sum + v_signed_val;
                    ELSIF v_leg_rclass = 'INTERCEPTED_SALARIED_HOURS' THEN v_sal_sum := v_sal_sum + v_signed_val;
                    ELSIF v_leg_rclass = 'QBR_GOODWILL_MEMO' THEN v_gw_sum := v_gw_sum + v_signed_val;
                    END IF;
                END IF;
            END LOOP;

            SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;
            SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;

            event_id           := v_event_id;
            passed             := true;
            gl_code            := NULL;
            error_detail       := NULL;
            cand_hard_cash     := v_cash_sum;
            cand_salaried_cost := v_sal_sum;
            cand_goodwill      := v_gw_sum;
            RETURN NEXT;
        EXCEPTION WHEN OTHERS THEN
            GET STACKED DIAGNOSTICS
                v_sqlstate   = RETURNED_SQLSTATE,
                v_detail_txt = PG_EXCEPTION_DETAIL,
                v_msg_txt    = MESSAGE_TEXT;

            SET CONSTRAINTS ALL DEFERRED;

            IF pg_catalog.jsonb_exists(v_neutral_prepaid, v_event_id::TEXT) THEN
                BEGIN
                    v_ev_prepaid_hrs := (v_neutral_prepaid->(v_event_id::TEXT)->>'hours')::NUMERIC(10,2);
                    v_eff_eng        := v_neutral_prepaid->(v_event_id::TEXT)->>'engineer_id';
                    v_leg_rclass     := NULLIF(COALESCE(v_neutral_prepaid->(v_event_id::TEXT)->>'realization_class', ''), '');
                    IF v_leg_rclass IS NOT NULL AND NOT EXISTS (
                        SELECT 1 FROM graphlode.agreements a_rest
                         WHERE a_rest.tenant_id = v_session_tid AND a_rest.agreement_id = v_agreement_id
                           AND a_rest.b1_value_covered_delivery IS TRUE
                    ) THEN
                        v_leg_rclass := NULL;
                    END IF;
                    IF v_ev_prepaid_hrs > 0.00 THEN
                        v_restore_batch := pg_catalog.gen_random_uuid();
                        v_leg_val := CASE
                            WHEN v_leg_rclass IS NOT NULL THEN
                                graphlode.compute_expected_ledger_economic_value(
                                    v_session_tid, v_event_id, v_agreement_id, v_eff_eng,
                                    'PREPAID_BLOCK_BURNDOWN', v_leg_rclass, v_ev_prepaid_hrs, 0.00, NULL
                                )
                            ELSE 0.00
                        END;
                        INSERT INTO graphlode.conservation_ledger (
                            tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                            engineer_id, bucket, realization_class, debit_hours, credit_hours,
                            economic_value, provenance_entity_uid, prev_hash, row_hash
                        ) VALUES
                            (v_restore_batch, v_session_tid, 0, v_event_id, v_agreement_id,
                             v_eff_eng, 'ENGINEER_CAPACITY_SOURCE', NULL, 0.00, v_ev_prepaid_hrs,
                             0.00, NULL, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64)),
                            (v_restore_batch, v_session_tid, 0, v_event_id, v_agreement_id,
                             v_eff_eng, 'PREPAID_BLOCK_BURNDOWN', v_leg_rclass, v_ev_prepaid_hrs, 0.00,
                             v_leg_val, NULL, pg_catalog.repeat('0', 64), pg_catalog.repeat('0', 64));

                        SET CONSTRAINTS graphlode.trg_verify_conservation_batch IMMEDIATE;
                        SET CONSTRAINTS graphlode.trg_verify_conservation_batch DEFERRED;
                    END IF;
                EXCEPTION WHEN OTHERS THEN
                    SET CONSTRAINTS ALL DEFERRED;
                END;
            END IF;

            BEGIN
                IF v_detail_txt IS NOT NULL AND pg_catalog.length(v_detail_txt) > 0 THEN
                    v_detail_json := v_detail_txt::jsonb;
                ELSE
                    v_detail_json := pg_catalog.jsonb_build_object('message', v_msg_txt);
                END IF;
            EXCEPTION WHEN OTHERS THEN
                v_detail_json := pg_catalog.jsonb_build_object('message', v_msg_txt, 'raw_detail', v_detail_txt);
            END;

            event_id           := v_event_id;
            passed             := false;
            gl_code            := v_sqlstate;
            error_detail       := v_detail_json;
            cand_hard_cash     := 0.00;
            cand_salaried_cost := 0.00;
            cand_goodwill      := 0.00;
            RETURN NEXT;
        END;
    END LOOP;
END;
$$;

REVOKE ALL ON FUNCTION graphlode_ops.probe_candidate_batches(JSONB) FROM PUBLIC, graphlode_control;
GRANT EXECUTE ON FUNCTION graphlode_ops.probe_candidate_batches(JSONB) TO graphlode_app;

RESET ROLE;
