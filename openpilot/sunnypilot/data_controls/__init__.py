"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Data controls: what the device shares with comma and with sunnylink.

There are two switches for comma and one for sunnylink:

- "comma connect" covers drive previews, remote access and uploads.
- "firehose" covers everything else comma receives: full logs and video, boot, crash and device logs, statistics, and
  live data and video. Firehose needs comma connect too.
- sunnylink's telemetry covers everything sunnylink receives but its settings service. It needs sunnylink to be on too.

Each switch shares only what is recorded after it was last turned on. Turning one on saves where its sharing starts: the
next drive, the next start-up (for boot and crash logs) and the next device log file. Turning one off takes those away,
so nothing recorded while it was off, or before, ever goes. Statistics go only for a stretch the switch was on
throughout, and those waiting are dropped when it goes off. Live data and video follow the switch as it is now, and a
live video ends when it goes off.

A starting point is never earlier than what is already on the device, whatever the counters say. A switch that is on
without a starting point (set by anything but the device's own switch) shares nothing. A file in the log folders that
belongs to no drive and no start-up counts as the oldest, so it is shared only while nothing has ever been held back. A
file outside the log folders is never shared.
"""
import os
import re
import tempfile
from collections.abc import Callable
from contextlib import suppress

from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params

CONNECT = "CommaConnectEnabled"
FIREHOSE = "CommaFirehoseEnabled"
# where each comma setting's sharing starts. Something that needs both settings starts at the later of the two
FROM_ROUTE = {CONNECT: "CommaConnectFromRoute", FIREHOSE: "CommaFirehoseFromRoute"}
FROM_BOOT = {CONNECT: "CommaConnectFromBoot", FIREHOSE: "CommaFirehoseFromBoot"}
FROM_LOG = {CONNECT: "CommaConnectFromLog", FIREHOSE: "CommaFirehoseFromLog"}

SUNNYLINK = "SunnylinkEnabled"
TELEMETRY = "SunnylinkTelemetryEnabled"
TELEMETRY_FROM_ROUTE = "SunnylinkTelemetryFromRoute"
TELEMETRY_FROM_BOOT = "SunnylinkTelemetryFromBoot"
TELEMETRY_FROM_LOG = "SunnylinkTelemetryFromLog"

PREVIEW_FILES = ("qlog", "qlog.zst", "qcamera.ts")  # everything else in a drive's folder falls under firehose
SEGMENT_FOLDER = re.compile(r".+--\d+")  # <route>--<segment>
BOOT_FOLDERS = ("boot", "crash")  # logs of a start-up, not of a drive
COUNTER = re.compile(r"([0-9a-f]{8})--")  # route and boot log names start with a counter, e.g. 0000000a--0123456789
NEVER = 2 ** 31 - 1  # the starting point of a switch that is off, which is past any counter


def enabled(params: Params, key: str) -> bool:
  return bool(params.get(key, return_default=True))


def connect_enabled(params: Params) -> bool:
  return enabled(params, CONNECT)


def firehose_enabled(params: Params) -> bool:
  return enabled(params, CONNECT) and enabled(params, FIREHOSE)


def telemetry_enabled(params: Params) -> bool:
  return enabled(params, SUNNYLINK) and enabled(params, TELEMETRY)


def counter(name: str) -> int:
  """Names without a counter, like older route names and crash logs, count as the oldest."""
  match = COUNTER.match(name)
  return int(match.group(1), 16) if match else 0


def device_log_counter(name: str) -> int:
  """Device log files are numbered as they are opened, e.g. swaglog.0000000123. Others count as the oldest."""
  _, _, number = name.rpartition(".")
  return int(number) if number.isdigit() else 0


def _newest(folders: list[str], number: Callable[[str], int]) -> int:
  newest = -1
  for folder in folders:
    with suppress(OSError):
      for name in os.listdir(folder):
        newest = max(newest, number(name))
  return newest


def next_route(params: Params) -> int:
  """The counter of the next drive: the one recording now is already on the device"""
  on_disk = _newest([Paths.log_root(), Paths.log_root_external()], counter)
  return max(params.get("RouteCount", return_default=True) or 0, on_disk + 1)


def next_boot(params: Params) -> int:
  """The counter of the next start-up: this one's boot log is already on the device"""
  on_disk = _newest([os.path.join(root, "boot") for root in (Paths.log_root(), Paths.log_root_external())], counter)
  return max(params.get("BootCount", return_default=True) or 0, on_disk + 1)


def next_device_log() -> int:
  """The number of the next device log file: the one open now is partly from before"""
  return _newest([Paths.swaglog_root()], device_log_counter) + 1


def discard_stats(folder: str) -> None:
  """Drops the statistics waiting to go"""
  with suppress(OSError):
    for name in os.listdir(folder):
      if not name.startswith(tempfile.gettempprefix()):  # still being written
        with suppress(OSError):
          os.remove(os.path.join(folder, name))


def end_live_video(params: Params) -> None:
  """The manager stops the live video service once this is cleared"""
  params.put_bool("IsLiveStreaming", False, block=True)


# *** comma ***

def switched(params: Params, key: str, on: bool) -> None:
  """Call before saving a setting. Turning one on shares drives from the next route (one already recording stays), boot
  and crash logs from the next start-up, and device logs from the next file. Turning one off takes its starting points
  away, drops the statistics waiting to go and ends a live video."""
  params.put(FROM_ROUTE[key], next_route(params) if on else NEVER, block=True)
  params.put(FROM_BOOT[key], next_boot(params) if on else NEVER, block=True)
  params.put(FROM_LOG[key], next_device_log() if on else NEVER, block=True)
  if not on:
    discard_stats(Paths.stats_root())
    end_live_video(params)


def starting_point(params: Params, keys: dict[str, str]) -> int:
  """The starting point of something firehose shares, which needs comma connect too: the later of the two settings' starting points"""
  return max(params.get(keys[key], return_default=True) or 0 for key in (CONNECT, FIREHOSE))


def settle(params: Params) -> None:
  """Called at start-up. A switch found off loses any starting point left from when it was last on, and the statistics
  it would send."""
  for key in FROM_ROUTE:
    if not enabled(params, key):
      switched(params, key, False)
  follow_telemetry(params)
  if not telemetry_enabled(params):
    discard_stats(Paths.stats_sp_root())


def route_shared(params: Params, route: str, firehose: bool) -> bool:
  number = counter(route)
  return all(enabled(params, key) and number >= (params.get(FROM_ROUTE[key], return_default=True) or 0)
             for key in ((CONNECT, FIREHOSE) if firehose else (CONNECT,)))


def log_folder(path: str, roots: tuple[str, ...]) -> str | None:
  """The folder of the log folder a file is in, after following links, or None if it isn't in one."""
  real = os.path.realpath(path)
  for root in roots:
    folder, sep, _ = os.path.relpath(real, os.path.realpath(root)).partition(os.sep)
    if sep and folder != os.pardir:
      return folder
  return None


def in_log_folders(path: str, roots: tuple[str, ...]) -> bool:
  """Whether a file is in one of the log folders, after following links"""
  real = os.path.realpath(path)
  return any(os.path.commonpath([real, os.path.realpath(root)]) == os.path.realpath(root) for root in roots)


def _file_shared(path: str, roots: tuple[str, ...], from_boot: int, route_shared_as: Callable[[str, bool], bool]) -> bool:
  if not in_log_folders(path, roots):  # a file outside the log folders is never shared
    return False
  folder = log_folder(path, roots)
  if folder in BOOT_FOLDERS:
    return counter(os.path.basename(path)) >= from_boot
  if folder is not None and SEGMENT_FOLDER.fullmatch(folder):
    return route_shared_as(folder.rpartition("--")[0], os.path.basename(path) not in PREVIEW_FILES)
  return from_boot == 0 and route_shared_as("", True)


def file_shared(params: Params, path: str, roots: tuple[str, ...]) -> bool:
  """Whether a file may go to comma. A drive's files go by its route, and boot and crash logs by their start-up, which
  needs firehose. Any other file in the log folders counts as the oldest drive's full data and the oldest start-up's. A
  file outside them never goes."""
  if not connect_enabled(params):
    return False
  from_boot = starting_point(params, FROM_BOOT) if firehose_enabled(params) else NEVER
  return _file_shared(path, roots, from_boot, lambda route, firehose: route_shared(params, route, firehose))


def device_log_shared(params: Params, name: str) -> bool:
  """Whether a device log file may go to comma: one opened since firehose came on"""
  return firehose_enabled(params) and device_log_counter(name) >= starting_point(params, FROM_LOG)


class OnThroughout:
  """Whether what is gathered over a stretch of time, like statistics, may go. It may only if the switch was on
  throughout. Call check() as often as the switch may change, and start() at each new stretch."""
  def __init__(self, params: Params, is_on: Callable[[Params], bool]):
    self.params = params
    self.is_on = is_on
    self.start()

  def start(self) -> None:
    self.on = self.is_on(self.params)

  def check(self) -> bool:
    self.on = self.on and self.is_on(self.params)
    return self.on


# *** sunnylink's telemetry ***

def follow_telemetry(params: Params) -> None:
  """Gives sunnylink's telemetry its starting points as it comes on, and takes them away as it goes off, with the
  statistics waiting to go and a live video. Called wherever either switch may have changed, at start-up, and by
  sunnylinkd every few seconds."""
  on = telemetry_enabled(params)
  if on == ((params.get(TELEMETRY_FROM_ROUTE, return_default=True) or 0) != NEVER):
    return
  discard_stats(Paths.stats_sp_root())  # when it comes on, whatever is waiting is from before. When it goes off, none may go later
  if on:
    params.put(TELEMETRY_FROM_LOG, next_device_log(), block=True)
    params.put(TELEMETRY_FROM_BOOT, next_boot(params), block=True)
    params.put(TELEMETRY_FROM_ROUTE, next_route(params), block=True)  # written last, because it is the one that says telemetry is on
  else:
    end_live_video(params)  # done first, because once the starting points are gone, a follow cut short here is not taken up again
    for key in (TELEMETRY_FROM_ROUTE, TELEMETRY_FROM_BOOT, TELEMETRY_FROM_LOG):
      params.put(key, NEVER, block=True)


def route_shared_with_sunnylink(params: Params, route: str) -> bool:
  return telemetry_enabled(params) and counter(route) >= (params.get(TELEMETRY_FROM_ROUTE, return_default=True) or 0)


def file_shared_with_sunnylink(params: Params, path: str, roots: tuple[str, ...]) -> bool:
  """As file_shared, for sunnylink: telemetry covers all of a drive's files, and boot and crash logs"""
  if not telemetry_enabled(params):
    return False
  return _file_shared(path, roots, params.get(TELEMETRY_FROM_BOOT, return_default=True) or 0,
                      lambda route, _: route_shared_with_sunnylink(params, route))


def device_log_shared_with_sunnylink(params: Params, name: str) -> bool:
  return telemetry_enabled(params) and device_log_counter(name) >= (params.get(TELEMETRY_FROM_LOG, return_default=True) or 0)
