"""Heartbeat watchdog (CW Studio pattern).

The dashboard page POSTs /heartbeat every few seconds. When the browser
window closes, the beats stop and the server exits, so no orphan process is
left running in the background. Two timers:

  - startup grace: if no page ever connects, exit after GRACE_S (15 min)
  - beat timeout:  once a page has been seen, exit BEAT_TIMEOUT_S (90 s)
    after the last beat

Enabled when running as a packaged app (frozen) or with DXDASH_WATCHDOG=1;
disabled with --stay / DXDASH_STAY=1 (e.g. for headless/server use).
"""
from __future__ import annotations

import os
import sys
import threading
import time

GRACE_S = 900
BEAT_TIMEOUT_S = 90
CHECK_S = 5


class Watchdog:
    def __init__(self, grace_s: int = GRACE_S, timeout_s: int = BEAT_TIMEOUT_S,
                 now=time.time, on_expire=None) -> None:
        self.grace_s = grace_s
        self.timeout_s = timeout_s
        self._now = now
        self._on_expire = on_expire or (lambda: os._exit(0))
        self.started = now()
        self.last_beat: float | None = None

    def beat(self) -> None:
        self.last_beat = self._now()

    def expired(self) -> bool:
        now = self._now()
        if self.last_beat is None:
            return now - self.started > self.grace_s
        return now - self.last_beat > self.timeout_s

    def check(self) -> None:
        if self.expired():
            print("[watchdog] no browser heartbeat - shutting down")
            self._on_expire()

    def run_forever(self) -> None:
        while True:
            time.sleep(CHECK_S)
            self.check()

    def start_thread(self) -> None:
        threading.Thread(target=self.run_forever, name="watchdog",
                         daemon=True).start()


def watchdog_enabled(argv: list[str] | None = None,
                     env: dict | None = None) -> bool:
    argv = sys.argv if argv is None else argv
    env = dict(os.environ) if env is None else env
    if "--stay" in argv or env.get("DXDASH_STAY") == "1":
        return False
    return bool(getattr(sys, "frozen", False)) or env.get("DXDASH_WATCHDOG") == "1"
