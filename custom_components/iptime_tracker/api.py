"""Blocking client for the admin interface of ipTIME routers.

Every public method performs network I/O with ``requests`` and must run in
an executor thread. ``requests`` is used instead of aiohttp because ipTIME
firmware sends response headers that aiohttp's strict parser rejects.

Three generations of the admin interface are supported:

* ``new``: the Flutter web UI under ``/ui/`` that talks JSON-RPC to
  ``/cgi/service.cgi``.
* ``mobile``: the "iux" mobile package with JSON status endpoints.
* ``legacy``: the classic ``timepro.cgi`` HTML pages.

Stations connected to EasyMesh agents are read from the mesh topology
endpoint and merged into the controller's own station list.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from html.parser import HTMLParser
import json
import logging
import re
import threading
from typing import Any
from urllib.parse import urlsplit

import requests

_LOGGER = logging.getLogger(__name__)

SESSION_COOKIE = "efm_session_id"

# JSON-RPC error codes used by the new web UI.
RPC_LOGIN_REJECTED = -31996
RPC_CAPTCHA_REQUIRED = -31997
RPC_UNAUTHENTICATED = -31998

# BSS index of the first SSID on each band in the classic and mobile pages.
_BANDS = (("2g", 0, "2.4GHz"), ("5g", 65536, "5GHz"))

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_MAC_SEPARATORS = re.compile(r"[\s:.\-]")
_TWELVE_HEX = re.compile(r"[0-9a-f]{12}")
_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_PRODUCT_NAME = re.compile(r"product_name=([A-Za-z0-9 _\-]+)")
_IUX_FLAG = re.compile(r"(?<![A-Za-z_])iux=(\d)")
_IUX_INSTALLED_FLAG = re.compile(r"iux_package_installed=(\d)")
_REDIRECT_TO_ROOT = re.compile(r"location\s*=\s*[\"']/[\"']")
# The classic and mobile login pages hand the session id to a script.
_TOKEN_AFTER_NAME = re.compile(SESSION_COOKIE + r"\W{1,6}([A-Za-z0-9]{16})")
_TOKEN_STANDALONE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z0-9]{16}(?![A-Za-z0-9_])")
_TOKEN_ANYWHERE = re.compile(r"\w{16}")


class UiMode(StrEnum):
    """Generation of the router's admin interface."""

    NEW = "new"
    MOBILE = "mobile"
    LEGACY = "legacy"


@dataclass(frozen=True, slots=True)
class Station:
    """A wireless client currently associated with the router."""

    mac: str
    ip: str | None = None
    band: str | None = None
    rssi: int | None = None
    hostname: str | None = None
    mesh: bool = False


class IpTimeError(Exception):
    """Base class for errors raised by the client."""


class IpTimeConnectionError(IpTimeError):
    """The router could not be reached."""


class IpTimeAuthError(IpTimeError):
    """The router rejected the credentials."""


class IpTimeCaptchaError(IpTimeAuthError):
    """The router asks for a captcha, so automatic login is impossible."""


class IpTimeSessionExpired(IpTimeError):
    """The router no longer accepts the session."""


class IpTimeProtocolError(IpTimeError):
    """The router answered in a way the client does not understand."""


def normalize_mac(value: object) -> str | None:
    """Return ``value`` as a lowercase colon separated MAC, or None."""
    if not isinstance(value, str):
        return None
    compact = _MAC_SEPARATORS.sub("", value).lower()
    if not _TWELVE_HEX.fullmatch(compact):
        return None
    return ":".join(compact[pos : pos + 2] for pos in range(0, 12, 2))


def base_url(host: str) -> str:
    """Build the scheme and authority used for every request.

    Raises ValueError when ``host`` cannot be turned into an http(s) URL.
    """
    candidate = host.strip()
    if "://" not in candidate:
        candidate = f"http://{candidate}"
    parts = urlsplit(candidate)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"Not a router address: {host!r}")
    return f"{parts.scheme}://{parts.netloc}"


def _decode(content: bytes) -> str:
    """Decode a response body; ipTIME pages are UTF-8 or CP949."""
    for encoding in ("utf-8", "cp949"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("latin-1")


def _to_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(float(value))
        except ValueError:
            return None
    if isinstance(value, float):
        return int(value)
    return None


def _text_or_none(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _band_from_bss(bss: object) -> str | None:
    """Map new-UI BSS names such as ``5g.1`` to a band label."""
    if not isinstance(bss, str) or not bss:
        return None
    labels = {"2g": "2.4GHz", "5g": "5GHz", "6g": "6GHz"}
    return labels.get(bss.lower().split(".", 1)[0], bss)


def _band_from_mesh_mode(mode: object) -> str | None:
    """Map mesh topology modes such as ``2.4G`` to a band label."""
    if not isinstance(mode, str) or not mode:
        return None
    return {"2.4G": "2.4GHz", "5G": "5GHz", "6G": "6GHz"}.get(mode.upper(), mode)


def _find_session_token(text: str) -> str | None:
    """Find the session id inside a classic or mobile login response."""
    if match := _TOKEN_AFTER_NAME.search(text):
        return match.group(1)
    if match := _TOKEN_STANDALONE.search(text):
        return match.group(0)
    if match := _TOKEN_ANYWHERE.search(text):
        return match.group(0)
    return None


def _excerpt(text: str, limit: int = 300) -> str:
    """Shorten a response body for diagnostics, hiding session tokens."""
    return _TOKEN_STANDALONE.sub("<token>", text[:limit])


class _TableRows(HTMLParser):
    """Collect the text of the ``td`` cells of every table row."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._close_row()
            self._row = []
        elif tag == "td" and self._row is not None:
            self._close_cell()
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "td":
            self._close_cell()
        elif tag == "tr":
            self._close_row()

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def close(self) -> None:
        super().close()
        self._close_row()

    def _close_cell(self) -> None:
        if self._cell is not None and self._row is not None:
            self._row.append("".join(self._cell).strip())
        self._cell = None

    def _close_row(self) -> None:
        self._close_cell()
        if self._row is not None:
            self.rows.append(self._row)
        self._row = None


class _InputById(HTMLParser):
    """Find the attributes of the first ``input`` element with an id."""

    def __init__(self, element_id: str) -> None:
        super().__init__(convert_charrefs=True)
        self._element_id = element_id
        self.attributes: dict[str, str | None] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "input" or self.attributes is not None:
            return
        found = dict(attrs)
        if found.get("id") == self._element_id:
            self.attributes = found


def _table_rows(html: str) -> list[list[str]]:
    parser = _TableRows()
    parser.feed(html)
    parser.close()
    return parser.rows


class IpTimeClient:
    """Log in to an ipTIME router and read its wireless station list."""

    def __init__(
        self,
        host: str,
        username: str,
        password: str,
        *,
        ui_mode: UiMode | None = None,
        timeout: float = 8.0,
    ) -> None:
        """Prepare a client; no request is sent until it is used."""
        self.base_url = base_url(host)
        self._username = username
        self._password = password
        self._forced_mode = ui_mode
        self._mode = ui_mode
        self._timeout = timeout
        self._lock = threading.Lock()
        self._logged_in = False
        self._http = requests.Session()
        # The router presents a self-signed certificate when HTTPS is used.
        self._http.verify = False
        self._http.headers.update(
            {
                "User-Agent": _USER_AGENT,
                "Referer": f"{self.base_url}/",
                "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
            }
        )
        self.mesh_enabled = False
        self.model: str | None = None
        self.last_problem: str | None = None

    @property
    def ui_mode(self) -> UiMode | None:
        """Return the interface generation in use, once known."""
        return self._mode

    def get_stations(self) -> dict[str, Station]:
        """Return the associated wireless stations keyed by MAC address."""
        with self._lock:
            try:
                if not self._logged_in:
                    self._login()
                try:
                    return self._read_stations()
                except IpTimeSessionExpired:
                    _LOGGER.debug("Router session expired, logging in again")
                    self._logged_in = False
                    self._login()
                    try:
                        return self._read_stations()
                    except IpTimeSessionExpired as err:
                        raise IpTimeProtocolError(
                            f"Router rejected a fresh session: {err}"
                        ) from err
            except IpTimeProtocolError:
                self._forget_session(redetect=True)
                raise
            except IpTimeError:
                self._forget_session(redetect=False)
                raise

    def close(self) -> None:
        """Log out when possible and release the HTTP connection pool."""
        with self._lock:
            if self._logged_in:
                self._logout()
            self._http.close()

    # Session handling ---------------------------------------------------

    def _forget_session(self, *, redetect: bool) -> None:
        self._logged_in = False
        self._http.cookies.clear()
        if redetect:
            self._mode = self._forced_mode

    def _login(self) -> None:
        if self._mode is None:
            self._mode = self._detect_mode()
            _LOGGER.debug("ipTIME admin interface detected as %s", self._mode)
        self._http.cookies.clear()
        if self._mode is UiMode.NEW:
            self._login_new()
        elif self._mode is UiMode.MOBILE:
            self._login_form("/m_handler.cgi")
        else:
            self._login_form("/sess-bin/login_handler.cgi")
        self._logged_in = True
        self.mesh_enabled = self._detect_mesh()

    def _logout(self) -> None:
        paths = {
            UiMode.MOBILE: "/m_login.cgi?logout=1",
            UiMode.LEGACY: "/sess-bin/login_session.cgi?logout=1",
        }
        if (path := paths.get(self._mode)) is not None:
            try:
                self._request("GET", path)
            except IpTimeError as err:
                _LOGGER.debug("Logout failed: %s", err)
        self._forget_session(redetect=False)

    def _detect_mode(self) -> UiMode:
        for path in ("/ui/flutter_bootstrap.js", "/ui/"):
            page = self._get_text(path, missing_ok=True)
            if page is not None and "/cgi/service.cgi" in page:
                return UiMode.NEW
        info = self._get_text("/login/hostinfo2.cgi", missing_ok=True) or ""
        if match := _PRODUCT_NAME.search(info):
            self.model = match.group(1).strip()
        if "iux" not in info:
            return UiMode.LEGACY
        if "iux_package_installed" not in info:
            return UiMode.MOBILE
        enabled = _IUX_FLAG.search(info)
        installed = _IUX_INSTALLED_FLAG.search(info)
        if enabled and installed and int(enabled.group(1)) and int(installed.group(1)):
            return UiMode.MOBILE
        return UiMode.LEGACY

    def _login_new(self) -> None:
        reply, response = self._rpc_raw(
            "session/login", {"id": self._username, "pw": self._password}
        )
        if reply.get("result"):
            if not response.cookies.get(SESSION_COOKIE) and not self._http.cookies.get(
                SESSION_COOKIE
            ):
                raise IpTimeProtocolError("Login accepted but no session cookie was set")
            return
        code = _rpc_error_code(reply)
        if code == RPC_CAPTCHA_REQUIRED:
            raise IpTimeCaptchaError("The router requires a captcha to log in")
        if code == RPC_LOGIN_REJECTED:
            raise IpTimeAuthError("The router rejected the username or password")
        raise IpTimeProtocolError(f"Login failed: {reply.get('error')!r}")

    def _login_form(self, path: str) -> None:
        response = self._request(
            "POST",
            path,
            data={"username": self._username, "passwd": self._password},
        )
        page = _decode(response.content)
        if "noauto=1" in page:
            raise IpTimeAuthError(
                "The router rejected the login; check the account and captcha setting"
            )
        token = response.cookies.get(SESSION_COOKIE) or _find_session_token(page)
        if token:
            self._http.cookies.set(SESSION_COOKIE, token)
            return
        self.last_problem = f"{path}: {_excerpt(page)}"
        if _REDIRECT_TO_ROOT.search(page):
            # This login page belongs to another interface generation.
            raise IpTimeProtocolError("Login was redirected to the start page")
        raise IpTimeProtocolError("No session id in the login response")

    # Station lists -------------------------------------------------------

    def _read_stations(self) -> dict[str, Station]:
        if self._mode is UiMode.NEW:
            stations = self._stations_new()
        elif self._mode is UiMode.MOBILE:
            stations = self._stations_mobile()
        else:
            stations = self._stations_legacy()
        if self.mesh_enabled:
            for mac, station in self._stations_mesh().items():
                stations.setdefault(mac, station)
        return stations

    def _stations_new(self) -> dict[str, Station]:
        result = self._rpc("network/interface/lan/stations")
        if result in (None, False, ""):
            result = []
        if not isinstance(result, list):
            self.last_problem = f"stations: {_excerpt(repr(result))}"
            raise IpTimeProtocolError("Station list has an unexpected shape")
        stations: dict[str, Station] = {}
        for item in result:
            if not isinstance(item, dict):
                continue
            link = item.get("connection")
            if not isinstance(link, dict) or link.get("type") != "wireless":
                continue
            mac = normalize_mac(item.get("mac"))
            if mac is None:
                continue
            radio = link.get("wireless")
            radio = radio if isinstance(radio, dict) else {}
            info = item.get("info")
            info = info if isinstance(info, dict) else {}
            stations[mac] = Station(
                mac=mac,
                ip=_text_or_none(info.get("ip")),
                band=_band_from_bss(radio.get("bss")),
                rssi=_to_int(radio.get("rssi")),
                hostname=_text_or_none(info.get("hostname"))
                or _text_or_none(info.get("name")),
            )
        try:
            # Reading the station list does not refresh the session timer.
            self._rpc("session/update")
        except IpTimeError as err:
            _LOGGER.debug("Session keep-alive failed: %s", err)
        return stations

    def _stations_mobile(self) -> dict[str, Station]:
        stations: dict[str, Station] = {}
        for index, (mode, bss_index, band) in enumerate(_BANDS):
            path = (
                "/cgi/iux_get.cgi?tmenu=wirelessconf&smenu=macauth&act=status"
                f"&wlmode={mode}&bssidx={bss_index}"
            )
            page = self._get_text(path)
            try:
                reply = json.loads(page)
            except ValueError:
                reply = None
            if not isinstance(reply, dict) or "stalist" not in reply:
                if index == 0:
                    self.last_problem = f"{path}: {_excerpt(page)}"
                    raise IpTimeSessionExpired("Station list is not available")
                continue
            for item in reply["stalist"] or []:
                if not isinstance(item, dict):
                    continue
                if (mac := normalize_mac(item.get("mac"))) is None:
                    continue
                stations.setdefault(
                    mac, Station(mac=mac, ip=_text_or_none(item.get("ipaddr")), band=band)
                )
        return stations

    def _stations_legacy(self) -> dict[str, Station]:
        stations: dict[str, Station] = {}
        for index, (_mode, bss_index, band) in enumerate(_BANDS):
            path = (
                "/sess-bin/timepro.cgi?tmenu=iframe&smenu=macauth_pcinfo_status"
                f"&bssidx={bss_index}"
            )
            page = self._get_text(path)
            rows = _table_rows(page)
            if not rows:
                if index == 0:
                    self.last_problem = f"{path}: {_excerpt(page)}"
                    raise IpTimeSessionExpired("Station page has no table")
                continue
            for cells in rows:
                # Station rows carry MAC, signal, connected time and IP.
                if len(cells) != 4:
                    continue
                if (mac := normalize_mac(cells[0])) is None:
                    continue
                address = _IPV4.search(cells[3])
                stations.setdefault(
                    mac,
                    Station(mac=mac, ip=address.group(0) if address else None, band=band),
                )
        return stations

    def _detect_mesh(self) -> bool:
        try:
            if self._mode is UiMode.NEW:
                info = self._rpc("easymesh/info")
                return isinstance(info, dict) and bool(info.get("active"))
            if self._mode is UiMode.MOBILE:
                reply = json.loads(
                    self._get_text("/cgi/iux_get.cgi?tmenu=sysconf&smenu=info&act=status")
                )
                return isinstance(reply, dict) and "easymesh" in reply
            finder = _InputById("mode_none")
            finder.feed(
                self._get_text("/sess-bin/timepro.cgi?tmenu=wirelessconf&smenu=easymesh")
            )
            finder.close()
        except (IpTimeError, ValueError) as err:
            _LOGGER.debug("EasyMesh detection failed, assuming no mesh: %s", err)
            return False
        # The "none" radio button is checked when EasyMesh is switched off.
        return finder.attributes is not None and "checked" not in finder.attributes

    def _stations_mesh(self) -> dict[str, Station]:
        try:
            reply = json.loads(self._get_text("/easymesh/api.cgi?key=topology"))
        except (IpTimeError, ValueError) as err:
            _LOGGER.debug("Could not read the EasyMesh topology: %s", err)
            return {}
        entries = reply.get("station") if isinstance(reply, dict) else None
        stations: dict[str, Station] = {}
        for item in entries or []:
            if not isinstance(item, dict):
                continue
            if item.get("connection") in (None, "", "Unknown", "WIRED"):
                continue
            if (mac := normalize_mac(item.get("mac"))) is None:
                continue
            stations[mac] = Station(
                mac=mac,
                ip=_text_or_none(item.get("ip")),
                band=_band_from_mesh_mode(item.get("mode")),
                rssi=_to_int(item.get("rssi")),
                mesh=True,
            )
        return stations

    # HTTP helpers --------------------------------------------------------

    def _request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        try:
            return self._http.request(
                method, f"{self.base_url}{path}", timeout=self._timeout, **kwargs
            )
        except (requests.ConnectionError, requests.Timeout) as err:
            raise IpTimeConnectionError(f"Cannot reach {self.base_url}: {err}") from err
        except requests.RequestException as err:
            raise IpTimeProtocolError(f"Request to {path} failed: {err}") from err

    def _get_text(self, path: str, *, missing_ok: bool = False) -> str | None:
        response = self._request("GET", path)
        if response.status_code >= 400:
            if missing_ok:
                return None
            raise IpTimeProtocolError(f"HTTP {response.status_code} for {path}")
        return _decode(response.content)

    def _rpc_raw(
        self, method: str, params: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any], requests.Response]:
        payload: dict[str, Any] = {"method": method}
        if params is not None:
            payload["params"] = params
        response = self._request("POST", "/cgi/service.cgi", json=payload)
        if response.status_code in (401, 403):
            raise IpTimeSessionExpired(f"HTTP {response.status_code} for {method}")
        if response.status_code >= 400:
            raise IpTimeProtocolError(f"HTTP {response.status_code} for {method}")
        page = _decode(response.content)
        try:
            reply = json.loads(page)
        except ValueError as err:
            self.last_problem = f"{method}: {_excerpt(page)}"
            raise IpTimeProtocolError(f"{method} did not return JSON") from err
        if not isinstance(reply, dict):
            self.last_problem = f"{method}: {_excerpt(page)}"
            raise IpTimeProtocolError(f"{method} returned an unexpected shape")
        return reply, response

    def _rpc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        reply, _response = self._rpc_raw(method, params)
        if reply.get("error"):
            if _rpc_error_code(reply) == RPC_UNAUTHENTICATED:
                raise IpTimeSessionExpired(f"{method}: not authenticated")
            raise IpTimeProtocolError(f"{method} failed: {reply['error']!r}")
        return reply.get("result")


def _rpc_error_code(reply: dict[str, Any]) -> int | None:
    error = reply.get("error")
    if isinstance(error, dict):
        return _to_int(error.get("code"))
    return None
