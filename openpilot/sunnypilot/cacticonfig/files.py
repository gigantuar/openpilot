"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

The settings files of features that keep theirs outside the saved values: OwnTracks' and the rsync backup's.
Each is shown and saved as the text it is. A password in one is masked unless asked for, and a file saved with
the mask still in place keeps the password it had.
"""
import contextlib
import os
import re
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openpilot.sunnypilot.cacticonfig.errors import Refused
from openpilot.sunnypilot.owntracks import config as owntracks
from openpilot.sunnypilot.rsyncbackup import archive as rsyncbackup

MASK = '"••••••••"'
STRING = r'"(?:[^"\\\n]|\\.)*"|\'[^\'\n]*\''  # a TOML string on one line
TEXT_LIMIT = 48 * 1024  # characters of a file

Verdict = tuple[str, str]  # what the feature makes of the file, as a tone for the page and the words to show


@dataclass(frozen=True)
class ConfigFile:
  id: str
  title: str
  folder: Path
  name: str
  example: str  # what the feature writes when there is no file
  verdict: Callable[[Path], Verdict]
  secrets: tuple[tuple[str, str], ...] = ()  # (section, name) of each value to mask

  @property
  def path(self) -> Path:
    return self.folder / self.name


def _owntracks_verdict(folder: Path) -> Verdict:
  try:
    owntracks.load_config(str(folder))
  except owntracks.NotConfigured:
    return "warn", f"Not set up yet. Nothing is sent while host is {owntracks.PLACEHOLDER_HOST}."
  except owntracks.ConfigError as e:
    return "bad", f"OwnTracks can't use this file: {e}."
  return "ok", "OwnTracks can use this file."


def _rsyncbackup_verdict(folder: Path) -> Verdict:
  try:
    rsyncbackup.load_config(folder)
  except rsyncbackup.NotConfigured:
    return "warn", "Not set up yet. Nothing is copied while wifi_network is empty."
  except tomllib.TOMLDecodeError as e:
    return "bad", f"The rsync backup can't use this file. It isn't valid TOML: {e}."
  except (ValueError, TypeError, OSError) as e:
    return "bad", f"The rsync backup can't use this file: {e}."
  return "ok", "The rsync backup can use this file."


def owntracks_file(folder: Path | None = None) -> ConfigFile:
  return ConfigFile("owntracks", "OwnTracks", folder or Path(owntracks.CONFIG_DIR), owntracks.CONFIG_NAME, owntracks.DEFAULT_CONFIG,
                    _owntracks_verdict, (("broker", "password"),))


def rsyncbackup_file(folder: Path | None = None) -> ConfigFile:
  return ConfigFile("rsyncbackup", "rsync backup", folder or rsyncbackup.CONFIG_DIR, rsyncbackup.CONFIG_NAME, rsyncbackup.DEFAULT_CONFIG,
                    _rsyncbackup_verdict)


def _line(name: str) -> re.Pattern[str]:
  return re.compile(rf"^([ \t]*{re.escape(name)}[ \t]*=[ \t]*)({STRING})", re.MULTILINE)


def _parses(text: str) -> bool:
  try:
    tomllib.loads(text)
  except tomllib.TOMLDecodeError:
    return False
  return True


def _secret_values(file: ConfigFile, text: str) -> list[str]:
  try:
    data = tomllib.loads(text)
  except tomllib.TOMLDecodeError:
    return []
  values = []
  for section, name in file.secrets:
    value = (data.get(section) or {}).get(name) if isinstance(data.get(section), dict) else None
    if isinstance(value, str) and value:
      values.append(value)
  return values


def mask(file: ConfigFile, text: str) -> str | None:
  """The text with its passwords masked, or None if a password would still show. In that case the file is shown only
  when asked for. The same goes for a file that can't be read as TOML, because nothing can tell where its passwords are."""
  if file.secrets and not _parses(text):
    return None
  masked = text
  for _, name in file.secrets:
    masked = _line(name).sub(lambda m: m[1] + (MASK if m[2] not in ('""', "''") else m[2]), masked)
  if any(value in masked for value in _secret_values(file, text)):
    return None
  return masked


def unmask(file: ConfigFile, text: str, stored: str) -> str:
  """A text to save. Where a password is still the mask, the stored file's password takes its place."""
  for _, name in file.secrets:
    kept = _line(name).search(stored)
    text = _line(name).sub(lambda m, kept=kept: m[1] + ((kept[2] if kept else '""') if m[2] == MASK else m[2]), text)
  return text


def _kept(file: ConfigFile, stored: str) -> list[str]:
  """The passwords the mask stands for in a stored file, each both as it is written in the file and as its value."""
  kept = []
  for _, name in file.secrets:
    found = _line(name).search(stored)
    if found is None:
      continue
    try:
      value = tomllib.loads(f"value = {found[2]}")["value"]
    except tomllib.TOMLDecodeError:
      value = ""
    kept += [text for text in (found[2][1:-1], value) if text]
  return kept


def _elsewhere(file: ConfigFile, data: Any, kept: list[str], path: tuple[Any, ...] = ()) -> bool:
  """Whether one of the passwords appears anywhere in a file's content other than where its passwords go."""
  if isinstance(data, dict):
    return any(_elsewhere(file, item, kept, (*path, key)) for key, item in data.items())
  if isinstance(data, list):
    return any(_elsewhere(file, item, kept, (*path, None)) for item in data)
  return isinstance(data, str) and path not in file.secrets and any(text in data for text in kept)


def _read(file: ConfigFile) -> str | None:
  try:
    return file.path.read_text(encoding="utf-8")
  except (OSError, UnicodeDecodeError):
    return None


def show(file: ConfigFile, reveal: bool = False) -> dict[str, Any]:
  """The file for the page. Until it exists, the feature's own example stands in for it."""
  stored = _read(file)
  text = stored if stored is not None else file.example
  shown = text if reveal else mask(file, text)
  secret = bool(_secret_values(file, text)) or (bool(file.secrets) and not _parses(text))
  tone, verdict = file.verdict(file.folder) if stored is not None else ("warn", "No file yet, so this is the example. Saving creates the file.")
  return {
    "id": file.id,
    "title": file.title,
    "path": str(file.path),
    "exists": stored is not None,
    "text": shown,  # None means a password would show, so the text is sent only when asked for
    "masked": secret and not reveal,
    "secret": secret,
    "tone": tone,
    "verdict": verdict,
  }


def _encodes(text: str) -> bool:
  try:
    text.encode("utf-8")
  except UnicodeEncodeError:
    return False
  return True


def save(file: ConfigFile, text: Any) -> None:
  """Saves the text as the file, readable by the device's user alone. The file is replaced in one step, so a reader
  sees the old file or the new one. The save is refused if the content isn't text or isn't TOML. Whether the feature
  can use the file is the feature's own verdict."""
  if not isinstance(text, str) or "\x00" in text or not _encodes(text):
    raise Refused("the file must be text")
  if len(text) > TEXT_LIMIT:
    raise Refused("the file is too long")
  masked, stored = MASK in text, _read(file) or file.example
  text = unmask(file, text.replace("\r\n", "\n"), stored)
  if not text.endswith("\n"):
    text += "\n"
  try:
    data = tomllib.loads(text)
  except tomllib.TOMLDecodeError as e:  # its message gives the line and column, never the content
    raise Refused(f"not saved because it isn't valid TOML: {e}") from None
  if masked and _elsewhere(file, data, _kept(file, stored)):  # otherwise what the feature says about the file could show the password
    raise Refused("not saved, because the mask stands for the password only where the password goes")
  file.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
  with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=file.folder, prefix=f".{file.name}.", delete=False) as f:
    try:
      os.fchmod(f.fileno(), 0o600)
      f.write(text)
      f.flush()
      os.fsync(f.fileno())  # on disk before it replaces the file, so a power cut leaves the old file or the new one
      os.replace(f.name, file.path)
    except BaseException:
      with contextlib.suppress(OSError):
        os.unlink(f.name)  # no copy with a password in it is left behind
      raise


# The rsync backup's own extras, beside its file

def copy_all(file: ConfigFile) -> bool:
  return (file.folder / rsyncbackup.COPY_ALL_NAME).exists()


def set_copy_all(file: ConfigFile, on: bool) -> None:
  path = file.folder / rsyncbackup.COPY_ALL_NAME
  if on:
    file.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.touch(mode=0o600)
  else:
    path.unlink(missing_ok=True)


def backup_status(file: ConfigFile) -> str | None:
  """The backup's full status. It can name the network and the server, so the backup keeps it in a file of its own."""
  try:
    return (file.folder / rsyncbackup.STATUS_NAME).read_text(encoding="utf-8").strip() or None
  except (OSError, UnicodeDecodeError):
    return None


def backup_identity(file: ConfigFile) -> Path:
  """The key the backup signs in with. That is the one its file names, or otherwise the feature's own."""
  identity = str(rsyncbackup.DEFAULTS["identity_file"])
  try:
    with file.path.open("rb") as f:
      named = tomllib.load(f).get("identity_file")
    if isinstance(named, str) and named:
      identity = named
  except (OSError, tomllib.TOMLDecodeError):
    pass
  return Path(identity)


def backup_public_key(file: ConfigFile) -> str | None:
  """The public half of that key, for the server's list of allowed keys. It is read from the file beside the key,
  which the backup itself doesn't need."""
  try:
    return Path(f"{backup_identity(file)}.pub").read_text(encoding="utf-8").strip() or None
  except (OSError, UnicodeDecodeError):
    return None
