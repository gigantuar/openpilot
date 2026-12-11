"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

The web server: Python's own, as the rest of the device uses. It listens on one address, answers only
requests made to that address by name, and gives the device's data only to a browser that has given the token.
The page's own files (web/) are public: they are part of the open source and hold nothing of the device.
"""
import datetime
import json
import sys
import traceback
from collections.abc import Callable
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import SplitResult, parse_qs, urlsplit

from openpilot.common.params import Params
from openpilot.sunnypilot.cacticonfig import device, settings
from openpilot.sunnypilot.cacticonfig.access import Access, TooManyAttempts
from openpilot.sunnypilot.cacticonfig.live import Live

WEB = Path(__file__).parent / "web"
COOKIE = "cacticonfig"
BODY_LIMIT = 64 * 1024  # bytes of a request's body
CONTENT_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".png": "image/png",
}
HEADERS = {  # on every answer
  "Cache-Control": "no-store",
  "Content-Security-Policy": "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
  "Referrer-Policy": "no-referrer",
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
}
SIGN_IN_MESSAGES = {
  HTTPStatus.OK: "",
  HTTPStatus.UNAUTHORIZED: "That isn't the token. It is on the terminal that started CactiConfig.",
  HTTPStatus.TOO_MANY_REQUESTS: "Too many wrong tokens. Wait a minute, then try again.",
}


class NotFound(Exception):
  pass


def say(text: str) -> None:
  print(text, flush=True)  # at once, also when the output isn't a terminal


class Site:
  """What the server serves from: the device's settings, its live messages and who may see them."""

  def __init__(self, params: Params, live: Live, access: Access, verbose: bool = False, note: Callable[[str], None] = say):
    self.params = params
    self.live = live
    self.access = access
    self.verbose = verbose
    self._note = note
    self.address: str | None = None  # where the server listens, once it does

  def note(self, text: str) -> None:
    """A line for the terminal that started the server: who signed in, and later what was changed. Only what can be
    printed is: a request or a value can't make the terminal do anything."""
    plain = "".join(c if c == "\n" or c.isprintable() else c.encode("unicode_escape").decode() for c in text)
    self._note(f"{datetime.datetime.now():%H:%M:%S}  {plain}")

  # The device's data, by path. Each needs a signed-in browser.
  def read(self, path: str) -> Any:
    if path == "/api/overview":
      return device.overview(self.params, self.live, self.address)
    if path == "/api/settings":
      return {"settings": settings.summary(self.params)}
    if path.startswith("/api/settings/"):
      try:
        return settings.detail(self.params, path.removeprefix("/api/settings/"))
      except settings.UnknownSetting as e:
        raise NotFound from e
    raise NotFound


class Handler(BaseHTTPRequestHandler):
  protocol_version = "HTTP/1.1"
  server_version = "CactiConfig"
  sys_version = ""
  timeout = 30  # s before an idle connection is closed

  @property
  def app(self) -> "Server":
    assert isinstance(self.server, Server)
    return self.server

  def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
    if self.app.site.verbose:
      self.app.site.note(f"{self.client_address[0]}  {format % args}")

  def _send(self, status: HTTPStatus, body: bytes, content_type: str, headers: dict[str, str] | None = None) -> None:
    self.send_response(status)
    for name, value in {**HEADERS, "Content-Type": content_type, "Content-Length": str(len(body)), **(headers or {})}.items():
      self.send_header(name, value)
    self.end_headers()
    self.wfile.write(body)

  def _json(self, status: HTTPStatus, data: Any) -> None:
    self._send(status, json.dumps(data, separators=(",", ":")).encode(), "application/json")

  def _error(self, status: HTTPStatus, text: str) -> None:
    self._json(status, {"error": text})

  def _redirect(self, location: str, headers: dict[str, str] | None = None) -> None:
    self._send(HTTPStatus.SEE_OTHER, b"", "text/plain", {"Location": location, **(headers or {})})

  def _file(self, name: str, status: HTTPStatus = HTTPStatus.OK, replace: tuple[str, str] | None = None) -> None:
    """One of the page's own files. Only names found in web/ when the server started are served."""
    if name not in self.app.files:
      self._error(HTTPStatus.NOT_FOUND, "not found")
      return
    body = (WEB / name).read_bytes()
    if replace is not None:
      body = body.replace(replace[0].encode(), replace[1].encode())
    self._send(status, body, CONTENT_TYPES[Path(name).suffix])

  def _session(self) -> str | None:
    try:
      cookie = SimpleCookie(self.headers.get("Cookie", ""))
    except CookieError:
      return None
    return cookie[COOKIE].value if COOKIE in cookie else None

  def _sign_in(self, token: str) -> None:
    site, who = self.app.site, self.client_address[0]
    try:
      session = site.access.sign_in(token)
    except TooManyAttempts:
      site.note(f"{who}  too many wrong tokens: sign-in is held for a minute")
      self._sign_in_page(HTTPStatus.TOO_MANY_REQUESTS)
      return
    if session is None:
      site.note(f"{who}  wrong token")
      self._sign_in_page(HTTPStatus.UNAUTHORIZED)
      return
    site.note(f"{who}  signed in")
    # back to the page without the token in the address, so it stays out of the browser's history
    self._redirect("/", {"Set-Cookie": f"{COOKIE}={session}; Path=/; HttpOnly; SameSite=Strict"})

  def _sign_in_page(self, status: HTTPStatus = HTTPStatus.OK) -> None:
    self._file("login.html", status, ("<!--message-->", SIGN_IN_MESSAGES[status]))

  def _body(self) -> bytes | None:
    try:
      length = int(self.headers.get("Content-Length", "0"))
    except ValueError:
      length = -1
    if not 0 <= length <= BODY_LIMIT:
      self.close_connection = True  # the body is left unread
      self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "the request is too large")
      return None
    return self.rfile.read(length)

  def _allowed(self) -> bool:
    """Only requests made to this server by its own address: a page elsewhere that points a name of its own
    at this address gets nothing, and neither does a request another site makes a browser send."""
    if self.headers.get("Host") not in self.app.hosts:
      self.close_connection = True
      self._error(HTTPStatus.MISDIRECTED_REQUEST, "this server answers only to its own address")
      return False
    origin = self.headers.get("Origin")
    if origin is not None and origin not in self.app.origins:
      self.close_connection = True
      self._error(HTTPStatus.FORBIDDEN, "requests from other sites are refused")
      return False
    return True

  def _url(self) -> SplitResult | None:
    try:
      return urlsplit(self.path)
    except ValueError:
      self._error(HTTPStatus.BAD_REQUEST, "that isn't an address of this server")
      return None

  def do_GET(self) -> None:
    if not self._allowed() or (url := self._url()) is None:
      return
    signed_in = self.app.site.access.signed_in(self._session())
    if url.path in ("/", "/login") and (token := parse_qs(url.query).get("token")):
      self._sign_in(token[0])
    elif url.path == "/login":
      self._sign_in_page()
    elif url.path.startswith("/static/"):
      self._file(url.path.removeprefix("/static/"))
    elif url.path == "/" and signed_in:
      self._file("index.html")
    elif url.path == "/":
      self._redirect("/login")
    elif not signed_in:
      self._error(HTTPStatus.UNAUTHORIZED, "sign in first")
    else:
      self._api(lambda: self.app.site.read(url.path))

  def do_POST(self) -> None:
    if not self._allowed():
      return
    body = self._body()
    if body is None or (url := self._url()) is None:
      return
    if url.path == "/login":
      self._sign_in(parse_qs(body.decode("utf-8", "replace")).get("token", [""])[0])
    elif not self.app.site.access.signed_in(self._session()):
      self._error(HTTPStatus.UNAUTHORIZED, "sign in first")
    else:
      self._error(HTTPStatus.NOT_FOUND, "not found")

  def _api(self, answer: Callable[[], Any]) -> None:
    try:
      data = answer()
    except NotFound:
      self._error(HTTPStatus.NOT_FOUND, "not found")
    except Exception as e:
      self.app.site.note(f"error answering {self.path}:\n{traceback.format_exc()}")
      self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"{type(e).__name__}: {e}")
    else:
      self._json(HTTPStatus.OK, data)


class Server(ThreadingHTTPServer):
  daemon_threads = True
  allow_reuse_address = True

  def __init__(self, host: str, port: int, site: Site):
    super().__init__((host, port), Handler)
    self.site = site
    port = self.server_address[1]
    site.address = f"{host}:{port}"
    self.hosts = {site.address} | ({host} if port == 80 else set())
    self.origins = {f"http://{name}" for name in self.hosts}
    self.files = {path.name for path in WEB.iterdir() if path.suffix in CONTENT_TYPES}

  def handle_error(self, request: Any, client_address: Any) -> None:
    if not isinstance(sys.exception(), (ConnectionError, TimeoutError)):  # a browser that went away is nothing to report
      super().handle_error(request, client_address)
