"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import math
import queue
import threading
import time
from collections.abc import Callable
from unittest import mock

from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot import data_controls
from openpilot.sunnypilot.sunnylink.athena import sunnylinkd
from openpilot.system.athena import athenad

TELEMETRY_THREADS = {"upload_handler", "log_handler", "stat_handler"}
PATIENCE = 30  # s, for what a loaded machine does late: nothing here waits it out unless it fails


class Clock:
  """Stands in for the time module where a wait is counted in turns: a sleep takes no time and moves the clock"""

  def __init__(self, each_sleep: Callable[[], None]):
    self.now = 0.
    self.each_sleep = each_sleep

  def monotonic(self) -> float:
    return self.now

  def sleep(self, seconds: float) -> None:
    self.each_sleep()
    self.now += seconds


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
    self.ready = self.enterContext(mock.patch.object(sunnylinkd, "sunnylink_ready", return_value=True))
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
    self.wait_for(lambda: self.methods is not None)
    return thread

  def wait_for(self, done: Callable[[], bool]):
    deadline = time.monotonic() + PATIENCE
    while not done() and time.monotonic() < deadline:
      time.sleep(0.01)
    self.assertTrue(done())

  def assert_ended(self, thread: threading.Thread, why: str):
    thread.join(timeout=PATIENCE)
    self.assertFalse(thread.is_alive(), why)

  def switch(self, on: bool):
    self.params.put_bool(data_controls.TELEMETRY, on, block=True)

  def test_without_telemetry_settings_only(self):
    self.switch(False)
    thread = self.session()
    self.assertFalse(set(self.started) & TELEMETRY_THREADS)
    assert self.methods is not None
    self.assertEqual(set(self.methods), set(sunnylinkd.SETTINGS_METHODS))
    self.switch(True)
    self.assert_ended(thread, "a telemetry change ends the session")

  def test_telemetry_off_ends_the_session(self):
    # between two of the session's follows, and without the device's switch: the session follows it as it ends
    self.enterContext(mock.patch.object(sunnylinkd, "TELEMETRY_FOLLOW_INTERVAL", math.inf))
    follow = self.enterContext(mock.patch.object(data_controls, "follow_telemetry", wraps=data_controls.follow_telemetry))
    thread = self.session()
    self.assertLessEqual(TELEMETRY_THREADS, set(self.started))
    self.assertIs(self.methods, sunnylinkd.dispatcher)
    self.wait_for(lambda: follow.call_count == 1)
    self.params.put_bool("IsLiveStreaming", True, block=True)
    self.switch(False)
    self.assert_ended(thread, "a telemetry change ends the session")
    self.assertEqual(follow.call_count, 2)
    self.assertEqual(self.params.get(data_controls.TELEMETRY_FROM_ROUTE), data_controls.NEVER)
    self.assertFalse(self.params.get_bool("IsLiveStreaming"))

  def test_sunnylink_off_ends_the_session(self):
    self.switch(False)
    thread = self.session()
    self.ready.return_value = False
    self.assert_ended(thread, "sunnylink off ends the session")

  def test_no_session_once_sunnylink_is_off(self):
    # switched off while the session was connecting
    self.ready.return_value = False
    sunnylinkd.handle_long_poll(mock.Mock(), None)
    self.assertEqual(self.started, [])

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
    seen_off: list[bool] = []

    def switch():
      if len(seen_off) == 0:
        self.params.put_bool(data_controls.SUNNYLINK, False, block=True)
      elif len(seen_off) == 1:
        self.params.put("RouteCount", 7, block=True)
        self.params.put_bool(data_controls.SUNNYLINK, True, block=True)
      seen_off.append(self.params.get(data_controls.TELEMETRY_FROM_ROUTE) == data_controls.NEVER)

    with mock.patch.object(sunnylinkd, "time", Clock(switch)):
      sunnylinkd.wait_following(3., 1.)  # three turns
    self.assertEqual(seen_off, [False, True, False])
    self.assertEqual(self.params.get(data_controls.TELEMETRY_FROM_ROUTE), 7)

  def test_every_wait_follows_telemetry(self):
    # waiting for registration, and waiting while sunnylink is off
    waits: list[float] = []
    self.enterContext(mock.patch.object(sunnylinkd.time, "sleep", side_effect=AssertionError("a wait that doesn't follow telemetry")))
    with mock.patch.object(sunnylinkd, "wait_following", lambda seconds, interval: waits.append(interval)), \
         mock.patch.object(sunnylinkd, "set_core_affinity"), \
         mock.patch.object(sunnylinkd, "update_car_list_param"), \
         mock.patch.object(sunnylinkd, "sunnylink_need_register", side_effect=[True, False]), \
         mock.patch.object(sunnylinkd, "sunnylink_ready", return_value=False):
      sunnylinkd.main(threading.Event())
    self.assertEqual(waits, [sunnylinkd.TELEMETRY_FOLLOW_INTERVAL, sunnylinkd.TELEMETRY_FOLLOW_INTERVAL_OFF])


class Turns(threading.Event):
  """Stands in for main's exit event: each wait is one turn of its loop, and the last one ends it"""

  def __init__(self, turns: int, each_turn: Callable[[], None]):
    super().__init__()
    self.left = turns
    self.each_turn = each_turn

  def is_set(self) -> bool:
    return self.left <= 0

  def wait(self, timeout: float | None = None) -> bool:
    self.each_turn()
    self.left -= 1
    return self.left <= 0


class TestSupervisor(OpenpilotTestCase):
  """main with a session standing in: it counts turns of the loop, not time"""

  def setUp(self):
    super().setUp()
    self.params = Params()
    self.enterContext(mock.patch.object(sunnylinkd, "params", self.params))
    for name in ("set_core_affinity", "update_car_list_param"):
      self.enterContext(mock.patch.object(sunnylinkd, name))
    self.enterContext(mock.patch.object(sunnylinkd, "sunnylink_need_register", return_value=False))
    self.ready = self.enterContext(mock.patch.object(sunnylinkd, "sunnylink_ready", return_value=True))
    self.enterContext(mock.patch.object(sunnylinkd, "get_route_source", side_effect=lambda: self.route_source))
    self.route_source = "192.0.2.1"
    self.enterContext(mock.patch.object(sunnylinkd, "backoff", return_value=1000))
    self.enterContext(mock.patch.object(sunnylinkd, "TELEMETRY_FOLLOW_INTERVAL", 0.))
    self.enterContext(mock.patch.object(sunnylinkd.time, "sleep", side_effect=AssertionError("a wait that doesn't follow telemetry")))

  def off_and_on_again(self, session_alive: bool):
    # by something that doesn't follow telemetry itself: main does, so nothing from the time it was off goes later
    self.params.put_bool(data_controls.SUNNYLINK, False, block=True)  # on since route 3
    data_controls.follow_telemetry(self.params)
    self.params.put("RouteCount", 3, block=True)
    self.params.put_bool(data_controls.SUNNYLINK, True, block=True)
    data_controls.follow_telemetry(self.params)
    self.assertEqual(self.params.get(data_controls.TELEMETRY_FROM_ROUTE), 3)
    seen_off: list[bool] = []

    def switch():
      if len(seen_off) == 0:
        self.params.put_bool(data_controls.SUNNYLINK, False, block=True)
      elif len(seen_off) == 1:
        self.params.put("RouteCount", 7, block=True)
        self.params.put_bool(data_controls.SUNNYLINK, True, block=True)
      seen_off.append(self.params.get(data_controls.TELEMETRY_FROM_ROUTE) == data_controls.NEVER)

    session = mock.Mock(exitcode=1)
    session.is_alive.return_value = session_alive
    with mock.patch.object(sunnylinkd, "fork", return_value=session):
      sunnylinkd.main(Turns(4, switch))
    self.assertTrue(seen_off[1])
    self.assertEqual(self.params.get(data_controls.TELEMETRY_FROM_ROUTE), 7)

  def test_off_and_on_again_while_a_session_connects_moves_the_starting_points(self):
    self.off_and_on_again(session_alive=True)

  def test_off_and_on_again_between_sessions_moves_the_starting_points(self):
    self.off_and_on_again(session_alive=False)

  def test_sunnylink_off_kills_the_session(self):
    # also one still connecting: connected, it would serve the settings until its own first look at the switch
    session = mock.Mock(exitcode=None)
    turns = Turns(10, lambda: setattr(self.ready, "return_value", turns.left > 8))
    with mock.patch.object(sunnylinkd, "fork", return_value=session) as fork, mock.patch.object(sunnylinkd, "wait_following"):
      sunnylinkd.main(turns)
    self.assertEqual(turns.left, 7, "no turn of the loop once sunnylink is off")
    fork.assert_called_once()
    session.kill.assert_called()

  def test_network_change_kills_the_session_before_the_next(self):
    order: list[str] = []
    sessions = [mock.Mock(exitcode=None), mock.Mock(exitcode=None)]
    for name, session in zip(("first", "second"), sessions, strict=True):
      session.kill.side_effect = lambda name=name: order.append(f"{name} killed")
      session.join.side_effect = lambda name=name: order.append(f"{name} gone")

    def fork(*args):
      order.append("session")
      return sessions[order.count("session") - 1]

    turns = Turns(10, lambda: setattr(self, "route_source", "192.0.2.1" if turns.left > 8 else "192.0.2.2"))
    with mock.patch.object(sunnylinkd, "fork", fork):
      sunnylinkd.main(turns)
    self.assertEqual(order[:4], ["session", "first killed", "first gone", "session"])
    self.assertEqual(order[-1], "second killed")


class TestSessionProcess(OpenpilotTestCase):
  def test_athenas_handlers_follow_sunnylinks_telemetry(self):
    # in the session's own process, before anything is connected
    self.enterContext(mock.patch.object(athenad, "APPLY_DATA_CONTROLS", True))
    self.enterContext(mock.patch.object(athenad.UploadQueueCache, "param", "AthenadUploadQueue"))
    self.enterContext(mock.patch.object(sunnylinkd, "upload_queue", queue.PriorityQueue()))
    for name in ("die_with_parent", "SunnylinkApi"):
      self.enterContext(mock.patch.object(sunnylinkd, name))
    seen: list[bool] = []
    queue_names: list[str] = []
    with mock.patch.object(sunnylinkd, "create_connection", lambda *args, **kwargs: seen.append(athenad.APPLY_DATA_CONTROLS)), \
         mock.patch.object(sunnylinkd, "handle_long_poll", lambda *args: queue_names.append(athenad.UploadQueueCache.param)):
      sunnylinkd.run_session("wss://sunnylink.invalid", 0)
    self.assertEqual(seen, [False])
    self.assertEqual(queue_names, ["SunnylinkUploadQueue"], "its own upload queue before any of its threads starts")
