"""
Values the car code learns while driving and keeps from one drive to the next.

The car code doesn't touch the settings store. LearnedValues hands it what was saved once, after start-up, and saves
what it reports once a minute while openpilot controls the car.
"""
from typing import Protocol

from openpilot.common.params import Params

SAVE_STEPS = 6000  # control steps from one save to the next, which is a minute


class Learner(Protocol):
  """The part of a car interface this needs"""
  def get_learned_values(self) -> dict[str, float]: ...
  def set_learned_values(self, values: dict[str, float]) -> None: ...


class LearnedValues:
  def __init__(self, CI: Learner, params: Params):
    self.CI = CI
    self.params = params
    self.steps = 0
    # the car code names its values. One that was never saved stays at the car code's own starting value
    self.saved = {name: params.get(name) for name in CI.get_learned_values()}
    CI.set_learned_values({name: value for name, value in self.saved.items() if value is not None})

  def update(self) -> None:
    """Called once per control step, after the car code's own step"""
    if self.steps > 0 and self.steps % SAVE_STEPS == 0:
      for name, value in self.CI.get_learned_values().items():
        if value != self.saved[name]:
          self.params.put(name, value)
          self.saved[name] = value
    self.steps += 1
