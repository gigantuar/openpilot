"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import unittest

from openpilot.sunnypilot.owntracks.geoid import Geoid


class TestGeoid(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.geoid = Geoid()

  def test_reference_point(self):
    # GeographicLib's GeoidEval example: 16:46:33N 3:00:34W, EGM96 28.7068 m
    self.assertAlmostEqual(self.geoid.height(16 + 46 / 60 + 33 / 3600, -(3 + 34 / 3600)), 28.71, delta=0.2)

  def test_extremes_and_range(self):
    # EGM96's lowest point is south of India (about -107 m), its highest near New Guinea (about +85 m)
    self.assertAlmostEqual(self.geoid.height(4.75, 78.75), -106.9, delta=1.0)
    for lat in range(-90, 91, 15):
      for lon in range(-180, 181, 30):
        self.assertTrue(-108 < self.geoid.height(lat, lon) < 86)

  def test_longitude_wraps(self):
    self.assertAlmostEqual(self.geoid.height(10.0, -170.0), self.geoid.height(10.0, 190.0), places=6)
    self.assertAlmostEqual(self.geoid.height(10.0, 359.9), self.geoid.height(10.0, -0.1), places=6)

  def test_sea_level_altitude(self):
    h = self.geoid.height(0.0, 0.0)
    self.assertAlmostEqual(self.geoid.sea_level_altitude(0.0, 0.0, 100.0), 100.0 - h)

  def test_invalid(self):
    with self.assertRaises(ValueError):
      self.geoid.height(float("nan"), 0.0)
    with self.assertRaises(ValueError):
      self.geoid.height(91.0, 0.0)


if __name__ == "__main__":
  unittest.main()
