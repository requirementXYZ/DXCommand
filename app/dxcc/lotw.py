"""LoTW direct sync: pull worked and confirmed QSOs straight from ARRL's
Logbook of the World, no ADIF export needed.

Uses the documented user-query endpoint
  https://lotw.arrl.org/lotwuser/lotwreport.adi
authenticated with the operator's LoTW *website* username/password (the same
credentials every logging program uses for LoTW download). Two reports:
  qso_qsl=no  -> every QSO you uploaded            -> "worked"
  qso_qsl=yes -> every QSL (confirmation) received -> "confirmed"
Both come back as ADIF including DXCC/COUNTRY detail, which feeds the same
tracker as file imports. Sync is incremental: since-dates are remembered in
data/lotw_state.json (with a 2-day overlap for safety), per ARRL's guidance
to avoid re-downloading the full log each time.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, UTC
from pathlib import Path
from urllib.parse import quote, quote_plus

from ..atomicio import write_json_atomic

LOTW_URL = "https://lotw.arrl.org/lotwuser/lotwreport.adi"
TIMEOUT = 120  # a first full-log download can be slow


class LotwError(Exception):
    pass


def build_params(username: str, password: str, qsl: bool,
                 since: str | None) -> dict:
    params = {
        "login": username,
        "password": password,
        "qso_query": "1",
        "qso_qsl": "yes" if qsl else "no",
        "qso_qsldetail": "yes",     # include DXCC / COUNTRY fields
        "qso_mydetail": "no",
    }
    if since:
        params["qso_qslsince" if qsl else "qso_qsorxsince"] = since
    return params


def _sanitize(text: str, password: str) -> str:
    """Defence in depth for any message we build ourselves.

    The password travels in a query string, so an echoed URL contains it
    *percent-encoded* - plain str.replace() misses `a+b c&d` appearing as
    `a%2Bb+c%26d`. Strip every encoding of it, not just the literal form.
    Error paths below avoid quoting exception text at all; this is the net
    that catches anything added later.
    """
    if not password:
        return text
    forms = {password, quote(password), quote(password, safe=""),
             quote_plus(password)}
    for form in sorted(forms, key=len, reverse=True):
        text = text.replace(form, "***")
    return text


def validate_report(text: str) -> None:
    head = text[:2000]
    if re.search(r"password\s+(is\s+)?incorrect|invalid\s+(login|user)"
                 r"|not\s+(a\s+)?registered|login\s+failed", head, re.I):
        raise LotwError("LoTW rejected the username/password")
    # A genuine report always contains an ADIF header terminator. Anything
    # else (e.g. an HTML error page that merely mentions ARRL) is a failure.
    if "<eoh>" not in text.lower():
        raise LotwError("LoTW did not return an ADIF report - "
                        "check the username/password")


def fetch_report(username: str, password: str, qsl: bool,
                 since: str | None) -> str:
    """Fetch one report.

    Credentials travel in the query string, so httpx puts them - percent
    encoded - into the text of any exception it raises. Never quote that
    text: report the *kind* of failure instead, and suppress exception
    chaining (`from None`) so the original URL cannot surface in a traceback
    or log either.
    """
    import httpx
    try:
        r = httpx.get(LOTW_URL, params=build_params(username, password, qsl, since),
                      timeout=TIMEOUT, follow_redirects=True)
        r.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise LotwError(
            f"LoTW returned HTTP {exc.response.status_code}. "
            "If this persists, check lotw.arrl.org is reachable.") from None
    except httpx.TimeoutException:
        raise LotwError(
            f"LoTW did not respond within {TIMEOUT}s. A first full-log "
            "download can be slow - try again.") from None
    except httpx.TransportError:
        raise LotwError(
            "Could not reach lotw.arrl.org - check your internet connection.") from None
    except Exception:  # noqa: BLE001 - anything else stays generic on purpose
        raise LotwError("LoTW request failed (unexpected error).") from None
    validate_report(r.text)
    return r.text


class LotwSync:
    def __init__(self, state_path: Path, fetch=fetch_report) -> None:
        self.state_path = state_path
        self.fetch = fetch                  # injectable for tests
        try:
            self.state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self.state = {}

    def _save_state(self) -> None:
        write_json_atomic(self.state_path, self.state, indent=None)

    def sync(self, username: str, password: str, tracker) -> dict:
        """Blocking (run in a thread). Returns per-report import stats."""
        if not username or not password:
            raise LotwError("LoTW username and password are not set (see SETUP)")
        results = {}
        for qsl, key in ((False, "qso_since"), (True, "qsl_since")):
            since = self.state.get(key)
            text = self.fetch(username, password, qsl, since)
            res = tracker.import_adif(text, force_confirmed=qsl)
            results["confirmed" if qsl else "worked"] = res
        # Overlap the next incremental window by 2 days to absorb processing lag.
        next_since = (datetime.now(UTC) - timedelta(days=2)).strftime("%Y-%m-%d")
        self.state["qso_since"] = next_since
        self.state["qsl_since"] = next_since
        self.state["last_sync"] = datetime.now(UTC).isoformat(timespec="seconds")
        self._save_state()
        return {
            "worked_qsos": results["worked"]["qsos"],
            "confirmed_qsls": results["confirmed"]["qsos"],
            "slots_added": (results["worked"]["slots_added"]
                            + results["confirmed"]["slots_added"]),
            "entities": results["confirmed"]["entities"],
            "last_sync": self.state["last_sync"],
        }
