"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import time

from openpilot.selfdrive.ui.mici.widgets.button import BigParamControl

STATUS_READ_INTERVAL = 1.0  # s. The reporting process writes the status, and this widget only reads it


def short_status(status: str) -> str:
  """The toggle's second line: the status in brief. The full text is in OwnTracksStatus, for SSH."""
  if not status:
    return "starting"
  head, _, _ = status.partition(":")  # "not configured: edit ..." -> "not configured"
  return ", ".join(p.strip() for p in head.split(",")[:2])


class OwnTracksToggle(BigParamControl):
  def __init__(self):
    super().__init__("owntracks location", "OwnTracksEnabled",
                     description="Report the car's position to your OwnTracks server while driving. " +
                                 "Set the server up in /data/owntracks/config.toml over SSH. " +
                                 "The file is created the first time this is turned on.")
    self._next_read = 0.0

  def _update_state(self):
    super()._update_state()
    now = time.monotonic()
    if now < self._next_read:
      return
    self._next_read = now + STATUS_READ_INTERVAL
    value = ""
    if self._checked:
      value = short_status(self.params.get("OwnTracksStatus") or "")
    if value != self.get_value():
      self.set_value(value)
