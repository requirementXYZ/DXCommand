"""Localhost is not authentication - these pin the defences that make it safe.

Threat: any web page the operator has open can POST to http://localhost:8073.
Without these checks it could retune the radio, rewrite config, or shut the
app down.
"""
import pytest

from app.security import (allowed_hosts, host_allowed, new_token,
                          origin_allowed, read_token_file, requires_token,
                          token_valid, write_token_file)

PORT = 8073


# ---------------------------------------------------------------- tokens
def test_tokens_are_random_and_substantial():
    a, b = new_token(), new_token()
    assert a != b
    assert len(a) >= 32


def test_token_comparison():
    t = new_token()
    assert token_valid(t, t)
    assert not token_valid(t + "x", t)
    assert not token_valid("", t)
    assert not token_valid(None, t)
    assert not token_valid(t, "")          # server without a token trusts nobody


def test_token_file_roundtrip(tmp_path):
    t = new_token()
    path = write_token_file(tmp_path, t)
    assert path.exists()
    assert read_token_file(tmp_path) == t


def test_missing_token_file_is_empty(tmp_path):
    assert read_token_file(tmp_path) == ""


# ---------------------------------------------------------------- host
@pytest.mark.parametrize("host", ["localhost:8073", "127.0.0.1:8073",
                                  "LOCALHOST:8073", "[::1]:8073", "localhost"])
def test_loopback_hosts_allowed(host):
    assert host_allowed(host, PORT)


@pytest.mark.parametrize("host", [
    "evil.com", "evil.com:8073", "192.168.1.50:8073",
    "localhost.evil.com:8073",     # DNS rebinding dressed as localhost
    "127.0.0.1.evil.com:8073", "", None,
])
def test_foreign_hosts_rejected(host):
    assert not host_allowed(host, PORT)


def test_allowed_hosts_are_port_specific():
    assert "localhost:8073" in allowed_hosts(8073)
    assert "localhost:9999" not in allowed_hosts(8073)


# ---------------------------------------------------------------- origin
@pytest.mark.parametrize("origin", [None, "", "http://localhost:8073",
                                    "http://127.0.0.1:8073"])
def test_same_origin_and_no_origin_allowed(origin):
    """No Origin means a same-origin GET, curl, or the tray - all fine."""
    assert origin_allowed(origin, PORT)


@pytest.mark.parametrize("origin", [
    "http://evil.com", "https://evil.com", "http://evil.com:8073",
    "http://localhost:9999",       # another local app is not us
    "null",                        # sandboxed iframe / file://
    "file://", "data:text/html,x",
])
def test_cross_origin_rejected(origin):
    assert not origin_allowed(origin, PORT)


# ---------------------------------------------------------------- policy
@pytest.mark.parametrize("method,path", [
    ("POST", "/api/rig/tune"), ("POST", "/api/config"), ("POST", "/shutdown"),
    ("POST", "/api/adif"), ("DELETE", "/api/watch"), ("PUT", "/api/config"),
])
def test_mutations_require_token(method, path):
    assert requires_token(method, path)


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/spots"), ("GET", "/api/config"), ("GET", "/"),
    ("GET", "/heartbeat"),
    ("POST", "/heartbeat"),        # health probe: exempt on purpose
    ("POST", "/heartbeat/"),
])
def test_reads_and_heartbeat_do_not(method, path):
    assert not requires_token(method, path)
