"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Starts CactiConfig on the device's Wi-Fi address and prints where to open it. Ctrl-C stops it.
"""
import argparse
import ipaddress
import select
import signal
import sys
import threading
import time
from collections.abc import Callable

from openpilot.common.params import Params
from openpilot.sunnypilot.cacticonfig.access import Access, show
from openpilot.sunnypilot.cacticonfig.live import Live
from openpilot.sunnypilot.cacticonfig.network import WIFI_INTERFACE, interface_address
from openpilot.sunnypilot.cacticonfig.server import Server, Site

DEFAULT_PORT = 8282


def _stop(signum, frame) -> None:
  raise KeyboardInterrupt


def _gone(fd: int) -> bool:
  """Whether what the output goes to is gone: a terminal that hung up, or a pipe nobody reads any more."""
  try:
    watch = select.poll()
    watch.register(fd, select.POLLOUT)  # only its hang-up and error marks are looked at
    return any(event & (select.POLLHUP | select.POLLERR) for _, event in watch.poll(0))
  except (OSError, ValueError):
    return False


def _watch(fd: int, stop: Callable[[], None], every: float = 1.) -> None:
  """Stops the server once the output is gone: an SSH session without a terminal ends without a signal."""
  while not _gone(fd):
    time.sleep(every)
  stop()


def _everywhere(host: str) -> bool:
  try:
    return ipaddress.ip_address(host).is_unspecified
  except ValueError:
    return False


def main() -> int:
  parser = argparse.ArgumentParser(prog="cacticonfig", description="A web page for this device's settings, served on its Wi-Fi address.")
  parser.add_argument("--host", help="the address to serve on (default: the Wi-Fi address)")
  parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"the port to serve on (default: {DEFAULT_PORT})")
  parser.add_argument("--verbose", action="store_true", help="print every request")
  args = parser.parse_args()

  host = args.host or interface_address()
  if host is None:
    print(f"No Wi-Fi address ({WIFI_INTERFACE}): connect the device to Wi-Fi first, or give an address with --host.", file=sys.stderr)
    return 1
  if _everywhere(host):
    print(f"{host} stands for every address. CactiConfig serves on one: give the device's own with --host.", file=sys.stderr)
    return 1

  access = Access()
  live = Live()
  site = Site(Params(), live, access, verbose=args.verbose)
  try:
    server = Server(host, args.port, site)
  except OSError as e:
    print(f"Can't serve on {host}:{args.port}: {e.strerror or e}. Is CactiConfig already running? Another port: --port.", file=sys.stderr)
    return 1

  # the end of the SSH session that started it stops it too
  for signum in (signal.SIGTERM, signal.SIGHUP):
    signal.signal(signum, _stop)

  live.start()
  try:
    threading.Thread(target=_watch, args=(sys.stdout.fileno(), server.shutdown), daemon=True).start()
  except (OSError, ValueError):  # the output is no file: nothing to watch
    pass
  print("CactiConfig is running.")
  print()
  print(f"  Open:   http://{site.address}/?token={show(access.token)}")
  print(f"  Token:  {show(access.token)}")
  print()
  print("Ctrl-C stops it.")
  print(flush=True)
  try:
    server.serve_forever()
  except KeyboardInterrupt:
    pass
  finally:
    live.stop()
    server.server_close()
  try:
    print("\nCactiConfig stopped.")
  except OSError:  # nobody left to tell
    pass
  return 0


if __name__ == "__main__":
  sys.exit(main())
