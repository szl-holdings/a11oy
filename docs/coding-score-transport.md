# Move a coding review score through JavaScript

An operator can carry a scored replay through a JSON store without letting the
store rewrite the numbers in the Khipu payload. For instance, JavaScript reads
`1.0` and writes `1`. The numeric values compare equal, but the Python receipt
digest changes. Pack on the emitting side **before** any such conversion.

## Operator procedure

In the repository Python environment, keep the matching receipt separately.
Retain its namespace, organ and sequence. Exclude prompts and generated code
from the record. For a scored result from the [operator workflow](ollama-coding-review.md),
run the following locally.

```python
from tools.coding_score_transport import pack_score

token = pack_score(review["replay"], payload_digest=review["receipt"]["payload_digest"])
```

Store the string as an opaque JSON value. On the receiving Python side, look
up the expected digest independently. Use the returned dictionary as the
original replay input to the operator's scoring and policy checks.

```python
from tools.coding_score_transport import unpack_score

saved_record = unpack_score(token, payload_digest=retained_receipt["payload_digest"])
```

A successful decode proves only consistency with that digest. A rejected
proposal can round-trip too. Always replay the score, check the original
ordered models and weights, and independently test any draft. The string
provides no confidentiality, authentication, execution rights or approval.
Never take a digest provided alongside an untrusted token as authoritative.
If the input has already lost precision or its receipt is unavailable, stop
and recover the original record. Do not guess at a repair.

## Format and checks

The transport carries the Python Khipu serialization of a
`second-reader-score/v1` record as padded standard Base64. The limit is
65,536 decoded bytes. Unknown fields, invalid counts, duplicate keys,
nonfinite numbers and alternative encodings fail closed. This tool uses
the existing digest function and leaves receipt and scoring rules unchanged.

Run `python -m pytest -q tests/test_coding_score_transport.py`. Install Node.js
for the cross-runtime test. The remaining cases use Python only.

[RFC 8785 section 1](https://www.rfc-editor.org/rfc/rfc8785#section-1) explains
the representation problem. The [DSSE envelope](https://github.com/dsse-lf/dsse/blob/master/envelope.md)
inspired transporting opaque payload bytes. This format implements neither a
DSSE signature nor a change to the existing serialization.
