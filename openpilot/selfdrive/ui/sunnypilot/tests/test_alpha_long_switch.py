"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import unittest
from types import SimpleNamespace
from unittest import mock

from openpilot.selfdrive.ui.mici.layouts.settings import developer
from openpilot.selfdrive.ui.ui_state import ui_state

SWITCH = "AlphaLongitudinalEnabled"


class Settings:
  def __init__(self, **values):
    self.values = values

  def get_bool(self, key):
    return bool(self.values.get(key))

  def put_bool(self, key, value, block=False):
    self.values[key] = value


class TestAlphaLongSwitch(unittest.TestCase):
  """While openpilot is the car's cruise, the switch is saved for the next start: restarting openpilot then would
  leave the car without a cruise."""

  def drive(self, started: bool, long: bool, enabled: bool, this_drives_car: bool = True):
    self.settings = Settings(**{SWITCH: enabled})
    self.screen = mock.MagicMock(_refresh_toggles=())
    self.screen._update_toggles = lambda: developer.DeveloperLayoutMici._update_toggles(self.screen)
    for name, value in (("started", started), ("params", self.settings), ("CP", None), ("update_params", mock.Mock()),
                        ("received_since_started", mock.Mock(return_value=this_drives_car)),
                        ("sm", {"carParams": SimpleNamespace(openpilotLongitudinalControl=long)})):
      patch = mock.patch.object(ui_state, name, value)
      patch.start()
      self.addCleanup(patch.stop)
    self.restart_needed_callback = self.enterContext(mock.patch.object(developer, "restart_needed_callback"))
    self.AlphaLongConfirmPage = self.enterContext(mock.patch.object(developer, "AlphaLongConfirmPage"))
    patch = mock.patch.object(developer.gui_app, "push_widget")
    patch.start()
    self.addCleanup(patch.stop)

  def tap(self, state: bool):
    developer.DeveloperLayoutMici._on_alpha_long_enabled(self.screen, state)
    if state:
      self.AlphaLongConfirmPage.call_args[0][0]()  # the warning page, agreed to

  def note(self) -> str:
    return self.screen._alpha_long_toggle.set_value.call_args[0][0]

  def test_off_while_openpilot_is_the_cruise_waits_for_the_next_start(self):
    self.drive(started=True, long=True, enabled=True)
    self.tap(False)
    self.assertFalse(self.settings.get_bool(SWITCH))
    self.restart_needed_callback.assert_not_called()
    self.assertEqual(self.note(), "off at the next start")

  def test_back_on_in_the_same_drive_changes_nothing(self):
    self.drive(started=True, long=True, enabled=False)
    self.tap(True)
    self.assertTrue(self.settings.get_bool(SWITCH))
    self.restart_needed_callback.assert_not_called()
    self.assertEqual(self.note(), "")

  def test_with_the_cars_own_cruise_the_switch_restarts_as_before(self):
    for state in (True, False):
      self.drive(started=True, long=False, enabled=not state)
      self.tap(state)
      self.assertEqual(self.settings.get_bool(SWITCH), state)
      self.restart_needed_callback.assert_called_once()
      self.assertEqual(self.note(), "")

  def test_parked_the_switch_restarts_as_before(self):
    for state in (True, False):
      self.drive(started=False, long=True, enabled=not state)
      self.tap(state)
      self.restart_needed_callback.assert_called_once()
      self.assertEqual(self.note(), "")

  def test_the_last_drives_car_doesnt_count(self):
    # at a start, until this drive's car is known, openpilot isn't the cruise yet
    self.drive(started=True, long=True, enabled=True, this_drives_car=False)
    self.tap(False)
    self.restart_needed_callback.assert_called_once()
    self.assertEqual(self.note(), "")


if __name__ == "__main__":
  unittest.main()
