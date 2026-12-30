"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

What the server answers a request it won't carry out.
"""
from http import HTTPStatus


class NotFound(Exception):
  pass


class Refused(Exception):
  """A change that isn't made. The message is for the page and never holds a secret value. `status` says which
  kind it is: the request itself is wrong, or it can't be done in the device's current state."""

  def __init__(self, text: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST):
    super().__init__(text)
    self.status = status


def not_now(text: str) -> Refused:
  return Refused(text, HTTPStatus.CONFLICT)
