"""sunnylink's telemetry: what sunnylink may receive besides its settings service, and from when"""
import queue
import tempfile
import threading
from pathlib import Path
from unittest import mock

import zmq

from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot import data_controls
from openpilot.sunnypilot.data_controls import NEVER, SUNNYLINK, TELEMETRY
from openpilot.sunnypilot.sunnylink import statsd as sunnylink_statsd
from openpilot.sunnypilot.sunnylink.athena.sunnylinkd import SUNNYLINK_LOG_ATTR_NAME
from openpilot.sunnypilot.system.statsd import StatLogSP
from openpilot.sunnypilot.sunnylink.uploader import Uploader
from openpilot.system.athena import athenad
from openpilot.system.manager import process_config
from openpilot.system.manager.process_config import managed_processes

OLD, NEW = "00000009--abcdef0123", "0000000b--1f2e3d4c5b"  # route counters 9 and 11
OLD_BOOT, NEW_BOOT = "00000004--abcdef0123.zst", "00000006--1f2e3d4c5b.zst"  # boot counters 4 and 6
STARTING_POINTS = (data_controls.TELEMETRY_FROM_ROUTE, data_controls.TELEMETRY_FROM_BOOT, data_controls.TELEMETRY_FROM_LOG)


class TelemetryTestCase(OpenpilotTestCase):
  def setUp(self):
    super().setUp()
    self.params = Params()
    self.root = Path(Paths.log_root())
    self.logs = Path(Paths.swaglog_root())
    self.logs.mkdir(parents=True, exist_ok=True)

  def set(self, key: str, on: bool, route_count: int = 11, boot_count: int = 6):
    """A switch changed while the drive before route_count is the newest, after start-up boot_count - 1"""
    self.params.put("RouteCount", route_count, block=True)
    self.params.put("BootCount", boot_count, block=True)
    self.params.put_bool(key, on, block=True)
    data_controls.follow_telemetry(self.params)

  def make(self, relative: str) -> str:
    path = self.root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"data")
    return str(path)

  def device_log(self, number: int) -> str:
    name = f"swaglog.{number:010}"
    (self.logs / name).write_text("{}")
    return name

  def shared(self, path: str) -> bool:
    return data_controls.file_shared_with_sunnylink(self.params, path, (str(self.root),))


class TestTelemetry(TelemetryTestCase):
  def test_defaults_share_everything_as_upstream(self):
    self.assertTrue(data_controls.telemetry_enabled(self.params))
    data_controls.follow_telemetry(self.params)
    self.assertTrue(self.shared(self.make(f"{OLD}--0/rlog.zst")))
    self.assertTrue(self.shared(self.make(f"boot/{OLD_BOOT}")))
    self.assertTrue(data_controls.device_log_shared_with_sunnylink(self.params, self.device_log(1)))

  def test_nothing_while_off(self):
    files = [self.make(f"{OLD}--0/qlog.zst"), self.make(f"{NEW}--0/rlog.zst"), self.make(f"boot/{NEW_BOOT}")]
    log = self.device_log(1)
    self.set(TELEMETRY, False)
    self.assertFalse(any(self.shared(f) for f in files))
    self.assertFalse(data_controls.device_log_shared_with_sunnylink(self.params, log))
    for key in STARTING_POINTS:
      self.assertEqual(self.params.get(key), NEVER)

  def test_back_on_shares_only_what_comes_after(self):
    old_drive, old_boot = self.make(f"{OLD}--0/qlog.zst"), self.make(f"boot/{OLD_BOOT}")
    old_logs = [self.device_log(1), self.device_log(2)]
    self.set(TELEMETRY, False, route_count=9, boot_count=5)
    self.set(TELEMETRY, True, route_count=11, boot_count=6)  # route 10 was recorded, and start-up 5 happened, while off

    self.assertFalse(self.shared(old_drive))
    self.assertFalse(self.shared(self.make("0000000a--aaaaaaaaaa--0/qlog.zst")))
    self.assertTrue(self.shared(self.make(f"{NEW}--0/qlog.zst")))
    self.assertFalse(self.shared(old_boot))
    self.assertFalse(self.shared(self.make("boot/00000005--aaaaaaaaaa.zst")))
    self.assertTrue(self.shared(self.make(f"boot/{NEW_BOOT}")))
    # device logs, and not the file open as it came on either, which is partly from before
    self.assertFalse(any(data_controls.device_log_shared_with_sunnylink(self.params, log) for log in old_logs))
    self.assertTrue(data_controls.device_log_shared_with_sunnylink(self.params, self.device_log(3)))

  def test_starting_points_never_before_whats_on_the_device(self):
    drive, boot = self.make(f"{NEW}--0/qlog.zst"), self.make(f"boot/{NEW_BOOT}")
    self.set(TELEMETRY, False)
    self.set(TELEMETRY, True, route_count=0, boot_count=0)  # counters set back
    self.assertFalse(self.shared(drive) or self.shared(boot))
    self.assertEqual((self.params.get(data_controls.TELEMETRY_FROM_ROUTE), self.params.get(data_controls.TELEMETRY_FROM_BOOT)),
                     (12, 7))

  def test_sunnylink_off_is_telemetry_off(self):
    old_drive = self.make(f"{OLD}--0/qlog.zst")
    self.set(SUNNYLINK, False, route_count=9)
    self.assertFalse(data_controls.telemetry_enabled(self.params))
    self.assertEqual(self.params.get(data_controls.TELEMETRY_FROM_ROUTE), NEVER)
    self.set(SUNNYLINK, True, route_count=11)
    self.assertTrue(data_controls.telemetry_enabled(self.params))
    self.assertFalse(self.shared(old_drive))
    self.assertTrue(self.shared(self.make(f"{NEW}--0/qlog.zst")))

  def test_off_by_other_means_is_followed_at_start_up(self):
    self.params.put_bool(TELEMETRY, False, block=True)  # without follow_telemetry
    self.assertFalse(self.shared(self.make(f"{OLD}--0/qlog.zst")))  # off is off at once
    data_controls.settle(self.params)
    self.assertEqual(self.params.get(data_controls.TELEMETRY_FROM_ROUTE), NEVER)

  def test_statistics_and_live_video_dont_outlast_it(self):
    stats = Path(Paths.stats_sp_root())
    stats.mkdir(parents=True, exist_ok=True)
    (stats / "0123abcd_0").write_text("gauge.test value=1")
    self.params.put_bool("IsLiveStreaming", True, block=True)
    self.set(TELEMETRY, False)
    self.assertEqual(list(stats.iterdir()), [])
    self.assertFalse(self.params.get_bool("IsLiveStreaming"))

    (stats / "0123abcd_1").write_text("gauge.test value=1")  # gathered while off, or left behind
    self.set(TELEMETRY, True)
    self.assertEqual(list(stats.iterdir()), [])

  def test_live_video_ended_before_the_starting_points_go(self):
    # a follow cut short after its first write is not taken up again, so the live video must be over by then
    class Cut(Exception):
      pass

    def put_and_cut(key, value, block=False):
      self.params.put(key, value, block=block)
      raise Cut

    cut = mock.Mock(wraps=self.params)
    cut.put.side_effect = put_and_cut
    self.params.put_bool("IsLiveStreaming", True, block=True)
    self.params.put_bool(TELEMETRY, False, block=True)
    with self.assertRaises(Cut):
      data_controls.follow_telemetry(cut)
    self.assertEqual(self.params.get(data_controls.TELEMETRY_FROM_ROUTE), NEVER)
    self.assertFalse(self.params.get_bool("IsLiveStreaming"))

  def test_comma_unaffected(self):
    path = self.make(f"{OLD}--0/qlog.zst")
    self.set(TELEMETRY, False)
    self.assertTrue(data_controls.file_shared(self.params, path, (str(self.root),)))


class TestSunnylinkProcess(TelemetryTestCase):
  """athena's handlers as sunnylinkd runs them"""

  def setUp(self):
    super().setUp()
    self.enterContext(mock.patch.object(athenad, "APPLY_DATA_CONTROLS", False))
    self.enterContext(mock.patch.object(athenad, "upload_queue", queue.PriorityQueue()))
    self.enterContext(mock.patch.object(athenad, "cur_upload_items", {}))
    self.old = self.make(f"{OLD}--0/fcamera.hevc")
    self.set(TELEMETRY, False, route_count=9)
    self.set(TELEMETRY, True, route_count=11)
    self.new = self.make(f"{NEW}--0/fcamera.hevc")

  def test_files_follow_telemetry(self):
    self.assertFalse(athenad.path_shared(self.old))
    self.assertTrue(athenad.path_shared(self.new))
    self.assertEqual(athenad.listDataDirectory(), [f"{NEW}--0/fcamera.hevc"])
    self.set(TELEMETRY, False)
    self.assertEqual(athenad.listDataDirectory(), [])

  def test_device_logs_follow_telemetry(self):
    # the starting point came after file 0, written before. Files 1 and 2 come after it, the newest still open
    for number in (0, 1, 2):
      self.device_log(number)
    self.params.put(data_controls.TELEMETRY_FROM_LOG, 1, block=True)
    self.assertEqual(athenad.get_logs_to_send_sorted(SUNNYLINK_LOG_ATTR_NAME), ["swaglog.0000000001"])
    self.assertEqual(athenad.get_logs_to_send_sorted(), ["swaglog.0000000000", "swaglog.0000000001"])  # comma's own
    self.set(TELEMETRY, False)
    self.assertEqual(athenad.get_logs_to_send_sorted(SUNNYLINK_LOG_ATTR_NAME), [])

  def test_uploader_follows_telemetry(self):
    new = self.make(f"{NEW}--0/qlog")
    self.make(f"{OLD}--0/qlog")
    uploader = Uploader("0000000000000000", str(self.root))
    self.assertEqual(sorted(fn for _, _, fn in uploader.list_upload_files(metered=False)), sorted([self.new, new]))
    self.set(TELEMETRY, False)
    self.assertEqual(list(uploader.list_upload_files(metered=False)), [])


class TestSunnylinkServices(TelemetryTestCase):
  def setUp(self):
    super().setUp()
    self.params.put_bool("EnableSunnylinkUploader", True, block=True)
    for module in ("openpilot.system.manager.process_config", "openpilot.sunnypilot.sunnylink.utils"):
      self.enterContext(mock.patch(f"{module}.sunnylink_ready", return_value=True))

  def test_uploader_and_settings_backup_only_with_telemetry(self):
    # the uploader's process is listed only when the manager runs from its own folder, so its condition is checked here
    self.assertTrue(managed_processes["backup_manager"].should_run(False, self.params, None))
    self.assertTrue(process_config.use_sunnylink_uploader_shim(False, self.params, None))
    self.set(TELEMETRY, False)
    self.assertFalse(managed_processes["backup_manager"].should_run(False, self.params, None))
    self.assertFalse(process_config.use_sunnylink_uploader_shim(False, self.params, None))

  def test_statistics_process_runs_always(self):
    # as comma's. If it were stopped, what the other processes send it would wait in their senders and arrive once it runs again
    for key, on in ((TELEMETRY, True), (TELEMETRY, False), (SUNNYLINK, False)):
      self.set(key, on)
      self.assertTrue(managed_processes["statsd_sp"].should_run(False, self.params, None))


class TestSunnylinkStatistics(TelemetryTestCase):
  """sunnylink's statsd, running throughout as on the device, fed by the senders the other processes use.
  Each end has a zmq context of its own, as in its own process. statsd ends its context when it stops, which waits for
  every socket on it, and ending one context from two threads at once aborts the process"""
  def setUp(self):
    super().setUp()
    self.params.put("SunnylinkDongleId", "0123456789abcdef", block=True)  # registered, so ready for statistics
    self.params.put_bool(SUNNYLINK, True, block=True)
    socket = f"ipc://{self.enterContext(tempfile.TemporaryDirectory())}/stats"
    self.enterContext(mock.patch.object(sunnylink_statsd, "STATS_SOCKET", socket))
    self.enterContext(mock.patch.object(sunnylink_statsd, "STATS_FLUSH_TIME_S", 0.3))
    self.stretches = 0
    self.stretch_started = threading.Condition()
    test = self

    class Counted(data_controls.OnThroughout):
      def start(self):
        with test.stretch_started:
          test.stretches += 1
          test.stretch_started.notify_all()
        super().start()

    self.enterContext(mock.patch.object(data_controls, "OnThroughout", Counted))
    self.sender = StatLogSP(intercept=False)
    self.sender.stats_socket = f"{socket}_sp"
    with mock.patch.object(zmq.Context, "instance", return_value=zmq.Context()):
      self.sender.connect()
    self.addCleanup(self.close_sender)

  def close_sender(self):
    sock, zctx = self.sender.sock, self.sender.zctx
    assert sock is not None and zctx is not None
    sock.close(linger=0)
    zctx.term()
    self.sender.sock = self.sender.zctx = None

  def flushes(self, count: int):
    """Waits for statsd to flush this many times: each flush ends with the start of its next stretch"""
    with self.stretch_started:
      wanted = self.stretches + count
      self.assertTrue(self.stretch_started.wait_for(lambda: self.stretches >= wanted, timeout=30), "statsd flushes no more")

  def written(self) -> str:
    return "".join(path.read_text() for path in Path(Paths.stats_sp_root()).glob("*"))

  def gather(self, before: str, change, after: str) -> str:
    """statsd running while statistics named before are sent, then change() made, then one named after. What it wrote"""
    end = threading.Event()
    thread = threading.Thread(target=sunnylink_statsd.stats_main, args=(end,), daemon=True)
    with mock.patch.object(sunnylink_statsd.zmq.Context, "instance", return_value=zmq.Context()):
      thread.start()
      try:
        self.flushes(1)  # its first stretch has started
        self.sender.raw("sunnypilot.car_params", {"carFingerprint": before.upper()})
        self.sender.gauge(f"{before}_gauge", 1)
        self.flushes(3)  # flushed before the change
        change()
        self.flushes(1)  # the stretch the change came in is over
        self.sender.gauge(f"{after}_gauge", 2)
        self.flushes(3)
      finally:
        end.set()
        thread.join(timeout=30)
    self.assertFalse(thread.is_alive())
    return self.written()

  def test_nothing_gathered_while_off_goes_later(self):
    self.set(TELEMETRY, False)
    written = self.gather("while_off", lambda: self.set(TELEMETRY, True), "while_on")
    assert "while_on_gauge" in written
    self.assertNotIn("while_off_gauge", written)
    self.assertNotIn("WHILE_OFF", written)

  def test_nothing_gathered_before_sunnylink_is_ready_goes_later(self):
    self.params.remove("SunnylinkDongleId")  # telemetry on, but not registered yet
    written = self.gather("before_ready", lambda: self.params.put("SunnylinkDongleId", "0123456789abcdef", block=True), "once_ready")
    assert "once_ready_gauge" in written
    self.assertNotIn("before_ready_gauge", written)
    self.assertNotIn("BEFORE_READY", written)
