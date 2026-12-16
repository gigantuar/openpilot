"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Location messages checked against the OwnTracks JSON reference
(https://owntracks.org/booklet/tech/json/), and the move-mode trigger.
"""
import json
import unittest

from openpilot.sunnypilot.owntracks.report import Fix, Trigger, distance_m, location_message

# _type=location fields and their JSON types per the reference (all integers where it says integer)
INTEGER_FIELDS = {"tst", "acc", "alt", "vac", "vel", "cog", "m"}
NUMBER_FIELDS = {"lat", "lon"}
STRING_FIELDS = {"_type", "tid", "conn", "t"}
NOT_SENT = {"batt", "bs", "created_at", "inregions", "inrids", "SSID", "BSSID", "p", "motionactivities", "_id", "topic"}


def check_location(test: unittest.TestCase, msg: dict, extras: frozenset[str] | set[str] = frozenset()) -> None:
  test.assertEqual(msg["_type"], "location")
  for key in ("lat", "lon", "tst"):
    assert key in msg
  for key, value in msg.items():
    if key in INTEGER_FIELDS:
      test.assertIs(type(value), int, key)
    elif key in NUMBER_FIELDS:
      test.assertIsInstance(value, (int, float), key)
    elif key in STRING_FIELDS:
      test.assertIsInstance(value, str, key)
    else:
      assert key in extras, f"unexpected field {key}"
      test.assertTrue(key.startswith("op_"), key)
  test.assertFalse(NOT_SENT & set(msg))
  assert msg["conn"] in ("w", "m", "o")
  test.assertEqual(msg["m"], 2)
  assert msg.get("t", "t") in ("t",)
  json.dumps(msg)


class TestLocationMessage(unittest.TestCase):
  FIX = Fix(lat=0.1234567891, lon=-0.5, tst=1767225600, speed=13.9, bearing=271.6, acc=0.94, alt=82.6, vac=1.1)

  def test_fields_types_and_units(self):
    msg = location_message(self.FIX, "OP", "m", timer=False)
    check_location(self, msg)
    self.assertEqual(msg["lat"], 0.1234568)
    self.assertEqual(msg["tst"], 1767225600)
    self.assertEqual(msg["vel"], 50)  # km/h
    self.assertEqual(msg["cog"], 272)
    self.assertEqual((msg["acc"], msg["alt"], msg["vac"]), (1, 83, 1))
    self.assertEqual(msg["tid"], "OP")
    self.assertNotIn("t", msg)  # a distance report is "automatic"

  def test_timer_report(self):
    self.assertEqual(location_message(self.FIX, "OP", "w", timer=True)["t"], "t")

  def test_zero_fields_left_out(self):
    fix = Fix(lat=1.0, lon=2.0, tst=1767225600, speed=0.0, bearing=0.0, acc=0.3, alt=0.2, vac=0.4)
    msg = location_message(fix, "OP", "o", timer=False)
    for key in ("acc", "alt", "vac", "vel", "cog"):
      self.assertNotIn(key, msg)
    check_location(self, msg)

  def test_no_heading_when_stopped(self):
    fix = Fix(lat=1.0, lon=2.0, tst=1767225600, speed=0.6, bearing=137.0, acc=1.0)
    msg = location_message(fix, "OP", "m", timer=False)
    self.assertNotIn("cog", msg)
    self.assertEqual(msg["vel"], 2)

  def test_altitude_off(self):
    fix = Fix(lat=1.0, lon=2.0, tst=1767225600, speed=5.0, bearing=10.0, acc=1.0, alt=None, vac=3.0)
    msg = location_message(fix, "OP", "m", timer=False)
    self.assertNotIn("alt", msg)
    self.assertNotIn("vac", msg)

  def test_extras(self):
    extras = {"op_steer": True, "op_mads": "enabled", "op_acc": True, "op_set": 105, "op_ver": "abc1234"}
    msg = location_message(self.FIX, "OP", "m", timer=False, extras=extras)
    check_location(self, msg, set(extras))
    for key, value in extras.items():
      self.assertEqual(msg[key], value)


class TestTrigger(unittest.TestCase):
  def test_first_then_distance_or_timer(self):
    trigger = Trigger(100.0, 300.0)
    self.assertEqual(trigger.check(0.0, 0.0, 0.0), "first")
    trigger.reported(0.0, 0.0, 0.0)
    self.assertIsNone(trigger.check(10.0, 0.0008, 0.0))  # ~89 m
    self.assertEqual(trigger.check(10.0, 0.0009, 0.0), "distance")  # ~100 m
    self.assertEqual(trigger.check(300.0, 0.0, 0.0), "timer")
    self.assertIsNone(trigger.check(299.9, 0.0, 0.0))

  def test_time_only(self):
    trigger = Trigger(0.0, 60.0)
    trigger.reported(0.0, 0.0, 0.0)
    self.assertIsNone(trigger.check(59.0, 1.0, 1.0))
    self.assertEqual(trigger.check(60.0, 1.0, 1.0), "timer")

  def test_reset(self):
    trigger = Trigger(100.0, 300.0)
    trigger.reported(0.0, 0.0, 0.0)
    trigger.reset()
    self.assertEqual(trigger.check(1.0, 0.0, 0.0), "first")

  def test_distance(self):
    self.assertAlmostEqual(distance_m(0.0, 0.0, 0.001, 0.0), 111.3, delta=0.1)
    self.assertAlmostEqual(distance_m(60.0, 0.0, 60.0, 0.002), 111.3, delta=0.2)


if __name__ == "__main__":
  unittest.main()
