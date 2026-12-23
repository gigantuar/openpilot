"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import base64

from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot import data_controls
from openpilot.sunnypilot.sunnylink.athena import sunnylinkd

SETTING = "SpeedLimitMode"  # one sunnylink's site shows
DEVICE_DATA = ("LastGPSPosition", "CarParamsPersistent", "DongleId")  # values no settings page needs


def encoded(value: bytes) -> str:
  return base64.b64encode(value).decode()


class TestSettingsAccess(OpenpilotTestCase):
  def setUp(self):
    super().setUp()
    self.params = Params()
    self.keys = {k.decode('utf-8') for k in self.params.all_keys()}

  def telemetry(self, on: bool):
    self.params.put_bool(data_controls.TELEMETRY, on, block=True)

  def test_lists_name_what_the_device_has(self):
    self.assertTrue(sunnylinkd.HIDDEN_PARAMS)
    self.assertLessEqual(sunnylinkd.HIDDEN_PARAMS | sunnylinkd.SITE_PARAMS, self.keys)
    self.assertLessEqual({SETTING}, sunnylinkd.settings_keys())
    self.assertFalse(set(DEVICE_DATA) & sunnylinkd.settings_keys())

  def test_data_controls_and_their_counters_are_set_on_the_device_only(self):
    data_control_keys = {key for key in self.keys if key.startswith(("CommaConnect", "CommaFirehose", "SunnylinkTelemetry"))}
    self.assertEqual(len(data_control_keys), 12)
    self.assertLessEqual(data_control_keys | {"RouteCount", "BootCount"}, sunnylinkd.BLOCKED_PARAMS)
    before = self.params.get("RouteCount")
    sunnylinkd.saveParams({"RouteCount": encoded(b"0"), data_controls.FIREHOSE: encoded(b"1")})
    self.assertEqual(self.params.get("RouteCount"), before)

  def test_a_radar_hand_back_is_asked_for_on_the_device_only(self):
    self.telemetry(True)
    self.assertLessEqual({"RadarHandBackRequested", "RadarSilenced"}, sunnylinkd.BLOCKED_PARAMS)
    sunnylinkd.saveParams({"RadarHandBackRequested": encoded(b"1"), "RadarSilenced": encoded(b"1")})
    self.assertFalse(self.params.get_bool("RadarHandBackRequested"))
    # nor can it say the radar is back, and so let through what waits for a hand-back
    self.params.put_bool("RadarSilenced", True, block=True)
    sunnylinkd.saveParams({"RadarSilenced": encoded(b"0")})
    self.assertTrue(self.params.get_bool("RadarSilenced"))

  def test_upload_queues_are_the_devices_own(self):
    # an entry names any file and where to send it, so not even with telemetry on
    self.telemetry(True)
    self.assertLessEqual({"AthenadUploadQueue", "SunnylinkUploadQueue"}, sunnylinkd.BLOCKED_PARAMS)
    entry = encoded(b'[{"path": "/etc/hosts", "url": "https://example.invalid/"}]')
    sunnylinkd.saveParams({"AthenadUploadQueue": entry, "SunnylinkUploadQueue": entry})
    self.assertIsNone(self.params.get("AthenadUploadQueue"))
    self.assertIsNone(self.params.get("SunnylinkUploadQueue"))

  def test_hidden_neither_listed_nor_read_nor_changed(self):
    for telemetry in (True, False):
      self.telemetry(telemetry)
      self.assertFalse(set(sunnylinkd.getParamsAllKeys()) & sunnylinkd.HIDDEN_PARAMS)
      response = sunnylinkd.getParams(sorted(sunnylinkd.HIDDEN_PARAMS) + [SETTING])
      self.assertIsInstance(response, dict)
      self.assertFalse(set(response) & sunnylinkd.HIDDEN_PARAMS)
      self.assertLessEqual({SETTING}, set(response))
    self.assertLessEqual(sunnylinkd.HIDDEN_PARAMS, sunnylinkd.BLOCKED_PARAMS)

  def test_with_telemetry_everything_else_as_upstream(self):
    listed = set(sunnylinkd.getParamsAllKeys())
    self.assertEqual(listed, self.keys - sunnylinkd.HIDDEN_PARAMS)
    self.params.put("LastGPSPosition", b'{"latitude": 1.0}', block=True)
    self.assertLessEqual({"LastGPSPosition"}, set(sunnylinkd.getParams(["LastGPSPosition"])))

  def test_without_telemetry_the_settings_alone(self):
    self.telemetry(False)
    self.params.put("LastGPSPosition", b'{"latitude": 1.0}', block=True)
    listed = set(sunnylinkd.getParamsAllKeys())
    self.assertEqual(listed, (self.keys & sunnylinkd.settings_keys()) - sunnylinkd.HIDDEN_PARAMS)
    response = sunnylinkd.getParams([*DEVICE_DATA, SETTING])
    self.assertFalse(set(response) & set(DEVICE_DATA))
    self.assertLessEqual({SETTING}, set(response))

    sunnylinkd.saveParams({SETTING: encoded(b"1"), "BackupManager_CreateBackup": encoded(b"1")})
    self.assertEqual(self.params.get(SETTING), 1)
    self.assertIsNone(self.params.get("BackupManager_CreateBackup"))  # nor a backup asked for, to run once it's back on
