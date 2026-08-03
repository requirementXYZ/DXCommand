"""Localhost is not authentication.

Binding to 127.0.0.1 stops remote hosts, but any process on the machine - and
any web page the operator has open, via the browser - can still reach the API.
Without protection a visited web site could POST to http://localhost:8073 and
retune the radio, rewrite the configuration or shut the app down.

Three defences, all cheap:

* **Host allow-list** - blocks DNS-rebinding, where a hostile name resolves to
  127.0.0.1 so the browser treats the attacker's origin as ours.
* **Origin check** - cross-site requests carry an Origin the browser sets and
  script cannot forge; anything not our own origin is refused.
* **Per-launch token** - a random secret injected into the page we serve.
  Same-origin script can read it; cross-origin script cannot read our HTML,
  so it can never present the header. Required on every mutating request.

Read-only GETs stay open so tools like the tray's health probe keep working.
"""
from __future__ import annotations

import os
import secrets
from pathlib import Path
from urllib.parse import urlsplit

TOKEN_HEADER = "x-dx-token"
TOKEN_FILENAME = ".dxtoken"

# Methods that can change something. GETs are read-only by design.
MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def new_token() -> str:
    return secrets.token_urlsafe(32)


def write_token_file(data_dir: Path, token: str) -> Path:
    """Publish the token for local helpers (the tray) that are not a web page.

    Same-user file permissions are the boundary here, exactly as Jupyter does
    with its connection files.
    """
    path = data_dir / TOKEN_FILENAME
    path.write_text(token, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def read_token_file(data_dir: Path) -> str:
    try:
        return (data_dir / TOKEN_FILENAME).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def allowed_hosts(port: int) -> set[str]:
    names = ("localhost", "127.0.0.1", "[::1]", "::1")
    hosts = {f"{n}:{port}" for n in names}
    hosts.update(names)          # Host may omit the default-looking port
    return hosts


def host_allowed(host_header: str | None, port: int) -> bool:
    """Reject anything but a loopback Host (DNS-rebinding defence)."""
    if not host_header:
        return False
    return host_header.strip().lower() in allowed_hosts(port)


def origin_allowed(origin: str | None, port: int) -> bool:
    """No Origin (same-origin GET, curl, the tray) is fine; a foreign one is not."""
    if not origin:
        return True
    if origin == "null":         # sandboxed iframe / file:// - never ours
        return False
    parts = urlsplit(origin)
    if parts.scheme not in ("http", "https"):
        return False
    return host_allowed(parts.netloc, port)


def token_valid(supplied: str | None, expected: str) -> bool:
    if not supplied or not expected:
        return False
    return secrets.compare_digest(supplied, expected)


def requires_token(method: str, path: str) -> bool:
    """Mutating requests need the token; reads and the health probe do not.

    /heartbeat is exempt so the tray (and any watchdog probe) can confirm the
    server is alive without holding the secret. It changes no state beyond
    postponing the idle shutdown.
    """
    if path.rstrip("/") == "/heartbeat":
        return False
    return method.upper() in MUTATING_METHODS
