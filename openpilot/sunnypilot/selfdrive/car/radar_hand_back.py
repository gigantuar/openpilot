"""
Handing the cruise back to the car's own radar during a drive, on cars where openpilot has silenced it.

The request is a setting made on the device with the car parked. The car code decides whether a hand-back starts and
carries it out; it doesn't touch the settings store. When it reports the radar back, openpilot is restarted and comes up
with the car's own cruise. A request the car code doesn't take up, or a hand-back it calls off, clears the setting: a
request counts once.

While the radar is silenced, stopping openpilot leaves the car without a cruise. The car process keeps that in a setting
of its own, and whatever takes openpilot offroad, restarts it or shuts the device down on a saved request asks for a
hand-back first.
"""
import time
from typing import Protocol

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog

REQUEST = "RadarHandBackRequested"
SILENCED = "RadarSilenced"
RESTART = "OnroadCycleRequested"
RESTART_AGAIN_READS = 30  # reads of the setting from one request to restart to the next: 3 s
HOLD_TIMEOUT = 20.  # s, the longest a request waits for a hand-back: the radar is back about 5 s after it is left alone

RETURNED = "returned"


class HandsBack(Protocol):
  """The part of a car interface this needs"""
  def set_radar_hand_back(self, requested: bool) -> None: ...
  def get_radar_hand_back(self) -> str: ...
  def get_radar_silenced(self) -> bool: ...


class RadarHandBack:
  def __init__(self, CI: HandsBack, params: Params):
    self.CI = CI
    self.params = params
    self.requested = False  # the setting, as last read
    self.passed = False     # what the car code was last told
    self.dropped = False
    self.returned = False
    self.silenced = False
    self.silenced_saved = params.get_bool(SILENCED)  # as it stands: one left behind is put right at the first read
    self.reads = 0

  def read(self) -> None:
    """From the car process's side thread, ten times a second"""
    if self.dropped:
      self.params.put_bool(REQUEST, False, block=True)
      self.requested = False
      self.dropped = False
    else:
      self.requested = self.params.get_bool(REQUEST)

    # written only as it changes: once openpilot stops the manager clears it, and this thread may still be running
    silenced = self.silenced
    if silenced != self.silenced_saved:
      self.params.put_bool(SILENCED, silenced, block=True)
      self.silenced_saved = silenced

    # the restart is asked for in the control step; here only again, should openpilot still be running
    if self.returned:
      self.reads += 1
      if self.reads % RESTART_AGAIN_READS == 0:
        self.params.put_bool(RESTART, True, block=True)

  def update(self) -> None:
    """Once per control step, after the car code's"""
    state = self.CI.get_radar_hand_back()
    self.silenced = self.CI.get_radar_silenced()
    if state == RETURNED and not self.returned:
      self.returned = True
      # written at once: the panda lets nothing through by now, and the camera is cut off from the car until the restart
      self.params.put_bool(SILENCED, False, block=True)  # first, so that the restart is not held for a hand-back
      self.silenced_saved = False
      self.params.put_bool(RESTART, True, block=True)

    # told in the last step, the car code has not started a hand-back or has called it off
    if self.passed and state == "":
      self.dropped = True
    self.passed = self.requested and not self.dropped
    self.CI.set_radar_hand_back(self.passed)


class HandBackFirst:
  """
  For a process that takes openpilot offroad, restarts it or shuts the device down on a saved request. While the radar
  is silenced such a request is held and a hand-back asked for; it passes once the radar is back, or after
  HOLD_TIMEOUT. A hand-back the car code doesn't take up or calls off, as anywhere but in Park, clears the request
  instead. A request withdrawn while it waits takes the hand-back with it; one that went ahead at the time limit
  leaves it asked for, so that the radar is not silenced again just before openpilot stops.
  """

  def __init__(self, params: Params):
    self.params = params
    self.held: dict[str, float] = {}  # the requests waiting for a hand-back, and since when
    self.unanswered: set[str] = set()  # those whose hand-back was found cleared at the last look
    self.timed_out: set[str] = set()  # those that went ahead without the radar

  def passes(self, key: str) -> bool:
    """Whether the request saved under key is made, and to be acted on now"""
    requested = self.params.get_bool(key)
    try:
      return self._passes(key) if requested else self._withdrawn(key)
    except Exception:
      cloudlog.exception(f"radar hand-back: {key} not held")
      return requested

  def _withdrawn(self, key: str) -> bool:
    timed_out = key in self.timed_out
    if self._let_go(key) and not self.held and not timed_out:
      self.params.put_bool(REQUEST, False, block=True)
    return False

  def _let_go(self, key: str) -> bool:
    self.unanswered.discard(key)
    self.timed_out.discard(key)
    return self.held.pop(key, None) is not None

  def _passes(self, key: str) -> bool:
    if not self.params.get_bool(SILENCED):
      if self._let_go(key):
        cloudlog.warning(f"radar hand-back: the radar is back, {key} goes ahead")
      return True

    now = time.monotonic()
    if key not in self.held:
      cloudlog.warning(f"radar hand-back: asked for, {key} waits")
      self.held[key] = now
      self.params.put_bool(REQUEST, True, block=True)
    elif now - self.held[key] >= HOLD_TIMEOUT:
      if key not in self.timed_out:
        cloudlog.error(f"radar hand-back: the radar is not back after {HOLD_TIMEOUT:.0f} s, {key} goes ahead")
      self.timed_out.add(key)
      return True
    elif self.params.get_bool(REQUEST):
      self.unanswered.discard(key)
    elif key not in self.unanswered:
      # not yet: as openpilot stops, the manager clears this setting and the radar's, one after the other
      self.unanswered.add(key)
    else:
      cloudlog.warning(f"radar hand-back: not taken up, {key} is dropped")
      self._let_go(key)
      self.params.put_bool(key, False, block=True)
    return False
