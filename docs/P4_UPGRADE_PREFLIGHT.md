# P4 upgrade from 0002 to 0003

The web process verifies the migration ledger on startup and before serving
lifecycle requests. It leaves schema changes to an explicit migration.
Follow [P4 database deployment](P4_DATABASE_DEPLOYMENT.md) for the separate
migration role, rehearsal and approval procedure.
Keep the new image disconnected from the live database during rehearsal.

1. Confirm the target primary and database identity with the database owner.
   Quiesce API writers, job workers and outbox workers. Record the recovery point and
   rehearse restoring it to a separate database.
2. Supply a dedicated read-only connection in `P4_PREFLIGHT_DSN` through
   the operator secret manager. Run `python -m tools.p4_upgrade_preflight`
   from the repository with psycopg installed. The tool prints aggregate
   counts and a decision for an existing 0002 source. It returns nonzero
   on an unavailable, filtered, unexpected or unresolved snapshot.
   The check compares version rows, column types and nullability, and required
   primary and unique keys. It does not certify all defaults, indexes, check
   constraints or permissions. Use a role with read access to the migration,
   jobs and outbox tables and visibility of all their rows.
3. Resolve any LEASED job with its current worker and fence before cutover.
   Reconcile every historical LEASED or FAILED event against the consumer's
   delivery record and original idempotency key. A legacy lease has no
   expiry. The new dispatcher cannot reclaim it. Never bulk replay events
   or mark delivery successful without evidence. Repeat the check while
   writers are still quiescent.
4. On an isolated copy, use the dedicated migration connection and run
   `python -m routers.release_lifecycle --migrate` twice. Confirm that only
   the first run applies the reviewed 0003 migration. Compare
   the original outbox rows, and verify the worker's idempotency behavior.
   A successful source check is a point-in-time observation. It does not
   authorize migration, prove payment, or qualify a model.
5. Keep writes stopped through cutover and verification. The 0002 application
   refuses 0003 with `SCHEMA_UNKNOWN_VERSION`. Before new writes, recovery
   requires the prior image and its matching restored database. After any
   new writes, preserve both histories, reconcile delivery evidence and
   use a reviewed forward repair or reconciled restore. Reverting only
   the binary leaves lifecycle requests unavailable.

Fresh database provisioning is outside the scope of this upgrade check.
The disposable CI runner exercises both the lifecycle and preflight fixtures
with `bash .github/scripts/test_p4_isolated.sh`.
