from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.car_helpers import interfaces
from opendbc.car.honda.values import CAR as HONDA

import threading
import time

from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.car.card import Car
from openpilot.sunnypilot.selfdrive.car.radar_hand_back import REQUEST


class TestCardHandsOver(OpenpilotTestCase):
  """The car process, at the points where it hands something to the car code"""

  def openpilot_setup_method(self):
    platform = HONDA.HONDA_PILOT_4G_MMR
    CarInterface = interfaces[platform]
    CP = CarInterface.get_params(platform, gen_empty_fingerprint(), [], alpha_long=True, is_release=False, docs=False)
    CP_SP = CarInterface.get_params_sp(CP, platform, gen_empty_fingerprint(), [], alpha_long=True, is_release_sp=False, docs=False)
    self.CI = CarInterface(CP, CP_SP)
    self.applied = []
    apply = self.CI.apply

    def record(CC, CC_SP, now_nanos, model=None):
      self.applied.append(model)
      return apply(CC, CC_SP, now_nanos, model)

    self.CI.apply = record
    self.CI.init = lambda *args: None  # nothing is sent to a car here
    self.car = Car(CI=self.CI, RI=CarInterface.RadarInterface(CP, CP_SP))

  def _controls_step(self):
    car = self.car
    self.CI.update([])  # the car state is read before every controls step
    car.sm.alive['carControl'] = True
    car.controls_update(structs.CarState().as_reader(), car.sm['carControl'], car.sm['carControlSP'])
    car.initialized_prev = True

  def test_model_output(self):
    car = self.car
    assert 'modelV2' in car.sm.services
    # no model output yet
    self._controls_step()
    assert self.applied == [None]
    # one that is valid and still coming goes to the car code as it is
    for alive, valid in [(True, True), (True, False), (False, True), (False, False), (True, True)]:
      car.sm.alive['modelV2'], car.sm.valid['modelV2'] = alive, valid
      self._controls_step()
      if alive and valid:
        assert self.applied[-1] is car.sm['modelV2']
      else:
        # the last output of a model that has stopped is not handed over for ever
        assert self.applied[-1] is None

  def test_learned_values_kept_up(self):
    assert self.car.learned_values.CI is self.CI
    for _ in range(3):
      self._controls_step()
    assert self.car.learned_values.steps == 3

  def test_radar_hand_back_kept_up(self):
    car = self.car
    assert car.radar_hand_back.CI is self.CI
    told = []
    self.CI.set_radar_hand_back = told.append
    # the setting is read beside the control steps, not in them
    car.params.put_bool(REQUEST, True, block=True)
    stop = threading.Event()
    thread = threading.Thread(target=car.params_thread, args=(stop,))
    thread.start()
    try:
      deadline = time.monotonic() + 5
      while not car.radar_hand_back.requested and time.monotonic() < deadline:
        time.sleep(0.01)
    finally:
      stop.set()
      thread.join()
    assert car.radar_hand_back.requested
    self._controls_step()
    assert told == [True]
