-- P4 release lifecycle schema, version 0004.
-- Durable single-use consumption of (tenant_id, run_nonce) for governed
-- execution proofs. A second insert of the same pair is a replay.
-- Additive: no DROP TABLE, no data delete.
-- SPDX-License-Identifier: Apache-2.0

CREATE TABLE IF NOT EXISTS p4_release.governed_run_nonces (
    tenant_id text NOT NULL CHECK (tenant_id <> ''),
    run_nonce text NOT NULL CHECK (run_nonce ~ '^[0-9a-f]{64}$'),
    asset_id text NOT NULL CHECK (asset_id <> ''),
    export_sha256 text NOT NULL CHECK (export_sha256 ~ '^[0-9a-f]{64}$'),
    consumed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, run_nonce)
);
