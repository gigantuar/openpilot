"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import unittest

from openpilot.selfdrive.ui.sunnypilot.mici.widgets.owntracks_toggle import short_status


class TestOwnTracksToggleText(unittest.TestCase):
  def test_short_status(self):
    self.assertEqual(short_status(""), "starting")
    self.assertEqual(short_status("connected"), "connected")
    self.assertEqual(short_status("idle"), "idle")
    self.assertEqual(short_status("sending, 12 queued"), "sending, 12 queued")
    # the detail after ":" stays in the full status, the toggle shows the headline
    self.assertEqual(short_status("not configured: edit /data/owntracks/config.toml"), "not configured")
    self.assertEqual(short_status("config error: port must be 1-65535"), "config error")
    # at most two parts
    self.assertEqual(short_status("offline, 3 queued, waiting for GPS (unencrypted)"), "offline, 3 queued")
    self.assertEqual(short_status("connected, broker refused reports"), "connected, broker refused reports")

if __name__ == "__main__":
  unittest.main()
