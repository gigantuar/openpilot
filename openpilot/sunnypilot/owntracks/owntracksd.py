#!/usr/bin/env python3
"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

OwnTracks location reporting. While driving, it reports the car's position to an OwnTracks MQTT
broker as an ordinary OwnTracks device. It runs while OwnTracksEnabled is on, onroad and offroad.
Offroad it only sends reports still waiting from a dead zone.
"""
import os
import time

import openpilot.cereal.messaging as messaging
from openpilot.common.gps import get_gps_location_service
from openpilot.common.params import Params
from openpilot.common.realtime import Ratekeeper
from openpilot.common.swaglog import cloudlog
from openpilot.common.time_helpers import system_time_valid
from openpilot.selfdrive.modeld.helpers import chestnut_present
from openpilot.sunnypilot.models.helpers import get_active_bundle
from openpilot.sunnypilot.models.model_name import DEFAULT_BIG_MODEL, DEFAULT_MODEL
from openpilot.sunnypilot.owntracks import config as configuration
from openpilot.sunnypilot.owntracks import debug_log
from openpilot.sunnypilot.owntracks.debug_log import log
from openpilot.sunnypilot.owntracks.geoid import Geoid
from openpilot.sunnypilot.owntracks.catchup import Catchup
from openpilot.sunnypilot.owntracks.mqtt_link import Link, LinkState
from openpilot.sunnypilot.owntracks.report import CONN_MOBILE, CONN_OFFLINE, CONN_WIFI, Fix, Trigger, location_message
from openpilot.sunnypilot.owntracks.report_queue import Entry, ReportQueue
from openpilot.sunnypilot.owntracks.takeover import TakeoverDetector

RATE = 4  # Hz
CONFIG_CHECK_S = 2.0
FIX_MAX_AGE_S = 1.0  # gpsLocationSP is 20 Hz
RAW_MAX_AGE_S = 2.0  # the raw fix (time, accuracy, altitude) counts as current this long
CLOCK_TOLERANCE_S = 10.0  # the clock must agree with GPS time this closely before connecting
PARKED_FIX_MAX_AGE_S = 10.0  # without a current fix, a report of where the car stopped uses one up to this old
MODE_REPORT_MIN_S = 1.0  # a mode change is reported at least this long after the last report
PARKED_MIN_MOVE_M = 5.0  # an end-of-drive report is sent if the car moved at least this far since the last report
INFLIGHT = 20  # reports handed to the broker connection at once
REFUSED_RETRY_S = 60.0  # after the broker refuses a report, try again after this long, doubling...
REFUSED_RETRY_MAX_S = 600.0  # ...up to this

STATUS_PARAM = "OwnTracksStatus"


def network_conn(network_type: str) -> str:
  if network_type in ("wifi", "ethernet"):
    return CONN_WIFI
  if network_type.startswith("cell"):
    return CONN_MOBILE
  return CONN_OFFLINE


def model_name(params: Params) -> str:
  """The short name of the driving model in use."""
  chestnut = chestnut_present()
  bundle = get_active_bundle(params, chestnut=chestnut)
  if bundle is not None:
    return bundle.internalName or bundle.displayName
  return DEFAULT_BIG_MODEL if chestnut else DEFAULT_MODEL


class Reporter:
  def __init__(self, params: Params, sm: messaging.SubMaster, gps_service: str, config_dir: str = configuration.CONFIG_DIR,
               geoid: Geoid | None = None, link_factory=Link):
    self.params = params
    self.sm = sm
    self.gps_service = gps_service
    self.config_dir = config_dir
    self.geoid = geoid or Geoid()
    self.version = (params.get("GitCommit") or "")[:7]
    self._link_factory = link_factory

    self.cfg: configuration.Config | None = None
    self.config_error = ""
    self._config_stamp: tuple[float, int] | None = None
    self._next_config_check = 0.0

    self.queue: ReportQueue | None = None
    self.link: Link | None = None
    self._sent: dict[int, Entry] = {}  # message id -> report
    self._refused = False  # the broker refused a report, and hasn't taken one since
    self._retry_at = 0.0
    self._retry_wait = REFUSED_RETRY_S
    self.trigger: Trigger | None = None

    self.started = False
    self._last_fix: Fix | None = None
    self._last_fix_time = 0.0
    self._route_noted = False
    self._old_route = ""  # the last drive's name, which stays in CurrentRoute until the next drive has its own
    self._model = ""  # this drive's driving model
    self._gear = "unknown"
    self._modes: dict[str, bool] = {}  # as of the last report
    self._takeover = TakeoverDetector()
    self._gps_ref: tuple[float, float] | None = None  # (GPS Unix time, monotonic time) of the latest raw fix
    self._raw_time = 0.0
    self._status = None
    self.catchup = Catchup()

  # --- configuration

  def check_config(self, now: float) -> None:
    if now < self._next_config_check:
      return
    self._next_config_check = now + CONFIG_CHECK_S
    path = os.path.join(self.config_dir, configuration.CONFIG_NAME)
    if self._config_stamp is None or not os.path.exists(path):
      try:
        if configuration.ensure_files(self.config_dir):
          cloudlog.info("owntracks: created a default config file")
      except OSError:
        self._set_config(None, "config folder can't be written")
        return
    try:
      st = os.stat(path)
      stamp = (st.st_mtime, st.st_size)
    except OSError:
      stamp = None
    if stamp == self._config_stamp and self._config_stamp is not None:
      return
    self._config_stamp = stamp
    try:
      with open(path) as f:
        text = f.read()
    except OSError:
      text = ""
    debug_log.configure(self.config_dir, configuration.debug_wanted(text))
    try:
      self._set_config(configuration.load_config(self.config_dir), "")
    except configuration.NotConfigured:
      self._set_config(None, f"not configured: edit {path}")
    except configuration.ConfigError as e:
      self._set_config(None, f"config error: {e}")

  def _set_config(self, cfg: configuration.Config | None, error: str) -> None:
    if cfg == self.cfg and error == self.config_error:
      return
    if self.link is not None:
      self.link.stop()
      self.link = None
    self._sent.clear()
    self.catchup = Catchup()
    self._refused, self._retry_at, self._retry_wait = False, 0.0, REFUSED_RETRY_S
    self.cfg, self.config_error = cfg, error
    if cfg is None:
      log.info("no usable config: %s", error)
      return
    log.info("config loaded: %s:%d, MQTT %s, %s, qos %d, retain %s, topic %s, every %g m or %g s, queue up to %g MB",
             cfg.host, cfg.port, cfg.mqtt_version, "insecure TLS" if cfg.insecure else "TLS" if cfg.tls else "no TLS",
             cfg.qos, cfg.retain, configuration.publish_topic(cfg), cfg.displacement_m, cfg.interval_s, cfg.queue_max_mb)
    max_bytes = int(cfg.queue_max_mb * 1024 * 1024)
    if self.queue is None:
      self.queue = ReportQueue(os.path.join(self.config_dir, "queue"), max_bytes)
    else:
      self.queue.max_bytes = max_bytes
      self.queue.requeue_inflight()
    if self.queue.pending():
      self.catchup.mark_buffered()
    self.trigger = Trigger(cfg.displacement_m, cfg.interval_s)
    try:
      self.link = self._link_factory(cfg)
    except (OSError, ValueError):  # ssl.SSLError is an OSError
      self.cfg, self.config_error = None, "config error: a TLS file (ca_file, client_cert, client_key) can't be loaded"
      return
    self.link.start()
    cloudlog.info("owntracks: config loaded")

  # --- position

  def _update_gps(self, now: float) -> None:
    sm = self.sm
    if sm.updated[self.gps_service]:
      raw = sm[self.gps_service]
      if raw.hasFix and raw.unixTimestampMillis > 0:
        t = sm.logMonoTime[self.gps_service] * 1e-9
        self._gps_ref = (raw.unixTimestampMillis / 1000.0 + (now - t), now)
        self._raw_time = t

  def gps_unix_time(self, now: float) -> float | None:
    if self._gps_ref is None:
      return None
    unix, mono = self._gps_ref
    return unix + (now - mono)

  def current_fix(self, now: float) -> Fix | None:
    sm = self.sm
    if sm.recv_frame["gpsLocationSP"] == 0 or now - sm.logMonoTime["gpsLocationSP"] * 1e-9 > FIX_MAX_AGE_S:
      return None
    sp = sm["gpsLocationSP"]
    gps_time = self.gps_unix_time(now)
    if not sp.hasFix or gps_time is None:
      return None
    raw = sm[self.gps_service]
    raw_current = raw.hasFix and now - self._raw_time < RAW_MAX_AGE_S
    alt = vac = None
    if raw_current and self.cfg is not None and self.cfg.altitude:
      alt = self.geoid.sea_level_altitude(sp.latitude, sp.longitude, raw.altitude)
      vac = raw.verticalAccuracy
    acc = raw.horizontalAccuracy if raw_current and raw.horizontalAccuracy > 0 else sp.horizontalAccuracy
    return Fix(lat=sp.latitude, lon=sp.longitude, tst=int(gps_time), speed=sp.speed, bearing=sp.bearingDeg, acc=acc, alt=alt, vac=vac)

  def extras(self) -> dict:
    assert self.cfg is not None
    sm, out = self.sm, {}
    for name in self.cfg.extras:
      if name == "op_steer" and sm.recv_frame["carControl"]:
        out[name] = bool(sm["carControl"].latActive)
      elif name == "op_mads" and sm.recv_frame["selfdriveStateSP"]:
        out[name] = str(sm["selfdriveStateSP"].mads.state)
      elif name == "op_acc" and sm.recv_frame["carState"]:
        out[name] = bool(sm["carState"].cruiseState.enabled)
      elif name == "op_set" and sm.recv_frame["carState"]:
        cruise = sm["carState"].cruiseState
        out[name] = round((cruise.speedCluster or cruise.speed) * 3.6)
      elif name == "op_gear" and sm.recv_frame["carState"]:
        out[name] = str(sm["carState"].gearShifter)
      elif name == "op_driveid" and (drive_id := self.drive_id()):
        out[name] = drive_id
      elif name == "op_model":
        self._model = self._model or model_name(self.params)
        out[name] = self._model
      elif name == "op_ver" and self.version:
        out[name] = self.version
    return out

  def drive_id(self) -> str:
    route = self.params.get("CurrentRoute") or ""
    return route if route != self._old_route else ""

  # --- what gets a report of its own, if its field is in extras

  def modes(self) -> dict[str, bool]:
    """What's on. MADS stays on while the driver steers along, which happens many times a minute."""
    assert self.cfg is not None
    sm, out = self.sm, {}
    if "op_steer" in self.cfg.extras and sm.recv_frame["carControl"]:
      out["op_steer"] = bool(sm["carControl"].latActive)
    if "op_mads" in self.cfg.extras and sm.recv_frame["selfdriveStateSP"]:
      out["op_mads"] = str(sm["selfdriveStateSP"].mads.state) != "disabled"
    if "op_acc" in self.cfg.extras and sm.recv_frame["carState"]:
      out["op_acc"] = bool(sm["carState"].cruiseState.enabled)
    return out

  def _mode_changed(self) -> bool:
    return any(self._modes.get(name, on) != on for name, on in self.modes().items())

  def _park_shift(self) -> str | None:
    """'park' when the car is shifted into Park, 'out of park' when it is shifted out, else None."""
    assert self.cfg is not None
    gear = str(self.sm["carState"].gearShifter) if self.sm.recv_frame["carState"] else "unknown"
    if gear in ("unknown", self._gear):
      return None
    before, self._gear = self._gear, gear
    if before == "unknown" or "op_gear" not in self.cfg.extras:
      return None
    return "park" if gear == "park" else "out of park" if before == "park" else None

  def _took_over(self, now: float) -> bool:
    assert self.cfg is not None
    sm = self.sm
    if "op_limit" not in self.cfg.extras or not (sm.recv_frame["carState"] and sm.recv_frame["carControl"]):
      return False
    cs, cc = sm["carState"], sm["carControl"]
    return self._takeover.update(now, cc.latActive, cc.actuators.torque, cc.actuators.curvature, cs.vEgo, cs.steeringPressed, cs.steeringTorque)

  def conn(self) -> str:
    return network_conn(str(self.sm["deviceState"].networkType)) if self.sm.recv_frame["deviceState"] else CONN_OFFLINE

  def _enqueue(self, fix: Fix, why: str, now: float) -> None:
    assert self.cfg is not None and self.queue is not None and self.trigger is not None
    extras = self.extras()
    if why == "takeover":
      extras["op_limit"] = "takeover"
    report = location_message(fix, self.cfg.tid, self.conn(), why == "timer", extras)
    self.queue.append(report)
    self.trigger.reported(now, fix.lat, fix.lon)
    self._modes = self.modes()
    log.info("report (%s), %d queued: %s", why, self.queue.pending(), report)

  def update_reports(self, now: float) -> None:
    started = bool(self.sm["deviceState"].started) if self.sm.recv_frame["deviceState"] else False
    if self.cfg is None or self.trigger is None:
      self.started = started
      return
    if started != self.started:
      log.info("onroad" if started else "offroad")
    if started and not self.started:
      self.trigger.reset()
      self._last_fix = None
      self._model, self._gear = "", "unknown"
      self._takeover.reset()
    if not started and self.started and self._last_fix is not None and now - self._last_fix_time < PARKED_FIX_MAX_AGE_S:
      # end of the drive: report where the car stopped
      if self.trigger.moved_since_report(self._last_fix.lat, self._last_fix.lon, PARKED_MIN_MOVE_M):
        self._enqueue(self._last_fix, "end of drive", now)
    self.started = started
    if not started:
      return
    shift, took_over = self._park_shift(), self._took_over(now)
    fix = self.current_fix(now)
    if fix is None:
      if shift == "park" and self._last_fix is not None and now - self._last_fix_time < PARKED_FIX_MAX_AGE_S:
        self._enqueue(self._last_fix, "park", now)
      return
    self._last_fix, self._last_fix_time = fix, now
    why = self.trigger.check(now, fix.lat, fix.lon)
    if shift is not None:
      # reported at once. Turning the car off can cut the device's power, so Park may be the drive's
      # last report
      why = shift
    elif took_over:
      why = "takeover"
    elif why is None and self._mode_changed() and self.trigger.since_report(now) >= MODE_REPORT_MIN_S:
      why = "mode"
    if why is not None:
      self._enqueue(fix, why, now)

  # --- sending

  def clock_ok(self, now: float) -> bool:
    if not system_time_valid():
      return False
    gps_time = self.gps_unix_time(now)
    return gps_time is None or abs(time.time() - gps_time) < CLOCK_TOLERANCE_S  # noqa: TID251  wall clock against GPS time

  def pump(self, now: float) -> None:
    link, queue, cfg = self.link, self.queue, self.cfg
    if link is None or queue is None or cfg is None:
      return
    pending = queue.pending()
    if pending and not link.connected and (self.conn() == CONN_OFFLINE or link.state != LinkState.CONNECTING or pending > 1):
      # A single live fix can briefly wait for the initial connection on a healthy network.
      self.catchup.mark_buffered()
    confirmed = False
    while link.confirmed:
      mid = link.confirmed.popleft()
      entry = self._sent.pop(mid, None)
      if entry is not None:
        queue.confirm(entry)
        confirmed = True
        log.debug("confirmed message %d, %d queued", mid, queue.pending())
        self._refused, self._retry_wait = False, REFUSED_RETRY_S
    if link.refused:
      # The broker said no (for example, the user may not publish to the topic). Keep the report and
      # those after it, and try again later, one report at a time, until one is taken or the config changes.
      while link.refused:
        log.info("broker refused message %d: %s", *link.refused.popleft())
      queue.requeue_inflight()
      self._sent.clear()
      self._refused = True
      self.catchup.mark_buffered()
      self._retry_at = now + self._retry_wait
      log.info("sending paused for %g s, %d queued", self._retry_wait, queue.pending())
      self._retry_wait = min(self._retry_wait * 2, REFUSED_RETRY_MAX_S)
    self.catchup.update(queue.pending(), confirmed, link.connected and not self._refused, now)
    link.want(self.clock_ok(now) and (self.started or queue.pending() > 0))
    if not link.connected or (self._refused and now < self._retry_at):
      return
    topic = configuration.publish_topic(cfg)
    for entry in queue.next_unsent((1 if self._refused else INFLIGHT) - len(self._sent)):
      mid = link.publish(topic, entry.payload)
      if mid is None:
        # the link didn't take it, so send everything not yet confirmed again, from the first
        # unconfirmed report
        log.info("connection didn't take the report; will send again from the first unconfirmed one")
        self.catchup.mark_buffered()
        queue.requeue_inflight()
        self._sent.clear()
        break
      self._sent[mid] = entry
      log.debug("published message %d to %s: %s", mid, topic, entry.payload)

  # --- status

  def status(self, now: float) -> str:
    if self.cfg is None:
      return self.config_error or "starting"
    assert self.link is not None and self.queue is not None
    pending = self.queue.pending()
    if not self.clock_ok(now):
      text = "waiting for the clock"
    elif self.link.connected:
      text = "connected" if pending == 0 else f"sending, {pending} queued"
    elif not (self.started or pending) and self.link.state in (LinkState.CONNECTING, LinkState.CONNECTED, LinkState.OFFLINE):
      # the link is not asked to connect while parked with nothing to send. It keeps its last state,
      # which is "connecting" until the first connection, so it says nothing here. Errors still show below.
      text = "idle"
    elif self.link.state == LinkState.CONNECTING:
      text = "connecting"
    else:
      text = self.link.state
    if pending and not self.link.connected and text != "waiting for the clock":
      text += f", {pending} queued"
    if self.started and self._last_fix is None:
      text += ", waiting for GPS"
    if self._refused:
      text += ", broker refused reports"
    if self.queue.dropped:
      text += f", {self.queue.dropped} dropped (queue full)"
    if not self.cfg.tls:
      text += " (unencrypted)"
    elif self.cfg.insecure:
      text += " (insecure TLS)"
    return text

  def write_status(self, now: float) -> None:
    text = self.status(now)
    if text != self._status:
      self.params.put(STATUS_PARAM, text, block=True)
      self._status = text
      log.info("status: %s", text)

  def step(self, now: float) -> None:
    self.check_config(now)
    self._update_gps(now)
    self.update_reports(now)
    if self.started:
      self._route_noted = False
    elif not self._route_noted and self.sm.recv_frame["deviceState"]:
      self._old_route, self._route_noted = self.params.get("CurrentRoute") or "", True
    self.pump(now)
    self.write_status(now)

  def close(self) -> None:
    if self.link is not None:
      self.link.stop()
      self.link = None
    self.params.put(STATUS_PARAM, "off", block=True)
    log.info("stopped")


def main():
  params = Params()
  gps_service = get_gps_location_service(params)
  sm = messaging.SubMaster(["deviceState", "gpsLocationSP", gps_service, "carState", "carControl", "selfdriveStateSP"])
  reporter = Reporter(params, sm, gps_service)
  pm = messaging.PubMaster(["ownTracksCatchup"])
  rk = Ratekeeper(RATE, print_delay_threshold=None)
  try:
    while True:
      sm.update(0)
      reporter.step(time.monotonic())
      msg = messaging.new_message("ownTracksCatchup", valid=reporter.cfg is not None)
      state = msg.ownTracksCatchup
      state.remaining = reporter.queue.pending() if reporter.catchup.syncing and reporter.queue is not None else 0
      state.completedAt = reporter.catchup.completed_at
      state.acknowledged = reporter.cfg is not None and reporter.cfg.qos > 0
      pm.send("ownTracksCatchup", msg)
      rk.keep_time()
  finally:
    reporter.close()


if __name__ == "__main__":
  main()
