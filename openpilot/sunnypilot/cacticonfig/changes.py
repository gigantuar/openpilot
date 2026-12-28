"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Changing a setting. There are two ways in:

- From a settings page. The setting has to be on the pages and changeable now by its rules, and the value has
  to be one the setting offers.
- By hand, for any saved value the build knows. This works only while offroad, and the text has to fit the
  value's type. Nothing checks that openpilot can use it.

Either way, the switches for what the device shares go through the same steps as on the device's own screen,
so that sharing starts from now.
"""
import datetime
import json
import math
from typing import Any

from openpilot.common.params import ParamKeyType, Params, UnknownKeyName
from openpilot.common.version import sunnylink_consent_version
from openpilot.sunnypilot import data_controls
from openpilot.sunnypilot.cacticonfig import files, pages
from openpilot.sunnypilot.cacticonfig.device import state
from openpilot.sunnypilot.cacticonfig.errors import NotFound, Refused, not_now
from openpilot.sunnypilot.cacticonfig.files import ConfigFile
from openpilot.sunnypilot.cacticonfig.live import Live
from openpilot.sunnypilot.cacticonfig.settings import sensitive, stored

SHARING = (data_controls.CONNECT, data_controls.FIREHOSE, data_controls.SUNNYLINK, data_controls.TELEMETRY)
# Requests to the device, not settings. Turning one on restarts it, powers it off or removes openpilot
ACTIONS = ("DoReboot", "DoShutdown", "DoUninstall")
# The switch on the device's screen that starts this page's own server
SCREEN_ONLY = ("CactiConfigEnabled",)
STARTING_POINT = "Where a switch's sharing starts. If it is changed by hand, the device can send what was recorded while the switch was off."
CAUTIONS = {key: STARTING_POINT for keys in (data_controls.FROM_ROUTE, data_controls.FROM_BOOT, data_controls.FROM_LOG) for key in keys.values()} | \
           dict.fromkeys((data_controls.TELEMETRY_FROM_ROUTE, data_controls.TELEMETRY_FROM_BOOT, data_controls.TELEMETRY_FROM_LOG), STARTING_POINT)
OFFROAD_ONLY = "values outside the settings pages change only while offroad"
BRIEF = 60  # characters of a value in the terminal's note
# One test mode at a time, as on the device's own menu. Turning one on turns the others off
TEST_MODES = ("JoystickDebugMode", "LongitudinalManeuverMode", "LateralManeuverMode")
TRUE, FALSE = ("1", "true", "on", "yes"), ("0", "false", "off", "no")


def _brief(key: str, value: Any) -> str:
  if value is None:
    return "not set"
  if sensitive(key):
    return "(not shown)"
  text = " ".join((value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)).split())
  return text if len(text) <= BRIEF else text[:BRIEF - 1] + "…"


def _kind(params: Params, key: str) -> ParamKeyType:
  try:
    return params.get_type(key)
  except UnknownKeyName as e:
    raise NotFound from e


def _put(params: Params, key: str, value: Any) -> None:
  """Saves a value of the setting's own type, and waits until it is on disk."""
  on = bool(value)
  if key == data_controls.SUNNYLINK and on and not params.get_bool(key) and params.get("CompletedSunnylinkConsentVersion") != sunnylink_consent_version:
    raise not_now("sunnylink's terms have to be agreed to first, so turn it on at the device's screen")
  if key in (data_controls.CONNECT, data_controls.FIREHOSE) and on != data_controls.enabled(params, key):
    # done before the switch itself is saved. This sets where its sharing starts, or ends it. It is skipped for a
    # switch whose value doesn't change, because one that is on would start again from now and hold back what it
    # still had to send
    data_controls.switched(params, key, on)
  if isinstance(value, bool):
    params.put_bool(key, value, block=True)
  else:
    params.put(key, value, block=True)
  if key in (data_controls.SUNNYLINK, data_controls.TELEMETRY):
    data_controls.follow_telemetry(params)


def _whole(value: Any) -> int | None:
  if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value != int(value):
    return None
  return int(value)


def _typed(kind: ParamKeyType, value: Any) -> Any:
  """A value a settings page offers, as the setting's own type."""
  if kind == ParamKeyType.BOOL and isinstance(value, bool):
    return value
  if kind == ParamKeyType.INT and (whole := _whole(int(value) if isinstance(value, bool) else value)) is not None:
    return whole
  if kind == ParamKeyType.FLOAT and isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
    return round(float(value), 6)
  if kind == ParamKeyType.STRING and isinstance(value, (str, int, float)) and not isinstance(value, bool):
    return str(value)
  raise Refused("the value doesn't fit this setting's type")


def _offered(item: pages.Model, value: Any) -> Any:
  """Checks a value against what the page offers for the setting. Returns it, or None for "not set"."""
  widget = item["widget"]
  if widget == "toggle":
    if not isinstance(value, bool):
      raise Refused("a switch takes true or false")
    return value
  if widget == "choice":
    option = next((option for option in item["options"] if pages.same(option["value"], value)), None)
    if option is None:
      raise Refused("that isn't one of the choices")
    if option["reasons"]:
      raise not_now(f"that choice can't be made now: {'; '.join(option['reasons'])}")
    return None if option["value"] == "" else option["value"]
  if widget == "number":
    number = pages.number(value)
    if number is None or (item["whole"] and _whole(number) is None):
      raise Refused("a whole number is needed" if item["whole"] else "a number is needed")
    low, high, step = item["min"], item["max"], item["step"]
    if not low <= number <= high:
      raise Refused(f"it has to be from {low} to {high}")
    steps = (number - low) / step
    if abs(steps - round(steps)) > 1e-6:
      raise Refused(f"it has to be in steps of {step} from {low}")
    return number
  raise Refused("this is shown here, not changed")


def change(params: Params, live: Live, config_files: dict[str, ConfigFile], path: str, value: Any) -> str:
  """A change from a settings page. Returns a line for the terminal."""
  item = pages.find(pages.pages(params, live, config_files), path)
  if item is None:
    raise NotFound
  if not item["enabled"]:
    raise not_now(f"this can't be changed now: {'; '.join(item['reasons'])}")
  wanted = _offered(item, value)
  if path == pages.COPY_ALL:
    files.set_copy_all(config_files["rsyncbackup"], wanted)
    return f"rsync backup, copy everything once: {'on' if wanted else 'off'}"
  key = item["key"]
  before = stored(params, key)
  if wanted is None:
    params.remove(key)
  else:
    _put(params, key, _typed(_kind(params, key), wanted))
  others = [other for other in TEST_MODES if other != key and params.get_bool(other)] if key in TEST_MODES and wanted is True else []
  for other in others:
    params.put_bool(other, False, block=True)
  also = f" (turned off: {', '.join(others)})" if others else ""
  return f"{key}: {_brief(key, before)} → {_brief(key, stored(params, key))}{also}"


# *** by hand ***

def by_hand(params: Params, live: Live, key: str) -> dict[str, Any]:
  """Whether a saved value can be changed by hand now, and what to know before doing it."""
  _kind(params, key)
  reasons = []
  if key in ACTIONS:
    reasons.append("this is a request to the device, not a setting")
  elif key in SCREEN_ONLY:
    reasons.append("this switch is on the device's screen only")
  elif not state(params, live)["offroad"]:
    reasons.append(OFFROAD_ONLY)
  return {"editable": not reasons, "reasons": reasons, "caution": CAUTIONS.get(key, "")}


def _from_text(kind: ParamKeyType, text: str) -> Any:
  try:
    if kind == ParamKeyType.BOOL:
      word = text.strip().lower()
      if word not in TRUE + FALSE:
        raise ValueError
      return word in TRUE
    if kind == ParamKeyType.INT:
      return int(text.strip())
    if kind == ParamKeyType.FLOAT:
      number = float(text.strip())
      if not math.isfinite(number):
        raise ValueError
      return number
    if kind == ParamKeyType.TIME:
      return datetime.datetime.fromisoformat(text.strip())
    if kind == ParamKeyType.JSON:
      value = json.loads(text)
      if not isinstance(value, (dict, list)):
        raise ValueError
      return value
  except ValueError:
    needs = {ParamKeyType.BOOL: "1 or 0", ParamKeyType.INT: "a whole number", ParamKeyType.FLOAT: "a number",
             ParamKeyType.TIME: "a date and time, like 2026-01-31T12:00:00", ParamKeyType.JSON: "JSON: a list or an object"}
    raise Refused(f"this value's type takes {needs[kind]}") from None
  return text.encode("utf-8") if kind == ParamKeyType.BYTES else text


def _allowed_by_hand(params: Params, live: Live, key: str) -> None:
  allowed = by_hand(params, live, key)
  if not allowed["editable"]:
    raise not_now("; ".join(allowed["reasons"]))


def set_by_hand(params: Params, live: Live, key: str, text: Any) -> str:
  kind = _kind(params, key)
  _allowed_by_hand(params, live, key)
  if not isinstance(text, str) or "\x00" in text:
    raise Refused("the value must be text")
  before = stored(params, key)
  _put(params, key, _from_text(kind, text))
  return f"{key}, by hand: {_brief(key, before)} → {_brief(key, stored(params, key))}"


def remove_by_hand(params: Params, live: Live, key: str) -> str:
  _kind(params, key)
  _allowed_by_hand(params, live, key)
  if key in SHARING:
    raise Refused("a sharing switch is turned on or off, not removed")
  before = stored(params, key)
  params.remove(key)
  return f"{key}, by hand: {_brief(key, before)} → removed"
