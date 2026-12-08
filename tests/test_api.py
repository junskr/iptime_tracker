"""Tests for the blocking router client against the fake router."""

from __future__ import annotations

from collections.abc import Iterator
import socket

import pytest

from custom_components.iptime_tracker.api import (
    IpTimeAuthError,
    IpTimeCaptchaError,
    IpTimeClient,
    IpTimeConnectionError,
    IpTimeProtocolError,
    UiMode,
    base_url,
    normalize_mac,
)

from .fake_router import FakeRouter, FakeStation

PHONE = FakeStation("AA:BB:CC:DD:EE:01", "192.168.0.21", "5g", -48, "my-phone")
TABLET = FakeStation("AA:BB:CC:DD:EE:02", "192.168.0.22", "2g", -70)
DESKTOP = FakeStation("AA:BB:CC:DD:EE:03", "192.168.0.23", wired=True)


@pytest.fixture
def make_router(socket_enabled: None) -> Iterator:
    routers: list[FakeRouter] = []

    def _make(mode: str, **kwargs) -> FakeRouter:
        router = FakeRouter(mode, **kwargs)
        router.stations = [PHONE, TABLET, DESKTOP]
        routers.append(router.start())
        return router

    yield _make
    for router in routers:
        router.stop()


def _client(router: FakeRouter, password: str = "secret", **kwargs) -> IpTimeClient:
    return IpTimeClient(router.host, "admin", password, timeout=3, **kwargs)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("AA-BB-CC-DD-EE-FF", "aa:bb:cc:dd:ee:ff"),
        ("aa:bb:cc:dd:ee:ff", "aa:bb:cc:dd:ee:ff"),
        ("AABBCCDDEEFF", "aa:bb:cc:dd:ee:ff"),
        ("aabb.ccdd.eeff", "aa:bb:cc:dd:ee:ff"),
        (" aa bb cc dd ee ff ", "aa:bb:cc:dd:ee:ff"),
        ("aa:bb:cc:dd:ee", None),
        ("aa:bb:cc:dd:ee:fg", None),
        ("", None),
        (None, None),
        (123, None),
    ],
)
def test_normalize_mac(value: object, expected: str | None) -> None:
    assert normalize_mac(value) == expected


def test_base_url() -> None:
    assert base_url("192.168.0.1") == "http://192.168.0.1"
    assert base_url(" http://192.168.0.1/ ") == "http://192.168.0.1"
    assert base_url("https://192.168.0.1:8443/sess-bin/") == "https://192.168.0.1:8443"
    for bad in ("", "ftp://192.168.0.1", "http://"):
        with pytest.raises(ValueError):
            base_url(bad)


def test_new_ui_lists_wireless_stations(make_router) -> None:
    router = make_router("new")
    client = _client(router)

    stations = client.get_stations()

    assert client.ui_mode is UiMode.NEW
    assert set(stations) == {"aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02"}
    phone = stations["aa:bb:cc:dd:ee:01"]
    assert phone.ip == "192.168.0.21"
    assert phone.band == "5GHz"
    assert phone.rssi == -48
    assert phone.hostname == "my-phone"
    assert stations["aa:bb:cc:dd:ee:02"].band == "2.4GHz"
    assert any("POST /cgi/service.cgi" in line for line in router.requests)
    client.close()


def test_new_ui_logs_in_again_after_session_expiry(make_router) -> None:
    router = make_router("new")
    client = _client(router)
    client.get_stations()

    router.expire_sessions()
    stations = client.get_stations()

    assert "aa:bb:cc:dd:ee:01" in stations
    assert router.logins == 2


def test_new_ui_reuses_session(make_router) -> None:
    router = make_router("new")
    client = _client(router)
    for _ in range(3):
        client.get_stations()
    assert router.logins == 1


def test_new_ui_wrong_password(make_router) -> None:
    router = make_router("new")
    with pytest.raises(IpTimeAuthError) as err:
        _client(router, "wrong").get_stations()
    assert not isinstance(err.value, IpTimeCaptchaError)


def test_new_ui_captcha(make_router) -> None:
    router = make_router("new", captcha=True)
    with pytest.raises(IpTimeCaptchaError):
        _client(router).get_stations()


def test_new_ui_merges_mesh_stations(make_router) -> None:
    router = make_router("new", mesh=True)
    router.mesh_stations = [
        {"mac": "aa:bb:cc:dd:ee:09", "ip": "192.168.0.29", "connection": "5G", "mode": "5G", "rssi": -61},
        {"mac": "aa:bb:cc:dd:ee:08", "connection": "WIRED", "mode": "WIRED"},
        {"mac": "aa:bb:cc:dd:ee:07", "connection": "Unknown"},
        {"mac": "AA:BB:CC:DD:EE:01", "connection": "2.4G", "mode": "2.4G", "rssi": -80},
    ]
    client = _client(router)

    stations = client.get_stations()

    assert client.mesh_enabled
    assert set(stations) == {"aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02", "aa:bb:cc:dd:ee:09"}
    extender_client = stations["aa:bb:cc:dd:ee:09"]
    assert extender_client.mesh
    assert extender_client.band == "5GHz"
    assert extender_client.rssi == -61
    # The controller's own entry wins over the topology copy.
    assert stations["aa:bb:cc:dd:ee:01"].rssi == -48


@pytest.mark.parametrize("login_style", ["script_cookie", "bare_token", "set_cookie_header"])
def test_mobile_ui(make_router, login_style: str) -> None:
    router = make_router("mobile", login_style=login_style)
    client = _client(router)

    stations = client.get_stations()

    assert client.ui_mode is UiMode.MOBILE
    assert client.model == "FAKE-AX1"
    assert not client.mesh_enabled
    assert set(stations) == {"aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02"}
    assert stations["aa:bb:cc:dd:ee:01"].band == "5GHz"
    assert stations["aa:bb:cc:dd:ee:02"].ip == "192.168.0.22"

    client.close()
    assert router.requests[-1] == "GET /m_login.cgi?logout=1"


def test_mobile_ui_session_expiry_and_wrong_password(make_router) -> None:
    router = make_router("mobile")
    client = _client(router)
    client.get_stations()
    router.expire_sessions()
    assert "aa:bb:cc:dd:ee:01" in client.get_stations()
    assert router.logins == 2

    with pytest.raises(IpTimeAuthError):
        _client(router, "wrong").get_stations()


def test_legacy_ui(make_router) -> None:
    router = make_router("legacy")
    client = _client(router)

    stations = client.get_stations()

    assert client.ui_mode is UiMode.LEGACY
    assert client.model == "A3004NS-M"
    assert not client.mesh_enabled
    assert set(stations) == {"aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02"}
    assert stations["aa:bb:cc:dd:ee:01"].ip == "192.168.0.21"
    assert stations["aa:bb:cc:dd:ee:01"].band == "5GHz"

    router.expire_sessions()
    assert "aa:bb:cc:dd:ee:02" in client.get_stations()
    assert router.logins == 2

    client.close()
    assert router.requests[-1] == "GET /sess-bin/login_session.cgi?logout=1"


def test_legacy_ui_mesh_and_wrong_password(make_router) -> None:
    router = make_router("legacy", mesh=True)
    router.mesh_stations = [
        {"mac": "aa:bb:cc:dd:ee:09", "ip": "192.168.0.29", "connection": "5G", "mode": "5G"}
    ]
    client = _client(router)

    stations = client.get_stations()

    assert client.mesh_enabled
    assert "aa:bb:cc:dd:ee:09" in stations

    with pytest.raises(IpTimeAuthError):
        _client(router, "wrong").get_stations()


def test_unreachable_router(socket_enabled: None) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    client = IpTimeClient(f"127.0.0.1:{port}", "admin", "secret", timeout=2)
    with pytest.raises(IpTimeConnectionError):
        client.get_stations()


def test_forced_mode_that_does_not_match(make_router) -> None:
    router = make_router("legacy")
    client = _client(router, ui_mode=UiMode.NEW)
    with pytest.raises(IpTimeProtocolError):
        client.get_stations()
    # A forced mode is kept even after a protocol error.
    assert client.ui_mode is UiMode.NEW


def test_detects_interface_again_after_firmware_change(make_router) -> None:
    router = make_router("legacy")
    client = _client(router)
    client.get_stations()
    assert client.ui_mode is UiMode.LEGACY

    # A firmware update switches the router to the new interface.
    router.mode = "new"
    router.expire_sessions()
    with pytest.raises(IpTimeProtocolError):
        client.get_stations()
    assert client.ui_mode is None

    assert "aa:bb:cc:dd:ee:01" in client.get_stations()
    assert client.ui_mode is UiMode.NEW


def test_login_page_without_session_is_reported(make_router) -> None:
    router = make_router("legacy")
    # The login answers with a redirect instead of a session id.
    router._form_login = lambda h, body, failure_page: h.send_body(
        200, b'<html><script>top.location = "/";</script></html>'
    )
    client = _client(router)

    with pytest.raises(IpTimeProtocolError):
        client.get_stations()

    assert client.last_problem is not None
    assert "login_handler.cgi" in client.last_problem
