"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Catching up. Reports held back by a dead zone or a refusing broker are sent once the connection is back. The
reporting process tracks the backlog by the broker's confirmations, and the onroad view shows its progress.
"""
from dataclasses import dataclass

COMPLETED_SHOWN_S = 5.0  # how long "caught up" shows
COMPLETED_FRESH_S = 60.0  # a completion older than this isn't announced any more


@dataclass
class Catchup:
  buffered: bool = False  # reports are waiting that couldn't be sent when they were made
  syncing: bool = False  # the backlog is draining, which means the broker has confirmed a report since sending resumed
  completed_at: float = 0.0  # monotonic seconds, zero until a backlog drains

  def mark_buffered(self):
    self.buffered = True
    self.syncing = False
    self.completed_at = 0.0

  def update(self, pending: int, confirmed: bool, sending: bool, now: float):
    if not self.buffered:
      return
    if pending == 0:
      self.completed_at = now if confirmed else 0.0
      self.buffered = self.syncing = False
    elif not sending:
      self.syncing = False
    elif confirmed:
      self.syncing = True


class CatchupNotice:
  """The onroad notice's text. Called only while a notice can show, so a completion is announced when it can be seen."""
  def __init__(self):
    self._shown_completion = 0.0
    self._visible_until = 0.0

  def text(self, remaining: int, completed_at: float, acknowledged: bool, now: float) -> str:
    if remaining:
      return f"OwnTracks syncing • {remaining} left"
    if completed_at <= 0 or not 0 <= now - completed_at < COMPLETED_FRESH_S:
      return ""
    if completed_at != self._shown_completion:
      self._shown_completion = completed_at
      self._visible_until = now + COMPLETED_SHOWN_S
    if now < self._visible_until:
      return "OwnTracks caught up" if acknowledged else "OwnTracks queue sent"
    return ""
