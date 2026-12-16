"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

A running server for the tests, with stand-ins for what it serves from: settings of the test's own, live messages
the test puts in, and settings files in a folder of the test's own.
"""
import http.client
import json
import shutil
import tempfile
import threading
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot.cacticonfig import access, files, server
from openpilot.sunnypilot.cacticonfig.live import Live

TOKEN = "ABCDEFGH"


class Answer:
  def __init__(self, response: http.client.HTTPResponse):
    self.status = response.status
    self.headers = response.headers
    self.body = response.read()

  @property
  def text(self) -> str:
    return self.body.decode()

  @property
  def json(self):
    return json.loads(self.body)


class ServerTestCase(OpenpilotTestCase):
  def setUp(self):
    super().setUp()
    self.params = Params()
    self.live = Live()
    self.notes: list[str] = []
    self.folder = Path(tempfile.mkdtemp())
    self.addCleanup(shutil.rmtree, self.folder, True)
    self.owntracks = files.owntracks_file(self.folder / "owntracks")
    self.rsyncbackup = files.rsyncbackup_file(self.folder / "rsyncbackup")
    self.site = server.Site(self.params, self.live, access.Access(TOKEN), note=self.notes.append, config_files=(self.owntracks, self.rsyncbackup))
    self.server = server.Server("127.0.0.1", 0, self.site)
    self.port = self.server.server_address[1]
    thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    self.addCleanup(self._stop, thread)

  def _stop(self, thread):
    self.server.shutdown()
    self.server.server_close()
    thread.join(5)

  def request(self, method: str, path: str, *, session: str | None = None, host: str | None = None, origin: str | None = None,
              body: str | None = None, length: int | None = None, content_type: str | None = None) -> Answer:
    conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
    self.addCleanup(conn.close)
    conn.putrequest(method, path, skip_host=True)
    conn.putheader("Host", f"127.0.0.1:{self.port}" if host is None else host)
    if session is not None:
      conn.putheader("Cookie", f"{server.COOKIE}={session}")
    if origin is not None:
      conn.putheader("Origin", origin)
    if content_type is not None:
      conn.putheader("Content-Type", content_type)
    data = (body or "").encode()
    if method == "POST":
      conn.putheader("Content-Length", str(len(data) if length is None else length))
    conn.endheaders(data if method == "POST" else None)
    return Answer(conn.getresponse())

  def get(self, path, **kwargs) -> Answer:
    return self.request("GET", path, **kwargs)

  def sign_in(self) -> str:
    answer = self.get(f"/?token={TOKEN}")
    self.assertEqual(answer.status, 303)
    return SimpleCookie(answer.headers["Set-Cookie"])[server.COOKIE].value

  def post(self, path: str, data: Any, **kwargs) -> Answer:
    """A change, sent as the page sends it."""
    return self.request("POST", path, body=json.dumps(data), content_type="application/json", **kwargs)

  # what the device is doing, as openpilot would report it
  def offroad(self) -> None:
    self.params.put_bool("IsOffroad", True, block=True)

  def onroad(self, engaged: bool = False, steering: bool = False) -> None:
    self.params.put_bool("IsOffroad", False, block=True)
    self.live.put("selfdriveState", {"enabled": engaged})
    self.live.put("selfdriveStateSP", {"mads": {"enabled": steering}})
