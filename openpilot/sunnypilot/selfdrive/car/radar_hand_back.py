"""
Handing the cruise back to the car's own radar during a drive, on cars where openpilot has silenced it.

The request is a setting made on the device with the car parked. The car code decides whether a hand-back starts and
carries it out; it doesn't touch the settings store. When it reports the radar back, openpilot is restarted and comes up
with the car's own cruise. A request the car code doesn't take up, or a hand-back it calls off, clears the setting: a
request counts once.
"""
from typing import Protocol

from openpilot.common.params import Params

REQUEST = "RadarHandBackRequested"
RESTART = "OnroadCycleRequested"
RESTART_AGAIN_READS = 30  # reads of the setting from one request to restart to the next: 3 s

RETURNED = "returned"


class HandsBack(Protocol):
  """The part of a car interface this needs"""
  def set_radar_hand_back(self, requested: bool) -> None: ...
  def get_radar_hand_back(self) -> str: ...


class RadarHandBack:
  def __init__(self, CI: HandsBack, params: Params):
    self.CI = CI
    self.params = params
    self.requested = False  # the setting, as last read
    self.passed = False     # what the car code was last told
    self.dropped = False
    self.returned = False
    self.reads = 0

  def read(self) -> None:
    """From the car process's side thread, ten times a second"""
    if self.dropped:
      self.params.put_bool(REQUEST, False, block=True)
      self.requested = False
      self.dropped = False
    else:
      self.requested = self.params.get_bool(REQUEST)

    # the restart is asked for in the control step; here only again, should openpilot still be running
    if self.returned:
      self.reads += 1
      if self.reads % RESTART_AGAIN_READS == 0:
        self.params.put_bool(RESTART, True, block=True)

  def update(self) -> None:
    """Once per control step, after the car code's"""
    state = self.CI.get_radar_hand_back()
    if state == RETURNED and not self.returned:
      self.returned = True
      # written at once: the panda lets nothing through by now, and the camera is cut off from the car until the restart
      self.params.put_bool(RESTART, True, block=True)

    # told in the last step, the car code has not started a hand-back or has called it off
    if self.passed and state == "":
      self.dropped = True
    self.passed = self.requested and not self.dropped
    self.CI.set_radar_hand_back(self.passed)
