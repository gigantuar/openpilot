"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

OwnTracks reporting configuration.

The settings live in a TOML file outside the openpilot directory, so updates and
branch switches never touch it, and outside Params, so the password never reaches
sunnylink, backups or logs. If the file is missing, the default below is written
in its place for the user to edit.
"""
import os
import tomllib
from dataclasses import dataclass, field, fields
from typing import Any

CONFIG_DIR = "/data/owntracks"
CONFIG_NAME = "config.toml"
EXAMPLE_NAME = "config.example.toml"
PLACEHOLDER_HOST = "mqtt.example.com"
EXTRAS = ("op_steer", "op_mads", "op_acc", "op_set", "op_gear", "op_limit", "op_driveid", "op_model", "op_ver")
MQTT_VERSIONS = ("3.1.1", "5")

DEFAULT_CONFIG = """\
# OwnTracks location reporting
# This file was created because none existed. Edit it over SSH. Changes apply within a few seconds.
# Nothing is sent while host is still mqtt.example.com.
# REQUIRED items must be set. Everything else is optional and shows its default.

debug = false               # optional: true writes a troubleshooting log, debug.log in this folder (at most 4 MB)

[broker]
host = "mqtt.example.com"   # REQUIRED: your MQTT broker
port = 8883                 # optional (1883 is usual without TLS)
username = "username"       # REQUIRED unless you log in with a client certificate
password = ""               # REQUIRED with username
mqtt_version = "3.1.1"      # optional: "3.1.1" or "5"
qos = 1                     # optional: 0, 1 or 2
retain = true               # optional: the broker keeps the latest position
keepalive = 60              # optional: seconds

[tls]
enabled = true              # optional: false = unencrypted MQTT, password sent in plain text (lab use only)
ca_file = ""                # optional: custom CA (PEM file), empty = the device's built-in CA certificates
client_cert = ""            # optional: client certificate (PEM file)
client_key = ""             # optional: its private key (PEM file, no passphrase)
insecure = false            # optional: skip certificate and hostname checks, for testing only

[owntracks]
user = "username"           # REQUIRED: the topic becomes owntracks/<user>/<device_id>
device_id = "comma"         # optional
tid = "OP"                  # optional: two characters shown on the map
topic = ""                  # optional: replaces owntracks/<user>/<device_id>
client_id = ""              # optional: empty = <user><device_id>

[reporting]
displacement_m = 100        # optional: report after moving this far...
interval_s = 300            # optional: ...or after this long, whichever comes first
altitude = true             # optional: sea-level altitude (alt, vac)
# Extra fields. Some also send a report at the moment itself:
#   op_steer, op_mads, op_acc   steering, MADS or cruise goes on or off
#   op_gear                     shifting into or out of Park
#   op_limit                    "takeover": you took over in a curve where the steering was at its limit
extras = ["op_steer", "op_mads", "op_acc", "op_set", "op_gear", "op_limit", "op_driveid", "op_model", "op_ver"]  # optional: [] for none

[queue]
max_mb = 25                 # optional: the oldest unsent reports are dropped past this size
"""


class ConfigError(Exception):
  """The file can't be used. The message is shown in the status, so it never contains a setting's value."""


class NotConfigured(ConfigError):
  pass


@dataclass(frozen=True)
class Config:
  host: str
  port: int
  username: str
  password: str = field(repr=False)
  mqtt_version: str
  qos: int
  retain: bool
  keepalive: int
  tls: bool
  ca_file: str
  client_cert: str
  client_key: str
  insecure: bool
  user: str
  device_id: str
  tid: str
  topic: str
  client_id: str
  displacement_m: float
  interval_s: float
  altitude: bool
  extras: tuple[str, ...]
  queue_max_mb: float


# (section, key) in the file -> Config field
_FIELDS = {
  ("broker", "host"): "host", ("broker", "port"): "port", ("broker", "username"): "username",
  ("broker", "password"): "password", ("broker", "mqtt_version"): "mqtt_version", ("broker", "qos"): "qos",
  ("broker", "retain"): "retain", ("broker", "keepalive"): "keepalive",
  ("tls", "enabled"): "tls", ("tls", "ca_file"): "ca_file", ("tls", "client_cert"): "client_cert",
  ("tls", "client_key"): "client_key", ("tls", "insecure"): "insecure",
  ("owntracks", "user"): "user", ("owntracks", "device_id"): "device_id", ("owntracks", "tid"): "tid",
  ("owntracks", "topic"): "topic", ("owntracks", "client_id"): "client_id",
  ("reporting", "displacement_m"): "displacement_m", ("reporting", "interval_s"): "interval_s",
  ("reporting", "altitude"): "altitude", ("reporting", "extras"): "extras",
  ("queue", "max_mb"): "queue_max_mb",
}
_DEFAULTS = tomllib.loads(DEFAULT_CONFIG)
_TOP = {k: v for k, v in _DEFAULTS.items() if not isinstance(v, dict)}  # settings before the first [section]
_SECTIONS = {k: v for k, v in _DEFAULTS.items() if isinstance(v, dict)}
assert _TOP == {"debug": False}
assert {(s, k) for s, keys in _SECTIONS.items() for k in keys} == set(_FIELDS)
assert set(_FIELDS.values()) == {f.name for f in fields(Config)}


_TYPES = {f.name: f.type for f in fields(Config)}
_TYPE_NAMES = {bool: "true or false", int: "a whole number", float: "a number", str: "text in quotes"}


def _check_type(name: str, expected, value):
  if expected is bool:
    ok = isinstance(value, bool)
  elif expected is int:
    ok = isinstance(value, int) and not isinstance(value, bool)
  elif expected is float:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
  elif expected is str:
    ok = isinstance(value, str)
  else:  # tuple[str, ...]
    ok = isinstance(value, list) and all(isinstance(v, str) for v in value)
  if not ok:
    raise ConfigError(f"{name} must be {_TYPE_NAMES.get(expected, 'a list of text in quotes')}")


def _topic_part_ok(s: str) -> bool:
  return bool(s) and not any(c in s for c in "/+#") and s.isprintable()


def parse_config(text: str) -> Config:
  try:
    data = tomllib.loads(text)
  except tomllib.TOMLDecodeError as e:
    # tomllib's message gives the line and column, never the content
    raise ConfigError(f"not valid TOML: {e}") from None

  values: dict[str, Any] = {}
  for section, keys in data.items():
    if section in _TOP:
      if not isinstance(keys, bool):
        raise ConfigError(f"{section} must be true or false")
      continue
    if section not in _SECTIONS:
      raise ConfigError(f"unknown section [{section}]" if isinstance(keys, dict) else f"unknown setting {section}")
    if not isinstance(keys, dict):
      raise ConfigError(f"[{section}] must be a section")
    for key in keys:
      if key not in _SECTIONS[section]:
        raise ConfigError(f"unknown setting {key} in [{section}]")
  for (section, key), name in _FIELDS.items():
    default = _SECTIONS[section][key]
    value = data.get(section, {}).get(key, default)
    _check_type(f"{key} in [{section}]", _TYPES[name], value)
    if _TYPES[name] is float:
      value = float(value)
    values[name] = tuple(value) if isinstance(value, list) else value

  cfg = Config(**values)
  _validate(cfg)
  return cfg


def _validate(cfg: Config) -> None:
  if not cfg.host.strip():
    raise ConfigError("host is empty")
  if cfg.host.strip().lower() == PLACEHOLDER_HOST:
    raise NotConfigured("not configured")
  if not 1 <= cfg.port <= 65535:
    raise ConfigError("port must be 1 to 65535")
  if cfg.mqtt_version not in MQTT_VERSIONS:
    raise ConfigError('mqtt_version must be "3.1.1" or "5"')
  if cfg.qos not in (0, 1, 2):
    raise ConfigError("qos must be 0, 1 or 2")
  if not 5 <= cfg.keepalive <= 3600:
    raise ConfigError("keepalive must be 5 to 3600 seconds")
  if not cfg.client_cert and not cfg.username:
    raise ConfigError("username is required without a client certificate")
  if cfg.username and not cfg.password:
    raise ConfigError("password is required with username")
  if (cfg.ca_file or cfg.client_cert or cfg.client_key or cfg.insecure) and not cfg.tls:
    raise ConfigError("ca_file, client_cert, client_key and insecure need TLS enabled")
  if cfg.client_key and not cfg.client_cert:
    raise ConfigError("client_key needs client_cert")
  for name in ("ca_file", "client_cert", "client_key"):
    path = getattr(cfg, name)
    if path and not os.path.isfile(path):
      raise ConfigError(f"{name}: file not found")
  if not _topic_part_ok(cfg.user):
    raise ConfigError("user must be set, without / + or #")
  if not _topic_part_ok(cfg.device_id):
    raise ConfigError("device_id must be set, without / + or #")
  if cfg.topic and ("+" in cfg.topic or "#" in cfg.topic or not cfg.topic.isprintable()):
    raise ConfigError("topic must not contain + or #")
  if not 1 <= len(cfg.tid) <= 2:
    raise ConfigError("tid must be 1 or 2 characters")
  if cfg.displacement_m < 0:
    raise ConfigError("displacement_m must be 0 or more")
  if cfg.interval_s < 1:
    raise ConfigError("interval_s must be at least 1")
  unknown = [e for e in cfg.extras if e not in EXTRAS]
  if unknown:
    raise ConfigError(f"unknown extras: {', '.join(unknown)} (known: {', '.join(EXTRAS)})")
  if cfg.queue_max_mb <= 0:
    raise ConfigError("max_mb must be more than 0")


def debug_wanted(text: str) -> bool:
  """`debug = true` in the file, read on its own so the log also works while the rest has an error."""
  try:
    return tomllib.loads(text).get("debug") is True
  except tomllib.TOMLDecodeError:
    return False


def publish_topic(cfg: Config) -> str:
  return cfg.topic or f"owntracks/{cfg.user}/{cfg.device_id}"


def client_id(cfg: Config) -> str:
  return cfg.client_id or f"{cfg.user}{cfg.device_id}"


def ensure_files(config_dir: str = CONFIG_DIR) -> bool:
  """Create the folder, the config file if it's missing, and a fresh example. Returns True if the config was created.
  An existing config is never touched."""
  os.makedirs(config_dir, mode=0o700, exist_ok=True)
  _write_atomic(os.path.join(config_dir, EXAMPLE_NAME), DEFAULT_CONFIG)
  try:
    fd = os.open(os.path.join(config_dir, CONFIG_NAME), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
  except FileExistsError:
    return False
  with os.fdopen(fd, "w") as f:
    f.write(DEFAULT_CONFIG)
  return True


def _write_atomic(path: str, text: str) -> None:
  tmp = f"{path}.tmp"
  fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
  with os.fdopen(fd, "w") as f:
    f.write(text)
  os.replace(tmp, path)


def load_config(config_dir: str = CONFIG_DIR) -> Config:
  try:
    with open(os.path.join(config_dir, CONFIG_NAME)) as f:
      text = f.read()
  except FileNotFoundError:
    raise NotConfigured("not configured") from None
  except OSError:
    raise ConfigError("config file can't be read") from None
  return parse_config(text)
