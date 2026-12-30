"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import stat
from typing import Any
from unittest import mock

from opendbc.car.structs import car
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.common.version import sunnylink_consent_version
from openpilot.sunnypilot import data_controls
from openpilot.sunnypilot.cacticonfig import changes, files, pages, rules, settings
from openpilot.sunnypilot.cacticonfig.tests.server_case import Answer, ServerTestCase
from openpilot.sunnypilot.data_controls import CONNECT, FIREHOSE, FROM_BOOT, FROM_LOG, FROM_ROUTE, NEVER, SUNNYLINK, TELEMETRY, TELEMETRY_FROM_ROUTE

PAGES = ["steering", "cruise", "display", "visuals", "toggles", "device", "software", "developer", "models", "maps", "sharing", "owntracks", "rsyncbackup"]
OWNTRACKS = '''\
[broker]
host = "broker.example.org"   # the broker
username = "someone"
password = "p4ss-w0rd"  # kept out of sight

[owntracks]
user = "someone"
'''


class TestRules(OpenpilotTestCase):
  def ctx(self, **changed) -> rules.Context:
    named: dict[str, Any] = {"offroad": True, "engaged": False, "capabilities": {"has_bsm": True, "brand": "honda"}, "car_seen": True,
                             "titles": {"Mads": "MADS", "LongitudinalPersonality": "Personality"}, "choices": {"LongitudinalPersonality": {2: "Relaxed"}}}
    return rules.Context(Params(), **(named | changed))

  def test_each_kind_of_rule(self):
    params = Params()
    params.put("LongitudinalPersonality", 2, block=True)
    params.put_bool("IsMetric", True, block=True)
    for rule, held in (
      ({"type": "offroad_only"}, True),
      ({"type": "not_engaged"}, True),
      ({"type": "capability", "field": "has_bsm", "equals": True}, True),
      ({"type": "capability", "field": "brand", "equals": "honda"}, True),
      ({"type": "capability", "field": "brand", "equals": "toyota"}, False),
      ({"type": "capability", "field": "no_such_field", "equals": True}, False),
      ({"type": "param", "key": "IsMetric", "equals": True}, True),
      ({"type": "param", "key": "IsMetric", "equals": False}, False),
      ({"type": "param", "key": "RecordFront", "equals": False}, True),  # not set, and no default, so off
      ({"type": "param", "key": "Mads", "equals": True}, True),  # not set, so its default counts
      ({"type": "param", "key": "LongitudinalPersonality", "equals": 2}, True),
      ({"type": "param", "key": "LongitudinalPersonality", "equals": 1}, False),
      ({"type": "param", "key": "NoSuchSetting", "equals": True}, False),
      ({"type": "param", "key": "NoSuchSetting", "equals": 0}, False),
      ({"type": "param_compare", "key": "LongitudinalPersonality", "op": ">", "value": 1}, True),
      ({"type": "param_compare", "key": "LongitudinalPersonality", "op": ">", "value": 2}, False),
      ({"type": "param_compare", "key": "LongitudinalPersonality", "op": "~", "value": 2}, False),
      ({"type": "param_compare", "key": "NoSuchSetting", "op": ">", "value": 0}, False),
      ({"type": "param_compare", "key": "GithubUsername", "op": ">", "value": 0}, False),
      ({"type": "not", "condition": {"type": "offroad_only"}}, False),
      ({"type": "any", "conditions": [{"type": "param", "key": "IsMetric", "equals": False}, {"type": "offroad_only"}]}, True),
      ({"type": "any", "conditions": []}, False),
      ({"type": "all", "conditions": [{"type": "param", "key": "IsMetric", "equals": False}, {"type": "offroad_only"}]}, False),
      ({"type": "all", "conditions": [{"type": "param", "key": "IsMetric", "equals": True}, {"type": "offroad_only"}]}, True),
      ({"type": "a_kind_from_later"}, False),  # a rule of a kind the module doesn't know never holds
      ({"type": "not", "condition": {"type": "a_kind_from_later"}}, False),  # and neither does its opposite
      ({"type": "not", "condition": {"type": "not", "condition": {"type": "a_kind_from_later"}}}, False),
      ({"type": "not"}, False),
      ({"type": "all", "conditions": [{"type": "offroad_only"}, {"type": "not", "condition": {"type": "a_kind_from_later"}}]}, False),
      ({"type": "any", "conditions": [{"type": "a_kind_from_later"}, {"type": "offroad_only"}]}, True),  # one part that holds is enough
      ({"type": "not", "condition": {"type": "any", "conditions": [{"type": "a_kind_from_later"}, {"type": "offroad_only"}]}}, False),
      ({"type": "not", "condition": {"type": "all", "conditions": [{"type": "a_kind_from_later"}, {"type": "not_engaged"}]}}, False),
      ({"type": "not", "condition": {"type": "all", "conditions": [{"type": "a_kind_from_later"}, {"type": "not", "condition": {"type": "offroad_only"}}]}},
       True),
      ({}, False),
    ):
      self.assertEqual(rules.holds(rule, self.ctx()), held, rule)
    driving = self.ctx(offroad=False, engaged=True)
    self.assertFalse(rules.holds({"type": "offroad_only"}, driving))
    self.assertFalse(rules.holds({"type": "not_engaged"}, driving))
    self.assertTrue(rules.holds({"type": "not_engaged"}, self.ctx(offroad=False)))

  def test_what_it_would_take_in_words(self):
    driving = self.ctx(offroad=False, engaged=True, capabilities={"has_bsm": False})
    longitudinal = {"type": "capability", "field": "has_longitudinal_control", "equals": True}
    icbm = {"type": "capability", "field": "has_icbm", "equals": True}
    for rule, words in (
      ({"type": "offroad_only"}, "only while offroad"),
      ({"type": "not_engaged"}, "not while openpilot is engaged or steering"),
      (longitudinal, "needs sunnypilot longitudinal control"),
      ({"type": "not", "condition": {"type": "capability", "field": "has_bsm", "equals": False}}, "needs BSM available"),
      ({"type": "capability", "field": "brand", "equals": "toyota"}, "needs Vehicle brand: toyota"),
      ({"type": "param", "key": "Mads", "equals": False}, "needs “MADS” off"),
      ({"type": "param", "key": "NoSuchSetting", "equals": True}, "needs NoSuchSetting on"),
      ({"type": "param", "key": "LongitudinalPersonality", "equals": 2}, "needs “Personality” set to Relaxed"),
      ({"type": "not", "condition": {"type": "param", "key": "LongitudinalPersonality", "equals": 1}}, "not with “Personality” set to 1"),
      ({"type": "param_compare", "key": "LongitudinalPersonality", "op": ">", "value": 1}, "needs “Personality” > 1"),
      ({"type": "any", "conditions": [longitudinal, icbm]}, "needs sunnypilot longitudinal control or ICBM enabled"),
      ({"type": "any", "conditions": [longitudinal, {"type": "offroad_only"}]}, "one of: needs sunnypilot longitudinal control; only while offroad"),
      ({"type": "all", "conditions": [longitudinal, {"type": "param", "key": "Mads", "equals": True}, {"type": "offroad_only"}]},
       "needs sunnypilot longitudinal control and only while offroad"),  # only the parts that don't hold
      ({"type": "not", "condition": {"type": "any", "conditions": [{"type": "param", "key": "Mads", "equals": True}, longitudinal]}}, "needs “MADS” off"),
      ({"type": "a_kind_from_later"}, "a rule this version doesn't know"),
    ):
      self.assertEqual(rules.unmet([rule], driving), [words], rule)
    self.assertEqual(rules.unmet([{"type": "offroad_only"}, {"type": "offroad_only"}, {"type": "not_engaged"}], self.ctx()), [])
    self.assertEqual(rules.unmet([{"type": "offroad_only"}, {"type": "offroad_only"}], driving), ["only while offroad"])
    # until the device has seen a car, a rule that depends on the car isn't given as a fact about the setting
    self.assertEqual(rules.unmet([longitudinal], self.ctx(capabilities={}, car_seen=False)), ["depends on the car, and the device hasn't seen one yet"])
    self.assertEqual(rules.unmet([{"type": "capability", "field": "device_type", "equals": "none"}], self.ctx(car_seen=False)), ["needs Device type: none"])


class ChangesTestCase(ServerTestCase):
  def setUp(self):
    super().setUp()
    self.session = self.sign_in()
    self.notes.clear()
    self.offroad()

  def item(self, key: str) -> dict[str, Any]:
    path = key if key.startswith("/") else f"/api/settings/{key}"
    found = pages.find(self.get("/api/pages", session=self.session).json, path)
    assert found is not None, key
    return found

  def change(self, key: str, value: Any) -> Answer:
    return self.post(f"/api/settings/{key}", {"value": value}, session=self.session)

  def by_hand(self, key: str, text: Any) -> Answer:
    return self.post(f"/api/settings/{key}", {"text": text}, session=self.session)

  def remove(self, key: str) -> Answer:
    return self.post(f"/api/settings/{key}", {"remove": True}, session=self.session)

  def stored(self, key: str) -> bytes | None:
    return settings.stored(self.params, key)

  def refused(self, answer: Answer, status: int, words: str) -> None:
    self.assertEqual(answer.status, status, answer.text)
    assert words in answer.json["error"], answer.text

  def a_car(self, **fields) -> None:
    self.params.put("CarParamsPersistent", car.CarParams.new_message(**fields).to_bytes(), block=True)


class TestPages(ChangesTestCase):
  def test_the_devices_pages_then_this_tools_own(self):
    model = self.get("/api/pages", session=self.session).json
    self.assertEqual([page["id"] for page in model["pages"]], PAGES)
    self.assertEqual(model["state"], {"offroad": True, "known": True, "always_offroad": False, "engaged": False})
    self.a_car(brand="toyota")
    model = self.get("/api/pages", session=self.session).json
    self.assertEqual([page["id"] for page in model["pages"]], PAGES[:9] + ["vehicle"] + PAGES[9:])
    self.assertIsNotNone(pages.find(model, "/api/settings/ToyotaEnforceStockLongitudinal"))
    self.assertIsNone(pages.find(model, "/api/settings/SubaruStopAndGo"))

  def test_every_listed_setting_is_on_a_page(self):
    model = self.get("/api/pages", session=self.session).json
    missing = [key for key, entry in settings.listed().items() if not entry["page"].startswith("Vehicle") and pages.find(model, f"/api/settings/{key}") is None]
    self.assertEqual(missing, [])
    self.assertGreater(len(settings.listed()), 80)

  def test_a_setting_as_the_page_gets_it(self):
    switch = self.item("Mads")
    self.assertEqual((switch["widget"], switch["value"], switch["set"], switch["enabled"], switch["reasons"]), ("toggle", True, False, True, []))
    choice = self.item("LongitudinalPersonality")
    self.assertEqual((choice["widget"], choice["selected"], [o["label"] for o in choice["options"]]), ("choice", 1, ["Aggressive", "Standard", "Relaxed"]))
    self.params.put("LongitudinalPersonality", 7, block=True)
    self.assertEqual((self.item("LongitudinalPersonality")["selected"], self.item("LongitudinalPersonality")["value"]), (None, 7))
    number = self.item("CameraOffset")
    self.assertEqual([number[name] for name in ("widget", "value", "min", "max", "step", "unit", "whole", "default")],
                     ["number", 0.0, -0.35, 0.35, 0.01, "meters", False, 0.0])
    shown = self.item("LanguageSetting")
    self.assertEqual((shown["widget"], shown["value"], shown["enabled"]), ("info", "en", False))
    self.assertEqual(self.item("OpenpilotEnabledToggle")["notes"], [pages.RESTART_NOTE])
    assert "SSH" in self.item("SshEnabled")["confirm"]["off"]
    assert "DANGER" in self.item("LateralManeuverMode")["confirm"]["on"]  # the section's own warning
    assert "Automatic Emergency Braking" in self.item("AlphaLongitudinalEnabled")["confirm"]["on"]  # the device's own

  def test_a_title_and_a_unit_follow_other_settings(self):
    self.assertEqual(self.item("SpeedLimitValueOffset")["unit"], "mph")
    self.params.put_bool("IsMetric", True, block=True)
    self.assertEqual(self.item("SpeedLimitValueOffset")["unit"], "km/h")
    assert self.item("TorqueParamsOverrideFriction")["title"].endswith("(Offline Only)")
    self.params.put_bool("TorqueParamsOverrideEnabled", True, block=True)
    assert self.item("TorqueParamsOverrideFriction")["title"].endswith("(Real-Time & Offline)")

  def test_what_cant_be_changed_says_why(self):
    self.assertEqual(self.item("LongitudinalPersonality")["reasons"], ["depends on the car, and the device hasn't seen one yet"])
    self.a_car()
    self.assertEqual(self.item("LongitudinalPersonality")["reasons"], ["needs sunnypilot longitudinal control"])
    self.a_car(openpilotLongitudinalControl=True)
    self.assertEqual((self.item("LongitudinalPersonality")["enabled"], self.item("LongitudinalPersonality")["reasons"]), (True, []))
    # a section's rule reaches its settings, and so does the condition of a group that belongs to one of them
    self.assertEqual(self.item("MadsSteeringMode")["reasons"], [])
    self.params.put_bool("Mads", False, block=True)
    self.assertEqual(self.item("MadsSteeringMode")["reasons"], ["needs “Enable Modular Assistive Driving System (MADS)” on"])
    self.onroad()
    self.assertEqual(self.item("Mads")["reasons"], ["only while offroad"])
    self.assertEqual(self.item("MadsSteeringMode")["reasons"], ["needs “Enable Modular Assistive Driving System (MADS)” on", "only while offroad"])
    self.assertEqual(self.item("IsMetric")["reasons"], [])

  def test_a_setting_that_doesnt_apply_is_shown_and_not_changed(self):
    item = self.item("NavigationEnabled")  # for one kind of device only, and tests don't run on it
    self.assertEqual((item["available"], item["enabled"]), (False, False))
    assert item["reasons"][0].startswith("needs Device type")
    self.refused(self.change("NavigationEnabled", True), 409, "needs Device type")
    self.assertIsNone(self.stored("NavigationEnabled"))


class TestChanges(ChangesTestCase):
  def test_a_switch(self):
    answer = self.change("IsMetric", True)
    self.assertEqual((answer.status, self.stored("IsMetric")), (200, b"1"))
    self.assertEqual(self.item("IsMetric")["value"], True)
    self.assertEqual(self.change("IsMetric", False).status, 200)
    self.assertEqual(self.stored("IsMetric"), b"0")
    assert self.notes[0].endswith("127.0.0.1  IsMetric: not set → 1") and self.notes[1].endswith("IsMetric: 1 → 0"), self.notes
    for value in (1, "true", None, [True]):
      self.refused(self.change("IsMetric", value), 400, "true or false")
    self.assertEqual(self.stored("IsMetric"), b"0")

  def test_a_switch_kept_as_a_number(self):
    self.assertEqual(self.change("BlinkerPauseLateralControl", True).status, 200)
    self.assertEqual((self.stored("BlinkerPauseLateralControl"), self.item("BlinkerPauseLateralControl")["value"]), (b"1", True))
    self.assertEqual(self.item("BlinkerLateralReengageDelay")["enabled"], True)  # the settings that depend on it follow

  def test_a_choice(self):
    self.a_car(openpilotLongitudinalControl=True)
    self.assertEqual(self.change("LongitudinalPersonality", 2).status, 200)
    self.assertEqual((self.stored("LongitudinalPersonality"), self.item("LongitudinalPersonality")["selected"]), (b"2", 2))
    for value in (3, -1, "2", 2.5, True, None):
      self.refused(self.change("LongitudinalPersonality", value), 400, "isn't one of the choices")
    self.assertEqual(self.stored("LongitudinalPersonality"), b"2")

  def test_the_choice_that_stands_for_not_set(self):
    self.a_car()
    self.params.put_bool("EnforceTorqueControl", True, block=True)
    self.assertEqual(self.item("TorqueControlTune")["selected"], 0)
    self.assertEqual(self.change("TorqueControlTune", 0).status, 200)
    self.assertEqual((self.stored("TorqueControlTune"), self.item("TorqueControlTune")["selected"]), (b"0.0", 2))
    self.assertEqual(self.change("TorqueControlTune", "").status, 200)
    self.assertEqual((self.stored("TorqueControlTune"), self.item("TorqueControlTune")["selected"]), (None, 0))

  def test_a_number(self):
    self.params.put_bool("ShowAdvancedControls", True, block=True)
    self.assertEqual(self.change("CameraOffset", 0.07).status, 200)
    self.assertEqual(self.stored("CameraOffset"), b"0.07")
    self.assertEqual(self.change("CameraOffset", -0.35).status, 200)
    self.refused(self.change("CameraOffset", 0.36), 400, "from -0.35 to 0.35")
    self.refused(self.change("CameraOffset", 0.075), 400, "in steps of 0.01")
    for value in ("0.1", None, True, [0.1]):
      self.refused(self.change("CameraOffset", value), 400, "a number is needed")
    self.assertEqual(self.stored("CameraOffset"), b"-0.35")
    self.params.put_bool("BlinkerPauseLateralControl", True, block=True)
    self.assertEqual(self.change("BlinkerMinLateralControlSpeed", 25).status, 200)
    self.assertEqual(self.stored("BlinkerMinLateralControlSpeed"), b"25")
    self.refused(self.change("BlinkerMinLateralControlSpeed", 22), 400, "in steps of 5")
    self.refused(self.change("BlinkerMinLateralControlSpeed", 22.5), 400, "a whole number")
    self.refused(self.change("BlinkerMinLateralControlSpeed", 260), 400, "from 0 to 255")

  def test_only_what_its_rules_allow_now(self):
    self.refused(self.change("BlinkerMinLateralControlSpeed", 25), 409, "needs “Pause Lateral Control with Blinker” on")
    self.refused(self.change("LongitudinalPersonality", 2), 409, "the device hasn't seen one yet")
    self.onroad()
    self.refused(self.change("Mads", False), 409, "only while offroad")
    self.assertEqual(self.change("IsMetric", True).status, 200)  # its rules don't ask for offroad
    self.assertEqual((self.stored("Mads"), self.stored("BlinkerMinLateralControlSpeed"), self.stored("LongitudinalPersonality")), (None, None, None))
    self.assertEqual(len(self.notes), 1)

  def test_always_offroad_not_while_engaged_or_steering(self):
    for driving in ({"engaged": True}, {"steering": True}):
      self.onroad(**driving)
      self.refused(self.change("OffroadMode", True), 409, "not while openpilot is engaged or steering")
    self.assertIsNone(self.stored("OffroadMode"))
    self.onroad()
    self.assertEqual(self.change("OffroadMode", True).status, 200)
    self.assertEqual(self.stored("OffroadMode"), b"1")
    assert "stop now" in self.item("OffroadMode")["confirm"]["on"]

  def test_recording_follows_the_devices_own_menu(self):
    self.onroad(engaged=True)
    self.refused(self.change("RecordFront", True), 409, "not while openpilot is engaged")
    self.offroad()
    self.params.put_bool("RecordFrontLock", True, block=True)
    self.refused(self.change("RecordFront", True), 409, "RecordFrontLock")
    self.params.remove("RecordFrontLock")
    self.assertEqual(self.change("RecordFront", True).status, 200)

  def test_test_maneuvers_only_while_offroad_as_on_the_devices_menu(self):
    self.params.put_bool("IsDevelopmentBranch", True, block=True)  # a build that offers them
    self.assertEqual(self.change("LateralManeuverMode", True).status, 200)
    self.assertEqual(self.change("LateralManeuverMode", False).status, 200)
    self.onroad()
    for key in ("LateralManeuverMode", "LongitudinalManeuverMode"):
      assert "only while offroad" in self.item(key)["reasons"], key
      self.refused(self.change(key, True), 409, "only while offroad")
      self.assertNotEqual(self.stored(key), b"1")

  def test_the_two_settings_kept_from_services_elsewhere_change_here(self):
    self.assertEqual(self.change("AdbEnabled", True).status, 200)  # the list marks them "blocked", which is meant for sunnylink
    self.assertEqual(self.change("SshEnabled", True).status, 200)
    self.assertEqual((self.stored("AdbEnabled"), self.stored("SshEnabled")), (b"1", b"1"))

  def test_one_test_mode_at_a_time_as_on_the_devices_menu(self):
    for key in changes.TEST_MODES[1:]:
      self.params.put_bool(key, True, block=True)
    self.assertEqual(self.change("JoystickDebugMode", True).status, 200)
    self.assertEqual([self.stored(key) for key in changes.TEST_MODES], [b"1", b"0", b"0"])
    assert self.notes[-1].endswith("JoystickDebugMode: not set → 1 (turned off: LongitudinalManeuverMode, LateralManeuverMode)")
    self.params.put_bool("LateralManeuverMode", True, block=True)
    self.assertEqual(self.change("JoystickDebugMode", False).status, 200)  # turning one off leaves the others
    self.assertEqual(self.change("IsMetric", True).status, 200)  # and so does any other switch
    self.assertEqual([self.stored(key) for key in changes.TEST_MODES], [b"0", b"0", b"1"])
    assert self.notes[-1].endswith("IsMetric: not set → 1")

  def test_a_change_takes_a_signed_in_browser_and_json(self):
    path, body = "/api/settings/IsMetric", '{"value": true}'
    self.assertEqual(self.request("POST", path, body=body, content_type="application/json").status, 401)
    self.assertEqual(self.request("POST", path, body=body, content_type="application/json", session="guess").status, 401)
    for content_type in (None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):  # all a form elsewhere can send
      self.refused(self.request("POST", path, body=body, content_type=content_type, session=self.session), 400, "JSON")
    for sent in ("", "true", "[1]", "{", '"value"'):
      self.refused(self.request("POST", path, body=sent, content_type="application/json", session=self.session), 400, "JSON")
    self.refused(self.post(path, {}, session=self.session), 400, "nothing to change")
    self.assertEqual(self.post(path, {"value": True}, session=self.session, origin="http://elsewhere.example").status, 403)
    self.assertEqual(self.post(path, {"value": True}, session=self.session, host="elsewhere.example").status, 421)
    self.assertIsNone(self.stored("IsMetric"))
    self.assertEqual(self.request("POST", path, body=body, content_type="application/json; charset=utf-8", session=self.session,
                                  origin=f"http://{self.site.address}").status, 200)
    self.assertEqual(self.stored("IsMetric"), b"1")

  def test_what_isnt_on_a_page_isnt_changed_as_if_it_were(self):
    for key in ("DongleId", "GithubUsername", "DoReboot", "CalibrationParams", "NoSuchSetting", "SubaruStopAndGo"):
      self.assertEqual(self.change(key, True).status, 404, key)
      self.assertIsNone(self.stored(key) if key != "NoSuchSetting" else None)
    self.refused(self.change("LanguageSetting", "fr"), 409, "can't be changed")


class TestSharing(ChangesTestCase):
  def test_the_page(self):
    self.assertEqual([self.item(key)["value"] for key in (CONNECT, FIREHOSE, SUNNYLINK, TELEMETRY)], [True] * 4)
    for key in (CONNECT, FIREHOSE, TELEMETRY):
      assert "from now" in self.item(key)["confirm"]["on"]
    self.params.put_bool(CONNECT, False, block=True)
    self.assertEqual(self.item(FIREHOSE)["reasons"], ["needs “comma connect” on"])
    self.params.put_bool(TELEMETRY, False, block=True)
    self.assertEqual(self.item("EnableSunnylinkUploader")["reasons"], ["needs “sunnylink telemetry” on"])

  def test_a_comma_switch_shares_from_now(self):
    self.params.put("RouteCount", 7, block=True)
    self.params.put("BootCount", 3, block=True)
    self.assertEqual(self.change(CONNECT, False).status, 200)
    self.assertEqual(self.stored(CONNECT), b"0")
    self.assertEqual([self.params.get(keys[CONNECT]) for keys in (FROM_ROUTE, FROM_BOOT, FROM_LOG)], [NEVER] * 3)
    self.refused(self.change(FIREHOSE, True), 409, "needs “comma connect” on")
    self.assertEqual(self.change(CONNECT, True).status, 200)
    self.assertEqual(self.stored(CONNECT), b"1")
    self.assertEqual([self.params.get(keys[CONNECT]) for keys in (FROM_ROUTE, FROM_BOOT)], [7, 3])  # not what was recorded before
    self.assertFalse(data_controls.route_shared(self.params, "00000006--0123456789", False))
    self.assertTrue(data_controls.route_shared(self.params, "00000007--0123456789", False))
    self.assertEqual(self.change(FIREHOSE, False).status, 200)
    self.assertEqual((self.stored(FIREHOSE), self.params.get(FROM_ROUTE[FIREHOSE])), (b"0", NEVER))

  def test_a_switch_that_stays_on_keeps_sharing_from_where_it_started(self):
    self.params.put("RouteCount", 5, block=True)
    self.assertEqual(self.change(CONNECT, False).status, 200)
    self.assertEqual(self.change(CONNECT, True).status, 200)
    self.params.put("RouteCount", 9, block=True)  # four drives later, not all sent yet
    self.assertEqual(self.change(CONNECT, True).status, 200)  # from a page that still showed it off
    self.assertEqual(self.by_hand(CONNECT, "1").status, 200)
    self.assertEqual(self.params.get(FROM_ROUTE[CONNECT]), 5)
    self.assertEqual(self.by_hand(CONNECT, "0").status, 200)
    self.assertEqual(self.by_hand(CONNECT, "0").status, 200)
    self.assertEqual(self.params.get(FROM_ROUTE[CONNECT]), NEVER)
    self.assertEqual(self.by_hand(CONNECT, "1").status, 200)
    self.assertEqual(self.params.get(FROM_ROUTE[CONNECT]), 9)

  def test_by_hand_they_take_the_same_steps(self):
    self.params.put("RouteCount", 7, block=True)
    self.assertEqual(self.by_hand(CONNECT, "0").status, 200)
    self.assertEqual((self.stored(CONNECT), self.params.get(FROM_ROUTE[CONNECT])), (b"0", NEVER))
    self.assertEqual(self.by_hand(CONNECT, "1").status, 200)
    self.assertEqual((self.stored(CONNECT), self.params.get(FROM_ROUTE[CONNECT])), (b"1", 7))
    for key in (CONNECT, FIREHOSE, SUNNYLINK, TELEMETRY):
      self.refused(self.remove(key), 400, "turned on or off, not removed")
    self.assertEqual(self.stored(CONNECT), b"1")
    assert "recorded while the switch was off" in self.get(f"/api/settings/{FROM_ROUTE[CONNECT]}", session=self.session).json["caution"]
    self.assertEqual(self.get("/api/settings/IsMetric", session=self.session).json["caution"], "")

  def test_sunnylink_and_its_telemetry(self):
    self.params.put("RouteCount", 7, block=True)
    self.assertEqual(self.change(TELEMETRY, False).status, 200)
    self.assertEqual((self.stored(TELEMETRY), self.params.get(TELEMETRY_FROM_ROUTE)), (b"0", NEVER))
    self.assertEqual(self.change(TELEMETRY, True).status, 200)
    self.assertEqual(self.params.get(TELEMETRY_FROM_ROUTE), 7)
    self.assertEqual(self.change(SUNNYLINK, False).status, 200)
    self.assertEqual((self.stored(SUNNYLINK), self.params.get(TELEMETRY_FROM_ROUTE)), (b"0", NEVER))
    for ask in (lambda: self.change(SUNNYLINK, True), lambda: self.by_hand(SUNNYLINK, "1")):  # its terms are agreed to on the device
      self.refused(ask(), 409, "terms")
    self.assertEqual(self.stored(SUNNYLINK), b"0")
    self.params.put("CompletedSunnylinkConsentVersion", sunnylink_consent_version, block=True)
    self.assertEqual(self.change(SUNNYLINK, True).status, 200)
    self.assertEqual((self.stored(SUNNYLINK), self.params.get(TELEMETRY_FROM_ROUTE)), (b"1", 7))

  def test_only_while_offroad(self):
    self.onroad()
    for key in (CONNECT, FIREHOSE, SUNNYLINK, TELEMETRY, "EnableSunnylinkUploader", "RsyncBackupEnabled"):
      self.refused(self.change(key, False), 409, "only while offroad")
      self.assertIsNone(self.stored(key), key)


class TestByHand(ChangesTestCase):
  def test_each_type_takes_what_fits_it(self):
    for key, text, kept in (
      ("GithubUsername", " any text\nat all ", b" any text\nat all "),
      ("IsMetric", "1", b"1"), ("IsMetric", " False ", b"0"), ("IsMetric", "on", b"1"),
      ("LongitudinalPersonality", " 7 ", b"7"), ("LongitudinalPersonality", "-3", b"-3"),
      ("CameraOffset", "0.5", b"0.5"), ("CameraOffset", "2", b"2.0"),
      ("InstallDate", "2026-01-31T12:00:00", b"2026-01-31T12:00:00"),
      ("CarList", '{"a": [1, 2]}', b'{"a": [1, 2]}'), ("CarList", " [ ] ", b"[]"),
      ("CalibrationParams", "bytes as text", b"bytes as text"),
    ):
      self.assertEqual(self.by_hand(key, text).status, 200, (key, text))
      self.assertEqual(self.stored(key), kept, (key, text))
    for key, text, needs in (
      ("IsMetric", "2", "1 or 0"), ("IsMetric", "", "1 or 0"),
      ("LongitudinalPersonality", "1.5", "a whole number"), ("LongitudinalPersonality", "one", "a whole number"),
      ("LongitudinalPersonality", "", "a whole number"),
      ("CameraOffset", "wide", "a number"), ("CameraOffset", "nan", "a number"), ("CameraOffset", "inf", "a number"),
      ("InstallDate", "yesterday", "a date and time"),
      ("CarList", "{", "JSON"), ("CarList", "7", "JSON"), ("CarList", '"text"', "JSON"), ("CarList", "null", "JSON"),
    ):
      before = self.stored(key)
      self.refused(self.by_hand(key, text), 400, needs)
      self.assertEqual(self.stored(key), before, (key, text))
    for text in (7, None, True, ["a"], "a\x00b"):
      self.refused(self.by_hand("GithubUsername", text), 400, "must be text")
    assert self.notes[0].endswith("GithubUsername, by hand: not set → any text at all"), self.notes[0]

  def test_removing(self):
    self.params.put("LongitudinalPersonality", 2, block=True)
    self.assertEqual(self.remove("LongitudinalPersonality").status, 200)
    self.assertIsNone(self.stored("LongitudinalPersonality"))
    assert self.notes[-1].endswith("LongitudinalPersonality, by hand: 2 → removed")
    self.assertEqual(self.remove("LongitudinalPersonality").status, 200)  # not set already, so there is nothing to do
    self.refused(self.post("/api/settings/IsMetric", {"remove": False}, session=self.session), 400, "nothing to change")

  def test_only_while_offroad(self):
    self.params.put("LongitudinalPersonality", 2, block=True)
    detail = self.get("/api/settings/LongitudinalPersonality", session=self.session).json
    self.assertEqual((detail["editable"], detail["reasons"]), (True, []))
    self.onroad()
    detail = self.get("/api/settings/LongitudinalPersonality", session=self.session).json
    self.assertEqual((detail["editable"], detail["reasons"]), (False, ["values outside the settings pages change only while offroad"]))
    for key in ("LongitudinalPersonality", "IsMetric", "GithubUsername"):  # also one a settings page would change now
      self.refused(self.by_hand(key, "1"), 409, "only while offroad")
      self.refused(self.remove(key), 409, "only while offroad")
    self.assertEqual((self.stored("LongitudinalPersonality"), self.stored("IsMetric"), self.stored("GithubUsername")), (b"2", None, None))
    self.params.remove("IsOffroad")
    self.live.put("managerState", {"processes": []})  # openpilot runs and hasn't said whether it drives
    self.refused(self.by_hand("IsMetric", "1"), 409, "only while offroad")
    self.assertEqual(self.notes, [])

  def test_requests_to_the_device_are_not_values_to_set(self):
    for key in ("DoReboot", "DoShutdown", "DoUninstall"):
      self.assertEqual(self.get(f"/api/settings/{key}", session=self.session).json["editable"], False)
      self.refused(self.by_hand(key, "1"), 409, "a request to the device")
      self.refused(self.remove(key), 409, "a request to the device")
      self.assertIsNone(self.stored(key))

  def test_names_the_build_doesnt_know(self):
    for answer in (self.by_hand("NoSuchSetting", "1"), self.remove("NoSuchSetting"), self.by_hand("", "1"), self.by_hand("IsMetric/more", "1")):
      self.assertEqual(answer.status, 404)

  def test_a_secret_stays_off_the_terminal(self):
    self.assertEqual(self.by_hand("AccessToken", "a-secret-value").status, 200)
    self.assertEqual(self.by_hand("AccessToken", "another-secret").status, 200)
    self.assertEqual(self.remove("AccessToken").status, 200)
    self.assertEqual(len(self.notes), 3)
    for note in self.notes:
      assert "secret" not in note and "AccessToken" in note, note


class TestFiles(ChangesTestCase):
  def show(self, name: str = "owntracks", reveal: bool = False) -> dict[str, Any]:
    answer = self.get(f"/api/files/{name}{'?reveal' if reveal else ''}", session=self.session)
    self.assertEqual(answer.status, 200)
    return answer.json

  def save(self, text: Any, name: str = "owntracks") -> Answer:
    return self.post(f"/api/files/{name}", {"text": text}, session=self.session)

  def test_until_a_file_exists_the_example_stands_in(self):
    shown = self.show()
    self.assertEqual((shown["exists"], shown["text"], shown["tone"], shown["path"]),
                     (False, self.owntracks.example, "warn", str(self.owntracks.path)))
    assert "No file yet" in shown["verdict"]
    self.assertFalse(self.owntracks.folder.exists())  # looking creates nothing
    self.assertEqual(self.show("rsyncbackup")["text"], self.rsyncbackup.example)
    self.assertEqual(self.get("/api/files/nothing", session=self.session).status, 404)
    self.assertEqual(self.get("/api/files/owntracks").status, 401)

  def test_saving_makes_a_private_file(self):
    self.assertEqual(self.save(OWNTRACKS).status, 200)
    self.assertEqual(self.owntracks.path.read_text(), OWNTRACKS)
    self.assertEqual(stat.S_IMODE(self.owntracks.path.stat().st_mode), 0o600)
    self.assertEqual(stat.S_IMODE(self.owntracks.folder.stat().st_mode), 0o700)
    self.assertEqual([path.name for path in self.owntracks.folder.iterdir()], ["config.toml"])  # nothing left over
    self.assertEqual(self.save("debug = true\r\n[broker]\r\nhost = 'h'").status, 200)
    self.assertEqual(self.owntracks.path.read_text(), "debug = true\n[broker]\nhost = 'h'\n")
    assert self.notes[0].endswith(f"OwnTracks: settings file saved ({self.owntracks.path})")
    for note in self.notes:
      assert "p4ss" not in note

  def test_what_isnt_saved(self):
    self.assertEqual(self.save(OWNTRACKS).status, 200)
    self.refused(self.save("[broker\nhost = 1"), 400, "isn't valid TOML")
    self.refused(self.save('host = "a"\nhost = "b"'), 400, "isn't valid TOML")
    for text in (None, 7, ["text"], {"a": 1}, "a = 1\x00", "# half a character: \ud800\n"):
      self.refused(self.save(text), 400, "must be text")
    with mock.patch.object(files.os, "fsync", side_effect=OSError("the disk is full")):
      self.assertEqual(self.save(OWNTRACKS.replace("p4ss-w0rd", "another")).status, 500)
    self.assertEqual([path.name for path in self.owntracks.folder.iterdir()], ["config.toml"])  # no copy of what wasn't saved
    self.refused(self.save("# " + "x" * files.TEXT_LIMIT), 400, "too long")
    self.onroad()
    self.refused(self.save("debug = true\n"), 409, "only while offroad")
    self.assertEqual(self.post("/api/files/nothing", {"text": ""}, session=self.session).status, 404)
    self.assertEqual(self.request("POST", "/api/files/owntracks", body='{"text": ""}', content_type="application/json").status, 401)
    self.assertEqual(self.owntracks.path.read_text(), OWNTRACKS)

  def test_a_password_is_masked_unless_asked_for(self):
    self.owntracks.folder.mkdir()
    self.owntracks.path.write_text(OWNTRACKS)
    listed = self.get("/api/pages", session=self.session)
    shown = self.get("/api/files/owntracks", session=self.session)
    for answer in (listed, shown):
      self.assertNotIn("p4ss-w0rd", answer.text)
    self.assertEqual((shown.json["masked"], shown.json["secret"]), (True, True))
    assert f"password = {files.MASK}  # kept out of sight" in shown.json["text"]
    assert 'username = "someone"' in shown.json["text"]
    self.assertEqual(self.notes, [])
    asked = self.show(reveal=True)
    self.assertEqual((asked["text"], asked["masked"], asked["secret"]), (OWNTRACKS, False, True))
    assert self.notes[0].endswith("127.0.0.1  OwnTracks: settings file shown with its password")
    self.assertEqual(self.get("/api/files/owntracks?reveal").status, 401)

  def test_saved_with_the_mask_the_password_is_kept(self):
    self.assertEqual(self.save(OWNTRACKS).status, 200)
    edited = self.show()["text"].replace("broker.example.org", "other.example.org")
    self.assertNotIn("p4ss-w0rd", edited)
    self.assertEqual(self.save(edited).status, 200)
    self.assertEqual(self.owntracks.path.read_text(), OWNTRACKS.replace("broker.example.org", "other.example.org"))
    self.assertEqual(self.save(edited.replace(files.MASK, "'a new one'")).status, 200)  # typed over, so the new one is saved
    assert "password = 'a new one'  # kept out of sight" in self.owntracks.path.read_text()
    self.assertEqual(self.save(self.show()["text"].replace(files.MASK, '""')).status, 200)  # and it can be emptied
    assert 'password = ""  # kept' in self.owntracks.path.read_text()
    self.assertEqual((self.show()["masked"], self.show()["text"]), (False, self.owntracks.path.read_text()))

  def test_the_mask_stands_for_the_password_only_where_the_password_goes(self):
    self.assertEqual(self.save(OWNTRACKS).status, 200)
    masked, line = self.show()["text"], f"password = {files.MASK}"
    inside = f'[reporting]\nextras = ["""\n{line}\n"""]\n'
    for text in (f"{masked}\n{inside}",  # inside another value, written over several lines
                 f"{masked}\n{inside}".replace('"""', "'''"),
                 f"{masked}\n[reporting]\n{line}\n",  # under another heading
                 f"{line}\n{masked}",  # under no heading
                 f"{masked}\n{inside}".replace(files.MASK, '"\\u2022\\u2022"', 1)):  # and not where a password goes
      self.refused(self.save(text), 400, "only where the password goes")
      self.assertEqual(self.owntracks.path.read_text(), OWNTRACKS, text)
      for answer in (self.get("/api/files/owntracks", session=self.session), self.get("/api/pages", session=self.session)):
        self.assertNotIn("p4ss-w0rd", answer.text, text)
    self.assertEqual(self.save(f"{masked}\n# password = as it was\n").status, 200)  # where it goes, the mask keeps it
    assert 'password = "p4ss-w0rd"' in self.owntracks.path.read_text()
    self.owntracks.path.write_text(OWNTRACKS.replace('"p4ss-w0rd"', '"p\\u0034ss-w0rd"'))  # written other than it reads
    masked = self.show()["text"]
    for text in (f"{masked}\n{inside}", f"{masked}\n{inside}".replace('"""', "'''")):
      self.refused(self.save(text), 400, "only where the password goes")
    self.assertEqual(self.save(masked).status, 200)
    assert 'password = "p\\u0034ss-w0rd"' in self.owntracks.path.read_text()

  def test_a_password_the_mask_cant_hide_keeps_the_file_out_of_sight(self):
    self.owntracks.folder.mkdir()
    for text in ('[broker]\npassword = """\nhunter2-long"""\n',  # over more than one line
                 '[broker]\n"password" = "hunter2-long"\n',  # its name in quotes
                 'broker = {host = "h", password = "hunter2-long"}\n',  # not on a line of its own
                 '[broker]\npassword = "hunter2-long"\nusername = "hunter2-long"\n',  # the same text elsewhere
                 '[broker]\nbroken =\n"password" = "hunter2-long"\n',  # not TOML, so nothing can tell where the password is
                 '[broker]\npassword = "hunter2-long"\nbroken =\n'):
      self.owntracks.path.write_text(text)
      for answer in (self.get("/api/files/owntracks", session=self.session), self.get("/api/pages", session=self.session)):
        self.assertNotIn("hunter2", answer.text, text)
      self.assertEqual((self.show()["text"], self.show()["masked"]), (None, True), text)
      self.assertEqual(self.show(reveal=True)["text"], text)

  def test_what_the_feature_makes_of_the_file(self):
    self.assertEqual(self.save(self.owntracks.example).status, 200)
    self.assertEqual(self.show()["tone"], "warn")
    assert "mqtt.example.com" in self.show()["verdict"]
    self.assertEqual(self.save(OWNTRACKS).status, 200)
    self.assertEqual((self.show()["tone"], self.show()["verdict"]), ("ok", "OwnTracks can use this file."))
    self.assertEqual(self.save(OWNTRACKS.replace('"p4ss-w0rd"', '""')).status, 200)  # saved all the same, because it is the feature that can't use it
    self.assertEqual((self.show()["tone"], self.show()["verdict"]), ("bad", "OwnTracks can't use this file: password is required with username."))

  def test_the_rsync_backup(self):
    self.assertEqual(self.save(self.rsyncbackup.example, "rsyncbackup").status, 200)
    self.assertEqual(self.show("rsyncbackup")["tone"], "warn")
    for name in ("key", "key.pub", "hosts"):
      (self.folder / name).write_text("ssh-ed25519 AAAA made-up\n")
    text = ('wifi_network = "home"\ndestination = "someone@server.example:/backups/"\n' +
            f'identity_file = "{self.folder}/key"\nknown_hosts = "{self.folder}/hosts"\n')
    self.assertEqual(self.save(text, "rsyncbackup").status, 200)
    self.assertEqual((self.show("rsyncbackup")["tone"], self.show("rsyncbackup")["masked"]), ("ok", False))
    self.assertEqual(self.save(text.replace("someone@server.example:/backups/", "nowhere"), "rsyncbackup").status, 200)
    self.assertEqual(self.show("rsyncbackup")["tone"], "bad")
    assert "set destination" in self.show("rsyncbackup")["verdict"]
    section = next(page for page in self.get("/api/pages", session=self.session).json["pages"] if page["id"] == "rsyncbackup")["sections"][0]
    self.assertEqual({row["label"]: row["value"] for row in section["rows"]}, {"Status": "not running", "Public key": "ssh-ed25519 AAAA made-up"})
    (self.rsyncbackup.folder / "status").write_text("copying: 3 of 9 to the server\n")
    section = next(page for page in self.get("/api/pages", session=self.session).json["pages"] if page["id"] == "rsyncbackup")["sections"][0]
    self.assertEqual(section["rows"][0]["value"], "copying: 3 of 9 to the server")

  def test_the_rsync_backup_key(self):
    def shown() -> str:
      page = next(page for page in self.get("/api/pages", session=self.session).json["pages"] if page["id"] == "rsyncbackup")
      return page["sections"][0]["rows"][1]["value"]

    key = self.folder / "key"
    self.assertEqual(shown(), "none yet. The feature's README says how to make the key")  # no file, and no key where the feature keeps its own
    self.assertEqual(self.save(f'identity_file = "{key}"\n', "rsyncbackup").status, 200)
    self.assertEqual(shown(), "none yet. The feature's README says how to make the key")
    key.write_text("the made-up private half\n")
    said = f"there is a key, but its public half isn't at {key}.pub. On the device, “ssh-keygen -y -f {key}” prints it"
    self.assertEqual(shown(), said)  # the backup works without that file, so it can be gone unnoticed
    for unreadable in (b"", b" \n", b"\xff\xfe"):
      (self.folder / "key.pub").write_bytes(unreadable)
      self.assertEqual(shown(), said)
    (self.folder / "key.pub").write_text("ssh-ed25519 AAAA made-up\n")
    self.assertEqual(shown(), "ssh-ed25519 AAAA made-up")
    key.unlink()
    self.assertEqual(shown(), "ssh-ed25519 AAAA made-up")
    assert "the made-up private half" not in self.get("/api/pages", session=self.session).body.decode()

  def test_copy_everything_once(self):
    flag = self.rsyncbackup.folder / "copy_all"
    self.assertEqual(self.item(pages.COPY_ALL)["value"], False)
    self.assertEqual(self.post(pages.COPY_ALL, {"value": True}, session=self.session).status, 200)
    self.assertEqual((flag.exists(), self.item(pages.COPY_ALL)["value"]), (True, True))
    self.refused(self.post(pages.COPY_ALL, {"value": "yes"}, session=self.session), 400, "true or false")
    self.onroad()
    self.refused(self.post(pages.COPY_ALL, {"value": False}, session=self.session), 409, "only while offroad")
    self.assertTrue(flag.exists())
    self.offroad()
    self.assertEqual(self.post(pages.COPY_ALL, {"value": False}, session=self.session).status, 200)
    self.assertEqual(self.post(pages.COPY_ALL, {"value": False}, session=self.session).status, 200)
    self.assertFalse(flag.exists())
    assert self.notes[0].endswith("rsync backup, copy everything once: on")

  def test_the_pages_say_when_a_file_cant_be_changed(self):
    def file_section(page_id: str) -> dict[str, Any]:
      page = next(page for page in self.get("/api/pages", session=self.session).json["pages"] if page["id"] == page_id)
      return page["sections"][1]["file"]

    self.assertEqual(file_section("owntracks"), {"id": "owntracks", "path": str(self.owntracks.path), "reasons": []})
    self.onroad()
    self.assertEqual(file_section("rsyncbackup"), {"id": "rsyncbackup", "path": str(self.rsyncbackup.path), "reasons": ["only while offroad"]})
    self.params.put("OwnTracksStatus", "connected, 2 waiting", block=True)
    owntracks = next(page for page in self.get("/api/pages", session=self.session).json["pages"] if page["id"] == "owntracks")
    self.assertEqual(owntracks["sections"][0]["rows"][0]["value"], "connected, 2 waiting")
    self.assertEqual(owntracks["sections"][0]["items"][0]["key"], "OwnTracksEnabled")
