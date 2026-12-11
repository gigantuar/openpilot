"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import time

from openpilot.selfdrive.ui.mici.widgets.button import BigParamControl
from openpilot.selfdrive.ui.sunnypilot.mici.widgets.owntracks_toggle import STATUS_READ_INTERVAL, short_status


class RsyncBackupToggle(BigParamControl):
  def __init__(self):
    super().__init__("rsync\nbackup", "RsyncBackupEnabled",
                     description="Copy your drives to your own server with rsync over SSH while on your Wi-Fi network. " +
                                 "Set it up in /data/rsyncbackup/config.toml over SSH; " +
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
      value = short_status(self.params.get("RsyncBackupStatus") or "")
    if value != self.get_value():
      self.set_value(value)
