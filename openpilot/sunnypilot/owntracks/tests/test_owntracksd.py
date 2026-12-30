"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

The reporting process, replaying a fixture derived from a recorded drive (no fix for the first
seconds, the device clock correcting itself, network coming up, a long standstill with a noisy
heading, then driving off). Positions, heights and times in the fixture are synthetic.
"""
import collections
import itertools
import json
import os
import tempfile
from typing import cast
from unittest import mock

import openpilot.cereal.messaging as messaging
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot.models.helpers import REQUIRED_JSON_VERSION
from openpilot.sunnypilot.models.model_name import DEFAULT_MODEL
from openpilot.sunnypilot.owntracks import config as configuration
from openpilot.sunnypilot.owntracks import debug_log, owntracksd
from openpilot.sunnypilot.owntracks.geoid import Geoid
from openpilot.sunnypilot.owntracks.report import distance_m
from openpilot.sunnypilot.owntracks.report_queue import ReportQueue
from openpilot.sunnypilot.owntracks.tests.test_report import check_location
from openpilot.system.manager.process_config import owntracks

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "drive_start.json")
GPS = "gpsLocationExternal"
SERVICES = ["deviceState", "gpsLocationSP", GPS, "carState", "carControl", "selfdriveStateSP"]
SECRET = "pa55-not-in-any-status"
BASE = 1000.0  # monotonic time of the fixture's first row


def new_reporter(params: Params, sm: "FakeSubMaster", config_dir: str, **kwargs) -> owntracksd.Reporter:
  return owntracksd.Reporter(params, cast(messaging.SubMaster, sm), GPS, config_dir=config_dir, **kwargs)


def queue_of(reporter: owntracksd.Reporter) -> ReportQueue:
  assert reporter.queue is not None, reporter.config_error
  return reporter.queue


def read_text(path: str) -> str:
  with open(path) as f:
    return f.read()


def load_rows() -> list[dict]:
  with open(FIXTURE) as f:
    doc = json.load(f)
  return [dict(zip(doc["columns"], row, strict=True)) for row in doc["rows"]]


class FakeSubMaster:
  """Just enough of SubMaster for the reporter, fed from fixture rows."""

  def __init__(self):
    self.msgs = {s: getattr(messaging.new_message(s), s) for s in SERVICES}
    self.logMonoTime = dict.fromkeys(SERVICES, 0)
    self.recv_frame = dict.fromkeys(SERVICES, 0)
    self.updated = dict.fromkeys(SERVICES, False)

  def __getitem__(self, s):
    return self.msgs[s]

  def _stamp(self, s, now, age):
    t = int((now - (age or 0.0)) * 1e9)
    self.updated[s] = t != self.logMonoTime[s]
    if self.updated[s]:
      self.logMonoTime[s] = t
      self.recv_frame[s] += 1

  def feed(self, row: dict, now: float, started: bool | None = None):
    self.updated = dict.fromkeys(SERVICES, False)
    if row["device.started"] is not None:
      d = self.msgs["deviceState"]
      d.started = row["device.started"] if started is None else started
      d.networkType = row["device.networkType"]
      self._stamp("deviceState", now, 0.0)
    if row["sp.hasFix"] is not None:
      sp = self.msgs["gpsLocationSP"]
      sp.hasFix, sp.gpsOK, sp.fused = row["sp.hasFix"], row["sp.gpsOK"], row["sp.fused"]
      sp.latitude, sp.longitude, sp.speed = row["sp.lat"], row["sp.lon"], row["sp.speed"]
      sp.bearingDeg, sp.horizontalAccuracy = row["sp.bearing"], row["sp.hAcc"]
      self._stamp("gpsLocationSP", now, row["sp.age"])
    if row["raw.hasFix"] is not None:
      raw = self.msgs[GPS]
      raw.hasFix = row["raw.hasFix"]
      raw.unixTimestampMillis = int(row["raw.gpsTime"] * 1000) if row["raw.gpsTime"] else 0
      raw.altitude, raw.horizontalAccuracy, raw.verticalAccuracy = row["raw.height"], row["raw.hAcc"], row["raw.vAcc"]
      self._stamp(GPS, now, row["raw.age"])
    if row["car.vEgo"] is not None:
      c = self.msgs["carState"]
      c.vEgo, c.cruiseState.enabled = row["car.vEgo"], row["car.cruiseEnabled"]
      c.cruiseState.speed, c.cruiseState.speedCluster = row["car.setSpeed"], row["car.setSpeedCluster"]
      self._stamp("carState", now, 0.0)
    if row["latActive"] is not None:
      self.msgs["carControl"].latActive = row["latActive"]
      self._stamp("carControl", now, 0.0)
    if row["mads"] is not None:
      self.msgs["selfdriveStateSP"].mads.state = row["mads"]
      self._stamp("selfdriveStateSP", now, 0.0)


class FakeLink:
  made: list = []

  def __init__(self, cfg):
    self.cfg = cfg
    self.connected = False
    self.state = "connecting"
    self.confirmed = collections.deque()
    self.refused = collections.deque()
    self.wanted = None
    self.stopped = False
    FakeLink.made.append(self)

  def start(self):
    pass

  def stop(self):
    self.stopped = True

  def want(self, connected):
    self.wanted = connected

  def publish(self, topic, payload):
    return None


class TestReporter(OpenpilotTestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.dir = os.path.join(self.tmp.name, "owntracks")
    self.params = Params()
    self.params.put("GitCommit", "0123456789abcdef", block=True)
    self.sm = FakeSubMaster()
    FakeLink.made = []
    self.rows = load_rows()

  def tearDown(self):
    debug_log.configure(self.dir, False)
    self.tmp.cleanup()

  def write_config(self, extra: str = "") -> None:
    os.makedirs(self.dir, exist_ok=True)
    text = configuration.DEFAULT_CONFIG.replace('host = "mqtt.example.com"', 'host = "broker.test"')
    text = text.replace('password = ""', f'password = "{SECRET}"')
    with open(os.path.join(self.dir, configuration.CONFIG_NAME), "w") as f:
      f.write(text + extra)

  def reporter(self) -> owntracksd.Reporter:
    return new_reporter(self.params, self.sm, self.dir, link_factory=FakeLink)

  def replay(self, reporter, rows=None, start=BASE):
    rate = 2.0
    for i, row in enumerate(rows if rows is not None else self.rows):
      now = start + i / rate
      self.sm.feed(row, now)
      reporter.step(now)
    return now

  def reports(self, reporter) -> list[dict]:
    return [json.loads(e.payload) for e in reporter.queue.next_unsent(10_000)]

  def test_drive_start(self):
    self.write_config()
    r = self.reporter()
    self.replay(r)
    reports = self.reports(r)
    for msg in reports:
      check_location(self, msg, set(configuration.EXTRAS))
    first_fix = next(i for i, row in enumerate(self.rows) if row["sp.hasFix"])

    # the first report is the first fix, timed by GPS (the device clock is ~53 days off then)
    first = reports[0]
    self.assertNotIn("t", first)
    self.assertEqual(first["tst"], int(self.rows[first_fix]["raw.gpsTime"]))
    self.assertLess(self.rows[first_fix]["clockOffset"] or -1e9, -1e6)
    self.assertEqual(first["conn"], "o")  # the modem isn't up yet
    self.assertEqual(reports[-1]["conn"], "m")

    # standing still for ~150 s with the default 300 s interval, so nothing more until the car has moved 100 m
    moving = reports[1:]
    self.assertTrue(moving)
    for a, b in itertools.pairwise(reports):
      self.assertGreaterEqual(distance_m(a["lat"], a["lon"], b["lat"], b["lon"]), 100.0)
      self.assertGreater(b["tst"], a["tst"])

    # heading only when moving, and sea-level altitude from the receiver's ellipsoid height
    for msg in reports:
      if msg.get("vel", 0) < 4:
        self.assertNotIn("cog", msg)
    geoid = Geoid()
    self.assertEqual(first["alt"], round(100.0 - geoid.height(first["lat"], first["lon"])))
    assert "vac" in first
    self.assertEqual(first["op_ver"], "0123456")
    self.assertEqual(first["op_mads"], "disabled")
    self.assertIs(first["op_steer"], False)
    self.assertIs(first["op_acc"], False)
    self.assertEqual(first["op_set"], 0)

  def test_debug_log_with_a_config_error_and_switched_off(self):
    self.write_config()
    path = os.path.join(self.dir, configuration.CONFIG_NAME)
    log_path = os.path.join(self.dir, debug_log.LOG_NAME)
    text = read_text(path).replace("debug = false", "debug = true").replace("port = 8883", 'port = "x"')
    with open(path, "w") as f:
      f.write(text)
    r = self.reporter()
    r.step(BASE)
    assert "no usable config: config error: port" in read_text(log_path)
    text = read_text(path).replace("debug = true", "debug = false").replace('port = "x"', "port = 8884")
    with open(path, "w") as f:
      f.write(text)
    r.step(BASE + owntracksd.CONFIG_CHECK_S)
    self.assertIsNotNone(r.cfg)
    text = read_text(log_path)
    assert "debug log off" in text
    self.assertNotIn("config loaded", text)  # switched off before the good config was loaded
    self.assertNotIn(SECRET, text)

  def test_timer_reports_while_stopped(self):
    self.write_config()
    path = os.path.join(self.dir, configuration.CONFIG_NAME)
    text = read_text(path).replace("interval_s = 300", "interval_s = 30")
    with open(path, "w") as f:
      f.write(text)
    r = self.reporter()
    self.replay(r, self.rows[:320])  # no fix, then standing still until ~160 s
    reports = self.reports(r)
    self.assertGreaterEqual(len(reports), 4)
    for a, b in itertools.pairwise(reports):
      self.assertEqual(b.get("t"), "t")
      self.assertAlmostEqual(b["tst"] - a["tst"], 30, delta=1)
      self.assertNotIn("cog", b)

  def test_end_of_drive_report(self):
    self.write_config()
    r = self.reporter()
    now = self.replay(r)
    before = len(self.reports(r))
    queue_of(r).requeue_inflight()
    self.sm.feed(self.rows[-1], now + 0.5, started=False)
    r.step(now + 0.5)
    reports = self.reports(r)
    self.assertEqual(len(reports), before + 1)
    self.assertEqual(reports[-1]["lat"], round(self.rows[-1]["sp.lat"], 7))
    self.assertNotIn("t", reports[-1])
    # offroad, so no new reports
    for i in range(10):
      self.sm.feed(self.rows[-1], now + 1 + i, started=False)
      r.step(now + 1 + i)
    queue_of(r).requeue_inflight()
    self.assertEqual(len(self.reports(r)), before + 1)

  def test_extras_and_altitude_off(self):
    self.write_config()
    path = os.path.join(self.dir, configuration.CONFIG_NAME)
    text = read_text(path).replace("altitude = true", "altitude = false")
    text = "\n".join("extras = []" if line.startswith("extras = ") else line for line in text.splitlines())
    with open(path, "w") as f:
      f.write(text)
    r = self.reporter()
    self.replay(r)
    for msg in self.reports(r):
      check_location(self, msg)
      self.assertNotIn("alt", msg)
      self.assertFalse([k for k in msg if k.startswith("op_")])

  # --- reports for what happens between the regular ones

  def drive(self, r, seconds: float, speed: float = 0.0, **changes) -> list[dict]:
    """Feeds the fixture's last row, with changes, for a while. Returns the reports this made."""
    row = self.rows[-1] | {"car.vEgo": speed, "device.started": True, "latActive": False, "mads": "disabled", "car.cruiseEnabled": False}
    fields = {k: changes.pop(k) for k in list(changes) if k in ("latActive", "mads")}
    self.gear = changes.pop("gear", self.gear)
    if "acc" in changes:
      fields["car.cruiseEnabled"] = changes.pop("acc")
    if not changes.pop("fix", True):
      fields["sp.hasFix"] = False
    started = changes.pop("started", True)
    for _ in range(round(seconds * owntracksd.RATE)):
      self.now += 1 / owntracksd.RATE
      self.sm.feed(row | fields | {"raw.gpsTime": self.gps_time + self.now}, self.now, started=started)
      self.sm.msgs["carState"].gearShifter = self.gear
      for name, value in changes.items():
        if name in ("torque", "curvature"):
          setattr(self.sm.msgs["carControl"].actuators, name, value)
        else:
          setattr(self.sm.msgs["carState"], name, value)
      r.step(self.now)
    return self.reports(r)

  def start_drive(self, extras: str | None = None) -> owntracksd.Reporter:
    self.write_config()
    if extras is not None:
      path = os.path.join(self.dir, configuration.CONFIG_NAME)
      text = "\n".join(f"extras = {extras}" if line.startswith("extras = ") else line for line in read_text(path).splitlines())
      with open(path, "w") as f:
        f.write(text)
    self.now, self.gps_time, self.gear = BASE, self.rows[-1]["raw.gpsTime"], "park"
    r = self.reporter()
    self.assertEqual(len(self.drive(r, 3)), 1)  # the first fix
    return r

  def test_mode_changes(self):
    r = self.start_drive()
    self.drive(r, 5, gear="drive")
    on = self.drive(r, 5, mads="enabled", latActive=True)
    self.assertEqual([(m["op_mads"], m["op_steer"], m["op_acc"]) for m in on], [("enabled", True, False)])
    # the driver steering along isn't a mode change
    for _ in range(5):
      self.assertEqual(self.drive(r, 2, mads="overriding", latActive=True), [])
      self.assertEqual(self.drive(r, 2, mads="enabled", latActive=True), [])
    self.assertEqual([m["op_acc"] for m in self.drive(r, 5, mads="enabled", latActive=True, acc=True)], [True])
    self.assertEqual([m["op_steer"] for m in self.drive(r, 5, mads="enabled", acc=True)], [False])
    off = self.drive(r, 5)
    self.assertEqual([(m["op_mads"], m["op_acc"]) for m in off], [("disabled", False)])
    self.assertNotIn("t", off[0])

  def test_mode_changes_at_most_once_a_second(self):
    r = self.start_drive()
    self.drive(r, 5)
    reports = []
    for i in range(20):
      reports += self.drive(r, 0.5, acc=i % 2 == 0)
    self.assertLessEqual(len(reports), 10)
    self.assertEqual(len({m["tst"] for m in reports}), len(reports))

  def test_mode_change_without_a_fix_is_reported_with_the_next_one(self):
    r = self.start_drive()
    self.assertEqual(self.drive(r, 5, acc=True, fix=False), [])
    self.assertEqual([m["op_acc"] for m in self.drive(r, 5, acc=True)], [True])

  def test_park(self):
    r = self.start_drive()
    self.assertEqual([m["op_gear"] for m in self.drive(r, 0.25, gear="reverse")], ["reverse"])  # at once
    self.assertEqual(self.drive(r, 5, gear="drive"), [])
    self.assertEqual([m["op_gear"] for m in self.drive(r, 0.25, gear="park")], ["park"])  # at once
    self.assertEqual(self.drive(r, 5, gear="unknown"), [])
    self.assertEqual(self.drive(r, 5, gear="park"), [])
    # out of Park without a fix, so there is no position to report
    self.assertEqual(self.drive(r, 5, gear="drive", fix=False), [])
    self.assertEqual(self.drive(r, 5), [])
    # into Park right after another report, and in a garage
    self.assertEqual(len(self.drive(r, 0.25, acc=True)), 1)
    self.assertEqual([m["op_gear"] for m in self.drive(r, 0.25, acc=True, gear="park")], ["park"])
    self.drive(r, 5, gear="drive")
    self.drive(r, 5, fix=False)
    self.assertEqual([m["op_gear"] for m in self.drive(r, 5, gear="park", fix=False)], ["park"])
    # the last fix is too old
    self.drive(r, 5, gear="drive")
    self.drive(r, 15, fix=False)
    self.assertEqual(self.drive(r, 5, gear="park", fix=False), [])

  def test_takeover(self):
    r = self.start_drive()
    curve = {"mads": "enabled", "latActive": True, "speed": 15.0, "torque": 1.0, "curvature": -0.01}
    self.assertFalse([m for m in self.drive(r, 5, gear="drive", **curve) if "op_limit" in m])
    took_over = self.drive(r, 5, steeringPressed=True, steeringTorque=2000.0, **curve)
    self.assertEqual([m["op_limit"] for m in took_over], ["takeover"])
    self.assertFalse([m for m in self.drive(r, 5, steeringPressed=False, mads="enabled", latActive=True, torque=0.0) if "op_limit" in m])

  def test_only_wanted_fields_send_reports(self):
    r = self.start_drive('["op_ver"]')
    reports = self.drive(r, 5, gear="drive", mads="enabled", latActive=True, acc=True, speed=15.0, torque=1.0, curvature=-0.01)
    reports += self.drive(r, 5, mads="enabled", latActive=True, speed=15.0, steeringPressed=True, steeringTorque=2000.0)
    self.assertEqual(reports + self.drive(r, 5, gear="park"), [])

  def test_drive_id_and_model(self):
    self.params.put("CurrentRoute", "00000001--0123456789", block=True)
    self.write_config()
    self.now, self.gps_time, self.gear = BASE, self.rows[-1]["raw.gpsTime"], "park"
    r = self.reporter()
    self.drive(r, 2, started=False)
    # the next drive has begun, but still carries the last one's name
    first = self.drive(r, 2)
    self.assertNotIn("op_driveid", first[0])
    self.assertEqual(first[0]["op_model"], DEFAULT_MODEL)
    self.params.put("CurrentRoute", "00000002--abcdef0123", block=True)
    self.assertEqual([m["op_driveid"] for m in self.drive(r, 2, acc=True)], ["00000002--abcdef0123"])
    # another model, picked while parked
    self.drive(r, 2, started=False)
    bundle = {"internalName": "TEST", "displayName": "Test Model", "minimumSelectorVersion": REQUIRED_JSON_VERSION}
    self.params.put("ModelManager_ActiveBundle", bundle, block=True)
    self.params.put("CurrentRoute", "00000003--abcdef0123", block=True)
    self.assertEqual([(m["op_driveid"], m["op_model"]) for m in self.drive(r, 2)], [("00000003--abcdef0123", "TEST")])

  def test_out_of_park_before_the_first_fix(self):
    self.write_config()
    self.now, self.gps_time, self.gear = BASE, self.rows[-1]["raw.gpsTime"], "park"
    r = self.reporter()
    self.assertEqual(self.drive(r, 5, fix=False) + self.drive(r, 5, gear="drive", fix=False), [])
    self.assertEqual([m["op_gear"] for m in self.drive(r, 5)], ["drive"])  # the first fix, without waiting for 100 m

  def test_drive_id_when_started_during_a_drive(self):
    self.params.put("CurrentRoute", "00000001--0123456789", block=True)
    self.write_config()
    self.now, self.gps_time, self.gear = BASE, self.rows[-1]["raw.gpsTime"], "drive"
    r = self.reporter()
    r.step(self.now)  # nothing received yet
    self.assertEqual([m["op_driveid"] for m in self.drive(r, 2)], ["00000001--0123456789"])

  def test_config_lifecycle(self):
    r = self.reporter()
    now = BASE
    self.sm.feed(self.rows[0], now)
    r.step(now)
    path = os.path.join(self.dir, configuration.CONFIG_NAME)
    self.assertTrue(os.path.exists(path))  # created on first start
    self.assertTrue(self.params.get(owntracksd.STATUS_PARAM).startswith("not configured: edit "))
    self.assertEqual(FakeLink.made, [])

    self.write_config()
    now += owntracksd.CONFIG_CHECK_S
    r.step(now)
    self.assertEqual(len(FakeLink.made), 1)
    self.assertTrue(FakeLink.made[0].wanted is not None)

    with open(path, "a") as f:
      f.write("hots = 1\n")
    now += owntracksd.CONFIG_CHECK_S
    r.step(now)
    self.assertTrue(FakeLink.made[0].stopped)
    status = self.params.get(owntracksd.STATUS_PARAM)
    self.assertTrue(status.startswith("config error: unknown setting hots"), status)

    os.unlink(path)
    now += owntracksd.CONFIG_CHECK_S
    r.step(now)
    self.assertTrue(os.path.exists(path))  # recreated after a delete
    self.assertTrue(self.params.get(owntracksd.STATUS_PARAM).startswith("not configured"))

  def test_status_never_shows_the_password(self):
    self.write_config()
    path = os.path.join(self.dir, configuration.CONFIG_NAME)
    for change in (f'ca_file = "/nonexistent/{SECRET}"', f"port = {SECRET}", f'password = {SECRET}'):
      text = read_text(path)
      key = change.split(" ")[0]
      lines = [change if line.startswith(f"{key} ") else line for line in text.splitlines()]
      with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
      r = self.reporter()
      self.sm.feed(self.rows[0], BASE)
      r.step(BASE)
      status = self.params.get(owntracksd.STATUS_PARAM)
      self.assertTrue(status.startswith("config error"), status)
      self.assertNotIn(SECRET, status)
      self.write_config()

  def test_waits_for_the_clock(self):
    self.write_config()
    r = self.reporter()
    self.replay(r, self.rows[:80])  # GPS time is synthetic (2026-01-01), far from this machine's clock
    self.assertFalse(r.clock_ok(BASE + 40))
    self.assertIs(FakeLink.made[-1].wanted, False)
    self.assertTrue(self.params.get(owntracksd.STATUS_PARAM).startswith("waiting for the clock"))
    with mock.patch.object(owntracksd.time, "time", return_value=r.gps_unix_time(BASE + 40)):
      self.assertTrue(r.clock_ok(BASE + 40))

  def test_idle_when_parked_before_the_first_connection(self):
    # offroad with nothing queued the link isn't asked to connect, so it never leaves its starting state
    self.write_config()
    r = self.reporter()
    self.sm.feed(self.rows[0], BASE, started=False)
    r.step(BASE)
    self.assertIs(FakeLink.made[-1].wanted, False)
    self.assertEqual(self.params.get(owntracksd.STATUS_PARAM), "idle")
    # a real reason it couldn't connect stays visible while parked
    FakeLink.made[-1].state = "certificate error"
    r.step(BASE + 1)
    self.assertEqual(self.params.get(owntracksd.STATUS_PARAM), "certificate error")
    # driving, so the link is asked to connect, and the status says so
    FakeLink.made[-1].state = "connecting"
    self.sm.feed(self.rows[0], BASE + 2, started=True)
    r.step(BASE + 2)
    self.assertIs(FakeLink.made[-1].wanted, True)
    self.assertTrue(self.params.get(owntracksd.STATUS_PARAM).startswith("connecting"))

  def test_status_flags_unsafe_transport(self):
    self.write_config()
    path = os.path.join(self.dir, configuration.CONFIG_NAME)
    text = read_text(path).replace("enabled = true", "enabled = false").replace("port = 8883", "port = 1883")
    with open(path, "w") as f:
      f.write(text)
    r = self.reporter()
    self.sm.feed(self.rows[0], BASE)
    r.step(BASE)
    self.assertTrue(self.params.get(owntracksd.STATUS_PARAM).endswith("(unencrypted)"))


class TestProcessGating(OpenpilotTestCase):
  def test_runs_only_when_turned_on(self):
    params = Params()
    for started in (False, True):
      params.put_bool("OwnTracksEnabled", False, block=True)
      self.assertFalse(owntracks(started, params, None))
      params.put_bool("OwnTracksEnabled", True, block=True)
      self.assertTrue(owntracks(started, params, None))  # offroad too, where it sends what's still queued

  def test_network_mapping(self):
    self.assertEqual(owntracksd.network_conn("wifi"), "w")
    self.assertEqual(owntracksd.network_conn("cell4G"), "m")
    self.assertEqual(owntracksd.network_conn("cell5G"), "m")
    self.assertEqual(owntracksd.network_conn("none"), "o")
