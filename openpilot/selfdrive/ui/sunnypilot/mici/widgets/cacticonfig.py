"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

CactiConfig on the device's screen: the switch that starts and stops it, and the pages that say where to open it.
"""
import time
from collections.abc import Callable

import raylib_nb as rl

from openpilot.selfdrive.ui.mici.widgets.button import COMPLICATION_SIZE, BigButton, BigParamControl
from openpilot.selfdrive.ui.mici.widgets.qr import QR
from openpilot.sunnypilot.cacticonfig import status
from openpilot.sunnypilot.cacticonfig.status import Status
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel
from openpilot.system.ui.widgets.scroller import NavScroller

STATUS_READ_INTERVAL = 1.0  # s. The service writes its status, and this widget only reads it
STARTING = 15.0  # s without a report from the service before the switch stops saying "starting"


class Told:
  """What the service last said, read at most once a second however many widgets ask."""

  def __init__(self) -> None:
    self._status: Status | None = None
    self._next_read = 0.0

  def get(self) -> Status | None:
    now = time.monotonic()
    if now >= self._next_read:
      self._next_read = now + STATUS_READ_INTERVAL
      self._status = status.read(status.default_path())
    return self._status

  def serving(self) -> Status | None:
    """The status while the page is being served, else None."""
    told = self.get()
    return told if told is not None and told.serving else None


told = Told()


def switch_text(now: Status | None, fits: Callable[[str], bool] = lambda text: True, silent_for: float = 0.) -> str:
  """The switch's second line while it is on. An address too long for the line is shown without its port.
  A service that has reported nothing for a while has stopped by itself. Turning the switch off and on starts it again."""
  if now is None:
    return "starting" if silent_for < STARTING else "not running"
  if now.serving:
    return now.address if fits(now.address) else now.address.rpartition(":")[0]
  return {status.WAITING: "waiting for wi-fi", status.BUSY: "port in use"}[now.state]


def fitting_size(width_at: Callable[[int], float], width: float, largest: int, smallest: int) -> int:
  """The largest font size, in steps of two, at which a text fits the width."""
  return next((size for size in range(largest, smallest, -2) if width_at(size) <= width), smallest)


class CactiConfigToggle(BigParamControl):
  def __init__(self):
    super().__init__("cacticonfig", "CactiConfigEnabled",
                     description="Serves this device's settings as a web page on its Wi-Fi address. " +
                                 "That works while the device is the hotspot too. " +
                                 "It stays on until it is turned off here or the device restarts. " +
                                 "CactiConfig link shows where to open the page.")
    self._silent_since: float | None = None

  def _silent_for(self, now: Status | None) -> float:
    """How long the switch has been on without a report from the service."""
    if now is not None or not self._checked:
      self._silent_since = None
      return 0.
    if self._silent_since is None:
      self._silent_since = time.monotonic()
    return time.monotonic() - self._silent_since

  def _fits(self, text: str) -> bool:
    return measure_text_cached(gui_app.font(FontWeight.ROMAN), text, COMPLICATION_SIZE).x <= self._subtitle_width_hint()

  def _update_state(self):
    super()._update_state()
    now = told.get()
    silent_for = self._silent_for(now)
    value = switch_text(now, self._fits, silent_for) if self._checked else ""
    if value != self.get_value():
      self.set_value(value)


class CactiConfigLinkButton(BigButton):
  def __init__(self):
    # the picture is for the description only, because on the button it would be in the title's way
    super().__init__("cacticonfig\nlink", description_icon=gui_app.texture("icons_mici/settings/device/phone.png", 85, 64),
                     description="Shows a QR code that opens CactiConfig on a phone or computer. " +
                                 "It has to be on the same Wi-Fi network as this device. " +
                                 "A swipe shows the web address and token to type instead.")
    self.set_enabled(lambda: told.serving() is not None)
    self.set_click_callback(lambda: gui_app.push_widget(CactiConfigLinkPages()))


class TypedLink(Widget):
  """The web address and the token in large type, for a browser that can't scan the code."""
  PADDING = 30
  CAPTION_SIZE = 28
  LARGEST, SMALLEST = 46, 26

  def __init__(self):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, gui_app.width - 40, 180))
    caption_color = rl.Color(255, 255, 255, int(255 * 0.9 * 0.65))
    self._captions = [UnifiedLabel(text, self.CAPTION_SIZE, FontWeight.ROMAN, caption_color, wrap_text=False) for text in ("web address", "token")]
    self._values = [UnifiedLabel("", self.LARGEST, FontWeight.BOLD, wrap_text=False, elide=False) for _ in self._captions]

  def set_link(self, now: Status) -> None:
    font, width = gui_app.font(FontWeight.BOLD), self._rect.width - 2 * self.PADDING
    for label, text in zip(self._values, (f"http://{now.address}", now.token), strict=True):
      label.set_text(text)
      label.set_font_size(fitting_size(lambda size, text=text: measure_text_cached(font, text, size).x, width, self.LARGEST, self.SMALLEST))

  def _render(self, _):
    rl.draw_rectangle_rounded(self._rect, 0.4, 10, rl.Color(255, 255, 255, int(255 * 0.15)))
    x, width = self._rect.x + self.PADDING, self._rect.width - 2 * self.PADDING
    for row, (caption, value) in enumerate(zip(self._captions, self._values, strict=True)):
      y = self._rect.y + 12 + row * 82
      caption.render(rl.Rectangle(x, y, width, self.CAPTION_SIZE))
      value.render(rl.Rectangle(x, y + self.CAPTION_SIZE, width, self.LARGEST))


class CactiConfigLinkPages(NavScroller):
  """The QR code that opens the page signed in. To its right are the address and token to type."""

  def __init__(self):
    super().__init__()
    self._link = ""
    self._qr = QR("")
    self._typed = TypedLink()
    self._scroller.add_widgets([self._qr, self._typed])
    self._follow()

  def _show(self, now: Status) -> None:
    if now.link == self._link:
      return
    self._link = now.link
    self._typed.set_link(now)
    self._qr._url = now.link
    if self._qr._texture and self._qr._texture.id != 0:
      rl.unload_texture(self._qr._texture)
    self._qr._texture = self._qr._generate_qr_code()

  def _follow(self) -> None:
    """Keeps to what is served. When the address moves, the code and the text move with it."""
    now = told.serving()
    if now is not None:
      self._show(now)
    elif gui_app.get_active_widget() is self:
      self.dismiss()  # no longer served, so nothing here would open

  def _update_layout_rects(self):
    super()._update_layout_rects()
    self._qr.set_rect(rl.Rectangle(self._qr.rect.x, self._qr.rect.y, self._rect.height, self._rect.height))

  def _update_state(self):
    super()._update_state()
    self._follow()
