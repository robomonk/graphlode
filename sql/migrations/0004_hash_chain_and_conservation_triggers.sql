-- 0004_hash_chain_and_conservation_triggers.sql
-- Per-tenant advisory-locked pg_catalog.sha256 hash chain, append-only immutability trigger,
-- and DEFERRABLE INITIALLY DEFERRED GL001-GL006 conservation constraint trigger.

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, extensions;
SET LOCAL ROLE graphlode_owner;

-- 1. Append-only immutability guard (zero user-settable GUC bypasses; owner offboarding only)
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

    RAISE EXCEPTION USING
        ERRCODE = '55000',
        MESSAGE = 'conservation_ledger is strictly append-only; use offsetting double-entry reversals';
END;
$$;

CREATE TRIGGER trg_05_immutable_conservation_ledger
    BEFORE UPDATE OR DELETE ON graphlode.conservation_ledger
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_enforce_ledger_immutability();

-- 2. Per-tenant advisory-locked 14-field SHA-256 hash chain
CREATE OR REPLACE FUNCTION graphlode.trg_seal_ledger_hash_chain()
RETURNS TRIGGER
LANGUAGE plpgsql
VOLATILE
SET search_path = pg_catalog, graphlode
AS $$
DECLARE
    v_last_seq  BIGINT;
    v_last_hash CHAR(64);
    v_payload   TEXT;
BEGIN
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(NEW.tenant_id, 0));

    SELECT cl.tenant_seq, cl.row_hash
      INTO v_last_seq, v_last_hash
      FROM graphlode.conservation_ledger cl
     WHERE cl.tenant_id = NEW.tenant_id
     ORDER BY cl.tenant_seq DESC
     LIMIT 1;

    NEW.recorded_at := COALESCE(NEW.recorded_at, now());
    NEW.tenant_seq  := COALESCE(v_last_seq, 0) + 1;
    NEW.prev_hash   := COALESCE(v_last_hash, pg_catalog.repeat('0', 64));

    v_payload := pg_catalog.concat_ws(
        '|',
        NEW.tenant_id,
        NEW.tenant_seq::TEXT,
        NEW.tx_batch_id::TEXT,
        NEW.event_id::TEXT,
        NEW.agreement_id::TEXT,
        NEW.engineer_id,
        NEW.bucket,
        COALESCE(NEW.realization_class, ''),
        NEW.debit_hours::NUMERIC(10,2)::TEXT,
        NEW.credit_hours::NUMERIC(10,2)::TEXT,
        NEW.economic_value::NUMERIC(14,2)::TEXT,
        COALESCE(NEW.provenance_entity_uid::TEXT, ''),
        (extract(epoch FROM NEW.recorded_at)::NUMERIC(20,6))::TEXT,
        NEW.prev_hash
    );

    NEW.row_hash := pg_catalog.encode(
        pg_catalog.sha256(pg_catalog.convert_to(v_payload, 'UTF8')),
        'hex'
    );

    -- Invalidate verified-batch cache whenever any new ledger leg is appended
    PERFORM pg_catalog.set_config('graphlode._verified_batch_key', '', true);

    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_10_seal_ledger_hash_chain
    BEFORE INSERT ON graphlode.conservation_ledger
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.trg_seal_ledger_hash_chain();

-- 3. Deferred conservation & governance constraint trigger (GL001 -> GL006 deterministic precedence)
CREATE OR REPLACE FUNCTION graphlode.fn_verify_conservation_batch()
RETURNS TRIGGER
LANGUAGE plpgsql
STABLE
SET search_path = pg_catalog, graphlode, extensions
AS $$
DECLARE
    v_batch_count     BIGINT;
    v_debit_sum       NUMERIC(14,2);
    v_credit_sum      NUMERIC(14,2);
    v_fail_gl002      BOOLEAN;
    v_fail_gl003      BOOLEAN;
    v_fail_gl004      BOOLEAN;
    v_fail_gl005      BOOLEAN;
    v_has_prepaid     BOOLEAN;
    v_cache_key       TEXT;
    v_unsigned_rec    RECORD;
    v_req_clearances  TEXT[];
    v_held_clearances TEXT[];
    v_eng_rec         RECORD;
    v_waiver_rec      RECORD;
    v_ent_rec         RECORD;
    v_prepaid_rec     RECORD;
    v_net_burndown    NUMERIC(14,2);
    v_prepaid_cap     NUMERIC(14,2);
BEGIN
    v_cache_key := NEW.tenant_id || ':' || NEW.tx_batch_id::TEXT;
    IF pg_catalog.current_setting('graphlode._verified_batch_key', true) = v_cache_key THEN
        RETURN NULL;
    END IF;

    -- Single-pass indexed scan evaluating GL001-GL005 invariants simultaneously
    SELECT count(*),
           COALESCE(SUM(cl.debit_hours), 0.00),
           COALESCE(SUM(cl.credit_hours), 0.00),
           COALESCE(
               bool_or(
                   cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                   AND a.ruleset_status <> 'SDM_SIGNED_OFF'
               ),
               false
           ),
           COALESCE(
               bool_or(
                   ca.engineer_id IS NULL
                   OR NOT (
                       COALESCE(t.required_clearances, '{}'::TEXT[])
                       <@ COALESCE(ca.held_clearances, '{}'::TEXT[])
                   )
               ),
               false
           ),
           COALESCE(
               bool_or(
                   cl.provenance_entity_uid IS NOT NULL
                   AND de.entity_type IN ('waiver', 'chatter_promise')
                   AND (
                       de.tx_superseded_at IS NOT NULL
                       OR NOT (we.service_timestamp <@ de.valid_window)
                   )
               ),
               false
           ),
           COALESCE(
               bool_or(
                   NOT (we.service_timestamp <@ a.valid_window)
                   OR (
                       cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                       AND cl.provenance_entity_uid IS NULL
                   )
                   OR (
                       cl.provenance_entity_uid IS NOT NULL
                       AND de.entity_type NOT IN ('waiver', 'chatter_promise')
                       AND (
                           de.tx_superseded_at IS NOT NULL
                           OR NOT (we.service_timestamp <@ de.valid_window)
                       )
                   )
               ),
               false
           ),
           COALESCE(bool_or(cl.bucket = 'PREPAID_BLOCK_BURNDOWN'), false)
      INTO v_batch_count,
           v_debit_sum,
           v_credit_sum,
           v_fail_gl002,
           v_fail_gl003,
           v_fail_gl004,
           v_fail_gl005,
           v_has_prepaid
      FROM graphlode.conservation_ledger cl
      JOIN graphlode.tenants t
        ON t.tenant_id = cl.tenant_id
      JOIN graphlode.agreements a
        ON a.tenant_id = cl.tenant_id
       AND a.agreement_id = cl.agreement_id
      JOIN graphlode.work_events we
        ON we.tenant_id = cl.tenant_id
       AND we.event_id = cl.event_id
      LEFT JOIN graphlode.capacity_allocations ca
        ON ca.engineer_id = cl.engineer_id
      LEFT JOIN graphlode.domain_entities de
        ON de.tenant_id = cl.tenant_id
       AND de.entity_uid = cl.provenance_entity_uid
     WHERE cl.tenant_id = NEW.tenant_id
       AND cl.tx_batch_id = NEW.tx_batch_id;

    IF v_batch_count = 0 THEN
        RETURN NULL;
    END IF;

    -- 1. GL001: LedgerImbalanceError
    IF v_debit_sum <> v_credit_sum THEN
        PERFORM graphlode.raise_gl_error(
            'GL001',
            'LedgerImbalanceError',
            NEW.tenant_id,
            NEW.tx_batch_id,
            pg_catalog.jsonb_build_object(
                'debit_hours_sum', v_debit_sum::NUMERIC(10,2)::TEXT,
                'credit_hours_sum', v_credit_sum::NUMERIC(10,2)::TEXT,
                'delta_hours', pg_catalog.abs(v_debit_sum - v_credit_sum)::NUMERIC(10,2)::TEXT
            )
        );
    END IF;

    -- 2. GL002: RulesetUnsignedError
    IF v_fail_gl002 THEN
        SELECT a.agreement_id, a.ruleset_status
          INTO v_unsigned_rec
          FROM graphlode.conservation_ledger cl
          JOIN graphlode.agreements a
            ON a.tenant_id = cl.tenant_id
           AND a.agreement_id = cl.agreement_id
         WHERE cl.tenant_id = NEW.tenant_id
           AND cl.tx_batch_id = NEW.tx_batch_id
           AND cl.bucket = 'VARIATION_DRAFT_OR_APPROVED'
           AND a.ruleset_status <> 'SDM_SIGNED_OFF'
         ORDER BY cl.entry_id
         LIMIT 1;

        PERFORM graphlode.raise_gl_error(
            'GL002',
            'RulesetUnsignedError',
            NEW.tenant_id,
            NEW.tx_batch_id,
            pg_catalog.jsonb_build_object(
                'agreement_id', v_unsigned_rec.agreement_id::TEXT,
                'ruleset_status', v_unsigned_rec.ruleset_status
            )
        );
    END IF;

    -- 3. GL003: ClearanceMismatchError (IF NOT FOUND guards against RLS NULL bypass)
    IF v_fail_gl003 THEN
        SELECT t.required_clearances
          INTO v_req_clearances
          FROM graphlode.tenants t
         WHERE t.tenant_id = NEW.tenant_id;

        v_req_clearances := COALESCE(v_req_clearances, '{}'::TEXT[]);

        FOR v_eng_rec IN
            SELECT cl.engineer_id, min(cl.entry_id) AS first_entry
              FROM graphlode.conservation_ledger cl
             WHERE cl.tenant_id = NEW.tenant_id
               AND cl.tx_batch_id = NEW.tx_batch_id
             GROUP BY cl.engineer_id
             ORDER BY min(cl.entry_id)
        LOOP
            SELECT ca.held_clearances
              INTO v_held_clearances
              FROM graphlode.capacity_allocations ca
             WHERE ca.engineer_id = v_eng_rec.engineer_id;

            IF NOT FOUND THEN
                PERFORM graphlode.raise_gl_error(
                    'GL003',
                    'ClearanceMismatchError',
                    NEW.tenant_id,
                    NEW.tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'engineer_id', v_eng_rec.engineer_id,
                        'tenant_visible', false,
                        'required_clearances', pg_catalog.to_jsonb(v_req_clearances),
                        'held_clearances', '[]'::jsonb
                    )
                );
            ELSIF NOT (v_req_clearances <@ COALESCE(v_held_clearances, '{}'::TEXT[])) THEN
                PERFORM graphlode.raise_gl_error(
                    'GL003',
                    'ClearanceMismatchError',
                    NEW.tenant_id,
                    NEW.tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'engineer_id', v_eng_rec.engineer_id,
                        'tenant_visible', true,
                        'required_clearances', pg_catalog.to_jsonb(v_req_clearances),
                        'held_clearances', pg_catalog.to_jsonb(COALESCE(v_held_clearances, '{}'::TEXT[]))
                    )
                );
            END IF;
        END LOOP;
    END IF;

    -- 4. GL004: WaiverExpiredError (entity_type IN ('waiver', 'chatter_promise'))
    IF v_fail_gl004 THEN
        SELECT cl.provenance_entity_uid,
               de.entity_type,
               de.age_element_id,
               we.service_timestamp,
               de.valid_window,
               de.tx_superseded_at
          INTO v_waiver_rec
          FROM graphlode.conservation_ledger cl
          JOIN graphlode.work_events we
            ON we.tenant_id = cl.tenant_id
           AND we.event_id = cl.event_id
          JOIN graphlode.domain_entities de
            ON de.tenant_id = cl.tenant_id
           AND de.entity_uid = cl.provenance_entity_uid
         WHERE cl.tenant_id = NEW.tenant_id
           AND cl.tx_batch_id = NEW.tx_batch_id
           AND de.entity_type IN ('waiver', 'chatter_promise')
           AND (
               de.tx_superseded_at IS NOT NULL
               OR NOT (we.service_timestamp <@ de.valid_window)
           )
         ORDER BY cl.entry_id
         LIMIT 1;

        PERFORM graphlode.raise_gl_error(
            'GL004',
            'WaiverExpiredError',
            NEW.tenant_id,
            NEW.tx_batch_id,
            pg_catalog.jsonb_build_object(
                'provenance_entity_uid', v_waiver_rec.provenance_entity_uid::TEXT,
                'entity_type', v_waiver_rec.entity_type,
                'age_element_id', v_waiver_rec.age_element_id,
                'service_timestamp', v_waiver_rec.service_timestamp,
                'valid_window', v_waiver_rec.valid_window::TEXT,
                'tx_superseded_at', v_waiver_rec.tx_superseded_at
            )
        );
    END IF;

    -- 5. GL005: EntitlementMismatchError
    IF v_fail_gl005 THEN
        SELECT cl.agreement_id,
               a.valid_window AS agreement_valid_window,
               we.service_timestamp,
               cl.bucket,
               cl.provenance_entity_uid,
               de.age_element_id,
               CASE
                   WHEN NOT (we.service_timestamp <@ a.valid_window)
                       THEN 'service_timestamp_outside_agreement_window'
                   WHEN cl.provenance_entity_uid IS NULL
                       THEN 'missing_provenance'
                   ELSE 'invalid_provenance_window_or_superseded'
               END AS reason
          INTO v_ent_rec
          FROM graphlode.conservation_ledger cl
          JOIN graphlode.work_events we
            ON we.tenant_id = cl.tenant_id
           AND we.event_id = cl.event_id
          JOIN graphlode.agreements a
            ON a.tenant_id = cl.tenant_id
           AND a.agreement_id = cl.agreement_id
          LEFT JOIN graphlode.domain_entities de
            ON de.tenant_id = cl.tenant_id
           AND de.entity_uid = cl.provenance_entity_uid
         WHERE cl.tenant_id = NEW.tenant_id
           AND cl.tx_batch_id = NEW.tx_batch_id
           AND (
               NOT (we.service_timestamp <@ a.valid_window)
               OR (
                   cl.bucket IN ('VARIATION_DRAFT_OR_APPROVED', 'QBR_GOODWILL_LEDGER')
                   AND cl.provenance_entity_uid IS NULL
               )
               OR (
                   cl.provenance_entity_uid IS NOT NULL
                   AND de.entity_type NOT IN ('waiver', 'chatter_promise')
                   AND (
                       de.tx_superseded_at IS NOT NULL
                       OR NOT (we.service_timestamp <@ de.valid_window)
                   )
               )
           )
         ORDER BY cl.entry_id
         LIMIT 1;

        PERFORM graphlode.raise_gl_error(
            'GL005',
            'EntitlementMismatchError',
            NEW.tenant_id,
            NEW.tx_batch_id,
            pg_catalog.jsonb_build_object(
                'agreement_id', v_ent_rec.agreement_id::TEXT,
                'agreement_valid_window', v_ent_rec.agreement_valid_window::TEXT,
                'service_timestamp', v_ent_rec.service_timestamp,
                'bucket', v_ent_rec.bucket,
                'provenance_entity_uid', v_ent_rec.provenance_entity_uid::TEXT,
                'age_element_id', v_ent_rec.age_element_id,
                'reason', v_ent_rec.reason
            )
        );
    END IF;

    -- 6. GL006: BlockHoursExhaustedError (net SUM(debit_hours - credit_hours) <= prepaid_hours_cap)
    IF v_has_prepaid THEN
        FOR v_prepaid_rec IN
            SELECT cl.agreement_id, min(cl.entry_id) AS first_entry
              FROM graphlode.conservation_ledger cl
             WHERE cl.tenant_id = NEW.tenant_id
               AND cl.tx_batch_id = NEW.tx_batch_id
               AND cl.bucket = 'PREPAID_BLOCK_BURNDOWN'
             GROUP BY cl.agreement_id
             ORDER BY min(cl.entry_id)
        LOOP
            SELECT COALESCE(SUM(cl2.debit_hours - cl2.credit_hours), 0.00),
                   a.prepaid_hours_cap
              INTO v_net_burndown, v_prepaid_cap
              FROM graphlode.agreements a
              LEFT JOIN graphlode.conservation_ledger cl2
                ON cl2.tenant_id = a.tenant_id
               AND cl2.agreement_id = a.agreement_id
               AND cl2.bucket = 'PREPAID_BLOCK_BURNDOWN'
             WHERE a.tenant_id = NEW.tenant_id
               AND a.agreement_id = v_prepaid_rec.agreement_id
             GROUP BY a.prepaid_hours_cap;

            IF v_net_burndown > v_prepaid_cap THEN
                PERFORM graphlode.raise_gl_error(
                    'GL006',
                    'BlockHoursExhaustedError',
                    NEW.tenant_id,
                    NEW.tx_batch_id,
                    pg_catalog.jsonb_build_object(
                        'agreement_id', v_prepaid_rec.agreement_id::TEXT,
                        'net_burndown_hours', v_net_burndown::NUMERIC(10,2)::TEXT,
                        'prepaid_hours_cap', v_prepaid_cap::NUMERIC(10,2)::TEXT,
                        'overrun_hours', (v_net_burndown - v_prepaid_cap)::NUMERIC(10,2)::TEXT
                    )
                );
            END IF;
        END LOOP;
    END IF;

    PERFORM pg_catalog.set_config('graphlode._verified_batch_key', v_cache_key, true);
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER trg_verify_conservation_batch
    AFTER INSERT ON graphlode.conservation_ledger
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    EXECUTE FUNCTION graphlode.fn_verify_conservation_batch();

RESET ROLE;
