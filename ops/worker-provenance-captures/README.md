# Worker provenance captures

Byte-exact captures of deployed Cloudflare workers that had no committed
source-of-truth in this org (LAP119B, 2026-12-08; capture method and sha256
manifest in INDEX.json).

Files are stored as `deployed-2026-12-bundle.js.txt`: these are provenance
data (deployed build artifacts), not authored source. Code scanners must not
treat them as first-party code; findings against their contents belong to the
owning worker lane, not to this evidence capture. Where the deployed bundle
included a sourcemap, it is preserved as `deployed-2026-12.sourcemap.json`
(the sourcemap's `sourcesContent` often contains the original authored
files).

The authored v2 for szl-receipt-gateway lives in `../receipt-gateway-worker/`.
