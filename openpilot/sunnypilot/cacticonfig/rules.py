"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

The rules of the device's settings list (settings_ui.json). This module says whether a rule holds now and, in words,
what it would take for it to hold. The same rules decide what the page offers and what the server accepts.
"""
import operator
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from openpilot.common.params import Params
from openpilot.sunnypilot.sunnylink.capabilities import CAPABILITY_LABELS, CAR_CAPABILITY_FIELDS

Rule = dict[str, Any]

OFFROAD_ONLY: Rule = {"type": "offroad_only"}
NOT_ENGAGED: Rule = {"type": "not_engaged"}
COMPARE: dict[str, Callable[[Any, Any], Any]] = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le, "==": operator.eq, "!=": operator.ne}


@dataclass(frozen=True)
class Context:
  params: Params
  offroad: bool
  engaged: bool
  capabilities: dict[str, Any]
  car_seen: bool = True  # until the device has seen a car, what depends on the car is unknown
  titles: dict[str, str] = field(default_factory=dict)  # each listed setting's title, for the wording
  choices: dict[str, dict[Any, str]] = field(default_factory=dict)  # and the names of its choices

  def value(self, key: str) -> Any:
    """A setting's value, or its default while it isn't set. None if it has neither, or if the name isn't known."""
    try:
      return self.params.get(key, return_default=True)
    except Exception:
      return None


def param(key: str, equals: Any) -> Rule:
  return {"type": "param", "key": key, "equals": equals}


def holds(rule: Rule, ctx: Context) -> bool:
  """Whether a rule holds now. A rule of a kind this module doesn't know never holds, and neither does its opposite."""
  return _holds(rule, ctx) is True


def _holds(rule: Rule, ctx: Context) -> bool | None:
  """Whether a rule holds, or None if that can't be told because this module doesn't know the rule's kind."""
  kind = rule.get("type")
  if kind == "offroad_only":
    return ctx.offroad
  if kind == "not_engaged":
    return not ctx.engaged
  if kind == "capability":
    return ctx.capabilities.get(rule.get("field", "")) == rule.get("equals")
  if kind == "param":
    value, wanted = ctx.value(rule.get("key", "")), rule.get("equals")
    return bool(value) == wanted if isinstance(wanted, bool) else value is not None and value == wanted
  if kind == "param_compare":
    value, other, compare = ctx.value(rule.get("key", "")), rule.get("value"), COMPARE.get(rule.get("op", ""))
    try:
      return compare is not None and value is not None and other is not None and bool(compare(value, other))
    except TypeError:
      return False
  if kind == "not":
    inner = _holds(rule.get("condition") or {}, ctx)
    return None if inner is None else not inner
  if kind in ("any", "all"):  # one part decides it, by holding (any) or by not holding (all), whatever the others are
    parts = [_holds(r, ctx) for r in rule.get("conditions", [])]
    decided = kind == "any"
    return decided if decided in parts else None if None in parts else not decided
  return None


def _name(key: str, ctx: Context) -> str:
  return f"“{ctx.titles[key]}”" if ctx.titles.get(key) else key


def _wording(rule: Rule, ctx: Context, wanted: bool) -> str:
  """What it takes for a rule to hold (or, with wanted False, not to hold)."""
  kind = rule.get("type")
  if kind == "offroad_only":
    return "only while offroad" if wanted else "only while onroad"
  if kind == "not_engaged":
    return "not while openpilot is engaged or steering" if wanted else "only while openpilot is engaged"
  if kind == "capability":
    name, equals = rule.get("field", ""), rule.get("equals")
    if name in CAR_CAPABILITY_FIELDS and not ctx.car_seen:
      return "depends on the car, and the device hasn't seen one yet"
    label = CAPABILITY_LABELS.get(name, name)
    if isinstance(equals, bool):
      return f"needs {label}" if equals == wanted else f"not with {label}"
    return f"needs {label}: {equals}" if wanted else f"not with {label}: {equals}"
  if kind == "param":
    name, equals = _name(rule.get("key", ""), ctx), rule.get("equals")
    if isinstance(equals, bool):
      return f"needs {name} {'on' if equals == wanted else 'off'}"
    choice = ctx.choices.get(rule.get("key", ""), {}).get(equals, equals)
    return f"needs {name} set to {choice}" if wanted else f"not with {name} set to {choice}"
  if kind == "param_compare":
    text = f"{_name(rule.get('key', ''), ctx)} {rule.get('op')} {rule.get('value')}"
    return f"needs {text}" if wanted else f"not while {text}"
  if kind == "not":
    return _wording(rule.get("condition") or {}, ctx, not wanted)
  if kind in ("any", "all"):
    # for "all" to hold, each part that doesn't hold has to. For "any" to hold, one of its parts has to. Reversed,
    # it is the other way round
    every = (kind == "all") == wanted
    parts = [_wording(r, ctx, wanted) for r in rule.get("conditions", []) if not every or holds(r, ctx) != wanted]
    parts = list(dict.fromkeys(parts))
    if every or len(parts) < 2:
      return " and ".join(parts)
    if all(part.startswith("needs ") for part in parts):
      return f"needs {' or '.join(part.removeprefix('needs ') for part in parts)}"
    return f"one of: {'; '.join(parts)}"
  return "a rule this version doesn't know"


def unmet(rules: list[Rule], ctx: Context) -> list[str]:
  """For each rule that doesn't hold now, what it would take. Empty when all hold."""
  return list(dict.fromkeys(_wording(rule, ctx, True) for rule in rules if not holds(rule, ctx)))
