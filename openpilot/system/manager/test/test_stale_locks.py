import os
import shutil
from pathlib import Path

from openpilot.common.hardware.hw import Paths
from openpilot.common.test import OpenpilotTestCase
import openpilot.system.manager.manager as manager


class TestStaleLocks(OpenpilotTestCase):
  def test_start_up_clears_locks_left_by_a_power_cut(self):
    # the last segment of a drive cut off mid-segment, where loggerd's and the encoders' locks are still there
    segment = Path(Paths.log_root()) / "0000000a--0123456789--31"
    segment.mkdir(parents=True)
    for name in ("rlog.lock", "fcamera.hevc.lock", "rlog.zst", "fcamera.hevc"):
      (segment / name).touch()

    os.environ['PREPAREONLY'] = '1'
    manager.main()

    assert sorted(os.listdir(segment)) == ["fcamera.hevc", "rlog.zst"]

  def test_start_up_without_a_log_folder(self):
    shutil.rmtree(Paths.log_root(), ignore_errors=True)  # a new device, nothing recorded yet
    os.environ['PREPAREONLY'] = '1'
    manager.main()
