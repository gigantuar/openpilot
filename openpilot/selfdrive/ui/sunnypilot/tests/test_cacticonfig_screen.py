"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

CactiConfig's switch and link pages on the device's screen, without their drawing.
"""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from openpilot.selfdrive.ui.sunnypilot.mici.widgets import cacticonfig as ui
from openpilot.sunnypilot.cacticonfig import status
from openpilot.sunnypilot.cacticonfig.status import Status

HOME = Status(status.SERVING, "192.168.1.50:8282", "ABCD-EFGH")
HOTSPOT = Status(status.SERVING, "192.168.43.1:8282", "ABCD-EFGH")


class TestSwitchText(unittest.TestCase):
  def test_each_state_in_brief(self):
    self.assertEqual(ui.switch_text(None), "starting")
    self.assertEqual(ui.switch_text(None, silent_for=ui.STARTING - 0.1), "starting")
    self.assertEqual(ui.switch_text(None, silent_for=ui.STARTING), "not running")  # it stopped by itself
    self.assertEqual(ui.switch_text(HOTSPOT, silent_for=ui.STARTING), "192.168.43.1:8282")
    self.assertEqual(ui.switch_text(Status(status.WAITING)), "waiting for wi-fi")
    self.assertEqual(ui.switch_text(Status(status.BUSY)), "port in use")
    self.assertEqual(ui.switch_text(HOTSPOT), "192.168.43.1:8282")

  def test_an_address_too_long_for_the_line_goes_without_its_port(self):
    longest = Status(status.SERVING, "192.168.100.200:8282", "ABCD-EFGH")
    self.assertEqual(ui.switch_text(longest, lambda text: len(text) <= 18), "192.168.100.200")
    self.assertEqual(ui.switch_text(HOTSPOT, lambda text: len(text) <= 18), "192.168.43.1:8282")

  def test_the_largest_type_that_fits(self):
    def per_size(size: int) -> float:  # a text ten letters wide
      return size * 10.

    self.assertEqual(ui.fitting_size(per_size, 500, 46, 26), 46)
    self.assertEqual(ui.fitting_size(per_size, 345, 46, 26), 34)
    self.assertEqual(ui.fitting_size(per_size, 100, 46, 26), 26)  # never smaller than can be read


class Screen(unittest.TestCase):
  def setUp(self):
    super().setUp()
    folder = Path(tempfile.mkdtemp())
    self.addCleanup(shutil.rmtree, folder, True)
    self.path = folder / "cacticonfig"
    self.enterContext(mock.patch.object(ui.status, "default_path", return_value=self.path))
    self.told = ui.Told()
    self.enterContext(mock.patch.object(ui, "told", self.told))

  def tell(self, now: Status | None) -> None:
    """What the service says from now on, as if a second had passed since the screen last looked."""
    status.remove(self.path)
    if now is not None:
      status.write(now, self.path)
    self.told._next_read = 0.0


class TestWhatTheScreenReads(Screen):
  def test_nothing_while_the_service_isnt_running(self):
    self.assertIsNone(self.told.get())
    self.assertIsNone(self.told.serving())

  def test_serving_only_while_it_serves(self):
    for now in (Status(status.WAITING), Status(status.BUSY)):
      self.tell(now)
      self.assertEqual(self.told.get(), now)
      self.assertIsNone(self.told.serving())
    self.tell(HOME)
    self.assertEqual(self.told.serving(), HOME)

  def test_a_service_that_died_isnt_serving(self):
    status.write(HOME, self.path, now=ui.time.monotonic() - status.STALE)
    self.assertIsNone(self.told.serving())

  def test_the_file_is_read_once_a_second_however_often_it_is_asked_for(self):
    with mock.patch.object(ui.status, "read", wraps=status.read) as read, mock.patch.object(ui.time, "monotonic", return_value=100.) as clock:
      self.tell(HOME)
      for _ in range(50):
        self.assertEqual(self.told.serving(), HOME)
        self.told.get()
      self.assertEqual(read.call_count, 1)
      clock.return_value = 100. + ui.STATUS_READ_INTERVAL
      self.told.get()
      self.assertEqual(read.call_count, 2)


class TestSwitch(Screen):
  def switch(self, on: bool):
    toggle = object.__new__(ui.CactiConfigToggle)  # the constructor loads its pictures, which needs a window
    values: list[str] = [""]
    toggle.__dict__.update(_checked=on, _silent_since=None, _fits=lambda text: True, get_value=lambda: values[-1], set_value=values.append)
    return toggle, values

  @staticmethod
  def frame(toggle) -> None:
    with mock.patch.object(ui.BigParamControl, "_update_state"):
      toggle._update_state()

  def line(self, on: bool) -> str:
    toggle, values = self.switch(on)
    self.frame(toggle)
    return values[-1]

  def test_its_second_line_says_what_the_service_does(self):
    self.assertEqual(self.line(True), "starting")
    for now, text in ((Status(status.WAITING), "waiting for wi-fi"), (Status(status.BUSY), "port in use"), (HOTSPOT, "192.168.43.1:8282")):
      self.tell(now)
      self.assertEqual(self.line(True), text)

  def test_a_service_that_stays_silent_isnt_starting_for_ever(self):
    toggle, values = self.switch(True)
    with mock.patch.object(ui.time, "monotonic", return_value=100.) as clock:
      self.frame(toggle)
      clock.return_value = 100. + ui.STARTING - 0.1
      self.told._next_read = 0.0
      self.frame(toggle)
      self.assertEqual(values[-1], "starting")
      clock.return_value = 100. + ui.STARTING
      self.told._next_read = 0.0
      self.frame(toggle)
      self.assertEqual(values[-1], "not running")
      status.write(Status(status.WAITING), self.path, now=clock.return_value)  # the service reports, so the count starts again
      self.told._next_read = 0.0
      self.frame(toggle)
      self.assertEqual(values[-1], "waiting for wi-fi")
      status.remove(self.path)
      self.told._next_read = 0.0
      self.frame(toggle)
      self.assertEqual(values[-1], "starting")
      toggle._checked = False  # and so it does when the switch is turned off and on
      clock.return_value += ui.STARTING
      self.told._next_read = 0.0
      self.frame(toggle)
      toggle._checked = True
      self.frame(toggle)
      self.assertEqual(values[-1], "starting")

  def test_off_it_says_nothing(self):
    self.tell(HOTSPOT)  # still there for the moment the service takes to stop
    self.assertEqual(self.line(False), "")

  def test_the_switch_is_the_saved_value_the_manager_acts_on(self):
    with mock.patch.object(ui.BigParamControl, "__init__", return_value=None) as init:
      ui.CactiConfigToggle()
    self.assertEqual(init.call_args.args[:2], ("cacticonfig", "CactiConfigEnabled"))


class TestLinkButton(Screen):
  def button(self):
    """The button's two rules, as its constructor sets them: when it can be pressed, and what a press does."""
    with mock.patch.object(ui.BigButton, "__init__", return_value=None), mock.patch.object(ui.gui_app, "texture"), \
         mock.patch.object(ui.CactiConfigLinkButton, "set_enabled") as enabled, \
         mock.patch.object(ui.CactiConfigLinkButton, "set_click_callback") as click:
      ui.CactiConfigLinkButton()
    return enabled.call_args.args[0], click.call_args.args[0]

  def test_it_can_be_pressed_only_while_the_page_is_served(self):
    enabled, _ = self.button()
    for now in (None, Status(status.WAITING), Status(status.BUSY)):
      self.tell(now)
      self.assertFalse(enabled(), now)
    self.tell(HOME)
    self.assertTrue(enabled())

  def test_a_press_opens_the_link_pages(self):
    _, click = self.button()
    with mock.patch.object(ui, "CactiConfigLinkPages", return_value="the link pages"), mock.patch.object(ui.gui_app, "push_widget") as push:
      click()
    push.assert_called_once_with("the link pages")


class TestLinkPages(Screen):
  def pages(self):
    pages = object.__new__(ui.CactiConfigLinkPages)  # the constructor loads its pictures, which needs a window
    code = mock.Mock(_url="", _texture=None)
    code._generate_qr_code.side_effect = lambda: mock.Mock(id=1, shows=code._url)
    pages.__dict__.update(_link="", _qr=code, _typed=mock.Mock(), dismiss=mock.Mock())
    return pages

  def follow(self, pages, active: bool = True) -> list:
    """One frame. Returns the pictures it freed."""
    with mock.patch.object(ui.gui_app, "get_active_widget", return_value=pages if active else None), \
         mock.patch.object(ui.rl, "unload_texture") as unload:
      pages._follow()
    return [call.args[0] for call in unload.call_args_list]

  def test_the_code_and_the_text_are_what_is_served(self):
    self.tell(HOME)
    pages = self.pages()
    self.assertEqual(self.follow(pages), [])
    self.assertEqual(pages._qr._url, "http://192.168.1.50:8282/?token=ABCD-EFGH")
    self.assertEqual(pages._qr._texture.shows, "http://192.168.1.50:8282/?token=ABCD-EFGH")
    pages._typed.set_link.assert_called_once_with(HOME)
    pages.dismiss.assert_not_called()
    for _ in range(3):  # and are made once, not at every frame
      self.told._next_read = 0.0
      self.follow(pages)
    self.assertEqual(pages._qr._generate_qr_code.call_count, 1)

  def test_they_follow_the_address(self):
    self.tell(HOME)
    pages = self.pages()
    self.follow(pages)
    first = pages._qr._texture
    self.tell(HOTSPOT)
    self.assertEqual(self.follow(pages), [first])  # the old code's picture is freed
    self.assertEqual(pages._qr._url, HOTSPOT.link)
    self.assertEqual(pages._qr._texture.shows, HOTSPOT.link)
    self.assertEqual(pages._typed.set_link.call_args.args, (HOTSPOT,))
    pages.dismiss.assert_not_called()

  def test_they_close_when_the_page_is_no_longer_served(self):
    for gone in (None, Status(status.WAITING), Status(status.BUSY)):
      self.tell(HOME)
      pages = self.pages()
      self.follow(pages)
      self.tell(gone)
      self.follow(pages, active=False)  # not while something else is in front
      pages.dismiss.assert_not_called()
      self.follow(pages)
      pages.dismiss.assert_called_once_with()
      self.assertEqual(pages._qr._url, HOME.link)  # nothing new is shown on the way out


if __name__ == "__main__":
  unittest.main()
