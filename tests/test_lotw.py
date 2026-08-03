from pathlib import Path

import pytest

from app.dxcc.cty import CtyDatabase
from app.dxcc.lotw import (LotwError, LotwSync, build_params, fetch_report,
                           validate_report, _sanitize)
from app.dxcc.tracker import NeededTracker

BUNDLED = Path(__file__).resolve().parent.parent / "app" / "bundled" / "cty_builtin.dat"

WORKED_ADIF = """ARRL Logbook of the World Status Report
<eoh>
<CALL:6>JA1NUT <BAND:3>20M <MODE:2>CW <COUNTRY:5>JAPAN <eor>
<CALL:5>G4IRN <BAND:3>40M <MODE:3>FT8 <COUNTRY:7>ENGLAND <eor>
"""
QSL_ADIF = """ARRL Logbook of the World Status Report
<eoh>
<CALL:6>JA1NUT <BAND:3>20M <MODE:2>CW <COUNTRY:5>JAPAN <eor>
"""


def test_build_params_incremental_keys():
    p = build_params("me", "pw", qsl=False, since="2026-07-01")
    assert p["qso_qsl"] == "no" and p["qso_qsorxsince"] == "2026-07-01"
    p2 = build_params("me", "pw", qsl=True, since="2026-07-01")
    assert p2["qso_qsl"] == "yes" and p2["qso_qslsince"] == "2026-07-01"
    assert "qso_qsorxsince" not in p2
    p3 = build_params("me", "pw", qsl=True, since=None)
    assert "qso_qslsince" not in p3


def test_validate_report():
    validate_report(WORKED_ADIF)                      # no raise
    with pytest.raises(LotwError, match="username/password"):
        validate_report("<html>Username/password incorrect</html>")
    with pytest.raises(LotwError, match="ADIF"):
        validate_report("<html>totally unrelated page</html>")
    # An error page that merely mentions ARRL must NOT pass (regression:
    # bogus credentials looked like a successful 0-QSO sync)
    with pytest.raises(LotwError, match="ADIF"):
        validate_report("<html>ARRL Logbook of the World - something went wrong</html>")


def test_password_never_leaks():
    assert "hunter2" not in _sanitize("error at url?password=hunter2", "hunter2")


# Credentials travel in the query string, so httpx percent-encodes them into
# the text of every exception it raises. Plain str.replace() misses that.
NASTY_PASSWORDS = ["a+b c&d", "p@ss word!", "50%sure", "a/b?c=d", "sp ace",
                   "quote\"it", "back\\slash", "üñî+code"]


@pytest.mark.parametrize("pw", NASTY_PASSWORDS)
def test_sanitize_strips_encoded_forms(pw):
    from urllib.parse import quote, quote_plus, urlencode
    url = "https://lotw.arrl.org/lotwuser/lotwreport.adi?" + urlencode(
        build_params("W1ABC", pw, qsl=False, since=None))
    cleaned = _sanitize(f"error sending request for url ({url})", pw)
    for form in (pw, quote(pw), quote(pw, safe=""), quote_plus(pw)):
        assert form not in cleaned, f"{form!r} survived sanitising"


@pytest.mark.parametrize("pw", NASTY_PASSWORDS)
@pytest.mark.parametrize("exc_name", ["HTTPStatusError", "TimeoutException",
                                      "ConnectError", "RuntimeError"])
def test_fetch_report_errors_never_expose_credentials(monkeypatch, pw, exc_name):
    """Every failure path must report the kind of problem, never the URL."""
    import httpx
    from urllib.parse import quote, quote_plus, urlencode
    url = "https://lotw.arrl.org/lotwuser/lotwreport.adi?" + urlencode(
        build_params("W1ABC", pw, qsl=False, since=None))

    def boom(*args, **kwargs):
        if exc_name == "HTTPStatusError":
            request = httpx.Request("GET", url)
            raise httpx.HTTPStatusError(
                f"Server error '500' for url '{url}'", request=request,
                response=httpx.Response(500, request=request))
        if exc_name == "TimeoutException":
            raise httpx.TimeoutException(f"timed out for url ({url})")
        if exc_name == "ConnectError":
            raise httpx.ConnectError(f"[Errno 11001] for url ({url})")
        raise RuntimeError(f"kaboom {url}")

    monkeypatch.setattr(httpx, "get", boom)
    with pytest.raises(LotwError) as err:
        fetch_report("W1ABC", pw, qsl=False, since=None)

    message = str(err.value)
    for form in (pw, quote(pw), quote(pw, safe=""), quote_plus(pw)):
        assert form not in message, f"{form!r} leaked in: {message}"
    assert "lotwreport.adi?" not in message, "full URL leaked"
    # Suppressed chaining keeps the original (URL-bearing) exception out of
    # tracebacks and logs too.
    assert err.value.__cause__ is None
    assert err.value.__suppress_context__ is True


@pytest.fixture()
def tracker(tmp_path):
    return NeededTracker(CtyDatabase.from_file(BUNDLED), tmp_path / "w.json")


def test_sync_imports_worked_and_confirmed(tmp_path, tracker):
    calls = []

    def fake_fetch(user, pw, qsl, since):
        calls.append((qsl, since))
        return QSL_ADIF if qsl else WORKED_ADIF

    sync = LotwSync(tmp_path / "state.json", fetch=fake_fetch)
    result = sync.sync("me", "pw", tracker)
    assert result["worked_qsos"] == 2
    assert result["confirmed_qsls"] == 1
    # Confirmed report upgrades JA 20m CW to "C"; England stays "W".
    # Entity names come from cty resolution (not LoTW's uppercase COUNTRY),
    # so LoTW and file imports land on the same rows.
    assert tracker.slot_status("Japan", "20m", "CW") == "C"
    assert tracker.slot_status("England", "40m", "FT8") == "W"
    assert "JAPAN" not in tracker.worked
    # First run has no since-dates
    assert calls == [(False, None), (True, None)]
    # Second run is incremental
    sync2 = LotwSync(tmp_path / "state.json", fetch=fake_fetch)
    sync2.sync("me", "pw", tracker)
    assert calls[2][1] is not None and calls[3][1] is not None


def test_sync_requires_credentials(tmp_path, tracker):
    sync = LotwSync(tmp_path / "state.json", fetch=lambda *a: WORKED_ADIF)
    with pytest.raises(LotwError, match="not set"):
        sync.sync("", "", tracker)


def test_fetch_error_wrapped(tmp_path, tracker):
    def boom(user, pw, qsl, since):
        raise LotwError("LoTW request failed: timeout")

    sync = LotwSync(tmp_path / "state.json", fetch=boom)
    with pytest.raises(LotwError):
        sync.sync("me", "pw", tracker)
    # failed sync must not advance the incremental window
    assert "qso_since" not in sync.state
