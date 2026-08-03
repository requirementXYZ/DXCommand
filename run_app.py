"""DX Command launcher / service entry.

Used three ways:
  python run_app.py            dev launch: server + seamless app window
  DXCommandService.exe         frozen service (PyInstaller): same, and the
                               heartbeat watchdog stops it when the window closes
  DXCommandService.exe --service   started by the tray: server only, the tray
                               opens the window itself

The dashboard opens as a *seamless browser window* (Chromium --app mode: no
tabs, no address bar) using the default browser when it is Chromium-based,
falling back to Edge/Chrome, then to a normal browser tab.
Flags: --service (no window), --stay (disable the heartbeat watchdog).
"""
import logging
import os
import subprocess
import sys
import threading
import webbrowser


def _ensure_streams() -> None:
    """PyInstaller windowed builds have sys.stdout/sys.stderr == None.

    Anything that writes to them then dies - including uvicorn's log
    formatter, which calls sys.stdout.isatty() while configuring itself.
    Point the missing streams at a log file so the app runs *and* problems
    stay diagnosable. Runs at import time, before uvicorn is ever touched.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    path = None
    try:
        from app.config import ROOT
        path = os.path.join(ROOT, "dxcommand.log")
    except Exception:  # noqa: BLE001 - config must never block startup
        path = os.path.join(os.environ.get("TEMP", os.getcwd()), "dxcommand.log")
    try:
        stream = open(path, "a", buffering=1, encoding="utf-8", errors="replace")
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


_ensure_streams()


def default_browser_exe():
    """The default browser exe if it's Chromium-based (supports --app)."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\Shell\Associations"
                r"\UrlAssociations\https\UserChoice") as k:
            progid = winreg.QueryValueEx(k, "ProgId")[0]
        if "Firefox" in progid or "Mozilla" in progid:
            return None
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT,
                            progid + r"\shell\open\command") as k:
            cmd = winreg.QueryValueEx(k, "")[0]
        exe = cmd.split('"')[1] if cmd.startswith('"') else cmd.split(" ")[0]
        return exe if os.path.exists(exe) else None
    except OSError:
        return None


def find_app_browser():
    exe = default_browser_exe()
    if exe:
        return exe
    for p in (r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
              r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
              r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
              r"%LocalAppData%\Google\Chrome\Application\chrome.exe"):
        p = os.path.expandvars(p)
        if os.path.exists(p):
            return p
    return None


def open_app_window(url: str) -> None:
    browser = find_app_browser()
    if browser:
        subprocess.Popen([browser, "--app=" + url,
                          "--window-size=1500,940"])
    else:
        webbrowser.open(url)


def main() -> None:
    import uvicorn
    from app.config import load_config
    from app.main import app

    # Our own logging, so uvicorn's default config - which probes
    # sys.stdout.isatty() for colour support and crashes when there is no
    # console - is never built. log_config=None below disables it entirely.
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    cfg = load_config()
    url = f"http://localhost:{cfg.port}"
    print(f"DX Command starting at {url}  (demo mode: {cfg.demo_mode})")
    if "--service" not in sys.argv and os.environ.get("DXDASH_NO_BROWSER") != "1":
        threading.Timer(1.5, lambda: open_app_window(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=cfg.port, log_config=None)


if __name__ == "__main__":
    main()
