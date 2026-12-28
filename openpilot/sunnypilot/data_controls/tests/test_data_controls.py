import json
import os
import queue
import tempfile
from datetime import datetime
from pathlib import Path
from unittest import mock

import requests

from openpilot.cereal.services import SERVICE_LIST
from openpilot.common.api import api_get
from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.navigation import navd, tiles
from openpilot.sunnypilot import data_controls
from openpilot.sunnypilot.data_controls import CONNECT, FIREHOSE, FROM_BOOT, FROM_ROUTE
from openpilot.system.athena import athenad, registration
from openpilot.system.loggerd.uploader import Uploader
from openpilot.system.manager import manager


class Sent(BaseException):
  """Stops the code under test at the point it would contact comma, instead of retrying forever."""


def route(counter: int) -> str:
  return f"{counter:08x}--1f2e3d4c5b"


OLD, NEW, LATER = route(9), route(11), route(12)


class DataControlsTestCase(OpenpilotTestCase):
  def setUp(self):
    self.params = Params()
    self.root = Path(Paths.log_root())

  def turn(self, key: str, on: bool, route_count: int = 11):
    """The device's switch, while the drive before route_count is the newest"""
    self.params.put("RouteCount", route_count, block=True)
    data_controls.switched(self.params, key, on)
    self.params.put_bool(key, on, block=True)

  def make(self, relative: str) -> str:
    path = self.root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"data")
    return str(path)

  def shared(self, path: str) -> bool:
    return data_controls.file_shared(self.params, path, (str(self.root),))


class TestPolicy(DataControlsTestCase):
  def test_defaults_share_everything_as_upstream(self):
    # nothing saved yet, as on a fresh install or in upstream's tests
    for name in ("qlog.zst", "qcamera.ts", "rlog.zst", "fcamera.hevc"):
      assert self.shared(self.make(f"{OLD}--0/{name}"))

  def test_turning_on_shares_only_later_drives(self):
    self.turn(CONNECT, False)
    old = self.make(f"{OLD}--3/qlog.zst")
    assert not self.shared(old)
    self.turn(CONNECT, True, route_count=11)  # the next drive is route 11
    assert not self.shared(old)
    assert not self.shared(self.make(f"{route(10)}--0/qlog.zst"))  # recorded while off, found later
    assert self.shared(self.make(f"{NEW}--0/qlog.zst"))
    assert self.shared(self.make(f"{NEW}--0/rlog.zst"))

  def test_firehose_is_full_logs_and_video(self):
    self.turn(FIREHOSE, False)
    previews = [self.make(f"{NEW}--0/{name}") for name in ("qlog", "qlog.zst", "qcamera.ts")]
    full = [self.make(f"{NEW}--0/{name}") for name in ("rlog", "rlog.zst", "fcamera.hevc", "ecamera.hevc", "dcamera.hevc")]
    assert all(self.shared(p) for p in previews)
    assert not any(self.shared(p) for p in full)
    self.turn(FIREHOSE, True, route_count=12)
    assert not any(self.shared(p) for p in full)  # recorded while firehose was off
    self.turn(CONNECT, False)
    assert not any(self.shared(p) for p in previews + full)  # firehose needs comma connect

  def test_turned_on_while_driving_leaves_the_current_drive(self):
    self.turn(CONNECT, False)
    self.turn(CONNECT, True, route_count=12)  # route 11 is recording, so the counter is already at 12
    assert not self.shared(self.make(f"{NEW}--5/qlog.zst"))

  def test_starting_points_never_before_whats_on_the_device(self):
    # a counter set back can't make what is already recorded shareable
    drive, boot = self.make(f"{NEW}--0/qlog.zst"), self.make(f"boot/{NEW}.zst")
    self.make(f"{NEW}--0/rlog.zst")
    for key in (CONNECT, FIREHOSE):
      self.turn(key, False)
      self.params.put("BootCount", 0, block=True)
      self.turn(key, True, route_count=0)
      assert self.params.get(FROM_ROUTE[key]) == 12 and self.params.get(FROM_BOOT[key]) == 12
    assert not self.shared(drive) and not self.shared(boot)
    assert self.shared(self.make(f"{LATER}--0/rlog.zst")) and self.shared(self.make(f"boot/{LATER}.zst"))

  def check_boot_logs_from_the_next_start_up(self, key: str):
    old, crash = self.make(f"boot/{OLD}.zst"), self.make("crash/2021-03-29--13-32-47_0123abcd_crash")
    assert self.shared(old) and self.shared(crash)  # as upstream until a setting has been off
    self.turn(key, False)
    assert not self.shared(old) and not self.shared(crash)
    self.params.put("BootCount", 11, block=True)  # start-up 10 is running, the next is 11
    self.turn(key, True)
    assert not self.shared(old) and not self.shared(self.make(f"boot/{route(10)}.zst"))
    assert not self.shared(crash)  # a crash log's name has no counter, so it counts as the oldest
    assert self.shared(self.make(f"boot/{NEW}.zst"))

  def test_boot_logs_follow_comma_connect(self):
    self.check_boot_logs_from_the_next_start_up(CONNECT)

  def test_boot_logs_follow_firehose(self):
    self.check_boot_logs_from_the_next_start_up(FIREHOSE)

  def test_boot_and_crash_logs_take_firehose(self):
    files = [self.make(f"boot/{OLD}.zst"), self.make("crash/2021-03-29--13-32-47_0123abcd_crash")]
    self.turn(FIREHOSE, False)  # with comma connect still on
    assert not any(self.shared(p) for p in files)

  def test_older_route_names_count_as_oldest(self):
    path = self.make("2021-03-29--13-32-47--0/qlog.zst")
    assert self.shared(path)
    self.turn(CONNECT, False)
    self.turn(CONNECT, True, route_count=1)
    assert not self.shared(path)

  def test_other_files_go_only_while_nothing_was_held_back(self):
    # only a drive's files and a start-up's logs have a date. Anything else in the log folder counts as the oldest
    others = [self.make(relative) for relative in ("notes.txt", "other/qlog.zst", f"{NEW}--0.bak/qlog.zst", f"{NEW}/qlog.zst")]
    assert all(self.shared(path) for path in others)  # nothing saved yet, so as upstream

    # drives, or start-ups, before the first are held back by either setting
    for held_back in (FROM_ROUTE[CONNECT], FROM_BOOT[CONNECT], FROM_ROUTE[FIREHOSE], FROM_BOOT[FIREHOSE]):
      self.params.put(held_back, 1, block=True)
      assert not any(self.shared(path) for path in others), held_back
      self.params.put(held_back, 0, block=True)
      assert all(self.shared(path) for path in others), held_back

  def test_nothing_outside_the_log_folders(self):
    # a path that leads out of them, or a link in them that looks like a drive's folder. Neither is shared, even with
    # nothing ever held back, with comma or with sunnylink
    outside = Path(self.enterContext(tempfile.TemporaryDirectory()))
    for name in ("config.toml", "qlog.zst"):
      (outside / name).write_bytes(b"data")
    self.make(f"{NEW}--0/qlog.zst")
    (self.root / f"{NEW}--7").symlink_to(outside, target_is_directory=True)
    paths = [str(outside / "config.toml"),
             os.path.join(self.root, f"{NEW}--0", os.path.relpath(outside / "config.toml", self.root / f"{NEW}--0")),
             str(self.root / f"{NEW}--7" / "qlog.zst")]
    roots = (str(self.root),)
    for path in paths:
      assert not data_controls.in_log_folders(path, roots), path
      assert not self.shared(path), path
      assert not data_controls.file_shared_with_sunnylink(self.params, path, roots), path
    assert self.shared(str(self.root / f"{NEW}--0" / "qlog.zst"))  # what is in them, as before

  def test_switched_on_without_the_toggle_shares_nothing(self):
    for key in (CONNECT, FIREHOSE):
      self.turn(key, True, route_count=5)
      self.turn(key, False)
      self.params.put_bool(key, True, block=True)  # not the device's toggle, so there is no starting point
    files = [self.make(f"{OLD}--0/qlog.zst"), self.make(f"boot/{OLD}.zst"), self.make(f"{OLD}--0/rlog.zst")]
    assert not any(self.shared(p) for p in files)
    self.turn(CONNECT, True)
    files = [self.make(f"{NEW}--0/qlog.zst"), self.make(f"boot/{NEW}.zst"), self.make(f"{NEW}--0/rlog.zst")]
    assert [self.shared(p) for p in files] == [True, False, False]  # boot logs need firehose too
    self.turn(FIREHOSE, True, route_count=12)
    files = [self.make(f"{LATER}--0/qlog.zst"), self.make(f"boot/{LATER}.zst"), self.make(f"{LATER}--0/rlog.zst")]
    assert all(self.shared(p) for p in files)

  def test_start_up_takes_the_starting_point_of_a_setting_found_off(self):
    # off, but still with the starting point of the last time it was on
    drive, full = self.make(f"{NEW}--0/qlog.zst"), self.make(f"{NEW}--0/rlog.zst")
    self.turn(FIREHOSE, True, route_count=5)
    self.params.put_bool(FIREHOSE, False, block=True)
    with mock.patch.dict(os.environ, {"PREPAREONLY": "1"}):
      manager.main()
    self.params.put_bool(FIREHOSE, True, block=True)
    assert self.shared(drive) and not self.shared(full)
    # a setting that is on keeps its own
    assert self.params.get(FROM_ROUTE[CONNECT], return_default=True) == 0

  def test_links_are_followed(self):
    self.turn(CONNECT, False)
    self.turn(CONNECT, True)
    target = Path(self.make(f"{OLD}--0/qlog.zst")).parent
    (self.root / "boot2").symlink_to(target, target_is_directory=True)
    assert not self.shared(str(self.root / "boot2" / "qlog.zst"))
    assert not self.shared(str(self.root / "boot" / ".." / f"{OLD}--0" / "qlog.zst"))

  def test_device_log_lines_stay_out_of_drive_previews(self):
    # a drive's preview (qlog) goes with comma connect alone, and the device's log lines need firehose
    assert SERVICE_LIST["logMessage"].decimation is None
    assert SERVICE_LIST["errorLogMessage"].decimation is None


class TestComma(DataControlsTestCase):
  def test_api_requests_stop(self):
    self.turn(CONNECT, False)
    with self.assertRaises(requests.ConnectionError):
      api_get("v1/me")

  def test_registration_waits(self):
    self.turn(CONNECT, False)
    self.params.remove("DongleId")
    with mock.patch.object(registration, "api_get", side_effect=Sent) as request, \
         mock.patch.object(registration.jwt, "encode", side_effect=Sent), \
         mock.patch.object(registration, "get_key_pair", return_value=("RS256", "private", "public")):
      assert registration.register() == registration.UNREGISTERED_DONGLE_ID
    request.assert_not_called()
    assert self.params.get("DongleId") is None  # so a start-up with comma connect on still registers

  def test_navigation_asks_for_no_route(self):
    self.turn(CONNECT, False)
    engine = object.__new__(navd.RouteEngine)  # the constructor only reads settings
    engine.params, engine.last_position, engine.last_bearing = self.params, (0.0, 0.0), None
    engine.mapbox_token, engine.api, engine.mapbox_host = None, mock.Mock(), "http://localhost"
    engine.route, engine.route_geometry, engine.step_idx, engine.nav_destination = [{}], [], 0, (0.2, 0.2)
    with mock.patch.object(navd.requests, "get", side_effect=Sent) as request:
      engine.calculate_route((0.1, 0.1))
    request.assert_not_called()
    engine.api.get_token.assert_not_called()
    assert engine.route is None  # not left showing the way to an earlier destination

  def test_navigation_fetches_no_map(self):
    self.turn(CONNECT, False)
    remote = object.__new__(tiles.RemoteTiles)  # the constructor fetches the map's header
    remote.api, remote.session = mock.Mock(), mock.Mock()
    remote.url, remote.expires, remote.etag, remote.size = "http://localhost/map", float("inf"), None, 0  # a link still valid
    with self.assertRaises(OSError):
      remote._fetch(0, 16)
    remote.api.get.assert_not_called()
    remote.session.get.assert_not_called()

  def test_uploader_sends_boot_logs_only_with_firehose(self):
    self.make(f"boot/{NEW}")
    drive = self.make(f"{NEW}--0/qlog")
    self.turn(FIREHOSE, False)
    uploader = Uploader("0000000000000000", str(self.root))
    assert [fn for _, _, fn in uploader.list_upload_files(metered=False)] == [drive]  # the drive's preview still goes

  def test_uploader_skips_drives_not_shared(self):
    self.make(f"{OLD}--0/qlog")
    self.turn(CONNECT, False)
    self.turn(CONNECT, True)
    new = self.make(f"{NEW}--0/qlog")
    uploader = Uploader("0000000000000000", str(self.root))
    assert [fn for _, _, fn in uploader.list_upload_files(metered=False)] == [new]


class TestAthena(DataControlsTestCase):
  def setUp(self):
    super().setUp()
    self.enterContext(mock.patch.object(athenad, "APPLY_DATA_CONTROLS", True))
    self.enterContext(mock.patch.object(athenad, "upload_queue", queue.PriorityQueue()))
    self.enterContext(mock.patch.object(athenad, "cur_upload_items", {}))
    self.old = self.make(f"{OLD}--0/fcamera.hevc")
    self.turn(FIREHOSE, False)
    self.turn(FIREHOSE, True)
    self.new = self.make(f"{NEW}--0/fcamera.hevc")

  def test_listing_and_requests(self):
    assert athenad.listDataDirectory() == [f"{NEW}--0/fcamera.hevc"]
    response = athenad.uploadFilesToUrls([{"fn": f"{OLD}--0/fcamera.hevc", "url": "https://comma.invalid/a", "headers": {}},
                                          {"fn": f"{NEW}--0/fcamera.hevc", "url": "https://comma.invalid/b", "headers": {}}])
    assert response["failed"] == [f"{OLD}--0/fcamera.hevc"]
    assert [item["path"] for item in response["items"]] == [self.new]

  def test_queued_upload_dropped_once_turned_off(self):
    athenad.uploadFilesToUrls([{"fn": f"{NEW}--0/fcamera.hevc", "url": "https://comma.invalid/b", "headers": {}}])
    self.turn(FIREHOSE, False)
    end = athenad.threading.Event()
    with mock.patch.object(athenad, "_do_upload", side_effect=Sent) as send, \
         mock.patch.object(athenad, "finish_upload", side_effect=lambda tid: end.set()):
      athenad.upload_handler(end)
    send.assert_not_called()

  def test_a_queued_file_outside_the_log_folders_never_goes(self):
    # an entry in the saved upload queue may name any file. One outside the log folders isn't sent, whatever it says
    secret = Path(self.enterContext(tempfile.TemporaryDirectory())) / "config.toml"
    secret.write_bytes(b"password")
    for key in (FROM_ROUTE[CONNECT], FROM_BOOT[CONNECT], FROM_ROUTE[FIREHOSE], FROM_BOOT[FIREHOSE]):
      self.params.put(key, 0, block=True)  # nothing ever held back, as on a fresh install
    item = {"path": str(secret), "url": "https://comma.invalid/c", "headers": {}, "id": "outside",
            "created_at": int(datetime.now().timestamp() * 1000),  # dated now, so that its age doesn't drop it first
            "retry_count": 0, "current": False, "progress": 0, "allow_cellular": True, "priority": 0}
    self.params.put("AthenadUploadQueue", [item], block=True)
    athenad.UploadQueueCache.initialize(athenad.upload_queue, "AthenadUploadQueue")
    end = athenad.threading.Event()
    with mock.patch.object(athenad, "_do_upload", side_effect=Sent) as send, \
         mock.patch.object(athenad, "finish_upload", side_effect=lambda tid: end.set()):
      athenad.upload_handler(end)
    send.assert_not_called()

  def test_clips_only_from_shared_drives(self):
    clips = athenad.VideoClips()
    settings = {"camera": "fcamera.hevc", "filename": "a.mp4", "bitrate": 1, "speedup": 1}
    with self.assertRaises(PermissionError):
      clips.createClip(f"0000000000000000|{OLD}", 0, 60, settings)
    clips.createClip(f"0000000000000000|{NEW}", 0, 60, settings)
    assert [clip["route"] for clip in clips.getClipState()["clips"]] == [NEW]
    self.turn(FIREHOSE, False)
    assert clips.getClipState()["clips"] == []

  def test_clip_worker_drops_a_request_for_a_drive_no_longer_shared(self):
    clips = athenad.VideoClips()
    clips.createClip(f"0000000000000000|{NEW}", 0, 60, {"camera": "fcamera.hevc", "filename": "a.mp4", "bitrate": 1, "speedup": 1})
    self.turn(FIREHOSE, False)
    with mock.patch.object(athenad, "die_with_parent"), \
         mock.patch.object(clips, "_encode", side_effect=Sent) as encode, \
         mock.patch.object(athenad.time, "sleep", side_effect=Sent), \
         self.assertRaises(Sent):  # the worker goes to sleep once its queue is empty
      clips.worker()
    encode.assert_not_called()
    assert clips._requests() == []

  def test_no_session_while_comma_connect_is_off(self):
    self.turn(CONNECT, False)
    self.params.put("DongleId", "0000000000000000", block=True)
    stop = athenad.threading.Event()
    forked = []

    def fork(target, *args):
      forked.append(target)
      return mock.Mock()

    with mock.patch.object(athenad, "fork", side_effect=fork), \
         mock.patch.object(athenad, "set_core_affinity"), \
         mock.patch.object(stop, "wait", side_effect=lambda timeout: stop.set()):
      athenad.main(stop)
    assert forked == [athenad.video_clips.worker]  # the clip worker only, with no session with comma

  def test_each_clip_is_read_once_per_listing(self):
    clips = athenad.VideoClips()
    for name in ("old.mp4", "new.mp4"):
      self.make(f"clips/{name}")

    def probe(cmd, **kwargs):  # stands in for ffprobe. A clip's file carries its drive's name
      settings = json.dumps({"route": OLD if cmd[-1].endswith("old.mp4") else NEW, "requested_at": 1.0})
      return mock.Mock(returncode=0, stdout=json.dumps({"format": {"tags": {"ai.comma.clip.settings": settings}}}))

    with mock.patch.object(athenad, "video_clips", clips), mock.patch.object(athenad.subprocess, "run", side_effect=probe) as run:
      assert athenad.listDataDirectory() == [f"{NEW}--0/fcamera.hevc", "clips/new.mp4"]
      assert run.call_count == 2
      run.reset_mock()
      with self.assertRaises(PermissionError):
        clips.getClipChunk("old.mp4", 0)
      assert clips.getClipChunk("new.mp4", 0)["size"] == 4
      assert run.call_count == 2

  def test_live_video_needs_firehose(self):
    with mock.patch("openpilot.system.webrtc.helpers.post_stream_request", side_effect=Sent) as request:
      with self.assertRaises(Sent):
        athenad.startStream("", True)
      request.reset_mock()
      self.turn(FIREHOSE, False)
      with self.assertRaises(PermissionError):
        athenad.startStream("", True)
      request.assert_not_called()

  def test_live_video_ends_when_turned_off(self):
    for key in (FIREHOSE, CONNECT):
      self.params.put_bool("IsLiveStreaming", True, block=True)  # the manager runs the live video service while set
      self.turn(key, False)
      assert not self.params.get_bool("IsLiveStreaming")

  def test_live_data_needs_firehose(self):
    with mock.patch.object(athenad.messaging, "recv_one", return_value=None):
      with self.assertRaises(TimeoutError):  # asked for, and nothing came in time
        athenad.getMessage("deviceState", timeout=0)
      self.turn(FIREHOSE, False)
      with self.assertRaises(PermissionError):
        athenad.getMessage("deviceState", timeout=0)

  def test_in_sunnylinkd_its_telemetry_decides(self):
    self.turn(CONNECT, False)
    with mock.patch.object(athenad, "APPLY_DATA_CONTROLS", False), \
         mock.patch.object(athenad.messaging, "recv_one", return_value=None), \
         mock.patch("openpilot.system.webrtc.helpers.post_stream_request", side_effect=Sent):
      assert athenad.path_shared(self.old)  # sunnylink's telemetry has been on throughout
      with self.assertRaises(Sent):
        athenad.startStream("", True)
      with self.assertRaises(TimeoutError):
        athenad.getMessage("deviceState", timeout=0)

      self.params.put_bool(data_controls.TELEMETRY, False, block=True)
      assert not athenad.path_shared(self.new)
      with self.assertRaises(PermissionError):
        athenad.startStream("", True)
      with self.assertRaises(PermissionError):
        athenad.getMessage("deviceState", timeout=0)


class TestDeviceData(DataControlsTestCase):
  """Device logs and statistics: firehose's, and only those from while it was on"""
  def setUp(self):
    super().setUp()
    self.enterContext(mock.patch.object(athenad, "APPLY_DATA_CONTROLS", True))
    self.logs, self.stats = Path(Paths.swaglog_root()), Path(Paths.stats_root())
    for folder in (self.logs, self.stats):
      folder.mkdir(parents=True, exist_ok=True)

  def log(self, *numbers: int) -> None:
    for number in numbers:
      (self.logs / f"swaglog.{number:010}").write_text("{}")

  def sent(self) -> list[int]:
    return [data_controls.device_log_counter(name) for name in athenad.get_logs_to_send_sorted()]

  def stat(self, name: str) -> None:
    (self.stats / name).write_text("gauge.test value=1")

  def test_device_logs_only_while_firehose_is_on(self):
    self.log(0, 1, 2)
    assert self.sent() == [0, 1]  # as upstream, athena never sends the newest log, because it's still being written
    self.turn(FIREHOSE, False)
    assert self.sent() == []
    self.log(3)
    self.turn(FIREHOSE, True)  # the next file is 4, and the one open now (3) is partly from before
    self.log(4, 5)
    assert self.sent() == [4]
    self.turn(CONNECT, False)
    assert self.sent() == []
    self.log(6)
    self.turn(CONNECT, True)  # firehose stayed on, but its logs need comma connect too
    self.log(7, 8)
    assert self.sent() == [7]

  def test_a_device_log_opened_just_before_turning_on_stays(self):
    # a file opened while comma connect was off must not go once it is on
    self.turn(CONNECT, False)
    self.log(10, 11)
    self.turn(CONNECT, True)
    self.log(12, 13)
    assert self.sent() == [12]

  def test_device_log_listed_before_turning_off_isnt_sent(self):
    self.log(1, 2)
    end = athenad.threading.Event()

    def listed(*_):  # athena lists every 10 s, and firehose goes off in between
      self.turn(FIREHOSE, False)
      end.set()
      return ["swaglog.0000000001"]

    with mock.patch.object(athenad, "PC", False), \
         mock.patch.object(athenad, "get_logs_to_send_sorted", side_effect=listed), \
         mock.patch.object(athenad, "add_log_to_queue", side_effect=Sent) as send:
      athenad.log_handler(end)
    send.assert_not_called()

  def test_stats_dropped_when_firehose_goes_off(self):
    self.stat("0123abcd_0")
    self.stat("tmp_being_written")
    self.turn(FIREHOSE, False)
    assert os.listdir(self.stats) == ["tmp_being_written"]

  def test_stats_sent_only_while_shared(self):
    def handle_once(**kwargs) -> list:
      end = athenad.threading.Event()
      with mock.patch.object(athenad, "send_queue_push") as send, \
           mock.patch.object(athenad.time, "sleep", side_effect=lambda _: end.set()):
        athenad.stat_handler(end, **kwargs)
      return send.call_args_list

    self.stat("0123abcd_0")
    assert len(handle_once()) == 1 and os.listdir(self.stats) == []
    self.turn(FIREHOSE, False)
    self.stat("0123abcd_1")  # as if left behind
    assert handle_once() == [] and os.listdir(self.stats) == []

    sunnylinks = Path(Paths.stats_sp_root())  # sunnylink's follow its telemetry
    sunnylinks.mkdir(parents=True, exist_ok=True)
    (sunnylinks / "0123abcd_2").write_text("gauge.test value=1")
    assert len(handle_once(stats_dir=str(sunnylinks), is_sunnylink=True)) == 1
    self.params.put_bool(data_controls.TELEMETRY, False, block=True)
    (sunnylinks / "0123abcd_3").write_text("gauge.test value=1")
    assert handle_once(stats_dir=str(sunnylinks), is_sunnylink=True) == [] and os.listdir(sunnylinks) == []

  def test_no_stats_kept_while_comma_connect_is_off(self):
    self.turn(CONNECT, False)
    self.stat("0123abcd_0")
    self.params.put("DongleId", "0000000000000000", block=True)
    stop = athenad.threading.Event()
    with mock.patch.object(athenad, "fork", return_value=mock.Mock()), \
         mock.patch.object(athenad, "set_core_affinity"), \
         mock.patch.object(stop, "wait", side_effect=lambda timeout: stop.set()):
      athenad.main(stop)
    assert os.listdir(self.stats) == []

  def test_statsd_writes_only_what_it_gathered_with_firehose_on_throughout(self):
    from openpilot.sunnypilot.system import statsd
    # each step says whether the car is started, and gives a change to firehose before it. Each brings one statistic, and
    # statsd writes what it gathered whenever "started" changes
    steps = iter([
      (False, None), (True, None),  # gathered with firehose on, so written
      (True, False), (True, True), (False, None),  # off for a moment, so dropped
      (False, None), (True, None),  # on again throughout, so written
      (True, False), (False, None),  # went off, so dropped
      (True, True),  # began while off, so dropped
    ])
    started, metric = [False], []

    def update(*_):
      try:
        started[0], firehose = next(steps)
      except StopIteration:
        raise Sent from None
      if firehose is not None:
        self.turn(FIREHOSE, firehose)
      metric.append("test.value:1|g")

    def receive(*_):
      if metric:
        return metric.pop()
      raise statsd.zmq.error.Again

    sm = mock.MagicMock()
    sm.__getitem__.side_effect = lambda _: mock.Mock(started=started[0])
    sm.update.side_effect = update
    sock = mock.Mock(recv_string=mock.Mock(side_effect=receive))
    with mock.patch.object(statsd, "SubMaster", return_value=sm), \
         mock.patch.object(statsd.zmq.Context, "instance", return_value=mock.Mock(socket=mock.Mock(return_value=sock))), \
         mock.patch.object(data_controls, "discard_stats"), \
         self.assertRaises(Sent):  # turning firehose off would drop what was written, so it is kept here to count it
      statsd.main()
    assert len(os.listdir(self.stats)) == 2  # two of the five were written

  def test_on_throughout(self):
    stretch = data_controls.OnThroughout(self.params, data_controls.firehose_enabled)
    assert stretch.check()
    self.turn(FIREHOSE, False)
    assert not stretch.check()
    self.turn(FIREHOSE, True)
    assert not stretch.check()  # it was off for some of it
    stretch.start()
    assert stretch.check()
    self.turn(CONNECT, False)
    stretch.start()
    assert not stretch.check()
