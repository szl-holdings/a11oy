# P4 tenant authentication readiness

The public lifecycle readiness route requires both a verified P4 database schema and at least one usable configured tenant bearer mapping. A healthy schema alone does not make tenant routes usable.

The schema route continues to report schema status independently. Readiness reports auth state as TENANT_AUTH_CONFIGURED or TENANT_AUTH_UNCONFIGURED without token values, tenant identifiers or counts. Readiness responses use Cache-Control: no-store, private and re-read configuration for each request.

The token-map parser preserves usable bearer mappings. It filters empty or wrongly typed entries as before and additionally filters keys with whitespace at either edge, non-ASCII characters or non-printable controls. Those keys cannot reliably pass the existing bearer-strip and ASCII compare_digest path. Invalid keys cannot prevent a valid mapping later in the same object from authenticating. Valid Unicode tenant values remain supported; tenant values containing NUL or unpaired surrogates are filtered because PostgreSQL UTF8 text cannot represent them. Malformed JSON, excessive nesting and decoder value errors all leave authentication unconfigured. Incoming non-ASCII or non-printable bearer values are rejected with HTTP 401 before whitespace normalization or comparison, so malformed request headers cannot turn a configured service into an internal error.

A configured map is not an assessment of credential strength and does not prove GPU availability, execution authorization, model quality, scientific validity or revenue. Those observations remain separate. This patch does not provision a database, run a migration, install credentials or change production configuration.

Regression coverage uses the existing disposable PostgreSQL client fixture: unusable configuration, positive mixed-map authentication, runtime configuration removal, schema failure, no identifier leakage and private cache headers.
