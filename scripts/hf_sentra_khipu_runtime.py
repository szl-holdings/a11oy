"""Sentra Khipu runtime contract: the signing, verification and metrics routes.

The public Sentra Space signs and verifies DSSE envelopes with the shipped szl_dsse
runtime module and exposes Prometheus-style counters at /metrics. Those routes are
part of the reliability contract (READINESS-RELIABILITY probes /metrics and
/khipu/sign on the Sentra flagship). The generic flagship renderer does not know
about them, so every regenerated Sentra payload is augmented here and then checked;
a Sentra render that would drop a route, the runtime-module COPY or the
cryptography pin fails closed instead of overwriting the live Space.

Regression this closes: Space commit a04dc69c (2026-12-14, "publish admitted
a11oy@820d9f12") replaced app.py without these routes after 779d9300/5cd5a85f had
restored them by hand.
"""
from __future__ import annotations

import re

KHIPU_RUNTIME_VERSION = "khipu-runtime/v1"
REQUIRED_ROUTES = (
    ("post", "/khipu/sign"),
    ("post", "/khipu/verify"),
    ("get", "/khipu/pubkey"),
    ("get", "/metrics"),
)
RUNTIME_MODULES = ("szl_dsse.py", "szl_content_address.py", "szl_logging.py")
RUNTIME_PATHS = ("app.py", "Dockerfile", "requirements.txt")
CRYPTOGRAPHY_PIN = "cryptography==50.0.2"
BASE_COPY = "COPY app.py config.json index.html panels.html ./\n"
SENTRA_COPY = "COPY app.py config.json index.html panels.html " + " ".join(RUNTIME_MODULES) + " ./\n"

APP_SUFFIX = r'''


import json, logging, sys, threading, time
from fastapi import Request, Response
from fastapi.responses import JSONResponse
_KHIPU_LOGGER = logging.getLogger(__name__)
try:
    import szl_dsse
except Exception:
    szl_dsse = None
    _KHIPU_LOGGER.exception("szl_dsse import failed")
_KHIPU_LOCK = threading.Lock()
_KHIPU_COUNTERS = {"szl_khipu_sign_total": 0, "szl_khipu_verify_total": 0,
                   "szl_khipu_verify_verified_total": 0, "szl_http_requests_total": 0}
_KHIPU_PROCESS_START = time.time()
def _khipu_bump(name):
    with _KHIPU_LOCK: _KHIPU_COUNTERS[name] += 1
def _khipu_bad_constant(value): raise ValueError("invalid JSON constant")
def _khipu_unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj: raise ValueError("duplicate JSON key")
        obj[key] = value
    return obj
def _khipu_object(raw):
    value = json.loads(raw.decode("utf-8"), parse_constant=_khipu_bad_constant,
                       object_pairs_hook=_khipu_unique_object)
    if not isinstance(value, dict): raise ValueError("expected JSON object")
    return value
def _khipu_malformed():
    return JSONResponse({"verified": False, "reason": "malformed envelope"})
@app.post("/khipu/sign")
async def khipu_sign(request: Request):
    _khipu_bump("szl_khipu_sign_total")
    raw = await request.body()
    if len(raw) > 16384: return JSONResponse(status_code=413, content={"ok": False, "reason": "body exceeds 16 KiB"})
    try:
        parsed = _khipu_object(raw)
    except (ValueError, TypeError):
        return JSONResponse(status_code=400, content={"ok": False, "reason": "malformed JSON object"})
    if szl_dsse is None:
        return JSONResponse(status_code=503, content={"ok": False, "reason": "szl_dsse unavailable"})
    try:
        env = szl_dsse.sign_payload(parsed)
    except Exception:
        _KHIPU_LOGGER.exception("khipu signing failed")
        return JSONResponse(status_code=503, content={"ok": False, "reason": "signing failed"})
    if not isinstance(env, dict) or not env.get("signatures"):
        return JSONResponse(status_code=503, content={"ok": False, "reason": "szl_dsse returned an unsigned envelope"})
    return JSONResponse({"ok": True, "envelope": env, "signed": bool(env["signatures"]), "verify_at": "/khipu/verify", "pubkey_url": "/khipu/pubkey"})
@app.post("/khipu/verify")
async def khipu_verify(request: Request):
    _khipu_bump("szl_khipu_verify_total")
    raw = await request.body()
    if len(raw) > 16384: return JSONResponse(status_code=413, content={"verified": False, "reason": "body exceeds 16 KiB"})
    try:
        parsed = _khipu_object(raw)
        if not (isinstance(parsed.get("payloadType"), str) and isinstance(parsed.get("payload"), str) and isinstance(parsed.get("signatures"), list)): raise ValueError("malformed envelope")
    except Exception:
        return _khipu_malformed()
    if szl_dsse is None:
        return JSONResponse(status_code=503, content={"verified": False, "reason": "szl_dsse unavailable"})
    try:
        v = szl_dsse.verify_envelope(parsed)
    except (ValueError, TypeError, KeyError, AttributeError):
        return _khipu_malformed()
    except Exception:
        _KHIPU_LOGGER.exception("khipu verification failed")
        return JSONResponse(status_code=503, content={"verified": False, "reason": "verification failed"})
    if not isinstance(v, dict):
        return JSONResponse(status_code=503, content={"verified": False, "reason": "invalid verifier response"})
    result = {"verified": bool(v.get("verified"))}
    for key in ("keyid_expected", "keyids_trusted", "pae_sha256"):
        if key in v: result[key] = v[key]
    if result["verified"]: _khipu_bump("szl_khipu_verify_verified_total")
    return JSONResponse(result)
@app.get("/khipu/pubkey")
def khipu_pubkey():
    if szl_dsse is None:
        return Response("szl_dsse unavailable", status_code=503, media_type="text/plain")
    try:
        return Response(szl_dsse.active_public_key_pem(), media_type="text/plain")
    except Exception:
        _KHIPU_LOGGER.exception("khipu public key retrieval failed")
        return Response("public key unavailable", status_code=503, media_type="text/plain")
@app.middleware("http")
async def szl_http_counter(request: Request, call_next):
    _khipu_bump("szl_http_requests_total")
    return await call_next(request)
@app.get("/metrics")
def szl_metrics():
    with _KHIPU_LOCK: counters = dict(_KHIPU_COUNTERS)
    lines = ['# TYPE szl_build_info gauge', f'szl_build_info{{flagship="sentra",python="{sys.version.split()[0]}"}} 1',
             '# TYPE szl_process_start_time_seconds gauge', f'szl_process_start_time_seconds {_KHIPU_PROCESS_START}']
    for name, value in counters.items():
        lines.extend((f"# TYPE {name} counter", f"{name} {value}"))
    return Response("\n".join(lines) + "\n", media_type="text/plain")
'''


def missing_routes(app: str) -> list[str]:
    """Every required route that the app source does not declare exactly once."""
    missing = []
    for method, path in REQUIRED_ROUTES:
        pattern = r'^@app\.' + method + r'\("' + re.escape(path) + r'"\)\s*$'
        if len(re.findall(pattern, app, flags=re.MULTILINE)) != 1:
            missing.append(method.upper() + " " + path)
    return missing


def augment_app(app: str) -> str:
    if APP_SUFFIX in app:
        raise ValueError("Sentra Khipu runtime already installed")
    if any(len(re.findall(r'^@app\.' + m + r'\("' + re.escape(p) + r'"\)', app, flags=re.MULTILINE)) for m, p in REQUIRED_ROUTES):
        raise ValueError("base app already declares a Khipu runtime route")
    out = app.rstrip("\n") + "\n" + APP_SUFFIX
    if missing_routes(out):
        raise ValueError("Sentra Khipu runtime is incomplete: " + ", ".join(missing_routes(out)))
    return out


def augment_docker(docker: str) -> str:
    if docker.count(BASE_COPY) != 1:
        raise ValueError("Sentra Dockerfile does not have exactly one base COPY line")
    return docker.replace(BASE_COPY, SENTRA_COPY, 1)


def augment_requirements(req: str) -> str:
    names = {re.split(r"[=<>!~\[ ]", line.strip(), maxsplit=1)[0].lower()
             for line in req.splitlines() if line.strip() and not line.lstrip().startswith("#")}
    if "cryptography" in names:
        raise ValueError("base requirements already pin cryptography; review the Sentra pin")
    return req.rstrip("\n") + "\n" + CRYPTOGRAPHY_PIN + "\n"


def runtime_violations(files: dict[str, bytes]) -> list[str]:
    """Why a rendered Sentra payload would break the Khipu runtime (empty = ok)."""
    problems = []
    try:
        app = files["app.py"].decode("utf-8")
        docker = files["Dockerfile"].decode("utf-8")
        req = files["requirements.txt"].decode("utf-8")
    except (KeyError, UnicodeDecodeError) as exc:
        return ["unreadable runtime file: " + type(exc).__name__]
    problems += ["missing route " + r for r in missing_routes(app)]
    if APP_SUFFIX not in app:
        problems.append("app.py lacks the reviewed Khipu runtime block")
    if docker.count(SENTRA_COPY) != 1:
        problems.append("Dockerfile does not COPY the szl_dsse runtime modules")
    if CRYPTOGRAPHY_PIN not in req.splitlines():
        problems.append("requirements.txt lacks " + CRYPTOGRAPHY_PIN)
    return problems


def assert_runtime(files: dict[str, bytes]) -> None:
    problems = runtime_violations(files)
    if problems:
        raise ValueError("Sentra Khipu runtime contract violated: " + "; ".join(problems))
