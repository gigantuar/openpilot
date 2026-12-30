"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

What a CactiConfig started from the device's screen tells that screen: whether it is serving, where, and the token.
The status is a file in memory that only the device's own user can read, and it is gone after a restart. It isn't
kept in the settings store, because that store is written to every drive's log and the page itself shows it.
"""
import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from openpilot.common.hardware.hw import Paths

SERVING = "serving"
WAITING = "waiting"  # for a Wi-Fi address
BUSY = "busy"  # something else has the port
STATES = (SERVING, WAITING, BUSY)
STALE = 10.  # s since it was last written after which the file is stale, which means the service has died


@dataclass(frozen=True)
class Status:
  state: str
  address: str = ""  # address:port, while serving
  token: str = field(default="", repr=False)  # the token as shown, while serving. It is never printed

  @property
  def serving(self) -> bool:
    return self.state == SERVING

  @property
  def link(self) -> str:
    """The address that opens the page signed in."""
    return f"http://{self.address}/?token={self.token}"


def default_path() -> Path:
  return Path(Paths.shm_path()) / "cacticonfig"


def write(status: Status, path: Path, now: float | None = None) -> None:
  """Replaces the status file in one step. The file is readable only by the device's own user from its first byte.
  The service writes it again every few seconds, so it is also the sign that the service is alive. The time in it is
  the clock since start-up, which every process shares and no time setting moves."""
  draft = path.with_name(f"{path.name}.{os.getpid()}")
  remove(draft)
  fd = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
  with os.fdopen(fd, "w") as f:
    json.dump(asdict(status) | {"at": time.monotonic() if now is None else now}, f)
  os.replace(draft, path)


def remove(path: Path) -> None:
  try:
    os.unlink(path)
  except FileNotFoundError:
    pass


def read(path: Path, now: float | None = None) -> Status | None:
  """The status, or None when CactiConfig isn't running from the screen: no file, an old one, or one that can't be read."""
  try:
    with open(path) as f:
      data = json.load(f)
    at = data.pop("at")
    status = Status(**data)
  except (OSError, ValueError, TypeError, KeyError, AttributeError):
    return None
  if not isinstance(at, (int, float)) or not 0 <= (time.monotonic() if now is None else now) - at < STALE:
    return None
  if status.state not in STATES or not all(isinstance(value, str) for value in data.values()):
    return None
  return status
