import queue
import threading
from dataclasses import asdict
from unittest import mock

from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot.sunnylink.athena import sunnylinkd
from openpilot.system.athena import athenad


def item(url: str, upload_id: str) -> athenad.UploadItem:
  return athenad.UploadItem("qlog.zst", url, {}, 0, upload_id)


class TestUploadQueue(OpenpilotTestCase):
  def setUp(self):
    self.params = Params()
    # process-wide settings stay as athenad has them, whatever sunnylinkd switches them to
    self.enterContext(mock.patch.object(athenad.UploadQueueCache, "param", "AthenadUploadQueue"))
    self.enterContext(mock.patch.object(athenad, "APPLY_DATA_CONTROLS", True))
    self.comma = item("https://comma.invalid/upload", "comma")
    self.sunnylink = item("https://sunnylink.invalid/upload", "sunnylink")
    self.params.put("AthenadUploadQueue", [asdict(self.comma)], block=True)
    self.params.put("SunnylinkUploadQueue", [asdict(self.sunnylink)], block=True)

  def start_sunnylinkd(self) -> queue.PriorityQueue:
    pending: queue.PriorityQueue = queue.PriorityQueue()
    for name in ("set_core_affinity", "SunnylinkApi", "update_car_list_param"):
      self.enterContext(mock.patch.object(sunnylinkd, name))
    self.enterContext(mock.patch.object(sunnylinkd, "sunnylink_need_register", return_value=False))
    self.enterContext(mock.patch.object(sunnylinkd, "sunnylink_ready", return_value=True))
    self.enterContext(mock.patch.object(sunnylinkd, "upload_queue", pending))
    stop = threading.Event()
    stop.set()  # restore the queue, then stop before connecting
    sunnylinkd.main(stop)
    return pending

  def test_sunnylinkd_restores_only_its_own_uploads(self):
    pending = self.start_sunnylinkd()
    assert [i.id for i in pending.queue] == ["sunnylink"]

  def test_each_daemon_saves_under_its_own_name(self):
    self.start_sunnylinkd()
    self.enterContext(mock.patch.object(athenad, "upload_queue", queue.PriorityQueue()))
    self.enterContext(mock.patch.object(athenad, "cur_upload_items", {}))
    athenad.UploadQueueCache.cache(athenad.upload_queue)  # sunnylink's queue is now empty
    assert self.params.get("SunnylinkUploadQueue") == []
    assert self.params.get("AthenadUploadQueue") == [asdict(self.comma)]
