"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

The settings pages, ready for the browser. First comes the device's own settings list (settings_ui.json), with each
setting's value, whether it can be changed now, and why not if it can't. Then come pages for what that list leaves
out: what the device shares, OwnTracks and the rsync backup. The browser decides nothing. It shows what it is given,
and the server checks a change against the same pages when it arrives.
"""
import math
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from openpilot.common.params import ParamKeyType, Params
from openpilot.sunnypilot import data_controls
from openpilot.sunnypilot.cacticonfig import actions, files
from openpilot.sunnypilot.cacticonfig.device import row, state
from openpilot.sunnypilot.cacticonfig.files import ConfigFile
from openpilot.sunnypilot.cacticonfig.live import Live
from openpilot.sunnypilot.cacticonfig.rules import NOT_ENGAGED, OFFROAD_ONLY, Context, Rule, param, unmet
from openpilot.sunnypilot.cacticonfig.settings import choices, listed, listed_item, schema, stored
from openpilot.sunnypilot.sunnylink.capabilities import generate_capabilities

Model = dict[str, Any]

COPY_ALL = "/api/files/rsyncbackup/copy_all"
RESTART_NOTE = "Takes effect the next time the car is started."
SHARING_STARTS_NOW = "Sharing starts from now. Nothing recorded while this was off is sent."

# Rules the device's own menus apply and its list doesn't carry
EXTRA_RULES: dict[str, list[Rule]] = {
  "OffroadMode": [NOT_ENGAGED],
  "RecordFront": [NOT_ENGAGED, param("RecordFrontLock", False)],
  "RecordAudio": [NOT_ENGAGED],
  "AlwaysOnDM": [param("AlwaysOnDMLock", False)],
  "LongitudinalManeuverMode": [OFFROAD_ONLY],
  "LateralManeuverMode": [OFFROAD_ONLY],
}
# The list's "blocked" mark (ADB, SSH) keeps a service elsewhere from changing a setting. This page is served by the
# device to its own network and may change what its screen can, so the mark isn't applied here.
# Asked before a switch is turned on or off
CONFIRM: dict[str, dict[str, str]] = {
  "OffroadMode": {"on": "Always Offroad keeps openpilot from driving until it is turned off again, even after a restart. " +
                        "If the car is on, openpilot's driving processes stop now."},
  "SshEnabled": {"off": "With SSH off, CactiConfig can't be started over SSH until SSH is turned back on " +
                        "at the device's screen."},
  "AlphaLongitudinalEnabled": {"on": "This may disable the car's Automatic Emergency Braking (AEB). On this car openpilot uses the car's " +
                                     "own adaptive cruise unless this is on. With it on, openpilot controls gas and brakes."},
  data_controls.CONNECT: {"on": SHARING_STARTS_NOW},
  data_controls.FIREHOSE: {"on": SHARING_STARTS_NOW},
  data_controls.SUNNYLINK: {"on": "sunnylink connects to its server, which can then read and change the settings it shows."},
  data_controls.TELEMETRY: {"on": SHARING_STARTS_NOW},
}


def context(params: Params, now: Model) -> Context:
  """What the rules are judged against. `now` is the device's state (device.state)."""
  return Context(params, now["offroad"], now["engaged"], generate_capabilities(params), stored(params, "CarParamsPersistent") is not None,
                 {key: entry["title"] for key, entry in listed().items()}, choices())


def number(value: Any) -> int | float | None:
  if isinstance(value, bool) or not isinstance(value, (int, float)):
    return None
  return value if math.isfinite(value) else None


def _suffix(item: Model, ctx: Context) -> str:
  """A title's ending that follows another setting, e.g. the unit in use."""
  suffix = item.get("title_param_suffix") or {}
  value, values = ctx.value(suffix.get("param", "")), suffix.get("values") or {}
  names = (("true", "1") if value else ("false", "0")) if isinstance(value, bool) or value is None else (str(value),)
  return next((f" {values[name]}" for name in names if name in values), "")


def _unit(item: Model, ctx: Context) -> str:
  unit = item.get("unit") or ""
  if isinstance(unit, dict):
    return str(unit.get("metric" if ctx.value("IsMetric") else "imperial", ""))
  return str(unit)


def setting(item: Model, ctx: Context, inherited: list[str], unavailable: list[str]) -> Model:
  """One setting of the list as the page shows it. `inherited` holds the reasons its section adds for why it can't
  be changed. `unavailable` holds the reasons its section adds for why it doesn't apply at all."""
  key = item["key"]
  try:
    kind = ctx.params.get_type(key)
  except Exception:
    kind = None
  value = ctx.value(key) if kind is not None else None
  unavailable = list(dict.fromkeys(unavailable + unmet(item.get("visibility", []), ctx)))
  reasons = list(dict.fromkeys(inherited + unmet(item.get("enablement", []) + EXTRA_RULES.get(key, []), ctx)))
  model: Model = {
    "key": key,
    "path": f"/api/settings/{key}",
    "title": f"{item.get('title') or key}{_suffix(item, ctx)}",
    "description": item.get("description", ""),
    "details": item.get("details", ""),
    "set": kind is not None and stored(ctx.params, key) is not None,
    "available": not unavailable,
    "enabled": kind is not None and not unavailable and not reasons,
    "reasons": (unavailable or reasons) if kind is not None else ["this build doesn't have this setting"],
    "notes": [RESTART_NOTE] if item.get("needs_onroad_cycle") else [],
    "confirm": CONFIRM.get(key, {}),
    "items": [setting(sub, ctx, inherited, unavailable) for sub in item.get("sub_items", [])],
  }
  widget = item.get("widget")
  if widget == "toggle":
    model |= {"widget": "toggle", "value": bool(value)}
  elif item.get("options"):
    options = [{"value": option["value"], "label": str(option.get("label", option["value"])), "reasons": unmet(option.get("enablement", []), ctx)}
               for option in item["options"]]
    # "" among the choices stands for the setting not being set
    current = "" if value is None and any(option["value"] == "" for option in options) else value
    selected = next((i for i, option in enumerate(options) if same(option["value"], current)), None)
    model |= {"widget": "choice", "value": value if number(value) is not None or isinstance(value, str) else None,
              "options": options, "selected": selected}
  elif widget in ("option", "multiple_button") and number(item.get("min")) is not None and number(item.get("max")) is not None:
    model |= {"widget": "number", "value": number(value), "min": item["min"], "max": item["max"], "step": item.get("step") or 1,
              "unit": _unit(item, ctx), "whole": kind == ParamKeyType.INT, "default": number(ctx.params.get_default_value(key)) if kind is not None else None}
  else:  # shown, not changed here
    model |= {"widget": "info", "value": "" if value is None else str(value), "enabled": False,
              "reasons": model["reasons"] if unavailable or kind is None else []}
  return model


def same(a: Any, b: Any) -> bool:
  """Whether a choice's value is the stored one. 1 and 1.0 are the same choice, but True and 1 are not."""
  if isinstance(a, bool) or isinstance(b, bool):
    return a is b
  return a == b and (isinstance(a, str) == isinstance(b, str))


def _section(section: Model, ctx: Context) -> Model:
  unavailable = unmet(section.get("visibility", []), ctx)
  reasons = unmet(section.get("enablement", []), ctx)
  items = [setting(item, ctx, reasons, unavailable) for item in section.get("items", [])]
  if section.get("attestation_required"):  # its description is the warning to agree to
    for item in items:
      item["confirm"] = {"on": section.get("description", "")} | item["confirm"]
  groups = []
  for panel in section.get("sub_panels", []):
    # a group of settings that belongs to one of the section's settings, and applies while that setting's condition holds
    closed = unmet([panel["trigger_condition"]], ctx) if panel.get("trigger_condition") else []
    groups.append({"title": panel.get("label", ""), "items": [setting(item, ctx, reasons + closed, unavailable) for item in panel.get("items", [])]})
  return {"title": section.get("title", ""), "description": section.get("description", ""), "available": not unavailable,
          "items": items, "groups": groups}


def _own(key: str, title: str, description: str, ctx: Context, rules: list[Rule]) -> Model:
  """A switch on one of CactiConfig's own pages. It is not on the device's list, so it can be changed only while offroad."""
  return setting({"key": key, "widget": "toggle", "title": title, "description": description, "enablement": [OFFROAD_ONLY, *rules]}, ctx, [], [])


def _sharing(ctx: Context, live: Live) -> Model:
  connect, firehose, sunnylink, telemetry = data_controls.CONNECT, data_controls.FIREHOSE, data_controls.SUNNYLINK, data_controls.TELEMETRY
  titles = {connect: "comma connect", firehose: "firehose", sunnylink: "sunnylink", telemetry: "sunnylink telemetry"}
  ctx = replace(ctx, titles=ctx.titles | titles)
  return {
    "id": "sharing",
    "label": "Data sharing",
    "description": "What this device shares with comma and with sunnylink. Each switch shares only what is recorded after it was last " +
                   "turned on. Turning one off also drops what was waiting to go.",
    "sections": [
      {"title": "comma", "description": "", "available": True, "groups": [], "items": [
        _own(connect, titles[connect], "Drive previews, remote access and uploads with comma connect. Drives recorded while this is " +
                                       "off stay on the device.", ctx, []),
        _own(firehose, titles[firehose], "Full logs and video of the drives, the device's own logs and statistics, and live data and " +
                                         "video in comma connect.", ctx, [param(connect, True)]),
        actions.pair_connect(ctx),
      ]},
      {"title": "sunnylink", "description": "", "available": True, "groups": [], "items": [
        _own(sunnylink, titles[sunnylink], "The connection to sunnylink. Its site can read and change the settings it shows. Turning it " +
                                           "on for the first time takes agreeing to its terms on the device's screen.", ctx, []),
        _own(telemetry, titles[telemetry], "Everything else sunnylink receives: uploads, files it asks for, device logs, statistics, " +
                                           "live data and video, and remote SSH. It can be off before sunnylink comes on.", ctx, []),
        _own("EnableSunnylinkUploader", "sunnylink uploader", "Uploads drives to sunnylink.", ctx, [param(telemetry, True)]),
        *actions.sunnylink(ctx, live),
      ]},
    ],
  }


def _file_section(file: ConfigFile, ctx: Context) -> Model:
  return {"title": "Settings file", "description": "", "available": True, "items": [], "groups": [],
          "file": {"id": file.id, "path": str(file.path), "reasons": unmet([OFFROAD_ONLY], ctx)}}


def _owntracks(ctx: Context, file: ConfigFile) -> Model:
  switch = listed_item("OwnTracksEnabled")
  return {
    "id": "owntracks",
    "label": "OwnTracks",
    "description": "Reports the car's position to your own MQTT broker.",
    "sections": [
      {"title": "", "description": "", "available": True, "groups": [],
       "items": [setting(switch, ctx, [], [])] if switch else [_own("OwnTracksEnabled", "OwnTracks Location Reporting", "", ctx, [])],
       "rows": [row("Status", ctx.value("OwnTracksStatus") or "not running")]},
      _file_section(file, ctx),
    ],
  }


def _public_key(file: ConfigFile) -> str:
  key = files.backup_public_key(file)
  if key:
    return key
  identity = files.backup_identity(file)
  if identity.is_file():  # the backup still works without that file, because it signs in with the key alone
    return f"there is a key, but its public half isn't at {identity}.pub. On the device, “ssh-keygen -y -f {identity}” prints it"
  return "none yet. The feature's README says how to make the key"


def _rsyncbackup(ctx: Context, file: ConfigFile) -> Model:
  reasons = unmet([OFFROAD_ONLY], ctx)
  copy_all = {
    "key": "copy_all", "path": COPY_ALL, "widget": "toggle", "title": "Copy everything once",
    "description": "While this is on, the list of files to leave out is ignored. " +
                   "It turns itself off once everything is copied, and whenever the backup starts.",
    "details": "", "set": True, "available": True, "enabled": not reasons, "reasons": reasons, "notes": [], "confirm": {}, "items": [],
    "value": files.copy_all(file),
  }
  return {
    "id": "rsyncbackup",
    "label": "rsync backup",
    "description": "Copies drives and logs to your own server over SSH while the device is on your Wi-Fi network.",
    "sections": [
      {"title": "", "description": "", "available": True, "groups": [],
       "items": [_own("RsyncBackupEnabled", "rsync backup", "", ctx, []), copy_all],
       "rows": [row("Status", files.backup_status(file) or ctx.value("RsyncBackupStatus") or "not running"),
                row("Public key", _public_key(file))]},
      _file_section(file, ctx),
    ],
  }


def pages(params: Params, live: Live, config_files: dict[str, ConfigFile]) -> Model:
  now = state(params, live)
  ctx = context(params, now)
  # the device's functions, on the pages where its own menus have them (actions.py)
  functions: dict[str, Callable[[], list[Model]]] = {
    "device": lambda: [actions.power(ctx, live)], "software": lambda: actions.updates(ctx, live), "developer": lambda: [actions.ssh_keys(ctx)]}
  out: list[Model] = []
  for panel in sorted(schema().get("panels", []), key=lambda panel: panel.get("order", 0)):
    page = {"id": panel.get("id", ""), "label": panel.get("label", ""), "description": panel.get("description", ""),
            "sections": [_section(section, ctx) for section in panel.get("sections", [])] + functions.get(panel.get("id"), list)()}
    if panel.get("id") == "models":
      page["block"] = "models"  # the models themselves, which the page reads on their own (models.py)
    out.append(page)
  vehicle = (schema().get("vehicle_settings") or {}).get(ctx.capabilities.get("brand") or "")
  if vehicle:
    out.append({"id": "vehicle", "label": "Vehicle", "description": vehicle.get("description", ""),
                "sections": [_section(vehicle | {"description": ""}, ctx)]})
  out.append({"id": "maps", "label": "Maps", "description": "Offline maps, for speed limits and road names from the map.", "sections": [], "block": "maps"})
  out += [_sharing(ctx, live), _owntracks(ctx, config_files["owntracks"]), _rsyncbackup(ctx, config_files["rsyncbackup"])]
  return {"state": now, "pages": out}


def find(model: Model, path: str) -> Model | None:
  """The setting of the pages that is changed at this path."""
  def among(items: list[Model]) -> Model | None:
    for item in items:
      if item.get("path") == path:
        return item
      if (found := among(item.get("items", []))) is not None:
        return found
    return None

  for page in model["pages"]:
    for section in page["sections"]:
      for items in [section["items"], *(group["items"] for group in section["groups"])]:
        if (found := among(items)) is not None:
          return found
  return None
