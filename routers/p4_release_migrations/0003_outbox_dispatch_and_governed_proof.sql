-- P4 release lifecycle schema, version 0003.
-- 1. Outbox dispatcher: lease expiry, retry schedule, dispatch receipt and
--    terminal states. DISPATCHED is success; DEAD_LETTER is exhausted retries.
-- 2. Governed execution proof: the verified governed export digest and key id
--    recorded with a REAL_EXECUTION proof. NULL means no governed proof.
-- Additive: no DROP TABLE, no data delete.
-- SPDX-License-Identifier: Apache-2.0

ALTER TABLE p4_release.outbox DROP CONSTRAINT IF EXISTS outbox_status_check;
ALTER TABLE p4_release.outbox ADD CONSTRAINT outbox_status_check
    CHECK (status IN ('PENDING','LEASED','DONE','FAILED','DISPATCHED','DEAD_LETTER'));
ALTER TABLE p4_release.outbox ADD COLUMN IF NOT EXISTS lease_expires_at timestamptz;
ALTER TABLE p4_release.outbox ADD COLUMN IF NOT EXISTS next_attempt_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE p4_release.outbox ADD COLUMN IF NOT EXISTS dispatched_at timestamptz;
ALTER TABLE p4_release.outbox ADD COLUMN IF NOT EXISTS dispatch_receipt text;
ALTER TABLE p4_release.outbox ADD COLUMN IF NOT EXISTS last_error text;

ALTER TABLE p4_release.assets ADD COLUMN IF NOT EXISTS governed_export_sha256 text
    CHECK (governed_export_sha256 IS NULL OR governed_export_sha256 ~ '^[0-9a-f]{64}$');
ALTER TABLE p4_release.assets ADD COLUMN IF NOT EXISTS governed_export_key_id text;
ALTER TABLE p4_release.assets ADD COLUMN IF NOT EXISTS governed_export_json jsonb;
