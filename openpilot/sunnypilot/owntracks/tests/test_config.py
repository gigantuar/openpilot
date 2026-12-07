"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import os
import stat
import tempfile
import tomllib
import unittest

from openpilot.sunnypilot.owntracks import config as c

SECRET = "pa55-not-in-any-message"


def configured(**changes) -> str:
  """The default file, made usable, with optional `key = value` line replacements."""
  text = c.DEFAULT_CONFIG.replace('host = "mqtt.example.com"', 'host = "broker.test"').replace('password = ""', f'password = "{SECRET}"')
  for key, value in changes.items():
    lines: list[str] = text.splitlines()
    idx = next(i for i, line in enumerate(lines) if line.startswith(f"{key} "))
    lines[idx] = f"{key} = {value}"
    text = "\n".join(lines) + "\n"
  return text


class TestDefaults(unittest.TestCase):
  def test_default_file_parses_and_is_not_configured(self):
    tomllib.loads(c.DEFAULT_CONFIG)
    with self.assertRaises(c.NotConfigured):
      c.parse_config(c.DEFAULT_CONFIG)

  def test_defaults(self):
    cfg = c.parse_config(configured())
    self.assertEqual((cfg.port, cfg.qos, cfg.retain, cfg.keepalive, cfg.mqtt_version), (8883, 1, True, 60, "3.1.1"))
    self.assertEqual((cfg.tls, cfg.insecure, cfg.ca_file, cfg.client_cert), (True, False, "", ""))
    self.assertEqual((cfg.user, cfg.device_id, cfg.tid), ("username", "comma", "OP"))
    self.assertEqual((cfg.displacement_m, cfg.interval_s, cfg.altitude), (100.0, 300.0, True))
    self.assertEqual(cfg.extras, c.EXTRAS)
    self.assertEqual(cfg.queue_max_mb, 25.0)
    self.assertEqual(c.publish_topic(cfg), "owntracks/username/comma")
    self.assertEqual(c.client_id(cfg), "usernamecomma")

  def test_every_setting_is_documented_as_required_or_optional(self):
    for line in c.DEFAULT_CONFIG.splitlines():
      if "=" in line and not line.startswith("#"):
        self.assertTrue("# REQUIRED" in line or "# optional" in line, line)


class TestParse(unittest.TestCase):
  def test_debug(self):
    self.assertFalse(c.debug_wanted(c.DEFAULT_CONFIG))
    self.assertTrue(c.debug_wanted(configured(debug="true")))
    c.parse_config(configured(debug="true"))
    with self.assertRaisesRegex(c.ConfigError, "debug must be true or false"):
      c.parse_config(configured(debug='"yes"'))
    self.assertFalse(c.debug_wanted(configured(debug='"yes"')))
    # read on its own, so the log also works while the rest of the file has an error
    self.assertTrue(c.debug_wanted(configured(debug="true", port='"x"')))
    self.assertFalse(c.debug_wanted("debug = true\n[broker\n"))  # not TOML at all

  def test_unknown_top_level_setting(self):
    with self.assertRaisesRegex(c.ConfigError, "unknown setting verbose"):
      c.parse_config("verbose = true\n" + configured())

  def test_topic_and_client_id_overrides(self):
    cfg = c.parse_config(configured(topic='"owntracks/a/b"', client_id='"car1"', tid='"HP"'))
    self.assertEqual((c.publish_topic(cfg), c.client_id(cfg), cfg.tid), ("owntracks/a/b", "car1", "HP"))

  def test_numbers_accept_int_or_float(self):
    cfg = c.parse_config(configured(displacement_m="50.5", interval_s="60"))
    self.assertEqual((cfg.displacement_m, cfg.interval_s), (50.5, 60.0))

  def test_tls_off_and_mqtt5(self):
    cfg = c.parse_config(configured(enabled="false", port="1883", mqtt_version='"5"'))
    self.assertEqual((cfg.tls, cfg.port, cfg.mqtt_version), (False, 1883, "5"))

  def test_errors_never_contain_values(self):
    bad = {
      "port": '"8883"', "qos": "3", "mqtt_version": '"4"', "keepalive": "1", "tid": '"ABC"', "user": '"a/b"',
      "device_id": '""', "topic": '"owntracks/#"', "displacement_m": "-1", "interval_s": "0", "extras": '["op_nope"]',
      "max_mb": "0", "ca_file": f'"/nonexistent/{SECRET}"', "retain": '"yes"',
    }
    for key, value in bad.items():
      with self.subTest(key=key), self.assertRaises(c.ConfigError) as ctx:
        c.parse_config(configured(**{key: value}))
      self.assertNotIn(SECRET, str(ctx.exception))
      self.assertNotIsInstance(ctx.exception, c.NotConfigured)

  def test_password_is_required_with_username(self):
    with self.assertRaises(c.ConfigError):
      c.parse_config(configured(password='""'))

  def test_tls_options_need_tls(self):
    with self.assertRaises(c.ConfigError):
      c.parse_config(configured(enabled="false", insecure="true"))

  def test_bad_toml_message_has_position_not_content(self):
    with self.assertRaises(c.ConfigError) as ctx:
      c.parse_config(configured().replace(f'password = "{SECRET}"', f"password = {SECRET}"))
    assert "line" in str(ctx.exception)
    self.assertNotIn(SECRET, str(ctx.exception))

  def test_unknown_setting_and_section(self):
    with self.assertRaises(c.ConfigError):
      c.parse_config(configured() + "hots = 1\n")
    with self.assertRaises(c.ConfigError):
      c.parse_config(configured() + "[brokr]\n")

  def test_missing_settings_use_defaults(self):
    cfg = c.parse_config(f'[broker]\nhost = "broker.test"\nusername = "u"\npassword = "{SECRET}"\n')
    self.assertEqual((cfg.port, cfg.tid, cfg.displacement_m), (8883, "OP", 100.0))

  def test_password_not_in_repr(self):
    self.assertNotIn(SECRET, repr(c.parse_config(configured())))


class TestFiles(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.dir = os.path.join(self.tmp.name, "owntracks")

  def tearDown(self):
    self.tmp.cleanup()

  def test_created_when_missing_with_private_permissions(self):
    self.assertTrue(c.ensure_files(self.dir))
    path = os.path.join(self.dir, c.CONFIG_NAME)
    self.assertEqual(open(path).read(), c.DEFAULT_CONFIG)
    self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
    self.assertEqual(stat.S_IMODE(os.stat(self.dir).st_mode), 0o700)
    with self.assertRaises(c.NotConfigured):
      c.load_config(self.dir)

  def test_existing_file_never_overwritten_even_if_broken(self):
    os.makedirs(self.dir)
    path = os.path.join(self.dir, c.CONFIG_NAME)
    with open(path, "w") as f:
      f.write("this is [not toml")
    self.assertFalse(c.ensure_files(self.dir))
    self.assertEqual(open(path).read(), "this is [not toml")
    with self.assertRaises(c.ConfigError):
      c.load_config(self.dir)

  def test_example_refreshed(self):
    os.makedirs(self.dir)
    example = os.path.join(self.dir, c.EXAMPLE_NAME)
    with open(example, "w") as f:
      f.write("old")
    c.ensure_files(self.dir)
    self.assertEqual(open(example).read(), c.DEFAULT_CONFIG)

  def test_recreated_after_delete(self):
    c.ensure_files(self.dir)
    os.unlink(os.path.join(self.dir, c.CONFIG_NAME))
    self.assertTrue(c.ensure_files(self.dir))

  def test_missing_file_is_not_configured(self):
    with self.assertRaises(c.NotConfigured):
      c.load_config(self.dir)


if __name__ == "__main__":
  unittest.main()
