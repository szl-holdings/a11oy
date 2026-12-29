# P1 authoritative queue snapshots

This contract is still pre-production. Passing offline fixtures does not enable a merge queue or establish production execution.

The snapshot hook reads GitHub's documented MergeQueueEntry fields (baseCommit, headCommit, pullRequest) through a GraphQL **query**. POST is the query transport; no GraphQL mutation or REST write is issued. REST evidence requests remain GET-only.

Commit subjects and PR-looking text never establish membership. Complete, bounded pagination must produce a unique provider-declared chain covering the event's exact base..head interval. Every current PR head must match the queued observation and be an ancestor of its queue build commit. Missing queues, incomplete pages, unbuilt or ambiguous group layouts, stale PR heads, and unprovable ancestry produce UNKNOWN/refusal.

After collecting reviews and exact-head checks, the hook re-reads PR bindings, reviews, check runs, and queue membership/target tip. Any change or provider failure clears the batch and leaves snapshot_confirmed false. The evaluator requires the literal boolean true and refuses recorded errors. Observations are not atomic forever; the result is an admission snapshot, not a durable promotion authorization. A publisher must independently revalidate its actual mutation boundary.

All approval and required-check gates remain. Merge-group runs still must not be cancelled. COMMENTED reviews remain informational. No merge queue, branch protection, HF visibility, deployed source, credentials, environment approval or production database is changed by this patch.

Provider layouts that cannot supply a unique chain are explicitly unsupported/UNKNOWN until independently exercised; never use commit-message fallback. The repository's merge queue was absent at the last audit. A real queue canary and independent review remain prerequisites for claiming operational merge-group admission.

References:
- https://docs.github.com/en/graphql/reference/pulls#mergequeueentry
- https://docs.github.com/en/graphql/reference/pulls#mergequeue

Verification includes two-page queue chains, missing/ambiguous/partial queues, changed target/PR heads, revoked reviews, pending replacement checks, and unbound PR ancestry, plus parent negative controls.
