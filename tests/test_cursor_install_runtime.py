#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# (c) 2026 Lutar, Stephen P. - SZL Holdings - ORCID 0009-0001-0110-4173
"""Behavioral tests for .cursor/install.sh.

Executes the real installer script through bash against temporary fake
repositories (including a path with spaces) with stubbed python3/python/pip/
pnpm/sudo on PATH. No real network, package installation, privilege
escalation, GPU, or background processes are exercised.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL_SH = REPO_ROOT / ".cursor" / "install.sh"
REQUIREMENTS_NAME = "requirements-runtime.txt"

_STUB_PYTHON3 = """#!/usr/bin/env bash
# Stub python3: logs the call, fakes venv creation, never imports/installs.
log() {
  printf '%s\\t' "$0" >> "$STUB_CALL_LOG"
  printf '%s\\t' "$@" >> "$STUB_CALL_LOG"
  printf '\\n' >> "$STUB_CALL_LOG"
}
log "$@"
case "$*" in
  *import*ensurepip,*)   # python3 -c 'import ensurepip, venv' probe
    exit "${A11OY_STUB_IMPORT_FAIL:-0}"
    ;;
  *-m*venv*)             # python3 -m venv <dir>  ->  fake a reusable venv
    mkdir -p .venv/bin
    printf '#!/usr/bin/env bash\\nexport STUB_VENV_ACTIVE=1\\n' > .venv/bin/activate
    printf '#!/usr/bin/env bash\\n' > .venv/bin/python
    chmod +x .venv/bin/python
    exit 0
    ;;
  *)
    exit 0
    ;;
esac
"""

_STUB_PYTHON = """#!/usr/bin/env bash
# Stub python: logs the call, never runs real pip.
log() {
  printf '%s\\t' "$0" >> "$STUB_CALL_LOG"
  printf '%s\\t' "$@" >> "$STUB_CALL_LOG"
  printf '\\n' >> "$STUB_CALL_LOG"
}
log "$@"
case "$*" in
  *-m*pip*)
    if [ "${STUB_VENV_ACTIVE:-}" != "1" ]; then
      echo "stub python invoked without venv activation" >&2
      exit 2
    fi
    ;;
esac
exit 0
"""

_STUB_PIP = """#!/usr/bin/env bash
# Stub pip: logs the call, never installs anything.
log() {
  printf '%s\\t' "$0" >> "$STUB_CALL_LOG"
  printf '%s\\t' "$@" >> "$STUB_CALL_LOG"
  printf '\\n' >> "$STUB_CALL_LOG"
}
log "$@"
if [ "${STUB_VENV_ACTIVE:-}" != "1" ]; then
  echo "stub pip invoked without venv activation" >&2
  exit 2
fi
if [ -n "${STUB_PIP_CAPTURE_FILE:-}" ]; then
  shift
  while [ $# -gt 0 ]; do
    case "$1" in
      -r)
        shift
        if [ $# -gt 0 ]; then
          requirements_path="$1"
          while IFS= read -r line || [ -n "$line" ]; do
            printf '%s\\n' "$line" >> "$STUB_PIP_CAPTURE_FILE"
          done < "$requirements_path"
        fi
        ;;
      *)
        ;;
    esac
    shift
  done
fi
exit 0
"""

_STUB_PNPM = """#!/usr/bin/env bash
# Stub pnpm: logs the call, never runs a frozen workspace install.
log() {
  printf '%s\\t' "$0" >> "$STUB_CALL_LOG"
  printf '%s\\t' "$@" >> "$STUB_CALL_LOG"
  printf '\\n' >> "$STUB_CALL_LOG"
}
log "$@"
exit 0
"""

_STUB_SUDO = """#!/usr/bin/env bash
# Stub sudo: logs the call and refuses to run anything real.
log() {
  printf '%s\\t' "$0" >> "$STUB_CALL_LOG"
  printf '%s\\t' "$@" >> "$STUB_CALL_LOG"
  printf '\\n' >> "$STUB_CALL_LOG"
}
log "$@"
exit 0
"""


def _write_stubs(repo: Path, fail_import: bool, with_pnpm: bool = True) -> Path:
    bin_dir = repo / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name, text in (
        ("python3", _STUB_PYTHON3),
        ("python", _STUB_PYTHON),
        ("pip", _STUB_PIP),
        ("sudo", _STUB_SUDO),
    ):
        p = bin_dir / name
        p.write_text(text)
        p.chmod(0o755)
    if with_pnpm:
        p = bin_dir / "pnpm"
        p.write_text(_STUB_PNPM)
        p.chmod(0o755)
    return bin_dir


def _run_installer(
    repo: Path,
    fail_import: bool,
    with_pnpm: bool = True,
) -> subprocess.CompletedProcess:
    # Copy the real installer into the fake repo so its BASH_SOURCE-derived
    # REPO_ROOT resolves to this temporary repo (paths with spaces included).
    target = repo / ".cursor" / "install.sh"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(INSTALL_SH.read_text())
    target.chmod(0o755)
    bin_dir = _write_stubs(repo, fail_import, with_pnpm)

    # Resolve real harmless utility locations before restricting PATH.
    bash_path = shutil.which("bash")
    dirname_path = shutil.which("dirname")
    mkdir_path = shutil.which("mkdir")
    chmod_path = shutil.which("chmod")
    if not all([bash_path, dirname_path, mkdir_path, chmod_path]):
        raise RuntimeError("required host utility missing from PATH")

    # Symlink the small set of real utilities the installer/stubs need.
    util_dir = repo / "util"
    util_dir.mkdir(parents=True, exist_ok=True)
    for name, src in (
        ("bash", bash_path),
        ("dirname", dirname_path),
        ("mkdir", mkdir_path),
        ("chmod", chmod_path),
    ):
        link = util_dir / name
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(src)

    # Hermetic subprocess environment: private stub bin + real utilities only.
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{util_dir}",
        "STUB_CALL_LOG": str(repo / ".install-calls.log"),
        "A11OY_STUB_IMPORT_FAIL": "1" if fail_import else "0",
        "STUB_PIP_CAPTURE_FILE": str(repo / ".pip-read-requirements.txt"),
    }

    return subprocess.run(
        [bash_path, str(target)],
        cwd=repo,
        env=env,
        text=True,
        capture_output=True,
        timeout=10,
    )


def _calls(repo: Path) -> list[list[str]]:
    log = repo / ".install-calls.log"
    if not log.exists():
        return []
    out = []
    for line in log.read_text().splitlines():
        fields = line.split("\t")
        while fields and fields[-1] == "":
            fields.pop()
        if fields:
            out.append(fields)
    return out


def _field(calls: list[list[str]], exe: str, needle: str) -> list[str] | None:
    for c in calls:
        if Path(c[0]).name == exe and needle in c:
            return c
    return None


def test_missing_requirements_fails_before_any_installation_effect(tmp_path: Path) -> None:
    repo = tmp_path / "canary repo"
    repo.mkdir(parents=True)
    # Deliberately no requirements-runtime.txt.
    result = _run_installer(repo, fail_import=False)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "requirements-runtime.txt" in result.stderr
    assert "aborting before any installation side effect" in result.stderr
    assert _calls(repo) == [], _calls(repo)
    assert not (repo / ".venv").exists()


def test_missing_requirements_directory_is_early_rejection(tmp_path: Path) -> None:
    repo = tmp_path / "canary repo 2"
    repo.mkdir(parents=True)
    # A directory named requirements-runtime.txt must also abort early.
    (repo / REQUIREMENTS_NAME).mkdir(parents=True, exist_ok=True)
    result = _run_installer(repo, fail_import=False)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "requirements-runtime.txt" in result.stderr
    assert "aborting before any installation side effect" in result.stderr
    assert _calls(repo) == [], _calls(repo)
    assert not (repo / ".venv").exists()


def test_canonical_requirements_consumed_with_pytest(tmp_path: Path) -> None:
    repo = tmp_path / "a repo with spaces"
    repo.mkdir(parents=True)
    contents = "fastapi==0.168.3\nuvicorn[standard]==0.58.0\n"
    (repo / REQUIREMENTS_NAME).write_text(contents)
    capture_file = repo / ".pip-read-requirements.txt"
    result = _run_installer(repo, fail_import=False)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(repo)
    expected_path = str(repo / REQUIREMENTS_NAME)
    pip_call = _field(calls, "pip", "-r")
    assert pip_call is not None, calls
    assert "-r" in pip_call and "pytest" in pip_call
    idx = pip_call.index("-r")
    assert pip_call[idx + 1] == expected_path, pip_call
    # The file passed to pip is exactly the canonical contents we wrote.
    assert Path(pip_call[idx + 1]).read_text() == contents
    # The pip stub captured the actual bytes read at invocation time.
    assert capture_file.read_text() == contents
    # pip upgrade is preserved: python -m pip install --upgrade pip
    upgrade = _field(calls, "python", "--upgrade")
    assert upgrade is not None and "pip" in upgrade, calls
    assert (repo / ".venv" / "bin" / "python").exists()

    # Changed canonical contents must be consumed, not hardcoded pins.
    changed = "fastapi==9.9.9\n"
    (repo / REQUIREMENTS_NAME).write_text(changed)
    capture_file.unlink(missing_ok=True)
    result2 = _run_installer(repo, fail_import=False)
    assert result2.returncode == 0, result2.stdout + result2.stderr
    calls2 = _calls(repo)
    pip_call2 = _field(calls2, "pip", "-r")
    assert pip_call2 is not None, calls2
    idx2 = pip_call2.index("-r")
    assert pip_call2[idx2 + 1] == expected_path, pip_call2
    assert Path(pip_call2[idx2 + 1]).read_text() == changed
    assert capture_file.read_text() == changed


def test_pnpm_frozen_lockfile_and_missing_pnpm_warning(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    (repo / REQUIREMENTS_NAME).write_text("fastapi==0.168.3\n")
    result = _run_installer(repo, fail_import=False, with_pnpm=True)
    assert result.returncode == 0, result.stdout + result.stderr
    pnpm_call = _field(_calls(repo), "pnpm", "install")
    assert pnpm_call is not None and "--frozen-lockfile" in pnpm_call, _calls(repo)

    repo2 = tmp_path / "repo no pnpm"
    repo2.mkdir(parents=True)
    (repo2 / REQUIREMENTS_NAME).write_text("fastapi==0.168.3\n")
    result2 = _run_installer(repo2, fail_import=False, with_pnpm=False)
    assert result2.returncode == 0, result2.stdout + result2.stderr
    assert "WARNING: pnpm not found" in result2.stderr


def test_pnpm_sentinel_in_parent_path_never_invoked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sentinel_dir = tmp_path / "parent bin"
    sentinel_dir.mkdir()
    sentinel = sentinel_dir / "pnpm"
    sentinel.write_text('#!/usr/bin/env bash\n: > "${0}.called"\nexit 3\n')
    sentinel.chmod(0o755)
    marker = sentinel.with_name("pnpm.called")
    monkeypatch.setenv(
        "PATH", f"{sentinel_dir}{os.pathsep}{os.environ.get('PATH', '')}"
    )
    assert shutil.which("pnpm") == str(sentinel)

    repo = tmp_path / "repo sentinel"
    repo.mkdir()
    (repo / REQUIREMENTS_NAME).write_text("fastapi==0.168.3\n")
    result = _run_installer(repo, fail_import=False, with_pnpm=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "WARNING: pnpm not found" in result.stderr
    assert not marker.exists()
    calls = _calls(repo)
    assert not any(Path(c[0]).name == "pnpm" for c in calls), calls


def test_venv_reuse_avoids_recreation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    (repo / REQUIREMENTS_NAME).write_text("fastapi==0.168.3\n")
    first = _run_installer(repo, fail_import=False)
    assert first.returncode == 0, first.stdout + first.stderr
    second = _run_installer(repo, fail_import=False)
    assert second.returncode == 0, second.stdout + second.stderr
    venv_calls = [c for c in _calls(repo) if "-m" in c and "venv" in c]
    assert len(venv_calls) == 1, venv_calls


def test_conditional_ensurepip_venv_triggers_apt_only_when_needed(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    (repo / REQUIREMENTS_NAME).write_text("fastapi==0.168.3\n")
    # ensurepip/venv reported missing -> conditional apt path must run via sudo.
    result = _run_installer(repo, fail_import=True)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(repo)
    sudo_calls = [c for c in calls if Path(c[0]).name == "sudo"]
    flat = [arg for c in sudo_calls for arg in c[1:]]
    assert "apt-get" in flat, calls
    assert any("update" in c and "apt-get" in c for c in sudo_calls), calls
    assert any("install" in c and "apt-get" in c for c in sudo_calls), calls
    # Venv creation and the requirements install still proceed after the stubbed apt.
    assert any("-m" in c and "venv" in c for c in calls), calls
    assert _field(calls, "pip", "-r") is not None, calls

    repo2 = tmp_path / "repo ok"
    repo2.mkdir(parents=True)
    (repo2 / REQUIREMENTS_NAME).write_text("fastapi==0.168.3\n")
    result2 = _run_installer(repo2, fail_import=False)
    assert result2.returncode == 0, result2.stdout + result2.stderr
    assert not any(Path(c[0]).name == "sudo" for c in _calls(repo2)), _calls(repo2)
