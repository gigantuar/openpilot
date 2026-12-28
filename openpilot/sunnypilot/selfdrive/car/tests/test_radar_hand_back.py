from opendbc.car import gen_empty_fingerprint
from opendbc.car.car_helpers import interfaces
from opendbc.car.honda.tests import test_canfd_long as bench
from opendbc.car.honda.values import CAR as HONDA
from opendbc.car.toyota.values import CAR as TOYOTA

from openpilot.common.params import ParamKeyFlag, Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot.selfdrive.car.radar_hand_back import REQUEST, RESTART, RESTART_AGAIN_READS, RadarHandBack


class StandInInterface:
  """A car interface as far as RadarHandBack uses one. It takes a request up when told to, and a test moves it on"""

  def __init__(self, takes_up=True):
    self.takes_up = takes_up
    self.state = ""
    self.told = []

  def set_radar_hand_back(self, requested):
    self.told.append(requested)

  def get_radar_hand_back(self):
    return self.state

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
    # in that control step, and written before going on
    assert self.params.written == [(RESTART, True, True)]
    self._step(200)
    assert self.params.written == [(RESTART, True, True)]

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
    assert self.params.written == [(RESTART, True, True)]

  def test_request_does_not_outlast_a_start(self):
    for flag in (ParamKeyFlag.CLEAR_ON_MANAGER_START, ParamKeyFlag.CLEAR_ON_ONROAD_TRANSITION, ParamKeyFlag.CLEAR_ON_OFFROAD_TRANSITION):
      self.params.put_bool(REQUEST, True)
      self.params.clear_all(flag)
      assert not self.params.get_bool(REQUEST)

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


class TestRadarHandBackOnTheCar(OpenpilotTestCase):
  """The whole way: the setting, the car code, the panda and a radar that returns, as opendbc's own tests set them up"""

  def openpilot_setup_method(self):
    self.params = RecordingParams()
    self.car = bench.TestHondaCanfdLongHandBack()
    self.car.setUp()
    self.hand_back = RadarHandBack(self.car.CI, self.params)
    self.restart_frames = []
    apply = self.car.CI.apply

    def step(*args):
      out = apply(*args)
      written = len(self.params.written)
      self.hand_back.update()
      self.restart_frames += [self.car.frame for key, _, _ in self.params.written[written:] if key == RESTART]
      if self.car.frame % 10 == 0:  # the car process reads the settings beside its control steps
        self.hand_back.read()
      return out

    self.car.CI.apply = step
    self.car._start()
    self.car._run(200)
    self.car.radar_returns_after = 500

  def _tap(self):
    self.params.put_bool(REQUEST, True)
    self.params.written.clear()
    return self.car.frame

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
    assert self.params.written == [(RESTART, True, True)]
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
