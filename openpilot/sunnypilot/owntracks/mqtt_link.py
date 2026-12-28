"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

The connection to the MQTT broker, on a thread of its own so the reporting loop never waits
on the network. It connects only while wanted, retries with backoff, and keeps the reason it
can't connect (certificate, login, network) for the status, never the settings themselves.
"""
import collections
import os
import ssl
import sys
import threading

from openpilot.common.basedir import BASEDIR
from openpilot.sunnypilot.owntracks.config import Config, client_id
from openpilot.sunnypilot.owntracks.debug_log import log

# vendored paho-mqtt imports itself as "paho.mqtt", so its folder goes on the import path
PAHO_DIR = os.path.join(BASEDIR, "openpilot", "third_party", "paho-mqtt")
if PAHO_DIR not in sys.path:
  sys.path.insert(0, PAHO_DIR)
import paho.mqtt.client as mqtt

MIN_BACKOFF, MAX_BACKOFF, LOGIN_BACKOFF = 1.0, 120.0, 60.0
CONNECT_TIMEOUT = 10.0


class LinkState:
  CONNECTING = "connecting"
  CONNECTED = "connected"
  OFFLINE = "offline"
  LOGIN_REFUSED = "login refused"
  CERTIFICATE_ERROR = "certificate error"
  TLS_ERROR = "TLS error"
  REFUSED = "connection refused"


class Link:
  def __init__(self, cfg: Config):
    """Raises ValueError, OSError or ssl.SSLError if the TLS files can't be loaded."""
    self.cfg = cfg
    self.state = LinkState.CONNECTING
    self.confirmed: collections.deque[int] = collections.deque()  # message ids the broker confirmed, filled by paho's thread
    self.refused: collections.deque[tuple[int, str]] = collections.deque()  # (message id, reason) the broker refused (MQTT 5 only)
    self._connected = threading.Event()
    self._want = threading.Event()
    self._stop = threading.Event()
    self._wake = threading.Event()
    self.client = self._make_client(cfg)
    self._thread = threading.Thread(target=self._run, name="owntracks-mqtt", daemon=True)

  @staticmethod
  def _make_client(cfg: Config) -> "mqtt.Client":
    if cfg.mqtt_version == "5":
      client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id(cfg), protocol=mqtt.MQTTv5,
                           reconnect_on_failure=False)
    else:
      client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id(cfg), protocol=mqtt.MQTTv311,
                           clean_session=True, reconnect_on_failure=False)
    client.connect_timeout = CONNECT_TIMEOUT
    client.enable_logger(log.getChild("paho"))  # paho's own packet log, written only while the debug log is on
    if cfg.username:
      client.username_pw_set(cfg.username, cfg.password)
    if cfg.tls:
      client.tls_set(ca_certs=cfg.ca_file or None, certfile=cfg.client_cert or None, keyfile=cfg.client_key or None,
                     cert_reqs=ssl.CERT_NONE if cfg.insecure else ssl.CERT_REQUIRED)
    return client

  # --- control (reporting thread)

  def start(self) -> None:
    self.client.on_connect = self._on_connect
    self.client.on_disconnect = self._on_disconnect
    self.client.on_publish = self._on_publish
    self._thread.start()

  def stop(self) -> None:
    self._stop.set()
    self._wake.set()
    self.client.disconnect()
    self._thread.join(timeout=CONNECT_TIMEOUT + 2)

  def want(self, connected: bool) -> None:
    if connected and not self._want.is_set():
      log.info("connection wanted")
      self._want.set()
      self._wake.set()
    elif not connected and self._want.is_set():
      log.info("connection no longer wanted (nothing to send)")
      self._want.clear()
      self.client.disconnect()

  @property
  def connected(self) -> bool:
    return self._connected.is_set()

  def publish(self, topic: str, payload: str) -> int | None:
    """Hand one report to paho. Returns its message id, or None if paho didn't take it.
    paho keeps a report it took even if the connection drops, and sends it after reconnecting."""
    if not self.connected:
      return None
    info = self.client.publish(topic, payload, qos=self.cfg.qos, retain=self.cfg.retain)
    if info.rc not in (mqtt.MQTT_ERR_SUCCESS, mqtt.MQTT_ERR_NO_CONN):
      return None
    return info.mid

  # --- network thread

  def _run(self) -> None:
    backoff = MIN_BACKOFF
    while not self._stop.is_set():
      if not self._want.is_set():
        self._wake.wait(1.0)
        self._wake.clear()
        continue
      self.state = LinkState.CONNECTING
      log.info("connecting to %s:%d", self.cfg.host, self.cfg.port)
      try:
        if self.cfg.mqtt_version == "5":
          self.client.connect(self.cfg.host, self.cfg.port, self.cfg.keepalive, clean_start=True)
        else:
          self.client.connect(self.cfg.host, self.cfg.port, self.cfg.keepalive)
      except ssl.SSLCertVerificationError as e:
        self.state = LinkState.CERTIFICATE_ERROR
        log.info("certificate error: %s", e)
      except ssl.SSLError as e:
        self.state = LinkState.TLS_ERROR
        log.info("TLS error: %s", e)
      except ConnectionRefusedError as e:
        self.state = LinkState.REFUSED
        log.info("connection refused: %s", e)
      except OSError as e:
        self.state = LinkState.OFFLINE
        log.info("can't connect: %s", e)
      else:
        self.client.loop_forever()  # returns when the connection ends
        self._connected.clear()
        log.info("connection ended")
        if self.state == LinkState.CONNECTED:
          self.state = LinkState.OFFLINE
          backoff = MIN_BACKOFF
      if self._stop.is_set():
        break
      wait = max(backoff, LOGIN_BACKOFF) if self.state == LinkState.LOGIN_REFUSED else backoff
      self._wake.clear()
      if self._want.is_set():
        log.info("next try in %g s", wait)
      self._stop.wait(wait)
      backoff = min(backoff * 2, MAX_BACKOFF)

  def _on_connect(self, client, userdata, flags, reason_code, properties) -> None:
    if reason_code.is_failure:
      # bad user name or password, not authorized (paho maps MQTT 3.1.1's codes 4 and 5 to these too)
      self.state = LinkState.LOGIN_REFUSED if reason_code.value in (0x86, 0x87) else LinkState.REFUSED
      log.info("broker refused the connection: %s", reason_code)
      client.disconnect()
      return
    self.state = LinkState.CONNECTED
    self._connected.set()
    log.info("connected")

  def _on_disconnect(self, client, userdata, flags, reason_code, properties) -> None:
    self._connected.clear()
    log.info("disconnected: %s", reason_code)

  def _on_publish(self, client, userdata, mid, reason_code, properties) -> None:
    # called while paho holds its own lock, so only record it
    if reason_code.is_failure:
      self.refused.append((mid, str(reason_code)))
    else:
      self.confirmed.append(mid)
