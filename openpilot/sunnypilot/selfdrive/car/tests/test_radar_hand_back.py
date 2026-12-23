import inspect
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from opendbc.car import gen_empty_fingerprint
from opendbc.car.car_helpers import interfaces
from opendbc.car.honda.tests import test_canfd_long as bench
from opendbc.car.honda.values import CAR as HONDA
from opendbc.car.toyota.values import CAR as TOYOTA

from openpilot.common.params import ParamKeyFlag, Params
from openpilot.common.basedir import BASEDIR
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot.selfdrive.car import radar_hand_back
from openpilot.sunnypilot.selfdrive.car.radar_hand_back import HOLD_TIMEOUT, REQUEST, RESTART, RESTART_AGAIN_READS, SILENCED, \
                                                                HandBackFirst, RadarHandBack
from openpilot.system.hardware import hardwared
from openpilot.system.manager import manager

OFFROAD = "OffroadMode"


class StandInInterface:
  """A car interface as far as RadarHandBack uses one. It takes a request up when told to, and a test moves it on"""

  def __init__(self, takes_up=True):
    self.takes_up = takes_up
    self.state = ""
    self.silenced = False
    self.told = []

  def set_radar_hand_back(self, requested):
    self.told.append(requested)

  def get_radar_hand_back(self):
    return self.state

  def get_radar_silenced(self):
    return self.silenced

  def apply(self):
    """The car code's control step"""
    if self.told and self.told[-1] and self.state == "" and self.takes_up:
      self.state = "waiting"


class RecordingParams(Params):
  def __init__(self):
    super().__init__()
    self.written = []

  def put_bool(self, key, val, block=False):
    self.written.append((key, val, block))
    super().put_bool(key, val, block=True)


class TestRadarHandBack(OpenpilotTestCase):
  def openpilot_setup_method(self):
    self.params = RecordingParams()

  def _hand_back(self, CI):
    self.CI = CI
    self.hand_back = RadarHandBack(CI, self.params)
    return self.hand_back

  def _step(self, n=1):
    for _ in range(n):
      self.CI.apply()
      self.hand_back.update()

  def _ask(self):
    self.params.put_bool(REQUEST, True)
    self.params.written.clear()
    self.hand_back.read()

  def test_nothing_without_a_request(self):
    hand_back = self._hand_back(StandInInterface())
    for _ in range(5):
      hand_back.read()
      self._step(10)
    assert set(self.CI.told) == {False}
    assert self.params.written == []

  def test_request_goes_to_the_car_code_and_stays_while_it_waits(self):
    hand_back = self._hand_back(StandInInterface())
    self._ask()
    self._step()
    assert self.CI.told == [True]
    self._step(500)
    for _ in range(50):
      hand_back.read()
      self._step(10)
    assert self.CI.state == "waiting"
    assert set(self.CI.told) == {True}
    assert self.params.get_bool(REQUEST)
    assert self.params.written == []

  def test_request_the_car_code_does_not_take_up_is_cleared(self):
    # a car in gear, or one whose radar openpilot doesn't silence
    hand_back = self._hand_back(StandInInterface(takes_up=False))
    self._ask()
    self._step(2)
    assert self.CI.told == [True, False]
    assert self.params.written == []  # nothing is written from the control step
    hand_back.read()
    assert self.params.written == [(REQUEST, False, True)]
    self._step(3)
    hand_back.read()
    assert self.CI.told == [True, False, False, False, False]
    assert self.params.written == [(REQUEST, False, True)]

    # asked again, it is passed on again
    self._ask()
    self._step()
    assert self.CI.told[-1] is True

  def test_hand_back_called_off_clears_the_request(self):
    hand_back = self._hand_back(StandInInterface())
    self._ask()
    self._step(100)
    self.CI.state = ""  # the car left Park
    self.CI.takes_up = False
    self._step(2)
    assert self.CI.told[-2:] == [False, False]
    hand_back.read()
    assert self.params.written == [(REQUEST, False, True)]
    assert not self.params.get_bool(REQUEST)
    # back in Park the old request starts nothing
    self.CI.takes_up = True
    for _ in range(5):
      hand_back.read()
      self._step(10)
    assert self.CI.state == ""

  def test_restart_asked_for_when_the_radar_is_back(self):
    hand_back = self._hand_back(StandInInterface())
    self._ask()
    self._step(300)
    assert self.params.written == []
    self.CI.state = "returned"
    self._step()
    # in that control step, and written before going on. "The radar no longer silenced" is written first, so the restart isn't held
    assert self.params.written == [(SILENCED, False, True), (RESTART, True, True)]
    self._step(200)
    assert self.params.written == [(SILENCED, False, True), (RESTART, True, True)]

    # and again every few seconds for as long as openpilot is still running
    self.params.put_bool(RESTART, False)  # taken, as far as RadarHandBack can tell
    self.params.written.clear()
    for _ in range(RESTART_AGAIN_READS - 1):
      hand_back.read()
    assert self.params.written == []
    hand_back.read()
    assert self.params.written == [(RESTART, True, True)]
    assert self.params.get_bool(REQUEST)  # never cleared here, because the restart does that

  def test_radar_back_after_a_hand_back_was_called_off(self):
    hand_back = self._hand_back(StandInInterface())
    self._ask()
    self._step(100)
    self.CI.state, self.CI.takes_up = "", False
    self._step(2)
    hand_back.read()
    self.params.written.clear()
    self.CI.state = "returned"
    self._step()
    assert self.params.written == [(SILENCED, False, True), (RESTART, True, True)]

  def test_the_silenced_radar_is_kept_in_its_setting(self):
    hand_back = self._hand_back(StandInInterface())
    hand_back.read()
    self._step(10)
    assert self.params.written == []
    self.CI.silenced = True
    self._step()
    assert self.params.written == []  # nothing is written from the control step
    hand_back.read()
    assert self.params.written == [(SILENCED, True, True)]
    for _ in range(5):
      self._step(10)
      hand_back.read()
    assert self.params.written == [(SILENCED, True, True)]

    # cleared as openpilot stops, it is not written again by a car process that still runs
    self.params.clear_all(ParamKeyFlag.CLEAR_ON_OFFROAD_TRANSITION)
    self.params.written.clear()
    for _ in range(5):
      self._step(10)
      hand_back.read()
    assert self.params.written == []
    assert not self.params.get_bool(SILENCED)

  def test_the_setting_follows_the_car_code_both_ways(self):
    hand_back = self._hand_back(StandInInterface())
    self.CI.silenced = True
    self._step()
    hand_back.read()
    self.CI.silenced = False
    self._step()
    hand_back.read()
    assert self.params.written == [(SILENCED, True, True), (SILENCED, False, True)]

  def test_a_setting_left_behind_is_corrected_at_the_start(self):
    # by a car process that ended without openpilot stopping
    self.params.put_bool(SILENCED, True)
    self.params.written.clear()
    hand_back = self._hand_back(StandInInterface())
    hand_back.read()
    assert self.params.written == [(SILENCED, False, True)]
    hand_back.read()
    assert self.params.written == [(SILENCED, False, True)]

  def test_neither_setting_outlasts_a_start(self):
    for flag in (ParamKeyFlag.CLEAR_ON_MANAGER_START, ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION, ParamKeyFlag.CLEAR_ON_OFFROAD_TRANSITION):
      for key in (REQUEST, SILENCED):
        self.params.put_bool(key, True)
        self.params.clear_all(flag)
        assert not self.params.get_bool(key)

  def test_real_car_interfaces(self):
    for platform, alpha_long in ((HONDA.HONDA_PILOT_4G_MMR, True), (HONDA.HONDA_PILOT_4G_MMR, False), (TOYOTA.TOYOTA_COROLLA_TSS2, False)):
      CarInterface = interfaces[platform]
      CP = CarInterface.get_params(platform, gen_empty_fingerprint(), [], alpha_long=alpha_long, is_release=False, docs=False)
      CP_SP = CarInterface.get_params_sp(CP, platform, gen_empty_fingerprint(), [], alpha_long=alpha_long, is_release_sp=False, docs=False)
      CI = CarInterface(CP, CP_SP)
      hand_back = RadarHandBack(CI, self.params)
      self.params.put_bool(REQUEST, True)
      hand_back.read()
      # no car is heard here, so none is in Park and the request is not taken up
      for _ in range(3):
        hand_back.update()
      assert CI.get_radar_hand_back() == ""
      hand_back.read()
      assert not self.params.get_bool(REQUEST)
      assert not self.params.get_bool(SILENCED)  # nor a radar asked to be silent


class TestHandBackFirst(OpenpilotTestCase):
  """The hold alone: a test plays the car process, and moves the clock"""

  def openpilot_setup_method(self):
    self.params = RecordingParams()
    self.clock = SimpleNamespace(now=100., monotonic=lambda: self.clock.now)
    self.patch = mock.patch.object(radar_hand_back, "time", self.clock)
    self.patch.start()
    self.first = HandBackFirst(self.params)

  def openpilot_teardown_method(self):
    self.patch.stop()

  def _ask(self, key=OFFROAD, silenced=True):
    self.params.put_bool(SILENCED, silenced)
    self.params.put_bool(key, True)
    self.params.written.clear()

  def test_nothing_asked_nothing_passes(self):
    self.params.put_bool(SILENCED, True)
    self.params.written.clear()
    for key in (OFFROAD, RESTART):
      assert not self.first.passes(key)
    assert self.params.written == []

  def test_passes_at_once_while_the_radar_is_not_silenced(self):
    self._ask(silenced=False)
    for _ in range(3):
      assert self.first.passes(OFFROAD)
    assert self.params.written == []

  def test_held_until_the_radar_is_back(self):
    self._ask()
    assert not self.first.passes(OFFROAD)
    assert self.params.written == [(REQUEST, True, True)]
    for _ in range(50):  # the hand-back runs
      self.clock.now += 0.1
      assert not self.first.passes(OFFROAD)
    assert self.params.written == [(REQUEST, True, True)]
    assert self.params.get_bool(OFFROAD)

    self.params.put_bool(SILENCED, False)
    self.params.written.clear()
    for _ in range(3):
      assert self.first.passes(OFFROAD)
    assert self.params.written == []
    assert self.params.get_bool(OFFROAD)

  def test_dropped_when_the_hand_back_is_not_taken_up(self):
    self._ask()
    assert not self.first.passes(OFFROAD)
    self.params.put_bool(REQUEST, False)  # the car process finds the car is not in Park
    self.params.written.clear()
    assert not self.first.passes(OFFROAD)
    assert self.params.written == []  # seen cleared once, so not dropped yet
    assert not self.first.passes(OFFROAD)
    assert self.params.written == [(OFFROAD, False, True)]
    assert not self.first.passes(OFFROAD)
    assert self.params.written == [(OFFROAD, False, True)]

    # asked again, a hand-back is asked for again
    self._ask()
    assert not self.first.passes(OFFROAD)
    assert self.params.written == [(REQUEST, True, True)]

  def test_dropped_when_the_hand_back_is_called_off(self):
    self._ask(RESTART)
    assert not self.first.passes(RESTART)
    self.clock.now += 3.
    assert not self.first.passes(RESTART)
    self.params.put_bool(REQUEST, False)  # the car left Park
    assert not self.first.passes(RESTART)
    assert not self.first.passes(RESTART)
    assert not self.params.get_bool(RESTART)

  def test_passes_when_openpilot_stops_while_it_waits(self):
    # the car is switched off, and the manager clears the hand-back's setting and the radar's, in either order
    for first, second in ((REQUEST, SILENCED), (SILENCED, REQUEST)):
      first_cleared_at_a_look = []
      for look_between in (False, True):
        self.first = HandBackFirst(self.params)
        self._ask("DoReboot")
        assert not self.first.passes("DoReboot")
        self.params.put_bool(first, False)
        if look_between:
          first_cleared_at_a_look.append(self.first.passes("DoReboot"))
        self.params.put_bool(second, False)
        assert self.first.passes("DoReboot")
        assert self.params.get_bool("DoReboot")
      assert first_cleared_at_a_look == [first == SILENCED]

  def test_a_request_withdrawn_takes_the_hand_back_with_it(self):
    self._ask()
    assert not self.first.passes(OFFROAD)
    self.params.put_bool(RESTART, True)
    assert not self.first.passes(RESTART)
    self.params.put_bool(OFFROAD, False)  # switched back off
    self.params.written.clear()
    assert not self.first.passes(OFFROAD)
    assert self.params.written == []  # another request still waits for it
    self.params.put_bool(RESTART, False)
    self.params.written.clear()
    assert not self.first.passes(RESTART)
    assert self.params.written == [(REQUEST, False, True)]
    assert not self.first.passes(RESTART)
    assert self.params.written == [(REQUEST, False, True)]

  def test_a_hand_back_asked_for_elsewhere_is_left_alone(self):
    # nothing was held here
    self.params.put_bool(SILENCED, True)
    self.params.put_bool(REQUEST, True)
    self.params.written.clear()
    assert not self.first.passes(OFFROAD)
    assert self.params.written == []

  def test_never_held_for_longer_than_the_timeout(self):
    self._ask()
    assert not self.first.passes(OFFROAD)
    self.clock.now += HOLD_TIMEOUT - 0.1
    assert not self.first.passes(OFFROAD)
    self.clock.now += 0.1
    for _ in range(3):  # and it goes on passing, because offroad is a state, not a single request
      assert self.first.passes(OFFROAD)
      self.clock.now += 1.
    assert self.params.get_bool(OFFROAD)
    assert self.params.written == [(REQUEST, True, True)]

    # a request made again is held again
    self.params.put_bool(OFFROAD, False)
    assert not self.first.passes(OFFROAD)
    self._ask()
    assert not self.first.passes(OFFROAD)
    assert self.params.written == [(REQUEST, True, True)]

  def test_a_request_that_went_ahead_leaves_the_hand_back_asked_for(self):
    # the restart is acted on and its request cleared while the car process still runs. The radar stays left to return
    self._ask(RESTART)
    assert not self.first.passes(RESTART)
    self.clock.now += HOLD_TIMEOUT
    assert self.first.passes(RESTART)
    self.params.put_bool(RESTART, False)
    self.params.written.clear()
    for _ in range(3):
      assert not self.first.passes(RESTART)
    assert self.params.written == []
    assert self.params.get_bool(REQUEST)

    # only that once. The next request withdrawn takes its hand-back with it
    self._ask(RESTART)
    assert not self.first.passes(RESTART)
    self.params.put_bool(RESTART, False)
    self.params.written.clear()
    assert not self.first.passes(RESTART)
    assert self.params.written == [(REQUEST, False, True)]

  def test_a_request_made_again_after_it_was_dropped_gets_its_two_looks(self):
    for _ in range(2):
      self._ask()
      assert not self.first.passes(OFFROAD)
      self.params.put_bool(REQUEST, False)
      self.params.written.clear()
      assert not self.first.passes(OFFROAD)
      assert self.params.written == []
      assert not self.first.passes(OFFROAD)
      assert self.params.written == [(OFFROAD, False, True)]

  def test_a_hand_back_asked_for_again_starts_the_two_looks_anew(self):
    self._ask()
    assert not self.first.passes(OFFROAD)
    self.params.put_bool(REQUEST, False)
    assert not self.first.passes(OFFROAD)
    self.params.put_bool(REQUEST, True)  # by another request held meanwhile
    assert not self.first.passes(OFFROAD)
    self.params.put_bool(REQUEST, False)
    self.params.written.clear()
    assert not self.first.passes(OFFROAD)
    assert self.params.written == []
    assert self.params.get_bool(OFFROAD)

  def test_the_timeout_comes_before_a_hand_back_found_cleared(self):
    self._ask("DoShutdown")
    assert not self.first.passes("DoShutdown")
    self.clock.now += HOLD_TIMEOUT
    self.params.put_bool(REQUEST, False)
    for _ in range(3):
      assert self.first.passes("DoShutdown")
    assert self.params.get_bool("DoShutdown")

  def test_held_anew_when_the_radar_is_silenced_again(self):
    self._ask()
    assert not self.first.passes(OFFROAD)
    self.params.put_bool(SILENCED, False)
    assert self.first.passes(OFFROAD)
    self.clock.now += HOLD_TIMEOUT + 1.
    self.params.put_bool(SILENCED, True)
    self.params.written.clear()
    assert not self.first.passes(OFFROAD)
    assert self.params.written == [(REQUEST, True, True)]

  def test_each_request_is_held_by_itself(self):
    self._ask(OFFROAD)
    assert not self.first.passes(OFFROAD)
    self.clock.now += HOLD_TIMEOUT - 1.
    self.params.put_bool(RESTART, True)
    assert not self.first.passes(RESTART)
    self.clock.now += 1.
    assert self.first.passes(OFFROAD)
    assert not self.first.passes(RESTART)

  def test_an_error_lets_the_request_through(self):
    self._ask()
    get_bool = self.params.get_bool

    def failing(key, *args, **kwargs):
      if key == SILENCED:
        raise RuntimeError("the settings store")
      return get_bool(key, *args, **kwargs)

    with mock.patch.object(self.params, "get_bool", failing):
      assert self.first.passes(OFFROAD)
      assert not self.first.passes(RESTART)  # one that is not made still isn't

  def test_where_the_requests_are_acted_on(self):
    # hardwared takes openpilot offroad and restarts it, and it reads neither request by itself
    source = inspect.getsource(hardwared)
    for key in (OFFROAD, RESTART):
      assert f'hand_back_first.passes("{key}")' in source
      assert f'get_bool("{key}")' not in source
    # the manager ends on a reboot, a power-off or an uninstall
    source = inspect.getsource(manager.manager_thread)
    assert 'for param in ("DoUninstall", "DoShutdown", "DoReboot"):\n      if hand_back_first.passes(param):' in source
    assert "get_bool(param)" not in source
    # the panda process goes by the offroad setting too, without waiting for hardwared
    pandad = Path(BASEDIR, "openpilot/selfdrive/pandad")
    assert 'params_.getBool("OffroadMode") && !params_.getBool("RadarSilenced")' in (pandad / "panda_safety.cc").read_text()
    assert [path.name for path in pandad.glob("*.cc") if '"OffroadMode"' in path.read_text()] == ["panda_safety.cc"]

  def test_the_update_alert_asks_the_manager_for_the_reboot(self):
    # tapping the comma four's alert that an update is ready makes a request like the settings' own, and no reboot by itself
    source = Path(BASEDIR, "openpilot/selfdrive/ui/mici/layouts/offroad_alerts.py").read_text()
    assert 'update_alert_item.set_click_callback(lambda: ui_state.params.put_bool("DoReboot", True))' in source
    assert "HARDWARE" not in source


class TestRadarHandBackOnTheCar(OpenpilotTestCase):
  """The whole way: the setting, the car code, the panda and a radar that returns, as opendbc's own tests set them up"""

  def openpilot_setup_method(self):
    self.params = RecordingParams()
    self.car = bench.TestHondaCanfdLongHandBack()
    self.car.setUp()
    self.hand_back = RadarHandBack(self.car.CI, self.params)
    self.restart_frames = []
    apply = self.car.CI.apply
    # as hardwared, which checks its requests ten times a second
    self.first = HandBackFirst(self.params)
    self.offroad_frames = []
    self.patch = mock.patch.object(radar_hand_back, "time", SimpleNamespace(monotonic=lambda: self.car.frame / 100))
    self.patch.start()

    def step(*args):
      out = apply(*args)
      written = len(self.params.written)
      self.hand_back.update()
      self.restart_frames += [self.car.frame for key, _, _ in self.params.written[written:] if key == RESTART]
      if self.car.frame % 10 == 0:  # the car process reads the settings beside its control steps
        self.hand_back.read()
      if self.car.frame % 10 == 5 and self.first.passes(OFFROAD):
        self.offroad_frames.append(self.car.frame)
      return out

    self.car.CI.apply = step
    self.car._start()
    self.car._run(200)
    self.car.radar_returns_after = 500

  def openpilot_teardown_method(self):
    self.patch.stop()

  def _tap(self):
    self.params.put_bool(REQUEST, True)
    self.params.written.clear()
    return self.car.frame

  def test_offroad_asked_for_in_park_waits_for_the_radar(self):
    car = self.car
    car.gear = car.PARK
    car._run(20)
    assert self.params.get_bool(SILENCED)
    self.params.put_bool(OFFROAD, True)
    self.params.written.clear()
    asked = car.frame
    sent = car._run(700)
    # the radar is left alone from the next check of the request on, and openpilot goes offroad once the radar is back
    assert [frame for frame, _ in car._to_radar(sent) if frame > asked + 20] == []
    assert car._state() == "returned"
    assert self.params.written[:3] == [(REQUEST, True, True), (SILENCED, False, True), (RESTART, True, True)]
    assert car.radar_back < self.offroad_frames[0] <= car.radar_back + 10
    assert self.params.get_bool(OFFROAD)
    car._assert_handed_back(sent)

  def test_offroad_asked_for_in_gear_is_dropped(self):
    car = self.car
    self.params.put_bool(OFFROAD, True)
    self.params.written.clear()
    sent = car._run(300)
    assert car._state() == ""
    assert self.params.written == [(REQUEST, True, True), (REQUEST, False, True), (OFFROAD, False, True)]
    assert self.offroad_frames == []
    assert not self.params.get_bool(OFFROAD)
    assert len(car._to_radar(sent)) == 30  # kept silent throughout
    assert self.params.get_bool(SILENCED)

  def test_offroad_goes_ahead_when_the_radar_never_returns(self):
    car = self.car
    car.radar_returns_after = None
    car.gear = car.PARK
    car._run(20)
    self.params.put_bool(OFFROAD, True)
    asked = car.frame
    car._run(int(HOLD_TIMEOUT * 100) + 50)
    assert car._state() == "waiting"
    assert HOLD_TIMEOUT * 100 <= self.offroad_frames[0] - asked <= HOLD_TIMEOUT * 100 + 20

  def test_parked_until_the_radar_is_back(self):
    car = self.car
    car.gear = car.PARK
    car._run(20)
    tapped = self._tap()
    sent = car._run(700)
    # the radar is left alone from the next read of the settings on, and openpilot restarts at its first frame
    assert [frame for frame, _ in car._to_radar(sent) if frame > tapped + 10] == []
    assert car._state() == "returned"
    assert self.restart_frames == [car.radar_back]
    assert self.params.written == [(SILENCED, False, True), (RESTART, True, True)]
    car._assert_handed_back(sent)

  def test_leaving_park_before_the_radar_is_back(self):
    car = self.car
    car.gear = car.PARK
    car._run(20)
    self._tap()
    car._run(150)
    assert car._state() == "waiting"
    car.gear = car.DRIVE
    car._run(1000)
    assert car._state() == ""
    assert not car.radar_transmitting
    assert self.params.written == [(REQUEST, False, True)]
    assert car.refused == []
    # parked again, the old request starts nothing
    car.gear = car.PARK
    car._run(300)
    assert car._state() == ""
    assert self.restart_frames == []

  def test_asked_for_in_gear(self):
    car = self.car
    self._tap()
    sent = car._run(300)
    assert car._state() == ""
    assert self.params.written == [(REQUEST, False, True)]
    assert len(car._to_radar(sent)) == 30  # kept silent throughout
    car.gear = car.PARK
    car._run(300)
    assert car._state() == ""
