"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

A minimal MQTT broker for tests: MQTT 3.1.1 and 5, plain or TLS, publish only (QoS 0 and 1).
Records what it receives, as an OwnTracks Recorder subscribed to owntracks/+/+ would see it.
Also makes a throwaway CA, server certificate and client certificate for TLS tests.
"""
import datetime
import ipaddress
import os
import socket
import ssl
import struct
import threading
from dataclasses import dataclass

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


@dataclass
class Received:
  topic: str
  payload: bytes
  qos: int
  retain: bool
  dup: bool
  protocol: int  # 4 = MQTT 3.1.1, 5 = MQTT 5


def _read_exact(conn, n: int) -> bytes:
  data = b""
  while len(data) < n:
    chunk = conn.recv(n - len(data))
    if not chunk:
      raise ConnectionError
    data += chunk
  return data


def _read_varint(data: bytes, i: int) -> tuple[int, int]:
  value, shift = 0, 0
  while True:
    b = data[i]
    i += 1
    value |= (b & 0x7F) << shift
    if not b & 0x80:
      return value, i
    shift += 7


def _string(data: bytes, i: int) -> tuple[bytes, int]:
  n = struct.unpack_from(">H", data, i)[0]
  return data[i + 2:i + 2 + n], i + 2 + n


class FakeBroker:
  def __init__(self, port: int = 0, ssl_context: ssl.SSLContext | None = None, username: str | None = None,
               password: str | None = None, refuse_publish: bool = False):
    self.ssl_context = ssl_context
    self.username, self.password = username, password
    self.refuse_publish = refuse_publish
    self.received: list[Received] = []
    self.logins: list[tuple[int, str, str | None]] = []  # (protocol, client id, username)
    self._lock = threading.Lock()
    self._conns: list[socket.socket] = []
    self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    self._sock.bind(("127.0.0.1", port))
    self._sock.listen(8)
    self.port = self._sock.getsockname()[1]
    self._running = True
    self._threads = [threading.Thread(target=self._accept, daemon=True)]
    self._threads[0].start()

  def stop(self) -> None:
    """Close the port and every connection, and wait until they are gone, so a new broker can take the port."""
    with self._lock:
      self._running = False
      conns, threads = list(self._conns), list(self._threads)
    # On Linux, close() alone doesn't wake a thread blocked in accept() or recv(), and the socket stays
    # open until it returns; shutdown() wakes it.
    for s in [self._sock, *conns]:
      try:
        s.shutdown(socket.SHUT_RDWR)
      except OSError:
        pass
    self._sock.close()
    for t in threads:
      t.join(timeout=5)
      assert not t.is_alive(), "test broker thread did not stop"

  def payloads(self) -> list[bytes]:
    with self._lock:
      return [r.payload for r in self.received]

  def _accept(self) -> None:
    while self._running:
      try:
        conn, _ = self._sock.accept()
      except OSError:
        return
      t = threading.Thread(target=self._serve, args=(conn,), daemon=True)
      with self._lock:
        if not self._running:
          conn.close()
          return
        self._threads.append(t)
      t.start()

  def _serve(self, conn: socket.socket) -> None:
    try:
      if self.ssl_context is not None:
        conn = self.ssl_context.wrap_socket(conn, server_side=True, do_handshake_on_connect=False)
      with self._lock:
        if not self._running:
          return
        self._conns.append(conn)  # before the TLS handshake, so stop() can interrupt it
      if isinstance(conn, ssl.SSLSocket):
        conn.do_handshake()
      protocol = 4
      while self._running:
        header = _read_exact(conn, 1)[0]
        length, shift = 0, 0
        while True:
          b = _read_exact(conn, 1)[0]
          length |= (b & 0x7F) << shift
          shift += 7
          if not b & 0x80:
            break
        body = _read_exact(conn, length) if length else b""
        kind = header >> 4
        if kind == 1:  # CONNECT
          protocol = self._connect(conn, body)
          if protocol < 0:
            return
        elif kind == 3:  # PUBLISH
          self._publish(conn, header, body, protocol)
        elif kind == 12:  # PINGREQ
          conn.sendall(b"\xd0\x00")
        elif kind == 14:  # DISCONNECT
          return
    except (ConnectionError, OSError, ssl.SSLError):
      pass
    finally:
      try:
        conn.close()
      except OSError:
        pass

  def _connect(self, conn, body: bytes) -> int:
    _, i = _string(body, 0)  # "MQTT"
    protocol, flags = body[i], body[i + 1]
    i += 4  # level, flags, keepalive
    if protocol == 5:
      n, i = _read_varint(body, i)
      i += n
    client_id, i = _string(body, i)
    if flags & 0x04:  # will
      if protocol == 5:
        n, i = _read_varint(body, i)
        i += n
      _, i = _string(body, i)
      _, i = _string(body, i)
    user = password = None
    if flags & 0x80:
      raw, i = _string(body, i)
      user = raw.decode()
    if flags & 0x40:
      raw, i = _string(body, i)
      password = raw.decode()
    ok = self.username is None or (user == self.username and password == self.password)
    with self._lock:
      self.logins.append((protocol, client_id.decode(), user))
    if protocol == 5:
      conn.sendall(bytes([0x20, 0x03, 0x00, 0x00 if ok else 0x86, 0x00]))
    else:
      conn.sendall(bytes([0x20, 0x02, 0x00, 0x00 if ok else 0x04]))
    return protocol if ok else -1

  def _publish(self, conn, header: int, body: bytes, protocol: int) -> None:
    qos, retain, dup = (header >> 1) & 0x03, bool(header & 0x01), bool(header & 0x08)
    topic, i = _string(body, 0)
    pid = None
    if qos:
      pid = struct.unpack_from(">H", body, i)[0]
      i += 2
    if protocol == 5:
      n, i = _read_varint(body, i)
      i += n
    with self._lock:
      self.received.append(Received(topic.decode(), body[i:], qos, retain, dup, protocol))
    if qos == 1:
      if protocol == 5 and self.refuse_publish:
        conn.sendall(bytes([0x40, 0x04]) + struct.pack(">H", pid) + bytes([0x87, 0x00]))
      else:
        conn.sendall(bytes([0x40, 0x02]) + struct.pack(">H", pid))


def _name(cn: str) -> x509.Name:
  return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def make_certificates(folder: str) -> dict[str, str]:
  """A throwaway CA, a server certificate for localhost and 127.0.0.1, and a client certificate, as PEM files."""
  now = datetime.datetime.now(datetime.UTC)
  valid = (now - datetime.timedelta(days=1), now + datetime.timedelta(days=2))

  def key():
    return ec.generate_private_key(ec.SECP256R1())

  def write(name: str, data: bytes) -> str:
    path = os.path.join(folder, name)
    with open(path, "wb") as f:
      f.write(data)
    return path

  def pem_key(k) -> bytes:
    return k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())

  ca_key = key()
  ca = (x509.CertificateBuilder().subject_name(_name("test CA")).issuer_name(_name("test CA")).public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(valid[0]).not_valid_after(valid[1])
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False, data_encipherment=False,
                                     key_agreement=False, key_cert_sign=True, crl_sign=True, encipher_only=False,
                                     decipher_only=False), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256()))

  def leaf(cn: str, usage, san=None):
    k = key()
    b = (x509.CertificateBuilder().subject_name(_name(cn)).issuer_name(ca.subject).public_key(k.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(valid[0]).not_valid_after(valid[1])
         .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
         .add_extension(x509.ExtendedKeyUsage([usage]), critical=False)
         .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False))
    if san:
      b = b.add_extension(x509.SubjectAlternativeName(san), critical=False)
    return k, b.sign(ca_key, hashes.SHA256())

  server_key, server = leaf("localhost", ExtendedKeyUsageOID.SERVER_AUTH,
                            [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))])
  client_key, client = leaf("test client", ExtendedKeyUsageOID.CLIENT_AUTH)
  enc = serialization.Encoding.PEM
  return {
    "ca": write("ca.pem", ca.public_bytes(enc)),
    "server_cert": write("server.pem", server.public_bytes(enc)),
    "server_key": write("server.key", pem_key(server_key)),
    "client_cert": write("client.pem", client.public_bytes(enc)),
    "client_key": write("client.key", pem_key(client_key)),
  }


def server_context(certs: dict[str, str], require_client_cert: bool = False) -> ssl.SSLContext:
  ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
  ctx.load_cert_chain(certs["server_cert"], certs["server_key"])
  if require_client_cert:
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_verify_locations(certs["ca"])
  return ctx
