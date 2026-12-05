"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import unittest

from openpilot.selfdrive.ui.sunnypilot.mici.widgets.owntracks_toggle import age_text, short_status

NOW = 1767225600.0


class TestOwnTracksToggleText(unittest.TestCase):
  def test_age_text(self):
    self.assertEqual(age_text(0), "just now")
    self.assertEqual(age_text(59), "just now")
    self.assertEqual(age_text(60), "1 min ago")
    self.assertEqual(age_text(3599), "59 min ago")
    self.assertEqual(age_text(3600), "1 h ago")
    self.assertEqual(age_text(47 * 3600), "47 h ago")
    self.assertEqual(age_text(3 * 86400), "3 days ago")

  def test_short_status(self):
    self.assertEqual(short_status("", None, NOW), "starting")
    self.assertEqual(short_status("connected", int(NOW - 120), NOW), "connected · 2 min ago")
    self.assertEqual(short_status("idle", int(NOW - 7200), NOW), "idle · 2 h ago")
    self.assertEqual(short_status("sending, 12 queued", int(NOW - 5), NOW), "sending, 12 queued · just now")
    self.assertEqual(short_status("connected", None, NOW), "connected")
    # the detail after ":" stays in sunnylink, the toggle shows the headline
    self.assertEqual(short_status("not configured: edit /data/owntracks/config.toml", None, NOW), "not configured")
    self.assertEqual(short_status("config error: port must be 1-65535", int(NOW - 60), NOW), "config error")
    # at most two parts, and no age while the link is down
    self.assertEqual(short_status("offline, 3 queued, waiting for GPS (unencrypted)", int(NOW - 60), NOW), "offline, 3 queued")
    self.assertEqual(short_status("connected", int(NOW + 30), NOW), "connected · just now")  # clock stepped back


if __name__ == "__main__":
  unittest.main()
