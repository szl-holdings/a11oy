# Advisory coding review with Kimi and Nemotron

The operator can call `coding_review_sync` from the repository root in an
existing Python environment. The configured Ollama endpoint must serve
`kimi-k3.1-pro:cloud` and the selected reviewer. The default reviewer is
`nemotron-3.5-super:cloud`. Both calls can incur
cloud usage. The operator supplies `A11OY_OLLAMA_URL`, or `OLLAMA_API_KEY`
to call `https://ollama.com` directly, and explicitly opts in with
`A11OY_OLLAMA_ALLOW_CLOUD=1` either way. Use a task already cleared for that
provider. The classifier can miss confidential material.

```python
from szl_second_reader import coding_review_sync, replay_coding_review

review = coding_review_sync(
    "Write a Python median function and test even, odd and empty inputs.",
    declared="PUBLIC",
)
print(review["stage"], review["status"])
if review["proposal"] is not None:
    print("Draft ready for independent tests and review")
```

This is a single operator call. Kimi gets at most 2,048 generated tokens.
Cloud Nemotron gets at most 4,096. The helper requests [Ollama's direct response
mode](https://docs.ollama.com/api/chat) with `think=false` on both calls.
A truncated response still fails the review. The composed review prompt
must fit 4,096 characters. Oversized proposals, missing reviewers, conflicting
JSON reports and explicit reader error or refusal fields yield no proposal. The helper does not run the code,
retry, open a route or authorize publication. Public fan-out remains blocked.

## Overlap and time limits

One process admits one coding pair at a time across all reviewer choices.
An overlapping request receives `UNAVAILABLE` with `CODING_PAIR_BUSY` before
either provider call. The helper makes no automatic retry. One monotonic
120-second deadline covers setup, Kimi and Nemotron. If Kimi and the gates
take 90 seconds, the reviewer has at most 30 seconds left. The helper
withholds a late draft or review with `CODING_PAIR_DEADLINE` and retains
any complete usage pairs it already observed. Cancelling the task releases
the local slot. A timeout cannot establish that a provider stopped work.

The slot belongs to this Python process. Separate shells, replicas and
generic second-reader calls can run independently. The deadline bounds
provider waits and acceptance of replies. Synchronous checks and cleanup can
still take time. Neither limit enforces a spending cap. Leave cloud access
off for a zero-spend run and use the offline tests or replay below.

```sh
python -m pytest -q tests/test_second_reader.py -k 'pair or coding or ultra'
```

The tests inject synthetic voters and mock transports. They verify
admission, replay and overlap without a live generation. They provide no
model quality or production serving evidence.

The design applies [Google SRE guidance on overload](https://sre.google/sre-book/handling-overload/)
and [AWS guidance on timeouts and retries](https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/).
The two stages still use the existing weighted geometric mean and trust ceiling.

The coding helper checks both registry identities and their exact model
IDs before dispatch. The replay must identify Kimi as proposer and Nemotron as
reader. A swapped pair cannot release a draft. The generic second-reader API
continues to accept other pairs.

The runtime image includes the helper and its scoring module for an operator
shell in `/app`. Importing these files makes no request. The operator must
provide a reachable endpoint or separately configured provider access. A
deployment does not automatically inherit a workstation's Ollama connection.

## Kimi with CPU Nemotron

An operator running on the Ollama host can explicitly choose the local
`szl-nemotron-manual:cpu` reviewer. Kimi Pro still uses one cloud call.
Use only a public task cleared for cloud processing. The task and combined
review prompt must both pass the existing PUBLIC checks. The endpoint must
be the existing loopback Ollama at `http://127.0.0.1:11434` and the cloud
opt-in above is required. The helper does not install models or start servers.

```python
from szl_second_reader import CPU_READER_ID, coding_review_sync

review = coding_review_sync(
    "Write Python valid_timeout(x) for built-in ints and floats in (0, 240]. "
    "Reject bool, NaN and infinities. Include boundary tests.",
    declared="PUBLIC", reader_id=CPU_READER_ID,
    max_proposal_chars=900,
)
print(review["status"], review["reason"])
```

The loopback inventory must contain one matching local tag before a proposal
is requested. No API-key fallback or remote reviewer is selected. A missing
or unavailable tag yields `CPU_READER_UNAVAILABLE`. Inventory is a name
check and cannot attest weights, host identity or execution hardware.
The CPU mode requests zero GPU layers, four threads, 4096 context tokens and
at most 256 generated tokens with a four-score JSON schema. The composed
prompt has an additional 3328-byte cap to leave room for the template and
output. The byte cap is a conservative filter, not a tokenizer measurement.
The existing parser validates the returned text independently. Use the same
`reader_id`, original task and size limit when calling `replay_coding_review`.

This option participates in the same process-wide slot and 120-second
deadline as Super and Ultra. The inventory check takes at most five seconds
of that budget. See [Ray Serve's overload guidance](https://docs.ray.io/en/latest/serve/production-guide/best-practices.html)
and [Ollama's guidance on local structured outputs](https://docs.ollama.com/capabilities/structured-outputs).

## Explicit Ultra review

For public tasks approved for both cloud models, select the Ultra reader by
its exact ID. The helper never switches readers on error. This choice does
not register Ultra for public requests. The task and the combined review
prompt must both be classified PUBLIC. Keep private data out of the task.

```python
from szl_second_reader import ULTRA_READER_ID, coding_review_sync

review = coding_review_sync(
    "Write a Python function to count distinct strings, with two tests.",
    declared="PUBLIC",
    reader_id=ULTRA_READER_ID,
    max_proposal_chars=1200,
)
```

The optional inclusive limit is an integer from 1 through 4096. It counts
Unicode code points in the text returned by the proposer after the Ollama
adapter strips surrounding whitespace. Exceeding the limit stops before
the review request and returns `PROPOSAL_LIMIT_EXCEEDED`. The separate
4096-character bound on the complete review prompt still applies. Neither
check truncates the proposal. The limit is included in the proposal prompt
and therefore in its recorded digest. A score alone cannot establish that
a draft complied with a hard requirement.

Use the [EvalPlus approach](https://arxiv.org/abs/2305.01210) of adding
independent boundary cases beyond examples provided by the author. Review
and test the draft independently before using it. A second model can repeat
a mistake or supply incorrect assertions.

## When an Ollama request fails

The coding helpers report the failing stage. `proposer` identifies Kimi,
`reader` identifies the first review and `panel_reader` identifies the
second review. An HTTP failure can occur before the model receives a task.

| Reason | What to check |
| --- | --- |
| `OLLAMA_HTTP_401` | Check sign-in on the worker that serves the configured Ollama endpoint. |
| `OLLAMA_HTTP_403` | Confirm that the configured account has access to the requested model. |
| `OLLAMA_HTTP_429` | Check the request rate and remaining usage allowance before another review. |
| `OLLAMA_HTTP_503` | Check provider availability before requesting another review. |

The adapter derives each code from the HTTP status alone.
Unknown failures retain the existing generic reason. The helper records
no provider body, header, address or exception detail in the coding
receipt. It withholds the draft and keeps observed usage from earlier
stages. It never signs in, retries the request or switches providers.

## Provider usage

`review["usage"]` separates the proposer and reader. A successful text vote
reports the [Ollama chat counters](https://docs.ollama.com/api/chat)
`prompt_eval_count` and `eval_count` as `input_tokens` and `output_tokens`.
Both must be integers from 0 to 10,000,000, the bounds used by
`szl_spend_admission`. A missing, partial or malformed pair, a failed vote or
an uncalled role yields `None`. A failed request can still incur usage.
Never treat unknown counts as zero.

When at least one pair is known, the verdict payload includes the two roles'
usage. Counts do not affect the score, settle a charge or grant permission
to call either model. A valid text response can still be scored without
provider usage. An invalid score report can still consume tokens.

## Incomplete model replies

If a model response cannot be used, read `stage` for the failing role and
`reason` for the cause. A length stop yields `REPLY_TRUNCATED` even if no
answer text arrived. A normal stop with missing or blank content yields
`REPLY_EMPTY`. Malformed JSON, inconsistent message fields, invalid text
and unexpected stop markers yield `REPLY_INVALID`. Network failures without
an HTTP response and model identity checks retain their existing handling.

These outcomes are unavailable. No draft or score is released, no extra
request is sent, and a provider message cannot supply the diagnostic code.
The receipt binds the cause and the role. The pair and the optional panel
apply the same policy.

## What the score means

The four checks cover the task, correctness, boundaries and tests. Each has
weight one unless the caller supplies an ordered sequence of positive weights.
Rescale extremes to ordinary finite values. Boolean, subnormal, unordered and
unrepresentable weight inputs are rejected. A11oy caps scores at 0.97 and
uses the existing `szl_verify_nine.admit` rule. The unrounded geometric mean
must reach 0.80 and every score must be positive. A score that displays as
0.8000 can still fall below the threshold. The check scores are model opinions.
A proposal can contain errors even if the reader assigned full marks.

## Replay

For a scored `coding_review_sync` result, retain `review["score_token"]` for the
[JavaScript handoff](coding-score-transport.md) or `review["replay"]` in
Python. A token can carry a denial. An unscored or blocked review has
no token. A packing failure withholds the draft. Separately preserve
the matching Khipu receipt. Obtain its payload digest from the retained
receipt for the same namespace, organ and sequence. Never accept an expected
digest supplied by the record under test. The in-process DAG does not survive
a restart. A digest comparison alone establishes neither authorship nor truth.

```python
result = replay_coding_review(
    saved_record, payload_digest=retained_receipt["payload_digest"],
)
```

For a custom policy, supply the original weights and reader ID independently.
The default review uses Nemotron Super. An Ultra review requires
`reader_id=ULTRA_READER_ID`. For a bounded prompt, pass the original
`task` and `max_proposal_chars` to check the exact prompt. Pass `proposal`
to check the answer and its size. Omitted text is never verified by replay.
The generic `replay_decision` also accepts other model pairs.

The record binds the ordered IDs, check-text digest, effective weights, model
identifiers, post-cap scores, threshold, ceiling and decision. It omits task,
answer and rubric text. Treat custom identifiers as metadata and keep them
free of private information. A replay performs no network calls and emits no
new receipt. Older receipts without a record cannot be reconstructed from
their digest alone. Unscored outcomes set `replay` to `None`.

The lower-level `second_read` retains its existing diagnostic answer field.
Use the coding helper for draft selection. Reader parsing now accepts a
single JSON document with an optional initial reasoning block and code fence.
The hosted test job runs `tests/test_second_reader.py` with offline voters.

## Design references

- [Anthropic's evaluator workflow](https://www.anthropic.com/research/building-effective-agents)
  informed the separation of proposal and critique.
- [OpenAI's engineering account](https://openai.com/index/harness-engineering/)
  informed the use of machine-checkable regression tests.
- [Google DeepMind's AlphaEvolve](https://deepmind.google/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/)
  illustrates independent evaluation of generated programs.
- [Ollama structured output support](https://docs.ollama.com/capabilities/structured-outputs)
  motivates validating the reader response in application code.

## Optional two-reviewer mode for one draft

Use `coding_panel_sync` only with a task cleared for all three cloud models.
This separate operator call sends one Kimi draft to Nemotron 3 Ultra and
Nemotron 3.5 Super in sequence. The reviewers get identical messages and
neither sees the other's score. They may still make correlated errors.
Both reviewers score even if Ultra returns a valid low score. An unscored
first review stops the operation. A failed or missing second review cannot
release a draft. All three calls share the same process-local slot and 120-second deadline.
Before requesting a proposal, the panel checks all three registered identities
and voting methods locally. It looks up Super again after Ultra finishes.
These checks cannot establish provider sign-in, quota or live availability.
The maximum is one proposal and two reviews, each subject
to the existing cloud opt-in, text limits and token limits. Use a short
explicit proposal limit to leave room for the task and the rubric.

```python
from szl_second_reader import coding_panel_sync, replay_coding_panel

task = "Return the minima of two tuples of four floats and test the result."
policy = dict(task=task, max_proposal_chars=1200)
panel = coding_panel_sync(declared="PUBLIC", **policy)
if panel["replay"] is not None:
    # Retain this digest separately from the record for later offline checks.
    digest = panel["receipt"]["payload_digest"]
    check = replay_coding_panel(panel["replay"], payload_digest=digest,
                                proposal=panel["proposal"], **policy)
    print(check["status"], check["alone"], check["lower"])
```

For each check take the lower of the two capped scores and apply the same
weighted geometric mean, positive minimum and unrounded 0.80 threshold.
A denial by either reader cannot be outvoted. Two individually passing
reviews may still disagree. For example, give one reader 0.55 for task and
the other 0.55 for correctness, with every other score 0.96. Equal weights
give two passing individual reviews and a failing joint review. The
`alone` field shows each decision with the other review omitted.

This is a sensitivity check on the scoring rule. It does not establish
model independence, accuracy, calibration, GPU service or execution authority.
The first receipt covers Kimi and Ultra. The panel receipt binds that
review, Super's scores, known usage and the combined decision. These are
unsigned consistency records. Keep the original task, weights, size limit
and digest for replay in Python. The single-review transport format is
not a panel format. Test the returned draft independently before using it.

The distinction between a readable signal and the effect of removing it
comes from [Zhang et al.](https://arxiv.org/abs/2611.15653). The idea of
testing predictions under changed conditions comes from
[DiscoverPhysics](https://arxiv.org/abs/2605.26087). Our intervention is on
the review scores, outside the models. [Zheng et al.](https://arxiv.org/abs/2306.05685)
motivate checking judge disagreement and keeping independent tests.
