"""Packaging invariants.

The version used to be written out in three places; drift between them ships
an installer whose Add/Remove entry disagrees with the app.
"""
import re
from pathlib import Path

import pytest

import app

ROOT = Path(__file__).resolve().parent.parent


def test_version_has_a_single_source():
    """build.ps1 must read the version, and the WiX file must take it as a
    preprocessor variable - neither may hard-code one."""
    build = (ROOT / "installer" / "build.ps1").read_text(encoding="utf-8")
    wxs = (ROOT / "installer" / "DXCommand.wxs").read_text(encoding="utf-8")

    assert "__version__" in build, "build.ps1 should read app/__init__.py"
    assert not re.search(r"\$version\s*=\s*'[\d.]+'", build), \
        "build.ps1 hard-codes a version"
    assert 'Version="$(var.Version)"' in wxs, "wxs hard-codes a version"
    assert "-d Version=$version" in build, "wxs is not given the version"


def test_version_looks_sane():
    assert re.fullmatch(r"\d+\.\d+\.\d+", app.__version__)


def test_runtime_requirements_are_pinned():
    """Reproducible builds: every runtime dependency pinned with ==."""
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        assert "==" in line, f"unpinned runtime dependency: {line}"


def test_dev_tools_are_not_runtime_dependencies():
    runtime = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    for tool in ("pytest", "ruff", "pyinstaller", "pip-audit"):
        assert tool not in runtime, f"{tool} belongs in requirements-dev.txt"


def test_ci_guards_against_stale_binaries():
    """The stale-binary incident: CI must build and actually run the app."""
    path = ROOT / ".github" / "workflows" / "ci.yml"
    if not path.exists():
        # Pushing a workflow needs a token with the `workflow` scope, so the
        # file may not be in a clone yet. See CONTRIBUTING.md.
        pytest.skip("no CI workflow in this checkout")
    ci = path.read_text(encoding="utf-8")
    assert "build_exe.bat" in ci
    assert "/heartbeat" in ci, "CI must probe that the packaged app serves"
    assert "stale" in ci.lower(), "CI must check the binary was rebuilt"
