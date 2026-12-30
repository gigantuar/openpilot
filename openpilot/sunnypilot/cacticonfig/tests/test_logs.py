"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import contextlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import urlencode

from openpilot.common.hardware.hw import Paths
from openpilot.sunnypilot.cacticonfig import logs
from openpilot.sunnypilot.cacticonfig.tests.test_changes import ChangesTestCase

T = 1_800_000_000.  # a time for the first line. Each later one is a second on


def line(at: float, text: Any, level: str = "INFO", daemon: str = "manager", **more) -> str:
  message = {"msg$s": text} if isinstance(text, str) else {"msg": text}
  return json.dumps(message | {"ctx": {"daemon": daemon, "version": "1"}, "level": level, "levelnum": logs.LEVELS[level], "name": "swaglog",
                               "filename": "a_file.py", "lineno": 12, "funcName": "a_function", "created": T + at} | more)


class Listed:
  """An entry of a folder's listing, whose file may be gone by the time it is looked at."""
  def __init__(self, entry: os.DirEntry, gone: bool):
    self.name, self.path, self.entry, self.gone = entry.name, entry.path, entry, gone

  def is_file(self, **how: Any) -> bool:
    return self.entry.is_file(**how)

  def stat(self, **how: Any) -> os.stat_result:
    if self.gone:
      raise FileNotFoundError(self.path)
    return self.entry.stat(**how)


def one_gone(scandir: Any, name: str) -> Any:
  @contextlib.contextmanager
  def listing(folder: Any) -> Any:
    with scandir(folder) as entries:
      yield [Listed(entry, entry.name == name) for entry in entries]
  return listing


class LogsTestCase(ChangesTestCase):
  def read(self, name: str, **query) -> dict[str, Any]:
    answer = self.get(f"{logs.PATH}{name}?{urlencode(query)}", session=self.session)
    self.assertEqual(answer.status, 200, answer.text)
    return answer.json

  def texts(self, name: str, **query) -> list[str]:
    return [entry["text"] for entry in self.read(name, **query)["entries"]]


class TestDeviceLog(LogsTestCase):
  def write(self, number: int, *lines: str, whole: bool = True, mode: str = "w") -> None:
    os.makedirs(Paths.swaglog_root(), exist_ok=True)
    with open(self.path(number), mode) as f:
      f.write("\n".join(lines) + ("\n" if whole else ""))

  def path(self, number: int) -> str:
    return os.path.join(Paths.swaglog_root(), f"swaglog.{number:010}")

  def three_files(self) -> None:
    self.write(7, line(0, "started"), line(1, "the car was seen", daemon="card"))
    self.write(8, line(2, "something is odd", "WARNING", "card"), line(3, "all is well"),
               line(4, "it broke", "ERROR", "modeld", exc_info="Traceback:\n  ValueError: no"))
    self.write(10, line(5, "back again"), line(6, {"event$s": "a thing happened", "count$i": 3}, daemon="ui"))

  def test_the_newest_first_through_every_file(self):
    self.three_files()
    answer = self.read("device")
    self.assertEqual([entry["text"] for entry in answer["entries"]],
                     ['{"event": "a thing happened", "count": 3}', "back again", "it broke", "all is well", "something is odd", "the car was seen", "started"])
    self.assertEqual(answer["entries"][2], {"time": T + 4, "level": 40, "source": "modeld", "text": "it broke", "where": "a_file.py:12 a_function",
                                            "trace": "Traceback:\n  ValueError: no"})
    self.assertEqual((answer["older"], answer["sources"], answer["searched_to"], answer["files"]), (None, ["card", "manager", "modeld", "ui"], T, 3))
    self.assertEqual(self.get(f"{logs.PATH}device").status, 401)

  def test_nothing_logged_yet(self):
    answer = self.read("device")
    self.assertEqual((answer["entries"], answer["older"], answer["newer"], answer["sources"]), ([], None, "0:0", []))

  def test_by_level_process_and_words(self):
    self.three_files()
    self.assertEqual(self.texts("device", level=30), ["it broke", "something is odd"])
    self.assertEqual(self.texts("device", level=40), ["it broke"])
    self.assertEqual(self.texts("device", source="card"), ["something is odd", "the car was seen"])
    self.assertEqual(self.texts("device", q="THE  seen"), ["the car was seen"])
    self.assertEqual(self.texts("device", q="valueerror"), ["it broke"])  # in an error's traceback too
    self.assertEqual(self.texts("device", q="a_function odd"), ["something is odd"])  # and where it was reported
    self.assertEqual(self.texts("device", q="well", source="card"), [])
    self.assertEqual(self.read("device", source="card")["sources"], ["card", "manager", "modeld", "ui"])  # every process seen, for the choice

  def test_a_part_at_a_time(self):
    self.three_files()
    seen, older, parts = [], "", 0
    while older is not None:
      answer = self.read("device", limit=2, **({"before": older} if older else {}))
      self.assertEqual("newer" in answer, not older)
      seen += [entry["text"] for entry in answer["entries"]]
      older, parts = answer["older"], parts + 1
      self.assertLessEqual(len(answer["entries"]), 2)
    self.assertEqual(seen, self.texts("device"))  # none twice, none left out
    self.assertEqual(parts, 4)

  def test_following_what_is_written(self):
    self.three_files()
    newer = self.read("device")["newer"]
    self.assertEqual(self.read("device", after=newer), {"entries": [], "newer": newer, "gap": False})
    slow = line(8, "written in two goes")
    self.write(10, line(7, "one more"), slow[:60], whole=False, mode="a")
    answer = self.read("device", after=newer)
    self.assertEqual([entry["text"] for entry in answer["entries"]], ["one more"])  # a line still being written waits
    self.assertEqual(self.texts("device")[0], "one more")
    self.write(10, slow[60:], mode="a")
    self.write(11, line(9, "in a new file", "WARNING"), line(10, "and its second"))
    again = self.read("device", after=answer["newer"])
    self.assertEqual([entry["text"] for entry in again["entries"]], ["and its second", "in a new file", "written in two goes"])  # and comes whole
    self.assertEqual(self.texts("device", after=newer, level=30), ["in a new file"])
    self.assertEqual(self.read("device", after=again["newer"])["entries"], [])
    self.assertEqual(len(self.read("device", after="0:0")["entries"]), 11)

  def test_following_after_a_long_while_gives_the_newest_and_says_so(self):
    for number in range(1, 7):
      self.write(number, line(number, f"line {number}"), line(number + .5, f"line {number} and a half"))
    with mock.patch.object(logs, "FOLLOWED", 2):
      answer = self.read("device", after="1:0")
      self.assertEqual(([entry["text"] for entry in answer["entries"]], answer["newer"], answer["gap"]),
                       (["line 6 and a half", "line 6", "line 5 and a half", "line 5"], f"6:{os.path.getsize(self.path(6))}", True))
      self.assertFalse(self.read("device", after="5:0")["gap"])
    with mock.patch.object(logs, "MOST", 3):
      answer = self.read("device", after="5:0")
      self.assertEqual(([entry["text"] for entry in answer["entries"]], answer["gap"]), (["line 6 and a half", "line 6", "line 5 and a half"], True))
      self.assertFalse(self.read("device", after="6:0")["gap"])

  def test_up_to_a_time(self):
    self.three_files()
    answer = self.read("device", until=T + 3.5)
    self.assertEqual([entry["text"] for entry in answer["entries"]], ["all is well", "something is odd", "the car was seen", "started"])
    assert "newer" not in answer  # nothing to follow from there
    self.assertEqual(self.texts("device", until=T + 0.5), ["started"])
    self.assertEqual(self.texts("device", until=T - 1), [])
    self.assertEqual(self.texts("device", until=T + 100), self.texts("device"))

  def test_lines_that_arent_log_lines(self):
    self.write(3, "not json", '["a list"]', "", line(0, "x" * (logs.TEXT + 10)), '{"msg$s": "bare"}', "\x00\xff")
    answer = self.read("device")
    self.assertEqual([entry["text"][:6] for entry in answer["entries"]], ["bare", "xxxxxx"])
    assert answer["entries"][1]["text"].endswith("… (10 more characters)")
    self.assertEqual(answer["entries"][0], {"time": 0., "level": 0, "source": "", "text": "bare", "where": "", "trace": ""})
    for name in ("swaglog", "swaglog.txt", "swaglog.-1", "other.0000000001"):  # not the log's files
      Path(Paths.swaglog_root(), name).write_text(line(1, "elsewhere") + "\n")
    self.assertEqual(len(self.read("device")["entries"]), 2)

  def test_a_long_search_goes_on_when_asked(self):
    for number in range(1, 7):
      self.write(number, line(number, "the needle" if number == 1 else "hay"))
    with mock.patch.object(logs, "SCAN", 300):  # each file is some 230 bytes
      answer = self.read("device", q="needle")
      self.assertEqual((answer["entries"], answer["older"], answer["searched_to"]), ([], f"4:{10 ** 9}", T + 5))
      found, searches = [], 1
      while answer["older"] is not None:
        answer = self.read("device", q="needle", before=answer["older"])
        found += [entry["text"] for entry in answer["entries"]]
        searches += 1
    self.assertEqual((found, searches), (["the needle"], 3))

  def test_what_isnt_asked_properly(self):
    for query, words in (({"before": "x"}, "isn't a mark"), ({"after": "1:2:3"}, "isn't a mark"), ({"after": "-1:0"}, "isn't a mark"),
                         ({"level": "high"}, "level has to be a number"), ({"level": "51"}, "level"), ({"limit": "0"}, "limit"),
                         ({"limit": str(logs.MOST + 1)}, "limit"), ({"until": "nan"}, "until"), ({"until": "-5"}, "until")):
      self.refused(self.get(f"{logs.PATH}device?{urlencode(query)}", session=self.session), 400, words)
    self.assertEqual(self.get(f"{logs.PATH}everything", session=self.session).status, 404)
    self.assertEqual(self.post(f"{logs.PATH}device", {}, session=self.session).status, 404)  # only read


def journal_line(number: int, message: Any = None, priority: Any = 6, **more) -> str:
  return json.dumps({"__CURSOR": f"s=abc;i={number:x}", "__REALTIME_TIMESTAMP": str(int((T + number) * 1e6)), "PRIORITY": str(priority),
                     "MESSAGE": f"message {number}" if message is None else message, "SYSLOG_IDENTIFIER": "kernel", "_PID": "1"} | more)


class TestJournal(LogsTestCase):
  def setUp(self):
    super().setUp()
    self.commands: list[list[str]] = []
    self.output: Any = ""

    def run(command: list[str], **how):
      self.commands.append(command)
      self.assertEqual((how["timeout"], how["check"], how.get("shell", False)), (logs.TIMEOUT, False, False))
      if isinstance(self.output, Exception):
        raise self.output
      code, out, err = self.output if isinstance(self.output, tuple) else (0, self.output, "")
      return subprocess.CompletedProcess(command, code, out.encode(), err.encode())

    patch = mock.patch.object(logs.subprocess, "run", side_effect=run)
    patch.start()
    self.addCleanup(patch.stop)

  def asked(self) -> list[str]:
    self.assertEqual(self.commands[-1][:len(logs.JOURNAL)], list(logs.JOURNAL))
    return self.commands[-1][len(logs.JOURNAL):]

  def test_the_newest_first(self):
    self.output = "\n".join([journal_line(3, priority=3, SYSLOG_IDENTIFIER="", _SYSTEMD_UNIT="weston.service"), "not json", journal_line(2, [104, 105, 255]),
                             journal_line(1, priority="?", _PID="")]) + "\n"
    answer = self.read("journal")
    self.assertEqual(self.asked(), ["-n", str(logs.WINDOW), "-r"])
    self.assertEqual(answer["entries"], [
      {"time": T + 3, "level": 40, "source": "weston", "text": "message 3", "where": "weston.service pid 1", "trace": ""},
      {"time": T + 2, "level": 20, "source": "kernel", "text": "hi�", "where": "pid 1", "trace": ""},
      {"time": T + 1, "level": 20, "source": "kernel", "text": "message 1", "where": "", "trace": ""}])
    self.assertEqual((answer["newer"], answer["older"], answer["sources"], answer["searched_to"]), ("s=abc;i=3", None, ["kernel", "weston"], T + 1))
    self.assertEqual(self.get(f"{logs.PATH}journal").status, 401)

  def test_what_is_asked_of_journalctl(self):
    self.read("journal", level=30, q="words", source="kernel")
    self.assertEqual(self.asked(), ["-n", str(logs.WINDOW), "-p", "4", "-r"])  # journalctl filters by level, and the module filters by words and source
    self.read("journal", level=40)
    self.assertEqual(self.asked()[2:4], ["-p", "3"])
    self.read("journal", level=50)
    self.assertEqual(self.asked()[2:4], ["-p", "2"])
    self.read("journal", before="s=abc;i=5")
    self.assertEqual(self.asked(), ["-n", str(logs.WINDOW), "-r", "--after-cursor=s=abc;i=5"])  # backwards from the mark
    self.read("journal", after="s=abc;i=5")
    self.assertEqual(self.asked(), ["-n", str(logs.WINDOW), "--after-cursor=s=abc;i=5"])  # forwards from it
    self.read("journal", until=T + 0.4)
    self.assertEqual(self.asked(), ["-n", str(logs.WINDOW), "-r", f"--until=@{T:.0f}"])
    asked = len(self.commands)
    for query in ({"after": "s=abc --file=/etc/shadow"}, {"before": "-u x"}, {"after": "a" * 401}, {"before": "s=1;i=2\n-o cat"}):
      self.refused(self.get(f"{logs.PATH}journal?{urlencode(query)}", session=self.session), 400, "isn't a mark of the journal")
    self.assertEqual(len(self.commands), asked)  # and nothing was run

  def test_sifted_and_a_part_at_a_time(self):
    self.output = "\n".join(journal_line(number, "odd" if number % 2 else "even") for number in range(9, 0, -1))
    answer = self.read("journal", q="odd", limit=2)
    self.assertEqual(([entry["time"] - T for entry in answer["entries"]], answer["older"]), ([9, 7], "s=abc;i=7"))  # more of what was read
    self.assertEqual((self.read("journal", q="odd")["older"], self.read("journal", limit=9)["older"]), (None, None))
    with mock.patch.object(logs, "WINDOW", 9):  # as much as is read at once, so there may be more
      answer = self.read("journal", q="nothing like it")
      self.assertEqual((answer["entries"], answer["older"], answer["searched_to"]), ([], "s=abc;i=1", T + 1))
    self.assertEqual([entry["time"] - T for entry in self.read("journal", level=30)["entries"]], [])

  def test_following(self):
    self.output = "\n".join(journal_line(number) for number in (4, 5, 6))  # oldest first, as journalctl gives what comes after
    answer = self.read("journal", after="s=abc;i=3")
    self.assertEqual(([entry["time"] - T for entry in answer["entries"]], answer["newer"]), ([6, 5, 4], "s=abc;i=6"))
    assert "older" not in answer
    self.output = ""
    self.assertEqual(self.read("journal", after="s=abc;i=6"), {"entries": [], "newer": "s=abc;i=6", "sources": [], "searched_to": None})

  def test_when_there_is_no_journal_to_read(self):
    for output, words in ((FileNotFoundError(), "this machine has no system journal to read"),
                          ((1, "", "Hint: no\nFailed to open the journal"), "Failed to open the journal"),
                          ((1, "", ""), "the system journal couldn't be read"), (subprocess.TimeoutExpired("journalctl", 8), "(TimeoutExpired)")):
      self.output = output
      self.refused(self.get(f"{logs.PATH}journal", session=self.session), 409, words)


class TestConsoleAndFiles(LogsTestCase):
  def test_the_console(self):
    commands: list[list[str]] = []

    def run(command, **how):
      commands.append(command)
      missing = "-t" in command and not session
      return subprocess.CompletedProcess(command, 1 if missing else 0, b"" if missing else b"a line   \nthe last\n\n   \n", b"can't find session: comma")

    with mock.patch.object(logs.subprocess, "run", side_effect=run):
      session = True
      self.assertEqual(self.read("console"), {"text": "a line\nthe last"})
      self.assertEqual(commands, [["tmux", "capture-pane", "-p", "-J", "-S", "-1000", "-t", "comma"]])
      session = False  # openpilot's own session isn't there, so whichever is there
      self.assertEqual(self.read("console", lines=250)["text"], "a line\nthe last")
      self.assertEqual(commands[-1], ["tmux", "capture-pane", "-p", "-J", "-S", "-250"])
      for lines in ("0", "199", "5001", "-5", "many", "1e9"):
        self.refused(self.get(f"{logs.PATH}console?lines={lines}", session=self.session), 400, "lines has to be a number from 200 to 5000")
    with mock.patch.object(logs.subprocess, "run", side_effect=FileNotFoundError):
      self.refused(self.get(f"{logs.PATH}console", session=self.session), 409, "this machine has no console of openpilot to read")
    self.assertEqual(self.get(f"{logs.PATH}console").status, 401)

  def files(self) -> dict[str, list[str]]:
    return {folder["id"]: [file["id"] for file in folder["files"]] for folder in self.read("files")["folders"]}

  def test_the_files_there_are(self):
    self.assertEqual(self.files(), {"crashes": [], "native": [], "owntracks": []})
    crashes, native, owntracks = Path(Paths.crash_log_root()), Path(Paths.log_root(), "crash"), self.owntracks.folder
    for folder in (crashes, native, owntracks, crashes / "a_folder"):
      folder.mkdir(parents=True)
    for at, path in enumerate((crashes / "error.txt", crashes / "newer.log", native / "tombstone_01", owntracks / "debug.log", owntracks / "debug.log.1",
                               owntracks / "config.toml", owntracks / "queue.json", crashes / "a_folder" / "inside.log")):
      path.write_text(f"what {path.name} says\n")
      os.utime(path, (T + at, T + at))
    (crashes / "a_link").symlink_to(owntracks / "config.toml")
    self.assertEqual(self.files(), {"crashes": ["crashes/newer.log", "crashes/error.txt"], "native": ["native/tombstone_01"],
                                    "owntracks": ["owntracks/debug.log.1", "owntracks/debug.log"]})  # newest first, and of OwnTracks only its log
    with mock.patch.object(logs, "LISTED", 1):  # of a full folder the newest
      self.assertEqual(self.files(), {"crashes": ["crashes/newer.log"], "native": ["native/tombstone_01"], "owntracks": ["owntracks/debug.log.1"]})
      self.assertEqual(self.get(f"{logs.PATH}file?id=crashes/error.txt", session=self.session).status, 404)
    with mock.patch.object(logs.os, "scandir", one_gone(os.scandir, "newer.log")):  # a file that went away while they were listed
      self.assertEqual(self.files()["crashes"], ["crashes/error.txt"])
    listed = self.read("files")["folders"][0]
    self.assertEqual((listed["title"], listed["folder"], listed["files"][1]),
                     ("Crash reports", str(crashes), {"id": "crashes/error.txt", "name": "error.txt", "size": 20, "modified": T}))
    self.assertEqual(self.read("file", id="crashes/error.txt"),
                     {"id": "crashes/error.txt", "name": "error.txt", "size": 20, "modified": T, "cut": False, "text": "what error.txt says\n"})
    self.assertEqual(self.read("file", id="owntracks/debug.log")["text"], "what debug.log says\n")
    for wanted in ("owntracks/config.toml", "owntracks/queue.json", "crashes/a_link", "crashes/a_folder/inside.log", "crashes/../owntracks/config.toml",
                   "crashes/", "", "error.txt", str(crashes / "error.txt"), "/etc/hosts", "native/../../x"):
      self.assertEqual(self.get(f"{logs.PATH}file?{urlencode({'id': wanted})}", session=self.session).status, 404, wanted)
    self.assertEqual(self.get(f"{logs.PATH}files").status, 401)
    self.assertEqual(self.get(f"{logs.PATH}file?id=crashes/error.txt").status, 401)

  def test_a_long_file_shows_its_end(self):
    crashes = Path(Paths.crash_log_root())
    crashes.mkdir(parents=True)
    (crashes / "long.log").write_bytes(b"the start\n" + b"x" * logs.TAIL + b"\xff the end\n")
    answer = self.read("file", id="crashes/long.log")
    self.assertEqual((answer["cut"], answer["size"], len(answer["text"])), (True, logs.TAIL + 20, logs.TAIL))
    assert answer["text"].endswith("� the end\n") and "the start" not in answer["text"]

  def test_the_updater(self):
    self.params.put("UpdaterState", "idle", block=True)
    self.params.put("UpdateFailedCount", 2, block=True)
    self.params.put("LastUpdateException", "Traceback:\nit failed to fetch", block=True)
    self.params.put("LastManagerExitReason", "DoReboot 2026-01-01", block=True)
    answer = self.read("updater")
    rows = {row["label"]: row["value"] for row in answer["rows"]}
    self.assertEqual((rows["Update"], rows["Update failed"]), ("idle", "2 times: it failed to fetch"))
    self.assertEqual((rows["openpilot last stopped for"], answer["text"]), ("DoReboot 2026-01-01", "Traceback:\nit failed to fetch"))
    self.assertEqual(self.get(f"{logs.PATH}updater").status, 401)
