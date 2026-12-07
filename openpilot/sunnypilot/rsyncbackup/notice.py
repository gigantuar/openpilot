"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
COMPLETED_SHOWN_S = 5.0  # how long "backed up" shows
COMPLETED_FRESH_S = 60.0  # a completion older than this isn't announced any more


class BackupNotice:
  """The onroad notice's text. Called only while a notice can show, so a completion is announced when it can be seen."""
  def __init__(self):
    self._shown_completion = 0.
    self._visible_until = 0.

  def text(self, phase: str, remaining: int, completed_at: float, now: float) -> str:
    if completed_at:
      if completed_at != self._shown_completion and 0 <= now - completed_at < COMPLETED_FRESH_S:
        self._shown_completion = completed_at
        self._visible_until = now + COMPLETED_SHOWN_S
      return "Drive backed up through arrival" if completed_at == self._shown_completion and now < self._visible_until else ""
    if phase == "finishing":
      return "Backup waiting for the last segment"
    if phase == "paused":
      return "Backup paused"
    if phase == "copying":
      return f"Backing up drive • {remaining} left" if remaining else "Backing up drive"
    return ""
