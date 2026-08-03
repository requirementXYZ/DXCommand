"""Atomic file writes.

The worked-slot log, the config and the LoTW sync state are all small JSON
files rewritten in place. A plain open("w") truncates first, so a crash, a
power cut or OneDrive grabbing the file mid-write leaves a half-written or
empty file - losing the operator's DXCC state. Write to a sibling temp file
and rename: on Windows os.replace is atomic within a volume.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def write_text_atomic(path: Path, text: str, encoding: str = "utf-8") -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name,
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding=encoding) as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:                            # never leave the temp file behind
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_json_atomic(path: Path, data: Any, indent: int | None = 1) -> None:
    write_text_atomic(path, json.dumps(data, indent=indent))
