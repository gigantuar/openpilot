"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

rsync backup's settings, what to copy, and the copy itself. A group is a top-level file or folder in
the log folder: a segment, or the boot and crash folders.
"""
import fnmatch
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

CONFIG_DIR = Path("/data/rsyncbackup")
CONFIG_NAME = "config.toml"
EXAMPLE_NAME = "config.example.toml"
STATUS_NAME = "status"
COPY_ALL_NAME = "copy_all"  # while this file exists, exclude is ignored and everything is copied
SSH_CONFIG_NAME = "ssh_config"
# The only name for the server on rsync's and ssh's command lines. Drive logs record the command line of every running
# program, so the server's address and the SSH user are kept in SSH_CONFIG_NAME instead
SSH_HOST = "backup"
PLACEHOLDER_DESTINATION = "user@server.local:/backups/comma/"
DEFAULTS = {"identity_file": "/data/rsyncbackup/id_ed25519", "known_hosts": "/data/rsyncbackup/known_hosts", "port": 22}

DEFAULT_CONFIG = f"""\
# rsync backup
# This file was created because none existed. Edit it over SSH. Changes apply within five seconds.
# Nothing is copied while wifi_network is empty.
# REQUIRED items must be set. Everything else is optional and shows its default.
# Setting up the key and the server: README.md in openpilot/sunnypilot/rsyncbackup, under /data/openpilot.

wifi_network = ""                                     # REQUIRED: the Wi-Fi network's name (SSID). Nothing is copied on any other
destination = "{PLACEHOLDER_DESTINATION}"     # REQUIRED: SSH user, server and absolute folder
identity_file = "{DEFAULTS['identity_file']}"        # optional: the device's SSH key, no passphrase, mode 600
known_hosts = "{DEFAULTS['known_hosts']}"         # optional: the server's host key
port = {DEFAULTS['port']}                                             # optional: the server's SSH port

# optional: copy only while the car is off. With false the backup also runs while the car is on, driving included.
# A device that loses power when the car is switched off needs false, or to be powered somewhere else on the network.
offroad_only = true

# optional: names of files or folders not to copy, from the drives and the boot and crash logs alike.
# * and ? are wildcards. An empty list copies everything. For example:
#   "fcamera.hevc"   road camera video, about 36 MB a minute of driving
#   "ecamera.hevc"   wide road camera video, about 36 MB a minute
#   "dcamera.hevc"   driver camera video, recorded only when recording the driver camera is turned on
#   "qcamera.ts"     small, low-resolution road camera video, about 2 MB a minute
#   "*.hevc"         every full-size video, including from any camera added later
#   "rlog.zst"       the full log, about 10 MB a minute
#   "qlog.zst"       the small log, under 1 MB a minute
# A pattern matches the boot and crash logs too: "*.zst" would leave those out as well.
# Logs only:  exclude = ["*.hevc", "qcamera.ts"]
# To copy everything once, excluded files included, while the device is on the network, create the file
# copy_all next to this one. The backup removes it once everything is copied, and whenever it starts.
exclude = []

# optional: move finished drives to the server. A drive's files are removed from the device once they are on the server.
# The newest drive always stays on the device, and move_keep_drives more before it. The boot and crash logs always stay.
# Before anything is removed, the server reads its copy again and compares it with the device's, file by file.
# With move_verify = false that second pass is skipped, and a copy that ended without an error is then enough.
# While exclude is set nothing is removed, except while the file copy_all exists, when everything is copied.
# What is removed can no longer be uploaded or fetched from the device. The server needs rsync 3.2.4 or later.
move = false
move_verify = true
move_keep_drives = 10
"""
BATCH_GROUPS = 32  # groups per rsync run. Each run is one SSH connection
DESTINATION = re.compile(r"(?:(?P<user>[\w.][\w.-]*)@)?(?P<host>[\w][\w.-]*|\[[0-9a-fA-F:]+\]):(?P<folder>/[^\x00\r\n]*)")
# written into the SSH config file as they are, so they may hold nothing ssh would read as a quote, an escape, a token
# or a variable
SSH_PATH = re.compile(r"/[\w./ +,=@-]*")


class NotConfigured(ValueError):
  pass


@dataclass(frozen=True)
class Config:
  wifi_network: str
  destination: str
  identity_file: str
  known_hosts: str
  port: int
  exclude: tuple[str, ...] = ()
  move: bool = False
  move_verify: bool = True
  move_keep_drives: int = 10
  offroad_only: bool = True


def _write_private(path: Path, text: str):
  with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=f".{path.name}.", delete=False) as f:
    os.fchmod(f.fileno(), 0o600)
    f.write(text)
  os.replace(f.name, path)


def ensure_files(directory: Path) -> bool:
  """Creates the folder, the config if it's missing, and a fresh example. An existing config is never touched.
  Returns True if the config was created."""
  directory.mkdir(mode=0o700, parents=True, exist_ok=True)
  _write_private(directory / EXAMPLE_NAME, DEFAULT_CONFIG)
  try:
    fd = os.open(directory / CONFIG_NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
  except FileExistsError:
    return False
  with os.fdopen(fd, "w") as f:
    f.write(DEFAULT_CONFIG)
  return True


def save_status(directory: Path, status: str | None):
  """The full status, for SSH. It can name the network and the server, so it's kept here and not in a param, because
  params are saved in every drive's logs."""
  try:
    if status is None:
      (directory / STATUS_NAME).unlink(missing_ok=True)
    else:
      _write_private(directory / STATUS_NAME, status + "\n")
  except OSError:
    pass


def load_config(directory: Path) -> Config:
  """Raises NotConfigured until the file is filled in, ValueError for a mistake."""
  path = directory / CONFIG_NAME
  if not path.exists():
    raise NotConfigured(f"turn rsync backup off and on to create {path}")
  with path.open("rb") as f:
    data = tomllib.load(f)
  unknown = set(data) - set(Config.__dataclass_fields__)
  if unknown:
    raise ValueError(f"unknown setting {sorted(unknown)[0]}")
  settings: dict[str, Any] = {**DEFAULTS, "wifi_network": "", "destination": "", **data}
  cfg = Config(**settings)
  if cfg.wifi_network == "":
    raise NotConfigured(f"edit {path}")
  if not isinstance(cfg.wifi_network, str):
    raise ValueError("set wifi_network")
  if cfg.destination == PLACEHOLDER_DESTINATION:
    raise ValueError("set destination")
  if not isinstance(cfg.destination, str) or not DESTINATION.fullmatch(cfg.destination):
    raise ValueError("set destination to an SSH host and absolute folder")
  if type(cfg.port) is not int or not 1 <= cfg.port <= 65535:
    raise ValueError("port must be 1-65535")
  if not all(isinstance(p, str) and Path(p).is_absolute() and Path(p).is_file() for p in (cfg.identity_file, cfg.known_hosts)):
    raise ValueError("SSH key or known_hosts file missing")
  if not all(SSH_PATH.fullmatch(p) for p in (cfg.identity_file, cfg.known_hosts)):
    raise ValueError("SSH key or known_hosts path: use letters, digits, spaces and . _ - / + , = @ only")
  if not isinstance(cfg.exclude, list | tuple) or not all(isinstance(p, str) and p and "/" not in p and "\0" not in p for p in cfg.exclude):
    raise ValueError('exclude: a list of file or folder names, such as ["*.hevc"], without /')
  if type(cfg.offroad_only) is not bool:
    raise ValueError("offroad_only: true or false")
  if type(cfg.move) is not bool or type(cfg.move_verify) is not bool:
    raise ValueError("move and move_verify: true or false")
  if type(cfg.move_keep_drives) is not int or cfg.move_keep_drives < 0:
    raise ValueError("move_keep_drives: 0 or more")
  return replace(cfg, exclude=tuple(cfg.exclude))


# Relative name, modification time, size and mode of each file. None means the group is being recorded (it holds a lock).
Group = tuple[tuple[str, int, int, int], ...]
Snapshot = dict[str, Group | None]


def excluded(name: str, exclude: tuple[str, ...]) -> bool:
  return any(fnmatch.fnmatchcase(name, pattern) for pattern in exclude)


def snapshot(root: Path, exclude: tuple[str, ...] = ()) -> Snapshot:
  """Every lock is live, because locks left by a power cut are cleared at start-up, before recording starts. Files and
  folders whose name matches a pattern in exclude are left out, as if they weren't there. A lock still counts, whatever
  its name."""
  result: Snapshot = {}
  for top in root.iterdir():
    if excluded(top.name, exclude):
      continue
    files = []
    todo = [top]
    while todo:
      path = todo.pop()
      st = path.lstat()
      files.append((str(path.relative_to(root)), st.st_mtime_ns, st.st_size, st.st_mode))
      if stat.S_ISDIR(st.st_mode):
        children = list(path.iterdir())
        if any(p.name.endswith(".lock") for p in children):
          result[top.name] = None
          break
        todo.extend(p for p in children if not excluded(p.name, exclude))
    else:
      result[top.name] = tuple(sorted(files))
  return result


def drive(name: str) -> str | None:
  """The drive a segment's folder belongs to. Nothing for anything else in the log folder"""
  name, _, number = name.rpartition("--")
  return name if number.isdigit() else None


def movable(now: Snapshot, keep_drives: int) -> list[str]:
  """The segments that may leave the device, oldest first. That is every segment except those of the newest drive, of
  the drives kept before it, and of any drive that is being recorded"""
  drives = sorted({d for d in map(drive, now) if d})
  staying = set(drives[-(keep_drives + 1):]) | {drive(name) for name, group in now.items() if group is None}
  return sorted(name for name in now if drive(name) and drive(name) not in staying)


class Arrival:
  """Everything on the device when it reached the network, including the segment still recording."""
  def __init__(self, first: Snapshot):
    self.required = set(first)
    self.awaiting_close = {name for name, group in first.items() if group is None}
    self.required_files = {path for group in first.values() if group is not None for path, *_ in group}
    self.copied: dict[str, Group] = {}
    self.completed_at = 0.0

  def outstanding(self, now: Snapshot) -> set[str]:
    for name in tuple(self.awaiting_close):
      group = now.get(name)
      if group is not None:
        self.required_files.update(path for path, *_ in group)
        self.awaiting_close.remove(name)
    missing = {path.partition("/")[0] for path in self.required_files}
    return missing | {name for name in self.required if name not in self.copied or
                      (name in now and self.copied[name] != now[name])}

  def record_success(self, batch: dict[str, Group]):
    self.copied.update(batch)
    for group in batch.values():
      self.required_files.difference_update(path for path, *_ in group)

  def batches(self, now: Snapshot, set_aside: dict[str, Group]):
    eligible = [(n, g) for n, g in now.items() if g is not None and self.copied.get(n) != g and set_aside.get(n) != g]
    # the drive that just arrived first, so its notice doesn't wait for later recordings
    if not self.completed_at:
      arrival_groups = [item for item in eligible if item[0] in self.required]
      if arrival_groups:
        eligible = arrival_groups
    eligible.sort(key=lambda item: item[0])
    for pos in range(0, len(eligible), BATCH_GROUPS):
      yield dict(eligible[pos:pos + BATCH_GROUPS])


def ssh_config(cfg: Config) -> str:
  """Everything ssh needs, in a file that replaces ~/.ssh/config and /etc/ssh/ssh_config, so that the server's address
  and the SSH user stay off the command lines. Host keys are still looked up by the server's real name or address."""
  match = DESTINATION.fullmatch(cfg.destination)
  assert match is not None, "checked by load_config"
  user = [f"  User {match['user']}"] if match["user"] else []  # with no user given, ssh uses the device's own user name, as on a command line
  return "\n".join([
    "# Written by rsync backup from config.toml before each copy; edit that file instead.",
    f"Host {SSH_HOST}",
    f"  HostName {match['host'].strip('[]')}",
    *user,
    f"  Port {cfg.port}",
    f'  IdentityFile "{cfg.identity_file}"',
    "  IdentitiesOnly yes",
    f'  UserKnownHostsFile "{cfg.known_hosts}"',
    "  GlobalKnownHostsFile /dev/null",
    "  StrictHostKeyChecking yes",
    "  BatchMode yes",
    "  BindInterface wlan0",
    "  ConnectTimeout 8",
    "  ServerAliveInterval 10",
    "  ServerAliveCountMax 2",
  ]) + "\n"


def destination(cfg: Config) -> str:
  """The destination as rsync is given it: the folder on the server, reached by its name in the SSH config file"""
  match = DESTINATION.fullmatch(cfg.destination)
  assert match is not None, "checked by load_config"
  return f"{SSH_HOST}:{match['folder']}"


def transfer_command(cfg: Config, root: Path, ssh_config_path: Path, verify: bool = False) -> list[str]:
  ssh = ["ssh", "-F", str(ssh_config_path)]
  # with move on, a file counts as copied once the server has it on disk. A plain copy treats a file of the same size
  # and time as the same file. A verifying pass compares the files' contents and sends again what differs
  options = (["--fsync"] if cfg.move else []) + (["--checksum"] if verify else [])
  # rsync copies only the files listed (--files-from doesn't recurse), so a segment that starts recording meanwhile
  # isn't copied half-written.
  # rrsync, which limits the key on the server, refuses two options. Neither is needed:
  # - --protect-args. File names travel in rsync's own protocol, and rsync 3.2.4 and later escape the destination
  #   folder on the server's command line themselves.
  # - --partial-dir, unless the folder already exists on the server. Without it an interrupted file is sent again
  #   from the start.
  rsync = ["rsync", "-a", "--no-owner", "--no-group", *options, "--from0", "--files-from=-", "--timeout=90",
           "-e", shlex.join(ssh), "--", str(root) + "/", destination(cfg)]
  # idle disk priority, so recording always wins
  return (["ionice", "-c3"] if shutil.which("ionice") else []) + rsync


ERROR_READ_BYTES = 8192
ERROR_MAX_CHARS = 160
GENERIC_ERRORS = ("rsync error:", "rsync: connection unexpectedly closed")  # rsync's summary after the line that says why


class Transfer:
  """One rsync run. Its error output is kept, so a failure's status can say why."""
  def __init__(self, cmd: list[str], manifest):
    self._errors = tempfile.TemporaryFile()
    self.process = subprocess.Popen(cmd, stdin=manifest, stdout=subprocess.DEVNULL, stderr=self._errors, start_new_session=True)

  def poll(self) -> int | None:
    return self.process.poll()

  def wait(self, timeout: float) -> int:
    return self.process.wait(timeout=timeout)

  def error(self) -> str:
    """The line that says why it failed (rsync's own summary lines follow it), or the last line, or ""."""
    self._errors.seek(0)
    lines = [line.strip() for line in self._errors.read(ERROR_READ_BYTES).decode(errors="replace").splitlines() if line.strip()]
    useful = [line for line in lines if not line.startswith(GENERIC_ERRORS)]
    return (useful or lines or [""])[0 if useful else -1][:ERROR_MAX_CHARS]

  def close(self):
    self._errors.close()


def start_transfer(cfg: Config, root: Path, batch: dict[str, Group], directory: Path, verify: bool = False) -> Transfer:
  """directory: where the SSH config file goes. It is written again before each copy"""
  ssh_config_path = directory / SSH_CONFIG_NAME
  _write_private(ssh_config_path, ssh_config(cfg))
  with tempfile.TemporaryFile() as manifest:
    for group in batch.values():
      for name, *_ in group:
        manifest.write(os.fsencode(name) + b"\0")
    manifest.seek(0)
    return Transfer(transfer_command(cfg, root, ssh_config_path, verify), manifest)


def stop_transfer(transfer: Transfer | None):
  if transfer is None:
    return
  process = transfer.process
  try:
    os.killpg(process.pid, signal.SIGTERM)
    process.wait(timeout=1)
  except ProcessLookupError:
    process.wait()
  except subprocess.TimeoutExpired:
    os.killpg(process.pid, signal.SIGKILL)
    process.wait()
  transfer.close()
