"""Launcher robustness.

Regression cover for the packaged-app crash: PyInstaller windowed builds have
sys.stdout/sys.stderr == None, and uvicorn's default logging config calls
sys.stdout.isatty() while configuring its colour formatter — which killed the
service before it could serve anything.
"""
import io
import re
import sys
from pathlib import Path

import run_app

SOURCE = (Path(__file__).resolve().parent.parent / "run_app.py").read_text(
    encoding="utf-8")


def test_ensure_streams_replaces_missing_stdout(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setenv("TEMP", str(tmp_path))
    run_app._ensure_streams()
    assert sys.stdout is not None and sys.stderr is not None
    # whatever it points at must survive the things that killed the app before
    sys.stdout.isatty()
    print("still alive", file=sys.stdout)


def test_ensure_streams_leaves_working_streams_alone(monkeypatch):
    fake = io.StringIO()
    monkeypatch.setattr(sys, "stdout", fake)
    monkeypatch.setattr(sys, "stderr", fake)
    run_app._ensure_streams()
    assert sys.stdout is fake and sys.stderr is fake


def test_ensure_streams_runs_at_import_before_uvicorn():
    """It must execute at module scope: main() is too late if anything
    imported earlier writes to a missing stream."""
    guard = SOURCE.index("_ensure_streams()\n")
    assert guard < SOURCE.index("def main("), "guard must run at import time"


def test_uvicorn_default_log_config_is_disabled():
    """uvicorn's default config is what calls isatty(); it must stay off."""
    run_call = re.search(r"uvicorn\.run\((.*?)\)", SOURCE, re.S).group(1)
    assert "log_config=None" in run_call
    assert "log_level=" not in run_call, (
        "log_level re-enables uvicorn's default dictConfig")
