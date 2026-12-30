"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

On-disk queue of reports waiting for the broker.

Every report goes through the queue, so reports leave in the order they were made and the
broker's retained message is always the newest. A report is forgotten only once the broker
has confirmed it. Reports are lines in append-only files. A new file starts at each process start, every
MAX_FILE_BYTES, and whenever everything written has been confirmed. A small marker file records how far the
broker has confirmed. A file is deleted once all of it is confirmed, so what stays on disk is only what is
still waiting. Past the size limit, whole oldest files are dropped.
"""
import json
import os
import threading
from dataclasses import dataclass

MAX_FILE_BYTES = 1024 * 1024
MARKER = "confirmed.json"
SUFFIX = ".jsonl"


@dataclass(frozen=True)
class Entry:
  file: str
  end: int  # byte offset just past this report's line
  payload: str  # empty for a damaged line, which is never sent


class ReportQueue:
  def __init__(self, path: str, max_bytes: int):
    self.path = path
    self.max_bytes = max_bytes
    self.dropped = 0  # reports dropped by the size limit since start
    self._lock = threading.Lock()
    os.makedirs(path, mode=0o700, exist_ok=True)
    for name in os.listdir(path):
      if name.endswith(".tmp"):
        os.unlink(os.path.join(path, name))
    self._confirmed = self._read_marker()  # (file, offset): everything before it is confirmed
    files = self._files()
    # Number new files after both the last file and the one the marker names. That file may be gone
    # (fully confirmed, then deleted), and a new file in its place would start reading at its offset.
    numbers = [int(n[:-len(SUFFIX)]) for n in files + [self._confirmed[0]] if n[:-len(SUFFIX)].isdigit() and n.endswith(SUFFIX)]
    self._seq = max(numbers, default=0) + 1
    self._write_name = self._new_name()  # never an existing file, so a partial last line is never extended
    self._send = self._confirmed  # where the next report to send starts
    self._inflight: list[Entry] = []  # handed out for sending, in order
    self._done: set[tuple[str, int]] = set()  # in flight and confirmed (or damaged)
    self._pending = sum(self._count_lines(n, self._start_of(n)) for n in files if n >= self._confirmed[0])
    self._collect()

  # --- files

  def _files(self) -> list[str]:
    return sorted(n for n in os.listdir(self.path) if n.endswith(SUFFIX) and n[:-len(SUFFIX)].isdigit())

  def _new_name(self) -> str:
    name = f"{self._seq:010d}{SUFFIX}"
    self._seq += 1
    return name

  def _start_of(self, name: str) -> int:
    return self._confirmed[1] if name == self._confirmed[0] else 0

  def _count_lines(self, name: str, start: int) -> int:
    with open(os.path.join(self.path, name), "rb") as f:
      f.seek(start)
      return sum(1 for line in f if line.endswith(b"\n"))

  def _read_marker(self) -> tuple[str, int]:
    try:
      with open(os.path.join(self.path, MARKER)) as f:
        m = json.load(f)
      return str(m["file"]), int(m["offset"])
    except (OSError, ValueError, KeyError, TypeError):
      return "", 0

  def _write_marker(self) -> None:
    tmp = os.path.join(self.path, MARKER + ".tmp")
    with open(tmp, "w") as f:
      json.dump({"file": self._confirmed[0], "offset": self._confirmed[1]}, f)
      f.flush()
      os.fsync(f.fileno())
    os.replace(tmp, os.path.join(self.path, MARKER))

  def _size(self, name: str) -> int:
    try:
      return os.path.getsize(os.path.join(self.path, name))
    except OSError:
      return 0

  # --- writing

  def append(self, report: dict) -> None:
    line = json.dumps(report, separators=(",", ":")) + "\n"
    with self._lock:
      if self._size(self._write_name) >= MAX_FILE_BYTES:
        self._write_name = self._new_name()
      with open(os.path.join(self.path, self._write_name), "a") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())
      self._pending += 1
      self._collect()

  # --- sending

  def next_unsent(self, limit: int) -> list[Entry]:
    """The next reports to publish, oldest first, after those already handed out."""
    with self._lock:
      out: list[Entry] = []
      while len(out) < limit:
        entry = self._read_at(*self._send)
        if entry is None:
          break
        self._send = (entry.file, entry.end)
        self._inflight.append(entry)
        if entry.payload:
          out.append(entry)
        else:
          self._done.add((entry.file, entry.end))  # a damaged entry counts as done and is never sent
      self._advance()
      return out

  def _read_at(self, name: str, offset: int) -> Entry | None:
    while True:
      files = self._files()
      if name not in files:
        later = [f for f in files if f > name]
        if not later:
          return None
        name, offset = later[0], 0
      with open(os.path.join(self.path, name), "rb") as f:
        f.seek(offset)
        raw = f.readline()
      if raw.endswith(b"\n"):
        try:
          payload = json.dumps(json.loads(raw), separators=(",", ":"))
        except ValueError:
          payload = ""
        return Entry(name, offset + len(raw), payload)
      # end of this file. A partial last line (power lost mid-write) is left behind
      if name == self._write_name:
        return None
      later = [f for f in files if f > name]
      if not later:
        return None
      name, offset = later[0], 0

  def confirm(self, entry: Entry) -> None:
    """The broker has the report."""
    with self._lock:
      if entry in self._inflight:
        self._done.add((entry.file, entry.end))
        self._advance()

  def _advance(self) -> None:
    """Move the marker past every report confirmed so far, in order (lock held)."""
    moved = False
    while self._inflight and (self._inflight[0].file, self._inflight[0].end) in self._done:
      head = self._inflight.pop(0)
      self._done.discard((head.file, head.end))
      self._confirmed = (head.file, head.end)
      self._pending -= 1
      moved = True
    if moved:
      if self._confirmed == (self._write_name, self._size(self._write_name)):
        # Everything written so far is confirmed. The next report starts a new file, so this one is deleted
        # below and no position the broker already has stays on disk.
        self._write_name = self._new_name()
      self._write_marker()
      self._collect()

  def requeue_inflight(self) -> None:
    """Forget what's in flight (a new connection), so sending restarts at the first unconfirmed report."""
    with self._lock:
      self._inflight.clear()
      self._done.clear()
      self._send = self._confirmed

  # --- housekeeping

  def _collect(self) -> None:
    """Delete fully confirmed files, then drop whole oldest files past the size limit (lock held)."""
    for name in self._files():
      if name == self._write_name or name > self._confirmed[0]:
        break
      if name < self._confirmed[0] or self._confirmed[1] >= self._size(name):
        os.unlink(os.path.join(self.path, name))
    files = self._files()
    total = sum(self._size(n) for n in files)
    while total > self.max_bytes and len(files) > 1 and files[0] != self._write_name:
      name = files.pop(0)
      lost = self._count_lines(name, self._start_of(name)) if name >= self._confirmed[0] else 0
      total -= self._size(name)
      os.unlink(os.path.join(self.path, name))
      self.dropped += lost
      self._pending -= lost
      self._inflight = [e for e in self._inflight if e.file != name]
      self._done = {d for d in self._done if d[0] != name}
      if self._send[0] <= name:
        self._send = (files[0], 0)
      if self._confirmed[0] <= name:
        self._confirmed = (files[0], 0)
        self._write_marker()

  def pending(self) -> int:
    """Reports not yet confirmed by the broker."""
    with self._lock:
      return self._pending
