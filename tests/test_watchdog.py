from app.watchdog import Watchdog, watchdog_enabled


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(grace=900, timeout=90):
    clock = Clock()
    fired = []
    wd = Watchdog(grace_s=grace, timeout_s=timeout, now=clock,
                  on_expire=lambda: fired.append(1))
    return wd, clock, fired


def test_startup_grace_period():
    wd, clock, fired = make()
    clock.t += 899
    wd.check()
    assert not fired                    # inside grace, no page yet
    clock.t += 2
    wd.check()
    assert fired                        # grace expired with no browser ever


def test_beats_keep_it_alive():
    wd, clock, fired = make()
    for _ in range(20):                 # beats every 60 s for 20 min
        clock.t += 60
        wd.beat()
        wd.check()
    assert not fired


def test_exits_after_beats_stop():
    wd, clock, fired = make()
    wd.beat()
    clock.t += 89
    wd.check()
    assert not fired
    clock.t += 2                        # 91 s since last beat
    wd.check()
    assert fired


def test_browser_reopen_resets():
    wd, clock, fired = make()
    wd.beat()
    clock.t += 80                       # window closed, almost expired
    wd.beat()                           # reopened
    clock.t += 80
    wd.check()
    assert not fired


def test_enabled_flags():
    assert not watchdog_enabled(argv=["x"], env={})                     # dev default
    assert watchdog_enabled(argv=["x"], env={"DXDASH_WATCHDOG": "1"})
    assert not watchdog_enabled(argv=["x", "--stay"],
                                env={"DXDASH_WATCHDOG": "1"})           # --stay wins
    assert not watchdog_enabled(argv=["x"], env={"DXDASH_WATCHDOG": "1",
                                                 "DXDASH_STAY": "1"})
