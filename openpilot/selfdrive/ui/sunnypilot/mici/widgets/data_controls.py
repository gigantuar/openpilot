"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
from collections.abc import Callable

import raylib_nb as rl

from openpilot.common.params import Params
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigToggle
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog
from openpilot.sunnypilot import data_controls
from openpilot.sunnypilot.data_controls import CONNECT, FIREHOSE
from openpilot.system.ui.lib.application import MousePos, gui_app


class SharingToggle(BigToggle):
  """A switch for sharing data. Turning it on takes a slide, and turning it off takes a tap."""
  def __init__(self, text: str, icon: rl.Texture, toggle_callback: Callable[[bool], None], initial_state: bool = False,
               description: str = "", name: str | None = None):
    super().__init__(text, initial_state=initial_state, toggle_callback=toggle_callback, description=description)
    self._icon = icon
    self._slide_text = f"slide to turn on\n{name or text}"

  def _handle_mouse_release(self, mouse_pos: MousePos):
    if self._checked:
      super()._handle_mouse_release(mouse_pos)
      return
    BigButton._handle_mouse_release(self, mouse_pos)
    gui_app.push_widget(BigConfirmationDialog(self._slide_text, self._icon, self._turn_on))

  def _turn_on(self):
    self._checked = True
    if self._toggle_callback:
      self._toggle_callback(True)

  def is_on(self) -> bool:
    return self._checked


class DataControlToggle(SharingToggle):
  """Turning one on first saves where its sharing starts, so what was recorded while it was off stays on the device."""
  def __init__(self, text: str, key: str, icon: rl.Texture, description: str):
    self.params = Params()
    self.key = key
    super().__init__(text, icon, self._switched, initial_state=data_controls.enabled(self.params, key), description=description)

  def _switched(self, on: bool):
    data_controls.switched(self.params, self.key, on)
    self.params.put_bool(self.key, on, block=True)


def comma_connect_toggle() -> DataControlToggle:
  return DataControlToggle("comma connect", CONNECT, gui_app.texture("icons_mici/settings/comma_icon.png", 33, 60),
                           "Drive previews, remote access and uploads with comma connect. " +
                           "Drives recorded while this is off stay on this device.")


def firehose_toggle(connect: DataControlToggle) -> DataControlToggle:
  toggle = DataControlToggle("firehose", FIREHOSE, gui_app.texture("icons_mici/settings/firehose.png", 52, 62),
                             "Share full logs and video from your drives, and this device's own logs and statistics, " +
                             "to help train openpilot. Live data and video in comma connect need this too. " +
                             "Nothing this covers that is recorded while it's off leaves this device.")
  toggle.set_enabled(connect.is_on)
  return toggle
