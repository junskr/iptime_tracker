"""A small stand-in for the admin web server of ipTIME routers.

It follows the request and response shapes the client relies on for the
three admin interface generations, so the HTTP code paths can be exercised
without real hardware.
"""

from __future__ import annotations

from dataclasses import dataclass
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import threading
from typing import Any
from urllib.parse import parse_qs, urlsplit

SESSION_TIMEOUT_LEGACY = (
    '<html><script>parent.parent.location = "/sess-bin/login_session.cgi?noauto=1";'
    " //session_timeout </script></html>"
)
SESSION_TIMEOUT_MOBILE = (
    '<html><script>parent.parent.location = "/m_login.cgi?noauto=1";'
    " //session_timeout </script></html>"
)


@dataclass
class FakeStation:
    """A client of the fake router."""

    mac: str
    ip: str
    band: str = "5g"
    rssi: int = -50
    hostname: str | None = None
    wired: bool = False


class FakeRouter:
    """Threaded HTTP server that imitates one admin interface generation."""

    def __init__(
        self,
        mode: str,
        *,
        username: str = "admin",
        password: str = "secret",
        captcha: bool = False,
        mesh: bool = False,
        login_style: str = "script_cookie",
    ) -> None:
        self.mode = mode
        self.username = username
        self.password = password
        self.captcha = captcha
        self.mesh = mesh
        self.login_style = login_style
        self.stations: list[FakeStation] = []
        self.mesh_stations: list[dict[str, Any]] = []
        self.sessions: set[str] = set()
        self.logins = 0
        self.requests: list[str] = []
        self._server = _Server(("127.0.0.1", 0), _make_handler(self))
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def host(self) -> str:
        return f"127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> FakeRouter:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        # Joins the request threads, so no thread outlives the test.
        self._server.server_close()
        self._thread.join(timeout=5)

    def expire_sessions(self) -> None:
        self.sessions.clear()

    # Routing -----------------------------------------------------------

    def handle(self, handler: _Handler, method: str, body: bytes) -> None:
        url = urlsplit(handler.path)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        self.requests.append(f"{method} {handler.path}")
        route = getattr(self, f"_route_{self.mode}")
        route(handler, method, url.path, query, body)

    def _new_session(self) -> str:
        token = secrets.token_hex(8)
        self.sessions.add(token)
        self.logins += 1
        return token

    def _route_new(self, h, method, path, query, body) -> None:
        if path == "/ui/flutter_bootstrap.js":
            h.send_body(200, b'_flutter.loader.load({serviceUrl: "/cgi/service.cgi"});')
            return
        if path == "/easymesh/api.cgi":
            self._mesh_topology(h)
            return
        if path != "/cgi/service.cgi" or method != "POST":
            h.send_body(404, b"not found")
            return
        request = json.loads(body or b"{}")
        rpc = request.get("method")
        if rpc == "session/login":
            params = request.get("params") or {}
            if params.get("id") != self.username or params.get("pw") != self.password:
                h.send_json({"error": {"code": -31996, "message": "login fail"}})
            elif self.captcha:
                h.send_json({"error": {"code": -31997, "message": "captcha"}})
            else:
                token = self._new_session()
                h.send_json(
                    {"result": {"login": True}},
                    headers=[("Set-Cookie", f"efm_session_id={token}; Path=/")],
                )
            return
        if not h.session_valid(self.sessions):
            h.send_json({"error": {"code": -31998, "message": "Unauthenticated"}})
            return
        if rpc == "network/interface/lan/stations":
            h.send_json({"result": [self._new_station(st) for st in self.stations]})
        elif rpc == "session/update":
            h.send_json({"result": True})
        elif rpc == "easymesh/info":
            h.send_json({"result": {"active": self.mesh, "role": "controller"}})
        else:
            h.send_json({"error": {"code": -32601, "message": "unknown method"}})

    @staticmethod
    def _new_station(station: FakeStation) -> dict[str, Any]:
        kind = "wired" if station.wired else "wireless"
        return {
            "mac": station.mac,
            "info": {"ip": station.ip, "hostname": station.hostname},
            "connection": {
                "type": kind,
                kind: {
                    "bss": f"{station.band}.1",
                    "rssi": station.rssi,
                    "duration": 3723,
                    "down_speed": 866,
                    "up_speed": 866,
                    "down_bytes": 123456,
                    "up_bytes": 65432,
                },
            },
        }

    def _route_mobile(self, h, method, path, query, body) -> None:
        if path.startswith("/ui/"):
            h.send_body(404, b"not found")
        elif path == "/login/hostinfo2.cgi":
            h.send_body(200, b"product_name=FAKE-AX1\niux=1\niux_package_installed=1\n", "text/plain")
        elif path == "/m_handler.cgi" and method == "POST":
            self._form_login(h, body, SESSION_TIMEOUT_MOBILE)
        elif path == "/m_login.cgi":
            h.send_body(200, b"<html></html>")
        elif path == "/cgi/iux_get.cgi":
            self._mobile_status(h, query)
        elif path == "/easymesh/api.cgi":
            self._mesh_topology(h)
        else:
            h.send_body(404, b"not found")

    def _mobile_status(self, h, query) -> None:
        if not h.session_valid(self.sessions):
            h.send_body(200, b'<html><script> top.location = "/m_login.cgi";</script></html>')
            return
        if query.get("smenu") == "info":
            h.send_json({"easymesh": {"mode": "controller"}} if self.mesh else {"sysinfo": {}})
            return
        band = query.get("wlmode")
        stalist: list[dict[str, Any]] = [
            {
                "mac": st.mac.replace(":", "-"),
                "ipaddr": st.ip,
                "day": 0,
                "hour": 1,
                "min": 2,
                "sec": 3,
                "name": "테스트폰",
            }
            for st in self.stations
            if not st.wired and st.band == band
        ]
        stalist.append({})
        # Mobile pages are served in CP949 by older firmware.
        h.send_body(200, json.dumps({"stalist": stalist}, ensure_ascii=False).encode("cp949"), "text/plain")

    def _route_legacy(self, h, method, path, query, body) -> None:
        if path.startswith("/ui/"):
            h.send_body(404, b"not found")
        elif path == "/login/hostinfo2.cgi":
            h.send_body(200, b"product_name=A3004NS-M\n", "text/plain")
        elif path == "/sess-bin/login_handler.cgi" and method == "POST":
            self._form_login(h, body, SESSION_TIMEOUT_LEGACY)
        elif path == "/sess-bin/login_session.cgi":
            h.send_body(200, b"<html></html>")
        elif path == "/sess-bin/timepro.cgi":
            self._legacy_page(h, query)
        elif path == "/easymesh/api.cgi":
            self._mesh_topology(h)
        else:
            h.send_body(404, b"not found")

    def _legacy_page(self, h, query) -> None:
        if not h.session_valid(self.sessions):
            h.send_body(200, SESSION_TIMEOUT_LEGACY.encode())
            return
        if query.get("smenu") == "easymesh":
            checked = "" if self.mesh else " checked"
            page = (
                '<html><body><form><input type="radio" name="mode" id="mode_none" '
                f'value="none"{checked}><input type="radio" name="mode" '
                'id="mode_controller" value="controller"></form></body></html>'
            )
            h.send_body(200, page.encode())
            return
        band = "2g" if query.get("bssidx") == "0" else "5g"
        rows = "".join(
            f"<tr><td>{st.mac.replace(':', '-')}</td><td><img src=\"/images/s4.gif\"></td>"
            f"<td>0일 1시간 2분</td><td><span class=\"gray_text\">({st.ip})</span></td></tr>"
            for st in self.stations
            if not st.wired and st.band == band
        )
        page = (
            "<html><body><table>"
            "<tr><td class=\"item_title\">MAC 주소</td><td>접속 정보</td></tr>"
            f"{rows}</table></body></html>"
        )
        h.send_body(200, page.encode("cp949"))

    def _form_login(self, h, body: bytes, failure_page: str) -> None:
        form = {key: values[0] for key, values in parse_qs(body.decode()).items()}
        if form.get("username") != self.username or form.get("passwd") != self.password:
            h.send_body(200, failure_page.encode())
            return
        token = self._new_session()
        if self.login_style == "set_cookie_header":
            h.send_body(
                200,
                b"<html><script>parent.location.href='/';</script></html>",
                headers=[("Set-Cookie", f"efm_session_id={token}; Path=/")],
            )
        elif self.login_style == "bare_token":
            h.send_body(
                200,
                f"<html><script>var sid='{token}'; parent.location.href='/main.cgi';</script></html>".encode(),
            )
        else:
            h.send_body(
                200,
                f"<html><script>setCookie('efm_session_id', '{token}'); "
                "parent.location.href='/sess-bin/timepro.cgi?tmenu=main_frame';</script></html>".encode(),
            )

    def _mesh_topology(self, h) -> None:
        if not h.session_valid(self.sessions):
            h.send_body(200, SESSION_TIMEOUT_LEGACY.encode())
            return
        h.send_json({"station": self.mesh_stations})


class _Server(ThreadingHTTPServer):
    daemon_threads = False
    block_on_close = True


class _Handler(BaseHTTPRequestHandler):
    router: FakeRouter
    # One request per connection keeps request threads short lived.
    protocol_version = "HTTP/1.0"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:
        self.router.handle(self, "GET", b"")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        self.router.handle(self, "POST", self.rfile.read(length))

    def session_valid(self, sessions: set[str]) -> bool:
        cookie = SimpleCookie()
        cookie.load(self.headers.get("Cookie") or "")
        morsel = cookie.get("efm_session_id")
        return morsel is not None and morsel.value in sessions

    def send_body(
        self,
        status: int,
        body: bytes,
        content_type: str = "text/html",
        headers: list[tuple[str, str]] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        # ipTIME firmware sends header values with stray control characters,
        # which aiohttp refuses; the client must tolerate them.
        self.send_header("X-Frame-Options", "SAMEORIGIN\x01")
        for name, value in headers or []:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, payload: Any, headers: list[tuple[str, str]] | None = None) -> None:
        self.send_body(200, json.dumps(payload).encode(), "application/json", headers)


def _make_handler(router: FakeRouter) -> type[_Handler]:
    return type("RouterHandler", (_Handler,), {"router": router})
