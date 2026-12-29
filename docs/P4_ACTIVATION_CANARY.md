# P4 activation observation

A prepared PostgreSQL database does not establish that the deployed app uses it.
Run `python tools/p4_activation_canary.py --expected-source <exact-40-character-source-SHA>`
from an approved control environment after deployment configuration is authorized.
The private inputs are `A11OY_P4_CANARY_TENANT` and `A11OY_P4_CANARY_TOKEN`.
Use a dedicated canary tenant credential. Do not put tokens in command-line arguments,
logs, committed fixtures, CI artifacts or this document. This tool does not discover
credentials, write Space secrets, apply migrations, restart apps, or modify assets.

The collector uses GET only on the fixed canonical HTTPS Space, in order:
`/api/build-info`, lifecycle `/ready`, authenticated `/assets`, build info again.
The initial reported revision and readiness are checked before the asset request.
Only the asset-list request receives a bearer. Redirects are refused, each request
has an eight-second timeout or the remaining observation budget, response bodies
are capped at 1 MiB, declared content lengths must be valid and complete, and the 30-second budget is checked between requests.
There are no retries. A stalled transport still requires the caller's process-level
timeout; the observation budget is not a hard operating-system deadline.

Exit 0 / `P4_ACTIVATION_OBSERVED` means the two reported source revisions match the
operator's exact source, the app reports current schema/checksums and configured
tenant auth, and the list response identifies the expected tenant. Extra documented
API fields are accepted. Literal booleans and exact migration inventories are
required; missing fields, duplicates, nonfinite JSON, malformed types, redirects,
HTTP errors, source movement and mismatched tenants fail closed. Reports contain
only fixed status/reason fields, never response bodies or private identifiers.

This is a read-only application-activation observation. It does not prove source
byte identity, bind all responses to one process, test a mutating lifecycle,
demonstrate tenant isolation against another tenant, validate a GPU lease, or confer
execution authority. Every report retains `production_ready: false`,
`execution_authority: false` and `same_process_binding: NOT_ESTABLISHED`.
Full production qualification still needs its existing signed execution, deployment
identity, tenant-isolation and rollback gates. The database-upgrade preflight remains
separate and unchanged.

## Research applied

- [Anthropic, Demystifying Evals](https://www.anthropic.com/research/demystifying-evals-for-ai-agents):
  grade the observable environment outcome with deterministic checks, rather than
  trusting an agent's completion message. Here, database preparation and API
  activation are tested as separate outcomes.
- [Google DeepMind, AlphaEvolve](https://deepmind.google/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/):
  combine candidate implementations with executable evaluation and feedback. This
  small adaptation makes no algorithm-discovery or benchmark-superiority claim.

Kimi supplied a grader draft; review removed strict whole-object key checks that
would reject real API metadata. Nemotron proposed malformed-input cases, but its
fenced output had the wrong function signature and invented reason names, so its
tests were rewritten against the owning source. Model output is advisory. The
hosted deterministic tests, not a model's verdict, determine regression results.
No model training or new resident worker is introduced.
