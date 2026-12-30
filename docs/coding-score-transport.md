# Move a coding review score through JavaScript

An operator can carry a scored replay through a JSON store without letting the
store rewrite the numbers in the Khipu payload. For instance, JavaScript reads
`1.0` and writes `1`. The numeric values compare equal, but the Python receipt
digest changes. Pack on the emitting side **before** any such conversion.

## Operator procedure

Use the single-review procedure for `coding_review_sync`. For Ultra and Super
together, follow the two-reviewer panel procedure below.

Keep the matching receipt separately.
Retain its namespace, organ and sequence. Exclude prompts and generated code
from the record. For a scored result from the [operator workflow](ollama-coding-review.md),
run the following locally.

```python
token = review["score_token"]
if token is None:
    raise ValueError("no scored review available")
```

Store the string as an opaque JSON value. On the receiving Python side, look
up the expected digest independently. Call `replay_packed_review` with the
original task and the exact proposal from the coding helper. For a denied
result pass `proposal=None`.
The helper withholds denied drafts, so their text cannot be compared.

```python
from szl_second_reader import replay_packed_review

decision = replay_packed_review(
    token,
    payload_digest=retained_receipt["payload_digest"],
    task=original_task,
    proposal=original_proposal,
)
```

Supply the original `reader_id`, `weights` and `max_proposal_chars` if
the caller changed any defaults. Obtain them from the caller's policy.
A mismatched digest, role, task, proposal, limit or scoring policy raises
`ValueError`. Stop on any error. A valid denial returns `DENY`. An
`ADMITTED` score still requires independent review and tests. The function
returns the advisory decision without the code and makes no model calls.

Use `unpack_score` alone only to inspect representation and digest consistency.
The string provides no confidentiality, authentication, execution rights or approval.
Never take a digest provided alongside an untrusted token as authoritative.
If the input has already lost precision or its receipt is unavailable, stop
and recover the original record. Do not guess at a repair.

## Transfer a two-reviewer panel

For a scored `coding_panel_sync` result, keep the first and final receipts
separately from the JSON store. Supply the original task, proposal limit and
weights on both sides. An admitted result requires the original proposal. A
denial requires `None`. If either vote is unavailable, stop before transport.

```python
from szl_second_reader import replay_packed_panel

token = panel["score_token"]
if token is None:
    raise ValueError("no scored panel available")
# Pass only the opaque token through JSON. Rebuild inputs from trusted storage.

inputs = dict(
    payload_digest=panel_receipt["payload_digest"],
    first_digest=first_receipt["payload_digest"],
    task=original_task,
    proposal=panel["proposal"],
    max_proposal_chars=original_limit,
    weights=original_weights,
)
decision = replay_packed_panel(token, **inputs)
```

Use `replay_packed_panel` for the decision. The lower-level `unpack_panel`
only checks representation and receipt consistency.

The receiver checks the two retained payload digests, replays both reviews
and recomputes the minimum score for each criterion. Two individual passes
can produce a joint denial. A displayed rounded mean can also hide a denial.
Use the replayed status. The helper returns an advisory decision without any
proposal. It makes no voter call, writes no receipt and confers no authority.

## Format and checks

The transport carries the Python Khipu serialization of a
`second-reader-score/v1` or `szl.coding-panel/v1` record as padded standard Base64. The limit is
65,536 decoded bytes. Unknown fields, invalid counts, duplicate keys,
nonfinite numbers and alternative encodings fail closed. This tool uses
the existing digest function and leaves receipt and scoring rules unchanged.

Run `python -m pytest -q tests/test_coding_score_transport.py`. Install Node.js
for the cross-runtime test. The remaining cases use Python only.

[RFC 8785 section 1](https://www.rfc-editor.org/rfc/rfc8785#section-1) explains
the representation problem. The [DSSE envelope](https://github.com/dsse-lf/dsse/blob/master/envelope.md)
inspired transporting opaque payload bytes. This format implements neither a
DSSE signature nor a change to the existing serialization.
