"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

The address the page is served on: the Wi-Fi interface's own, never every interface.
"""
import ipaddress
import socket
import struct
import sys

WIFI_INTERFACE = "wlan0"  # also when the device is the hotspot, because tethering runs on the same interface
DEFAULT_PORT = 8282
SIOCGIFADDR = 0x8915  # Linux: an interface's IPv4 address


def everywhere(host: str) -> bool:
  """Whether the address stands for every interface, the cellular one included."""
  try:
    return ipaddress.ip_address(host).is_unspecified
  except ValueError:
    return False


def interface_address(name: str = WIFI_INTERFACE) -> str | None:
  """The interface's IPv4 address, or None if it has none (or this isn't Linux)."""
  if not sys.platform.startswith("linux"):
    return None
  import fcntl
  with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
    try:
      return socket.inet_ntoa(fcntl.ioctl(s.fileno(), SIOCGIFADDR, struct.pack("256s", name.encode()[:15]))[20:24])
    except OSError:
      return None
