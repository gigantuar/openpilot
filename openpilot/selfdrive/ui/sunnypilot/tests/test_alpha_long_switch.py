"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import unittest
from types import SimpleNamespace
from unittest import mock

from opendbc.car.structs import car
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.ui.mici.layouts.settings import developer
from openpilot.selfdrive.ui.ui_state import ui_state

SWITCH = "AlphaLongitudinalEnabled"
HAND_BACK = "RadarHandBackRequested"
GearShifter = car.CarState.GearShifter


class Settings:
  def __init__(self, **values):
    self.values = values

  def get_bool(self, key):
    return bool(self.values.get(key))

  def put_bool(self, key, value, block=False):
    self.values[key] = value


class TestAlphaLongSwitch(unittest.TestCase):
  """While openpilot is the car's cruise, the switch is saved for the next start, because restarting openpilot then
  would leave the car without a cruise."""

  def drive(self, started: bool, long: bool, enabled: bool, this_drives_car: bool = True, gear=GearShifter.drive, gear_heard: bool = True):
    self.settings = Settings(**{SWITCH: enabled})
    self.screen = mock.MagicMock(_refresh_toggles=(), _handing_back=False, _note_frames=0)
    self.screen._update_toggles = lambda: developer.DeveloperLayoutMici._update_toggles(self.screen)
    self.screen._update_alpha_long_note = lambda: developer.DeveloperLayoutMici._update_alpha_long_note(self.screen)
    for name, value in (("started", started), ("params", self.settings), ("CP", None), ("update_params", mock.Mock()),
                        ("received_since_started", mock.Mock(side_effect=lambda service: this_drives_car and (gear_heard or service != "carState"))),
                        ("sm", {"carParams": SimpleNamespace(openpilotLongitudinalControl=long),
                                "carState": SimpleNamespace(gearShifter=gear)})):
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
    self.assertFalse(self.settings.get_bool(HAND_BACK))

  def test_off_in_park_while_openpilot_is_the_cruise_asks_for_the_hand_back(self):
    self.drive(started=True, long=True, enabled=True, gear=GearShifter.park)
    self.tap(False)
    self.assertFalse(self.settings.get_bool(SWITCH))
    self.assertTrue(self.settings.get_bool(HAND_BACK))
    # openpilot is restarted by the hand-back, once the radar is back, and not by the tap
    self.restart_needed_callback.assert_not_called()
    self.assertEqual(self.note(), "handing back")

    # back on before the radar is back, so the request is withdrawn
    self.tap(True)
    self.assertTrue(self.settings.get_bool(SWITCH))
    self.assertFalse(self.settings.get_bool(HAND_BACK))
    self.restart_needed_callback.assert_not_called()
    self.assertEqual(self.note(), "")

  def test_hand_back_only_from_park(self):
    for gear in (GearShifter.drive, GearShifter.reverse, GearShifter.neutral, GearShifter.unknown):
      self.drive(started=True, long=True, enabled=True, gear=gear)
      self.tap(False)
      self.assertFalse(self.settings.get_bool(HAND_BACK))
      self.assertEqual(self.note(), "off at the next start")

  def test_no_hand_back_on_the_last_drives_gear(self):
    self.drive(started=True, long=True, enabled=True, gear=GearShifter.park, gear_heard=False)
    self.tap(False)
    self.assertFalse(self.settings.get_bool(HAND_BACK))
    self.assertEqual(self.note(), "off at the next start")

  def test_note_with_the_switch_turned_on_from_elsewhere(self):
    self.drive(started=True, long=True, enabled=True, gear=GearShifter.park)
    self.tap(False)
    self.settings.put_bool(SWITCH, True)
    self.screen._update_alpha_long_note()
    self.assertEqual(self.note(), "")
    self.assertFalse(self.screen._handing_back)

  def test_no_hand_back_where_the_switch_restarts(self):
    # with the car's own cruise, with openpilot not started, and before this drive's car is known
    for started, long, this_drives_car in ((True, False, True), (False, True, True), (True, True, False)):
      for state in (True, False):
        self.drive(started=started, long=long, enabled=not state, this_drives_car=this_drives_car, gear=GearShifter.park)
        self.tap(state)
        self.assertFalse(self.settings.get_bool(HAND_BACK))
        self.assertEqual(self.note(), "")

  def test_note_follows_a_hand_back_that_ends_without_a_tap(self):
    self.drive(started=True, long=True, enabled=True, gear=GearShifter.park)
    self.tap(False)
    self.assertTrue(self.screen._handing_back)

    def follow():
      developer.DeveloperLayoutMici._follow_hand_back(self.screen)

    # the car process called it off, so the switch waits for the next start after all
    self.settings.put_bool(HAND_BACK, False)
    for _ in range(developer.NOTE_FRAMES - 1):
      follow()
    self.assertEqual(self.note(), "handing back")
    follow()
    self.assertEqual(self.note(), "off at the next start")
    self.assertFalse(self.screen._handing_back)
    # and nothing more is read from then on
    self.settings.get_bool = mock.Mock(side_effect=AssertionError)
    for _ in range(3 * developer.NOTE_FRAMES):
      follow()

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

  def test_until_this_drives_car_is_known_nothing_restarts(self):
    # at a start the last drive's car doesn't count, and nothing says yet whether openpilot is the cruise
    for long in (True, False):
      for state in (True, False):
        self.drive(started=True, long=long, enabled=not state, this_drives_car=False)
        self.assertFalse(developer.drive_known())
        self.tap(state)
        self.assertEqual(self.settings.get_bool(SWITCH), state)
        self.restart_needed_callback.assert_not_called()
        self.assertEqual(self.note(), "")

  def test_the_switch_is_only_offered_once_the_drives_car_is_known(self):
    for started, this_drives_car, known in ((False, False, True), (True, False, False), (True, True, True)):
      self.drive(started=started, long=True, enabled=True, this_drives_car=this_drives_car)
      self.assertEqual(developer.drive_known(), known)


class TestCruiseSettingsDuringADrive(OpenpilotTestCase):
  """Three cruise settings are removed when openpilot isn't the cruise. When the switch is turned off during a drive,
  openpilot is still the cruise until the next start."""
  CRUISE_SETTINGS = ("CustomAccIncrementsEnabled", "SmartCruiseControlVision", "SmartCruiseControlMap")

  def setUp(self):
    super().setUp()
    self.params = Params()
    self.params.put("CarParamsPersistent", car.CarParams.new_message(alphaLongitudinalAvailable=True).to_bytes(), block=True)
    for key in self.CRUISE_SETTINGS:
      self.params.put_bool(key, True, block=True)
    self.enterContext(mock.patch.object(ui_state, "params", self.params))

  def drive(self, started: bool, long: bool, this_drives_car: bool = True):
    for name, value in (("started", started), ("received_since_started", mock.Mock(return_value=this_drives_car)),
                        ("sm", {"carParams": SimpleNamespace(openpilotLongitudinalControl=long)})):
      self.enterContext(mock.patch.object(ui_state, name, value))

  def settings(self) -> list[bool]:
    return [self.params.get_bool(key) for key in self.CRUISE_SETTINGS]

  def test_kept_while_openpilot_is_the_cruise_with_the_switch_off(self):
    self.drive(started=True, long=True)
    self.params.put_bool(SWITCH, False, block=True)
    ui_state.update_params()
    self.assertTrue(ui_state.has_longitudinal_control)
    self.assertEqual(self.settings(), [True] * 3)

  def test_removed_with_the_cars_own_cruise(self):
    # also with the switch on, where the drive started with it off
    self.drive(started=True, long=False)
    self.params.put_bool(SWITCH, True, block=True)
    ui_state.update_params()
    self.assertFalse(ui_state.has_longitudinal_control)
    self.assertEqual(self.settings(), [False] * 3)

  def test_the_switch_decides_when_parked_and_until_the_drives_car_is_known(self):
    for started, this_drives_car in ((False, True), (True, False)):
      self.drive(started=started, long=False, this_drives_car=this_drives_car)
      self.params.put_bool(SWITCH, True, block=True)
      ui_state.update_params()
      self.assertTrue(ui_state.has_longitudinal_control)
      self.assertEqual(self.settings(), [True] * 3)
    self.params.put_bool(SWITCH, False, block=True)
    ui_state.update_params()
    self.assertFalse(ui_state.has_longitudinal_control)
    self.assertEqual(self.settings(), [False] * 3)


if __name__ == "__main__":
  unittest.main()
