#!/bin/bash
# gate_watch_v41c - digest-bound, repeating (cooldown 300s between fires)
LANE=/home/ubuntu/szl_estate_lane/r30b_run
LOG="$LANE/gate_watch_v41.log"
LASTF="$LANE/.last_fire"
i=0
while [ $i -lt 2880 ]; do
  TS=$(date -u +%FT%TZ)
  NOW=$(date -u +%s)
  CUR=$(sha256sum "$LANE/run_manifest_v40.json" 2>/dev/null | cut -d" " -f1)
  DIG=$(cat "$LANE/FIRE_DIGEST" 2>/dev/null)
  ST=$(python3 -c "import json;print(json.load(open('$LANE/run_manifest_v40.json'))['status'])" 2>/dev/null)
  FREE=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits | head -1)
  UTIL=$(nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits | head -1)
  COMPETE=0
  while read -r p; do case "$p" in 987|996) ;; *) COMPETE=1;; esac; done < <(nvidia-smi --query-compute-apps=pid --format=csv,noheader 2>/dev/null)
  SFT=$(pgrep -af entrypoints.sft | grep -v pgrep | grep -v "bash -c" | wc -l)
  V=RED; RE=""
  if [ "$CUR" != "$DIG" ]; then RE="digest_mismatch_disarmed"
  elif [ "$ST" != "FIRE_ARMED" ]; then RE="status"
  elif [ "${FREE:-0}" -lt 45000 ]; then RE="free_$FREE"
  elif [ "${UTIL:-100}" -ge 5 ]; then RE="util_$UTIL"
  elif [ "$COMPETE" -ne 0 ]; then RE="compete"
  elif [ "$SFT" -ne 0 ]; then RE="sft_$SFT"
  elif [ -e "$LANE/FIRE_LOCK" ]; then RE="lock_held"
  else V=READY; fi
  echo "$TS sha_ok=$([ "$CUR" = "$DIG" ] && echo 1 || echo 0) status=$ST free=$FREE util=$UTIL compete=$COMPETE sft=$SFT -> $V $RE" >> "$LOG"
  if [ "$V" = "READY" ]; then
    LF=$(cat "$LASTF" 2>/dev/null || echo 0)
    if [ $((NOW - LF)) -ge 300 ]; then
      echo "$TS FIRING launcher (last fire $LF)" >> "$LOG"
      echo "$NOW" > "$LASTF"
      bash "$LANE/launch_r30b_v41.sh" >> "$LOG" 2>&1
    else
      echo "$TS READY but cooldown (last fire $LF)" >> "$LOG"
    fi
  fi
  i=$((i+1)); sleep 60
done
