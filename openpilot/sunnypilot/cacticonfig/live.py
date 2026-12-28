"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

The device's live messages, kept as the latest of each for the page. Nothing is published. When openpilot
isn't running there are no messages, and every reading is None.
"""
import threading
import time
from collections.abc import Callable
from typing import Any

from openpilot.cereal import messaging

SERVICES = ("deviceState", "managerState", "selfdriveState", "selfdriveStateSP", "modelManagerSP", "backupManagerSP", "pandaStates")


def _ignition(states: Any) -> dict[str, Any]:
  return {"ignition": any(state.ignitionLine or state.ignitionCan for state in states)}


def _parts(*names: str) -> Callable[[Any], dict[str, Any]]:
  return lambda message: {name: value for name, value in message.to_dict().items() if name in names}


# What is kept of a message that is large or a list. The model manager, for one, sends its whole list of models
# every second
KEPT: dict[str, Callable[[Any], dict[str, Any]]] = {
  "modelManagerSP": lambda message: {"selectedBundle": message.selectedBundle.to_dict()},
  "backupManagerSP": _parts("backupStatus", "restoreStatus", "backupProgress", "restoreProgress", "lastError"),
  "pandaStates": _ignition,
}
POLL = 0.5  # s between checks. Only the latest message of each service is taken
STALE = 5.  # s after which a message is stale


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
    while not self._stop.wait(POLL):
      sm.update(0)
      now = time.monotonic()
      for service in SERVICES:
        if sm.updated[service]:
          kept = KEPT.get(service)
          self.put(service, sm[service].to_dict() if kept is None else kept(sm[service]), now)

  def put(self, service: str, message: dict[str, Any], now: float | None = None) -> None:
    with self._lock:
      self._latest[service] = (time.monotonic() if now is None else now, message)

  def get(self, service: str) -> dict[str, Any] | None:
    """The service's latest message, or None if there is none or it is old."""
    with self._lock:
      at, message = self._latest.get(service, (0., None))
    return message if message is not None and time.monotonic() - at < STALE else None
