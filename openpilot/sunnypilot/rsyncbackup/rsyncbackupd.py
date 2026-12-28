#!/usr/bin/env python3
"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

rsync backup. While the device is on the configured Wi-Fi network, it copies finished segments and the
boot and crash logs to a server over SSH. It copies only while the car is off, unless offroad_only is
false in the settings.

It never deletes anything on the server. It deletes on the device only with move turned on in the
settings, and then it removes finished drives once their copy is proven.

It runs while RsyncBackupEnabled is on. The settings live in /data/rsyncbackup/config.toml and never
in params, because params are saved in every drive's logs. The status is kept in two parts for the
same reason: RsyncBackupStatus has it in brief, and /data/rsyncbackup/status has the full text, which
can name the network and the server.

While the file copy_all exists in that folder, the exclude setting is ignored and everything is
copied. The backup removes the file once that is done, and whenever it starts, so the file can't
outlive a reboot.
"""
import contextlib
import itertools
import os
import shutil
import signal
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

from openpilot.sunnypilot.rsyncbackup.archive import BATCH_GROUPS, CONFIG_DIR, COPY_ALL_NAME, Arrival, Config, NotConfigured, Group, Snapshot, Transfer, \
                                                    ensure_files, load_config, movable, save_status, snapshot, start_transfer, stop_transfer

SCAN_INTERVAL = 5  # s, until the arrival is backed up
SCAN_INTERVAL_DONE = 30  # s, afterwards
RETRY_INTERVAL = 15  # s, after rsync fails
SET_ASIDE_RETRY = 600  # s, before a group the server didn't take is offered again
RSYNC_SOME_FILES_FAILED = 23  # rsync's exit code when the connection worked and some files couldn't be copied
AWAY_RESET = 60  # s off the network before a return counts as a new arrival
CONFIG_INTERVAL = 5  # s


class Backup:
  def __init__(self, root: Path):
    self.root = root
    self.arrival: Arrival | None = None
    self.process: Transfer | None = None
    self.batch: dict[str, Group] = {}
    self.batches: Iterator[dict[str, Group]] = iter(())
    self.set_aside: dict[str, Group] = {}  # groups the server didn't take, as they were then
    self.set_aside_error = ""
    self.set_aside_until = 0.
    self.verifying = False  # the run in progress compares the server's copies with the device's
    self.verified: dict[str, Group] = {}
    self.unverified = 0  # segments still to compare before they are removed
    self.caught_up = False  # the last check found nothing left to copy, to compare or to remove
    self.next_scan = 0.
    self.away_since: float | None = None
    self.phase = "idle"  # as published: idle, copying, finishing or paused
    self.status = "starting"  # the part before any colon is for the settings toggle and RsyncBackupStatus
    self.remaining = 0
    self.required_pending: set[str] = set()

  def cancel(self):
    stop_transfer(self.process)
    self.process = None
    self.verifying = False
    self.batches = iter(())

  def _set(self, phase: str, status: str):
    self.phase, self.status = phase, status

  def tick(self, cfg: Config, on_network: bool, now: float, onroad: bool = False):
    if onroad and cfg.offroad_only:
      # whatever was in progress starts over once the car is off
      self.cancel()
      self.arrival = None
      self.away_since = None
      self.caught_up = False
      self._set("idle", "waiting, the car is on")
      self.next_scan = 0.
      return
    if not on_network:
      if self.away_since is None:
        self.away_since = now
        self.cancel()
      if self.arrival is None or now - self.away_since >= AWAY_RESET:
        self.arrival = None
        self._set("idle", f"waiting for Wi-Fi: {cfg.wifi_network}")
      else:
        self._set("paused", "paused, Wi-Fi lost")
      self.next_scan = 0.
      return
    self.away_since = None

    if self.process is not None:
      code = self.process.poll()
      if code is None:
        return
      finished, self.process = self.process, None
      verifying, self.verifying = self.verifying, False
      error = finished.error()  # rsync's message is kept in the full status. The toggle shows the part before the colon
      finished.close()
      if code == RSYNC_SOME_FILES_FAILED and len(self.batch) > 1 and not verifying:
        # one file the server refuses mustn't hold up the rest, so copy this batch's groups one by one to find it
        self.batches = itertools.chain(({name: group} for name, group in self.batch.items()), self.batches)
      elif code == RSYNC_SOME_FILES_FAILED:
        # this group is set aside, with the reason, and offered again later
        self.set_aside.update(self.batch)
        self.set_aside_error = error
        self.set_aside_until = now + SET_ASIDE_RETRY
      elif code:
        self.batches = iter(())
        self._set("paused", f"paused, rsync error {code}: {error}" if error else f"paused, rsync error {code}")
        self.next_scan = now + RETRY_INTERVAL
        return
      else:
        assert self.arrival is not None
        self.arrival.record_success(self.batch)
        if verifying:
          self.verified.update(self.batch)
        self.required_pending.difference_update(self.batch)
        self.remaining = self.count_segments()
      self.next_scan = 0.  # check the finished pass at once, including the segment recording on arrival

    if now < self.next_scan:
      return
    try:
      batch = next(self.batches, None)
      if batch is None:
        self.caught_up = False
        current = snapshot(self.root, cfg.exclude)
        if not current and self.arrival is None:
          self._set("idle", "up to date")
          self.caught_up = True
          self.next_scan = now + SCAN_INTERVAL
          return
        if self.arrival is None:
          self.arrival = Arrival(current)
        self.required_pending = self.arrival.outstanding(current)
        self.remaining = self.count_segments()
        if not self.required_pending and not self.arrival.completed_at:
          self.arrival.completed_at = now
        # set aside for a while, and only as long as the group stays as it was
        self.set_aside = {} if now >= self.set_aside_until else {n: g for n, g in self.set_aside.items() if current.get(n) == g}
        self.batches = self.arrival.batches(current, self.set_aside)
        batch = next(self.batches, None)
        if batch is None:
          if self.set_aside:
            reason = f": {self.set_aside_error}" if self.set_aside_error else ""
            self._set("paused", f"paused, {len(self.set_aside)} not taken by the server{reason}")
          elif any(n not in current or current[n] is not None for n in self.required_pending):
            self._set("paused", "paused, files removed: deleted on the device before they were copied")
          elif self.required_pending:
            self._set("finishing", "finishing: waiting for the last segment to close")
          else:
            self._set("idle", "up to date")
          self.next_scan = now + (SCAN_INTERVAL_DONE if self.arrival.completed_at else SCAN_INTERVAL)
          # nothing left to copy. The move removes drives only while nothing is being left out
          batch = self.move(cfg, current) if cfg.move and not cfg.exclude else {}
          if not batch:
            self.caught_up = self.status == "up to date"
            return
          self.verifying = True
      self.batch = batch
      self.process = start_transfer(cfg, self.root, batch, CONFIG_DIR, verify=self.verifying)
      if self.verifying:
        self.status = f"checking copies, {self.unverified} left: before they are removed from the device"
      else:
        # the server is offered every segment and takes what it doesn't have yet
        self._set("copying", f"syncing, {self.remaining} left: segments of the arrival" if self.remaining else "syncing")
    except OSError:
      self.verifying = False
      self.batches = iter(())
      self._set("paused", "paused, rsync or file error: couldn't start rsync or read a file")
      self.next_scan = now + RETRY_INTERVAL

  def move(self, cfg: Config, current: Snapshot) -> dict[str, Group]:
    """Removes the segments whose copy is proven, and returns the next ones to verify"""
    assert self.arrival is not None
    proven = self.verified if cfg.move_verify else self.arrival.copied
    unproven: dict[str, Group] = {}
    for name in movable(current, cfg.move_keep_drives):
      group = current[name]
      if group is None or self.arrival.copied.get(name) != group or self.set_aside.get(name) == group:
        continue  # not yet copied in its current form, or not taken by the server
      if proven.get(name) == group:
        shutil.rmtree(self.root / name)
      else:
        unproven[name] = group
    self.unverified = len(unproven)
    return dict(itertools.islice(unproven.items(), BATCH_GROUPS))

  def count_segments(self) -> int:
    return sum(name.rpartition("--")[2].isdigit() for name in self.required_pending)


def main():
  from openpilot.cereal import messaging
  from openpilot.common.hardware.comma.hardware import wpa_supplicant_cmd
  from openpilot.common.hardware.hw import Paths
  from openpilot.common.params import Params

  stopping = threading.Event()
  for sig in (signal.SIGINT, signal.SIGTERM):
    signal.signal(sig, lambda *_: stopping.set())
  os.nice(10)
  root = Path(Paths.log_root())
  backup = Backup(root)
  try:
    ensure_files(CONFIG_DIR)
    (CONFIG_DIR / COPY_ALL_NAME).unlink(missing_ok=True)
  except OSError:
    pass  # reported by load_config below
  pm = messaging.PubMaster(["rsyncBackupState"])
  params = Params()
  cfg: Config | None = None
  copy_all = False  # the settings in use were read while the file was there
  config_error = "starting"
  last_status = None
  next_config = 0.
  try:
    while not stopping.is_set():
      now = time.monotonic()
      if now >= next_config:
        next_config = now + CONFIG_INTERVAL
        try:
          settings, config_error = load_config(CONFIG_DIR), ""
          copy_all = (CONFIG_DIR / COPY_ALL_NAME).exists()
          if copy_all:
            settings = replace(settings, exclude=())
        except NotConfigured as e:
          settings, config_error = None, f"not configured: {e}"
        except (OSError, ValueError) as e:  # tomllib's errors are ValueErrors
          settings, config_error = None, f"config error: {e}"
        if settings != cfg:
          backup.cancel()
          backup = Backup(root)
          cfg = settings
      if cfg is not None:
        try:
          wifi = wpa_supplicant_cmd("STATUS")
        except OSError:
          wifi = {}
        on_network = wifi.get("wpa_state") == "COMPLETED" and wifi.get("ssid") == cfg.wifi_network
        backup.tick(cfg, on_network, now, not params.get_bool("IsOffroad"))

      status = backup.status if cfg is not None else config_error
      if status != last_status:
        save_status(CONFIG_DIR, status)
        params.put("RsyncBackupStatus", status.partition(":")[0], block=True)  # written before the removal on exit, never after
        last_status = status
      if cfg is not None and copy_all and backup.caught_up:
        # everything was copied once, so the exclude setting applies again
        with contextlib.suppress(OSError):
          (CONFIG_DIR / COPY_ALL_NAME).unlink(missing_ok=True)
        copy_all = False
        next_config = 0.
      msg = messaging.new_message("rsyncBackupState", valid=cfg is not None)
      state = msg.rsyncBackupState
      if backup.arrival is not None:
        state.completedAt = backup.arrival.completed_at
        if not state.completedAt:
          state.phase = backup.phase
          state.remainingSegments = backup.remaining
      pm.send("rsyncBackupState", msg)
      stopping.wait(1.)
  finally:
    backup.cancel()
    params.remove("RsyncBackupStatus")
    save_status(CONFIG_DIR, None)


if __name__ == "__main__":
  main()
