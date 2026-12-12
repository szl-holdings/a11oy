# Research integration record, 2026-12-12

## Finding

The SZL estate already had separate surfaces for research admission, proof-to-
discovery experiment ranking, mechanistic-interpretability simulation, and
receipts. The missing join was an executable record tying intervention choice
to observed evidence, hypothesis revision, held-out evaluation, and the
distinction between decodability and causal use.

The live GitHub repository search enumerated 254 SZL Holdings repositories, with
220 active and 34 archived. A direct connected-repository listing exposed 100.
The broader search index was used for the estate census because it included
additional current repositories such as szl-forge-lab, szl-scientific-ml-
curriculum, szl-research-council, and scientific-evidence-gate.

## Executed change

The a11oy council kernel now contains the
a11oy_council.scientific_discovery module.

It provides:

1. A bounded experiment record with intervention and observation digests.
2. Hypothesis revisions bound to experiment digests.
3. A close operation that stays blocked until held-out prediction and
   explanation scores are present.
4. Causal labels that separate DECODE_ONLY from
   CAUSAL_WITH_WEAK_DECODABILITY.
5. Hash-chain ledger entries for the records.

This is a contract and evidence layer. It does not run model inference,
download datasets, modify credentials, authorize tools, or promote a release.

## Estate mapping

- a11oy is the integration point because its Research Foundry already
  quarantines external research and its council kernel owns hash-chain
  evidence.
- a11oy already contains proof-to-discovery EVSI ranking and evidence-discovery
  projections. This change adds the missing causal and held-out evidence join
  instead of replacing those existing surfaces.
- killinchu and the a11oy interpretability surfaces can emit intervention and
  held-out digests into this contract.
- szl-frontier can attach the resulting evaluation digest to an admitted
  research or runtime candidate.
- szl-nemo remains the independent witness. Its proposal-only and fail-closed
  posture is preserved.
- szl-papers remains the publication and provenance index. No paper identity or
  result is assigned to SZL by this change.

## Boundaries

No SZL result is claimed from the cited papers. The proposed contract is ready
for a future remote GPU experiment, where the model, dataset, split, seed,
intervention protocol, and output artifacts must be pinned before a result is
labeled measured.
