"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import unittest

from openpilot.sunnypilot.owntracks.catchup import Catchup, CatchupNotice


class TestCatchup(unittest.TestCase):
  def test_live_report_stays_quiet(self):
    state = Catchup()
    state.update(0, confirmed=True, sending=True, now=20.)
    self.assertEqual(state.completed_at, 0.)
    self.assertFalse(state.syncing)

  def test_backlog_waits_for_confirm_and_resumes_after_interruption(self):
    state = Catchup()
    state.mark_buffered()
    state.update(6, False, True, 10.)
    self.assertFalse(state.syncing)
    state.update(5, True, True, 11.)
    self.assertTrue(state.syncing)
    state.update(5, False, False, 12.)
    self.assertFalse(state.syncing)
    state.update(4, True, True, 13.)
    self.assertTrue(state.syncing)
    state.update(0, True, True, 14.)
    self.assertFalse(state.syncing)
    self.assertEqual(state.completed_at, 14.)
    state.mark_buffered()
    self.assertEqual(state.completed_at, 0.)
    state.update(0, False, True, 15.)
    self.assertEqual(state.completed_at, 0.)


class TestCatchupNotice(unittest.TestCase):
  def test_syncing_count(self):
    self.assertEqual(CatchupNotice().text(3, 0., True, 10.), "OwnTracks syncing • 3 left")

  def test_completion_shows_for_five_seconds_from_when_it_can_be_seen(self):
    notice = CatchupNotice()
    # first asked 3 s after completing (the car was faster until then), and shown from then on
    self.assertEqual(notice.text(0, 10., True, 13.), "OwnTracks caught up")
    self.assertEqual(notice.text(0, 10., True, 17.9), "OwnTracks caught up")
    self.assertEqual(notice.text(0, 10., True, 18.), "")

  def test_stale_completion_not_announced(self):
    self.assertEqual(CatchupNotice().text(0, 10., True, 70.), "")
    self.assertEqual(CatchupNotice().text(0, 0., True, 5.), "")

  def test_qos_zero(self):
    self.assertEqual(CatchupNotice().text(0, 12., False, 12.), "OwnTracks queue sent")
