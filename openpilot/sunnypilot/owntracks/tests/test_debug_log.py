"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import os
import tempfile
import unittest
from unittest import mock

from openpilot.sunnypilot.owntracks import debug_log
from openpilot.sunnypilot.owntracks.debug_log import log


class TestDebugLog(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.path = os.path.join(self.tmp.name, debug_log.LOG_NAME)

  def tearDown(self):
    debug_log.configure(self.tmp.name, False)
    self.tmp.cleanup()

  def read(self, path=None) -> str:
    with open(path or self.path, encoding="utf-8") as f:
      return f.read()

  def test_off_by_default_writes_nothing(self):
    log.info("not written")
    self.assertFalse(os.path.exists(self.path))

  def test_on_then_off(self):
    debug_log.configure(self.tmp.name, True)
    log.info("first")
    log.getChild("paho").debug("from the MQTT client")
    debug_log.configure(self.tmp.name, False)
    log.info("after")
    text = self.read()
    assert "first" in text
    assert "owntracks.paho: from the MQTT client" in text
    assert "debug log off" in text
    self.assertNotIn("after", text)  # and the file stays, to be read afterwards

  def test_size_is_capped(self):
    with mock.patch.object(debug_log, "MAX_BYTES", 2000):
      debug_log.configure(self.tmp.name, True)
      for i in range(500):
        log.info("line %d %s", i, "x" * 40)
    self.assertEqual(sorted(os.listdir(self.tmp.name)), [debug_log.LOG_NAME, debug_log.LOG_NAME + ".1"])
    for name in os.listdir(self.tmp.name):
      self.assertLessEqual(os.path.getsize(os.path.join(self.tmp.name, name)), 2000)
    assert "line 499" in self.read()

  def test_follows_the_folder(self):
    other = os.path.join(self.tmp.name, "other")
    os.makedirs(other)
    debug_log.configure(self.tmp.name, True)
    debug_log.configure(other, True)
    log.info("here")
    assert "here" in self.read(os.path.join(other, debug_log.LOG_NAME))
    self.assertNotIn("here", self.read())
    debug_log.configure(other, False)


if __name__ == "__main__":
  unittest.main()
