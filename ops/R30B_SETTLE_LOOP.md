# r30b launcher: post-smoke settle loop

Reference copies of the r30b frontier lane launcher and its pacing watcher, with
the settle-loop fix that stopped the lane from rejecting its own GPU state.

These files live operationally at `/home/ubuntu/szl_estate_lane/r30b_run/` on the
Blackwell node. They are included here for review and provenance; nothing in this
directory executes as part of CI.

## The defect

`gates_ok()` requires `UTIL < 5` on the GPU. The launcher called it exactly once,
immediately after its own smoke run exited:

```
smoke rc=0
SMOKE_GREEN -> firing r30b run
gates free=89771 util=38 compete=0 sft=0
ABORT gates RED pre-rung
```

The 38% is the launcher's own smoke process still decaying in the utilization
sample it had just killed. Because the check was single-shot, every rung
fail-closed on a reading of its own making. Six consecutive rungs fired between
`20:02Z` and `20:22Z` on 2026-12-13 and aborted this way; no `train_r30b.log` was
produced by any of them. The first rung to fire did so only on an attempt where
the decay happened to already be below the threshold.

## The fix

Poll the gate every 5s for up to 90s and fire as soon as it is green:

```diff
-  gates_ok || { say "ABORT gates RED pre-rung"; exit 2; }
+  ok=0
+  for k in $(seq 1 18); do
+    if gates_ok; then ok=1; break; fi
+    sleep 5
+  done
+  [ "$ok" -eq 1 ] || { say "ABORT gates RED pre-rung"; exit 2; }
```

Fail-closed is preserved: the same abort message and `exit 2` apply if nothing
goes green inside the window. Every poll re-evaluates the full gate set, so the
loop cannot fire while another lane holds the card:

| gate | requirement |
|---|---|
| `FREE` | `>= 45000` MiB |
| `UTIL` | `< 5` percent |
| `COMPETE` | `== 0` (no `train_szl`, `train_wave`, `phase_learn`, `eval_gate` on the GPU) |
| `SFT` | `== 0` (no `entrypoints.sft`) |

## Provenance

The loop committed here is the form found live on the node at `20:21:11Z`
(`18 x 5s`, header comment `v49 fix2`). An earlier hand-applied variant
(`12 x 5s`, no header change) was overwritten on the node by another process at
that timestamp and no longer exists there. The pre-fix original is retained
operationally as `launch_r30b_v41.sh.bak-settle`.

Reference hashes of the copies in this directory:

```
dae2e3195c34c4623419a461094b998fdc843638d7c8b017723092e193ac70a5  ops/launch_r30b_v41.sh
7e86161bff7685b6151a876e1e2e858e9aadfb1ed7e5a941b219e4f0d0e601fc  ops/gate_watch_v41.sh
```

## Note on placement

These files are not placed under `ops/frontier/`. That tree is bound by
`szl.frontier.solo-execution-contract/v16.7.1`, whose qualification and
merge-queue proofs pin `allowed_paths` and reject changes to unmanaged Frontier
paths. Estate lane scripts do not belong inside that contract's scope.
