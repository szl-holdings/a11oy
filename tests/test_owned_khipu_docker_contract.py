from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = ROOT / "Dockerfile"
SERVE = ROOT / "serve.py"

MODEL_REPO = "SZLHOLDINGS/SZL-Khipu-1.5B-GGUF"
MODEL_REVISION = "67d60ec577730747055491640cfb91fc4a4b5d25"
MODEL_FILE = "SZL-Khipu-1.5B-Q4_K_M.gguf"
MODEL_SHA256 = "13c1a1993063e1dff92f7413ccf48eaca6d48efc8801ae9af35961ae3396623a"
MODEL_SIZE = "986047904"
NEMO_REVISION = "810231a531188bb569e3faa17396386eb0a5e260"
WHEEL = "llama_cpp_python-0.3.38-py3-none-manylinux2014_x86_64.manylinux_2_17_x86_64.whl"
WHEEL_SHA256 = "9a27213ff2b65614f3a25d87cf1721829588ed475650e84ded16a8dedb033426"
# The stage selector falls back to the fail-closed default (1) when the global
# ARG reaches the FROM line empty or unset; an empty value would otherwise make
# the reference "llama-build-" and fail the build before any log line.
LLAMA_STAGE_SELECTOR = "FROM llama-build-${A11OY_REQUIRE_LOCAL_LLM:-1} AS llama-build"


def test_dockerfile_uses_pinned_prebuilt_cpu_wheel_not_source_compile() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "ARG A11OY_REQUIRE_LOCAL_LLM=1" in text
    from scripts import fetch_owned_khipu_wheel as transport

    assert transport.WHEEL == WHEEL
    assert transport.EXPECTED_SHA256 == WHEEL_SHA256
    assert transport.EXPECTED_SIZE == 33067224
    assert transport.URL == f"https://github.com/abetlen/llama-cpp-python/releases/download/v0.3.38/{WHEEL}"
    assert f"ARG LLAMA_CPP_WHEEL={WHEEL}" in text.splitlines()
    assert "RUN python3 /tmp/fetch_owned_khipu_wheel.py && rm /tmp/fetch_owned_khipu_wheel.py" in text.splitlines()
    verify = text.split("RUN python3 <<'WHEELCHK'\n", 1)[1].split("\nWHEELCHK", 1)[0]
    assert f'path = "/wheels/{WHEEL}"' in verify.splitlines()
    assert f'assert digest == "{WHEEL_SHA256}", digest' in verify.splitlines()
    assert "assert os.path.getsize(path) == 33067224, os.path.getsize(path)" in verify.splitlines()
    assert "pip wheel --no-cache-dir --no-binary llama-cpp-python" not in text
    assert text.count(LLAMA_STAGE_SELECTOR) == 1
    builder = text.split(LLAMA_STAGE_SELECTOR, 1)[0]
    for forbidden in ("build-essential", "cmake", "ninja-build"):
        assert forbidden not in builder


def test_llama_stage_selector_falls_back_to_fail_closed_default() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    from_lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip().upper().startswith("FROM LLAMA-BUILD-")
    ]
    assert from_lines == [LLAMA_STAGE_SELECTOR]
    assert ":-1}" in from_lines[0]
    # Both selectable stages must still exist, and the default stays fail-closed.
    assert re.search(r"^FROM \S+ AS llama-build-1$", text, re.MULTILINE)
    assert re.search(r"^FROM \S+ AS llama-build-0$", text, re.MULTILINE)
    assert re.search(r"^ARG A11OY_REQUIRE_LOCAL_LLM=1$", text, re.MULTILINE)
    # The stage selector reads the global ARG, which is the one declared before
    # the first FROM; later per-stage redeclarations do not affect it.
    global_scope = re.split(r"^FROM ", text, maxsplit=1, flags=re.MULTILINE)[0]
    assert re.findall(
        r"^ARG A11OY_REQUIRE_LOCAL_LLM(?:=.*)?$", global_scope, re.MULTILINE
    ) == ["ARG A11OY_REQUIRE_LOCAL_LLM=1"]


def test_dockerfile_fetches_only_exact_owned_khipu_q4_artifact() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    for expected in (
        f"ARG A11OY_ALLOY_GGUF_REPO={MODEL_REPO}",
        f"ARG A11OY_ALLOY_GGUF_FILE={MODEL_FILE}",
        f"ARG A11OY_ALLOY_GGUF_REV={MODEL_REVISION}",
        f"ARG A11OY_ALLOY_GGUF_SHA256={MODEL_SHA256}",
        f"ARG A11OY_ALLOY_GGUF_SIZE={MODEL_SIZE}",
        f"A11OY_ALLOY_GGUF=/app/models/{MODEL_FILE}",
        f"A11OY_KHIPU_GGUF=/app/models/{MODEL_FILE}",
    ):
        assert expected in text
    assert "Qwen/Qwen2.5-Coder-0.5B-Instruct-GGUF" not in text


def test_image_installs_exact_nemo_and_copies_cortex() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert f"szl-nemo/archive/{NEMO_REVISION}.tar.gz" in text
    assert "a11oy_governed_cortex.py" in text
    assert re.search(
        r"COPY .*a11oy_governed_cortex\.py.*\./",
        text,
    )


def test_cortex_registers_after_brain_and_before_spa_catchall() -> None:
    text = SERVE.read_text(encoding="utf-8")
    brain = text.index("import szl_brain_api as _szl_brain_api")
    cortex = text.index("import a11oy_governed_cortex as _a11oy_governed_cortex")
    catchall = text.index('@app.get("/{full_path:path}")')
    assert brain < cortex < catchall
    assert "_a11oy_governed_cortex.register(app, ns=\"a11oy\")" in text



def test_private_model_download_uses_ephemeral_build_secret() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "RUN --mount=type=secret,id=A11OY_MODEL_READ_TOKEN,required=false,mode=0400" in text
    assert 'Path("/run/secrets/A11OY_MODEL_READ_TOKEN")' in text
    assert "token=read_token or False" in text
    assert "ARG A11OY_MODEL_READ_TOKEN" not in text
    assert "ENV A11OY_MODEL_READ_TOKEN" not in text
    assert "if status in (401, 403):" in text
    assert "last = \"%s: %s\" % (type(e).__name__, str(e)[:200])" not in text



def test_private_build_download_is_bound_and_401_fails_closed(tmp_path, capsys) -> None:
    import hashlib
    import os
    import sys
    import time
    import types
    from types import SimpleNamespace
    from unittest.mock import patch
    # The fixture executes only the extracted import/download contract. Keep it
    # network-free and independent of the runtime wheel by supplying the one
    # symbol the Docker snippet imports.
    huggingface_hub = types.ModuleType("huggingface_hub")
    huggingface_hub.hf_hub_download = None
    import pytest

    source = DOCKERFILE.read_text(encoding="utf-8").split("python3 <<'GGUFPY'\n", 1)[1].split("\nGGUFPY", 1)[0]
    blob = tmp_path / "synthetic.gguf"
    blob.write_bytes(b"synthetic test fixture")
    expected = {
        "A11OY_REQUIRE_LOCAL_LLM": "1",
        "A11OY_ALLOY_GGUF_REPO": "test-owner/test-model",
        "A11OY_ALLOY_GGUF_FILE": blob.name,
        "A11OY_ALLOY_GGUF_REV": "a" * 40,
        "A11OY_ALLOY_GGUF_SHA256": hashlib.sha256(blob.read_bytes()).hexdigest(),
        "A11OY_ALLOY_GGUF_SIZE": str(blob.stat().st_size),
    }

    class Denied(Exception):
        response = SimpleNamespace(status_code=401)

    for has_secret, denied in ((True, False), (False, False), (True, True)):
        dummy = "synthetic-test-value"
        with patch.dict(sys.modules, {"huggingface_hub": huggingface_hub}), patch.dict(os.environ, expected, clear=True), patch.object(Path, "is_file", return_value=has_secret), patch.object(Path, "read_text", return_value=dummy), patch.object(os, "makedirs"), patch.object(time, "sleep"), patch.object(huggingface_hub, "hf_hub_download", side_effect=Denied(dummy) if denied else None, return_value=str(blob)) as fetch:
            with pytest.raises(SystemExit) as result:
                exec(compile(source, "<gguf-build-fixture>", "exec"), {})
            assert result.value.code == (1 if denied else 0)
            fetch.assert_called_once_with(repo_id=expected["A11OY_ALLOY_GGUF_REPO"], filename=blob.name, revision=expected["A11OY_ALLOY_GGUF_REV"], local_dir="/app/models", token=dummy if has_secret else False)
        captured = capsys.readouterr()
        assert dummy not in captured.out + captured.err


def test_build_workflows_supply_the_model_read_secret() -> None:
    # The Dockerfile mount is inert unless the build workflows pass the secret.
    # Pinning both halves together keeps the private-model download from
    # silently regressing to an unauthenticated 401 on every strict build.
    secret_line = "A11OY_MODEL_READ_TOKEN=${{ secrets.A11OY_MODEL_READ_TOKEN }}"
    for name in ("docker-build.yml", "ghcr-build-push.yml"):
        workflow = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        assert "secrets: |" in workflow, name
        assert secret_line in workflow, name


def test_reviewed_wheel_run_rejects_changed_digest_and_length() -> None:
    from scripts.build_gdw_installed_source_manifest import (
        InstalledSourceError, _instructions,
    )

    raw = DOCKERFILE.read_bytes()
    _instructions(raw)
    for before, after in (
        (WHEEL_SHA256.encode(), b"0" * 64),
        (b"== 33067224", b"== 33067225"),
    ):
        assert before in raw
        try:
            _instructions(raw.replace(before, after, 1))
        except InstalledSourceError as exc:
            assert exc.code == "UNREVIEWED_DOCKER_RUN"
        else:
            raise AssertionError("unreviewed wheel verification RUN was admitted")
