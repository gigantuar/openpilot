"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

OwnTracks location messages (https://owntracks.org/booklet/tech/json/) and when to send them.

Reports follow the OwnTracks app's "move" mode: one as soon as the car has moved
displacement_m since the last report, or interval_s has passed, whichever comes first.
owntracksd adds reports of its own for what happens in between (a mode change, a shift into or out of Park).
"""
import math
from dataclasses import dataclass
from typing import Any

EARTH_RADIUS = 6378137.0
COG_MIN_SPEED = 1.0  # m/s; the heading is unreliable when (nearly) stopped
MOVE_MODE = 2  # OwnTracks monitoring mode "move"

CONN_WIFI, CONN_MOBILE, CONN_OFFLINE = "w", "m", "o"


@dataclass(frozen=True)
class Fix:
  lat: float  # degrees
  lon: float  # degrees
  tst: int  # time of the fix, Unix seconds (GPS time)
  speed: float  # m/s
  bearing: float  # degrees
  acc: float  # horizontal accuracy, m
  alt: float | None = None  # above sea level, m
  vac: float | None = None  # vertical accuracy, m


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
  north = math.radians(lat2 - lat1) * EARTH_RADIUS
  east = math.radians(lon2 - lon1) * EARTH_RADIUS * math.cos(math.radians((lat1 + lat2) / 2))
  return math.hypot(north, east)


def location_message(fix: Fix, tid: str, conn: str, timer: bool, extras: dict[str, Any] | None = None) -> dict[str, Any]:
  """An OwnTracks location message. Optional fields are left out when zero, as the apps do."""
  msg: dict[str, Any] = {"_type": "location", "lat": round(fix.lat, 7), "lon": round(fix.lon, 7), "tst": int(fix.tst), "tid": tid}
  optional = {
    "acc": round(fix.acc),
    "alt": round(fix.alt) if fix.alt is not None else 0,
    "vac": round(fix.vac) if fix.alt is not None and fix.vac is not None else 0,
    "vel": round(fix.speed * 3.6),
    "cog": round(fix.bearing) % 360 if fix.speed >= COG_MIN_SPEED else 0,
  }
  msg.update({k: v for k, v in optional.items() if v})
  msg["conn"] = conn
  msg["m"] = MOVE_MODE
  if timer:
    msg["t"] = "t"  # "timer based publish in move mode"; a distance report carries no t ("automatic")
  if extras:
    msg.update(extras)
  return msg


class Trigger:
  """Decides when to report, like the OwnTracks app's move mode."""

  def __init__(self, displacement_m: float, interval_s: float):
    self.displacement_m = displacement_m
    self.interval_s = interval_s
    self.last: tuple[float, float, float] | None = None  # (monotonic time, lat, lon) of the last report

  def reset(self) -> None:
    self.last = None

  def check(self, now: float, lat: float, lon: float) -> str | None:
    """'first', 'distance', 'timer' or None."""
    if self.last is None:
      return "first"
    t, last_lat, last_lon = self.last
    if self.displacement_m > 0 and distance_m(last_lat, last_lon, lat, lon) >= self.displacement_m:
      return "distance"
    if now - t >= self.interval_s:
      return "timer"
    return None

  def reported(self, now: float, lat: float, lon: float) -> None:
    self.last = (now, lat, lon)

  def since_report(self, now: float) -> float:
    return now - self.last[0] if self.last is not None else math.inf

  def moved_since_report(self, lat: float, lon: float, min_m: float) -> bool:
    return self.last is None or distance_m(self.last[1], self.last[2], lat, lon) >= min_m
