# Offline v26 claim viewer

Open `index.html` from this directory with `review.js` alongside it. Select
the unmodified `claims.json` produced by the
[pinned papers builder](https://github.com/szl-holdings/szl-papers/blob/766f2baf15f3ec6b9182a3da8cf86b9686817b81/scripts/build_claim_review.py).
The filter applies to the original manuscript verdicts. Expand a result to
inspect the proposed scope and the axioms named for each Lean declaration.

The viewer checks SHA-256 over the original bytes before parsing. Reformatting
or changing line endings will fail the check. It then checks the draft status,
source pins, eight formula IDs, 24 declarations and allowed dependencies.
A new review requires a separately reviewed pin. Keep the viewer itself in
a trusted checkout. A matching digest establishes file identity only.

The browser must support Web Crypto for local files. No server, fetch,
storage, route, runtime configuration or package install is needed. The
viewer does not execute Lean, sign evidence or authorize release.

To exercise the importer and negative cases against the original artifact
with Node 18 or newer, run from the checkout root

```sh
node examples/claim-review/test.cjs /path/to/claims.json
```
