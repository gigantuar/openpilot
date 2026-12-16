"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import threading
import time
from unittest import mock

from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot import data_controls
from openpilot.sunnypilot.sunnylink.athena import sunnylinkd

TELEMETRY_THREADS = {"upload_handler", "log_handler", "stat_handler"}


class TestSessionMethods(OpenpilotTestCase):
  def test_settings_service_only_without_telemetry(self):
    self.assertEqual(set(sunnylinkd.session_methods(False)), set(sunnylinkd.SETTINGS_METHODS))

  def test_everything_with_telemetry(self):
    methods = sunnylinkd.session_methods(True)
    for name in ("getMessage", "startStream", "uploadFilesToUrls", "listDataDirectory", "createClip", *sunnylinkd.SETTINGS_METHODS):
      assert name in methods


class TestSessions(OpenpilotTestCase):
  """handle_long_poll with its threads standing in: each notes its name and waits for the session to end"""

  def setUp(self):
    super().setUp()
    self.params = Params()
    self.started: list[str] = []
    self.methods = None
    self.enterContext(mock.patch.object(sunnylinkd, "params", self.params))
    self.enterContext(mock.patch.object(sunnylinkd, "sunnylink_ready", return_value=True))
    for name, target in (("ws_manage", "ws_manage"), ("ws_recv", "ws_recv"), ("ws_send", "ws_send"), ("ws_ping", "ws_ping"),
                         ("upload_handler", "upload_handler"), ("log_handler", "sunny_log_handler"),
                         ("stat_handler", "stat_handler"), ("worker", "jsonrpc_handler")):
      self.enterContext(mock.patch.object(sunnylinkd, target, self.stand_in(name)))

  def stand_in(self, name: str):
    def target(*args):
      self.started.append(name)
      if name == "worker":
        self.methods = args[3]
      end_event = next(a for a in args if isinstance(a, threading.Event))
      end_event.wait()
    return target

  def session(self) -> threading.Thread:
    thread = threading.Thread(target=sunnylinkd.handle_long_poll, args=(mock.Mock(), None), daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while self.methods is None and time.monotonic() < deadline:
      time.sleep(0.01)
    return thread

  def switch(self, on: bool):
    self.params.put_bool(data_controls.TELEMETRY, on, block=True)

  def test_without_telemetry_settings_only(self):
    self.switch(False)
    thread = self.session()
    self.assertFalse(set(self.started) & TELEMETRY_THREADS)
    assert self.methods is not None
    self.assertEqual(set(self.methods), set(sunnylinkd.SETTINGS_METHODS))
    self.switch(True)
    thread.join(timeout=3)
    self.assertFalse(thread.is_alive(), "a telemetry change ends the session")

  def test_telemetry_off_ends_the_session(self):
    thread = self.session()
    self.assertLessEqual(TELEMETRY_THREADS, set(self.started))
    self.assertIs(self.methods, sunnylinkd.dispatcher)
    self.params.put_bool("IsLiveStreaming", True, block=True)
    self.switch(False)  # without the device's switch: the session follows it
    thread.join(timeout=3)
    self.assertFalse(thread.is_alive(), "a telemetry change ends the session")
    self.assertEqual(self.params.get(data_controls.TELEMETRY_FROM_ROUTE), data_controls.NEVER)
    self.assertFalse(self.params.get_bool("IsLiveStreaming"))

  def test_followed_while_sunnylink_is_off(self):
    self.params.put_bool(data_controls.SUNNYLINK, False, block=True)
    with mock.patch.object(sunnylinkd.time, "sleep"):
      sunnylinkd.wait_following(0.01, sunnylinkd.TELEMETRY_FOLLOW_INTERVAL_OFF)
    self.assertEqual(self.params.get(data_controls.TELEMETRY_FROM_ROUTE), data_controls.NEVER)

  def test_off_and_on_again_during_a_wait_moves_the_starting_points(self):
    # by something that doesn't follow telemetry itself: the wait does, so nothing from the time it was off goes later
    self.params.put_bool(data_controls.SUNNYLINK, False, block=True)  # on since route 3
    data_controls.follow_telemetry(self.params)
    self.params.put("RouteCount", 3, block=True)
    self.params.put_bool(data_controls.SUNNYLINK, True, block=True)
    data_controls.follow_telemetry(self.params)
    self.assertEqual(self.params.get(data_controls.TELEMETRY_FROM_ROUTE), 3)
    seen_off = []
    sleep = time.sleep

    def switch(seconds):
      if len(seen_off) == 0:
        self.params.put_bool(data_controls.SUNNYLINK, False, block=True)
      elif len(seen_off) == 1:
        self.params.put("RouteCount", 7, block=True)
        self.params.put_bool(data_controls.SUNNYLINK, True, block=True)
      seen_off.append(self.params.get(data_controls.TELEMETRY_FROM_ROUTE) == data_controls.NEVER)
      sleep(0.001)

    with mock.patch.object(sunnylinkd.time, "sleep", switch):
      sunnylinkd.wait_following(0.05, sunnylinkd.TELEMETRY_FOLLOW_INTERVAL)
    self.assertTrue(seen_off[1])
    self.assertEqual(self.params.get(data_controls.TELEMETRY_FROM_ROUTE), 7)

  def test_every_wait_follows_telemetry(self):
    # waiting for registration, waiting to reconnect, and waiting while sunnylink is off
    exit_event = threading.Event()
    waits = []
    self.enterContext(mock.patch.object(sunnylinkd.time, "sleep", side_effect=AssertionError("a wait that doesn't follow telemetry")))

    def wait(seconds, interval):
      waits.append(interval)
      if len(waits) == 2:
        exit_event.set()

    with mock.patch.object(sunnylinkd, "wait_following", wait), \
         mock.patch.object(sunnylinkd, "set_core_affinity"), \
         mock.patch.object(sunnylinkd, "update_car_list_param"), \
         mock.patch.object(sunnylinkd, "SunnylinkApi"), \
         mock.patch.object(sunnylinkd, "sunnylink_need_register", side_effect=[True, False]), \
         mock.patch.object(sunnylinkd, "sunnylink_ready", return_value=True), \
         mock.patch.object(sunnylinkd, "create_connection", side_effect=ConnectionError):
      sunnylinkd.main(exit_event)
    self.assertEqual(waits, [sunnylinkd.TELEMETRY_FOLLOW_INTERVAL] * 2)

    waits.clear()
    with mock.patch.object(sunnylinkd, "wait_following", wait), \
         mock.patch.object(sunnylinkd, "set_core_affinity"), \
         mock.patch.object(sunnylinkd, "update_car_list_param"), \
         mock.patch.object(sunnylinkd, "SunnylinkApi"), \
         mock.patch.object(sunnylinkd, "sunnylink_need_register", return_value=False), \
         mock.patch.object(sunnylinkd, "sunnylink_ready", return_value=False):
      sunnylinkd.main(threading.Event())
    self.assertEqual(waits, [sunnylinkd.TELEMETRY_FOLLOW_INTERVAL_OFF])
