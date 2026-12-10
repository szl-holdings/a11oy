<!-- SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173 -->

# Model provider and support-request observations

`docs/model-inference-support.json` is the source for the A11oy model catalog and
downstream card presentation. It records public Hub provider observations and
support discussions. The source lists **131 public model-namespace
repositories** after the 2026-11-15 reconciliation passes recorded below. The committed `docs/huggingface-ecosystem-manifest.json` held 74
at its 2026-11-06 observation. A local regeneration at 2026-11-10T11:13:26Z held
87, a second one at 2026-11-10T17:55:29Z held 88, and the committed regeneration
at 2026-11-11T15:08:20Z holds 90. All 16 additions are assessed here, and the
catalog ids then equaled the 90 model ids of that committed regeneration, so
`scripts/collect_model_inference_support.py --check` exits 0 against it. That
check is the refresh workflow's model coverage step only, not the whole
workflow. That namespace also contains kernels, software, adapters,
GGUF bundles, and NumPy artifacts; its count is not an LLM count. Entries from
the separate native-kernel namespace are not added to the model count. A listed
row is catalog coverage, not routing, qualification, promotion, or deployment
authority.

On 2026-11-07 the 33 repositories that were in the inventory and absent from
this file were assessed from their public revision file list and a provider-mapping
read. Each mapping response was HTTP 200 with an empty object, so those rows are
`NO_PROVIDER_MAPPING`. No support discussion was submitted for them.

On 2026-11-10 the 14 repositories that were in those regenerations and absent
from the committed inventory were assessed the same way. Each mapping response
was HTTP 200 with an empty object, so those rows are `NO_PROVIDER_MAPPING`.
`SZLHOLDINGS/a11oy-code-r1-candidate` and
`SZLHOLDINGS/hatun-24-doctrine-math-r1-candidate` list `adapter_config.json` and
`adapter_model.safetensors` and no `config.json` at their observed revisions, so
they are `adapter_bundle` rows.
`SZLHOLDINGS/szl-brain` returned HTTP 404 for `README.md` at its observed
revision. No support discussion was submitted for them. The
dated record is `docs/reviews/MODEL_INFERENCE_INVENTORY_GAP_2026-11-10.md`.

On 2026-11-11 the 2 repositories that were in the committed regeneration and
absent from this file were assessed the same way. Each mapping response was
HTTP 200 with an empty object, so those rows are `NO_PROVIDER_MAPPING`.
`SZLHOLDINGS/abstention-v2-candidate` shows training checkpoint directories with
`adapter_config.json` and `adapter_model.safetensors` and no root-level serving
bundle at its observed revision, so it is an `adapter_bundle` row.
`SZLHOLDINGS/physics-master-v1-candidate` lists only `.gitattributes`, so it is
a `non_provider_artifact` row. Both returned HTTP 404 for `README.md` at their
revision root. No support discussion was submitted for them. The dated record is
`docs/reviews/MODEL_INFERENCE_INVENTORY_GAP_2026-11-11.md`.

On 2026-11-15 a source review reconciled this catalog with the committed
`docs/huggingface-ecosystem-manifest.json` regeneration, which holds 98 public
model-namespace repositories. 45 catalog ids whose repositories had been
retired from the Hub were removed after review; the verified submission
discussion 12788 for the retired
`SZLHOLDINGS/szl-receiptagent-qwen35-0.8b-v2-merged` is recorded as a prior
discussion with its proof fields set to null, and its full verified readback
evidence is preserved in the dated record. 5 newly measured repositories
(`SZLHOLDINGS/KILLINCHU-EYE`, `SZLHOLDINGS/chakana`, `SZLHOLDINGS/qantu`,
`SZLHOLDINGS/tinku`, `SZLHOLDINGS/waman`) were assessed from their public
revision file lists and a provider-mapping read; each mapping response was
HTTP 200 with an empty object, so those rows are `NO_PROVIDER_MAPPING`, and
each lists a README and a NumPy artifact bundle, so each is a
`numpy_model_bundle` row. No support discussion was submitted for them. The
catalog ids again equal the measured model ids, so
`scripts/collect_model_inference_support.py --check` exits 0 against it. The
dated record is
`docs/reviews/MODEL_INFERENCE_INVENTORY_GAP_2026-11-15.md`.

On 2026-11-15 a later same-day pass extended the measured catalog to the
121 ids of the committed manifest. 16 further repositories were read
anonymously at their public revisions (15 `adapter_bundle` and 1
`non_provider_artifact`; two checkpoint trees publish no `README.md`), and
7 rows that the first pass had removed as absent from the then-measured
inventory were restored with fresh measured observations because the
regenerated manifest re-included them at new revisions. Every read
returned an empty inference-provider mapping at the revision recorded in
the committed manifest, so no row gained inference admission, exclusion,
routing, or deployment authority. The dated record for this extension is
the same `docs/reviews/MODEL_INFERENCE_INVENTORY_GAP_2026-11-15.md`,
extended in place with rows D06-D21, restored rows D22-D28, and their
decisions.

On 2026-11-28 a source review reconciled this catalog with the committed
`docs/huggingface-ecosystem-manifest.json` refresh holding 72 public
model-namespace repositories. 35 newly measured repositories were assessed
from their public revision file lists and a provider-mapping read; each
mapping response was HTTP 200 with an empty object, so those rows are
`NO_PROVIDER_MAPPING`. 3 repositories retired from the Hub
(`SZLHOLDINGS/SZL-Forge-1.5B-ReceiptAgent`, `SZLHOLDINGS/SZL-Khipu-1.5B`,
`SZLHOLDINGS/brain-navigator-r2`) were removed after review; the verified
submissions 12781 (SZL-Khipu-1.5B) and 12782 (brain-navigator-r2) are
recorded as prior discussions with their proof fields set to null, and their
full verified readback evidence is preserved in the dated record. 4
repositories that re-entered the public namespace
(`SZLHOLDINGS/a11oy-v19-substrate`, `SZLHOLDINGS/szl-governed-norm`,
`SZLHOLDINGS/szl-nemo`, `SZLHOLDINGS/szl-receiptagent-qwen35-0.8b-v2-merged`)
restored their prior discussions (10649, 10652, 11021, 12788) in-row. The
catalog ids again equal the measured model ids, so
`scripts/collect_model_inference_support.py --check` exits 0. The dated
record is `docs/reviews/MODEL_INFERENCE_INVENTORY_GAP_2026-11-28.md`.

On 2026-11-28 (evening) a follow-up source review reconciled this catalog
with the refreshed `docs/huggingface-ecosystem-manifest.json` holding 73
public model-namespace repositories. One newly measured repository,
`SZLHOLDINGS/SZL-Qwen2.5-7B-Instruct-GGUF` (the exact-pinned keyless
reviewer package of the szl-ouroboros continuous frontier review; a
server-side republish of `Qwen/Qwen2.5-7B-Instruct` quantized to Q4_K_M),
was assessed from its public revision file list and a provider-mapping
read. The mapping response was HTTP 200 with an empty
`inferenceProviderMapping` object, so the row is `NO_PROVIDER_MAPPING` with
artifact class `gguf_bundle`. No repository was removed; the 6 unmatched
prior discussions and every in-row verified submission and prior
discussion from the earlier review are unchanged. The catalog ids again
equal the measured model ids, so
`scripts/collect_model_inference_support.py --check` exits 0. The dated
record is `docs/reviews/MODEL_INFERENCE_INVENTORY_REFRESH_2026-11-28-evening.md`.

## Evidence boundaries

Each exact, case-sensitive model ID has three independent records:

| Record | Meaning | Evidence |
|---|---|---|
| `assessment` | Artifact class and a bounded qualification/compatibility note from a dated review | Exact Hub revision and immutable model-card URL |
| `inference` | Providers reported by the public Hub mapping at the observation time | Exact API URL, Hub revision, observation date, normalized capture digest |
| `support` | Actual verified submissions or prior observed discussions | Discussion URL/number, author, recorded status, and readback proof where available |

`REQUESTED` means a submission was read back. It does not establish provider
acceptance, listing, a successful model load, serving, or model qualification.
`NO_RECORDED_REQUEST` means this source contains no matching request; it is not a
claim that nobody has ever requested the model. A prior discussion does not gain
an inferred model revision, submission date, or body digest. The historical
`SZLHOLDINGS/SZL-Khipu-1.5B-BrainNavigator` discussion remains in
`unmatched_prior_requests`; it is not silently mapped to `brain-navigator-r2`.

Provider mapping uses the documented
[Hugging Face Hub API](https://huggingface.co/docs/inference-providers/hub-api).
`NO_PROVIDER_MAPPING` requires an actual empty mapping object. A missing, null,
malformed, failed, or oversized response becomes `UNAVAILABLE`. A populated
mapping is `PROVIDER_MAPPING_REPORTED`, retaining each provider's reported
`live` or `staging` status. These labels describe Hub metadata. They are not
A11oy routing admission or a local model execution receipt.

The capture digest hashes canonical UTF-8 JSON containing `id`, `sha`, and the
normalized `inferenceProviderMapping` fields. It is explicitly labelled
`NORMALIZED_PUBLIC_API_FIELDS_NOT_INDEPENDENT_ATTESTATION`; it does not claim to
hash original HTTP wire bytes or provide an independent signature.

The source binds its exact model-ID set with `inventory_source.model_ids_sha256`:
SHA-256 of canonical JSON for the sorted, case-sensitive ID array. Both this
digest and exact coverage against the canonical inventory are checked. Each
provider observation and assessment has its own Hub revision; an unrelated
Space/dataset metadata refresh cannot overwrite those revisions.

## Product reads

The same source is available at:

- `GET /api/a11oy/v1/models/inference-support`
- `GET /v1/models/inference-support`
- Matching records under `inference_support` in the existing model estate and
  Series A catalog responses.

The dedicated endpoint reads committed files only, returns `Cache-Control:
no-store`, and never calls a provider, loads a model, writes an index, or signs.
A missing or malformed source or inventory returns JSON HTTP 503 with
`UNAVAILABLE` and a specific reason. An exact inventory-membership mismatch
returns JSON HTTP 403 with `BLOCKED`, reason
`INVENTORY_COVERAGE_REVIEW_REQUIRED`, `admission` `DENIED`, and no model rows.
That hold does not add the missing IDs. Provider
observations older than **24 hours**, or from a clock more than five minutes in
the future, become unavailable in the runtime projection. Previous reported
providers remain separately labelled as historical observations. Requests and
immutable assessment notes are retained; they do not become current serving
evidence. The file schema describes committed source, while the API also adds
derived freshness, summaries, and `runtime_qualification` metadata.

Routing, qualification, promotion, and deployment authority are always false in
this catalog. Existing model release manifests, signed-evidence requirements,
fabrication controls, and the admit contract remain authoritative. A metadata
refresh does not qualify a held-out failure or make a research artifact
promotable.

## Validate and refresh source

Validate the committed data and exact inventory coverage offline:

```bash
python -B scripts/collect_model_inference_support.py --check
python -m pytest -q tests/test_model_inference_support.py
```

Prepare current public mapping observations as a reviewable candidate:

```bash
python -B scripts/collect_model_inference_support.py --refresh \
  --output /tmp/model-inference-support.candidate.json
```

The collector uses anonymous metadata GETs, rejects redirects, has an eight-second
timeout and a 256 KiB response limit, and makes at most four concurrent requests.
Failed reads replace availability with an explicit unavailable observation; no
last-good provider is carried forward as current. Existing request evidence and
assessment notes are preserved byte-for-byte as JSON values. Changes to the
inventory's model-ID set require source review before refresh can continue.

The public-inventory maintenance workflow runs the same offline check against its
generated candidate before committing its six allowlisted inventory projections.
The drift review-branch preparer validates the existing support source against the
candidate before writing the inventory or creating Git objects. Model-ID membership
changes require source review. Adding an entry requires a dated assessment and a
real provider observation or failed lookup; neither path generates assessments or
submits support requests.
Advancing the document's generation time leaves each older observation's timestamp
and 24-hour expiry intact.

Review the candidate, update the canonical JSON through a normal PR, and run the
offline check. The canonical Space publisher remains the only automatic Space
writer. This collector creates no provider endpoint, submits no discussion,
changes no credentials, and performs no inference. There is no automatic
source-refresh claim: unreviewed candidate files do not become deployed status.

Structural validation is specified by
`docs/model-inference-support.schema.json`. `a11oy_model_support.validate_document`
also checks cross-field identities, capture digests, ordering, exact inventory
coverage, source URLs, and timestamp relationships. The module belongs to the
`services` taxonomy and is explicitly included in the runtime Docker image.

On 2026-11-15 an inventory-refresh preparation pass extended the measured
catalog to the 131 ids of the regenerated manifest. 10 further repositories
were read anonymously at their public revisions (5 `adapter_bundle` and 5
`standalone_weight_bundle`); every provider-mapping read returned HTTP 200
with an empty object, so each row is `NO_PROVIDER_MAPPING`. The regenerated
manifest re-observed `SZLHOLDINGS/szl-receiptagent-qwen35-0.8b-v2-merged` as
public, so its recorded prior discussion 12788 moved from the unmatched
prior-discussion list into the model row itself with its evidence preserved
verbatim; the model rows now carry 5 recorded prior discussions. No support
discussion was submitted for the 10 additions. No row gains admission,
exclusion, routing, or deployment authority from this extension. The dated
record is the same `docs/reviews/MODEL_INFERENCE_INVENTORY_GAP_2026-11-15.md`,
extended in place.

On 2026-12-09 the 46 repositories that were in the reviewed public-inventory
regeneration and absent from this file were assessed the same way: a public
revision file list and one anonymous provider-mapping read per repository.
Each mapping response was HTTP 200 with an empty object, so those rows are
`NO_PROVIDER_MAPPING` unless stated otherwise in the dated record. No support
discussion was submitted for them. The dated record is
`docs/reviews/MODEL_INFERENCE_INVENTORY_GAP_2026-12-09.md`.
