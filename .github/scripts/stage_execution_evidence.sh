#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# The collector creates a fresh directory only when it has a verified export.
set -euo pipefail

: "${VERDICT_PATH:?missing passive verdict path}"
: "${EXECUTION_EVIDENCE_DIR:?missing execution evidence directory}"
export_path="$EXECUTION_EVIDENCE_DIR/execution-observations.json"
destination="$EXECUTION_EVIDENCE_DIR/readiness-verdict.json"
for input in "$VERDICT_PATH" "$export_path"; do
  if [[ ! -f "$input" || -L "$input" || ! -s "$input" ]]; then
    echo "Incomplete readiness evidence" >&2
    exit 1
  fi
done
if [[ -L "$EXECUTION_EVIDENCE_DIR" || -e "$destination" || -L "$destination" ]]; then
  echo "Expected a fresh execution evidence directory" >&2
  exit 1
fi
cp -- "$VERDICT_PATH" "$destination"
cmp -- "$VERDICT_PATH" "$destination"
