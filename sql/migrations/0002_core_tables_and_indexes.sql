-- 0002_core_tables_and_indexes.sql
-- Core six-table relational schema and indexes in schema `graphlode`, owned by `graphlode_owner`.

SET LOCAL search_path = pg_catalog, ag_catalog, graphlode, extensions;
SET LOCAL ROLE graphlode_owner;

-- 1. TENANTS
CREATE TABLE graphlode.tenants (
    tenant_id           TEXT PRIMARY KEY CHECK (tenant_id ~ '^[a-z0-9_]{3,48}$'),
    external_system     TEXT NOT NULL CHECK (external_system ~ '^[a-z][a-z0-9_]{1,31}$'),
    external_tenant_ref TEXT NOT NULL,
    currency_code       CHAR(3) NOT NULL CHECK (currency_code ~ '^[A-Z]{3}$'),
    work_calendar_code  TEXT NOT NULL CHECK (work_calendar_code IN ('ANZ_MON_FRI', 'UAE_MON_FRI_FRI_PRAYER', 'KSA_SUN_THU')),
    timezone_iana       TEXT NOT NULL,
    holiday_dates       DATE[] NOT NULL DEFAULT '{}',
    regulatory_profile  TEXT[] NOT NULL DEFAULT '{}',
    required_clearances TEXT[] NOT NULL DEFAULT '{}',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (external_system, external_tenant_ref)
);

-- 2. AGREEMENTS (Non-overlapping GiST validity windows + SDM Sign-Off Gate)
CREATE TABLE graphlode.agreements (
    agreement_id            UUID PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    tenant_id               TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    external_system         TEXT NOT NULL CHECK (external_system ~ '^[a-z][a-z0-9_]{1,31}$'),
    external_agreement_ref  TEXT NOT NULL,
    archetype               TEXT NOT NULL CHECK (archetype IN ('AYCE', 'PREPAID_BLOCK', 'RETAINER', 'TM')),
    valid_window            TSTZRANGE NOT NULL CHECK (NOT isempty(valid_window) AND lower(valid_window) IS NOT NULL),
    monthly_mrr             NUMERIC(14,2) NOT NULL CHECK (monthly_mrr >= 0),
    target_ehr_floor        NUMERIC(10,2) NOT NULL CHECK (target_ehr_floor > 0),
    prepaid_hours_cap       NUMERIC(10,2) NOT NULL DEFAULT 0.0 CHECK (prepaid_hours_cap >= 0),
    rate_card_matrix        JSONB NOT NULL,
    ruleset_status          TEXT NOT NULL DEFAULT 'DRAFT_UNVERIFIED'
                            CHECK (ruleset_status IN ('DRAFT_UNVERIFIED', 'SDM_SIGNED_OFF')),
    signed_off_by           TEXT,
    signed_off_at           TIMESTAMPTZ,
    UNIQUE (tenant_id, agreement_id),
    EXCLUDE USING gist (
        tenant_id WITH =,
        external_system WITH =,
        external_agreement_ref WITH =,
        valid_window WITH &&
    )
);

-- 3. WORK_EVENTS (Model-scoped external ref + composite unique key for ledger event-agreement integrity)
CREATE TABLE graphlode.work_events (
    event_id                 UUID PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    tenant_id                TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    agreement_id             UUID NOT NULL,
    external_system          TEXT NOT NULL CHECK (external_system ~ '^[a-z][a-z0-9_]{1,31}$'),
    external_source_model    TEXT NOT NULL,
    external_event_ref       TEXT NOT NULL,
    priority_level           TEXT NOT NULL CHECK (priority_level IN ('P1', 'P2', 'P3', 'P4')),
    urgency_protocol         TEXT GENERATED ALWAYS AS (
                                 CASE WHEN priority_level IN ('P1', 'P2') THEN 'RESTORE_FIRST_LEDGER_SECOND'
                                      ELSE 'DRAFT_OR_GATE_AT_INTAKE' END
                             ) STORED,
    service_timestamp        TIMESTAMPTZ NOT NULL,
    authoritative_sla_due_at TIMESTAMPTZ,
    escalation_tier          TEXT NOT NULL DEFAULT 'L1' CHECK (escalation_tier IN ('L1', 'L2', 'L3')),
    ci_asset_refs            TEXT[] NOT NULL DEFAULT '{}',
    UNIQUE (tenant_id, event_id, agreement_id),
    UNIQUE (tenant_id, external_system, external_source_model, external_event_ref),
    FOREIGN KEY (tenant_id, agreement_id) REFERENCES graphlode.agreements(tenant_id, agreement_id)
);

-- 4. CAPACITY_ALLOCATIONS (Practice-wide engineers synced by graphlode_control; optional tenant allowlist)
CREATE TABLE graphlode.capacity_allocations (
    engineer_id           TEXT PRIMARY KEY,
    external_system       TEXT NOT NULL CHECK (external_system ~ '^[a-z][a-z0-9_]{1,31}$'),
    external_engineer_ref TEXT NOT NULL,
    held_clearances       TEXT[] NOT NULL DEFAULT '{}',
    skill_tags            TEXT[] NOT NULL DEFAULT '{}',
    shift_minutes_free    INTEGER NOT NULL CHECK (shift_minutes_free >= 0),
    loaded_hourly_cost    NUMERIC(10,2) NOT NULL CHECK (loaded_hourly_cost > 0),
    allowed_tenant_ids    TEXT[],
    UNIQUE (external_system, external_engineer_ref)
);

-- 5. DOMAIN_ENTITIES (Unified bi-temporal + extensions.vector(1024) + AGE provenance anchor)
CREATE TABLE graphlode.domain_entities (
    entity_uid          UUID PRIMARY KEY DEFAULT pg_catalog.gen_random_uuid(),
    tenant_id           TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    external_system     TEXT CHECK (external_system IS NULL OR external_system ~ '^[a-z][a-z0-9_]{1,31}$'),
    external_entity_ref TEXT,
    entity_type         TEXT NOT NULL,
    schema_version      TEXT NOT NULL,
    canonical_payload   JSONB NOT NULL,
    valid_window        TSTZRANGE NOT NULL CHECK (NOT isempty(valid_window) AND lower(valid_window) IS NOT NULL),
    tx_recorded_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    tx_superseded_at    TIMESTAMPTZ,
    embedding           extensions.vector(1024),
    age_element_id      BIGINT,
    UNIQUE (tenant_id, entity_uid)
);

CREATE UNIQUE INDEX uq_domain_entities_ext_ref
    ON graphlode.domain_entities (tenant_id, external_system, entity_type, external_entity_ref)
    WHERE external_entity_ref IS NOT NULL AND tx_superseded_at IS NULL;

CREATE INDEX idx_domain_entities_window
    ON graphlode.domain_entities USING gist (tenant_id, entity_type, valid_window);

CREATE INDEX idx_domain_entities_embedding
    ON graphlode.domain_entities USING hnsw (embedding extensions.vector_cosine_ops)
    WHERE embedding IS NOT NULL AND tx_superseded_at IS NULL;

-- 6. CONSERVATION_LEDGER (Append-only per-tenant SHA-256 chain + realization_class + composite FKs)
CREATE TABLE graphlode.conservation_ledger (
    entry_id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tx_batch_id           UUID NOT NULL,
    tenant_id             TEXT NOT NULL REFERENCES graphlode.tenants(tenant_id),
    tenant_seq            BIGINT NOT NULL,
    event_id              UUID NOT NULL,
    agreement_id          UUID NOT NULL,
    engineer_id           TEXT NOT NULL REFERENCES graphlode.capacity_allocations(engineer_id),
    bucket                TEXT NOT NULL CHECK (bucket IN (
                              'ENGINEER_CAPACITY_SOURCE',
                              'COVERED_AYCE_DELIVERY',
                              'PREPAID_BLOCK_BURNDOWN',
                              'VARIATION_DRAFT_OR_APPROVED',
                              'QBR_GOODWILL_LEDGER'
                          )),
    realization_class     TEXT CHECK (realization_class IN (
                              'HARD_EXTERNAL_CASH',
                              'INTERCEPTED_SALARIED_HOURS',
                              'QBR_GOODWILL_MEMO'
                          )),
    debit_hours           NUMERIC(10,2) NOT NULL DEFAULT 0.0 CHECK (debit_hours >= 0),
    credit_hours          NUMERIC(10,2) NOT NULL DEFAULT 0.0 CHECK (credit_hours >= 0),
    economic_value        NUMERIC(14,2) NOT NULL DEFAULT 0.0 CHECK (economic_value >= 0),
    provenance_entity_uid UUID,
    prev_hash             CHAR(64) NOT NULL,
    row_hash              CHAR(64) NOT NULL,
    recorded_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, tenant_seq),
    CHECK ((debit_hours > 0 AND credit_hours = 0) OR (credit_hours > 0 AND debit_hours = 0)),
    CHECK (
        (bucket = 'QBR_GOODWILL_LEDGER' AND realization_class = 'QBR_GOODWILL_MEMO') OR
        (bucket = 'VARIATION_DRAFT_OR_APPROVED' AND realization_class IN ('HARD_EXTERNAL_CASH', 'INTERCEPTED_SALARIED_HOURS')) OR
        (bucket IN ('ENGINEER_CAPACITY_SOURCE', 'COVERED_AYCE_DELIVERY', 'PREPAID_BLOCK_BURNDOWN') AND realization_class IS NULL)
    ),
    FOREIGN KEY (tenant_id, event_id, agreement_id)
        REFERENCES graphlode.work_events(tenant_id, event_id, agreement_id),
    FOREIGN KEY (tenant_id, provenance_entity_uid)
        REFERENCES graphlode.domain_entities(tenant_id, entity_uid)
);

CREATE INDEX idx_ledger_tenant_batch
    ON graphlode.conservation_ledger (tenant_id, tx_batch_id);

CREATE INDEX idx_ledger_prepaid_burndown
    ON graphlode.conservation_ledger (tenant_id, agreement_id)
    WHERE bucket = 'PREPAID_BLOCK_BURNDOWN';

RESET ROLE;
