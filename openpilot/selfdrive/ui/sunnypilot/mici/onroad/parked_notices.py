"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Short notices from background services at the bottom of the onroad view. They show only below
NOTICE_SPEED_MPH and while no driving alert is showing, so they never compete with driving.
"""
import time

import raylib_nb as rl

import openpilot.cereal.messaging as messaging
from openpilot.common.constants import CV
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.owntracks.catchup import CatchupNotice
from openpilot.sunnypilot.rsyncbackup.notice import BackupNotice
from openpilot.system.ui.lib.application import FontWeight, TextAlignment, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets.label import gui_label

NOTICE_SPEED_MPH = 10
BANNER_HEIGHT = 50  # with one line of text
LINE_HEIGHT = 32  # more for a second line
BANNER_ROUNDNESS = 0.45  # of a one-line banner
BANNER_GAP = 6
BANNER_MARGIN = 20
BANNER_MARGIN_RIGHT = 52  # clear of the confidence ball, which moves up and down the right edge
BANNER_BOTTOM = 66  # clear of the torque bar along the bottom, and of the steering wheel when navigation moves it here
BANNER_PADDING = 12  # between the banner's sides and its text
FONT_SIZE = 30
SEPARATOR = " • "  # a service puts it between what it is doing and how much is left


def text_width(text: str) -> float:
  return measure_text_cached(gui_app.font(FontWeight.NORMAL), text, FONT_SIZE).x


def split(text: str, width: float) -> list[str]:
  """One line if the text fits the width, otherwise two. The text is split at the separator if it has one, and otherwise
  at the space that leaves the wider of the two lines as narrow as it can be."""
  if text_width(text) <= width or " " not in text:
    return [text]
  if SEPARATOR in text:
    return text.split(SEPARATOR, 1)
  words = text.split(" ")
  halves = [[" ".join(words[:i]), " ".join(words[i:])] for i in range(1, len(words))]
  return min(halves, key=lambda half: max(text_width(half[0]), text_width(half[1])))


class ParkedNotices:
  def __init__(self):
    self._sm = messaging.SubMaster(["ownTracksCatchup", "rsyncBackupState"])
    self._owntracks = CatchupNotice()
    self._backup = BackupNotice()

  def texts(self, now: float) -> list[str]:
    """Each service's notice, if it has one. The first is drawn lowest."""
    texts = []
    if self._sm.all_checks(["ownTracksCatchup"]):
      state = self._sm["ownTracksCatchup"]
      texts.append(self._owntracks.text(state.remaining, state.completedAt, state.acknowledged, now))
    if self._sm.all_checks(["rsyncBackupState"]):
      backup = self._sm["rsyncBackupState"]
      texts.append(self._backup.text(str(backup.phase), backup.remainingSegments, backup.completedAt, now))
    return [t for t in texts if t]

  def render(self, area: rl.Rectangle, alert_showing: bool):
    self._sm.update(0)
    if alert_showing or not ui_state.sm.all_checks(["carState"]):
      return
    if abs(ui_state.sm["carState"].vEgo * CV.MS_TO_MPH) >= NOTICE_SPEED_MPH:
      return
    width = area.width - BANNER_MARGIN - BANNER_MARGIN_RIGHT
    y = area.y + area.height - BANNER_BOTTOM
    for text in self.texts(time.monotonic()):
      lines = split(text, width - 2 * BANNER_PADDING)
      height = BANNER_HEIGHT + (len(lines) - 1) * LINE_HEIGHT
      y -= height
      banner = rl.Rectangle(area.x + BANNER_MARGIN, y, width, height)
      # roundness is a share of the shorter side, so it is scaled to keep the same corners on a taller banner
      rl.draw_rectangle_rounded(banner, BANNER_ROUNDNESS * BANNER_HEIGHT / height, 10, rl.Color(20, 20, 20, 220))
      line_height = height / len(lines)
      for n, line in enumerate(lines):
        line_rect = rl.Rectangle(banner.x, banner.y + n * line_height, banner.width, line_height)
        gui_label(line_rect, line, font_size=FONT_SIZE, alignment=TextAlignment.CENTER)
      y -= BANNER_GAP
