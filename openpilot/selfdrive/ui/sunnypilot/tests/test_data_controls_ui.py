"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import os
import re
import unittest
from unittest import mock

import raylib_nb as rl

from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.ui.sunnypilot.mici.layouts.sunnylink import SunnylinkLayoutMici
from openpilot.selfdrive.ui.sunnypilot.mici.widgets import data_controls as switches
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot import data_controls
from openpilot.sunnypilot.data_controls import CONNECT, FIREHOSE, FROM_ROUTE, NEVER, TELEMETRY, TELEMETRY_FROM_ROUTE

ROOT = os.path.join(BASEDIR, "openpilot")
SKIPPED_DIRS = {"tests", "test", "third_party", "gen", "__pycache__"}
# a write of sunnylink's switch, or of its telemetry's
SWITCH_WRITE = re.compile(r'\.put(_bool)?\(\s*("SunnylinkEnabled"|"SunnylinkTelemetryEnabled"|(data_controls\.)?(SUNNYLINK|TELEMETRY))\s*,')
# writers that don't move telemetry's starting points themselves, and why that is accepted
UNFOLLOWED = {
  "selfdrive/ui/sunnypilot/layouts/onboarding.py": "the comma 3X's: this fork's data controls are made for the comma four",
  "selfdrive/ui/sunnypilot/layouts/settings/sunnylink.py": "the comma 3X's: this fork's data controls are made for the comma four",
}


def source_files():
  for folder, dirs, files in os.walk(ROOT):
    dirs[:] = [d for d in dirs if d not in SKIPPED_DIRS]
    yield from (os.path.join(folder, f) for f in files if f.endswith(".py"))


class TestSwitchWriters(unittest.TestCase):
  """Everything that writes sunnylink's switch or its telemetry's moves telemetry's starting points at once. sunnylinkd
  checks only every second or more, so a switch turned off and on again in between would go unnoticed, and what was
  recorded while it was off would be shared."""

  def test_every_writer_follows_telemetry(self):
    writers, unfollowed = set(), []
    for path in source_files():
      with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
      name = os.path.relpath(path, ROOT)
      for n, line in enumerate(lines):
        if SWITCH_WRITE.search(line):
          writers.add(name)
          if name not in UNFOLLOWED and not any("follow_telemetry(" in later for later in lines[n + 1:n + 4]):
            unfollowed.append(f"{name}:{n + 1}: {line.strip()}")
    self.assertEqual(unfollowed, [], "follow each with data_controls.follow_telemetry")
    self.assertLessEqual({"sunnypilot/sunnylink/api.py"}, writers)  # the search finds the writers it should
    self.assertLessEqual(UNFOLLOWED.keys(), writers, "listed as writers, but no longer write the switches")


class TestDataControlSwitches(OpenpilotTestCase):
  """The switches without their drawing: what a tap and a slide do"""

  def setUp(self):
    super().setUp()
    self.params = Params()
    self.slides: list[tuple[str, mock.Mock]] = []
    self.enterContext(mock.patch.object(switches, "BigConfirmationDialog", side_effect=lambda text, icon, confirm: (text, confirm)))
    self.enterContext(mock.patch.object(switches.gui_app, "push_widget", side_effect=self.slides.append))
    self.enterContext(mock.patch.object(ui_state, "params", self.params))

  def switch(self, cls, name: str, toggle_callback, checked: bool, **attrs):
    toggle = object.__new__(cls)  # the constructor loads its pictures, which needs a window
    toggle.__dict__.update(_click_delay=None, _click_callback=None, _icon=None, _slide_text=f"slide to turn on\n{name}",
                           _toggle_callback=toggle_callback, _checked=checked, **attrs)
    return toggle

  def comma_switch(self, key: str):
    toggle = self.switch(switches.DataControlToggle, key, None, data_controls.enabled(self.params, key), params=self.params, key=key)
    toggle._toggle_callback = toggle._switched
    return toggle

  @staticmethod
  def tap(toggle):
    toggle._handle_mouse_release(rl.Vector2(0, 0))

  def test_comma_switches_turn_off_with_a_tap_and_on_with_a_slide(self):
    for key in (CONNECT, FIREHOSE):
      toggle = self.comma_switch(key)
      self.tap(toggle)
      self.assertFalse(self.params.get_bool(key) or toggle.is_on())
      self.assertEqual(self.params.get(FROM_ROUTE[key]), NEVER)
      self.assertEqual(self.slides, [])

      self.tap(toggle)
      self.assertFalse(self.params.get_bool(key) or toggle.is_on())  # not until the slide
      (text, confirm), = self.slides
      self.assertEqual(text, f"slide to turn on\n{key}")
      confirm()
      self.assertTrue(self.params.get_bool(key) and toggle.is_on())
      self.assertNotEqual(self.params.get(FROM_ROUTE[key]), NEVER)
      self.slides.clear()

  def test_sunnylink_telemetry_turns_off_with_a_tap_and_on_with_a_slide(self):
    toggle = self.switch(switches.SharingToggle, "sunnylink telemetry", SunnylinkLayoutMici._telemetry_callback, True)
    self.tap(toggle)
    self.assertFalse(data_controls.telemetry_enabled(self.params))
    self.assertEqual(self.params.get(TELEMETRY_FROM_ROUTE), NEVER)

    self.tap(toggle)
    self.assertFalse(self.params.get_bool(TELEMETRY))
    (_, confirm), = self.slides
    confirm()
    self.assertTrue(data_controls.telemetry_enabled(self.params))
    self.assertNotEqual(self.params.get(TELEMETRY_FROM_ROUTE), NEVER)

  def test_sunnylink_takes_a_slide_and_its_telemetry_follows(self):
    self.params.put("CompletedSunnylinkConsentVersion", "0", block=True)
    with mock.patch("openpilot.selfdrive.ui.sunnypilot.mici.layouts.sunnylink.sunnylink_consent_version", "0"):
      toggle = self.switch(switches.SharingToggle, "sunnylink", SunnylinkLayoutMici._sunnylink_toggle_callback, True)
      self.tap(toggle)
      self.assertEqual(self.params.get(TELEMETRY_FROM_ROUTE), NEVER)
      self.tap(toggle)
      self.assertFalse(self.params.get_bool(data_controls.SUNNYLINK))
      (_, confirm), = self.slides
      confirm()
    self.assertTrue(self.params.get_bool(data_controls.SUNNYLINK))
    self.assertNotEqual(self.params.get(TELEMETRY_FROM_ROUTE), NEVER)
