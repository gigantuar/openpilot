"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

The driving models: which one is in use, the ones to choose from, and the progress of a download. Choosing one is a
request to openpilot's own model manager, as in the device's menu. The manager downloads the model, checks it and
switches to it. The manager runs only while offroad, so this module asks it for nothing at any other time.
"""
import contextlib
import os
from typing import Any

from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.sunnypilot.cacticonfig.device import NOT_RUNNING, not_running, state
from openpilot.sunnypilot.cacticonfig.errors import Refused, not_now
from openpilot.sunnypilot.cacticonfig.live import Live
from openpilot.sunnypilot.models.fetcher import get_cached_bundles
from openpilot.sunnypilot.models.helpers import ACTIVE_BUNDLE_KEYS, get_selected_bundle
from openpilot.sunnypilot.models.model_name import DEFAULT_BIG_MODEL, DEFAULT_MODEL

SOURCES = {"qcom": "Small models", "chestnut": "Big models"}  # the device's own processor, and an added one
DEFAULTS = {"qcom": DEFAULT_MODEL, "chestnut": DEFAULT_BIG_MODEL}
SYNC_KEYS = ("ModelManager_LastSyncTime", "ModelManager_LastSyncTime_Chestnut")  # when these are set to zero, the manager reads the lists again
REQUEST, CLEAR, FAVORITES = "ModelManager_DownloadRef", "ModelManager_ClearCache", "ModelManager_Favs"
OFFROAD_ONLY = "models change only while offroad"
OTHER_FOLDER = "Other"


def _favorites(params: Params) -> list[str]:
  return [ref for ref in (params.get(FAVORITES) or "").split(";") if ref]


def _cache_size() -> int:
  total, root = 0, Paths.model_root()
  with contextlib.suppress(OSError):
    for name in os.listdir(root):
      with contextlib.suppress(OSError):
        total += os.path.getsize(os.path.join(root, name))
  return total


def _download(live: Live) -> dict[str, Any] | None:
  """The download the manager reports, summed up as the device's menu does."""
  bundle = (live.get("modelManagerSP") or {}).get("selectedBundle") or {}
  status = bundle.get("status")
  if status == "failed":
    return {"name": bundle.get("displayName", ""), "state": "failed", "percent": 0., "speed": 0.}
  if status != "downloading":
    return None
  percent, speed, files, doing = 0., 0., 0, "downloading"
  for model in bundle.get("models", []):
    progress = (model.get("artifact") or {}).get("downloadProgress") or {}
    files += 1
    if progress.get("status") in ("downloading", "verifying"):
      percent += progress.get("progress", 0.)
      speed = max(speed, progress.get("speed", 0.))  # one file is downloaded at a time, so the speed that isn't 0 is that file's
      doing = "canceling" if progress.get("canceling") or doing == "canceling" else "verifying" if progress.get("status") == "verifying" else doing
    elif progress.get("status") in ("downloaded", "cached"):
      percent += 100.
  return {"name": bundle.get("displayName", ""), "state": doing, "percent": round(percent / files, 1) if files else 0., "speed": speed}


def _source(params: Params, source: str, favorites: list[str]) -> dict[str, Any]:
  chosen = get_selected_bundle(params, source)
  folders: dict[str, list[dict[str, Any]]] = {}
  for bundle in get_cached_bundles(params, source):
    folder = next((override.value for override in bundle.overrides if override.key == "folder"), "") or OTHER_FOLDER
    folders.setdefault(folder, []).append({
      "ref": bundle.ref, "name": bundle.displayName, "index": bundle.index, "runner": str(bundle.runner), "generation": bundle.generation,
      "favorite": bundle.ref in favorites, "chosen": chosen is not None and chosen.ref == bundle.ref,
    })
  for bundles in folders.values():
    bundles.sort(key=lambda bundle: bundle["index"], reverse=True)
  newest_first = sorted(folders, key=lambda folder: max(bundle["index"] for bundle in folders[folder]), reverse=True)
  return {
    "id": source,
    "label": SOURCES[source],
    "chosen": chosen.displayName if chosen is not None else f"{DEFAULTS[source]} (Default)",
    "default": {"name": f"{DEFAULTS[source]} (Default)", "chosen": chosen is None},
    "folders": [{"name": folder, "models": folders[folder]} for folder in newest_first],
  }


def show(params: Params, live: Live) -> dict[str, Any]:
  big = bool((live.get("deviceState") or {}).get("chestnutPresent"))
  favorites = _favorites(params)
  return {
    "reasons": ([] if state(params, live)["offroad"] else [OFFROAD_ONLY]) + not_running(live),
    "sources": [_source(params, source, favorites) for source in SOURCES if source == "qcom" or big or get_selected_bundle(params, source) is not None],
    "download": _download(live),
    "requested": bool(params.get(REQUEST)),
    "clearing": params.get_bool(CLEAR),
    "cache": _cache_size(),
  }


def _known(params: Params, ref: Any) -> str:
  if not isinstance(ref, str) or not any(bundle.ref == ref for source in SOURCES for bundle in get_cached_bundles(params, source)):
    raise Refused("that model isn't on the device's list")
  return ref


def act(params: Params, live: Live, action: str, data: dict[str, Any]) -> str:
  """One of the menu's actions. Returns a line for the terminal."""
  if action == "favorite":  # a favorite is only a mark kept for this page and the device's menu, so the manager isn't asked for anything
    ref, favorites = _known(params, data.get("ref")), _favorites(params)
    if data.get("on") is True and ref not in favorites:
      favorites.append(ref)
    elif data.get("on") is False and ref in favorites:
      favorites.remove(ref)
    params.put(FAVORITES, ";".join(favorites), block=True)
    return f"model {ref[:10]} {'marked' if ref in favorites else 'no longer marked'} as a favorite"
  if not state(params, live)["offroad"]:
    raise not_now(OFFROAD_ONLY)
  if not_running(live):  # the manager is what would act on a request, so without it a request would wait unseen
    raise not_now(NOT_RUNNING)
  if action == "choose":
    ref = _known(params, data.get("ref"))
    params.put(REQUEST, ref, block=True)
    return f"model asked for: {ref[:10]}"
  if action == "default":
    source = data.get("source")
    if source not in SOURCES:
      raise Refused("no default was named")
    params.remove(ACTIVE_BUNDLE_KEYS[source])
    return f"model back to the default ({SOURCES[source].lower()})"
  if action == "cancel":
    params.remove(REQUEST)
    return "model download canceled"
  if action == "refresh":
    for key in SYNC_KEYS:
      params.put(key, 0, block=True)
    return "model lists asked for again"
  if action == "clear":
    params.put_bool(CLEAR, True, block=True)
    return "model cache asked to be cleared"
  raise Refused("that isn't something to do with models")
