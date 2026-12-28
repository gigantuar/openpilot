"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

CactiConfig started by its switch on the device's screen: the service that follows the Wi-Fi address, what it
tells the screen, and who may turn the switch.
"""
import base64
import contextlib
import http.client
import io
import json
import shutil
import signal
import socket
import stat
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot.cacticonfig import access, cacticonfigd, network, server, settings, status
from openpilot.sunnypilot.cacticonfig.live import Live
from openpilot.sunnypilot.cacticonfig.status import Status
from openpilot.sunnypilot.cacticonfig.tests.server_case import TOKEN, ServerTestCase
from openpilot.sunnypilot.sunnylink.athena import sunnylinkd
from openpilot.system.manager import process_config
from openpilot.system.manager.process import PythonProcess

SWITCH = "CactiConfigEnabled"
SHOWN = "ABCD-EFGH"


class Folder(unittest.TestCase):
  def setUp(self):
    super().setUp()
    self.folder = Path(tempfile.mkdtemp())
    self.addCleanup(shutil.rmtree, self.folder, True)
    self.path = self.folder / "cacticonfig"


class TestStatus(Folder):
  def test_it_reads_back_what_was_written(self):
    for told in (Status(status.SERVING, "192.168.43.1:8282", SHOWN), Status(status.WAITING), Status(status.BUSY)):
      status.write(told, self.path)
      self.assertEqual(status.read(self.path), told)
    self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ["cacticonfig"])  # nothing left beside it

  def test_the_link_opens_the_page_signed_in(self):
    told = Status(status.SERVING, "192.168.43.1:8282", SHOWN)
    self.assertEqual(told.link, "http://192.168.43.1:8282/?token=ABCD-EFGH")
    self.assertTrue(told.serving)
    self.assertFalse(Status(status.WAITING).serving)
    self.assertFalse(Status(status.BUSY).serving)

  def test_the_token_isnt_part_of_what_gets_printed(self):
    told = Status(status.SERVING, "192.168.43.1:8282", SHOWN)
    for text in (repr(told), str(told), f"{told}"):
      self.assertNotIn(SHOWN, text)
      assert "192.168.43.1:8282" in text

  def test_only_the_devices_own_user_can_read_it(self):
    status.write(Status(status.SERVING, "192.168.43.1:8282", SHOWN), self.path)
    self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
    status.write(Status(status.WAITING), self.path)  # and stays so when written again
    self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

  def test_a_file_no_longer_written_stops_counting(self):
    told = Status(status.SERVING, "192.168.43.1:8282", SHOWN)
    status.write(told, self.path, now=100.)
    self.assertEqual(status.read(self.path, now=100. + status.STALE - 0.1), told)
    self.assertIsNone(status.read(self.path, now=100. + status.STALE))
    self.assertIsNone(status.read(self.path, now=50.))  # from before the device last started

  def test_no_file_or_one_that_cant_be_read_is_no_status(self):
    self.assertIsNone(status.read(self.path))
    good = {"state": status.SERVING, "address": "192.168.43.1:8282", "token": SHOWN, "at": 100.}
    for text in ("", "{", "[]", '"serving"', json.dumps(good | {"state": "other"}), json.dumps(good | {"more": "x"}),
                 json.dumps(good | {"address": 5}), json.dumps(good | {"at": "100"}), json.dumps(good | {"at": None}),
                 json.dumps({key: value for key, value in good.items() if key != "at"})):
      self.path.write_text(text)
      self.assertIsNone(status.read(self.path, now=100.), text)
    self.path.write_text(json.dumps(good))
    self.assertEqual(status.read(self.path, now=100.), Status(status.SERVING, "192.168.43.1:8282", SHOWN))

  def test_removing_what_isnt_there_is_fine(self):
    status.remove(self.path)
    status.write(Status(status.WAITING), self.path)
    status.remove(self.path)
    self.assertFalse(self.path.exists())

  def test_it_is_kept_in_memory(self):
    assert str(status.default_path().parent) in ("/dev/shm", "/tmp")  # /tmp where there is no /dev/shm


class TestService(OpenpilotTestCase, Folder):
  def setUp(self):
    super().setUp()
    self.notes: list[str] = []
    self.host: str | None = None
    self.site = server.Site(Params(), Live(), access.Access(TOKEN), note=self.notes.append, config_files=(), token_place=server.ON_SCREEN)
    self.service = self.make()

  def make(self, port: int = 0) -> cacticonfigd.Service:
    service = cacticonfigd.Service(self.site, port, lambda: self.host, self.path)
    self.addCleanup(service.stop)
    return service

  def get(self, address: str, path: str = "/login", host: str | None = None, session: str | None = None) -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", int(address.rpartition(":")[2]), timeout=10)
    self.addCleanup(conn.close)
    conn.putrequest("GET", path, skip_host=True)
    conn.putheader("Host", address if host is None else host)
    if session is not None:
      conn.putheader("Cookie", f"{server.COOKIE}={session}")
    conn.endheaders()
    answer = conn.getresponse()
    return answer.status, answer.read().decode()

  def session(self) -> str:
    """A browser's session, as signing in with the token gives it."""
    session = self.site.access.sign_in(TOKEN)
    assert session is not None
    return session

  def closed(self, address: str) -> bool:
    with socket.socket() as probe:
      probe.settimeout(5)
      return probe.connect_ex(("127.0.0.1", int(address.rpartition(":")[2]))) != 0

  def test_without_a_wifi_address_it_waits(self):
    self.assertEqual(self.service.step(), Status(status.WAITING))
    self.assertEqual(status.read(self.path), Status(status.WAITING))
    self.assertNotIn(TOKEN[:4], self.path.read_text())  # no token before there is somewhere to use it
    self.assertIsNone(self.site.address)

  def test_it_serves_on_the_wifi_address(self):
    self.host = "127.0.0.1"
    told = self.service.step()
    self.assertEqual((told.state, told.token), (status.SERVING, SHOWN))
    self.assertRegex(told.address, r"^127\.0\.0\.1:\d+$")
    self.assertEqual(status.read(self.path), told)
    self.assertEqual(self.get(told.address)[0], 200)
    self.assertEqual(self.get(told.address, told.link.removeprefix(f"http://{told.address}"))[0], 303)  # the link signs in
    self.assertEqual(self.service.step(), told)  # and nothing moves while the address stays
    self.assertEqual(len([note for note in self.notes if "serving on" in note]), 1)  # said once, not at every check

  def test_it_follows_the_address_when_it_changes(self):
    self.host = "127.0.0.1"
    first = self.service.step()
    self.host = "localhost"  # another name for this machine stands in for the device's next address
    second = self.service.step()
    self.assertEqual(second.state, status.SERVING)
    self.assertRegex(second.address, r"^localhost:\d+$")
    self.assertEqual(second.token, first.token)  # the same token for as long as the switch is on
    self.assertEqual(status.read(self.path), second)
    self.assertTrue(self.closed(first.address))
    self.assertEqual(self.get(second.address)[0], 200)
    self.assertEqual(self.get(second.address, host=first.address)[0], 421)  # the server no longer answers to the old address

  def test_a_session_ends_with_the_address_it_was_given_on(self):
    self.host = "127.0.0.1"
    first = self.service.step()
    session = self.session()
    self.assertEqual(self.get(first.address, "/api/overview", session=session)[0], 200)
    self.host = None  # Wi-Fi drops and comes back with the same address, so the browser stays signed in
    self.service.step()
    self.host = "127.0.0.1"
    again = self.service.step()
    self.assertEqual(self.get(again.address, "/api/overview", session=session)[0], 200)
    self.host = "localhost"  # another address, so what the old one's browser holds no longer counts
    moved = self.service.step()
    self.assertEqual(self.get(moved.address, "/api/overview", session=session)[0], 401)
    self.assertEqual(self.get(moved.address, "/api/overview", session=self.session())[0], 200)  # the token still signs in
    self.host = "127.0.0.1"  # and not when the first address is back either
    back = self.service.step()
    self.assertEqual(self.get(back.address, "/api/overview", session=session)[0], 401)

  def test_it_never_serves_on_every_address(self):
    for host in ("0.0.0.0", "::"):
      self.host = host
      self.assertEqual(self.service.step(), Status(status.WAITING))
      self.assertIsNone(self.service._server)
    self.host = "127.0.0.1"
    self.service.step()
    self.host = "0.0.0.0"  # also not when it was serving
    self.assertEqual(self.service.step(), Status(status.WAITING))
    self.assertIsNone(self.service._server)
    self.assertTrue(network.everywhere("0.0.0.0") and network.everywhere("::") and not network.everywhere("192.168.43.1"))
    self.assertFalse(network.everywhere("localhost"))

  def test_no_thread_to_serve_with_is_waited_out(self):
    self.host = "127.0.0.1"
    with mock.patch.object(cacticonfigd.threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
      self.assertEqual(self.service.step(), Status(status.WAITING))
    self.assertIsNone(self.site.address)
    self.service.stop()  # nothing hangs
    told = self.service.step()
    self.assertEqual(told.state, status.SERVING)
    self.assertEqual(self.get(told.address)[0], 200)

  def test_it_stops_serving_when_the_address_is_gone_and_starts_again(self):
    self.host = "127.0.0.1"
    first = self.service.step()
    self.host = None
    self.assertEqual(self.service.step(), Status(status.WAITING))
    self.assertEqual(status.read(self.path), Status(status.WAITING))
    self.assertTrue(self.closed(first.address))
    self.assertIsNone(self.site.address)
    self.host = "127.0.0.1"
    again = self.service.step()
    self.assertEqual((again.state, again.token), (status.SERVING, first.token))
    self.assertEqual(self.get(again.address)[0], 200)

  def test_a_port_in_use_is_waited_for(self):
    self.host = "127.0.0.1"
    with socket.socket() as taken:
      taken.bind(("127.0.0.1", 0))
      taken.listen()
      service = self.make(taken.getsockname()[1])
      self.assertEqual(service.step(), Status(status.BUSY))
      self.assertEqual(status.read(self.path), Status(status.BUSY))
      address = f"127.0.0.1:{taken.getsockname()[1]}"
    told = service.step()
    self.assertEqual((told.state, told.address), (status.SERVING, address))

  def test_an_address_that_cant_be_served_on_is_waited_for(self):
    self.host = "192.0.2.1"  # an address this machine doesn't have, like one that went away between the check and the start
    self.assertEqual(self.service.step(), Status(status.WAITING))

  def test_a_server_that_ended_is_started_again(self):
    self.host = "127.0.0.1"
    first = self.service.step()
    server_, thread = self.service._server, self.service._thread
    assert server_ is not None and thread is not None
    server_.shutdown()
    thread.join(5)
    again = self.service.step()
    self.assertEqual(again.state, status.SERVING)
    self.assertEqual(self.get(again.address)[0], 200)
    self.assertTrue(self.closed(first.address) or again.address == first.address)

  def test_every_look_is_a_sign_of_life(self):
    with mock.patch.object(status.time, "monotonic", return_value=100.):
      self.service.step()
    self.assertIsNone(status.read(self.path, now=100. + status.STALE))
    with mock.patch.object(status.time, "monotonic", return_value=100. + status.STALE):
      self.service.step()
    self.assertEqual(status.read(self.path, now=100. + status.STALE), Status(status.WAITING))

  def test_a_status_file_that_went_missing_is_written_again(self):
    self.service.step()
    self.path.unlink()
    self.service.step()
    self.assertEqual(status.read(self.path), Status(status.WAITING))

  def test_stopping_closes_the_server_and_takes_the_status_away(self):
    self.host = "127.0.0.1"
    told = self.service.step()
    self.service.stop()
    self.assertFalse(self.path.exists())
    self.assertTrue(self.closed(told.address))
    self.service.stop()  # twice is fine

  def test_the_token_is_never_printed(self):
    self.host = "127.0.0.1"
    told = self.service.step()
    self.get(told.address, "/?token=WRONGONE")
    self.get(told.address, f"/?token={TOKEN}")
    self.host = None
    self.service.step()
    said = "\n".join(self.notes)
    assert f"serving on {told.address}" in said, said
    assert "waiting for a Wi-Fi address" in said
    assert "signed in" in said
    for form in (TOKEN, SHOWN, TOKEN.lower(), SHOWN.lower()):
      self.assertNotIn(form, said)


class TestStartedByTheManager(OpenpilotTestCase, Folder):
  def run_main(self, address: str | None = "127.0.0.1", looks: int = 2,
               switch: Callable[[int], bool] | None = None) -> tuple[str, list[Status | None]]:
    """Runs it until the manager stops it at the given look, with the switch on or as given for each look."""
    self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
    params = Params()
    params.put_bool(SWITCH, True, block=True)
    seen: list[Status | None] = []

    def asleep(seconds: float) -> None:
      seen.append(status.read(self.path))
      if len(seen) == looks:
        raise KeyboardInterrupt  # the manager's way to stop a process
      if switch is not None:
        params.put_bool(SWITCH, switch(len(seen)), block=True)

    out = io.StringIO()
    self.service = self.enterContext(mock.patch.object(cacticonfigd, "Service", wraps=cacticonfigd.Service))
    with mock.patch.object(cacticonfigd, "interface_address", return_value=address), mock.patch.object(cacticonfigd.Live, "start"), \
         mock.patch.object(cacticonfigd.status, "default_path", return_value=self.path), \
         mock.patch.object(cacticonfigd.time, "sleep", side_effect=asleep), contextlib.redirect_stdout(out):
      cacticonfigd.main(port=0, poll=0.)
    return out.getvalue(), seen

  def test_it_serves_until_stopped_and_leaves_nothing(self):
    out, seen = self.run_main()
    first = seen[0]
    assert first is not None and first.serving, seen
    self.assertEqual(seen[1], first)
    self.assertRegex(first.token, r"^[A-Z2-9]{4}-[A-Z2-9]{4}$")
    self.assertFalse(self.path.exists())
    assert f"serving on {first.address}" in out, out
    for form in (first.token, first.token.replace("-", ""), "token"):
      self.assertNotIn(form, out)
    second = self.run_main()[1][0]
    assert second is not None
    self.assertNotEqual(second.token, first.token)  # a new one each time it is switched on

  def test_left_behind_with_the_switch_off_it_stops_by_itself(self):
    # a manager that was killed can't stop it, and the next one starts with the switch off
    _, seen = self.run_main(looks=100, switch=lambda look: False)
    self.assertEqual(len(seen), cacticonfigd.LEFT_BEHIND)
    first = seen[0]
    assert first is not None and first.serving, seen
    self.assertEqual(seen[-1], first)  # it served until it stopped
    self.assertFalse(self.path.exists())
    with socket.socket() as probe:
      probe.settimeout(5)
      self.assertNotEqual(probe.connect_ex(("127.0.0.1", int(first.address.rpartition(":")[2]))), 0)

  def test_a_switch_turned_off_and_on_again_doesnt_stop_it(self):
    looks = 4 * cacticonfigd.LEFT_BEHIND
    _, seen = self.run_main(looks=looks, switch=lambda look: look % cacticonfigd.LEFT_BEHIND == 0)  # off for all but every third check
    self.assertEqual(len(seen), looks)  # it ran until the manager stopped it
    last = seen[-1]
    assert last is not None and last.serving, seen

  def test_its_sign_in_page_points_to_the_screen(self):
    self.run_main()
    self.assertEqual(self.service.call_args.args[0].token_place, server.ON_SCREEN)

  def test_without_wifi_it_waits(self):
    out, seen = self.run_main(address=None)
    self.assertEqual(seen, [Status(status.WAITING)] * 2)
    assert "waiting for a Wi-Fi address" in out
    self.assertFalse(self.path.exists())

  def test_the_managers_other_way_to_stop_it(self):
    self.run_main()
    handler = signal.getsignal(signal.SIGTERM)
    assert callable(handler)
    with self.assertRaises(KeyboardInterrupt):
      handler(signal.SIGTERM, None)

  def test_it_runs_only_while_the_switch_is_on(self):
    params = Params()
    process = process_config.managed_processes["cacticonfigd"]
    assert isinstance(process, PythonProcess)
    self.assertEqual(process.module, "openpilot.sunnypilot.cacticonfig.cacticonfigd")
    for started in (False, True):
      self.assertFalse(process.should_run(started, params, None))
    params.put_bool(SWITCH, True, block=True)
    for started in (False, True):  # parked or driving
      self.assertTrue(process.should_run(started, params, None))
    params.put_bool(SWITCH, False, block=True)
    self.assertFalse(process.should_run(False, params, None))


class TestTheSwitch(ServerTestCase):
  def test_it_is_off_again_at_every_start_and_kept_to_the_device(self):
    self.assertEqual(sorted(settings._flags()[SWITCH]), ["cleared when the manager starts", "not logged"])
    self.assertIsNone(self.params.get_default_value(SWITCH))  # off unless turned on

  def test_sunnylink_neither_sees_nor_turns_it(self):
    assert SWITCH in sunnylinkd.HIDDEN_PARAMS
    assert SWITCH in sunnylinkd.BLOCKED_PARAMS
    for on in (False, True):
      self.params.put_bool(SWITCH, on, block=True)
      for telemetry in (True, False):
        self.params.put_bool("SunnylinkTelemetryEnabled", telemetry, block=True)
        self.assertNotIn(SWITCH, sunnylinkd.getParamsAllKeys())
        self.assertNotIn(SWITCH, sunnylinkd.getParams([SWITCH]))
        sunnylinkd.saveParams({SWITCH: base64.b64encode(b"0" if on else b"1").decode()})
        self.assertEqual(self.params.get_bool(SWITCH), on)

  def test_the_page_shows_it_and_doesnt_turn_it(self):
    self.offroad()
    session = self.sign_in()
    path = f"/api/settings/{SWITCH}"
    for on in (False, True):
      self.params.put_bool(SWITCH, on, block=True)
      shown = self.get(path, session=session).json
      self.assertEqual((shown["editable"], shown["reasons"]), (False, ["this switch is on the device's screen only"]))
      for change in ({"text": "0" if on else "1"}, {"remove": True}, {"value": not on}):
        answer = self.post(path, change, session=session)
        assert answer.status in (404, 409), change
        self.assertEqual(self.params.get_bool(SWITCH), on)


class TestWhereTheTokenIs(ServerTestCase):
  def test_started_over_ssh_it_is_on_the_terminal(self):
    assert "Type the token shown on the terminal that started CactiConfig." in self.get("/login").text
    wrong = self.get("/?token=WRONGONE").text
    assert "That isn't the token. It is on the terminal that started CactiConfig." in wrong, wrong

  def test_started_from_the_screen_it_is_on_the_screen(self):
    self.site.token_place = server.ON_SCREEN
    page = self.get("/login").text
    assert "Type the token shown on the device's screen, in Device settings under CactiConfig link." in page, page
    wrong = self.get("/?token=WRONGONE").text
    assert "That isn't the token. It is on the device's screen, in Device settings under CactiConfig link." in wrong, wrong
    self.assertNotIn("terminal", page + wrong)
    self.assertNotIn("<!--", page + wrong)
