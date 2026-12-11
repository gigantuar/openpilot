"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

The device's live messages, kept as the latest of each for the page. Nothing is published. When openpilot
isn't running there are no messages, and every reading is None.
"""
import threading
import time
from typing import Any

from openpilot.cereal import messaging

SERVICES = ("deviceState", "managerState")
KEEP_INTERVAL = 1.  # s between copies of a service's message
STALE = 5.  # s after which a message no longer counts


class Live:
  def __init__(self) -> None:
    self._latest: dict[str, tuple[float, dict[str, Any]]] = {}
    self._lock = threading.Lock()
    self._stop = threading.Event()
    self._thread: threading.Thread | None = None

  def start(self) -> None:
    self._thread = threading.Thread(target=self._run, name="live", daemon=True)
    self._thread.start()

  def stop(self) -> None:
    self._stop.set()
    if self._thread is not None:
      self._thread.join(2)

  def _run(self) -> None:
    sm = messaging.SubMaster(list(SERVICES))
    while not self._stop.is_set():
      sm.update(1000)
      now = time.monotonic()
      for service in SERVICES:
        if sm.updated[service] and now - self._latest.get(service, (-KEEP_INTERVAL, {}))[0] >= KEEP_INTERVAL:
          self.put(service, sm[service].to_dict(), now)

  def put(self, service: str, message: dict[str, Any], now: float | None = None) -> None:
    with self._lock:
      self._latest[service] = (time.monotonic() if now is None else now, message)

  def get(self, service: str) -> dict[str, Any] | None:
    """The service's latest message, or None if there is none or it is old."""
    with self._lock:
      at, message = self._latest.get(service, (0., None))
    return message if message is not None and time.monotonic() - at < STALE else None
