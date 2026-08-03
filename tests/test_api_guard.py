"""End-to-end checks on the request guard.

These drive the real middleware stack, so they fail if the guard is ever
removed, reordered, or bypassed by a new route.
"""
import pytest
from fastapi.testclient import TestClient

from app import main as app_main
from app.rig.simulator import SimulatedRig

BASE = "http://localhost:8073"
TUNE = {"freq_khz": 14023.0, "mode": "CW"}


@pytest.fixture()
def client():
    # No context manager: startup events (cluster/WSJT-X/rig) must not run.
    return TestClient(app_main.app, base_url=BASE)


@pytest.fixture()
def token():
    return app_main.APP_TOKEN


def auth(token, **extra):
    return {"X-DX-Token": token, **extra}


# ---------------------------------------------------------------- token
def test_mutation_without_token_is_refused(client):
    r = client.post("/api/rig/tune", json=TUNE)
    assert r.status_code == 403
    assert "token" in r.json()["error"].lower()


def test_mutation_with_wrong_token_is_refused(client, token):
    r = client.post("/api/rig/tune", json=TUNE, headers=auth(token[:-1] + "x"))
    assert r.status_code == 403


def test_mutation_with_token_reaches_the_radio(client, token, monkeypatch):
    monkeypatch.setattr(app_main, "rig", SimulatedRig(latency_s=0))
    r = client.post("/api/rig/tune", json=TUNE, headers=auth(token))
    assert r.status_code == 200
    assert r.json()["freq_hz"] == 14_023_000


def test_reads_need_no_token(client):
    assert client.get("/api/spots").status_code == 200


def test_heartbeat_is_exempt_so_the_tray_can_probe(client):
    assert client.post("/heartbeat").status_code == 200


# ---------------------------------------------------------------- origin/host
def test_cross_origin_mutation_is_refused_even_with_token(client, token):
    """The core attack: a page on another site posting to localhost."""
    r = client.post("/api/rig/tune", json=TUNE,
                    headers=auth(token, Origin="http://evil.example"))
    assert r.status_code == 403
    assert "cross-origin" in r.json()["error"]


def test_cross_origin_read_is_refused(client):
    r = client.get("/api/spots", headers={"Origin": "http://evil.example"})
    assert r.status_code == 403


def test_rebinding_host_is_refused(client, token):
    r = client.post("/api/rig/tune", json=TUNE,
                    headers=auth(token, Host="evil.example:8073"))
    assert r.status_code == 400


def test_same_origin_is_accepted(client, token, monkeypatch):
    monkeypatch.setattr(app_main, "rig", SimulatedRig(latency_s=0))
    r = client.post("/api/rig/tune", json=TUNE,
                    headers=auth(token, Origin=BASE))
    assert r.status_code == 200


# ---------------------------------------------------------------- validation
@pytest.mark.parametrize("body", [
    {"freq_khz": 0.5},                       # below the band
    {"freq_khz": 9_999_999},                 # absurd
    {"freq_khz": "not-a-number"},
    {"freq_khz": 14023.0, "mode": "TELEPATHY"},
    {"freq_khz": 14023.0, "extra": "junk"},  # unknown keys rejected
    {},                                      # missing required field
])
def test_bad_tune_requests_are_rejected(client, token, body):
    r = client.post("/api/rig/tune", json=body, headers=auth(token))
    assert r.status_code == 422


@pytest.mark.parametrize("body", [
    {"grid": "not-a-grid"}, {"callsign": "bad;call"},
    {"rig": {"rig_number": 7}}, {"wsjtx": {"udp_port": 70000}},
    {"cluster": {"port": 0}}, {"alerts": {"sound": "airhorn"}},
    {"logsync": {"poll_s": 1}},
])
def test_bad_config_patches_are_rejected(client, token, body):
    r = client.post("/api/config", json=body, headers=auth(token))
    assert r.status_code == 400
    assert r.json()["ok"] is False


def test_oversized_body_is_refused(client, token):
    r = client.post("/api/rig/tune", json=TUNE,
                    headers=auth(token, **{"Content-Length": str(50_000_000)}))
    assert r.status_code == 413


# ---------------------------------------------------------------- headers/page
def test_index_carries_the_token_and_csp(client):
    r = client.get("/")
    assert r.status_code == 200
    assert f'content="{app_main.APP_TOKEN}"' in r.text
    csp = r.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert r.headers["x-content-type-options"] == "nosniff"


# TestClient sends "host: testserver" on websocket handshakes whatever the
# base_url is, so these set Host explicitly. A real browser always sends the
# true Host - and that path is covered by test_websocket_rejects_bad_host.
WS_HEADERS = {"Host": "localhost:8073"}


def test_websocket_rejects_foreign_origin(client):
    """A hostile page must not be able to subscribe to the live feed."""
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
                "/ws", headers={**WS_HEADERS, "Origin": "http://evil.example"}) as ws:
            ws.receive_text()


def test_websocket_rejects_bad_host(client):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
                "/ws", headers={"Host": "evil.example:8073"}) as ws:
            ws.receive_text()


def test_websocket_accepts_same_origin(client):
    app_main.bus.publish("test_frame", {"hello": "world"})
    with client.websocket_connect(
            "/ws", headers={**WS_HEADERS, "Origin": BASE}) as ws:
        assert "test_frame" in ws.receive_text()   # replayed snapshot
