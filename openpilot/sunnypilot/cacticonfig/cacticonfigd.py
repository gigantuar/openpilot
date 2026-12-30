"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

CactiConfig as started by its switch on the device's screen. It serves until the switch is turned off or the device
restarts. It waits for a Wi-Fi address and follows the address when it changes, as when the device becomes the
hotspot, so it is never on another interface. The token is new each time and is shown on the device's screen only.
Nothing here prints it. A browser signed in on one address has to sign in again on the next.
"""
import errno
import signal
import threading
import time
from collections.abc import Callable
from pathlib import Path

from openpilot.common.params import Params
from openpilot.sunnypilot.cacticonfig import status
from openpilot.sunnypilot.cacticonfig.access import Access, show
from openpilot.sunnypilot.cacticonfig.live import Live
from openpilot.sunnypilot.cacticonfig.network import DEFAULT_PORT, everywhere, interface_address
from openpilot.sunnypilot.cacticonfig.server import ON_SCREEN, Server, Site
from openpilot.sunnypilot.cacticonfig.status import Status

SWITCH = "CactiConfigEnabled"
POLL = 2.  # s between checks of the Wi-Fi address
LEFT_BEHIND = 3  # checks in a row with the switch off before it stops by itself, in case no manager is left to stop it


class Service:
  """The server on the current Wi-Fi address, and the status the device's screen reads."""

  def __init__(self, site: Site, port: int = DEFAULT_PORT, address: Callable[[], str | None] | None = None,
               status_path: Path | None = None):
    self.site = site
    self._port = port
    self._address = interface_address if address is None else address
    self._status_path = status.default_path() if status_path is None else status_path
    self._server: Server | None = None
    self._thread: threading.Thread | None = None
    self._host: str | None = None
    self._served: str | None = None  # the address last served on
    self._busy = False
    self._told: Status | None = None

  def step(self) -> Status:
    """One check of the Wi-Fi address. Serves on it, moves to it, or waits for one."""
    host = self._address()
    if host is not None and everywhere(host):
      host = None  # one address or none, never every interface
    if self._server is not None and (host != self._host or self._thread is None or not self._thread.is_alive()):
      self._close()
    if self._server is None:
      self._busy = False
      if host is not None:
        self._open(host)
    return self._tell()

  def _open(self, host: str) -> None:
    try:
      server = Server(host, self._port, self.site)
    except OSError as e:
      self._busy = e.errno == errno.EADDRINUSE  # any other error means the address is gone again, so wait for the next
      return
    thread = threading.Thread(target=server.serve_forever, name="server", daemon=True)
    try:
      thread.start()
    except RuntimeError:  # no thread could be started, so try again at the next check
      server.server_close()
      self.site.address = None
      return
    if self._served not in (None, host):
      # sessions belong to the address they were given on. A browser still holding one would otherwise go on sending
      # it to whatever has the old address next
      self.site.access.renew()
    self._server, self._thread, self._host, self._served = server, thread, host, host

  def _close(self) -> None:
    if self._server is None:
      return
    self._server.shutdown()
    self._server.server_close()
    if self._thread is not None:
      self._thread.join(5)
    self._server = self._thread = self._host = None
    self.site.address = None

  def _status(self) -> Status:
    if self._server is not None and self.site.address is not None:
      return Status(status.SERVING, self.site.address, show(self.site.access.token))
    return Status(status.BUSY if self._busy else status.WAITING)

  def _tell(self) -> Status:
    now = self._status()
    status.write(now, self._status_path)  # written every time, because it is also the sign that the service is alive
    if now != self._told:
      self._told = now
      self.site.note({status.SERVING: f"serving on {now.address}", status.WAITING: "waiting for a Wi-Fi address",
                      status.BUSY: f"port {self._port} is in use: waiting for it"}[now.state])
    return now

  def stop(self) -> None:
    self._close()
    status.remove(self._status_path)
    self._told = None


def _stop(signum, frame) -> None:
  raise KeyboardInterrupt


def main(port: int = DEFAULT_PORT, poll: float = POLL) -> None:
  params = Params()
  live = Live()
  service = Service(Site(params, live, Access(), token_place=ON_SCREEN), port)
  signal.signal(signal.SIGTERM, _stop)
  live.start()
  off = 0
  try:
    # the manager stops it as soon as the switch goes off. A manager that was killed can't, and the next one starts
    # with the switch off. So it also stops by itself once the switch has stayed off
    while off < LEFT_BEHIND:
      service.step()
      time.sleep(poll)
      off = 0 if params.get_bool(SWITCH) else off + 1
  except KeyboardInterrupt:
    pass
  finally:
    service.stop()
    live.stop()

