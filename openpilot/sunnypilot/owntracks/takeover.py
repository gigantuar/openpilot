"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Finds the moments the driver takes over because the car has run out of steering: openpilot was
steering as hard as it can in a curve, hands off, and the driver then pushes the same way. Turning
the wheel for any other reason (a lane change, a turn, a pothole) doesn't count.
"""
MAX_TORQUE = 0.999  # of openpilot's steering range (-1 to 1)
MIN_SPEED = 9.8  # m/s, 22 mph; slower is mostly turning at intersections
MIN_LATERAL_ACCEL = 1.0  # m/s^2 wanted; the steering limit alert has the same minimum
HANDS_OFF_S = 2.0  # the driver must have let go for this long before
LIMIT_MEMORY_S = 1.0  # the steering counts as at its limit for this long afterwards, because the first touch can fall between two updates
MAX_GAP_S = 1.0  # start over after a longer gap between updates


class TakeoverDetector:
  def __init__(self, max_torque: float = MAX_TORQUE):
    self.max_torque = max_torque
    self.reset()

  def reset(self) -> None:
    self._last: float | None = None
    self._hands_off_since: float | None = None
    self._limit = 0.0  # openpilot's torque when it was last at the limit, hands off...
    self._limit_time = 0.0  # ...and when that was

  def update(self, now: float, lat_active: bool, torque: float, curvature: float, v_ego: float, pressed: bool, driver_torque: float) -> bool:
    """True once, when the driver takes over at the limit. Torques are positive to the left."""
    if self._last is None or now - self._last > MAX_GAP_S:
      self._hands_off_since, self._limit = None, 0.0
    self._last = now
    if pressed:
      hands_off = self._hands_off_since is not None and now - self._hands_off_since >= HANDS_OFF_S
      takeover = lat_active and hands_off and self._limit * driver_torque > 0 and now - self._limit_time <= LIMIT_MEMORY_S
      self._hands_off_since, self._limit = None, 0.0
      return takeover
    if self._hands_off_since is None:
      self._hands_off_since = now
    if lat_active and abs(torque) >= self.max_torque and v_ego >= MIN_SPEED and abs(curvature) * v_ego ** 2 > MIN_LATERAL_ACCEL:
      self._limit, self._limit_time = torque, now
    return False
