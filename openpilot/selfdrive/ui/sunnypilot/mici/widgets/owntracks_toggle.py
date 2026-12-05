"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import time

from openpilot.selfdrive.ui.mici.widgets.button import BigParamControl

STATUS_READ_INTERVAL = 1.0  # s; the reporting process writes the status, this only reads it


def age_text(seconds: float) -> str:
  if seconds < 60:
    return "just now"
  if seconds < 3600:
    return f"{int(seconds // 60)} min ago"
  if seconds < 48 * 3600:
    return f"{int(seconds // 3600)} h ago"
  return f"{int(seconds // 86400)} days ago"


def short_status(status: str, last_report: int | None, now: float) -> str:
  """The toggle's second line: the status in brief, and how long ago the broker last confirmed a report."""
  if not status:
    return "starting"
  head, _, _ = status.partition(":")  # "not configured: edit ..." -> "not configured"
  parts = [p.strip() for p in head.split(",")][:2]
  text = ", ".join(parts)
  if last_report and (parts[0] in ("connected", "idle") or parts[0].startswith("sending")):
    text += f" · {age_text(max(0.0, now - last_report))}"
  return text


class OwnTracksToggle(BigParamControl):
  def __init__(self):
    super().__init__("owntracks location", "OwnTracksEnabled",
                     description="Report the car's position to your OwnTracks server while driving. " +
                                 "Set the server up in /data/owntracks/config.toml over SSH; " +
                                 "the file is created the first time this is turned on.")
    self._next_read = 0.0

  def _update_state(self):
    super()._update_state()
    now = time.monotonic()
    if now < self._next_read:
      return
    self._next_read = now + STATUS_READ_INTERVAL
    value = ""
    if self._checked:
      wall_now = time.time()  # noqa: TID251  the last-report time is a Unix time
      value = short_status(self.params.get("OwnTracksStatus") or "", self.params.get("OwnTracksLastReport"), wall_now)
    if value != self.get_value():
      self.set_value(value)
