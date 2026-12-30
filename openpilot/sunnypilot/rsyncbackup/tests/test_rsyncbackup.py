"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import inspect
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot.rsyncbackup import archive, rsyncbackupd
from openpilot.sunnypilot.rsyncbackup.archive import BATCH_GROUPS, COPY_ALL_NAME, DEFAULT_CONFIG, Config, NotConfigured, Snapshot, ensure_files, load_config, \
                                                  movable, snapshot, start_transfer, transfer_command
from openpilot.sunnypilot.rsyncbackup.notice import BackupNotice
from openpilot.sunnypilot.rsyncbackup.rsyncbackupd import Backup


class BackupTest(unittest.TestCase):
  def setUp(self):
    directory = tempfile.TemporaryDirectory()
    self.addCleanup(directory.cleanup)
    self.base = Path(directory.name)
    self.root = self.base / "realdata"
    self.root.mkdir()
    self.cfg = Config("MyNetwork", "user@server:/backups", "/keys/id", "/keys/hosts", 22)
    self.backup = Backup(self.root)
    self.worker = Mock()
    self.worker.poll.return_value = 0
    self.worker.error.return_value = ""
    self.start = self.enterContext(patch("openpilot.sunnypilot.rsyncbackup.rsyncbackupd.start_transfer", return_value=self.worker))

  def segment(self, number, locked=False):
    path = self.root / f"00000001--0123456789--{number}"
    path.mkdir()
    (path / "rlog.zst").write_bytes(b"log")
    if locked:
      (path / "fcamera.hevc.lock").touch()
    return path

  def sent(self) -> set[str]:
    return {name.rpartition("--")[2] for name in self.start.call_args.args[2]}

  def completed_at(self) -> float:
    arrival = self.backup.arrival
    assert arrival is not None
    return arrival.completed_at

  def tick(self, now, on_network=True):
    self.backup.tick(self.cfg, on_network, now)


class TestBackup(BackupTest):
  def test_arrival_then_later_segments(self):
    self.segment(0)
    recording = self.segment(1, locked=True)
    self.tick(1)
    self.assertEqual(self.sent(), {"0"})
    self.assertEqual(self.backup.status, "syncing, 2 left: segments of the arrival")  # including the one being copied now
    self.tick(2)
    self.assertEqual((self.backup.phase, self.backup.remaining), ("finishing", 1))
    self.assertEqual(self.backup.status, "finishing: waiting for the last segment to close")
    self.assertFalse(self.backup.caught_up)
    (recording / "fcamera.hevc.lock").unlink()
    later = self.segment(2, locked=True)
    self.tick(7)
    self.assertEqual(self.sent(), {"1"})
    self.assertEqual(self.backup.status, "syncing, 1 left: segments of the arrival")
    self.tick(8)
    self.assertEqual(self.completed_at(), 8)
    self.assertEqual(self.backup.status, "up to date")
    self.assertTrue(self.backup.caught_up)
    (later / "fcamera.hevc.lock").unlink()
    self.tick(40)
    self.assertEqual(self.sent(), {"2"})
    self.assertEqual((self.backup.phase, self.backup.status, self.backup.caught_up), ("copying", "syncing", False))
    self.tick(41)
    self.assertEqual(self.completed_at(), 8)  # announced once per arrival
    self.assertTrue(self.backup.caught_up)

  def test_caught_up_with_nothing_on_the_device(self):
    self.tick(1)
    self.assertEqual((self.backup.status, self.backup.caught_up), ("up to date", True))

  def test_not_caught_up_while_the_server_has_not_taken_everything(self):
    self.segment(0)
    self.worker.poll.return_value = 23
    self.tick(1)
    self.tick(2)
    self.assertEqual(self.backup.status, "paused, 1 not taken by the server")
    self.assertFalse(self.backup.caught_up)

  def test_failed_transfer_retries_and_never_completes_early(self):
    self.segment(1)
    self.tick(1)
    self.worker.poll.return_value = 255
    self.tick(2)
    self.assertEqual(self.completed_at(), 0)
    self.assertEqual((self.backup.phase, self.backup.status), ("paused", "paused, rsync error 255"))
    self.worker.close.assert_called()
    self.tick(10)
    self.assertEqual(self.start.call_count, 1)  # waits before trying again
    self.worker.poll.return_value = 0
    self.tick(17)
    self.tick(18)
    self.assertEqual(self.completed_at(), 18)

  def test_a_file_the_server_refuses_does_not_hold_up_the_rest(self):
    for number in range(3):
      self.segment(number)
    refused = {"1"}  # the server can't write a file of segment 1
    runs = []

    def start(cfg, root, batch, directory, verify=False):
      numbers = {name.rpartition("--")[2] for name in batch}
      runs.append(numbers)
      worker = Mock()
      worker.poll.return_value = 23 if numbers & refused else 0
      worker.error.return_value = "rsync: mkstemp failed: Permission denied (13)" if numbers & refused else ""
      return worker
    self.start.side_effect = start

    for now in range(1, 6):
      self.tick(now)
    # the batch failed as a whole, so its segments were copied one by one, and only the refused one is left out
    self.assertEqual(runs, [{"0", "1", "2"}, {"0"}, {"1"}, {"2"}])
    self.assertEqual((self.backup.phase, self.backup.status),
                     ("paused", "paused, 1 not taken by the server: rsync: mkstemp failed: Permission denied (13)"))
    self.assertEqual(self.completed_at(), 0)

    # later recordings are still copied, and the refused segment isn't offered again at every pass
    self.segment(3)
    for now in range(10, 100, 5):
      self.tick(now)
    self.assertEqual(runs[4:], [{"3"}])
    self.assertEqual(self.backup.status, "paused, 1 not taken by the server: rsync: mkstemp failed: Permission denied (13)")

    # it is offered again ten minutes later, and once the server takes it the arrival is complete
    refused.clear()
    self.tick(4 + rsyncbackupd.SET_ASIDE_RETRY)
    self.assertEqual(runs[5:], [{"1"}])
    self.tick(5 + rsyncbackupd.SET_ASIDE_RETRY)
    self.assertEqual(self.completed_at(), 5 + rsyncbackupd.SET_ASIDE_RETRY)
    self.assertEqual(self.backup.status, "up to date")

  def test_a_refused_segment_that_changes_or_goes_is_no_longer_set_aside(self):
    kept, removed = self.segment(0), self.segment(1)
    self.worker.poll.return_value = 23
    for now in range(1, 5):
      self.tick(now)
    self.assertEqual(self.backup.status, "paused, 2 not taken by the server")
    self.worker.poll.return_value = 0
    shutil.rmtree(removed)
    (kept / "qlog.zst").write_bytes(b"more")
    self.tick(10)
    self.assertEqual(self.sent(), {"0"})  # offered again at once, as it isn't the same any more
    self.tick(11)
    self.assertEqual(self.backup.status, "paused, files removed: deleted on the device before they were copied")

  def test_segment_removed_before_copying_prevents_completion(self):
    recording = self.segment(1, locked=True)
    self.tick(1)
    shutil.rmtree(recording)
    self.tick(6)
    self.assertEqual(self.backup.status, "paused, files removed: deleted on the device before they were copied")
    self.assertEqual(self.completed_at(), 0)

  def test_file_removed_during_a_failed_pass(self):
    folder = self.root / "boot"
    folder.mkdir()
    lost = folder / "older.zst"
    lost.touch()
    (folder / "newer.zst").touch()
    self.tick(1)
    lost.unlink()
    self.worker.poll.return_value = 24
    self.tick(2)
    self.worker.poll.return_value = 0
    self.tick(17)
    self.tick(18)
    self.assertEqual(self.backup.status, "paused, files removed: deleted on the device before they were copied")
    self.assertEqual(self.completed_at(), 0)

  def test_leaving_the_network_stops_and_keeps_the_arrival_for_a_minute(self):
    self.segment(1)
    self.tick(1, on_network=False)
    self.start.assert_not_called()
    self.assertEqual(self.backup.status, "waiting for Wi-Fi: MyNetwork")
    self.tick(2)
    with patch("openpilot.sunnypilot.rsyncbackup.rsyncbackupd.stop_transfer") as stop:
      self.tick(3, on_network=False)
      stop.assert_called_once_with(self.worker)
    self.assertEqual((self.backup.phase, self.backup.status), ("paused", "paused, Wi-Fi lost"))
    self.segment(2, locked=True)  # recorded after arrival, so not part of it
    self.tick(8)
    self.tick(9)
    self.assertEqual(self.completed_at(), 9)
    self.tick(10, on_network=False)
    self.tick(71, on_network=False)
    self.assertIsNone(self.backup.arrival)

  def test_only_while_the_car_is_off(self):
    self.assertTrue(self.cfg.offroad_only)
    self.segment(1)
    self.backup.tick(self.cfg, True, 1, True)
    self.start.assert_not_called()
    self.assertEqual((self.backup.phase, self.backup.status), ("idle", "waiting, the car is on"))
    self.tick(2)
    self.assertEqual(self.sent(), {"1"})
    # the car is started during the copy, so the copy stops, and starts over once the car is off again
    self.worker.poll.return_value = None
    with patch("openpilot.sunnypilot.rsyncbackup.rsyncbackupd.stop_transfer") as stop:
      self.backup.tick(self.cfg, True, 3, True)
      stop.assert_called_once_with(self.worker)
    self.assertEqual((self.backup.phase, self.backup.status, self.backup.arrival), ("idle", "waiting, the car is on", None))
    self.worker.poll.return_value = 0
    self.tick(4)
    self.tick(5)
    self.assertEqual((self.start.call_count, self.backup.status, self.completed_at()), (2, "up to date", 5))
    # nothing is looked at during a drive, and nothing counts as done
    self.segment(2)
    self.backup.tick(self.cfg, True, 40, True)
    self.assertEqual((self.start.call_count, self.backup.caught_up), (2, False))

  def test_while_the_car_is_on_too_when_set_so(self):
    self.cfg = replace(self.cfg, offroad_only=False)
    self.segment(1)
    self.backup.tick(self.cfg, True, 1, True)
    self.assertEqual(self.sent(), {"1"})
    self.backup.tick(self.cfg, True, 2, True)
    self.assertEqual(self.backup.status, "up to date")

  def test_rsync_message_in_the_status(self):
    self.segment(1)
    self.tick(1)
    self.worker.poll.return_value = 12
    self.worker.error.return_value = "rrsync error: option -s has been disabled on this server."
    self.tick(2)
    self.assertEqual(self.backup.status, "paused, rsync error 12: rrsync error: option -s has been disabled on this server.")

  def test_rsync_missing(self):
    self.segment(1)
    self.start.side_effect = FileNotFoundError
    self.tick(1)
    self.assertEqual(self.backup.status, "paused, rsync or file error: couldn't start rsync or read a file")

  def files_sent(self) -> set[str]:
    return {name for group in self.start.call_args.args[2].values() for name, *_ in group}

  def test_excluded_files_and_folders_are_not_sent(self):
    self.cfg = Config("MyNetwork", "user@server:/backups", "/keys/id", "/keys/hosts", 22, ("*.hevc", "qcamera.ts", "crash"))
    segment = self.segment(0)
    for name in ("fcamera.hevc", "ecamera.hevc", "qcamera.ts", "qlog.zst"):
      (segment / name).write_bytes(b"x")
    for folder in ("boot", "crash"):
      (self.root / folder).mkdir()
      (self.root / folder / "log.zst").write_bytes(b"x")
    self.tick(1)
    self.assertEqual(self.files_sent(), {segment.name, f"{segment.name}/rlog.zst", f"{segment.name}/qlog.zst", "boot", "boot/log.zst"})
    self.tick(2)
    self.assertEqual(self.completed_at(), 2)  # complete without the excluded files

  def test_a_lock_counts_whatever_its_name(self):
    self.cfg = Config("MyNetwork", "user@server:/backups", "/keys/id", "/keys/hosts", 22, ("fcamera.hevc*",))
    recording = self.segment(0, locked=True)  # its lock is fcamera.hevc.lock
    self.tick(1)
    self.start.assert_not_called()
    self.assertEqual(self.backup.status, "finishing: waiting for the last segment to close")
    (recording / "fcamera.hevc.lock").unlink()
    (recording / "fcamera.hevc").write_bytes(b"x")
    self.tick(6)
    self.assertEqual(self.files_sent(), {recording.name, f"{recording.name}/rlog.zst"})


class TestMove(BackupTest):
  """Finished drives leave the device once their copy on the server is proven"""

  def setUp(self):
    super().setUp()
    self.cfg = replace(self.cfg, move=True, move_keep_drives=0)
    self.runs: list[tuple[list[str], bool]] = []  # the segments of each rsync run, as drive.segment, and whether it verified
    self.codes: dict[bool, int] = {}              # rsync's exit code for a verifying run and for a copy

    def start(cfg, root, batch, directory, verify=False):
      self.runs.append((sorted(self.short(name) for name in batch), verify))
      worker = Mock()
      worker.poll.return_value = self.codes.get(verify, 0)
      worker.error.return_value = ""
      return worker
    self.start.side_effect = start

  @staticmethod
  def short(name: str) -> str:
    drive, _, number = name.rpartition("--")
    return f"{int(drive[:8])}.{number}" if number.isdigit() else name

  def drive(self, drive, segments=2, locked=False):
    paths = []
    for number in range(segments):
      paths.append(self.root / f"{drive:08d}--0123456789--{number}")
      paths[-1].mkdir()
      (paths[-1] / "rlog.zst").write_bytes(b"log")
    if locked:
      (paths[-1] / "rlog.zst.lock").touch()
    return paths

  def on_device(self) -> list[str]:
    return sorted(self.short(path.name) for path in self.root.iterdir())

  def test_segments_that_may_leave(self):
    names = ["boot", "crash", "00000002--aa--0", "00000002--aa--1", "00000003--bb--0", "0000000a--cc--0", "notes--x", "--7"]
    now: Snapshot = dict.fromkeys(names, ())
    self.assertEqual(movable(now, 0), ["00000002--aa--0", "00000002--aa--1", "00000003--bb--0"])
    self.assertEqual(movable(now, 1), ["00000002--aa--0", "00000002--aa--1"])
    self.assertEqual(movable(now, 2), [])
    self.assertEqual(movable(now, 10), [])
    self.assertEqual(movable({**now, "00000002--aa--1": None}, 0), ["00000003--bb--0"])  # a drive being recorded stays whole
    self.assertEqual(movable({"boot": (), "crash": ()}, 0), [])

  def test_off_unless_turned_on(self):
    self.cfg = replace(self.cfg, move=False)
    for drive in (1, 2, 3):
      self.drive(drive)
    for now in (1, 2, 40, 41):
      self.tick(now)
    self.assertEqual(self.runs, [(["1.0", "1.1", "2.0", "2.1", "3.0", "3.1"], False)])
    self.assertEqual(self.on_device(), ["1.0", "1.1", "2.0", "2.1", "3.0", "3.1"])
    self.assertFalse(Config("MyNetwork", "user@server:/backups", "/keys/id", "/keys/hosts", 22).move)

  def test_copied_then_verified_then_removed(self):
    (self.root / "boot").mkdir()
    (self.root / "boot" / "log.zst").write_bytes(b"x")
    for drive in (1, 2, 3):
      self.drive(drive)
    self.tick(1)
    self.assertEqual(self.runs, [(["1.0", "1.1", "2.0", "2.1", "3.0", "3.1", "boot"], False)])
    self.tick(2)
    # the arrival is backed up with the copy. The server then reads back what is to leave the device
    self.assertEqual(self.completed_at(), 2)
    self.assertEqual(self.runs[1:], [(["1.0", "1.1", "2.0", "2.1"], True)])
    self.assertEqual((self.backup.phase, self.backup.status), ("idle", "checking copies, 4 left: before they are removed from the device"))
    self.assertFalse(self.backup.caught_up)  # not before the removal
    self.assertEqual(len(self.on_device()), 7)
    self.tick(3)
    # the newest drive stays, and so do the boot logs
    self.assertEqual(self.on_device(), ["3.0", "3.1", "boot"])
    self.assertEqual((self.backup.phase, self.backup.status), ("idle", "up to date"))
    self.assertTrue(self.backup.caught_up)
    for now in (40, 41, 80):
      self.tick(now)
    self.assertEqual(len(self.runs), 2)
    self.assertEqual(self.backup.status, "up to date")

  def test_drives_kept_before_the_newest(self):
    for keep, staying in ((1, ["3.0", "3.1", "4.0", "4.1"]), (2, ["2.0", "2.1", "3.0", "3.1", "4.0", "4.1"]), (10, None)):
      for path in self.root.iterdir():
        shutil.rmtree(path)
      self.backup = Backup(self.root)
      self.cfg = replace(self.cfg, move_keep_drives=keep)
      for drive in (1, 2, 3, 4):
        self.drive(drive)
      for now in (1, 2, 3):
        self.tick(now)
      self.assertEqual(self.on_device(), staying or ["1.0", "1.1", "2.0", "2.1", "3.0", "3.1", "4.0", "4.1"], keep)
    self.assertEqual(Config("MyNetwork", "user@server:/backups", "/keys/id", "/keys/hosts", 22).move_keep_drives, 10)

  def test_a_drive_being_recorded_stays_whole(self):
    self.drive(1, locked=True)  # as left by a recording that is still going on
    self.drive(2)
    recording = self.drive(3, segments=3, locked=True)
    for now in (1, 2, 3):
      self.tick(now)
    self.assertEqual(self.runs, [(["1.0", "2.0", "2.1", "3.0", "3.1"], False), (["2.0", "2.1"], True)])
    self.assertEqual(self.on_device(), ["1.0", "1.1", "3.0", "3.1", "3.2"])
    self.assertEqual(self.backup.status, "finishing: waiting for the last segment to close")
    # once it has ended it is the newest drive, and stays
    (recording[-1] / "rlog.zst.lock").unlink()
    for now in (8, 9, 10):
      self.tick(now)
    self.assertEqual(self.on_device(), ["1.0", "1.1", "3.0", "3.1", "3.2"])

  def test_without_the_second_pass(self):
    self.cfg = replace(self.cfg, move_verify=False)
    for drive in (1, 2):
      self.drive(drive)
    self.tick(1)
    self.assertEqual(len(self.on_device()), 4)
    self.tick(2)
    self.assertEqual(self.runs, [(["1.0", "1.1", "2.0", "2.1"], False)])
    self.assertEqual(self.on_device(), ["2.0", "2.1"])
    self.assertEqual(self.backup.status, "up to date")
    self.assertTrue(Config("MyNetwork", "user@server:/backups", "/keys/id", "/keys/hosts", 22).move_verify)

  def test_nothing_removed_before_it_is_copied(self):
    self.cfg = replace(self.cfg, move_verify=False)
    for drive in (1, 2):
      self.drive(drive)
    self.codes[False] = 255
    for now in (1, 2, 17, 18):
      self.tick(now)
    self.assertEqual(len(self.on_device()), 4)
    self.assertEqual(self.backup.status, "paused, rsync error 255")

  def test_a_copy_the_server_cannot_confirm_stays_on_the_device(self):
    for drive in (1, 2):
      self.drive(drive)
    self.codes[True] = 23
    for now in (1, 2, 3, 8, 13):
      self.tick(now)
    self.assertEqual(len(self.on_device()), 4)
    self.assertEqual(self.runs[1:], [(["1.0", "1.1"], True)])  # not tried over and over
    self.assertEqual(self.backup.status, "paused, 2 not taken by the server")
    self.codes[True] = 0
    self.tick(4 + rsyncbackupd.SET_ASIDE_RETRY)
    self.assertEqual(self.runs[2:], [(["1.0", "1.1"], True)])
    self.tick(5 + rsyncbackupd.SET_ASIDE_RETRY)
    self.assertEqual(self.on_device(), ["2.0", "2.1"])

  def test_a_second_pass_that_fails_removes_nothing(self):
    for drive in (1, 2):
      self.drive(drive)
    self.codes[True] = 12
    for now in (1, 2, 3):
      self.tick(now)
    self.assertEqual(len(self.on_device()), 4)
    self.assertEqual(self.backup.status, "paused, rsync error 12")
    self.codes[True] = 0
    for now in (20, 21, 22):
      self.tick(now)
    self.assertEqual(self.on_device(), ["2.0", "2.1"])

  def test_a_segment_that_changed_since_it_was_verified_is_copied_again_first(self):
    changed = self.drive(1)[0]
    self.drive(2)
    self.tick(1)
    self.tick(2)
    (changed / "qlog.zst").write_bytes(b"more")
    self.tick(3)
    self.assertEqual(self.runs[2:], [(["1.0"], False)])
    self.tick(4)
    self.assertEqual(self.on_device(), ["1.0", "2.0", "2.1"])  # the other one was verified as it still is
    self.assertEqual(self.runs[3:], [(["1.0"], True)])
    self.tick(5)
    self.assertEqual(self.on_device(), ["2.0", "2.1"])

  def test_only_while_nothing_is_left_out(self):
    self.cfg = replace(self.cfg, exclude=("*.hevc",))
    for path in self.drive(1) + self.drive(2):
      (path / "fcamera.hevc").write_bytes(b"video")
    for now in (1, 2, 40):
      self.tick(now)
    self.assertEqual(len(self.runs), 1)
    self.assertEqual(len(self.on_device()), 4)
    # with a copy-all the backup runs with nothing left out, and then the move removes drives too
    self.backup = Backup(self.root)
    self.cfg = replace(self.cfg, exclude=())
    for now in (1, 2, 3):
      self.tick(now)
    self.assertEqual(self.on_device(), ["2.0", "2.1"])

  def test_leaving_the_network_during_the_second_pass(self):
    for drive in (1, 2):
      self.drive(drive)
    self.tick(1)
    self.tick(2)
    self.codes[True] = 255  # what the stopped run would return if it were asked
    with patch("openpilot.sunnypilot.rsyncbackup.rsyncbackupd.stop_transfer"):
      self.tick(3, on_network=False)
    self.assertEqual(len(self.on_device()), 4)
    self.codes[True] = 0
    self.drive(3)  # recorded meanwhile, so copied first, as a plain copy
    for now in (8, 9, 10):
      self.tick(now)
    self.assertEqual(self.runs[1:], [(["1.0", "1.1"], True), (["3.0", "3.1"], False), (["1.0", "1.1", "2.0", "2.1"], True)])
    self.assertEqual(self.on_device(), ["3.0", "3.1"])

  def test_a_second_pass_that_cannot_start_proves_nothing(self):
    changed = self.drive(1)[0]
    self.drive(2)
    self.tick(1)
    self.start.side_effect, start = OSError, self.start.side_effect
    self.tick(2)
    self.assertEqual(self.backup.status, "paused, rsync or file error: couldn't start rsync or read a file")
    self.start.side_effect = start
    (changed / "qlog.zst").write_bytes(b"more")
    self.tick(2 + rsyncbackupd.RETRY_INTERVAL)
    self.assertEqual(self.runs[1:], [(["1.0"], False)])  # a plain copy, which doesn't count as verified
    self.tick(3 + rsyncbackupd.RETRY_INTERVAL)
    self.assertEqual(self.runs[2:], [(["1.0", "1.1"], True)])
    self.assertEqual(len(self.on_device()), 4)
    self.tick(4 + rsyncbackupd.RETRY_INTERVAL)
    self.assertEqual(self.on_device(), ["2.0", "2.1"])

  def test_more_than_one_run_can_carry(self):
    self.drive(1, segments=BATCH_GROUPS + 3)
    self.drive(2, segments=1)
    checking = []
    for now in range(1, 7):
      self.tick(now)
      checking.append(self.backup.status.partition(":")[0])
    self.assertEqual(checking[2:], ["checking copies, 35 left", "checking copies, 3 left", "up to date", "up to date"])
    self.assertEqual([(len(names), verify) for names, verify in self.runs], [(32, False), (4, False), (32, True), (3, True)])
    self.assertEqual(self.on_device(), ["2.0"])
    self.assertEqual(self.backup.status, "up to date")

  @unittest.skipUnless(shutil.which("rsync"), "requires rsync")
  def test_with_real_rsync(self):
    """The whole of it against rsync itself. A copy on the server that differs is corrected before the device removes its own"""
    self.start.side_effect = None
    dst = self.base / "backup"
    dst.mkdir()
    ssh = self.base / "ssh"
    ssh.write_text('#!/bin/sh\nwhile [ "$1" != rsync ]; do shift || exit 1; done\nexec sh -c "$*"\n')
    ssh.chmod(0o700)
    self.cfg = replace(self.cfg, destination=f"server:{dst}/")
    old = self.drive(1)
    self.drive(2)
    (self.root / "boot").mkdir()
    (self.root / "boot" / "log.zst").write_bytes(b"x")
    (old[0] / "fcamera.hevc").write_bytes(b"video as recorded")
    wrong = dst / old[0].name / "fcamera.hevc"

    def start(cfg, root, batch, directory, verify=False):
      if verify:
        # a file a plain copy doesn't correct, with the same size and time but other contents
        times = wrong.stat()
        wrong.write_bytes(b"video as it isn't")
        os.utime(wrong, ns=(times.st_atime_ns, times.st_mtime_ns))
      return start_transfer(cfg, root, batch, self.base, verify)

    now = 0.
    with patch.dict(os.environ, PATH=f"{self.base}:{os.environ['PATH']}"), \
         patch("openpilot.sunnypilot.rsyncbackup.rsyncbackupd.start_transfer", side_effect=start):
      deadline = time.monotonic() + 20
      while self.backup.status != "up to date" and time.monotonic() < deadline:
        now += 1
        self.tick(now)
        time.sleep(0.02)
    self.assertEqual(self.backup.status, "up to date")
    self.assertEqual(self.on_device(), ["2.0", "2.1", "boot"])
    self.assertEqual(wrong.read_bytes(), b"video as recorded")
    self.assertEqual(sorted(self.short(path.name) for path in dst.iterdir()), ["1.0", "1.1", "2.0", "2.1", "boot"])
    self.assertEqual((dst / old[1].name / "rlog.zst").read_bytes(), b"log")


class TestConfig(unittest.TestCase):
  def setUp(self):
    directory = tempfile.TemporaryDirectory()
    self.addCleanup(directory.cleanup)
    self.folder = Path(directory.name) / "rsyncbackup"
    self.path = self.folder / "config.toml"

  def test_files_created_private_and_not_configured(self):
    with self.assertRaises(NotConfigured):
      load_config(self.folder)  # nothing yet
    self.assertTrue(ensure_files(self.folder))
    for name in ("config.toml", "config.example.toml"):
      self.assertEqual((self.folder / name).stat().st_mode & 0o777, 0o600)
      self.assertEqual((self.folder / name).read_text(), DEFAULT_CONFIG)
    self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
    with self.assertRaises(NotConfigured):
      load_config(self.folder)  # the template copies nothing

  def test_existing_config_kept_and_example_refreshed(self):
    self.folder.mkdir()
    self.path.write_text('wifi_network = "MyNetwork"\n')
    (self.folder / "config.example.toml").write_text("old")
    self.assertFalse(ensure_files(self.folder))
    self.assertEqual(self.path.read_text(), 'wifi_network = "MyNetwork"\n')
    self.assertEqual((self.folder / "config.example.toml").read_text(), DEFAULT_CONFIG)

  def write_keys(self) -> tuple[Path, Path]:
    self.folder.mkdir(exist_ok=True)
    key, hosts = self.folder / "id", self.folder / "hosts"
    key.touch()
    hosts.touch()
    return key, hosts

  def test_optional_settings_default(self):
    self.write_keys()
    self.path.write_text('wifi_network = "MyNetwork"\ndestination = "user@server:/backups"\n')
    with patch.dict(archive.DEFAULTS, identity_file=str(self.folder / "id"), known_hosts=str(self.folder / "hosts")):
      cfg = load_config(self.folder)
    self.assertEqual((cfg.port, cfg.identity_file), (22, str(self.folder / "id")))
    self.assertEqual((cfg.move, cfg.move_verify, cfg.move_keep_drives), (False, True, 10))
    self.assertTrue(cfg.offroad_only)
    self.path.write_text('wifi_network = "MyNetwork"\ndestination = "user@server:/backups"\noffroad_only = false\n')
    with patch.dict(archive.DEFAULTS, identity_file=str(self.folder / "id"), known_hosts=str(self.folder / "hosts")):
      self.assertFalse(load_config(self.folder).offroad_only)

  def test_mistakes(self):
    key, hosts = self.write_keys()
    base = f'wifi_network="MyNetwork"\nidentity_file="{key}"\nknown_hosts="{hosts}"\n'
    for text in (base + 'destination="user@server.local:/backups/comma/"',  # the placeholder
                 base + 'destination="/local"',
                 base + 'destination="-option:/dir"',
                 base + 'destination="host::module"',
                 base + 'destination="user@server:/backups"\nport=0',
                 base + 'destination="user@server:/backups"\nextra=1',
                 base + 'destination="user@server:/backups"\noffroad_only="no"',
                 base + 'destination="user@server:/backups"\noffroad_only=0',
                 base.replace(str(key), "/missing") + 'destination="user@server:/backups"',
                 "not toml ="):
      self.path.write_text(text)
      with self.assertRaises(ValueError, msg=text) as raised:
        load_config(self.folder)
      self.assertNotIsInstance(raised.exception, NotConfigured)
    self.path.write_text(base + 'destination="user@server:/path with spaces/"')
    self.assertEqual(load_config(self.folder).wifi_network, "MyNetwork")

  def test_key_paths_ssh_would_read_otherwise(self):
    """Quotes, escapes, %-tokens and ${variables} mean something in the SSH config file the paths are written into"""
    _, hosts = self.write_keys()
    for name in ('id"x', "id\\x", "id%d", "id${HOME}", "id\tx", "id\nProxyCommand x"):
      key = self.folder / name
      key.touch()
      for setting in (f"identity_file = {json.dumps(str(key))}", f"known_hosts = {json.dumps(str(key))}"):
        self.path.write_text(f'wifi_network="MyNetwork"\ndestination="user@server:/backups"\n{setting}\n')
        with patch.dict(archive.DEFAULTS, identity_file=str(hosts), known_hosts=str(hosts)), \
             self.assertRaisesRegex(ValueError, "SSH key or known_hosts path", msg=setting):
          load_config(self.folder)
    key = self.folder / "my key+1,a=b@c.d-e"
    key.touch()
    self.path.write_text(f'wifi_network="MyNetwork"\ndestination="user@server:/backups"\nidentity_file="{key}"\nknown_hosts="{hosts}"\n')
    self.assertEqual(load_config(self.folder).identity_file, str(key))

  def test_exclude(self):
    key, hosts = self.write_keys()
    base = f'wifi_network="MyNetwork"\ndestination="user@server:/backups"\nidentity_file="{key}"\nknown_hosts="{hosts}"\n'
    self.path.write_text(base)
    self.assertEqual(load_config(self.folder).exclude, ())  # copies everything unless set
    self.path.write_text(base + 'exclude = ["*.hevc", "qcamera.ts"]\n')
    self.assertEqual(load_config(self.folder).exclude, ("*.hevc", "qcamera.ts"))
    for setting in ('exclude = "*.hevc"', 'exclude = [1]', 'exclude = [""]', 'exclude = ["realdata/*.hevc"]', 'exclude = ["a\\u0000"]',
                    'exclude = {hevc = true}'):
      self.path.write_text(base + setting + "\n")
      with self.assertRaisesRegex(ValueError, "^exclude: ", msg=setting):
        load_config(self.folder)
    self.path.write_text(base + "move = true\nmove_verify = false\nmove_keep_drives = 0\n")
    cfg = load_config(self.folder)
    self.assertEqual((cfg.move, cfg.move_verify, cfg.move_keep_drives), (True, False, 0))
    for setting, message in (('move = "yes"', "^move and move_verify: "), ("move = 1", "^move and move_verify: "),
                             ("move_verify = 0", "^move and move_verify: "), ("move_keep_drives = -1", "^move_keep_drives: "),
                             ("move_keep_drives = 1.5", "^move_keep_drives: "), ("move_keep_drives = true", "^move_keep_drives: ")):
      self.path.write_text(base + setting + "\n")
      with self.assertRaisesRegex(ValueError, message, msg=setting):
        load_config(self.folder)
    # the template's settings, filled in, are valid as they are, and its example is too
    text = DEFAULT_CONFIG.replace('wifi_network = ""', 'wifi_network = "MyNetwork"').replace(archive.PLACEHOLDER_DESTINATION, "user@server:/backups") \
                         .replace(str(archive.DEFAULTS["identity_file"]), str(key)).replace(str(archive.DEFAULTS["known_hosts"]), str(hosts))
    self.path.write_text(text)
    self.assertEqual(load_config(self.folder).exclude, ())
    self.assertFalse(load_config(self.folder).move)  # the template moves nothing
    example = re.search(r"^# Logs only: +(exclude = .*)$", DEFAULT_CONFIG, re.M)
    assert example is not None
    self.path.write_text(text.replace("\nexclude = []", "\n" + example.group(1)))
    self.assertEqual(load_config(self.folder).exclude, ("*.hevc", "qcamera.ts"))


class TestTransfer(unittest.TestCase):
  def test_command(self):
    cfg = Config("MyNetwork", "backupuser@host.example.org:/backups", "/keys/id", "/keys/hosts", 2222)
    with patch.object(archive.shutil, "which", return_value="/usr/bin/ionice"):
      cmd = transfer_command(cfg, Path("/data/media/0/realdata"), Path("/data/rsyncbackup/ssh_config"))
    self.assertEqual(cmd[:3], ["ionice", "-c3", "rsync"])  # idle disk priority
    self.assertEqual(cmd[cmd.index("-e") + 1], "ssh -F /data/rsyncbackup/ssh_config")
    self.assertEqual(cmd[-2:], ["/data/media/0/realdata/", "backup:/backups"])
    # drive logs record the command lines of running programs, so neither the server nor the user is on this one
    self.assertNotRegex(" ".join(cmd), "backupuser|example")
    with patch.object(archive.shutil, "which", return_value=None):
      self.assertEqual(transfer_command(cfg, Path("/r"), Path("/c"))[0], "rsync")
      # only with move on is the server asked to have each file on disk, and only a verifying pass compares contents
      self.assertEqual(set(cmd) & {"--fsync", "--checksum"}, set())
      moving = replace(cfg, move=True)
      self.assertEqual(set(transfer_command(moving, Path("/r"), Path("/c"))) & {"--fsync", "--checksum"}, {"--fsync"})
      self.assertEqual(set(transfer_command(moving, Path("/r"), Path("/c"), verify=True)) & {"--fsync", "--checksum"}, {"--fsync", "--checksum"})
      self.assertEqual(transfer_command(moving, Path("/r"), Path("/c"), verify=True)[-2:], ["/r/", "backup:/backups"])

  @unittest.skipUnless(shutil.which("ssh"), "requires ssh")
  def test_ssh_config_as_ssh_reads_it(self):
    """ssh -G prints the settings ssh would connect with, read from the file alone, without connecting"""
    with tempfile.TemporaryDirectory() as tmp:
      path = Path(tmp) / "ssh_config"
      for destination, host, user in (("backupuser@host.example.org:/backups", "host.example.org", "backupuser"),
                                       ("[fd00::1]:/", "fd00::1", None)):
        cfg = Config("MyNetwork", destination, "/keys/my id", "/keys/known hosts", 2222)
        archive._write_private(path, archive.ssh_config(cfg))
        out = subprocess.run(["ssh", "-G", "-F", str(path), archive.SSH_HOST], capture_output=True, text=True, check=True).stdout
        settings = dict(line.split(" ", 1) for line in out.splitlines())
        expected = {"hostname": host, "port": "2222", "identityfile": "/keys/my id", "identitiesonly": "yes",
                    "userknownhostsfile": "/keys/known hosts", "globalknownhostsfile": "/dev/null",
                    "stricthostkeychecking": "true", "batchmode": "yes", "bindinterface": "wlan0", "connecttimeout": "8",
                    "serveraliveinterval": "10", "serveralivecountmax": "2"}
        self.assertEqual({k: settings.get(k) for k in expected}, expected, destination)
        if user:
          self.assertEqual(settings["user"], user)
        else:
          self.assertNotIn("User ", archive.ssh_config(cfg))  # ssh uses the device's own user name

  @unittest.skipUnless(shutil.which("rsync"), "requires rsync")
  def test_real_rsync_over_a_local_stand_in_for_ssh(self):
    with tempfile.TemporaryDirectory() as tmp:
      base = Path(tmp)
      root, dst = base / "source", base / "backup with spaces"
      root.mkdir()
      dst.mkdir()
      folder = root / "boot"
      folder.mkdir()
      src = folder / "log with spaces"
      src.write_bytes(b"hello")
      recording = root / "00000001--0123456789--0"
      recording.mkdir()
      (recording / "rlog.lock").touch()
      (recording / "rlog.zst").write_bytes(b"partial")
      # stands in for ssh only, and both ends still run rsync. Like ssh, it joins the command into one line for the server's shell.
      # It keeps the arguments rsync gave it, which drive logs would record
      ssh = base / "ssh"
      ssh.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{base}/ssh_args"\n' +
                     'while [ "$1" != rsync ]; do shift || exit 1; done\nexec sh -c "$*"\n')
      ssh.chmod(0o700)
      cfg = Config("MyNetwork", f"backupuser@host.example.org:{dst}/", "/keys/id", "/keys/hosts", 22)
      with patch.dict(os.environ, PATH=f"{base}:{os.environ['PATH']}"):
        def sync():
          batch = {n: g for n, g in snapshot(root).items() if g is not None}
          self.assertEqual(start_transfer(cfg, root, batch, base).wait(timeout=10), 0)
        sync()
        args = (base / "ssh_args").read_text().splitlines()
        self.assertEqual(args[:4], ["-F", str(base / "ssh_config"), "backup", "rsync"])  # no user, no server
        self.assertNotRegex("\n".join(args), "backupuser|example")
        self.assertEqual((base / "ssh_config").stat().st_mode & 0o777, 0o600)  # ssh refuses a file others can write
        copy = dst / "boot" / src.name
        self.assertEqual(copy.read_bytes(), b"hello")
        self.assertFalse((dst / recording.name).exists())  # still recording
        inode = copy.stat().st_ino
        sync()
        self.assertEqual(copy.stat().st_ino, inode)  # unchanged files aren't copied again
        src.unlink()
        sync()
        self.assertTrue(copy.is_file())  # never deletes on the server

  @unittest.skipUnless(shutil.which("rsync"), "requires rsync")
  def test_real_rsync_leaves_excluded_files_behind(self):
    """rsync is given the folder and its files by name: it must not add the rest of the folder"""
    with tempfile.TemporaryDirectory() as tmp:
      base = Path(tmp)
      root, dst = base / "source", base / "backup"
      segment = root / "00000001--0123456789--0"
      segment.mkdir(parents=True)
      dst.mkdir()
      for name in ("rlog.zst", "fcamera.hevc", "qcamera.ts"):
        (segment / name).write_bytes(b"x")
      ssh = base / "ssh"
      ssh.write_text('#!/bin/sh\nwhile [ "$1" != rsync ]; do shift || exit 1; done\nexec sh -c "$*"\n')
      ssh.chmod(0o700)
      cfg = Config("MyNetwork", f"server:{dst}/", "/keys/id", "/keys/hosts", 22)
      with patch.dict(os.environ, PATH=f"{base}:{os.environ['PATH']}"):
        batch = {n: g for n, g in snapshot(root, ("*.hevc",)).items() if g is not None}
        self.assertEqual(start_transfer(cfg, root, batch, base).wait(timeout=10), 0)
      self.assertEqual(sorted(p.name for p in (dst / segment.name).iterdir()), ["qcamera.ts", "rlog.zst"])


  @unittest.skipUnless(shutil.which("rsync"), "requires rsync")
  def test_failure_keeps_the_line_that_says_why(self):
    with tempfile.TemporaryDirectory() as tmp:
      base = Path(tmp)
      (base / "source" / "boot").mkdir(parents=True)
      (base / "source" / "boot" / "log").write_bytes(b"hello")
      ssh = base / "ssh"  # fails as ssh does with an unknown host key
      ssh.write_text('#!/bin/sh\necho "Host key verification failed." >&2\nexit 255\n')
      ssh.chmod(0o700)
      cfg = Config("MyNetwork", "server:/backups", "/keys/id", "/keys/hosts", 22)
      with patch.dict(os.environ, PATH=f"{base}:{os.environ['PATH']}"):
        transfer = start_transfer(cfg, base / "source", {n: g for n, g in snapshot(base / "source").items() if g is not None}, base)
        # ssh's 255, passed on by rsync, or 12, a protocol error, when the stand-in has ended before rsync reads from it.
        # The backup pauses alike on both, with the same message
        assert transfer.wait(timeout=10) in (12, 255)
      # rsync adds "connection unexpectedly closed" and "rsync error: ... (code 255)" after it
      self.assertEqual(transfer.error(), "Host key verification failed.")
      transfer.close()

  @unittest.skipUnless(shutil.which("rsync") and shutil.which("rrsync"), "requires rsync and rrsync")
  def test_through_rrsync_write_only(self):
    """The server setup the README recommends: the key limited to rrsync -wo -no-del, which refuses some options."""
    with tempfile.TemporaryDirectory() as tmp:
      base = Path(tmp)
      root, dst = base / "source", base / "backup with spaces"
      (root / "00000001--0123456789--0").mkdir(parents=True)
      (root / "00000001--0123456789--0" / "rlog.zst").write_bytes(b"log")
      dst.mkdir()
      # rrsync runs the rsync it names, which some installs (Homebrew's) set to a system rsync that isn't rsync.org's
      rrsync = base / "rrsync"
      rrsync.write_text(re.sub(r"^RSYNC = .*$", f"RSYNC = {shutil.which('rsync')!r}", Path(str(shutil.which("rrsync"))).read_text(), flags=re.M))
      rrsync.chmod(0o700)
      # stands in for ssh and the server's authorized_keys line. The command goes to rrsync, as sshd sends it
      ssh = base / "ssh"
      ssh.write_text('#!/bin/sh\nwhile [ "$1" != rsync ]; do shift || exit 1; done\n' +
                     f'SSH_ORIGINAL_COMMAND="$*" exec "{rrsync}" -wo -no-del "{dst}"\n')
      ssh.chmod(0o700)
      cfg = Config("MyNetwork", "server:/", "/keys/id", "/keys/hosts", 22)
      with patch.dict(os.environ, PATH=f"{base}:{os.environ['PATH']}"):
        batch = {n: g for n, g in snapshot(root).items() if g is not None}
        self.assertEqual(start_transfer(cfg, root, batch, base).wait(timeout=10), 0)
        self.assertEqual((dst / "00000001--0123456789--0" / "rlog.zst").read_bytes(), b"log")
        # the move's two passes get through it as well
        moving = replace(cfg, move=True)
        (root / "00000001--0123456789--0" / "qlog.zst").write_bytes(b"small log")
        batch = {n: g for n, g in snapshot(root).items() if g is not None}
        self.assertEqual(start_transfer(moving, root, batch, base).wait(timeout=10), 0)
        self.assertEqual(start_transfer(moving, root, batch, base, verify=True).wait(timeout=10), 0)
      self.assertEqual((dst / "00000001--0123456789--0" / "qlog.zst").read_bytes(), b"small log")


class OnePass:
  """Stands in for the process's stop event: lets the loop run once."""
  count = 1

  def __init__(self):
    self.passes = 0

  def is_set(self):
    return self.passes >= self.count

  def wait(self, timeout):
    self.passes += 1

  def set(self):
    pass


class TestProcess(OpenpilotTestCase):
  def run_once(self, config_dir: Path, wifi: dict, passes: int = 1, offroad: bool = True) -> tuple[list[str], Any]:
    """The statuses saved as a param, and the last message published."""
    Params().put_bool("IsOffroad", offroad, block=True)  # as the manager keeps it
    statuses, sent = [], []
    real_put = Params.put
    def put(params, key, value, *args, **kwargs):
      if key == "RsyncBackupStatus":
        statuses.append(value)
      return real_put(params, key, value, *args, **kwargs)
    pm = Mock()
    pm.send.side_effect = lambda service, msg: sent.append(msg.as_reader())
    with patch.object(rsyncbackupd, "CONFIG_DIR", config_dir), \
         patch.object(rsyncbackupd.threading, "Event", type("Passes", (OnePass,), {"count": passes})), \
         patch.object(rsyncbackupd.signal, "signal"), patch.object(rsyncbackupd.os, "nice"), \
         patch("openpilot.common.hardware.comma.hardware.wpa_supplicant_cmd", return_value=wifi), \
         patch("openpilot.cereal.messaging.PubMaster", return_value=pm), \
         patch.object(Params, "put", put):
      rsyncbackupd.main()
    self.assertIsNone(Params().get("RsyncBackupStatus"))  # removed on exit
    self.assertFalse((config_dir / "status").exists())
    return statuses, sent[-1].rsyncBackupState

  def test_not_configured(self):
    with tempfile.TemporaryDirectory() as tmp:
      statuses, state = self.run_once(Path(tmp) / "rsyncbackup", {})
    self.assertEqual(statuses, ["not configured"])
    self.assertEqual(str(state.phase), "idle")

  def test_configured_away_from_the_network(self):
    with tempfile.TemporaryDirectory() as tmp:
      folder = Path(tmp) / "rsyncbackup"
      folder.mkdir()
      (folder / "id").touch()
      (folder / "hosts").touch()
      (folder / "config.toml").write_text('wifi_network="MyNetwork"\ndestination="user@server:/backups"\n' +
                                          f'identity_file="{folder / "id"}"\nknown_hosts="{folder / "hosts"}"\nport=22\n')
      with patch.object(rsyncbackupd, "save_status", wraps=rsyncbackupd.save_status) as save:
        statuses, _ = self.run_once(folder, {"wpa_state": "COMPLETED", "ssid": "OtherNetwork"})
    self.assertEqual([call.args[1] for call in save.call_args_list], ["waiting for Wi-Fi: MyNetwork", None])
    self.assertEqual(statuses, ["waiting for Wi-Fi"])  # params are saved in every drive's logs, so no network or server names

  def test_waits_while_the_car_is_on(self):
    with tempfile.TemporaryDirectory() as tmp:
      folder = Path(tmp) / "rsyncbackup"
      folder.mkdir()
      (folder / "id").touch()
      (folder / "hosts").touch()
      config = 'wifi_network="MyNetwork"\ndestination="user@server:/backups"\n' + f'identity_file="{folder / "id"}"\nknown_hosts="{folder / "hosts"}"\n'
      (folder / "config.toml").write_text(config)
      statuses, _ = self.run_once(folder, {"wpa_state": "COMPLETED", "ssid": "MyNetwork"}, offroad=False)
      self.assertEqual(statuses, ["waiting, the car is on"])
      (folder / "config.toml").write_text(config + "offroad_only=false\n")
      with patch.object(Backup, "tick", autospec=True) as tick:
        self.run_once(folder, {"wpa_state": "COMPLETED", "ssid": "MyNetwork"}, offroad=False)
      self.assertEqual(tick.call_args.args[2:], (True, tick.call_args.args[3], True))
      self.assertFalse(tick.call_args.args[1].offroad_only)

  def test_copy_all(self):
    """While copy_all exists, exclude is ignored; the file is removed when the backup starts"""
    with tempfile.TemporaryDirectory() as tmp:
      folder = Path(tmp) / "rsyncbackup"
      folder.mkdir()
      (folder / "id").touch()
      (folder / "hosts").touch()
      (folder / "config.toml").write_text('wifi_network="MyNetwork"\ndestination="user@server:/backups"\nexclude=["*.hevc"]\n' +
                                          f'identity_file="{folder / "id"}"\nknown_hosts="{folder / "hosts"}"\n')
      (folder / COPY_ALL_NAME).touch()  # left from before a reboot
      real_load = rsyncbackupd.load_config
      for create_while_running, expected in ((False, ("*.hevc",)), (True, ())):
        def load(directory, create=create_while_running):
          if create:
            (directory / COPY_ALL_NAME).touch()
          return real_load(directory)
        with patch.object(rsyncbackupd, "load_config", load), patch.object(Backup, "tick", autospec=True) as tick:
          self.run_once(folder, {"wpa_state": "COMPLETED", "ssid": "MyNetwork"})
        self.assertEqual(tick.call_args.args[1].exclude, expected)
      (folder / COPY_ALL_NAME).unlink()

  def test_copy_all_is_removed_once_everything_is_copied(self):
    with tempfile.TemporaryDirectory() as tmp:
      folder = Path(tmp) / "rsyncbackup"
      folder.mkdir()
      (folder / "id").touch()
      (folder / "hosts").touch()
      (folder / "config.toml").write_text('wifi_network="MyNetwork"\ndestination="user@server:/backups"\nexclude=["*.hevc"]\n' +
                                          f'identity_file="{folder / "id"}"\nknown_hosts="{folder / "hosts"}"\n')
      flag = folder / COPY_ALL_NAME
      seen = []  # at each pass: what was left out, and whether the file was there

      def tick(backup, cfg, on_network, now, onroad):
        seen.append((cfg.exclude, flag.exists()))
        # up to date with the files left out. A copy of everything takes this backup two looks
        backup.looks = getattr(backup, "looks", 0) + 1
        backup.caught_up = bool(cfg.exclude) or backup.looks > 1
        if len(seen) == 1:
          flag.touch()  # turned on while the status says "up to date"

      with patch.object(Backup, "tick", tick), patch.object(rsyncbackupd, "CONFIG_INTERVAL", 0):
        self.run_once(folder, {"wpa_state": "COMPLETED", "ssid": "MyNetwork"}, passes=4)
      # the copy gets its pass first. Once it is done the file goes, and the setting applies again
      self.assertEqual(seen, [(("*.hevc",), False), ((), True), ((), True), (("*.hevc",), False)])
      self.assertFalse(flag.exists())

  def test_status_is_kept_out_of_drive_logs(self):
    keys = Path(inspect.getfile(Params)).with_name("params_keys.h").read_text()
    self.assertRegex(keys, r'\{"RsyncBackupStatus", \{[^}]*\bDONT_LOG\b')  # loggerd leaves such a value out of its logs

  def test_full_status_file(self):
    with tempfile.TemporaryDirectory() as tmp:
      folder = Path(tmp)
      archive.save_status(folder, "paused, rsync error 255: ssh: connect to host server port 22: Connection refused")
      self.assertEqual((folder / "status").read_text(), "paused, rsync error 255: ssh: connect to host server port 22: Connection refused\n")
      self.assertEqual((folder / "status").stat().st_mode & 0o777, 0o600)
      archive.save_status(folder, None)
      self.assertEqual(os.listdir(folder), [])
      archive.save_status(folder / "missing", "up to date")  # a folder that can't be written isn't an error


class TestNotice(unittest.TestCase):
  def test_progress(self):
    n = BackupNotice()
    self.assertEqual(n.text("copying", 4, 0, 1), "Backing up drive • 4 left")
    self.assertEqual(n.text("copying", 0, 0, 1), "Backing up drive")
    self.assertEqual(n.text("finishing", 1, 0, 5), "Backup waiting for the last segment")
    self.assertEqual(n.text("paused", 0, 0, 6), "Backup paused")
    self.assertEqual(n.text("idle", 0, 0, 6), "")

  def test_completion_shows_for_five_seconds_from_when_it_can_be_seen(self):
    n = BackupNotice()
    self.assertEqual(n.text("idle", 0, 9, 30), "Drive backed up through arrival")
    self.assertEqual(n.text("idle", 0, 9, 34.9), "Drive backed up through arrival")
    self.assertEqual(n.text("idle", 0, 9, 35), "")
    self.assertEqual(BackupNotice().text("idle", 0, 9, 70), "")  # too old to announce


if __name__ == "__main__":
  unittest.main()
