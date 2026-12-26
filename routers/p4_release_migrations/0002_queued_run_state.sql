-- P4 release lifecycle schema, version 0002.
-- A run request only queues a job. The asset must not report RUNNING until a
-- worker holding the current fence completes that job. Adds QUEUED to the
-- running_state domain. Additive: no DROP TABLE, no data delete.
-- SPDX-License-Identifier: Apache-2.0

ALTER TABLE p4_release.assets DROP CONSTRAINT IF EXISTS assets_running_state_check;
ALTER TABLE p4_release.assets ADD CONSTRAINT assets_running_state_check
    CHECK (running_state IN ('NOT_RUNNING','QUEUED','RUNNING','GPU_UNAVAILABLE','ROLLED_BACK','STOPPED'));

ALTER TABLE p4_release.jobs ADD COLUMN IF NOT EXISTS source_revision text;
