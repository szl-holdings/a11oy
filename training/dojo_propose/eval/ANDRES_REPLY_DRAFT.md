<!--
SPDX-License-Identifier: Apache-2.0
(c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
-->

# DRAFT — NOT SENT

Hi Andrés,

Thank you for the careful reading and for putting the proposed clause in writing. We are still working through the receipts, trainer code, artifact identities, and evaluation design, so this is an interim response rather than the final audit.

Here is what I can confirm now:

- I have not located a pre-registration covering R7–R9 as a three-seed analysis or specifying best-checkpoint selection. The material found so far concerns LAP130/R1 or a generic 0.80 mean-R² gate. Unless a qualifying document is produced, I will not describe 0.9002 as pre-registered.
- The 0.9002 figure is the arithmetic mean of the three component receipts: R7 0.8799, R8 0.9115, and R9 0.9092. There is no single consolidated three-seed receipt carrying that average. The final-step mean is 0.7683, and only R8 finished above 0.80.
- The file named R10 is byte-identical to the earlier LAP130 R6 FAIL receipt. It is not a new R10 result, and its labeling needs correction.
- In the separate adapter work, the runs have completed 543/543 steps and saved adapters. The full base/adapter has not been loaded and scored on the proposed evaluation. The supported claim is therefore that a run completed, not that a model learned.

Work still underway includes completing the base and shard identity checks, the real adapter load, runtime quantization evidence, base and teacher baselines on identical items, contamination checks, and reconciliation of the full trajectories and receipt claims. I am not claiming v2 learning, second-hardware reproduction, or a clean held-out set without the supporting artifacts.

For the next evaluation, I am preparing a proposed package with 50 source-grounded items, balanced between ANSWER and ABSTAIN; a proposed balanced-accuracy pass mark of 0.80 with at least 0.70 recall in each class; base, teacher GGUF, and candidate arms on identical items; and fixed always-answer and always-abstain controls that must both fail. I will send you the one-page protocol addendum for approval **before any run**, including the exact pass mark, n, scoring rule, and artifact hashes. I will not treat my own proposed threshold as pre-registered.

Your point about reporting a selected maximum with its selection rule, complete trajectory, and final value is well taken. I will apply that rule to the R7–R9 review and will not present a selected point outside the published trajectory as a verified result.

I will send the complete evidence links and any further corrections when this review is finished. I did not want to leave your message unanswered while the work is still underway.

Best,
Stephen
