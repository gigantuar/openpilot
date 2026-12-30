"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Who may use the page. The server makes a short token when it starts and shows it where it was started, on the
terminal or on the device's screen. The token is held in memory only, so it ends with the server. A browser
that gives the token gets a long random session value in a cookie, and every later request is checked against
that value.
"""
import hmac
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # none of 0, O, 1 and I, because the token is read and typed by a person
TOKEN_LENGTH = 8  # 40 bits. The limit below slows guessing
MAX_FAILURES = 5  # wrong tokens allowed within WINDOW, from anyone
WINDOW = 60.  # s


class TooManyAttempts(Exception):
  pass


def new_token() -> str:
  return "".join(secrets.choice(ALPHABET) for _ in range(TOKEN_LENGTH))


def normalize(token: str) -> str:
  """The token as typed: any case, with or without the dash or spaces it is shown with."""
  return "".join(c for c in token.upper() if c.isalnum())


def show(token: str) -> str:
  half = len(token) // 2
  return f"{token[:half]}-{token[half:]}"


class Access:
  def __init__(self, token: str | None = None, clock: Callable[[], float] = time.monotonic):
    self.token = normalize(token) if token else new_token()
    self._session = secrets.token_urlsafe(32)
    self._clock = clock
    self._failures: deque[float] = deque()
    self._lock = threading.Lock()

  def sign_in(self, token: str) -> str | None:
    """The session value for the right token, None for a wrong one. After too many wrong tokens nothing is
    accepted until the window has passed, not even the right token, so guessing gains nothing by going on."""
    with self._lock:
      now = self._clock()
      while self._failures and now - self._failures[0] >= WINDOW:
        self._failures.popleft()
      if len(self._failures) >= MAX_FAILURES:
        raise TooManyAttempts
      if hmac.compare_digest(normalize(token).encode(), self.token.encode()):
        return self._session
      self._failures.append(now)
      return None

  def renew(self) -> None:
    """Ends every session, so each browser has to sign in again with the token."""
    with self._lock:
      self._session = secrets.token_urlsafe(32)

  def signed_in(self, session: str | None) -> bool:
    return session is not None and hmac.compare_digest(session.encode(), self._session.encode())
