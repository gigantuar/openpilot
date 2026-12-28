"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import json
import os
import tempfile
import unittest
from unittest import mock

from openpilot.sunnypilot.owntracks import report_queue
from openpilot.sunnypilot.owntracks.report_queue import ReportQueue


def report(i: int) -> dict:
  return {"_type": "location", "lat": 0.0, "lon": 0.0, "tst": 1767225600 + i, "n": i}


def numbers(entries) -> list[int]:
  return [json.loads(e.payload)["n"] for e in entries]


class TestReportQueue(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.path = os.path.join(self.tmp.name, "queue")

  def tearDown(self):
    self.tmp.cleanup()

  def test_order_and_confirm(self):
    q = ReportQueue(self.path, 10_000_000)
    for i in range(5):
      q.append(report(i))
    self.assertEqual(q.pending(), 5)
    sent = q.next_unsent(3)
    self.assertEqual(numbers(sent), [0, 1, 2])
    self.assertEqual(numbers(q.next_unsent(10)), [3, 4])  # after those in flight
    self.assertEqual(q.next_unsent(10), [])
    q.confirm(sent[1])  # out of order, so the marker waits for 0
    self.assertEqual(q.pending(), 5)
    q.confirm(sent[0])
    self.assertEqual(q.pending(), 3)

  def test_unconfirmed_survive_restart(self):
    q = ReportQueue(self.path, 10_000_000)
    for i in range(4):
      q.append(report(i))
    sent = q.next_unsent(4)
    q.confirm(sent[0])
    q.confirm(sent[1])
    q = ReportQueue(self.path, 10_000_000)  # restart, with 2 and 3 never confirmed
    self.assertEqual(q.pending(), 2)
    q.append(report(4))
    self.assertEqual(numbers(q.next_unsent(10)), [2, 3, 4])

  def test_requeue_inflight_sends_again(self):
    q = ReportQueue(self.path, 10_000_000)
    for i in range(3):
      q.append(report(i))
    q.confirm(q.next_unsent(1)[0])
    q.next_unsent(10)
    q.requeue_inflight()
    self.assertEqual(numbers(q.next_unsent(10)), [1, 2])

  def test_new_reports_sent_after_starts_with_nothing_to_send(self):
    # A start that makes no report deletes the last file once it's fully confirmed, while the marker
    # still names it. New files must still come after it, or new reports are never sent.
    for starts_with_reports in (1, 3):
      with self.subTest(starts_with_reports=starts_with_reports):
        path = os.path.join(self.tmp.name, f"queue{starts_with_reports}")
        for i in range(starts_with_reports):  # each start writes to a new file
          q = ReportQueue(path, 10_000_000)
          q.append(report(i))
          q.confirm(q.next_unsent(1)[0])
        ReportQueue(path, 10_000_000)  # parked with nothing to report, so the confirmed file is deleted
        ReportQueue(path, 10_000_000)
        q = ReportQueue(path, 10_000_000)
        q.append(report(10))
        self.assertEqual(q.pending(), 1)
        sent = q.next_unsent(10)
        self.assertEqual(numbers(sent), [10])
        q.confirm(sent[0])
        self.assertEqual(q.pending(), 0)
        q = ReportQueue(path, 10_000_000)
        self.assertEqual(q.pending(), 0)

  def test_confirmed_files_deleted(self):
    with mock.patch.object(report_queue, "MAX_FILE_BYTES", 200):
      q = ReportQueue(self.path, 10_000_000)
      for i in range(12):
        q.append(report(i))
      self.assertGreater(len(q._files()), 2)
      for entry in q.next_unsent(12):
        q.confirm(entry)
    self.assertEqual(q.pending(), 0)
    self.assertEqual(q._files(), [])  # nothing the broker already has stays on disk

  def test_reports_after_everything_was_confirmed(self):
    q = ReportQueue(self.path, 10_000_000)
    q.append(report(0))
    q.confirm(q.next_unsent(1)[0])
    self.assertEqual(q._files(), [])
    q.append(report(1))  # starts a new file
    self.assertEqual(q.pending(), 1)
    self.assertEqual(numbers(q.next_unsent(10)), [1])
    q = ReportQueue(self.path, 10_000_000)  # restart, with the marker naming the file that was deleted
    self.assertEqual(q.pending(), 1)
    sent = q.next_unsent(10)
    self.assertEqual(numbers(sent), [1])
    q.confirm(sent[0])
    self.assertEqual((q.pending(), q._files()), (0, []))
    q.append(report(2))
    self.assertEqual(numbers(q.next_unsent(10)), [2])

  def test_size_limit_drops_whole_oldest_files(self):
    with mock.patch.object(report_queue, "MAX_FILE_BYTES", 300):
      q = ReportQueue(self.path, 1000)
      for i in range(40):
        q.append(report(i))
      total = sum(os.path.getsize(os.path.join(self.path, n)) for n in q._files())
      self.assertLessEqual(total, 1000 + 300)
      self.assertGreater(q.dropped, 0)
      self.assertEqual(q.pending(), 40 - q.dropped)
      sent = numbers(q.next_unsent(100))
      self.assertEqual(sent, list(range(q.dropped, 40)))  # the newest survive, in order

  def test_damaged_line_skipped(self):
    os.makedirs(self.path)
    with open(os.path.join(self.path, "0000000001.jsonl"), "w") as f:
      f.write(json.dumps(report(0)) + "\n{broken\n" + json.dumps(report(1)) + "\n{\"partial\": ")
    q = ReportQueue(self.path, 10_000_000)
    q.append(report(2))
    sent = q.next_unsent(10)
    self.assertEqual(numbers(sent), [0, 1, 2])
    for entry in sent:
      q.confirm(entry)
    self.assertEqual(q.pending(), 0)

  def test_damaged_marker_resends_all(self):
    q = ReportQueue(self.path, 10_000_000)
    q.append(report(0))
    q.append(report(1))
    q.confirm(q.next_unsent(1)[0])  # its file stays while the second report waits in it
    with open(os.path.join(self.path, report_queue.MARKER), "w") as f:
      f.write("{")
    q = ReportQueue(self.path, 10_000_000)
    # without a readable marker, everything still on disk goes out again, a duplicate rather than a lost report
    self.assertEqual(numbers(q.next_unsent(10)), [0, 1])


if __name__ == "__main__":
  unittest.main()
