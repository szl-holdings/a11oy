#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Fail-closed tests for scripts/sign_hf_receipt.py.

Real Fulcio/Rekor verification runs only inside the dispatch job on main. Here
the Sigstore calls are replaced, so these tests cover everything around them:
input pinning, the hash gate, the no-placeholder refusal, and the byte-for-byte
binding between the signed subject and the file.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json

import pytest

import szl_formulas
from scripts import sign_hf_receipt as h

REV = "0f731318b9fca1ec806d94ba32e618f5fe2595ca"
SRC = "c3407b1aa0d2c0b2c8f3a51c5d1e1a7b9e0f1a2b"
REPO = "SZLHOLDINGS/frontier-54-runs"
PATH = "receipts/heldout-v2/cloud-cpu-n2-20261229T0004Z/manifest.json"
IDENT = "https://github.com/szl-holdings/a11oy/.github/workflows/sign-hf-receipt.yml@refs/heads/main"
DATA = b'{"kind": "example manifest"}\n'


def payload(data=DATA, **over):
    kw = dict(repo_type="dataset", repo=REPO, revision=REV, path=PATH, file_bytes=data,
              workflow_identity=IDENT, github_repository="szl-holdings/a11oy", source_revision=SRC)
    kw.update(over)
    return h.subject_payload(**kw)


def fake_envelope(signed, *, name=None, log_index="42"):
    name = name or h.hf_uri("dataset", REPO, REV, PATH)
    statement = {
        "_type": h.IN_TOTO_STATEMENT_TYPE,
        "subject": [{"name": name, "digest": {"sha256": hashlib.sha256(signed).hexdigest()}}],
        "predicateType": h.GOVERNANCE_PREDICATE_TYPE,
        "predicate": {"dsse_payload_type": h.PAYLOAD_TYPE,
                      "payload_b64": base64.b64encode(signed).decode(), "doctrine": "v11"},
    }
    dsse = {"payloadType": h.IN_TOTO_PAYLOAD_TYPE,
            "payload": base64.b64encode(json.dumps(statement).encode()).decode(),
            "signatures": [{"keyid": "", "sig": "MEUCIQ"}]}
    return dict(dsse, _mode="SIGSTORE-KEYLESS",
                _sigstore={"bundle": {"dsseEnvelope": dict(dsse),
                                      "verificationMaterial": {"tlogEntries": [{"logIndex": log_index}]}}})


def loc_args(extra):
    return ["--repo-type", "dataset", "--repo", REPO, "--revision", REV, "--path", PATH] + extra


def signer_args(file):
    return ["--file", str(file), "--identity", IDENT, "--github-repository", "szl-holdings/a11oy",
            "--source-revision", SRC]


@pytest.mark.parametrize("repo_type,repo,rev,path", [
    ("space", REPO, REV, PATH),
    ("dataset", "someone-else/frontier-54-runs", REV, PATH),
    ("dataset", "SZLHOLDINGS/../x", REV, PATH),
    ("dataset", REPO, "main", PATH),
    ("dataset", REPO, REV[:12], PATH),
    ("dataset", REPO, REV.upper(), PATH),
    ("dataset", REPO, REV, "../secrets.json"),
    ("dataset", REPO, REV, "/etc/passwd"),
    ("dataset", REPO, REV, ".git/config"),
    ("dataset", REPO, REV, "receipts//manifest.json"),
    ("dataset", REPO, REV, "receipts/a b.json"),
    ("dataset", REPO, REV, "receipts/x?download=1"),
])
def test_location_refuses_anything_unpinned_or_outside_the_estate(repo_type, repo, rev, path):
    with pytest.raises(h.Refusal):
        h.validate_location(repo_type, repo, rev, path)


def test_resolve_url_pins_the_commit_and_quotes_the_path():
    assert h.resolve_url("dataset", REPO, REV, PATH) == (
        f"https://huggingface.co/datasets/{REPO}/resolve/{REV}/{PATH}")
    assert h.resolve_url("model", "SZLHOLDINGS/m", REV, "a=b.json") == (
        f"https://huggingface.co/SZLHOLDINGS/m/resolve/{REV}/a%3Db.json")


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Opener:
    def __init__(self, body):
        self.body = body

    def open(self, req, timeout):
        return _Resp(self.body)


def test_fetch_hashes_what_it_writes(tmp_path):
    out = tmp_path / "f"
    digest, size = h.fetch("https://x", out, opener=_Opener(DATA))
    assert (digest, size) == (hashlib.sha256(DATA).hexdigest(), len(DATA))
    assert out.read_bytes() == DATA


def test_fetch_refuses_oversize_and_leaves_nothing(tmp_path):
    out = tmp_path / "f"
    with pytest.raises(h.Refusal):
        h.fetch("https://x", out, max_bytes=8, opener=_Opener(DATA))
    assert not out.exists()


def test_fetch_never_overwrites(tmp_path):
    out = tmp_path / "f"
    out.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        h.fetch("https://x", out, opener=_Opener(DATA))
    assert out.read_bytes() == b"old"


def test_redirect_away_from_https_is_refused():
    with pytest.raises(h.Refusal):
        h._HttpsOnlyRedirects().redirect_request(None, None, 302, "", {}, "http://evil.example/f")


def test_subject_is_deterministic_and_carries_the_limited_claim():
    a, b = payload(), payload()
    assert a == b
    s = json.loads(a)
    assert s["file"] == {"sha256": hashlib.sha256(DATA).hexdigest(), "size_bytes": len(DATA)}
    assert s["hf"]["uri"] == f"hf://datasets/{REPO}@{REV}/{PATH}"
    assert "does not attest that the contents are true" in s["claim"].lower()
    assert payload(data=DATA + b" ") != a


def test_sign_refuses_hash_mismatch_before_touching_the_signer(tmp_path, monkeypatch, capsys):
    f = tmp_path / "f"
    f.write_bytes(DATA)
    calls = []
    monkeypatch.setattr(szl_formulas, "dsse_envelope_real",
                        lambda p, *a, **k: calls.append(p) or fake_envelope(p))
    rc = h.main(["sign"] + loc_args(signer_args(f) + ["--sha256", "0" * 64, "--out-dir", str(tmp_path / "o")]))
    assert rc == 1
    assert calls == []
    assert "sha256 mismatch" in capsys.readouterr().err
    assert not (tmp_path / "o").exists()


def test_sign_without_oidc_refuses_and_writes_no_placeholder(tmp_path, monkeypatch):
    f = tmp_path / "f"
    f.write_bytes(DATA)
    monkeypatch.setattr(szl_formulas, "_detect_oidc_token", lambda *a, **k: None)
    out = tmp_path / "o"
    rc = h.main(["sign"] + loc_args(signer_args(f) + ["--sha256", hashlib.sha256(DATA).hexdigest(),
                                                      "--out-dir", str(out)]))
    assert rc == 2
    assert not out.exists() or not any(out.iterdir())


def test_sign_refuses_a_non_keyless_envelope(tmp_path, monkeypatch):
    f = tmp_path / "f"
    f.write_bytes(DATA)
    monkeypatch.setattr(szl_formulas, "dsse_envelope_real", lambda *a, **k: {"_mode": "PLACEHOLDER"})
    out = tmp_path / "o"
    rc = h.main(["sign"] + loc_args(signer_args(f) + ["--sha256", hashlib.sha256(DATA).hexdigest(),
                                                      "--out-dir", str(out)]))
    assert rc == 2
    assert not out.exists() or not any(out.iterdir())


def test_sign_writes_once_and_verify_binds_file_location_and_signer(tmp_path, monkeypatch):
    f = tmp_path / "f"
    f.write_bytes(DATA)
    seen = {}

    def fake_sign(p, payload_type, *, subject_name):
        seen.update(payload=p, payload_type=payload_type, subject=subject_name)
        return fake_envelope(p, name=subject_name)

    monkeypatch.setattr(szl_formulas, "dsse_envelope_real", fake_sign)
    out = tmp_path / "o"
    args = ["sign"] + loc_args(signer_args(f) + ["--sha256", hashlib.sha256(DATA).hexdigest(), "--out-dir", str(out)])
    assert h.main(args) == 0
    assert seen["payload"] == payload() and seen["payload_type"] == h.PAYLOAD_TYPE
    receipts = list(out.iterdir())
    assert [r.name for r in receipts] == [f"{hashlib.sha256(payload()).hexdigest()}.dsse.json"]
    assert h.main(args) == 1  # never overwrites an existing receipt

    calls = []
    monkeypatch.setattr(szl_formulas, "verify_dsse_real", lambda env, **kw: calls.append(kw) or {"verified": True})
    assert h.main(["verify", str(receipts[0])] + loc_args(signer_args(f))) == 0
    assert calls == [{"identity": IDENT, "issuer": h.OIDC_ISSUER}]

    f.write_bytes(DATA + b" ")
    assert h.main(["verify", str(receipts[0])] + loc_args(signer_args(f))) == 1
    f.write_bytes(DATA)
    other = ["--repo-type", "dataset", "--repo", REPO, "--revision", REV, "--path", PATH + ".bak"]
    assert h.main(["verify", str(receipts[0])] + other + signer_args(f)) == 1
    wrong_ident = signer_args(f)
    wrong_ident[3] = IDENT.replace("@refs/heads/main", "@refs/heads/dev")
    assert h.main(["verify", str(receipts[0])] + loc_args(wrong_ident)) == 1


def test_verify_refuses_placeholder_before_checking_anything(tmp_path, monkeypatch):
    env = fake_envelope(payload())
    env["_mode"] = "PLACEHOLDER"
    p = tmp_path / "r.dsse.json"
    p.write_text(json.dumps(env))
    f = tmp_path / "f"
    f.write_bytes(DATA)
    monkeypatch.setattr(szl_formulas, "verify_dsse_real", lambda *a, **k: pytest.fail("must not verify"))
    assert h.main(["verify", str(p)] + loc_args(signer_args(f))) == 1


def test_verify_fails_when_sigstore_verification_raises(tmp_path, monkeypatch):
    p = tmp_path / "r.dsse.json"
    p.write_text(json.dumps(fake_envelope(payload())))
    f = tmp_path / "f"
    f.write_bytes(DATA)

    def bad(*a, **k):
        raise ValueError("certificate identity mismatch")

    monkeypatch.setattr(szl_formulas, "verify_dsse_real", bad)
    assert h.main(["verify", str(p)] + loc_args(signer_args(f))) == 1


def test_binding_accepts_the_exact_subject():
    h.check_binding(fake_envelope(payload()), payload(), h.hf_uri("dataset", REPO, REV, PATH))


def test_binding_refuses_spliced_outer_payload():
    env = fake_envelope(payload())
    env["payload"] = fake_envelope(payload(data=b"other"))["payload"]
    with pytest.raises(h.Refusal):
        h.check_binding(env, payload(), h.hf_uri("dataset", REPO, REV, PATH))


def test_binding_refuses_swapped_payload_even_when_the_digest_matches():
    env = fake_envelope(payload())
    st = json.loads(base64.b64decode(env["payload"]))
    st["predicate"]["payload_b64"] = base64.b64encode(payload(data=b"other")).decode()
    env["payload"] = base64.b64encode(json.dumps(st).encode()).decode()
    env["_sigstore"]["bundle"]["dsseEnvelope"]["payload"] = env["payload"]
    with pytest.raises(h.Refusal):
        h.check_binding(env, payload(), h.hf_uri("dataset", REPO, REV, PATH))


def test_binding_refuses_wrong_subject_name():
    with pytest.raises(h.Refusal):
        h.check_binding(fake_envelope(payload(), name="hf://datasets/x@y/z"), payload(),
                        h.hf_uri("dataset", REPO, REV, PATH))


def test_binding_refuses_wrong_predicate_type():
    env = fake_envelope(payload())
    st = json.loads(base64.b64decode(env["payload"]))
    st["predicateType"] = "https://example.invalid/other"
    env["payload"] = base64.b64encode(json.dumps(st).encode()).decode()
    env["_sigstore"]["bundle"]["dsseEnvelope"]["payload"] = env["payload"]
    with pytest.raises(h.Refusal):
        h.check_binding(env, payload(), h.hf_uri("dataset", REPO, REV, PATH))


def test_binding_refuses_two_subjects():
    env = fake_envelope(payload())
    st = json.loads(base64.b64decode(env["payload"]))
    st["subject"] = st["subject"] * 2
    env["payload"] = base64.b64encode(json.dumps(st).encode()).decode()
    env["_sigstore"]["bundle"]["dsseEnvelope"]["payload"] = env["payload"]
    with pytest.raises(h.Refusal):
        h.check_binding(env, payload(), h.hf_uri("dataset", REPO, REV, PATH))


def test_envelope_with_duplicate_keys_is_refused(tmp_path):
    p = tmp_path / "r.dsse.json"
    p.write_text('{"_mode": "SIGSTORE-KEYLESS", "_mode": "PLACEHOLDER"}')
    with pytest.raises(h.Refusal):
        h.load_envelope(p)


@pytest.mark.parametrize("value,ok", [("42", 42), (42, 42), ("0", 0), ("042", None), (True, None),
                                      ("-1", None), (str(1 << 63), None), (None, None)])
def test_rekor_index_parsing(value, ok):
    env = {"_sigstore": {"bundle": {"verificationMaterial": {"tlogEntries": [{"logIndex": value}]}}}}
    if ok is None:
        with pytest.raises(h.Refusal):
            h.rekor_log_index(env)
    else:
        assert h.rekor_log_index(env) == ok


def test_rekor_index_requires_exactly_one_entry():
    env = {"_sigstore": {"bundle": {"verificationMaterial": {"tlogEntries": [{"logIndex": 1}, {"logIndex": 2}]}}}}
    with pytest.raises(h.Refusal):
        h.rekor_log_index(env)


def _restate(env, edit):
    st = json.loads(base64.b64decode(env["payload"]))
    edit(st)
    env["payload"] = base64.b64encode(json.dumps(st).encode()).decode()
    env["_sigstore"]["bundle"]["dsseEnvelope"]["payload"] = env["payload"]
    return env


def test_binding_refuses_wrong_subject_digest():
    env = _restate(fake_envelope(payload()),
                   lambda st: st["subject"][0]["digest"].update(sha256=hashlib.sha256(b"x").hexdigest()))
    with pytest.raises(h.Refusal):
        h.check_binding(env, payload(), h.hf_uri("dataset", REPO, REV, PATH))


def test_binding_refuses_wrong_predicate_payload_type():
    env = _restate(fake_envelope(payload()),
                   lambda st: st["predicate"].update(dsse_payload_type="application/vnd.szl.governance-log+json"))
    with pytest.raises(h.Refusal):
        h.check_binding(env, payload(), h.hf_uri("dataset", REPO, REV, PATH))


def test_binding_refuses_a_bundle_that_is_not_in_toto():
    env = fake_envelope(payload())
    env["payloadType"] = env["_sigstore"]["bundle"]["dsseEnvelope"]["payloadType"] = "text/plain"
    with pytest.raises(h.Refusal):
        h.check_binding(env, payload(), h.hf_uri("dataset", REPO, REV, PATH))


def test_sign_writes_nothing_when_the_rekor_index_is_invalid(tmp_path, monkeypatch):
    f = tmp_path / "f"
    f.write_bytes(DATA)
    monkeypatch.setattr(szl_formulas, "dsse_envelope_real",
                        lambda p, t, *, subject_name: fake_envelope(p, name=subject_name, log_index="-1"))
    out = tmp_path / "o"
    rc = h.main(["sign"] + loc_args(signer_args(f) + ["--sha256", hashlib.sha256(DATA).hexdigest(),
                                                      "--out-dir", str(out)]))
    assert rc == 1
    assert not out.exists() or not any(out.iterdir())
