from opendbc.car import gen_empty_fingerprint
from opendbc.car.car_helpers import interfaces
from opendbc.car.honda.values import CAR as HONDA
from opendbc.car.toyota.values import CAR as TOYOTA

from openpilot.common.params import ParamKeyType, Params, UnknownKeyName
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot.selfdrive.car.learned_values import SAVE_STEPS, LearnedValues

HONDA_NAMES = ["HondaGasAlphaParams", "HondaGasFactorParams", "HondaWindFactorParams"]


def car_interface(platform, alpha_long):
  CarInterface = interfaces[platform]
  CP = CarInterface.get_params(platform, gen_empty_fingerprint(), [], alpha_long=alpha_long, is_release=False, docs=False)
  CP_SP = CarInterface.get_params_sp(CP, platform, gen_empty_fingerprint(), [], alpha_long=alpha_long, is_release_sp=False, docs=False)
  return CarInterface(CP, CP_SP)


class StandInInterface:
  """A car interface as far as LearnedValues uses one, with values a test can move"""

  def __init__(self, values):
    self.values = dict(values)
    self.handed_in = None

  def get_learned_values(self):
    return dict(self.values)

  def set_learned_values(self, values):
    self.handed_in = dict(values)
    self.values.update(values)


class RecordingParams(Params):
  def __init__(self):
    super().__init__()
    self.written = []

  def put(self, key, dat, block=False):
    self.written.append((key, dat))
    super().put(key, dat, block=True)


class TestLearnedValues(OpenpilotTestCase):
  def openpilot_setup_method(self):
    self.params = RecordingParams()

  def _steps(self, learned, n):
    for _ in range(n):
      learned.update()

  def test_nothing_saved_yet(self):
    CI = StandInInterface({"HondaGasFactorParams": 1.0, "HondaWindFactorParams": 1.0})
    learned = LearnedValues(CI, self.params)
    # the car code keeps its own starting values
    assert CI.handed_in == {}
    assert CI.values == {"HondaGasFactorParams": 1.0, "HondaWindFactorParams": 1.0}
    # and they are saved after the first minute
    self._steps(learned, SAVE_STEPS)
    assert self.params.written == []
    learned.update()
    assert self.params.written == [("HondaGasFactorParams", 1.0), ("HondaWindFactorParams", 1.0)]

  def test_saved_values_handed_in(self):
    self.params.put("HondaGasFactorParams", 1.25, block=True)
    self.params.written.clear()
    CI = StandInInterface({"HondaGasFactorParams": 1.0, "HondaWindFactorParams": 1.0})
    LearnedValues(CI, self.params)
    assert CI.handed_in == {"HondaGasFactorParams": 1.25}
    assert CI.values == {"HondaGasFactorParams": 1.25, "HondaWindFactorParams": 1.0}
    assert self.params.written == []

  def test_saved_once_a_minute_when_changed(self):
    for name in HONDA_NAMES:
      self.params.put(name, 1.0, block=True)
    self.params.written.clear()
    CI = StandInInterface(dict.fromkeys(HONDA_NAMES, 1.0))
    learned = LearnedValues(CI, self.params)

    CI.values["HondaGasFactorParams"] = 1.5
    self._steps(learned, SAVE_STEPS)
    assert self.params.written == []  # not before a minute is over
    learned.update()
    assert self.params.written == [("HondaGasFactorParams", 1.5)]  # only the one that moved
    assert self.params.get("HondaGasFactorParams") == 1.5

    # the next save is a minute later, and nothing is written when nothing moved
    self.params.written.clear()
    self._steps(learned, SAVE_STEPS - 1)
    CI.values["HondaWindFactorParams"] = 0.9
    assert self.params.written == []
    learned.update()
    assert self.params.written == [("HondaWindFactorParams", 0.9)]
    self.params.written.clear()
    self._steps(learned, SAVE_STEPS)
    assert self.params.written == []

  def test_value_survives_the_store(self):
    # a value comes back from the store exactly as it was saved
    value = 1.0 + 1.0 / 3.0
    CI = StandInInterface({"HondaGasFactorParams": value})
    learned = LearnedValues(CI, self.params)
    self._steps(learned, SAVE_STEPS + 1)
    assert Params().get("HondaGasFactorParams") == value

  def test_a_car_that_learns_nothing(self):
    CI = car_interface(TOYOTA.TOYOTA_COROLLA_TSS2, False)
    learned = LearnedValues(CI, self.params)
    assert learned.saved == {}
    self._steps(learned, SAVE_STEPS + 1)
    assert self.params.written == []

  def test_honda_canfd_longitudinal(self):
    # the 2026 Pilot with openpilot longitudinal control has three values, each under a name the store knows
    CI = car_interface(HONDA.HONDA_PILOT_4G_MMR, True)
    assert sorted(CI.get_learned_values()) == HONDA_NAMES
    for name in HONDA_NAMES:
      assert self.params.get_type(name) == ParamKeyType.FLOAT
      assert self.params.get(name) is None  # no default, so the car code's starting value stands

    self.params.put("HondaGasAlphaParams", 0.12, block=True)
    self.params.put("HondaGasFactorParams", 1.4, block=True)
    self.params.written.clear()
    learned = LearnedValues(CI, self.params)
    assert CI.get_learned_values() == {"HondaGasAlphaParams": 0.12, "HondaGasFactorParams": 1.4, "HondaWindFactorParams": 1.0}

    # what the car code learns from here is saved
    CI.CC.radar_stand_in.gas_brake.learned["HondaWindFactorParams"] = 0.8
    self._steps(learned, SAVE_STEPS + 1)
    assert self.params.written == [("HondaWindFactorParams", 0.8)]

  def test_honda_canfd_stock_cruise(self):
    # with the car's own cruise control nothing is learned, read or saved
    CI = car_interface(HONDA.HONDA_PILOT_4G_MMR, False)
    learned = LearnedValues(CI, self.params)
    assert learned.saved == {}

  def test_unknown_name(self):
    # a name the store doesn't know is a mistake in the car code, and is not passed over in silence
    with self.assertRaises(UnknownKeyName):
      LearnedValues(StandInInterface({"NotASavedValue": 1.0}), self.params)
