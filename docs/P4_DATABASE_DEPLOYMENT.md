<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

P4 uses a dedicated PostgreSQL database and the `p4_release` schema. It does not share the platform Drizzle journal or adopt platform/lyte application tables.

The web process only verifies migration versions and file checksums, in a read-only transaction. Startup, schema/readiness GETs, and request admission never create schema objects or repair the migration ledger. A missing schema returns `SCHEMA_MISSING`; pending versions, unknown versions, and checksum drift stay blocked.

Apply known migrations as a separate operation, against a direct TLS connection, after rehearsal on an isolated branch. Inject the migration DSN through the secret manager as `A11OY_P4_MIGRATION_DATABASE_URL`, then run:

```sh
python -m routers.release_lifecycle --migrate
```

The explicit migrator applies pending versions only after an intact, checksum-matching prefix. It refuses unknown versions, changed checksums, and gaps followed by later versions. A missing tail is indistinguishable from a normal pending upgrade: reconcile ledger damage against the retained database branch before authorizing an upgrade. Runtime reads never apply even a valid pending upgrade.

The command does not fall back to `A11OY_P4_DATABASE_URL`. It serializes all migration DDL and ledger changes with a transaction-scoped advisory lock. Lock waits default to 30 seconds and each migration statement to 120 seconds; deliberate overrides use `--lock-timeout-ms` and `--statement-timeout-ms`, both strictly positive. Timeout/cancellation rolls back the transaction, including its DDL and ledger records. The application runtime does not need the migration credential.

Use a separate runtime login with CONNECT to the P4 database, USAGE on `p4_release`, SELECT on its tables including `schema_migrations`, DML on application tables, and required sequence privileges. It must have no database CREATE, role administration, schema ownership, or INSERT/UPDATE/DELETE authority on the migration ledger. Store its DSN as `A11OY_P4_DATABASE_URL`. Configure `A11OY_P4_TENANT_TOKENS` privately; never place tokens or connection strings in source, reports, or frontend configuration.

Deploy a compatible source before giving the running app access to a migrated database. An older app expecting fewer versions intentionally rejects the newer ledger. Reverting application source does not authorize removing migrations or data. Keep the pre-change database branch/restore point, preserve evidence, and plan a compatible application rollback before any production migration.

After migration and deployment, verify `/api/a11oy/v1/release-lifecycle/schema` and `/api/a11oy/v1/release-lifecycle/ready`, tenant separation, and a non-GPU lifecycle canary. Schema readiness is only database readiness. GPU routing, the scheduled outbox worker and acknowledged sink, independently provisioned custodian/runtime trust anchors, source identity, and real execution evidence remain separate requirements. Test-mode keys and synthetic exports do not establish production execution authority.
