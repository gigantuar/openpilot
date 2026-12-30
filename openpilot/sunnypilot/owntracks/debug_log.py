"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Troubleshooting log, written only while `debug = true` in the config file. It records what the reporter
and its broker connection are doing, for reading over SSH. It is kept to MAX_BYTES, plus one older file,
so it can be left on without filling the disk. Like the queue next to it, it holds the reports
themselves, positions included. It never holds the password.
"""
import logging
import logging.handlers
import os
import time

LOG_NAME = "debug.log"
MAX_BYTES = 2 * 1024 * 1024  # then debug.log moves to debug.log.1 (replacing it) and a new one starts

log = logging.getLogger("owntracks")
log.propagate = False  # never into the process's other logs
log.setLevel(logging.WARNING)  # nothing below WARNING is even formatted while the log is off
log.addHandler(logging.NullHandler())

_handler: logging.handlers.RotatingFileHandler | None = None


def configure(config_dir: str, enabled: bool) -> None:
  """Start or stop writing the log. Stopping leaves the files in place, to be read afterwards."""
  global _handler
  path = os.path.abspath(os.path.join(config_dir, LOG_NAME))
  if _handler is not None and (not enabled or _handler.baseFilename != path):
    log.info("debug log off")
    log.removeHandler(_handler)
    _handler.close()
    _handler = None
    log.setLevel(logging.WARNING)
  if not enabled or _handler is not None:
    return
  try:
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=1, encoding="utf-8")
  except OSError:
    return
  formatter = logging.Formatter("%(asctime)s.%(msecs)03dZ %(threadName)s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
  formatter.converter = time.gmtime  # the device runs on UTC
  handler.setFormatter(formatter)
  log.addHandler(handler)
  log.setLevel(logging.DEBUG)
  _handler = handler
  log.info("debug log on (up to %d bytes, then moved to %s.1)", MAX_BYTES, LOG_NAME)
