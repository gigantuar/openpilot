"""
Handing the cruise back to the car's own radar during a drive, on cars where openpilot has silenced it.

The request is a setting made on the device with the car parked. The car code decides whether a hand-back starts and
carries it out, and it doesn't touch the settings store. When the car code reports the radar back, RadarHandBack asks
for a restart of openpilot, which comes up with the car's own cruise. A request the car code doesn't take up, or a
hand-back it calls off, clears the setting, so a request counts once.
"""
from typing import Protocol

from openpilot.common.params import Params

REQUEST = "RadarHandBackRequested"
RESTART = "OnroadCycleRequested"
RESTART_AGAIN_READS = 30  # reads of the setting between one restart request and the next, which is 3 s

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
    """Called from the car process's side thread, ten times a second"""
    if self.dropped:
      self.params.put_bool(REQUEST, False, block=True)
      self.requested = False
      self.dropped = False
    else:
      self.requested = self.params.get_bool(REQUEST)

    # the control step asks for the restart. This thread only asks again, should openpilot still be running
    if self.returned:
      self.reads += 1
      if self.reads % RESTART_AGAIN_READS == 0:
        self.params.put_bool(RESTART, True, block=True)

  def update(self) -> None:
    """Called once per control step, after the car code's own step"""
    state = self.CI.get_radar_hand_back()
    if state == RETURNED and not self.returned:
      self.returned = True
      # written at once, because by now the panda lets nothing through and the camera is cut off from the car until the restart
      self.params.put_bool(RESTART, True, block=True)

    # the car code was told in the last step, and it has not started a hand-back or has called it off
    if self.passed and state == "":
      self.dropped = True
    self.passed = self.requested and not self.dropped
    self.CI.set_radar_hand_back(self.passed)
