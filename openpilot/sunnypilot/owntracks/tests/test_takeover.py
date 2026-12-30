"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import unittest
from typing import Any

from openpilot.sunnypilot.owntracks.takeover import TakeoverDetector

CURVE: dict[str, Any] = {"lat_active": True, "torque": 1.0, "curvature": -0.01, "v_ego": 15.0, "pressed": False, "driver_torque": 100.0}
GRAB: dict[str, Any] = {"pressed": True, "driver_torque": 2000.0}
DT = 0.25


class TestTakeover(unittest.TestCase):
  def run_steps(self, *steps: tuple[float, dict]) -> int:
    """Runs (seconds, changes from CURVE) one after the other; returns how many takeovers were found."""
    detector, now, found = TakeoverDetector(), 1000.0, 0
    for seconds, changes in steps:
      for _ in range(round(seconds / DT)):
        found += detector.update(now, **(CURVE | changes))
        now += DT
    return found

  def test_taking_over_at_the_limit(self):
    self.assertEqual(self.run_steps((3, {}), (4, GRAB)), 1)
    # to the right
    self.assertEqual(self.run_steps((3, {"torque": -1.0, "curvature": 0.01}), (4, GRAB | {"driver_torque": -2000.0})), 1)
    # at the limit only just before
    self.assertEqual(self.run_steps((3, {"torque": 0.5}), (DT, {}), (4, GRAB)), 1)
    # just off the limit again, because the first touch fell between two updates
    self.assertEqual(self.run_steps((3, {}), (0.75, {"torque": 0.5}), (4, GRAB)), 1)

  def test_what_does_not_count(self):
    for name, before in {"below the limit": {"torque": 0.9}, "not steering": {"lat_active": False}, "slow": {"v_ego": 9.0, "curvature": -0.1},
                         "no real curve": {"curvature": -0.004}}.items():
      with self.subTest(name):
        self.assertEqual(self.run_steps((3, before), (4, GRAB)), 0)
    self.assertEqual(self.run_steps((3, {}), (4, GRAB | {"driver_torque": -2000.0})), 0)  # against openpilot
    self.assertEqual(self.run_steps((3, {}), (1.25, {"torque": 0.5}), (4, GRAB)), 0)  # no longer at the limit
    self.assertEqual(self.run_steps((10, {})), 0)  # hands off throughout

  def test_one_takeover_while_the_hands_stay_near_the_wheel(self):
    self.assertEqual(self.run_steps((3, {}), (1, GRAB), (1, {}), (1, GRAB), (1.5, {}), (1, GRAB)), 1)
    self.assertEqual(self.run_steps((3, {}), (1, GRAB), (3, {}), (1, GRAB)), 2)

  def test_a_gap_starts_over(self):
    detector = TakeoverDetector()
    for i in range(12):
      detector.update(1000.0 + i * DT, **CURVE)
    self.assertFalse(detector.update(1010.0, **(CURVE | GRAB)))
