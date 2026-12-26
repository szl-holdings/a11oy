#!/usr/bin/env bash
# =============================================================================
# check_banned_tokens.test.sh — negative-fixture self-test for the robust
# Doctrine v7 §1 banned-token scanner (scripts/check_banned_tokens.py).
#
# Proves the gate:
#   * STILL catches genuine SZL-authored marketing prose (positive control),
#   * does NOT red-gate verbatim third-party / harvested corpus text that is
#     allowlisted (the exact failure mode that red-gated the org),
#   * is not fooled by line-WRAPS, allowlist ORDERING, regex-special chars in
#     allowlist paths, or Tailwind `leading-*` utility classes.
#
# This self-test is what keeps the gate from being silently neutered or from
# silently over-firing again.
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GUARD="$SCRIPT_DIR/check_banned_tokens.py"

PASS=0
FAIL=0

run() { python3 "$GUARD" --root "$1" --allowlist "$1/.doctrine-allowlist" >/dev/null 2>&1; }

expect_pass() {
  if run "$2"; then echo "[PASS] $1 (exit 0 as expected)"; PASS=$((PASS+1));
  else echo "[FAIL] $1 (expected exit 0, got non-zero)"; FAIL=$((FAIL+1)); fi
}
expect_fail() {
  if run "$2"; then echo "[FAIL] $1 (expected non-zero, got exit 0)"; FAIL=$((FAIL+1));
  else echo "[PASS] $1 (failed as expected)"; PASS=$((PASS+1)); fi
}

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# --- Fixture A: clean tree, no banned tokens --------------------------------
A="$TMP/clean"; mkdir -p "$A"
: > "$A/.doctrine-allowlist"
echo "This page renders an honest verification receipt." > "$A/ok.md"
echo '<div class="leading-tight leading-6">honest</div>' > "$A/tailwind.html"
expect_pass "clean tree (no hits, Tailwind leading-* ignored)" "$A"

# --- Fixture B: genuine marketing prose MUST fail (positive control) --------
B="$TMP/marketing"; mkdir -p "$B"
: > "$B/.doctrine-allowlist"
echo "Our revolutionary, world-class platform is truly seamless." > "$B/hype.md"
expect_fail "genuine marketing prose is caught" "$B"

# --- Fixture C: harvested third-party corpus, ALLOWLISTED → must pass -------
# Reproduces the real failure: brain/harvest/*.jsonl carries verbatim GitHub
# repo descriptions ("seamless", "state-of-the-art", "breakthrough", repo names
# containing JARVIS) with real source URLs. Allowlisting the dir must green it.
C="$TMP/harvest"; mkdir -p "$C/brain/harvest"
echo "brain/harvest/" > "$C/.doctrine-allowlist"
cat > "$C/brain/harvest/energy_defense.jsonl" <<'JSONL'
{"kind":"repo","label":"crewAIInc/crewAI","url":"https://github.com/crewAIInc/crewAI","desc":"empowers agents to work together seamlessly, tackling complex tasks."}
{"kind":"repo","label":"NVIDIA/TensorRT-LLM","url":"https://github.com/NVIDIA/TensorRT-LLM","desc":"state-of-the-art optimizations to perform inference efficiently"}
{"kind":"repo","label":"aimagelab/JARVIS","url":"https://github.com/aimagelab/JARVIS","desc":"a breakthrough attention algorithm"}
JSONL
expect_pass "harvested third-party corpus (allowlisted dir) does not red-gate" "$C"

# --- Fixture D: same harvested corpus but NOT allowlisted → must fail --------
# (Proves the exemption is doing the work, not a blanket skip.)
D="$TMP/harvest_noallow"; mkdir -p "$D/brain/harvest"
: > "$D/.doctrine-allowlist"
cp "$C/brain/harvest/energy_defense.jsonl" "$D/brain/harvest/energy_defense.jsonl"
expect_fail "un-allowlisted third-party corpus is still caught (gate not weakened)" "$D"

# --- Fixture E: line-WRAP must not hide a marketing token -------------------
# A banned token on its own physical line is still caught (line-based scanning
# is per-line; wrapping does not smuggle a token past the gate).
E="$TMP/wrap"; mkdir -p "$E"
: > "$E/.doctrine-allowlist"
printf 'This product is\nunprecedented in scope.\n' > "$E/wrap.md"
expect_fail "line-wrapped marketing token is still caught" "$E"

# --- Fixture F: allowlist ORDERING + regex-special chars are robust ---------
# Path with a dot; an unrelated entry listed FIRST must not shadow it, and the
# '.' must be treated literally (old grep prefix match treated it as a wildcard).
F="$TMP/order"; mkdir -p "$F/a.b"
printf 'z/unrelated\na.b/\n' > "$F/.doctrine-allowlist"   # unrelated entry first
echo '{"desc":"a seamless, state-of-the-art breakthrough"}' > "$F/a.b/data.jsonl"
echo "This is a game-changing claim." > "$F/hype.md"        # NOT allowlisted
# a.b/ is exempt (must not fire), hype.md must still fire → overall FAIL:
expect_fail "ordering-robust: exempt dir honoured, non-exempt still caught" "$F"
# And a version where the ONLY hit is inside the exempt dir → PASS:
G="$TMP/order_ok"; mkdir -p "$G/a.b"
printf 'z/unrelated\na.b/\n' > "$G/.doctrine-allowlist"
echo '{"desc":"a seamless, state-of-the-art breakthrough"}' > "$G/a.b/data.jsonl"
: > "$G/clean.md"
expect_pass "regex-dot in allowlist path treated literally (a.b/ exempt)" "$G"

# --- Fixture H: exact-file allowlist entry (no trailing slash) --------------
H="$TMP/exactfile"; mkdir -p "$H"
echo "wayra_snapshot.json" > "$H/.doctrine-allowlist"
echo '{"abstract":"a seamless breakthrough with unprecedented results"}' > "$H/wayra_snapshot.json"
: > "$H/clean.md"
expect_pass "exact-file allowlist entry exempts just that file" "$H"

# CSS identifiers have syntax boundaries; neither prose nor the whole file is exempt.
I="$TMP/css"; mkdir -p "$I"
: > "$I/.doctrine-allowlist"
printf ':root { --leading-mono: 1.5; }\n.code { line-height: var(--leading-mono); }\n' > "$I/token.css"
expect_pass "CSS custom-property declaration and reference are identifiers" "$I"

for sample in \
  '.code { line-height: var(--leading-mono); } /* leading product */' \
  '.code { line-height: var(--leading-mono); } /* seamless product */' \
  '/* var(--leading-mono) */' \
  '/* comment\nvar(--leading-mono)\n*/' \
  '.code { content: "var(--leading-mono)"; }' \
  '.code { line-height: my-var(--leading-mono); }' \
  '.code { line-height: var(--leading-mono prose); }' \
  '.code { line-height: var(--leading-mono)-leading; }'; do
  printf '%b\n' "$sample" > "$I/token.css"
  expect_fail "CSS syntax exception retains prohibited prose: $sample" "$I"
done
printf 'A leading-mono product uses var(--leading-mono).\n' > "$I/token.css"
expect_fail "bare CSS-file prose is still scanned" "$I"
rm "$I/token.css"
printf 'var(--leading-mono)\n' > "$I/prose.md"
expect_fail "custom-property spelling in prose stays scanned" "$I"

# Payload fixtures reuse expect_pass/expect_fail and their tally accounting;
# only the runner changes, so fixtures A-I above remain full-tree scans.
run() { python3 "$GUARD" --payload "$1" >/dev/null 2>&1; }

# --- Fixture J: malicious base64 DSSE payload must block the gate ------------
J="$TMP/payload_malicious"; mkdir -p "$J"
J_DECODED='{"statement":"Our revolutionary platform is honestly audited."}'
J_PAYLOAD="$(python3 -c 'import base64, sys; print(base64.b64encode(sys.argv[1].encode("utf-8")).decode("ascii"))' "$J_DECODED")"
cat > "$J/envelope.json" <<JSON
{"payloadType":"application/vnd.szl.khipu+json","payload":"$J_PAYLOAD","signatures":[]}
JSON
expect_fail "malicious DSSE payload is decoded and caught" "$J/envelope.json"

# --- Fixture K: JSON unicode escapes must not hide a banned token ------------
K="$TMP/payload_unicode"; mkdir -p "$K"
cat > "$K/receipt.json" <<'JSON'
{"payloadType":"application/vnd.szl.receipt+json","statement":"cutting-\u0065dge verification","sequence":11}
JSON
expect_fail "unicode-escaped payload token is decoded and caught" "$K/receipt.json"

# --- Fixture L: honest receipt and binary signature must not over-fire -------
# //4AgAEC decodes to ff fe 00 80 01 02, deliberately not UTF-8 text.
L="$TMP/payload_honest"; mkdir -p "$L"
cat > "$L/receipt.json" <<'JSON'
{"payloadType":"application/vnd.szl.receipt+json","statement":"honest verification receipt","sequence":12,"durationMs":0,"verified":true,"signatures":[{"keyid":"fixture-binary-sig","sig":"//4AgAEC"}]}
JSON
expect_pass "honest receipt passes and binary signature bytes are not scanned" "$L/receipt.json"

# --- Fixture M: invalid declared base64 payload must fail closed -------------
M="$TMP/payload_invalid_base64"; mkdir -p "$M"
cat > "$M/envelope.json" <<'JSON'
{"payloadType":"application/vnd.szl.khipu+json","payload":"%%%not-base64%%%","signatures":[]}
JSON
expect_fail "invalid declared base64 payload fails closed" "$M/envelope.json"

# --- Fixture N: Tailwind suppression applies inside payload candidates -------
N="$TMP/payload_leading"; mkdir -p "$N"
cat > "$N/tailwind.json" <<'JSON'
{"markup":"<div class=\"leading-tight\">leading</div>"}
JSON
expect_pass "payload bare leading is suppressed by same-line Tailwind class" "$N/tailwind.json"
cat > "$N/bare.json" <<'JSON'
{"markup":"<div>leading</div>"}
JSON
expect_fail "payload bare leading without Tailwind class is caught" "$N/bare.json"

echo "-----------------------------------------------------------------------"
echo "banned-token guard self-test: ${PASS} passed, ${FAIL} failed"
[ "$FAIL" -eq 0 ] || exit 1
