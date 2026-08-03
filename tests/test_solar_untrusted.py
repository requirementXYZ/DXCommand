"""The solar feed is third-party input over the network.

Its values used to be interpolated straight into innerHTML, including as a CSS
class name. These pin the server-side half of the fix; the browser half builds
the table with textContent (see the solar handler in static/js/app.js).
"""
import pytest

from app.propagation.solar import CONDITIONS, MAX_FIELD, _condition, parse_solar_xml

HOSTILE = """<solar><solardata>
<solarflux>168</solarflux>
<sunspots>112</sunspots>
<aindex>6</aindex>
<kindex>2</kindex>
<xray>B7.4<img src=x onerror=alert(1)></xray>
<aurora>2</aurora>
<updated>21 Jul 2026 <script>alert('x')</script></updated>
<calculatedconditions>
<band name="80m-40m" time="day">Fair</band>
<band name="80m-40m" time="night">Good</band>
<band name="30m-20m" time="day">Good&quot;&gt;&lt;script&gt;</band>
<band name="17m-15m" time="night">" onmouseover="alert(1)</band>
</calculatedconditions>
</solardata></solar>"""


@pytest.fixture(scope="module")
def parsed():
    return parse_solar_xml(HOSTILE)


def test_conditions_are_whitelisted(parsed):
    """Condition words become CSS classes, so only known words may pass."""
    for band in parsed["bands"]:
        assert band["day"] in CONDITIONS
        assert band["night"] in CONDITIONS


def test_injection_attempts_become_unknown(parsed):
    by_name = {b["name"]: b for b in parsed["bands"]}
    assert by_name["30m-20m"]["day"] == "?"
    assert by_name["17m-15m"]["night"] == "?"


def test_legitimate_values_still_parse(parsed):
    by_name = {b["name"]: b for b in parsed["bands"]}
    assert by_name["80m-40m"]["day"] == "Fair"
    assert by_name["80m-40m"]["night"] == "Good"
    assert parsed["sfi"] == 168
    assert parsed["k_index"] == 2


def test_free_text_fields_are_length_capped(parsed):
    for field in ("xray", "updated"):
        assert len(parsed[field]) <= MAX_FIELD


def test_condition_helper_directly():
    assert _condition("Good") == "Good"
    assert _condition("  Poor  ") == "Poor"
    assert _condition("<script>") == "?"
    assert _condition("") == "?"
    assert _condition(None) == "?"


def test_band_count_is_bounded():
    many = "".join(f'<band name="b{i}" time="day">Good</band>' for i in range(200))
    assert len(parse_solar_xml(f"<x>{many}</x>")["bands"]) <= 12


def test_band_names_are_length_bounded():
    long_name = "A" * 500
    out = parse_solar_xml(f'<x><band name="{long_name}" time="day">Good</band></x>')
    assert all(len(b["name"]) <= 20 for b in out["bands"])
