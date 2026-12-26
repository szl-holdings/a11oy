-- P4 release lifecycle schema, version 0001.
-- Lives in its own schema (p4_release) so it never touches the platform
-- Drizzle journal owned by the database lane (Qullqa) or the memory_covenant
-- tables. Additive only: CREATE ... IF NOT EXISTS, no DROP, no mass delete.
-- SPDX-License-Identifier: Apache-2.0

CREATE SCHEMA IF NOT EXISTS p4_release;

CREATE TABLE IF NOT EXISTS p4_release.schema_migrations (
    version text PRIMARY KEY,
    checksum_sha256 text NOT NULL CHECK (checksum_sha256 ~ '^[0-9a-f]{64}$'),
    applied_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS p4_release.tenant_quota (
    tenant_id text PRIMARY KEY CHECK (tenant_id <> ''),
    max_assets integer NOT NULL CHECK (max_assets >= 0),
    max_open_jobs integer NOT NULL CHECK (max_open_jobs >= 0),
    max_gpu_units integer NOT NULL CHECK (max_gpu_units >= 0),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS p4_release.assets (
    tenant_id text NOT NULL CHECK (tenant_id <> ''),
    asset_id text NOT NULL CHECK (asset_id <> ''),
    kind text NOT NULL CHECK (kind IN ('model','dataset','kernel','space','service','release')),
    source_revision text NOT NULL CHECK (source_revision <> ''),
    artifact_sha256 text NOT NULL CHECK (artifact_sha256 ~ '^[0-9a-f]{64}$'),
    published boolean NOT NULL DEFAULT false,
    published_revision text,
    published_sha256 text,
    running_state text NOT NULL DEFAULT 'NOT_RUNNING'
        CHECK (running_state IN ('NOT_RUNNING','RUNNING','GPU_UNAVAILABLE','ROLLED_BACK','STOPPED')),
    runtime_revision text,
    evaluated_state text NOT NULL DEFAULT 'NOT_EVALUATED'
        CHECK (evaluated_state IN ('NOT_EVALUATED','EVALUATED','FAILED')),
    evaluated_revision text,
    evaluated_sha256 text,
    evaluation_evidence_class text
        CHECK (evaluation_evidence_class IS NULL OR evaluation_evidence_class IN ('SYNTHETIC_FIXTURE','REAL_EVALUATION')),
    execution_authorized boolean NOT NULL DEFAULT false,
    authorization_revision text,
    authorization_key_id text,
    authorization_expires_at timestamptz,
    authorization_revoked boolean NOT NULL DEFAULT false,
    execution_proof_revision text,
    execution_proof_sha256 text,
    execution_evidence_class text
        CHECK (execution_evidence_class IS NULL OR execution_evidence_class IN ('SYNTHETIC_FIXTURE','REAL_EXECUTION')),
    verified boolean NOT NULL DEFAULT false,
    verified_revision text,
    verified_sha256 text,
    rolled_back boolean NOT NULL DEFAULT false,
    rollback_from_revision text,
    rollback_to_revision text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, asset_id)
);

CREATE TABLE IF NOT EXISTS p4_release.idempotency (
    tenant_id text NOT NULL,
    idempotency_key text NOT NULL CHECK (idempotency_key <> ''),
    request_sha256 text NOT NULL CHECK (request_sha256 ~ '^[0-9a-f]{64}$'),
    response_status integer NOT NULL,
    response_json jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS p4_release.outbox (
    event_id text PRIMARY KEY,
    tenant_id text NOT NULL CHECK (tenant_id <> ''),
    asset_id text NOT NULL,
    event_type text NOT NULL,
    idempotency_key text NOT NULL,
    payload_json jsonb NOT NULL CHECK (jsonb_typeof(payload_json) = 'object'),
    status text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','LEASED','DONE','FAILED')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    lease_owner text,
    fence bigint NOT NULL DEFAULT 0 CHECK (fence >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, idempotency_key, event_type)
);

CREATE TABLE IF NOT EXISTS p4_release.jobs (
    job_id text PRIMARY KEY,
    tenant_id text NOT NULL CHECK (tenant_id <> ''),
    asset_id text NOT NULL,
    idempotency_key text NOT NULL,
    job_kind text NOT NULL CHECK (job_kind IN ('RUN','EVALUATE')),
    state text NOT NULL CHECK (state IN ('QUEUED','LEASED','COMPLETED','FAILED','GPU_UNAVAILABLE')),
    fence bigint NOT NULL DEFAULT 0 CHECK (fence >= 0),
    lease_owner text,
    gpu_units integer NOT NULL DEFAULT 0 CHECK (gpu_units >= 0),
    result_json jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, idempotency_key),
    FOREIGN KEY (tenant_id, asset_id) REFERENCES p4_release.assets (tenant_id, asset_id)
);

CREATE INDEX IF NOT EXISTS p4_jobs_tenant_state ON p4_release.jobs (tenant_id, state);
CREATE INDEX IF NOT EXISTS p4_outbox_status ON p4_release.outbox (status, created_at);
