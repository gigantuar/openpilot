"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

The offline maps: which region is chosen, the progress of a download, and how much disk space the maps take.
Choosing a region, downloading and deleting are requests to openpilot's own map manager, as in sunnypilot's maps
menu. The list of regions is the map service's own, read from where that menu reads it.
"""
import contextlib
import datetime
import os
import platform
import threading
from typing import Any

import requests

from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.sunnypilot.cacticonfig.device import NOT_RUNNING, not_running, state
from openpilot.sunnypilot.cacticonfig.errors import Refused, not_now
from openpilot.sunnypilot.cacticonfig.live import Live

REGIONS_URL = "https://raw.githubusercontent.com/pfeiferj/openpilot-mapd/main/"
REGION_LISTS = {"countries": "nation_bounding_boxes.json", "states": "us_states_bounding_boxes.json"}
ALL_STATES = {"ref": "All", "name": "All states (about 6 GB)"}
WITH_STATES = "US"  # the one country that is downloaded by state
OFFROAD_ONLY = "maps change only while offroad"
TIMEOUT = 10  # s
DAY = 24 * 60 * 60  # s


class Regions:
  """The regions there are maps for. Read from the map service once per run, when first asked for."""

  def __init__(self) -> None:
    self._lists: dict[str, list[dict[str, str]]] = {}
    self._lock = threading.Lock()

  def _fetch(self, name: str) -> list[dict[str, str]]:
    data = requests.get(REGIONS_URL + REGION_LISTS[name], timeout=TIMEOUT).json()
    return sorted(({"ref": str(ref), "name": str(entry["full_name"])} for ref, entry in data.items()), key=lambda region: region["name"])

  def get(self) -> dict[str, list[dict[str, str]]]:
    with self._lock:
      for name in REGION_LISTS:
        if name not in self._lists:
          try:
            self._lists[name] = self._fetch(name)
          except Exception as e:
            raise not_now(f"the list of regions couldn't be read from the map service ({type(e).__name__}): is the device online?") from None
      return {"countries": self._lists["countries"], "states": [ALL_STATES, *self._lists["states"]]}


def _memory(params: Params) -> Params:
  """Where the map manager keeps what it is doing: in memory on the device."""
  return Params("/dev/shm/params") if platform.system() != "Darwin" else params


def _size() -> int:
  total, folders = 0, [os.path.join(Paths.mapd_root(), "offline")]
  while folders:
    with contextlib.suppress(OSError):
      for entry in os.scandir(folders.pop()):
        if entry.is_dir(follow_symlinks=False):
          folders.append(entry.path)
        elif entry.is_file(follow_symlinks=False):
          total += entry.stat().st_size
  return total


def _ago(seconds: float) -> str:
  days = int(seconds // DAY)
  return "less than a day ago" if days < 1 else "1 day ago" if days == 1 else f"{days} days ago"


def _downloaded(params: Params) -> str | None:
  """When the last download was started, and how long ago. The map manager notes the time when it starts a download.
  Nothing says whether newer maps exist, so the age of the maps is the only clue."""
  try:
    stamp = float(params.get("OsmDownloadedDate") or 0)
    if not stamp > 0:
      return None
    at = datetime.datetime.fromtimestamp(stamp, tz=datetime.UTC)
  except (TypeError, ValueError, OverflowError, OSError):
    return None
  ago = (datetime.datetime.now(datetime.UTC) - at).total_seconds()
  return f"{at:%Y-%m-%d %H:%M} UTC" + (f" ({_ago(ago)})" if ago >= 0 else "")  # no age from a clock that was ahead


def _count(progress: Any, name: str) -> int:
  count = progress.get(name) if isinstance(progress, dict) else None
  return count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else 0


def show(params: Params, live: Live) -> dict[str, Any]:
  progress = params.get("OSMDownloadProgress")
  total, done = (_count(progress, name) for name in ("total_files", "downloaded_files"))
  downloading, asked = bool(_memory(params).get("OSMDownloadLocations")), params.get_bool("OsmDbUpdatesCheck")
  return {
    "reasons": ([] if state(params, live)["offroad"] else [OFFROAD_ONLY]) + not_running(live),
    "country": params.get("OsmLocationName") or "",
    "country_name": params.get("OsmLocationTitle") or "",
    "state": params.get("OsmStateName") or "",
    "state_name": params.get("OsmStateTitle") or "",
    "with_states": WITH_STATES,
    "downloaded": _downloaded(params),
    "size": _size(),
    "version": params.get("MapdVersion") or "",
    "downloading": downloading,
    "asked": asked,
    "deleting": params.get_bool("Mapd_ClearCache"),
    "unfinished": not asked and not downloading and done < total,  # the last download stopped short
    "total": total,
    "done": done,
  }


def _named(regions: list[dict[str, str]], ref: Any, what: str) -> dict[str, str]:
  region = next((region for region in regions if region["ref"] == ref), None)
  if region is None:
    raise Refused(f"that {what} isn't on the list of regions")
  return region


def act(params: Params, live: Live, regions: Regions, action: str, data: dict[str, Any]) -> str:
  """One of the menu's actions. Returns a line for the terminal."""
  if not state(params, live)["offroad"]:
    raise not_now(OFFROAD_ONLY)
  if not_running(live):  # the manager is what would act on a request, so without it a request would wait unseen
    raise not_now(NOT_RUNNING)
  if bool(_memory(params).get("OSMDownloadLocations")):
    raise not_now("maps are being downloaded, so wait until that is done")
  if action == "region":  # choose it and download its maps in one step, as the menu does
    lists = regions.get()
    country = _named(lists["countries"], data.get("country"), "country")
    state_ = _named(lists["states"], data.get("state"), "state") if country["ref"] == WITH_STATES else None
    params.put_bool("OsmLocal", True, block=True)
    params.put("OsmLocationName", country["ref"], block=True)
    params.put("OsmLocationTitle", country["name"], block=True)
    if state_ is None:
      params.remove("OsmStateName")
      params.remove("OsmStateTitle")
    else:
      params.put("OsmStateName", state_["ref"], block=True)
      params.put("OsmStateTitle", state_["name"], block=True)
    params.put_bool("OsmDbUpdatesCheck", True, block=True)
    return f"maps asked for: {country['name']}{f', {state_['name']}' if state_ else ''}"
  if action == "download":
    if not params.get("OsmLocationName"):
      raise Refused("choose a region first")
    params.put_bool("OsmDbUpdatesCheck", True, block=True)
    return "maps asked to be downloaded again"
  if action == "delete":
    params.put_bool("Mapd_ClearCache", True, block=True)
    return "maps asked to be deleted"
  raise Refused("that isn't something to do with maps")
