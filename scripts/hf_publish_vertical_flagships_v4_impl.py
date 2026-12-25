#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Policy overlay for the immutable Domain Experience v4 renderer.

The generated renderer stays byte-identical in the adjacent base module. This
module applies the reviewed Sentra receipt-verifier semantics, binds the Terra
landing to the szl-vertical-forge 0.2.3 output (receipt v4, probe state derived
from upstream evidence rather than HTTP status), makes the emitted shell's
/api/live and /readyz report upstream unavailability as HTTP 503, and preserves
the current Lyte source pin, every other vertical, and the canonical
single-writer publisher contract.

Importing this module performs no network or provider mutation.
"""
from __future__ import annotations

import importlib.util
import hashlib
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from types import ModuleType
from typing import Any

BASE_IMPLEMENTATION_PATH = Path(__file__).with_name(
    "_hf_publish_vertical_flagships_v4_impl_base.py"
)
SENTRA_OVERLAY_VERSION = "receipt-verifier/v1"


def _load_base() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "szl_hf_vertical_flagships_v4_base", BASE_IMPLEMENTATION_PATH
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load immutable flagship base: {BASE_IMPLEMENTATION_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_BASE = _load_base()
if getattr(_BASE, "TERRA_FORGE_MARKER", None) != 'data-szl-vertical-forge="0.2.2"':
    raise RuntimeError("immutable flagship base is not Terra forge 0.2.2")
if getattr(_BASE, "TERRA_FORGE_GENERATOR", None) != "szl-vertical-forge/0.2.2":
    raise RuntimeError("immutable flagship base has an unexpected Terra generator")

_sentra = {
    "slug": "sentra",
    "title": "CHAPAQ",
    "vertical": "ASSURANCE COMMAND",
    "short": "Public receipt verification and assurance evidence",
    "source": (
        "https://github.com/szl-holdings/a11oy/blob/main/"
        "scripts/hf_publish_vertical_flagships_v4_impl.py"
    ),
    "upstream": (
        "https://szlholdings-a11oy.hf.space/api/a11oy/v1/verify/receipt"
    ),
    "workflow": ("RECEIPT", "SIGNATURE", "DIGEST", "CHAIN", "VERDICT"),
    "lens": "receipt",
    "labels": ("Verifier contract", "Integrity checks", "Evidence verdict"),
}

_rows = tuple(getattr(_BASE, "FLAGSHIPS", ()))
if sum(1 for row in _rows if row.get("slug") == "sentra") != 1:
    raise RuntimeError("immutable flagship base must contain exactly one Sentra row")
_BASE.FLAGSHIPS = tuple(
    _sentra if row.get("slug") == "sentra" else row for row in _rows
)

_BASE.DOMAIN_CSS = dict(getattr(_BASE, "DOMAIN_CSS", {}))
_BASE.DOMAIN_CSS["sentra"] = r''':root{--bg:#030506;--panel:rgba(7,12,15,.92);--muted:#8ca1a8;--accent:#54f0d1;--accent2:#ff5d73}.domain{margin-top:48px;display:grid;grid-template-columns:minmax(0,1fr) minmax(300px,.8fr);gap:14px}.verification{min-height:410px;position:relative;overflow:hidden;background:radial-gradient(circle at 30% 30%,rgba(84,240,209,.08),transparent 35%),linear-gradient(rgba(84,240,209,.045) 1px,transparent 1px),linear-gradient(90deg,rgba(84,240,209,.045) 1px,transparent 1px);background-size:auto,28px 28px,28px 28px}.node{position:absolute;inline-size:74px;block-size:74px;border:1px solid var(--accent);border-radius:50%;display:grid;place-items:center;background:#061014;font:800 9px ui-monospace,monospace;text-align:center}.n1{left:8%;top:18%}.n2{left:42%;top:10%}.n3{right:8%;top:38%;border-color:var(--accent2)}.n4{left:34%;bottom:9%}.path{position:absolute;block-size:1px;background:linear-gradient(90deg,var(--accent),var(--accent2));transform-origin:left center}.x1{left:16%;top:27%;inline-size:31%;transform:rotate(-8deg)}.x2{left:49%;top:20%;inline-size:37%;transform:rotate(25deg)}.x3{left:42%;top:65%;inline-size:42%;transform:rotate(-22deg)}.iris{position:absolute;inset:22% 28%;display:grid;place-items:center;pointer-events:none}.iris-ring{inline-size:min(52%,240px);aspect-ratio:1;border-radius:50%;border:1px dashed rgba(84,240,209,.38);display:grid;place-items:center;background:repeating-conic-gradient(from 0deg,rgba(84,240,209,.12) 0 8deg,transparent 8deg 16deg)}.iris-aperture{inline-size:22%;aspect-ratio:1;border-radius:50%;background:#030506;border:2px solid var(--accent);transform:scale(.16);box-shadow:inset 0 0 16px rgba(84,240,209,.18)}.queue{display:grid;gap:8px}.incident{padding:12px;border:1px solid var(--line);display:grid;grid-template-columns:64px 1fr;gap:10px}.sev{font:900 10px ui-monospace,monospace;color:var(--accent2)}html[data-iris=gated] .iris-aperture{transform:scale(.42)}html[data-iris=open] .iris-aperture{transform:scale(.42)}@media(max-width:850px){.domain{grid-template-columns:1fr}}'''

_BASE.DOMAIN_HTML = dict(getattr(_BASE, "DOMAIN_HTML", {}))
_BASE.DOMAIN_HTML["sentra"] = '''<div class="domain"><section class="panel verification" aria-label="Illustrative receipt verification graph"><span class="illus">Illustrative — schematic, not live data</span><span class="iris" aria-hidden="true"><span class="iris-ring"><span class="iris-aperture"></span></span></span><span class="path x1"></span><span class="path x2"></span><span class="path x3"></span><div class="node n1">RECEIPT</div><div class="node n2">SIGNATURE</div><div class="node n3">DIGEST</div><div class="node n4">CHAIN</div></section><aside class="panel queue"><span class="illus">Illustrative — schematic, not live data</span><div class="mono">VERIFICATION EVIDENCE QUEUE</div><div class="incident"><span class="sev">CONTRACT</span><span>The live upstream describes the public verifier and its supported checks; it does not claim a receipt verdict.</span></div><div class="incident"><span class="sev">VERDICT</span><span>PASS requires an actual caller-supplied receipt and successful signature, payload-digest, and hash-chain checks.</span></div><div class="incident"><span class="sev">SCOPE</span><span>This read-only surface performs no admission or approval. Immune engine migration remains UNVERIFIED until its contracts and runtime parity are proven.</span></div></aside></div>'''

_BASE.DOMAIN_HTML["sentra"] += '''<section id="sentra-verifier-handoff" class="panel queue" style="margin-top:14px" aria-labelledby="sentra-verifier-title">
<h2 id="sentra-verifier-title">Verify a receipt</h2>
<p>Open the existing verifier to paste a receipt and a public key. Offline checks run in your browser. Online checks require a separate explicit action.</p>
<a id="sentra-open-verifier" href="https://szlholdings-a11oy.hf.space/verify" target="_blank" rel="noopener noreferrer">Open receipt verifier</a>
<p>Trust scope: a supplied public key proves only the check against that key. Runtime keys are REPO_DECLARED until pinned out of band. Independent validation: UNKNOWN. Receipt integrity does not prove output truth, signer authority, authorization, admission, approval, or production readiness.</p>
</section>'''

_PROBE_LIVE = (
    '{"status":"LIVE" if r.is_success else "UNAVAILABLE","http_status":r.status_code,'
    '"latency_ms":round((time.time()-started)*1000,1),"source":CFG["upstream"],"data":body}'
)
_PROBE_REACHABLE = (
    '{"status":"REACHABLE" if r.is_success else "UNAVAILABLE",'
    '"honesty":"HTTP success is reachability, not MEASURED","receipt_verified":False,'
    '"http_status":r.status_code,"latency_ms":round((time.time()-started)*1000,1),'
    '"source":CFG["upstream"],"data":body}'
)
# /healthz stays HTTP 200 for orchestrators and the finance container smoke
# (the a11oy /api/livez convention), but `ok` is no longer a constant: it is the
# shell's own landing/panels integrity. Upstream state stays on /api/live.
_HEALTHZ_CONSTANT = (
    '@app.get("/healthz")\ndef healthz():\n'
    '    return {"ok":True,"product":CFG["title"],"source":CFG["product_source"],'
    '"public_experience":CFG["public_experience"],"domain":CFG["slug"]}\n'
)
_HEALTHZ_PROCESS_SCOPED = (
    '@app.get("/healthz")\ndef healthz():\n'
    '    integrity=local_integrity()\n'
    '    return {"ok":integrity["ready"],"status":"PROCESS_ALIVE",'
    '"scope":"process liveness plus local landing/panels integrity; '
    'not upstream health, not production readiness",'
    '"production_ready":False,'
    '"integrity":{"state":integrity["state"],"checks":integrity["checks"]},'
    '"readiness":"/readyz","upstream":"/api/live",'
    '"product":CFG["title"],"source":CFG["product_source"],'
    '"public_experience":CFG["public_experience"],"domain":CFG["slug"]}\n'
)
# The base shell returned the probe dict from /api/live, so FastAPI answered
# HTTP 200 even when the body said UNAVAILABLE, and /readyz covered only the
# local landing/panels hashes. Both now carry the upstream verdict: a probe that
# did not reach an accepted upstream payload is HTTP 503 on /api/live and makes
# /readyz not ready. /healthz stays process-scoped liveness.
_LIVE_UNCONDITIONAL = '@app.get("/api/live")\ndef live(): return probe()\n'
# The verdict uses the evidence the forge 0.2.3 landing's stateFor() uses, not
# HTTP success: the canonical Terra and Counsel feeds always answer HTTP 200
# and carry availability per source, and the base probe wraps any non-JSON
# body (for example an SPA fallthrough page) as {"text": ...}. A feed is
# accepted only with at least one source observed with a valid clock; the
# upstream state is REACHABLE when every source is live and PARTIAL otherwise.
_LIVE_UPSTREAM_BOUND = (
    'UPSTREAM_ACCEPTED_STATES=("REACHABLE","SNAPSHOT")\n'
    'UPSTREAM_SOURCE_EVIDENCE={"terra":("realestate",("hpd_litigations","dob_violations","rates")),'
    '"counsel":("legal",("federal_register","court_filings"))}\n'
    '\n'
    'def upstream_source_state(data):\n'
    '    spec=UPSTREAM_SOURCE_EVIDENCE.get(CFG["slug"])\n'
    '    if spec is None:\n'
    '        return "REACHABLE",None\n'
    '    vertical,keys=spec\n'
    '    if data.get("vertical")!=vertical:\n'
    '        return "UNAVAILABLE","UPSTREAM_VERTICAL_MISMATCH"\n'
    '    available=0\n'
    '    degraded=False\n'
    '    for key in keys:\n'
    '        source=data.get(key)\n'
    '        freshness=source.get("freshness") if isinstance(source,dict) else None\n'
    '        if not isinstance(freshness,dict):\n'
    '            return "UNAVAILABLE","UPSTREAM_SOURCE_EVIDENCE_MISSING"\n'
    '        status=str(freshness.get("status") or "").lower()\n'
    '        if status not in ("live","cached","stale","unavailable"):\n'
    '            return "UNAVAILABLE","UPSTREAM_SOURCE_FRESHNESS_UNKNOWN"\n'
    '        if status=="unavailable":\n'
    '            if source.get("value") is not None:\n'
    '                return "UNAVAILABLE","UPSTREAM_SOURCE_EVIDENCE_CONTRADICTORY"\n'
    '            degraded=True\n'
    '            continue\n'
    '        fetched=freshness.get("fetched_at")\n'
    '        if (not isinstance(source.get("value"),dict) or isinstance(fetched,bool)\n'
    '                or not isinstance(fetched,(int,float)) or not 0<fetched<=time.time()+60):\n'
    '            return "UNAVAILABLE","UPSTREAM_SOURCE_CLOCK_INVALID"\n'
    '        available+=1\n'
    '        degraded=degraded or status!="live"\n'
    '    if not available:\n'
    '        return "UNAVAILABLE","UPSTREAM_SOURCES_UNAVAILABLE"\n'
    '    return ("PARTIAL" if degraded else "REACHABLE"),None\n'
    '\n'
    'def upstream_verdict(result):\n'
    '    if not isinstance(result,dict) or result.get("status") not in UPSTREAM_ACCEPTED_STATES:\n'
    '        reason=result.get("reason") if isinstance(result,dict) else None\n'
    '        if reason not in ("UPSTREAM_NOT_JSON","UPSTREAM_PAYLOAD_INVALID","UPSTREAM_DATA_UNAVAILABLE"):\n'
    '            reason="UPSTREAM_UNAVAILABLE"\n'
    '        return False,reason,"UNAVAILABLE"\n'
    '    data=result.get("data")\n'
    '    if not isinstance(data,dict):\n'
    '        return False,"UPSTREAM_PAYLOAD_INVALID","UNAVAILABLE"\n'
    '    if set(data)=={"text"}:\n'
    '        return False,"UPSTREAM_NOT_JSON","UNAVAILABLE"\n'
    '    if data.get("status")=="UNAVAILABLE" or data.get("state")=="UNAVAILABLE" or data.get("ok") is False:\n'
    '        return False,"UPSTREAM_DATA_UNAVAILABLE","UNAVAILABLE"\n'
    '    if result.get("status")=="SNAPSHOT":\n'
    '        return True,None,"SNAPSHOT"\n'
    '    state,reason=upstream_source_state(data)\n'
    '    return state!="UNAVAILABLE",reason,state\n'
    '\n'
    'def upstream_observation():\n'
    '    result=probe()\n'
    '    if isinstance(result,JSONResponse):\n'
    '        try:\n'
    '            body=json.loads(bytes(result.body).decode("utf-8"))\n'
    '        except (UnicodeDecodeError,ValueError):\n'
    '            body=None\n'
    '        accepted,reason,state=upstream_verdict(body)\n'
    '        accepted=accepted and result.status_code==200\n'
    '        return (result,accepted,(reason or (None if accepted else "UPSTREAM_UNAVAILABLE")),body,\n'
    '                state if accepted else "UNAVAILABLE")\n'
    '    accepted,reason,state=upstream_verdict(result)\n'
    '    if isinstance(result,dict):\n'
    '        result=({**result,"evidence_state":state} if accepted\n'
    '                else {**result,"status":"UNAVAILABLE","reason":reason,"evidence_state":state})\n'
    '    return result,accepted,reason,result,state\n'
    '\n'
    'def observation_headers(body,unavailable):\n'
    '    headers={"Cache-Control":"no-store"}\n'
    '    if unavailable and CFG.get("slug")=="sentra" and isinstance(body,dict) and body.get("http_status")==429:\n'
    '        delay=body.get("retry_after_seconds")\n'
    '        if type(delay) in (int,float) and 0<delay<=SENTRA_MAX_BACKOFF_SECONDS:\n'
    '            headers["Retry-After"]=str(_sentra_math.ceil(delay))\n'
    '    return headers\n'
    '\n'
    '@app.get("/api/live")\n'
    'def live():\n'
    '    result,accepted,reason,body,state=upstream_observation()\n'
    '    if isinstance(result,JSONResponse):\n'
    '        return result\n'
    '    return JSONResponse(result,status_code=200 if accepted else 503,headers=observation_headers(body,not accepted))\n'
)
_READYZ_LOCAL_ONLY = (
    '@app.get("/readyz")\ndef readyz():\n'
    '    status=local_integrity()\n'
    '    return JSONResponse(status,status_code=200 if status["ready"] else 503)\n'
)
_READYZ_UPSTREAM_BOUND = (
    '@app.get("/readyz")\ndef readyz():\n'
    '    status=local_integrity()\n'
    '    local_ready=status["ready"]\n'
    '    _,accepted,reason,body,state=upstream_observation()\n'
    '    upstream=body if isinstance(body,dict) else {}\n'
    '    status["checks"]=dict(status["checks"],upstream=accepted)\n'
    '    status["upstream"]={"route":"/api/live","source":CFG.get("upstream"),"accepted":accepted,'
    '"state":state,"status":upstream.get("status"),"http_status":upstream.get("http_status"),"reason":reason}\n'
    '    if CFG.get("slug")=="sentra":\n'
    '        status["upstream"].update({key:upstream.get(key) for key in '
    '("observation","last_attempt","retry_after_seconds","receipt_verified")})\n'
    '    status["ready"]=bool(local_ready and accepted)\n'
    '    status["state"]="MEASURED" if status["ready"] else ("UPSTREAM_UNAVAILABLE" if local_ready else "INVALID")\n'
    '    return JSONResponse(status,status_code=200 if status["ready"] else 503,\n'
    '                        headers=observation_headers(body,local_ready and not accepted))\n'
)

_LIVEBAR_OPEN = (
    "s.className='status '+(j.status==='LIVE'?'is-live':'');"
    "s.children[1].textContent=j.status+' / '+(j.latency_ms??'-')+' ms';"
)
_LIVEBAR_CLOSED = (
    "const verified=r.ok&&j.status==='MEASURED'&&j.receipt_verified===true;"
    "const reachable=r.ok&&(j.status==='REACHABLE'||j.status==='LIVE'||j.status==='SNAPSHOT');"
    "s.className='status';"
    "s.dataset.reachability=reachable?'REACHABLE':'UNAVAILABLE';"
    "s.children[1].textContent=(verified?'MEASURED':(reachable?(j.status==='SNAPSHOT'?'SNAPSHOT':'REACHABLE'):'UNAVAILABLE'))"
    "+' / '+(j.latency_ms??'-')+' ms';"
    "const root=document.documentElement;"
    "if(root.dataset.domain==='sentra'){root.dataset.iris='closed';}"
)

# Finance is a thin read-only projection of its canonical source-owned API.
# The immutable base renderer remains byte-identical; no second publisher exists.
_finance_spec = importlib.util.spec_from_file_location(
    "szl_finance_read_projection", Path(__file__).with_name("hf_finance_read_proxy.py")
)
if _finance_spec is None or _finance_spec.loader is None:
    raise RuntimeError("finance read projection is unavailable")
_finance_module = importlib.util.module_from_spec(_finance_spec)
_finance_spec.loader.exec_module(_finance_module)
_BASE.APP = _finance_module.augment(_BASE.APP)
_BASE.FLAGSHIPS = tuple(
    {
        **row,
        "source": "https://github.com/szl-holdings/a11oy/tree/main/verticals/puriq-markets",
        "upstream": "https://szlholdings-a11oy.hf.space/api/a11oy/v1/finance/overview",
    } if row.get("slug") == "finance" else row
    for row in _BASE.FLAGSHIPS
)

# Bind the emitted image and dependency lock, not only the CI environment.
_runtime_spec = importlib.util.spec_from_file_location(
    "szl_flagship_runtime_contract", Path(__file__).with_name("hf_flagship_runtime_contract.py")
)
if _runtime_spec is None or _runtime_spec.loader is None:
    raise RuntimeError("flagship runtime contract is unavailable")
_runtime_module = importlib.util.module_from_spec(_runtime_spec)
_runtime_spec.loader.exec_module(_runtime_module)
_runtime_module.apply_runtime_contract(_BASE)

# Finance UI consumes only the validated same-origin read projection.
_workspace_spec = importlib.util.spec_from_file_location(
    "szl_finance_workspace", Path(__file__).with_name("hf_finance_workspace.py")
)
if _workspace_spec is None or _workspace_spec.loader is None:
    raise RuntimeError("finance workspace contract is unavailable")
_workspace_module = importlib.util.module_from_spec(_workspace_spec)
_workspace_spec.loader.exec_module(_workspace_module)
_workspace_module.apply_workspace(_BASE)

# Native presentation consumes the existing canonical source assets. It has no
# runtime callbacks, provider access, or publication authority.
_native_spec = importlib.util.spec_from_file_location(
    "szl_vertical_native", Path(__file__).with_name("hf_vertical_native_presentation.py"))
_native_module = importlib.util.module_from_spec(_native_spec)
_native_spec.loader.exec_module(_native_module)

# Export the complete base API after applying the overlay. Function objects keep
# the base module globals, which are synchronized again before public calls that
# depend on mutable module contracts.
for _name in dir(_BASE):
    if not _name.startswith("_"):
        globals()[_name] = getattr(_BASE, _name)

if _PROBE_LIVE not in APP:
    raise RuntimeError("flagship APP probe contract is not the expected LIVE-on-success mapper")
APP = APP.replace(_PROBE_LIVE, _PROBE_REACHABLE, 1)
if APP.count(_HEALTHZ_CONSTANT) != 1:
    raise RuntimeError("flagship APP healthz is not the expected unconditional ok:True handler")
APP = APP.replace(_HEALTHZ_CONSTANT, _HEALTHZ_PROCESS_SCOPED, 1)
if APP.count(_LIVE_UNCONDITIONAL) != 1:
    raise RuntimeError("flagship APP /api/live is not the expected unconditional probe passthrough")
APP = APP.replace(_LIVE_UNCONDITIONAL, _LIVE_UPSTREAM_BOUND, 1)
if APP.count(_READYZ_LOCAL_ONLY) != 1:
    raise RuntimeError("flagship APP /readyz is not the expected local-integrity-only handler")
APP = APP.replace(_READYZ_LOCAL_ONLY, _READYZ_UPSTREAM_BOUND, 1)
_sentra_budget_spec = importlib.util.spec_from_file_location(
    "szl_sentra_upstream_budget", Path(__file__).with_name("hf_sentra_upstream.py")
)
if _sentra_budget_spec is None or _sentra_budget_spec.loader is None:
    raise RuntimeError("Sentra upstream request budget is unavailable")
_sentra_budget_module = importlib.util.module_from_spec(_sentra_budget_spec)
_sentra_budget_spec.loader.exec_module(_sentra_budget_module)
APP = _sentra_budget_module.augment(APP)
# Sentra-only runtime: Khipu sign/verify/pubkey and /metrics, the szl_dsse module
# COPY and the cryptography pin. Applied only to the Sentra render below so sibling
# flagship bytes stay unchanged; the render fails closed if any of it is missing.
_sentra_khipu_spec = importlib.util.spec_from_file_location(
    "szl_sentra_khipu_runtime", Path(__file__).with_name("hf_sentra_khipu_runtime.py")
)
if _sentra_khipu_spec is None or _sentra_khipu_spec.loader is None:
    raise RuntimeError("Sentra Khipu runtime contract is unavailable")
_sentra_khipu_module = importlib.util.module_from_spec(_sentra_khipu_spec)
_sentra_khipu_spec.loader.exec_module(_sentra_khipu_module)
SENTRA_REPOSITORY = "SZLHOLDINGS/sentra"
_BASE.APP = APP

# Terra's landing is the szl-vertical-forge 0.2.3 artifact (szl-vertical-forge#14):
# its probe labels the upstream evidence state instead of painting OBSERVED on
# any HTTP 200. The 0.2.3 fleet receipt is schema v4, whose master hash binds
# the receipt header and the event-chain tip. The landing template still carries
# the historical 0.2.2 marker attribute, so the marker check is unchanged.
TERRA_FORGE_GENERATOR = "szl-vertical-forge/0.2.3"
TERRA_FORGE_RECEIPT_SCHEMA = "szl.vertical-forge.receipt/v4"
TERRA_FORGE_RECEIPT_ALGORITHM = "sha256-canonical-json-chain"
TERRA_FORGE_RECEIPT_HEADER_FIELDS = (
    "schema", "generator", "algorithm", "genesis", "config_sha256", "vertical_count",
)


def _sync_contract() -> None:
    _BASE.FLAGSHIPS = tuple(FLAGSHIPS)
    _BASE.DOMAIN_CSS = dict(DOMAIN_CSS)
    _BASE.DOMAIN_HTML = dict(DOMAIN_HTML)
    _BASE.APP = APP
    _BASE.TERRA_FORGE_BUNDLE = TERRA_FORGE_BUNDLE
    _BASE.TERRA_FORGE_MARKER = TERRA_FORGE_MARKER
    _BASE.TERRA_FORGE_GENERATOR = TERRA_FORGE_GENERATOR
    _BASE.TERRA_FORGE_SOURCE_REPOSITORY = TERRA_FORGE_SOURCE_REPOSITORY


def _forge_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def load_terra_forge_bundle() -> tuple[str, dict[str, Any]]:
    """Load and independently verify the vendored forge 0.2.3 Terra artifact."""
    _sync_contract()
    bundle = Path(TERRA_FORGE_BUNDLE)
    page_path = bundle / "index.html"
    try:
        page = page_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(f"missing Terra forge artifact: {page_path}") from exc
    artifact = read_json_object(bundle / "build-receipt.json")
    fleet = read_json_object(bundle / "fleet-receipt.json")
    source_lock = read_json_object(bundle / "source-lock.json")

    if TERRA_FORGE_MARKER not in page:
        raise RuntimeError("Terra landing lacks the pinned forge marker")
    for route in ('href="/panels"', 'href="/build-receipt.json"', 'const EP="/api/live"'):
        if route not in page:
            raise RuntimeError(f"Terra landing lacks required runtime wiring: {route}")
    if fleet.get("schema") != TERRA_FORGE_RECEIPT_SCHEMA:
        raise RuntimeError("Terra fleet receipt schema mismatch")
    if artifact.get("schema") != "szl.vertical-forge.artifact/v1":
        raise RuntimeError("Terra artifact receipt schema mismatch")
    if source_lock.get("schema") != "szl.vertical-shell.source-lock/v1":
        raise RuntimeError("Terra source lock schema mismatch")
    for name, document in (("fleet", fleet), ("artifact", artifact), ("source lock", source_lock)):
        if document.get("generator") != TERRA_FORGE_GENERATOR:
            raise RuntimeError(f"Terra {name} generator mismatch")
    if source_lock.get("source_repository") != TERRA_FORGE_SOURCE_REPOSITORY:
        raise RuntimeError("Terra source repository mismatch")
    source_revision = str(source_lock.get("source_revision") or "")
    if len(source_revision) != 40 or any(ch not in "0123456789abcdef" for ch in source_revision):
        raise RuntimeError("Terra forge source revision is not an exact Git SHA")

    genesis = "0" * 64
    if fleet.get("genesis") != genesis or fleet.get("algorithm") != TERRA_FORGE_RECEIPT_ALGORITHM:
        raise RuntimeError("Terra fleet receipt header mismatch")
    events = fleet.get("events")
    if not isinstance(events, list) or not events or len(events) != fleet.get("vertical_count"):
        raise RuntimeError("Terra fleet receipt event count mismatch")
    previous = genesis
    terra_event: dict[str, Any] | None = None
    for position, event in enumerate(events):
        if not isinstance(event, dict) or event.get("prev_hash") != previous:
            raise RuntimeError(f"Terra fleet receipt link mismatch at event {position}")
        calculated = _forge_sha256({key: value for key, value in event.items() if key != "chain_hash"})
        if event.get("chain_hash") != calculated:
            raise RuntimeError(f"Terra fleet receipt hash mismatch at event {position}")
        previous = calculated
        if event.get("path") == "terra/index.html":
            terra_event = event
    if fleet.get("chain_tip") != previous:
        raise RuntimeError("Terra fleet receipt chain tip mismatch")
    header = {field: fleet.get(field) for field in TERRA_FORGE_RECEIPT_HEADER_FIELDS}
    if fleet.get("master_hash") != _forge_sha256({"chain_tip": previous, "header": header}):
        raise RuntimeError("Terra fleet master hash mismatch")
    if terra_event is None or artifact.get("chain_event") != terra_event:
        raise RuntimeError("Terra artifact receipt is not bound into the fleet chain")

    page_hash = hashlib.sha256(page.encode("utf-8")).hexdigest()
    expected_values = {
        "artifact_sha256": page_hash,
        "fleet_master_hash": fleet.get("master_hash"),
        "generator": fleet.get("generator"),
    }
    for field, expected in expected_values.items():
        if source_lock.get(field) != expected:
            raise RuntimeError(f"Terra source lock {field} mismatch")
    if terra_event.get("artifact_sha256") != page_hash:
        raise RuntimeError("Terra landing bytes do not match the chained artifact hash")
    if artifact.get("fleet_master_hash") != fleet.get("master_hash"):
        raise RuntimeError("Terra artifact receipt master hash mismatch")
    if artifact.get("fleet_config_sha256") != fleet.get("config_sha256"):
        raise RuntimeError("Terra artifact receipt fleet config mismatch")
    if artifact.get("vertical") != "terra":
        raise RuntimeError("Terra artifact receipt vertical mismatch")

    forge = {
        "schema": "szl.vertical-forge.deployment-source/v1",
        "generator": TERRA_FORGE_GENERATOR,
        "source_repository": TERRA_FORGE_SOURCE_REPOSITORY,
        "source_revision": source_revision,
        "source_pull_request": source_lock.get("source_pull_request"),
        "fleet_master_hash": fleet["master_hash"],
        "fleet_config_sha256": artifact.get("fleet_config_sha256"),
        "vertical_config_sha256": artifact.get("config_sha256"),
        "artifact_sha256": page_hash,
        "chain_hash": terra_event["chain_hash"],
    }
    return page, forge


def load_terra_native_landing() -> tuple[str, dict[str, Any]]:
    return _native_module.derive_forge(*load_terra_forge_bundle())


# Preserve the canonical forge loader as the stable verification contract.
# The effectful publisher swaps in the derived native landing only for the
# bounded duration of its call and restores this binding in ``finally``.
_BASE.load_terra_forge_bundle = load_terra_forge_bundle


_base_html = _BASE.html


def html(item: dict[str, Any]) -> str:
    _sync_contract()
    page = _base_html(item)
    if _LIVEBAR_OPEN not in page:
        raise RuntimeError("flagship livebar still opens on HTTP LIVE")
    page = page.replace(_LIVEBAR_OPEN, _LIVEBAR_CLOSED, 1)
    if item.get("slug") == "sentra":
        page = page.replace('<html lang="en"', '<html lang="en" data-iris="closed"', 1)
    return _native_module.present(page, str(item.get("slug", "")))


_BASE.html = html

MAX_OBSERVATION_JSON_BYTES = 1_048_576


def get_json(url: str, *, timeout: int = 20) -> tuple[int | None, Any]:
    """Retain bounded error-response evidence without turning an error into 200.

    urllib raises HTTPError for the shell's truthful 503. The immutable reader
    discards that body, so publication cannot distinguish intact source artifacts
    with unavailable upstream evidence from an invalid deployment. Preserve both
    the real status and JSON; admission still validates the complete row.
    """
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Cache-Control": "no-cache"}
    )
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        response = exc
    except Exception as exc:
        return None, {"error": type(exc).__name__}
    status = None
    try:
        with response:
            status = response.status
            raw = response.read(MAX_OBSERVATION_JSON_BYTES + 1)
        if len(raw) > MAX_OBSERVATION_JSON_BYTES:
            return status, {"error": "ObservationBodyTooLarge"}
        return status, json.loads(raw.decode("utf-8"))
    except Exception as exc:
        return status, {"error": type(exc).__name__}


_BASE.get_json = get_json
# Every publication scope qualifies Finance's public forwarding functionality.
# File parity/process liveness alone cannot admit a broken or replaced projection.
_base_observe_flagship = _BASE.observe_flagship
_base_observation_passes = _BASE.observation_passes
_gate_spec = importlib.util.spec_from_file_location(
    "szl_finance_functional_gate", Path(__file__).with_name("hf_finance_functional_gate.py"))
_gate_module = importlib.util.module_from_spec(_gate_spec)
_gate_spec.loader.exec_module(_gate_module)


_projection_spec = importlib.util.spec_from_file_location(
    "szl_finance_projection_manifest", Path(__file__).with_name("hf_finance_projection_manifest.py"))
if _projection_spec is None or _projection_spec.loader is None:
    raise RuntimeError("finance projection manifest contract is unavailable")
_projection_module = importlib.util.module_from_spec(_projection_spec)
_projection_spec.loader.exec_module(_projection_module)
FINANCE_PROJECTION_MANIFEST_PATH = _projection_module.MANIFEST_PATH
_finance_upload_active = False
_finance_payloads: dict[str, bytes] = {}
_finance_expected_payloads: dict[str, bytes] = {}
_finance_source_identity: tuple[str, int] | None = None
_finance_witnesses: dict[str, dict[str, Any]] = {}
_finance_terminal_witness: dict[str, Any] | None = None


def finance_projection_manifest_bytes(files: dict[str, bytes], revision: str, run_id: int) -> bytes:
    return _projection_module.manifest_bytes(files, revision, run_id)


def _observe_finance_projection(row: dict[str, Any]) -> dict[str, Any]:
    global _finance_terminal_witness
    if _finance_terminal_witness is not None:
        # A denied public read is terminal for this invocation, even if the
        # runtime later reports another Hub head. Do not change endpoints.
        return _finance_terminal_witness
    revision = row.get("build_info", {}).get("hf_revision")
    if not isinstance(revision, str):
        return {"complete": False, "evidence_class": "UNAVAILABLE", "failure_code": "INVALID_HUB_REVISION"}
    if revision in _finance_witnesses:
        cached = _finance_witnesses[revision]
        if _projection_module.witness_matches(cached, dict(_finance_payloads),
                row["source_revision"], row["workflow_run_id"], revision):
            return cached
    witness = _projection_module.observe_projection(
        dict(_finance_payloads), row["source_revision"], row["workflow_run_id"], revision)
    if witness.get("complete") is True:
        _finance_witnesses[revision] = witness
    elif witness.get("terminal_authority_failure") is True:
        _finance_terminal_witness = witness
    # Ordinary transient failures stay negative but may recover in the existing
    # publisher observation loop. A denial never retries or changes endpoints.
    return witness



def observe_flagship(row: dict[str, Any]) -> None:
    _base_observe_flagship(row)
    if row.get("slug") == "finance" and _base_observation_passes(
            _publication_view(row), source_revision=row["source_revision"],
            workflow_run_id=str(row["workflow_run_id"])):
        row["finance_functional"] = _gate_module.observe_finance(row["source_revision"])
        row["finance_projection"] = _observe_finance_projection(row)
    elif row.get("slug") == "finance":
        row["finance_functional"] = {"complete": False, "state": "WAITING_FOR_EXACT_RUNTIME"}
        row["finance_projection"] = {"complete": False, "evidence_class": "UNAVAILABLE",
                                     "failure_code": "WAITING_FOR_EXACT_RUNTIME"}


def _publication_view(row: dict[str, Any]) -> dict[str, Any]:
    """Separate the published artifacts' integrity from upstream availability.

    /readyz is 503 while the shell's upstream is unavailable. That is a truthful
    runtime state of the upstream, not evidence that this publication failed, so
    publication admission still requires every local integrity check and every
    exact-source binding, and records the upstream state on the row instead.
    """
    ready = row.get("readyz")
    if not isinstance(ready, dict):
        return row
    upstream = ready.get("upstream") if isinstance(ready.get("upstream"), dict) else {}
    row["upstream_readiness"] = {
        "accepted": upstream.get("accepted") is True,
        "status": upstream.get("status"),
        "reason": upstream.get("reason"),
        "http_status": row.get("readyz_http"),
    }
    checks = ready.get("checks")
    if (row.get("readyz_http") == 503 and ready.get("state") == "UPSTREAM_UNAVAILABLE"
            and ready.get("ready") is False and isinstance(checks, dict)
            and checks.get("landing_sha256") is True and checks.get("panels_sha256") is True
            and checks.get("upstream") is False):
        return {**row, "readyz_http": 200,
                "readyz": {**ready, "ready": True, "state": "MEASURED"}}
    return row


def observation_passes(row: dict[str, Any], *, source_revision: str, workflow_run_id: str) -> bool:
    shell_passes = _base_observation_passes(
        _publication_view(row), source_revision=source_revision, workflow_run_id=workflow_run_id)
    if not shell_passes or row.get("slug") != "finance":
        return shell_passes
    if (not isinstance(workflow_run_id, str) or not workflow_run_id.isascii()
            or not workflow_run_id.isdigit() or int(workflow_run_id) <= 0):
        return False
    return bool(row.get("finance_functional", {}).get("complete") is True
        and _projection_module.witness_matches(row.get("finance_projection"), dict(_finance_payloads),
            source_revision, int(workflow_run_id), row.get("build_info", {}).get("hf_revision")))


_BASE.observe_flagship = observe_flagship
_BASE.observation_passes = observation_passes


def upload_text(api: Any, repo_id: str, path: str, content: str) -> Any:
    """Bind every generated Hub commit title to the tested GitHub source."""
    source_revision = os.getenv("GITHUB_SHA", "").strip().lower()
    if not _projection_module._revision(source_revision):
        raise RuntimeError("flagship upload requires an exact 40-hex GITHUB_SHA")
    finance = repo_id == _projection_module.REPOSITORY
    if finance and path not in _projection_module.OWNED_PATHS:
        raise RuntimeError("finance upload path is outside the owned projection")
    if finance and _finance_upload_active and path in _finance_payloads:
        raise RuntimeError("finance projection contains a duplicate upload path")
    if repo_id == SENTRA_REPOSITORY and path in _sentra_khipu_module.RUNTIME_PATHS:
        # The generic per-file writer renders the sibling app/Dockerfile/requirements,
        # which lack the Khipu runtime; writing them would drop /khipu/* and /metrics.
        raise RuntimeError("Sentra runtime files publish only through SZL_FLAGSHIP_SCOPE=sentra "
                           "(render_sentra_payload enforces the Khipu runtime contract)")
    raw = content.encode("utf-8")
    if finance:
        identity = _finance_identity()
        expected = _finance_expected_payloads if _finance_upload_active else render_finance_payloads(*identity)
        if (_finance_upload_active and identity != _finance_source_identity) or raw != expected[path]:
            raise RuntimeError("finance upload differs from the preflight projection")
    result = api.upload_file(
        path_or_fileobj=raw,
        path_in_repo=path,
        repo_id=repo_id,
        repo_type="space",
        commit_message=f"feat(domain-v4): publish {path} from szl-holdings/a11oy@{source_revision}",
    )
    if finance and _finance_upload_active:
        _finance_payloads[path] = raw
        if set(_finance_payloads) == set(_projection_module.OWNED_PATHS):
            manifest = finance_projection_manifest_bytes(dict(_finance_payloads), *identity)
            api.upload_file(path_or_fileobj=manifest, path_in_repo=FINANCE_PROJECTION_MANIFEST_PATH,
                repo_id=repo_id, repo_type="space",
                commit_message=f"feat(domain-v4): publish {FINANCE_PROJECTION_MANIFEST_PATH} from szl-holdings/a11oy@{source_revision}")
    return result


_BASE.upload_text = upload_text


_base_readme = _BASE.readme


ESTATE_CARD_BANNER_V2_START = "<!-- SZL-ESTATE-CARD:v2:START -->"
ESTATE_CARD_BANNER_V2_END = "<!-- SZL-ESTATE-CARD:v2:END -->"
ESTATE_CARD_BANNER_V2 = (
    '\n<!-- SZL-ESTATE-CARD:v2:START -->\n<p align="center"><a href="https://a-11-oy.com/"><img src="https://huggingface.co/spaces/SZLHOLDINGS/README/resolve/main/assets/estate-banner-v2.svg" alt="SZL Holdings — governed, receipted, verifiable" width="480"></a></p>\n\n**Control before action. Evidence after.**\n\n[Product](https://a-11-oy.com) · [Proof](https://a11oy.net) · [GitHub](https://github.com/szl-holdings) · [HF org](https://huggingface.co/SZLHOLDINGS)\n<!-- SZL-ESTATE-CARD:v2:END -->\n'
)


def _estate_banner_state(card: str) -> str:
    """Classify the canonical estate-card banner state of a rendered card.

    A card may carry the banner exactly once, byte-exact, or not at all.
    Partial, duplicated, or noncanonical markers fail closed.
    """
    starts = card.count(ESTATE_CARD_BANNER_V2_START)
    ends = card.count(ESTATE_CARD_BANNER_V2_END)
    if starts == 0 and ends == 0:
        return "absent"
    if starts == 1 and ends == 1 and ESTATE_CARD_BANNER_V2 in card:
        return "canonical"
    raise ValueError("estate-card banner markers are partial, conflicting, or noncanonical")


def readme(item: dict[str, Any]) -> str:
    """Present the four generated cards without changing their original evidence."""
    _sync_contract()
    original = _base_readme(item)
    if item["slug"] not in ("terra", "sentra", "counsel", "finance"):
        return original
    boundary = original.index("\n---\n", 4) + len("\n---\n")
    front_matter, body = original[:boundary], original[boundary:]
    banner_state = _estate_banner_state(original)
    banner = ESTATE_CARD_BANNER_V2 if banner_state == "absent" else ""
    descriptions = {
        "terra": "Inspect property evidence, ownership context and underwriting assumptions in a governed decision workspace.",
        "sentra": "Inspect receipt-verification contracts and hand an explicit receipt to the existing verifier.",
        "counsel": "Organize matter research, drafting and cited evidence in a workspace with explicit verification boundaries.",
        "finance": "Inspect financial observations, modeled scenarios and decision evidence with their provenance and limits.",
    }
    lead = f'''\n<!-- szl:card-presentation:v1 -->
<p><a href="https://huggingface.co/spaces/SZLHOLDINGS/szl-command-lab"><img src="https://raw.githubusercontent.com/szl-holdings/.github/main/profile/assets/szl/logos/szl_mark_holographic.svg" alt="SZL Holdings" width="112" /></a></p>

# {item['title']}

{descriptions[item['slug']]}

**Artifact:** Domain application over the shared vertical runtime

**Stage:** Capability-specific evidence required

[**Explore Command Lab →**](https://huggingface.co/spaces/SZLHOLDINGS/szl-command-lab) · [**Build with the source →**](https://github.com/szl-holdings/a11oy) · [**Open this workspace →**](https://huggingface.co/spaces/SZLHOLDINGS/{item['slug']})

## Use limits

- An HTTP success establishes reachability only. Inspect the returned evidence state before relying on a result.
- Observed evidence, modeled analysis and human approval remain separate. This card grants no action authority.
- A receipt-integrity check does not establish output accuracy, signer authority or operational readiness.

<details>
<summary>Technical documentation and original publication evidence</summary>

<!-- szl:preserved-source-body:start -->
'''
    card = (front_matter + banner + lead + body
            + "\n<!-- szl:preserved-source-body:end -->\n\n</details>\n")
    card = card.replace(
        '<img src="https://raw.githubusercontent.com/szl-holdings/.github/main/profile/assets/szl/logos/szl_mark_holographic.svg" alt="SZL Holdings" width="112" />',
        '<img src="https://raw.githubusercontent.com/szl-holdings/szl-brand/27d12e77fc0f9f1a0e5fae8b34adf2380d51d070/kit/logos/orbit-v2/suite/szl-icon-32.svg" alt="SZL Holdings" width="40" height="40" />',
        1,
    )
    card += ("\nArtwork: SZL Orbit · © 2026 SZL Holdings / Stephen Lutar · "
             "[CC BY 4.0](https://github.com/szl-holdings/szl-brand/blob/27d12e77fc0f9f1a0e5fae8b34adf2380d51d070/kit/LICENSE) · "
             "[Trademark notice](https://github.com/szl-holdings/szl-brand/blob/27d12e77fc0f9f1a0e5fae8b34adf2380d51d070/NOTICE).\n")
    if item.get("slug") == "finance":
        card += ("\n## Current projection evidence\n\n"
            "[finance-projection-manifest.json](finance-projection-manifest.json) is a DECLARED "
            "file table for the seven current A11oy-owned upload payloads, including config.json. "
            "The publisher's separate immutable-revision byte witness must pass together with the existing "
            "Finance functionality checks. This is source-projection coverage, not a signature, runtime-image "
            "inclusion proof, model qualification, authorization, or release approval.\n\n"
            "The retained szl-artifact-manifest.json is a legacy Hub-only record; its qualification is UNKNOWN "
            "and it is not the current A11oy projection's attestation. It and unrelated Hub-only files are "
            "not written or deleted by this publisher. Their retained bytes are not verified by "
            "this witness and are outside this projection's evidence scope.\n")
    return card


# The existing base publisher calls its own module globals. Bind the reviewed
# presentation there too, so every generated card follows the same source path.
_BASE.readme = readme


def _finance_identity() -> tuple[str, int]:
    revision = os.getenv("GITHUB_SHA", "").strip().lower()
    run_id = os.getenv("GITHUB_RUN_ID", "").strip()
    if (not _projection_module._revision(revision) or not run_id.isascii()
            or not run_id.isdigit() or int(run_id) <= 0):
        raise RuntimeError("finance projection requires exact source and positive workflow identity")
    return revision, int(run_id)


def render_finance_payloads(source_revision: str, workflow_run_id: int) -> dict[str, bytes]:
    """Pure Finance preflight; the recording test binds it to all existing uploads."""
    _sync_contract()
    if (not _projection_module._revision(source_revision)
            or type(workflow_run_id) is not int or workflow_run_id <= 0):
        raise ValueError("exact nonzero source revision and positive run identity required")
    rows = [row for row in FLAGSHIPS if row.get("slug") == "finance"]
    if len(rows) != 1:
        raise ValueError("canonical finance entry must be unique")
    item = rows[0]
    page = html(item)
    card = readme(item)
    page_sha = hashlib.sha256(page.encode("utf-8")).hexdigest()
    config = {
        "slug": "finance", "title": item["title"], "vertical": item["vertical"],
        "product_source": item["source"], "source_repository": DEPLOYMENT_SOURCE_REPOSITORY,
        "source_revision": source_revision, "workflow_run_id": workflow_run_id,
        "hf_repository": ORG + "/finance",
        "artifact_set_sha256": artifact_digest(APP, DOCKER, REQ, page, page, card, "null"),
        "landing_sha256": page_sha, "panels_sha256": page_sha, "forge": None,
        "upstream": item["upstream"], "public_experience": PUBLIC_EXPERIENCE_VERSION,
    }
    files = {path: content.encode("utf-8") for path, content in (
        ("app.py", APP), ("Dockerfile", DOCKER), ("requirements.txt", REQ),
        ("config.json", json.dumps(config, indent=2, sort_keys=True) + "\n"),
        ("index.html", page), ("panels.html", page), ("README.md", card),
    )}
    finance_projection_manifest_bytes(files, source_revision, workflow_run_id)
    return files


def render_sentra_payload(
    source_revision: str, workflow_run_id: int
) -> tuple[dict[str, bytes], dict[str, Any]]:
    """Render the existing seven-file contract without entering its writer."""
    if (len(source_revision) != 40
            or any(ch not in "0123456789abcdef" for ch in source_revision)
            or source_revision == "0" * 40):
        raise ValueError("Sentra requires an exact source revision")
    if type(workflow_run_id) is not int or workflow_run_id <= 0:
        raise ValueError("Sentra requires a positive workflow run id")
    matches = [item for item in FLAGSHIPS if item["slug"] == "sentra"]
    if len(matches) != 1:
        raise ValueError("Sentra renderer inventory is ambiguous")
    item = matches[0]
    page = html(item)
    card = readme(item)
    page_sha = hashlib.sha256(page.encode("utf-8")).hexdigest()
    sentra_app = _sentra_khipu_module.augment_app(APP)
    sentra_docker = _sentra_khipu_module.augment_docker(DOCKER)
    sentra_req = _sentra_khipu_module.augment_requirements(REQ)
    artifacts = artifact_digest(sentra_app, sentra_docker, sentra_req, page, page, card, "null")
    config = json.dumps({
        "slug": "sentra", "title": item["title"], "vertical": item["vertical"],
        "product_source": item["source"], "source_repository": DEPLOYMENT_SOURCE_REPOSITORY,
        "source_revision": source_revision, "workflow_run_id": workflow_run_id,
        "hf_repository": "SZLHOLDINGS/sentra", "artifact_set_sha256": artifacts,
        "landing_sha256": page_sha, "panels_sha256": page_sha, "forge": None,
        "upstream": item["upstream"], "public_experience": PUBLIC_EXPERIENCE_VERSION,
    }, indent=2, sort_keys=True) + "\n"
    files = {path: content.encode("utf-8") for path, content in (
        ("app.py", sentra_app), ("Dockerfile", sentra_docker), ("requirements.txt", sentra_req),
        ("config.json", config), ("index.html", page), ("panels.html", page), ("README.md", card),
    )}
    _sentra_khipu_module.assert_runtime(files)
    row = {"id": "SZLHOLDINGS/sentra", "slug": "sentra", "source": item["source"],
           "source_revision": source_revision, "workflow_run_id": workflow_run_id,
           "artifact_set_sha256": artifacts, "landing_sha256": page_sha,
           "panels_sha256": page_sha, "forge": None,
           "root_marker": PUBLIC_EXPERIENCE_MARKER, "actions": []}
    return files, row


def main() -> int:
    global _finance_upload_active, _finance_terminal_witness, _finance_source_identity
    _sync_contract()
    _finance_payloads.clear()
    _finance_expected_payloads.clear()
    _finance_witnesses.clear()
    _finance_terminal_witness = None
    _finance_source_identity = None
    if any(row.get("slug") == "finance" for row in FLAGSHIPS):
        _finance_source_identity = _finance_identity()
        _finance_expected_payloads.update(render_finance_payloads(*_finance_source_identity))
    publish_terra = any(row.get("slug") == "terra" for row in FLAGSHIPS)
    original_terra_loader = _BASE.load_terra_forge_bundle
    _finance_upload_active = True
    if publish_terra:
        _BASE.load_terra_forge_bundle = load_terra_native_landing
    try:
        return int(_BASE.main())
    finally:
        if publish_terra:
            _BASE.load_terra_forge_bundle = original_terra_loader
        _finance_upload_active = False


__all__ = tuple(
    sorted(
        name
        for name in globals()
        if not name.startswith("_")
        and name not in {"Any", "ModuleType", "Path", "importlib"}
    )
)


if __name__ == "__main__":
    raise SystemExit(main())
