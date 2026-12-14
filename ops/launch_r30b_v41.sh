#!/bin/bash
# launch_r30b_v46 - contract-compliant r30b fire (szl.forge.wave-config/v1 + training-admission/v1), smoke via train_wave.py --config
# v49 fix2: post-smoke settle-wait up to 90s for gates green pre-rung; post-smoke receipt check via quoted heredoc python (old double-quoted -c string had bare "steps" quotes eaten by bash -> NameError -> false SMOKE_FAIL) and requires smoke rc=0
set -uo pipefail
LANE=/home/ubuntu/szl_estate_lane/r30b_run
NVRUN=/opt/dlami/nvme/szl_estate_lane/r30b_run
RUN=$NVRUN/runs/r30b_v46s_$(date -u +%Y%m%dT%H%M%SZ)
LOG="$LANE/launch_v46.log"
PY=$NVRUN/venv46/bin/python
say(){ echo "$(date -u +%FT%TZ) $*" >> "$LOG"; }
gates_ok(){
  local FREE UTIL COMPETE SFT p A
  FREE=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits | head -1)
  UTIL=$(nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits | head -1)
  COMPETE=0
  while read -r p; do case "$p" in 987|996) ;; *) COMPETE=1;; esac; done < <(nvidia-smi --query-compute-apps=pid --format=csv,noheader 2>/dev/null)
  while read -r p; do A=$(ps -o args= -p "$p" 2>/dev/null); case "$A" in *train_szl*|*train_wave*|*phase_learn*|*eval_gate*) COMPETE=1;; esac; done < <(nvidia-smi --query-compute-apps=pid --format=csv,noheader 2>/dev/null)
  SFT=$(pgrep -af entrypoints.sft | grep -v pgrep | grep -v "bash -c" | wc -l)
  say "gates free=$FREE util=$UTIL compete=$COMPETE sft=$SFT"
  [ "${FREE:-0}" -ge 45000 ] && [ "${UTIL:-100}" -lt 5 ] && [ "$COMPETE" -eq 0 ] && [ "$SFT" -eq 0 ]
}
say "launcher v46 start RUN=$RUN"
CUR=$(sha256sum "$LANE/run_manifest_v40.json" | cut -d" " -f1); DIG=$(cat "$LANE/FIRE_DIGEST" 2>/dev/null)
if [ "$CUR" != "$DIG" ]; then say "ABORT digest mismatch"; exit 1; fi
python3 - "$LANE/run_manifest_v40.json" >> "$LOG" 2>&1 << "PYEOF" || { say "ABORT manifest invalid"; exit 1; }
import json,sys
m=json.load(open(sys.argv[1]))
assert m["rung"].startswith("r30b") and "brev" in m["venue"] and m["status"]=="FIRE_ARMED"
r=m["locked_recipe"]; assert r["ft_lr"]==5e-6 and r["max_steps"]==250
assert "1e-4" not in json.dumps(r) and "456" not in json.dumps(r)
assert "6b271f496f03665372a18fc241ad3d17be364a1a" in m["pins"]["trainer"]
print("MANIFEST_OK")
PYEOF
if ! mkdir "$LANE/FIRE_LOCK" 2>/dev/null; then say "ABORT lock held"; exit 1; fi
trap "rm -rf \"$LANE/FIRE_LOCK\"" EXIT
gates_ok || { say "ABORT gates RED at entry"; exit 2; }
mkdir -p "$RUN" && cd "$RUN"
git clone --quiet https://github.com/szl-holdings/szl-forge.git forge 2>>"$LOG"
(cd forge && git fetch --quiet --depth 1 origin 6b271f496f03665372a18fc241ad3d17be364a1a 2>>"$LOG" && git checkout -q 6b271f496f03665372a18fc241ad3d17be364a1a 2>>"$LOG")
GOT=$(cd forge && git rev-parse HEAD); if [ "$GOT" != "6b271f496f03665372a18fc241ad3d17be364a1a" ]; then say "ABORT trainer pin $GOT"; exit 1; fi
say "forge pinned $GOT"
export HF_HOME="$RUN/hf"
if [ -f "$HOME/.cache/huggingface/token" ]; then export HF_TOKEN=$(cat "$HOME/.cache/huggingface/token"); else say "ABORT no HF token file"; exit 1; fi
say "env ready (token loaded in-memory, not printed)"
$PY "$LANE/check_stack_v46.py" >> "$LOG" 2>&1 || { say "ABORT stack imports"; exit 1; }
$PY "$LANE/build_launch_v46.py" "$RUN" "$LANE/launch_params_v46.json" >> "$LOG" 2>&1 || { say "ABORT build/contract"; exit 1; }
say "BUILD_OK contract green"
gates_ok || { say "ABORT gates RED pre-smoke"; exit 2; }
cd "$RUN/forge"
timeout 3600 $PY training/train_wave.py --config "$RUN/smoke_wave.json" > "$RUN/smoke_train.log" 2>&1
SRC=$?
say "smoke rc=$SRC"; tail -15 "$RUN/smoke_train.log" >> "$LOG"
if [ "$SRC" -eq 0 ] && [ -f "$RUN/smoke_ckpt/train-receipt.json" ] && $PY - "$RUN/smoke_ckpt/train-receipt.json" 2>>"$LOG" <<'PYEOF'
import json,sys
r=json.load(open(sys.argv[1]))
sys.exit(0 if r.get("steps",0)>0 else 1)
PYEOF
then
  say "SMOKE_GREEN -> firing r30b run"
  ok=0
  for k in $(seq 1 18); do
    if gates_ok; then ok=1; break; fi
    sleep 5
  done
  [ "$ok" -eq 1 ] || { say "ABORT gates RED pre-rung"; exit 2; }
  nohup $PY training/train_wave.py --config "$RUN/wave_r30b.json" > "$RUN/train_r30b.log" 2>&1 < /dev/null &
  TPID=$!; echo "$TPID" > "$RUN/train.pid"; say "rung launched pid=$TPID run=$RUN"
else
  say "SMOKE_FAIL - rung NOT fired (fail-closed); see $RUN/smoke_train.log"
fi
say "launcher v46 end"
