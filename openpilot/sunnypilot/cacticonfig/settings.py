"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Every saved value the device knows (params_keys.h), as stored: its name, type, flags, default and what is on
disk now. Values are read from their files, so what is shown is what is stored, whatever its type says.
"""
import json
import re
from functools import cache
from pathlib import Path
from typing import Any

from openpilot.cereal import custom, log, messaging
from opendbc.car.structs import car
from openpilot.common import params as params_module
from openpilot.common.params import ParamKeyType, Params

FLAGS = {  # params.h's names, as the page words them
  "PERSISTENT": "persistent",
  "CLEAR_ON_MANAGER_START": "cleared when the manager starts",
  "CLEAR_ON_ONROAD_TRANSITION": "cleared going onroad",
  "CLEAR_ON_OFFROAD_TRANSITION": "cleared going offroad",
  "DONT_LOG": "not logged",
  "DEVELOPMENT_ONLY": "development only",
  "CLEAR_ON_IGNITION_ON": "cleared at ignition",
  "BACKUP": "backed up",
}
KEYS_FILE = Path(params_module.__file__).with_name("params_keys.h")
KEY_ENTRY = re.compile(r'\{"(\w+)",\s*\{([A-Z_ |]+),')
PREVIEW_LENGTH = 80  # characters of a value in the list
HEX_LIMIT = 2048  # bytes of a value shown as hex

# Stored messages that can be shown as text. Other bytes are shown as text if they are text, as hex if not.
CAR_PARAMS = ("CarParams", "CarParamsCache", "CarParamsPersistent", "CarParamsPrevRoute")
CAR_PARAMS_SP = ("CarParamsSP", "CarParamsSPCache", "CarParamsSPPersistent")
EVENTS = ("CalibrationParams", "LiveDelay", "LiveParametersV2", "LiveTorqueParameters")


class UnknownSetting(Exception):
  pass


def sensitive(key: str) -> bool:
  """Whether a value is a password or the like. The list leaves such values out, and the page shows them only when asked."""
  return key.endswith(("Token", "Key", "Password"))


@cache
def _flags() -> dict[str, list[str]]:
  """Each setting's flags, read from the list the build was made from. (Params can list the keys that have
  a flag, but what it returns for that isn't usable.)"""
  try:
    entries = KEY_ENTRY.findall(KEYS_FILE.read_text(encoding="utf-8"))
  except OSError:
    return {}
  return {key: [FLAGS[flag] for flag in flags.replace(" ", "").split("|") if flag in FLAGS] for key, flags in entries}


@cache
def _schema() -> dict[str, Any]:
  from openpilot.sunnypilot.sunnylink.tools.generate_settings_schema import generate_schema
  return generate_schema()


def schema() -> dict[str, Any]:
  """The device's own settings list, the one its settings pages are drawn from. It is read once and shared, so don't
  change it. It is empty while the file can't be read, and the next call tries again."""
  try:
    return _schema()
  except Exception:
    return {}


def _items(node: Any, page: str, found: dict[str, dict[str, Any]]) -> None:
  if isinstance(node, dict):
    if "key" in node and "widget" in node:
      found.setdefault(node["key"], {"title": node.get("title", ""), "description": node.get("description", ""), "page": page, "item": node})
    for child in node.values():
      _items(child, page, found)
  elif isinstance(node, list):
    for child in node:
      _items(child, page, found)


@cache
def _listed() -> dict[str, dict[str, Any]]:
  found: dict[str, dict[str, Any]] = {}
  for panel in schema().get("panels", []):
    _items(panel, panel.get("label", ""), found)
  for brand, sections in (schema().get("vehicle_settings") or {}).items():
    _items(sections, f"Vehicle ({brand})", found)
  return found


@cache
def listed() -> dict[str, dict[str, str]]:
  """The settings the device's list describes: title, description and page for each."""
  return {key: {name: entry[name] for name in ("title", "description", "page")} for key, entry in _listed().items()}


@cache
def choices() -> dict[str, dict[Any, str]]:
  """The names of each listed setting's choices, by value."""
  return {key: {option["value"]: str(option.get("label", option["value"])) for option in entry["item"]["options"]}
          for key, entry in _listed().items() if entry["item"].get("options")}


def listed_item(key: str) -> dict[str, Any] | None:
  """A setting's entry in the device's list, as it is written there."""
  entry = _listed().get(key)
  return entry["item"] if entry else None


def stored(params: Params, key: str) -> bytes | None:
  try:
    return Path(params.get_param_path(key)).read_bytes()
  except OSError:
    return None


def _as_text(raw: bytes) -> str | None:
  try:
    text = raw.decode("utf-8")
  except UnicodeDecodeError:
    return None
  return text if all(c.isprintable() or c in "\n\r\t" for c in text) else None


def _message(key: str, raw: bytes) -> str | None:
  struct = car.CarParams if key in CAR_PARAMS else custom.CarParamsSP if key in CAR_PARAMS_SP else log.Event if key in EVENTS else None
  if struct is None:
    return None
  try:
    return json.dumps(messaging.log_from_bytes(raw, struct).to_dict(), indent=2, default=lambda b: b.hex() if isinstance(b, bytes) else str(b))
  except Exception:
    return None


def render(key: str, kind: ParamKeyType, raw: bytes) -> tuple[str, str, bool]:
  """A stored value as text for the page. Returns the text, its form (text, json, message or hex) and whether it was
  cut short."""
  if kind == ParamKeyType.BYTES and (message := _message(key, raw)) is not None:
    return message, "message", False
  text = _as_text(raw)
  if text is None:
    return raw[:HEX_LIMIT].hex(" "), "hex", len(raw) > HEX_LIMIT
  if kind == ParamKeyType.JSON:
    try:
      return json.dumps(json.loads(text), indent=2), "json", False
    except ValueError:
      pass
  return text, "text", False


def _default(params: Params, key: str, kind: ParamKeyType) -> str | None:
  value = params.get_default_value(key)
  if value is None:
    return None
  if kind == ParamKeyType.BOOL:
    return "1" if value else "0"
  if kind == ParamKeyType.JSON:
    return json.dumps(value)
  if kind == ParamKeyType.BYTES:
    return _as_text(value) or f"{len(value)} bytes"
  return str(value)


def _describe(params: Params, key: str) -> tuple[dict[str, Any], ParamKeyType, bytes | None]:
  try:
    kind = params.get_type(key)
  except Exception as e:
    raise UnknownSetting(key) from e
  raw = stored(params, key)
  entry: dict[str, Any] = {
    "key": key,
    "type": kind.name.lower(),
    "flags": _flags().get(key, []),
    "default": _default(params, key, kind),
    "set": raw is not None,
    "size": len(raw) if raw is not None else 0,
    "sensitive": sensitive(key),
    **listed().get(key, {"title": "", "description": "", "page": ""}),
  }
  return entry, kind, raw


def summary(params: Params) -> list[dict[str, Any]]:
  """Every setting, with a short form of its value. Sensitive values and ones that aren't text are left out."""
  entries = []
  for name in sorted(k.decode() for k in params.all_keys()):
    entry, kind, raw = _describe(params, name)
    preview, binary = "", False
    if raw is not None and not entry["sensitive"]:
      text = _as_text(raw)
      binary = text is None or (kind == ParamKeyType.BYTES and name in CAR_PARAMS + CAR_PARAMS_SP + EVENTS)
      if not binary and text is not None:
        line = " ".join(text.split())
        preview = line if len(line) <= PREVIEW_LENGTH else line[:PREVIEW_LENGTH - 1] + "…"
    entries.append({**entry, "preview": preview, "binary": binary})
  return entries


def detail(params: Params, key: str, reveal: bool = False) -> dict[str, Any]:
  """One setting with its whole value. A sensitive one's value only when asked for."""
  entry, kind, raw = _describe(params, key)
  hidden = entry["sensitive"] and raw is not None and not reveal
  text, form, cut = render(key, kind, raw) if raw is not None and not hidden else ("", "text", False)
  return {**entry, "value": text, "form": form, "cut": cut, "hidden": hidden}
