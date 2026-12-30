"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import unittest
from types import SimpleNamespace
from unittest import mock

import raylib_nb as rl

from openpilot.common.constants import CV
from openpilot.selfdrive.ui.sunnypilot.mici.onroad import parked_notices
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.parked_notices import ParkedNotices

AREA = rl.Rectangle(0, 0, 464, 240)
LETTER = 10  # px, the width of every letter in these tests, so 36 fit on a line


class FakeSubMaster:
  def __init__(self, **messages):
    self.messages = messages

  def __getitem__(self, service):
    return self.messages[service]

  def update(self, timeout=0):
    pass

  def all_checks(self, services):
    return all(s in self.messages for s in services)


class TestParkedNotices(unittest.TestCase):
  def setUp(self):
    self.car = FakeSubMaster(carState=SimpleNamespace(vEgo=0.))
    self.enterContext(mock.patch.object(parked_notices, "ui_state", SimpleNamespace(sm=self.car)))
    self.banners = self.enterContext(mock.patch.object(parked_notices.rl, "draw_rectangle_rounded"))
    self.drawn = self.enterContext(mock.patch.object(parked_notices, "gui_label"))
    self.enterContext(mock.patch.object(parked_notices, "text_width", lambda text: LETTER * len(text)))
    self.now = self.enterContext(mock.patch.object(parked_notices.time, "monotonic", return_value=100.))
    self.notices = ParkedNotices()
    self.services = FakeSubMaster(ownTracksCatchup=SimpleNamespace(remaining=4, completedAt=0., acknowledged=True))
    self.enterContext(mock.patch.object(self.notices, "_sm", self.services))

  def shown(self, mph: float = 0., alert: bool = False) -> list[str]:
    if "carState" in self.car.messages:
      self.car["carState"].vEgo = mph / CV.MS_TO_MPH
    self.drawn.reset_mock()
    self.banners.reset_mock()
    self.notices.render(AREA, alert)
    return [c.args[1] for c in self.drawn.call_args_list]

  def shown_as(self, *texts: str) -> tuple[list[str], list[rl.Rectangle], list[rl.Rectangle]]:
    """The lines drawn for these notices, the rectangle of each line and the rectangle of each banner"""
    with mock.patch.object(ParkedNotices, "texts", return_value=list(texts)):
      lines = self.shown()
    return lines, [c.args[0] for c in self.drawn.call_args_list], [c.args[0] for c in self.banners.call_args_list]

  def test_shown_only_slow_and_without_alerts(self):
    self.assertEqual(self.shown(9.9), ["OwnTracks syncing • 4 left"])
    self.assertEqual(self.shown(-9.9), ["OwnTracks syncing • 4 left"])  # rolling back
    self.assertEqual(self.shown(10.), [])
    self.assertEqual(self.shown(-12.), [])  # reversing fast
    self.assertEqual(self.shown(0., alert=True), [])

  def test_nothing_without_the_services(self):
    del self.car.messages["carState"]
    self.assertEqual(self.shown(), [])
    self.car.messages["carState"] = SimpleNamespace(vEgo=0.)
    self.services.messages.clear()  # the reporting process isn't running
    self.assertEqual(self.shown(), [])

  def test_completion_waits_until_it_can_be_seen(self):
    self.services.messages["ownTracksCatchup"] = SimpleNamespace(remaining=0, completedAt=90., acknowledged=True)
    self.assertEqual(self.shown(30.), [])  # finished 10 s ago, still driving
    self.now.return_value = 120.
    self.assertEqual(self.shown(5.), ["OwnTracks caught up"])
    self.now.return_value = 125.
    self.assertEqual(self.shown(5.), [])

  def test_backup_notice_above_owntracks(self):
    self.services.messages["rsyncBackupState"] = SimpleNamespace(phase="copying", remainingSegments=37, completedAt=0.)
    self.assertEqual(self.shown(), ["OwnTracks syncing • 4 left", "Backing up drive • 37 left"])

  def test_second_line_only_when_needed(self):
    one_line, two_lines = parked_notices.BANNER_HEIGHT, parked_notices.BANNER_HEIGHT + parked_notices.LINE_HEIGHT
    for text, lines in [
      ("x" * 32 + " • y", ["x" * 32 + " • y"]),  # 36 letters fit
      ("x" * 33 + " • y", ["x" * 33, "y"]),  # one more doesn't
      ("OwnTracks syncing somewhere • 1234 left", ["OwnTracks syncing somewhere", "1234 left"]),
      ("OwnTracks waiting for the very last report", ["OwnTracks waiting for", "the very last report"]),  # the most even split
      ("one two three-four-five-six-seven-eight-nine", ["one two", "three-four-five-six-seven-eight-nine"]),
      ("onewordthatistoolongforthebanneronitsown", ["onewordthatistoolongforthebanneronitsown"]),  # cut short when drawn
    ]:
      drawn, line_rects, (banner,) = self.shown_as(text)
      self.assertEqual(drawn, lines)
      self.assertEqual(banner.height, one_line if len(lines) == 1 else two_lines)
      # the lines share the banner's height between them, top to bottom
      self.assertEqual([r.y for r in line_rects], [banner.y + n * banner.height / len(lines) for n in range(len(lines))])
      self.assertEqual({(r.x, r.width, r.height) for r in line_rects}, {(banner.x, banner.width, banner.height / len(lines))})

  def test_stacked_from_the_bottom(self):
    _, _, (first, second) = self.shown_as("first", "a second notice that takes two lines • 5 left")
    self.assertEqual(first.y + first.height, AREA.height - parked_notices.BANNER_BOTTOM)
    self.assertEqual(second.y + second.height, first.y - parked_notices.BANNER_GAP)
    self.assertGreater(second.height, first.height)

  def test_two_notices_of_two_lines_fit_the_screen(self):
    _, _, banners = self.shown_as("a first notice that takes two lines • 5 left", "a second notice that takes two lines • 5 left")
    self.assertEqual(len(banners), 2)
    self.assertGreaterEqual(min(b.y for b in banners), AREA.y)

  def test_corners_stay_the_same_on_a_taller_banner(self):
    self.shown_as("short", "a second notice that takes two lines • 5 left")
    radii = [c.args[1] * c.args[0].height / 2 for c in self.banners.call_args_list]  # roundness is a share of the height
    self.assertAlmostEqual(radii[0], radii[1])


if __name__ == "__main__":
  unittest.main()
