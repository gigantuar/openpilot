"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

The device's logs, for troubleshooting. Everything here only reads.

- openpilot's own log. This is what every process reports at "info" and above. openpilot keeps it as files of
  JSON lines and starts a new file every minute.
- The system journal, read with journalctl.
- openpilot's console. This is what the manager and its processes print, read from the tmux session they run in.
- Files: crash reports, and the troubleshooting logs of features.
- The updater's last result.

The first two are read newest first, a part at a time. Each answer carries a mark for what is older and one for
what comes after, so the page can go further back and can follow what is being written.
"""
import contextlib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.sunnypilot.cacticonfig.device import Row, _text, _time, row, software
from openpilot.sunnypilot.cacticonfig.errors import NotFound, Refused, not_now
from openpilot.sunnypilot.cacticonfig.files import ConfigFile
from openpilot.sunnypilot.owntracks.debug_log import LOG_NAME as OWNTRACKS_LOG

Query = dict[str, list[str]]
Entry = dict[str, Any]

PATH = "/api/logs/"
PREFIX = "swaglog."
LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
PRIORITIES = (50, 50, 50, 40, 30, 20, 20, 10)  # the journal's priorities 0 to 7, as openpilot's levels
LIMIT, MOST = 200, 1000  # entries in an answer: the default, and the most
SCAN = 8 * 1024 * 1024  # bytes of openpilot's log read for one answer. A search goes on from where it stopped
FILE = 4 * 1024 * 1024  # bytes read of one of its files (openpilot starts a new one at 256 KB)
FOLLOWED = 32  # files read for what was written after a mark. If there are more, the newest are read
WINDOW = 2000  # entries of the journal read for one answer
TEXT, TRACE = 4000, 16000  # characters kept of a message, and of an error's traceback
TAIL = 256 * 1024  # bytes shown of a file, from its end
LISTED = 200  # files listed of a folder, newest first
CONSOLE = (200, 5000, 1000)  # lines of the console: the least, the most, and the default
TIMEOUT = 8  # s for journalctl and tmux
TMUX_SESSION = "comma"
JOURNAL = ("journalctl", "--no-pager", "-o", "json", "--output-fields=MESSAGE,PRIORITY,_SYSTEMD_UNIT,SYSLOG_IDENTIFIER,_PID")
JOURNAL_CURSOR = re.compile(r"[A-Za-z0-9=;]{1,400}")
MARK = re.compile(r"(\d{1,12}):(\d{1,12})")
TYPE_MARK = re.compile(r"\$[sfbia]$")  # openpilot's log files mark a message's type in its name


@dataclass(frozen=True)
class Wanted:
  level: int
  source: str
  words: tuple[str, ...]
  limit: int
  until: float | None


def _one(query: Query, name: str) -> str:
  return (query.get(name) or [""])[0]


def _number(query: Query, name: str, low: float, high: float, otherwise: float | None) -> float | None:
  text = _one(query, name)
  if not text:
    return otherwise
  try:
    value = float(text)
  except ValueError:
    value = float("nan")
  if not low <= value <= high:
    raise Refused(f"{name} has to be a number from {low:g} to {high:g}")
  return value


def _wanted(query: Query) -> Wanted:
  level, limit = _number(query, "level", 0, 50, 0), _number(query, "limit", 1, MOST, LIMIT)
  assert level is not None and limit is not None
  return Wanted(int(level), _one(query, "source")[:200], tuple(_one(query, "q")[:200].lower().split()), int(limit), _number(query, "until", 0, 1e11, None))


def _matches(entry: Entry, wanted: Wanted) -> bool:
  if entry["level"] < wanted.level or (wanted.source and entry["source"] != wanted.source):
    return False
  if wanted.until is not None and entry["time"] > wanted.until:
    return False
  if wanted.words:
    text = f"{entry['text']}\n{entry['source']}\n{entry['where']}\n{entry['trace']}".lower()
    return all(word in text for word in wanted.words)
  return True


def _clip(text: str, most: int) -> str:
  return text if len(text) <= most else text[:most] + f"… ({len(text) - most} more characters)"


def _mark(query: Query, name: str) -> tuple[int, int] | None:
  text = _one(query, name)
  if not text:
    return None
  found = MARK.fullmatch(text)
  if found is None:
    raise Refused(f"{name} isn't a mark of this log")
  return int(found[1]), int(found[2])


# *** openpilot's own log ***

def _files() -> list[tuple[int, str]]:
  """The log's files as (number, path), newest first."""
  root = Paths.swaglog_root()
  try:
    names = os.listdir(root)
  except OSError:
    return []
  numbered = ((name[len(PREFIX):], os.path.join(root, name)) for name in names if name.startswith(PREFIX))
  return sorted(((int(number), path) for number, path in numbered if number.isdigit()), reverse=True)


def _read(path: str, start: int = 0) -> bytes:
  """A file's complete lines from a position on. A last line that is still being written is left out."""
  try:
    with open(path, "rb") as f:
      f.seek(start)
      data = f.read(FILE)
  except OSError:
    return b""
  return data[:data.rfind(b"\n") + 1]


def _plain(value: Any) -> Any:
  if isinstance(value, dict):
    return {TYPE_MARK.sub("", str(key)): _plain(item) for key, item in value.items()}
  return [_plain(item) for item in value] if isinstance(value, list) else value


def _entry(line: bytes) -> Entry | None:
  try:
    record = _plain(json.loads(line))
  except ValueError:
    return None
  if not isinstance(record, dict):
    return None
  message, ctx, created, level = record.get("msg"), record.get("ctx"), record.get("created"), record.get("levelnum")
  where = f"{record.get('filename', '')}:{record.get('lineno', '')} {record.get('funcName', '')}".strip(": ")
  return {
    "time": float(created) if isinstance(created, (int, float)) and not isinstance(created, bool) else 0.,
    "level": level if isinstance(level, int) and not isinstance(level, bool) else LEVELS.get(str(record.get("level")), 0),
    "source": str((ctx.get("daemon") if isinstance(ctx, dict) else None) or record.get("name") or ""),
    "text": _clip(message if isinstance(message, str) else json.dumps(message, ensure_ascii=False, default=str), TEXT),
    "where": where,
    "trace": _clip(str(record.get("exc_info") or ""), TRACE),
  }


def _first_time(path: str) -> float:
  try:
    with open(path, "rb") as f:
      entry = _entry(f.readline(FILE))
  except OSError:
    entry = None
  return entry["time"] if entry else 0.


def _from(files: list[tuple[int, str]], until: float) -> int:
  """The index in the files (newest first) of the first file that started at or before a time."""
  low, high = 0, len(files)
  while low < high:
    middle = (low + high) // 2
    if _first_time(files[middle][1]) > until:
      low = middle + 1
    else:
      high = middle
  return low


def _since(files: list[tuple[int, str]], after: tuple[int, int], wanted: Wanted) -> dict[str, Any]:
  """What was written after a mark, for following the log. "gap" says that this isn't all of it, because too much
  was written since. The answer then has the newest entries."""
  later = [(index, path) for index, path in reversed(files) if index >= after[0]]  # oldest first
  entries: list[Entry] = []
  gap, newer = len(later) > FOLLOWED, after
  for index, path in later[-FOLLOWED:]:
    start = after[1] if index == after[0] else 0
    data = _read(path, start)
    entries += [entry for entry in map(_entry, data.splitlines()) if entry is not None and _matches(entry, wanted)]
    gap, entries = gap or len(entries) > MOST, entries[-MOST:]
    newer = (index, start + len(data))
  return {"entries": entries[::-1], "newer": f"{newer[0]}:{newer[1]}", "gap": gap}


def device_log(query: Query) -> dict[str, Any]:
  wanted, files = _wanted(query), _files()
  after, before = _mark(query, "after"), _mark(query, "before")
  if after is not None:
    return _since(files, after, wanted)
  answer: dict[str, Any] = {"entries": [], "older": None, "sources": [], "searched_to": None, "files": len(files)}
  if before is not None:  # a file's number, and how many of its lines are older
    files = [(index, path) for index, path in files if index <= before[0]]
  elif wanted.until is not None:
    files = files[_from(files, wanted.until):]
  else:
    answer["newer"] = f"{files[0][0]}:0" if files else "0:0"
  entries, sources, scanned = answer["entries"], set(), 0
  for place, (index, path) in enumerate(files):
    data = _read(path)
    lines = data.splitlines()
    if before is not None and index == before[0]:
      lines = lines[:before[1]]
    elif place == 0 and "newer" in answer:
      answer["newer"] = f"{index}:{len(data)}"
    for number in range(len(lines) - 1, -1, -1):
      entry = _entry(lines[number])
      if entry is None:
        continue
      sources.add(entry["source"])
      answer["searched_to"] = entry["time"] or answer["searched_to"]
      if _matches(entry, wanted):
        entries.append(entry)
        if len(entries) == wanted.limit:
          answer["older"] = f"{index}:{number}"
          break
    scanned += len(data)
    if answer["older"] is None and scanned >= SCAN and place + 1 < len(files):
      answer["older"] = f"{files[place + 1][0]}:{10 ** 9}"  # enough has been read for one answer, and the rest is read when asked for
    if answer["older"] is not None:
      break
  answer["sources"] = sorted(source for source in sources if source)
  return answer


# *** the system journal ***

def _run(command: list[str], what: str) -> str:
  try:
    done = subprocess.run(command, capture_output=True, timeout=TIMEOUT, check=False)
  except FileNotFoundError:
    raise not_now(f"this machine has no {what} to read") from None
  except (OSError, subprocess.TimeoutExpired) as e:
    raise not_now(f"the {what} couldn't be read ({type(e).__name__})") from None
  if done.returncode != 0:
    said = done.stderr.decode("utf-8", "replace").strip().splitlines()
    raise not_now(f"the {what} couldn't be read{f': {_clip(said[-1], 200)}' if said else ''}")
  return done.stdout.decode("utf-8", "replace")


def _journal_entry(line: str) -> tuple[Entry, str] | None:
  try:
    record = json.loads(line)
  except ValueError:
    return None
  if not isinstance(record, dict):
    return None
  message, priority = record.get("MESSAGE"), str(record.get("PRIORITY", ""))
  if isinstance(message, list):  # not text, so it is given as its bytes
    message = bytes(byte for byte in message if isinstance(byte, int) and 0 <= byte < 256).decode("utf-8", "replace")
  try:
    at = int(record.get("__REALTIME_TIMESTAMP", 0)) / 1e6
  except (TypeError, ValueError):
    at = 0.
  unit = str(record.get("_SYSTEMD_UNIT") or "")
  return {
    "time": at,
    "level": PRIORITIES[int(priority)] if priority in tuple("01234567") else 20,
    "source": str(record.get("SYSLOG_IDENTIFIER") or unit.removesuffix(".service")),
    "text": _clip("" if message is None else str(message), TEXT),
    "where": f"{unit} {f'pid {record.get('_PID')}' if record.get('_PID') else ''}".strip(),
    "trace": "",
  }, str(record.get("__CURSOR") or "")


def journal(query: Query) -> dict[str, Any]:
  wanted = _wanted(query)
  after, before = _one(query, "after"), _one(query, "before")
  for cursor in (after, before):
    if cursor and not JOURNAL_CURSOR.fullmatch(cursor):
      raise Refused("that isn't a mark of the journal")
  command = [*JOURNAL, "-n", str(WINDOW)]
  if wanted.level >= 30:  # for warnings and worse, the filtering is left to journalctl, which then searches the whole journal
    command += ["-p", str({30: 4, 40: 3}.get(wanted.level // 10 * 10, 2))]
  if after:  # what was written after it, oldest first
    command.append(f"--after-cursor={after}")
  else:  # the newest, or what is older than a mark, newest first
    command += ["-r", *([f"--after-cursor={before}"] if before else [f"--until=@{wanted.until:.0f}"] if wanted.until is not None else [])]
  read = [found for found in map(_journal_entry, _run(command, "system journal").splitlines()) if found is not None]
  if after:
    read.reverse()
  kept = [(entry, cursor) for entry, cursor in read if _matches(entry, wanted)]
  answer: dict[str, Any] = {"sources": sorted({entry["source"] for entry, _ in read if entry["source"]}),
                            "searched_to": read[-1][0]["time"] if read else None}
  if after:
    return answer | {"entries": [entry for entry, _ in kept], "newer": read[0][1] if read else after}
  more = len(kept) > wanted.limit
  kept = kept[:wanted.limit]
  older = kept[-1][1] if more else read[-1][1] if len(read) == WINDOW else None  # more of what was read, or more to read
  answer |= {"entries": [entry for entry, _ in kept], "older": older or None}
  return answer if before or wanted.until is not None else answer | {"newer": read[0][1] if read else ""}


# *** openpilot's console ***

def console(query: Query) -> dict[str, Any]:
  lines = _number(query, "lines", CONSOLE[0], CONSOLE[1], CONSOLE[2])
  assert lines is not None
  command = ["tmux", "capture-pane", "-p", "-J", "-S", f"-{int(lines)}"]
  try:
    text = _run([*command, "-t", TMUX_SESSION], "console of openpilot")
  except Refused:
    text = _run(command, "console of openpilot")  # whichever session there is
  return {"text": "\n".join(line.rstrip() for line in text.rstrip().splitlines())}


# *** files ***

def _folders(config_files: dict[str, ConfigFile]) -> list[tuple[str, str, Path, tuple[str, ...] | None]]:
  """The folders with files to show, each as (id, title, folder, names). names lists the files shown from the folder, or is None for all of them."""
  folders: list[tuple[str, str, Path, tuple[str, ...] | None]] = [
    ("crashes", "Crash reports", Path(Paths.crash_log_root()), None),
    ("native", "Crashes of openpilot's compiled processes", Path(Paths.log_root()) / "crash", None),
  ]
  if "owntracks" in config_files:
    folders.append(("owntracks", "OwnTracks' troubleshooting log", config_files["owntracks"].folder, (OWNTRACKS_LOG, f"{OWNTRACKS_LOG}.1")))
  return folders


def _listed(config_files: dict[str, ConfigFile]) -> list[dict[str, Any]]:
  listed = []
  for folder_id, title, folder, names in _folders(config_files):
    found = []
    try:
      with os.scandir(folder) as entries:
        for entry in entries:
          with contextlib.suppress(OSError):  # a file that went away meanwhile is skipped, and the others are still listed
            if entry.is_file(follow_symlinks=False) and (names is None or entry.name in names):
              about = entry.stat(follow_symlinks=False)
              found.append((about.st_mtime, entry.name, about.st_size, entry.path))
    except OSError:
      pass
    newest = sorted(found, reverse=True)[:LISTED]
    listed.append({"id": folder_id, "title": title, "folder": str(folder), "files": [
      {"id": f"{folder_id}/{name}", "name": name, "size": size, "modified": modified, "path": path} for modified, name, size, path in newest]})
  return listed


def log_files(config_files: dict[str, ConfigFile]) -> dict[str, Any]:
  return {"folders": [folder | {"files": [{name: value for name, value in file.items() if name != "path"} for file in folder["files"]]}
                      for folder in _listed(config_files)]}


def log_file(config_files: dict[str, ConfigFile], query: Query) -> dict[str, Any]:
  """The end of one of the listed files, as text. The file is named by the id the list gave it."""
  wanted = _one(query, "id")
  file = next((file for folder in _listed(config_files) for file in folder["files"] if file["id"] == wanted), None)
  if file is None:
    raise NotFound
  try:
    with open(file["path"], "rb") as f:
      size = os.fstat(f.fileno()).st_size
      f.seek(max(0, size - TAIL))
      data = f.read(TAIL)
  except OSError as e:
    raise not_now(f"the file couldn't be read ({type(e).__name__})") from None
  return {"id": file["id"], "name": file["name"], "size": size, "modified": file["modified"], "cut": size > TAIL, "text": data.decode("utf-8", "replace")}


# *** the updater ***

def updater(params: Params) -> dict[str, Any]:
  rows: list[Row] = [*software(params), row("Last update", _time(params, "LastUpdateTime")),
                     row("openpilot last stopped for", _text(params, "LastManagerExitReason"))]
  return {"rows": rows, "text": _text(params, "LastUpdateException") or ""}


def read(params: Params, config_files: dict[str, ConfigFile], path: str, query: Query) -> Any:
  name = path.removeprefix(PATH)
  if name == "device":
    return device_log(query)
  if name == "journal":
    return journal(query)
  if name == "console":
    return console(query)
  if name == "files":
    return log_files(config_files)
  if name == "file":
    return log_file(config_files, query)
  if name == "updater":
    return updater(params)
  raise NotFound
