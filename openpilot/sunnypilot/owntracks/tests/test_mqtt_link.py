"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

End to end: the reporting process, vendored paho and a local broker (tests/fake_broker.py),
over TLS and plain MQTT, 3.1.1 and 5, with a broker outage in the middle. Every message the
broker receives is checked against the OwnTracks JSON reference.
"""
import json
import os
import tempfile
import time
from unittest import mock

from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot.owntracks import config as configuration
from openpilot.sunnypilot.owntracks import debug_log, mqtt_link, owntracksd
from openpilot.sunnypilot.owntracks.tests.fake_broker import FakeBroker, make_certificates, server_context
from openpilot.sunnypilot.owntracks.tests.test_owntracksd import FakeSubMaster, new_reporter, queue_of
from openpilot.sunnypilot.owntracks.tests.test_report import check_location

PASSWORD = "pa55-for-the-test-broker"
TIMEOUT = 15.0


def link_of(reporter: owntracksd.Reporter) -> mqtt_link.Link:
  assert reporter.link is not None, reporter.config_error
  return reporter.link


def report(i: int) -> dict:
  return {"_type": "location", "lat": 0.001 * i, "lon": 0.0, "tst": 1767225600 + i, "tid": "OP", "conn": "m", "m": 2}


class TestEndToEnd(OpenpilotTestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.dir = os.path.join(self.tmp.name, "owntracks")
    os.makedirs(self.dir)
    self.certs = make_certificates(self.tmp.name)
    self.params = Params()
    self.brokers: list[FakeBroker] = []
    self.reporter: owntracksd.Reporter | None = None
    patches = [mock.patch.object(mqtt_link, "MIN_BACKOFF", 0.1), mock.patch.object(mqtt_link, "MAX_BACKOFF", 0.3),
               mock.patch.object(mqtt_link, "LOGIN_BACKOFF", 0.3)]
    for p in patches:
      p.start()
      self.addCleanup(p.stop)

  def tearDown(self):
    if self.reporter is not None:
      self.reporter.close()
    debug_log.configure(self.dir, False)
    for b in self.brokers:
      b.stop()
    self.tmp.cleanup()

  def broker(self, **kwargs) -> FakeBroker:
    b = FakeBroker(**kwargs)
    self.brokers.append(b)
    return b

  def start(self, broker: FakeBroker, **settings) -> owntracksd.Reporter:
    values = {"host": '"localhost"', "port": str(broker.port), "username": '"username"', "password": f'"{PASSWORD}"',
              "ca_file": f'"{self.certs["ca"]}"'}
    values.update(settings)
    lines = []
    for line in configuration.DEFAULT_CONFIG.splitlines():
      key = line.split(" ")[0]
      lines.append(f"{key} = {values[key]}" if key in values and "=" in line else line)
    with open(os.path.join(self.dir, configuration.CONFIG_NAME), "w") as f:
      f.write("\n".join(lines) + "\n")
    r = self.reporter = new_reporter(self.params, FakeSubMaster(), self.dir)
    r.step(time.monotonic())
    self.assertIsNotNone(r.cfg, r.config_error)
    return r

  def run_until(self, condition, timeout: float = TIMEOUT) -> None:
    r = self.reporter
    assert r is not None
    end = time.monotonic() + timeout
    while time.monotonic() < end:
      r.step(time.monotonic())
      if condition():
        return
      time.sleep(0.05)
    self.fail(f"timed out; status: {self.params.get(owntracksd.STATUS_PARAM)}")

  def status(self) -> str:
    return self.params.get(owntracksd.STATUS_PARAM) or ""

  def check_delivered(self, broker: FakeBroker, count: int, protocol: int = 4) -> None:
    msgs = [json.loads(p) for p in broker.payloads()]
    first_seen = list(dict.fromkeys(m["tst"] for m in msgs))  # QoS 1 may repeat a report after a reconnect
    self.assertEqual(first_seen, [1767225600 + i for i in range(count)])
    for r in broker.received:
      self.assertEqual(r.topic, "owntracks/username/comma")
      self.assertEqual((r.qos, r.retain, r.protocol), (1, True, protocol))
      check_location(self, json.loads(r.payload))
    self.assertEqual(broker.logins[0][1:], ("usernamecomma", "username"))

  def send(self, reporter: owntracksd.Reporter, start: int, count: int) -> None:
    for i in range(start, start + count):
      queue_of(reporter).append(report(i))

  def test_tls_with_ca_file(self):
    b = self.broker(ssl_context=server_context(self.certs), username="username", password=PASSWORD)
    r = self.start(b)
    self.send(r, 0, 5)
    self.run_until(lambda: queue_of(r).pending() == 0)
    self.check_delivered(b, 5)
    self.run_until(lambda: self.status() == "idle")  # nothing left to send offroad, so disconnected
    self.assertNotIn(PASSWORD, self.status())

  def test_mqtt5(self):
    b = self.broker(ssl_context=server_context(self.certs), username="username", password=PASSWORD)
    r = self.start(b, mqtt_version='"5"')
    self.send(r, 0, 3)
    self.run_until(lambda: queue_of(r).pending() == 0)
    self.check_delivered(b, 3, protocol=5)

  def test_untrusted_certificate(self):
    b = self.broker(ssl_context=server_context(self.certs), username="username", password=PASSWORD)
    r = self.start(b, ca_file='""')  # the device's built-in CA certificates don't include the test CA
    self.send(r, 0, 2)
    self.run_until(lambda: self.status().startswith("certificate error"))
    self.assertEqual(b.received, [])
    self.assertEqual(queue_of(r).pending(), 2)

  def test_insecure_tls(self):
    b = self.broker(ssl_context=server_context(self.certs), username="username", password=PASSWORD)
    r = self.start(b, ca_file='""', insecure="true")
    self.send(r, 0, 2)
    self.run_until(lambda: queue_of(r).pending() == 0)
    self.check_delivered(b, 2)
    self.assertTrue(self.status().endswith("(insecure TLS)"))

  def test_unencrypted(self):
    b = self.broker(username="username", password=PASSWORD)
    r = self.start(b, enabled="false", ca_file='""')
    self.send(r, 0, 2)
    self.run_until(lambda: queue_of(r).pending() == 0)
    self.check_delivered(b, 2)
    self.assertTrue(self.status().endswith("(unencrypted)"))

  def test_login_refused(self):
    for version in ('"3.1.1"', '"5"'):
      with self.subTest(version=version):
        b = self.broker(ssl_context=server_context(self.certs), username="username", password="something else")
        r = self.start(b, mqtt_version=version)
        self.send(r, 0, 1)
        self.run_until(lambda: self.status().startswith("login refused"))
        self.assertEqual(b.received, [])
        r.close()
        self.reporter = None

  def test_client_certificate(self):
    b = self.broker(ssl_context=server_context(self.certs, require_client_cert=True))
    r = self.start(b, username='""', password='""', client_cert=f'"{self.certs["client_cert"]}"',
                   client_key=f'"{self.certs["client_key"]}"')
    self.send(r, 0, 2)
    self.run_until(lambda: queue_of(r).pending() == 0)
    self.assertEqual(len(b.received), 2)
    self.assertIsNone(b.logins[0][2])

  def test_outage_fills_the_gap_in_order(self):
    b = self.broker(ssl_context=server_context(self.certs), username="username", password=PASSWORD)
    r = self.start(b)
    self.send(r, 0, 2)
    self.run_until(lambda: queue_of(r).pending() == 0)
    port = b.port
    b.stop()
    self.send(r, 2, 3)  # a dead zone
    self.run_until(lambda: "3 queued" in self.status() and not link_of(r).connected)
    b2 = self.broker(port=port, ssl_context=server_context(self.certs), username="username", password=PASSWORD)
    self.run_until(lambda: queue_of(r).pending() == 0)
    self.assertGreater(r.catchup.completed_at, 0.)
    delivered = [json.loads(p)["tst"] for p in b.payloads() + b2.payloads()]
    self.assertEqual(list(dict.fromkeys(delivered)), [1767225600 + i for i in range(5)])

  def test_queue_survives_a_restart(self):
    b = self.broker(ssl_context=server_context(self.certs), username="username", password=PASSWORD)
    port = b.port
    b.stop()
    r = self.start(b)
    self.send(r, 0, 3)
    self.run_until(lambda: not link_of(r).connected and link_of(r).state != mqtt_link.LinkState.CONNECTING)
    r.close()  # e.g. the device shuts down before reaching a network
    b2 = self.broker(port=port, ssl_context=server_context(self.certs), username="username", password=PASSWORD)
    r2 = self.reporter = new_reporter(self.params, FakeSubMaster(), self.dir)
    self.run_until(lambda: r2.queue is not None and r2.queue.pending() == 0)
    self.assertGreater(r2.catchup.completed_at, 0.)
    self.check_delivered(b2, 3)

  def test_debug_log(self):
    b = self.broker(ssl_context=server_context(self.certs), username="username", password=PASSWORD)
    r = self.start(b, debug="true")
    self.send(r, 0, 2)
    self.run_until(lambda: queue_of(r).pending() == 0)
    self.run_until(lambda: self.status() == "idle")
    r.close()
    self.reporter = None
    with open(os.path.join(self.dir, debug_log.LOG_NAME), encoding="utf-8") as f:
      text = f.read()
    for line in ("debug log on", "config loaded: localhost:", "connecting to localhost:", ": connected",
                 "published message", "confirmed message", "owntracks.paho: Sending PUBLISH", "status: idle", "stopped"):
      assert line in text, line
    self.assertNotIn(PASSWORD, text)

  def test_publish_refused(self):
    # a refused report is kept, not counted as delivered, and sent again once the broker takes it
    b = self.broker(ssl_context=server_context(self.certs), username="username", password=PASSWORD, refuse_publish=True)
    with mock.patch.object(owntracksd, "REFUSED_RETRY_S", 0.3):
      r = self.start(b, mqtt_version='"5"')
      self.send(r, 0, 3)
      self.run_until(lambda: "broker refused reports" in self.status())
      self.assertEqual(queue_of(r).pending(), 3)
      self.assertEqual(r.catchup.completed_at, 0.)
      tries = len(b.received)
      self.run_until(lambda: len(b.received) > tries)  # tried again, one report at a time
      self.assertEqual(queue_of(r).pending(), 3)
      b.refuse_publish = False
      self.run_until(lambda: queue_of(r).pending() == 0, timeout=TIMEOUT + 2)
    self.run_until(lambda: "refused" not in self.status())
    accepted = [json.loads(p.payload)["tst"] - 1767225600 for p in b.received[-3:]]
    self.assertEqual(accepted, [0, 1, 2])  # in order, from the first refused report
