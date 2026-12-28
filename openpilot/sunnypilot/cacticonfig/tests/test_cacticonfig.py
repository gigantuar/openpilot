"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import contextlib
import datetime
import io
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest
from http.cookies import SimpleCookie
from unittest import mock

from openpilot.cereal import messaging
from opendbc.car.structs import car
from openpilot.common.basedir import BASEDIR
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot import data_controls
from openpilot.sunnypilot.cacticonfig import __main__ as launcher
from openpilot.sunnypilot.cacticonfig import access, device, models, network, server, settings
from openpilot.sunnypilot.cacticonfig.live import STALE, Live
from openpilot.sunnypilot.cacticonfig.tests.server_case import TOKEN, ServerTestCase

DONGLE = "0123456789abcdef"


class TestAccess(unittest.TestCase):
  def setUp(self):
    self.now = 1000.
    self.access = access.Access(TOKEN, clock=lambda: self.now)

  def test_a_new_token_is_short_and_easy_to_read(self):
    tokens = {access.new_token() for _ in range(50)}
    self.assertEqual(len(tokens), 50)
    for token in tokens:
      self.assertEqual(len(token), access.TOKEN_LENGTH)
      self.assertTrue(set(token) <= set(access.ALPHABET))
    self.assertFalse(set("0O1I") & set(access.ALPHABET))
    self.assertEqual(access.show(TOKEN), "ABCD-EFGH")

  def test_the_token_is_accepted_however_it_is_typed(self):
    for typed in (TOKEN, "abcdefgh", "ABCD-EFGH", " abcd efgh "):
      self.assertIsNotNone(self.access.sign_in(typed), typed)

  def test_only_the_session_it_gave_counts(self):
    session = self.access.sign_in(TOKEN)
    assert session is not None
    self.assertNotIn(TOKEN, session)
    self.assertTrue(self.access.signed_in(session))
    for other in (None, "", TOKEN, session[:-1], access.Access(TOKEN).sign_in(TOKEN)):
      self.assertFalse(self.access.signed_in(other), other)

  def test_a_wrong_token_gives_nothing(self):
    for typed in ("", "ABCDEFGX", "ABCDEFG", "ABCDEFGHH"):
      self.assertIsNone(self.access.sign_in(typed), typed)

  def test_after_too_many_wrong_tokens_even_the_right_one_waits(self):
    for _ in range(access.MAX_FAILURES):
      self.assertIsNone(self.access.sign_in("WRONG"))
    with self.assertRaises(access.TooManyAttempts):
      self.access.sign_in(TOKEN)
    self.now += access.WINDOW - 1
    with self.assertRaises(access.TooManyAttempts):
      self.access.sign_in(TOKEN)
    self.now += 1
    self.assertIsNotNone(self.access.sign_in(TOKEN))

  def test_wrong_tokens_spread_out_are_not_held(self):
    for _ in range(3 * access.MAX_FAILURES):
      self.assertIsNone(self.access.sign_in("WRONG"))
      self.now += access.WINDOW / (access.MAX_FAILURES - 1)
    self.assertIsNotNone(self.access.sign_in(TOKEN))


class TestSignIn(ServerTestCase):
  def test_nothing_of_the_device_without_signing_in(self):
    self.params.put("DongleId", DONGLE, block=True)
    for path in ("/api/overview", "/api/settings", "/api/settings/DongleId", "/api/nothing", "/nothing"):
      for session in (None, "", "guess", TOKEN):
        answer = self.get(path, session=session)
        self.assertEqual(answer.status, 401, path)
        self.assertNotIn(DONGLE, answer.text)
    answer = self.get("/")
    self.assertEqual((answer.status, answer.headers["Location"]), (303, "/login"))
    self.assertEqual(self.request("POST", "/api/settings/DongleId", body="x").status, 401)

  def test_the_link_signs_in_and_leaves_the_token_out_of_the_address(self):
    answer = self.get("/?token=abcd-efgh")
    self.assertEqual((answer.status, answer.headers["Location"]), (303, "/"))
    cookie = answer.headers["Set-Cookie"]
    assert "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie
    self.assertNotIn(TOKEN, cookie)
    session = SimpleCookie(cookie)[server.COOKIE].value
    self.assertEqual(self.get("/api/overview", session=session).status, 200)
    page = self.get("/", session=session)
    self.assertEqual(page.status, 200)
    assert "/static/app.js" in page.text
    self.assertTrue(any("signed in" in note for note in self.notes))

  def test_the_form_signs_in(self):
    assert 'action="/login"' in self.get("/login").text
    answer = self.request("POST", "/login", body="token=abcd-efgh", origin=f"http://{self.site.address}")
    self.assertEqual((answer.status, answer.headers["Location"]), (303, "/"))
    session = SimpleCookie(answer.headers["Set-Cookie"])[server.COOKIE].value
    self.assertEqual(self.get("/api/settings", session=session).status, 200)

  def test_a_wrong_token_is_told_so_and_gets_no_session(self):
    for answer in (self.get("/?token=WRONGONE"), self.get("/login?token=WRONGONE"), self.request("POST", "/login", body="token=WRONGONE"),
                   self.request("POST", "/login", body="")):
      self.assertEqual(answer.status, 401)
      self.assertNotIn("Set-Cookie", answer.headers)
      assert "isn't the token" in answer.text
    self.assertTrue(any("wrong token" in note for note in self.notes))

  def test_too_many_wrong_tokens_hold_sign_in(self):
    for _ in range(access.MAX_FAILURES):
      self.assertEqual(self.get("/?token=WRONGONE").status, 401)
    for answer in (self.get(f"/?token={TOKEN}"), self.request("POST", "/login", body=f"token={TOKEN}")):
      self.assertEqual(answer.status, 429)
      self.assertNotIn("Set-Cookie", answer.headers)
      assert "Too many" in answer.text

  def test_renewing_ends_every_session(self):
    session = self.sign_in()
    self.assertEqual(self.get("/api/overview", session=session).status, 200)
    self.site.access.renew()
    self.assertEqual(self.get("/api/overview", session=session).status, 401)
    self.assertEqual(self.get("/api/overview", session=self.sign_in()).status, 200)  # the token is the same

  def test_a_session_from_another_run_is_refused(self):
    other = access.Access(TOKEN).sign_in(TOKEN)
    self.assertEqual(self.get("/api/overview", session=other).status, 401)


class TestRequests(ServerTestCase):
  def test_only_requests_to_its_own_address_are_answered(self):
    session = self.sign_in()
    for host in ("device.example", f"device.example:{self.port}", f"localhost:{self.port}", "127.0.0.1", ""):
      for path in ("/", "/login", "/api/overview", "/static/app.js", f"/?token={TOKEN}"):
        answer = self.get(path, session=session, host=host)
        self.assertEqual(answer.status, 421, (host, path))
        self.assertNotIn("Set-Cookie", answer.headers)
    self.assertEqual(self.request("POST", "/login", body=f"token={TOKEN}", host="device.example").status, 421)

  def test_requests_other_sites_make_a_browser_send_are_refused(self):
    session = self.sign_in()
    for origin in ("http://device.example", f"https://{self.site.address}", "http://127.0.0.1", "null"):
      answer = self.request("POST", "/login", body=f"token={TOKEN}", origin=origin)
      self.assertEqual(answer.status, 403, origin)
      self.assertNotIn("Set-Cookie", answer.headers)
      self.assertEqual(self.get("/api/overview", session=session, origin=origin).status, 403, origin)
    self.assertEqual(self.get("/api/overview", session=session, origin=f"http://{self.site.address}").status, 200)

  def test_every_answer_carries_the_browser_rules(self):
    session = self.sign_in()
    answers = [self.get("/", session=session), self.get("/login"), self.get("/api/overview", session=session), self.get("/api/overview"),
               self.get("/static/app.js"), self.get("/static/nothing"), self.get("/", host="device.example"), self.get(f"/?token={TOKEN}")]
    for answer in answers:
      for name, value in server.HEADERS.items():
        self.assertEqual(answer.headers[name], value, (answer.status, name))
    assert "default-src 'self'" in server.HEADERS["Content-Security-Policy"]
    # no page's address goes to another site, and the sign-in form is sent with the page's own origin
    self.assertEqual(server.HEADERS["Referrer-Policy"], "same-origin")

  def test_only_the_pages_own_files_are_served(self):
    self.assertEqual({"index.html", "login.html", "app.js", "theme.js", "style.css", "logo.png"}, self.server.files)
    for name, kind in (("app.js", "text/javascript"), ("theme.js", "text/javascript"), ("style.css", "text/css"), ("logo.png", "image/png"),
                       ("login.html", "text/html")):
      answer = self.get(f"/static/{name}")
      self.assertEqual(answer.status, 200, name)
      self.assertTrue(answer.headers["Content-Type"].startswith(kind), name)
      self.assertEqual(answer.body, (server.WEB / name).read_bytes())
    for name in ("", "nothing.js", "../server.py", "..%2fserver.py", "%2e%2e/server.py", "app.js/", "/app.js", "../web/app.js", "app.js%00"):
      self.assertEqual(self.get(f"/static/{name}").status, 404, name)

  def test_the_page_fetches_nothing_from_elsewhere(self):
    for name in sorted(self.server.files - {"logo.png"}):
      text = (server.WEB / name).read_text(encoding="utf-8")
      self.assertEqual(re.findall(r"""(?:https?:)?//[^\s"'<>)]+""", text), [], name)

  def test_a_body_too_large_is_refused_unread(self):
    answer = self.request("POST", "/login", length=server.BODY_LIMIT + 1)
    self.assertEqual(answer.status, 413)
    answer = self.request("POST", "/login", length=-1)
    self.assertEqual(answer.status, 413)

  def test_unknown_paths(self):
    session = self.sign_in()
    for path in ("/api/", "/api/nothing", "/api/settings/NoSuchSetting", "/api/settings/", "/api/settings/DongleId/more", "/nothing"):
      self.assertEqual(self.get(path, session=session).status, 404, path)
    for path in ("/api/nothing", "/api/overview", "/api/files/nothing", "/static/app.js", "/"):
      self.assertEqual(self.post(path, {"value": 1}, session=session).status, 404, path)

  def test_a_browser_that_went_away_is_nothing_to_report(self):
    said = io.StringIO()
    for error in (BrokenPipeError(), ConnectionResetError(), TimeoutError(), ValueError("broken")):
      self.assertEqual(said.getvalue(), "")
      with contextlib.redirect_stderr(said):
        try:
          raise error
        except (OSError, ValueError):
          self.server.handle_error(None, ("127.0.0.1", 1))
    assert "ValueError: broken" in said.getvalue()  # anything else still is

  def test_hidden_parts_of_the_page_stay_hidden(self):
    assert "[hidden] { display: none !important; }" in (server.WEB / "style.css").read_text()  # whatever else styles them

  def test_the_color_scheme_is_set_before_either_page_is_drawn(self):
    for name in ("index.html", "login.html"):
      page = (server.WEB / name).read_text()
      head = page[:page.index("</head>")]
      assert '<script src="/static/theme.js"></script>' in head, name  # not deferred, so it runs before the body is drawn

  def test_light_picked_on_the_page_is_the_systems_light(self):
    css = (server.WEB / "style.css").read_text()
    systems = re.findall(r':root:not\(\[data-scheme="dark"\]\) \{([^}]*)\}', css)
    picked = re.findall(r':root\[data-scheme="light"\] \{([^}]*)\}', css)
    self.assertEqual(len(systems), 2)  # the colors, and those for more contrast
    self.assertEqual([block.split() for block in systems], [block.split() for block in picked])

  def test_an_address_that_cant_be_read_is_refused(self):
    session = self.sign_in()
    for method in ("GET", "POST"):
      answer = self.request(method, "http://[", session=session, body="{}")
      self.assertEqual((answer.status, answer.json), (400, {"error": "that isn't an address of this server"}))
    self.assertEqual(self.notes[1:], [])  # nothing but the sign-in on the terminal

  def test_only_what_can_be_printed_reaches_the_terminal(self):
    self.site.note("an escape \x1b[2J, a bell \x07 and a return \r\nthe next line, with an é")
    assert self.notes[-1].endswith("  an escape \\x1b[2J, a bell \\x07 and a return \\r\nthe next line, with an é")

  def test_an_error_while_answering_is_reported_not_fatal(self):
    session = self.sign_in()
    with mock.patch.object(device, "overview", side_effect=RuntimeError("broken")):
      answer = self.get("/api/overview", session=session)
    self.assertEqual((answer.status, answer.json), (500, {"error": "RuntimeError: broken"}))
    self.assertTrue(any("broken" in note for note in self.notes))
    self.assertEqual(self.get("/api/overview", session=session).status, 200)


class TestSettings(ServerTestCase):
  def test_every_setting_is_listed_once_with_its_flags(self):
    known = sorted(key.decode() for key in self.params.all_keys())
    listed = self.get("/api/settings", session=self.sign_in()).json["settings"]
    self.assertEqual([s["key"] for s in listed], known)
    names = set(settings.FLAGS.values())
    for s in listed:
      self.assertTrue(s["flags"], s["key"])
      self.assertTrue(set(s["flags"]) <= names, s["key"])
    by_key = {s["key"]: s for s in listed}
    self.assertEqual(by_key["OwnTracksEnabled"]["flags"], ["persistent", "backed up"])
    self.assertEqual(by_key["IsOffroad"]["flags"], ["cleared when the manager starts"])
    self.assertEqual((by_key["IsOffroad"]["type"], by_key["RouteCount"]["type"], by_key["CarParams"]["type"]), ("bool", "int", "bytes"))

  def test_values_are_shown_as_stored(self):
    self.params.put_bool("OwnTracksEnabled", True, block=True)
    self.params.put("GitBranch", "a-branch", block=True)
    self.params.put("OsmLocationName", "x" * 200, block=True)
    by_key = {s["key"]: s for s in self.get("/api/settings", session=self.sign_in()).json["settings"]}
    fields = ("set", "size", "preview", "default")
    self.assertEqual([by_key["OwnTracksEnabled"][k] for k in fields], [True, 1, "1", "0"])
    self.assertEqual(by_key["GitBranch"]["preview"], "a-branch")
    self.assertEqual(len(by_key["OsmLocationName"]["preview"]), settings.PREVIEW_LENGTH)
    self.assertEqual([by_key["RouteCount"][k] for k in fields], [False, 0, "", "0"])
    self.assertIsNone(by_key["GitCommit"]["default"])

  def test_settings_on_the_devices_pages_carry_their_title(self):
    by_key = {s["key"]: s for s in self.get("/api/settings", session=self.sign_in()).json["settings"]}
    self.assertEqual(by_key["Mads"]["page"], "Steering")
    assert "MADS" in by_key["Mads"]["title"]
    self.assertEqual((by_key["GitBranch"]["page"], by_key["GitBranch"]["title"]), ("", ""))
    self.assertGreater(sum(1 for s in by_key.values() if s["page"]), 50)

  def test_a_sensitive_value_is_left_out_of_the_list(self):
    self.params.put("AccessToken", "a-secret-value", block=True)
    session = self.sign_in()
    listing = self.get("/api/settings", session=session)
    self.assertNotIn("a-secret-value", listing.text)
    entry = next(s for s in listing.json["settings"] if s["key"] == "AccessToken")
    self.assertEqual((entry["sensitive"], entry["set"], entry["preview"]), (True, True, ""))
    one = self.get("/api/settings/AccessToken", session=session)
    self.assertEqual((one.json["value"], one.json["hidden"], one.json["size"]), ("", True, 14))  # and comes only when asked for
    self.assertNotIn("a-secret-value", one.text)
    self.assertEqual(len(self.notes), 1)  # the sign-in
    asked = self.get("/api/settings/AccessToken?reveal", session=session).json
    self.assertEqual((asked["value"], asked["hidden"]), ("a-secret-value", False))
    assert self.notes[-1].endswith("127.0.0.1  AccessToken: value shown")
    plain = self.get("/api/settings/DongleId?reveal", session=session).json  # nothing to note for a value that isn't one
    self.assertEqual((plain["hidden"], len(self.notes)), (False, 2))
    self.assertEqual(self.get("/api/settings/AccessToken?reveal").status, 401)
    self.assertEqual([key for key in ("AccessToken", "SecOCKey", "AssistNowToken", "GithubSshKeys", "DongleId") if settings.sensitive(key)],
                     ["AccessToken", "SecOCKey", "AssistNowToken"])

  def test_one_setting_in_full(self):
    session = self.sign_in()
    self.params.put("OsmLocationName", "x" * 200, block=True)
    self.params.put("ModelManager_ModelsCache", {"bundles": [{"ref": "a"}]}, block=True)
    self.params.put("LastGPSPosition", b'{"latitude": 1.5}', block=True)
    self.params.put("LocationFilterInitialState", bytes(range(256)) * 10, block=True)
    self.params.put("CarParamsPersistent", car.CarParams.new_message(carFingerprint="A_CAR", brand="make").to_bytes(), block=True)
    self.params.put("CarParamsCache", b"\xff\xfenot a message", block=True)

    def detail(key):
      return self.get(f"/api/settings/{key}", session=session).json

    self.assertEqual((detail("OsmLocationName")["value"], detail("OsmLocationName")["form"]), ("x" * 200, "text"))
    cache = detail("ModelManager_ModelsCache")
    self.assertEqual((json.loads(cache["value"]), cache["form"]), ({"bundles": [{"ref": "a"}]}, "json"))
    assert "\n" in cache["value"]
    self.assertEqual((detail("LastGPSPosition")["value"], detail("LastGPSPosition")["form"]), ('{"latitude": 1.5}', "text"))
    binary = detail("LocationFilterInitialState")
    self.assertEqual((binary["form"], binary["cut"], binary["size"]), ("hex", True, 2560))
    self.assertEqual(bytes.fromhex(binary["value"]), (bytes(range(256)) * 10)[:settings.HEX_LIMIT])
    message = detail("CarParamsPersistent")
    self.assertEqual((message["form"], json.loads(message["value"])["carFingerprint"]), ("message", "A_CAR"))
    self.assertEqual(detail("CarParamsCache")["form"], "hex")
    unset = detail("GitCommit")
    self.assertEqual((unset["set"], unset["value"], unset["default"]), (False, "", None))

  def test_a_list_that_cant_be_read_is_read_again(self):
    settings._schema.cache_clear()
    self.addCleanup(settings._schema.cache_clear)
    with mock.patch("openpilot.sunnypilot.sunnylink.tools.generate_settings_schema.generate_schema", side_effect=OSError("unreadable")):
      self.assertEqual(settings.schema(), {})
    assert settings.schema()["panels"]

  def test_the_flags_come_from_the_builds_own_list(self):
    self.assertEqual(set(settings._flags()), {key.decode() for key in self.params.all_keys()})
    with mock.patch.object(settings, "KEYS_FILE", settings.KEYS_FILE.with_name("no-such-file")):
      settings._flags.cache_clear()
      self.addCleanup(settings._flags.cache_clear)
      self.assertEqual(settings._flags(), {})
      self.assertEqual(settings.detail(self.params, "Mads")["flags"], [])


class TestStatus(ServerTestCase):
  def rows(self, title: str) -> dict[str, tuple[str, str]]:
    overview = device.overview(self.params, self.live, self.site.address)
    section = next(s for s in overview["sections"] if s["title"] == title)
    return {r["label"]: (r["value"], r["tone"]) for r in section["rows"]}

  def test_the_page_gets_every_part(self):
    overview = self.get("/api/overview", session=self.sign_in()).json
    self.assertEqual([s["title"] for s in overview["sections"]], ["Software", "Device", "Network", "Car", "Services"])
    self.assertEqual(overview["state"], {"offroad": True, "known": False, "always_offroad": False, "engaged": False})
    self.assertEqual((overview["alerts"], overview["processes"]), ([], None))
    self.assertEqual(self.rows("Network")["Address"], (self.site.address, ""))

  def test_parked_or_driving(self):
    def now(**changed):
      self.assertEqual(device.state(self.params, self.live), {"offroad": False, "known": True, "always_offroad": False, "engaged": False} | changed)

    now(offroad=True, known=False)  # openpilot isn't running, so nothing is driving
    self.live.put("managerState", {"processes": []})
    now(known=False, engaged=True)  # it is running and hasn't reported yet, so it counts as driving
    self.offroad()
    now(offroad=True)
    self.params.put_bool("OffroadMode", True, block=True)
    now(offroad=True, always_offroad=True)
    self.params.remove("OffroadMode")
    self.params.put_bool("IsOffroad", False, block=True)
    now(engaged=True)  # driving with no report from openpilot counts as engaged
    self.onroad()
    now()
    self.onroad(engaged=True)
    now(engaged=True)
    self.onroad(steering=True)  # steering alone counts, as on the device's own menus
    now(engaged=True)
    self.offroad()
    now(offroad=True)  # parked, so what was last heard no longer matters

  def test_the_build(self):
    self.assertEqual(self.rows("Software")["Commit"], ("", ""))
    self.params.put("Version", "1.2.3", block=True)
    self.params.put("GitBranch", "a-branch", block=True)
    self.params.put("GitCommit", "0123456789abcdef0123456789abcdef01234567", block=True)
    self.params.put("GitCommitDate", "'1765400000 2026-12-10 20:00:00 +0000'", block=True)
    self.params.put("UpdaterState", "idle", block=True)
    self.params.put("UpdaterLastFetchTime", datetime.datetime(2026, 12, 11, 14, 5), block=True)
    rows = self.rows("Software")
    self.assertEqual((rows["Version"][0], rows["Branch"][0], rows["Commit"][0]), ("1.2.3", "a-branch", "0123456789 (2026-12-10 20:00)"))
    self.assertEqual((rows["Update"], rows["Last check"][0]), (("idle", ""), "2026-12-11 14:05 UTC"))
    self.assertNotIn("Update failed", rows)
    self.assertNotIn("Update branch", rows)

  def test_an_update_waiting_or_failing_stands_out(self):
    self.params.put("GitBranch", "a-branch", block=True)
    self.params.put_bool("UpdateAvailable", True, block=True)
    self.params.put("UpdaterNewDescription", "1.2.4 / a-branch", block=True)
    self.params.put("UpdaterTargetBranch", "another", block=True)
    self.params.put("UpdateFailedCount", 3, block=True)
    self.params.put("LastUpdateException", "Traceback\n  somewhere\nError: no space left", block=True)
    self.params.put_bool("DisableUpdates", True, block=True)
    rows = self.rows("Software")
    self.assertEqual(rows["Update"], ("ready to install: 1.2.4 / a-branch", "warn"))
    self.assertEqual(rows["Update branch"][0], "another")
    self.assertEqual(rows["Update failed"], ("3 times: Error: no space left", "bad"))
    self.assertEqual(rows["Updates"], ("switched off", "warn"))

  def test_services_are_shown_as_they_take_effect(self):
    rows = self.rows("Services")  # as installed, everything upstream has on is on
    self.assertEqual([rows[name][0] for name in ("comma connect", "Firehose", "sunnylink telemetry", "OwnTracks", "rsync backup", "SSH")],
                     ["on", "on", "on", "off", "off", "off"])
    self.params.put_bool(data_controls.CONNECT, False, block=True)  # firehose needs comma connect
    self.params.put_bool(data_controls.SUNNYLINK, False, block=True)  # telemetry needs sunnylink
    self.params.put_bool("OwnTracksEnabled", True, block=True)
    self.params.put("OwnTracksStatus", "connected", block=True)
    self.params.put("RsyncBackupStatus", "left from before", block=True)
    self.params.put("DongleId", DONGLE, block=True)
    rows = self.rows("Services")
    self.assertEqual([rows[name][0] for name in ("comma connect", "Firehose", "sunnylink", "sunnylink telemetry")], ["off", "off", "off", "off"])
    self.assertEqual((rows["OwnTracks"][0], rows["rsync backup"][0], rows["Dongle ID"][0]), ("on: connected", "off", DONGLE))

  def test_the_car(self):
    self.assertEqual(self.rows("Car"), {"Car": ("none seen yet", "")})
    self.params.put("CarParamsPersistent", car.CarParams.new_message(carFingerprint="A_CAR", brand="make", carVin="VIN0123456789").to_bytes(), block=True)
    self.assertEqual({label: value for label, (value, _) in self.rows("Car").items()},
                     {"Car": "A_CAR", "Make": "make", "VIN": "VIN0123456789", "Longitudinal control": "the car's own cruise"})
    self.params.put("CarParamsPersistent", car.CarParams.new_message(carFingerprint="A_CAR", carVin="0" * 17).to_bytes(), block=True)
    self.assertEqual(self.rows("Car")["VIN"][0], "not read from the car")
    self.params.put("CarParamsPersistent", b"\xff\xfenot a message", block=True)
    self.assertEqual(self.rows("Car"), {"Car": ("saved, but it can't be read", "warn")})

  def test_parked_alerts_read_as_on_the_device(self):
    self.params.put("Offroad_ConnectivityNeededPrompt", {"text": "Connect within %1.", "severity": 0, "extra": "3 days"}, block=True)
    self.params.put("Offroad_UpdateFailed", {"text": "Update failed.", "severity": 1, "extra": ""}, block=True)
    self.assertEqual(device.alerts(self.params), [
      {"key": "Offroad_ConnectivityNeededPrompt", "text": "Connect within 3 days.", "severity": 0},
      {"key": "Offroad_UpdateFailed", "text": "Update failed.", "severity": 1},
    ])

  def test_live_readings(self):
    self.assertNotIn("Temperature", self.rows("Device"))
    self.assertIsNone(device.processes(self.live))
    self.live.put("deviceState", {"thermalStatus": "ok", "maxTempC": 51.4, "cpuUsagePercent": [10, 20], "memoryUsagePercent": 37, "powerDrawW": 4.26,
                                  "networkType": "wifi", "networkStrength": "good", "networkMetered": False})
    self.live.put("managerState", {"processes": [{"name": "ui", "pid": 7, "running": True, "shouldBeRunning": True, "exitCode": 0},
                                                 {"name": "camerad", "pid": 0, "running": False, "shouldBeRunning": True, "exitCode": 1}]})
    rows = self.rows("Device")
    self.assertEqual((rows["Temperature"], rows["Processor"][0], rows["Memory"][0], rows["Power"][0]), (("51 °C (ok)", ""), "15 %", "37 %", "4.3 W"))
    self.assertEqual((self.rows("Network")["Connection"][0], self.rows("Network")["Metered"][0]), ("wifi, good", "no"))
    self.assertEqual(device.processes(self.live), [{"name": "camerad", "running": False, "wanted": True, "pid": 0, "exit": 1},
                                                   {"name": "ui", "running": True, "wanted": True, "pid": 7, "exit": 0}])
    self.live.put("deviceState", {"thermalStatus": "overheated", "maxTempC": 97., "powerDrawW": 0., "somPowerDrawW": 2.04})
    rows = self.rows("Device")
    self.assertEqual((rows["Temperature"], rows["Power"][0]), (("97 °C (overheated)", "bad"), "2.0 W (processor module)"))
    self.live.put("deviceState", {"thermalStatus": "ok", "maxTempC": 40., "powerDrawW": 0., "somPowerDrawW": 0.})
    self.assertNotIn("Power", self.rows("Device"))  # a device that doesn't measure it

  def test_an_old_reading_no_longer_counts(self):
    self.live.put("managerState", {"processes": []}, time.monotonic() - STALE - 1)
    self.assertIsNone(device.processes(self.live))


class TestLive(OpenpilotTestCase):
  def test_the_devices_messages_arrive(self):
    live = Live()
    live.start()
    self.addCleanup(live.stop)
    pm = messaging.PubMaster(["managerState"])
    deadline = time.monotonic() + 10
    while live.get("managerState") is None and time.monotonic() < deadline:
      msg = messaging.new_message("managerState")
      msg.managerState.init("processes", 1)
      msg.managerState.processes[0].name = "ui"
      pm.send("managerState", msg)
      time.sleep(0.05)
    self.assertEqual([p["name"] for p in (live.get("managerState") or {}).get("processes", [])], ["ui"])
    self.assertIsNone(live.get("deviceState"))

  def test_of_the_model_manager_only_the_download_is_kept(self):
    live = Live()
    live.start()
    self.addCleanup(live.stop)
    pm = messaging.PubMaster(["modelManagerSP"])
    deadline = time.monotonic() + 10
    while live.get("modelManagerSP") is None and time.monotonic() < deadline:
      msg = messaging.new_message("modelManagerSP")
      msg.modelManagerSP.init("availableBundles", 3)  # the whole list of models, every second
      bundle = msg.modelManagerSP.selectedBundle
      bundle.displayName, bundle.status = "Newest", "downloading"
      progress = bundle.init("models", 2)[0].artifact.downloadProgress
      progress.status, progress.progress, progress.speed = "downloading", 40., 2e6
      pm.send("modelManagerSP", msg)
      time.sleep(0.05)
    self.assertEqual(list(live.get("modelManagerSP") or {}), ["selectedBundle"])
    self.assertEqual(models._download(live), {"name": "Newest", "state": "downloading", "percent": 20., "speed": 2e6})

  def test_whether_the_car_is_on_and_how_a_backup_goes(self):
    live = Live()
    live.start()
    self.addCleanup(live.stop)
    pm = messaging.PubMaster(["pandaStates", "backupManagerSP"])
    deadline = time.monotonic() + 10
    while (live.get("pandaStates") is None or live.get("backupManagerSP") is None) and time.monotonic() < deadline:
      msg = messaging.new_message("pandaStates", 2)
      msg.pandaStates[1].ignitionCan = True
      pm.send("pandaStates", msg)
      msg = messaging.new_message("backupManagerSP")
      msg.backupManagerSP.backupStatus, msg.backupManagerSP.backupProgress, msg.backupManagerSP.lastError = "inProgress", 40., "none"
      msg.backupManagerSP.init("backupHistory", 3)
      pm.send("backupManagerSP", msg)
      time.sleep(0.05)
    self.assertEqual(live.get("pandaStates"), {"ignition": True})
    self.assertEqual(live.get("backupManagerSP"),
                     {"backupStatus": "inProgress", "restoreStatus": "idle", "backupProgress": 40., "restoreProgress": 0., "lastError": "none"})


class TestLauncher(OpenpilotTestCase):
  def run_main(self, *args: str, address: str | None = "127.0.0.1") -> tuple[int, str, str]:
    for signum in (signal.SIGTERM, signal.SIGHUP):
      self.addCleanup(signal.signal, signum, signal.getsignal(signum))
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(sys, "argv", ["cacticonfig", *args]), mock.patch.object(launcher, "interface_address", return_value=address), \
         mock.patch.object(launcher.Server, "serve_forever", side_effect=KeyboardInterrupt), mock.patch.object(launcher.Live, "start"), \
         contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
      return launcher.main(), out.getvalue(), err.getvalue()

  def test_it_says_where_to_open_it_and_the_token(self):
    code, out, _ = self.run_main("--port", "0")
    self.assertEqual(code, 0)
    link = re.search(r"http://127\.0\.0\.1:(\d+)/\?token=([A-Z2-9]{4}-[A-Z2-9]{4})\n", out)
    assert link is not None, out
    self.assertNotEqual(link[1], "0")
    assert f"Token:  {link[2]}\n" in out
    assert "Ctrl-C stops it." in out
    self.assertNotIn(link[2], self.run_main("--port", "0")[1])  # a new one each run

  def test_it_serves_on_the_wifi_address_unless_told_another(self):
    assert "http://127.0.0.1:" in self.run_main("--port", "0")[1]
    assert "http://localhost:" in self.run_main("--port", "0", "--host", "localhost", address="127.0.0.1")[1]
    assert "http://localhost:" in self.run_main("--port", "0", "--host", "localhost", address=None)[1]

  def test_without_wifi_it_says_so(self):
    code, out, err = self.run_main(address=None)
    self.assertEqual((code, out), (1, ""))
    assert "No Wi-Fi address" in err

  def test_a_port_in_use_is_reported(self):
    with socket.socket() as taken:
      taken.bind(("127.0.0.1", 0))
      taken.listen()
      code, out, err = self.run_main("--port", str(taken.getsockname()[1]))
    self.assertEqual((code, out), (1, ""))
    assert "already running" in err

  def test_the_end_of_the_session_stops_it(self):
    self.run_main("--port", "0")
    for signum in (signal.SIGTERM, signal.SIGHUP):
      handler = signal.getsignal(signum)
      assert callable(handler)
      with self.assertRaises(KeyboardInterrupt):
        handler(signum, None)

  def test_it_stops_when_nobody_reads_what_it_prints(self):
    read, write = os.pipe()
    self.addCleanup(os.close, write)
    stopped = threading.Event()
    threading.Thread(target=launcher._watch, args=(write, stopped.set, 0.01), daemon=True).start()
    self.assertFalse(stopped.wait(0.2))  # an SSH session without a terminal, while it lasts
    os.close(read)
    self.assertTrue(stopped.wait(5))  # and once it has ended
    with open(os.devnull, "w") as nowhere:
      self.assertFalse(launcher._gone(nowhere.fileno()))  # output sent to a file is never gone

  def test_it_serves_on_one_address_not_on_all(self):
    for host in ("0.0.0.0", "::"):
      code, out, err = self.run_main("--port", "0", "--host", host)
      self.assertEqual((code, out), (1, ""))
      assert "every address" in err

  def test_no_interface_no_address(self):
    self.assertIsNone(network.interface_address("nosuchif0"))

  def test_the_command_starts_it(self):
    command = os.path.join(BASEDIR, "cacticonfig.sh")
    self.assertTrue(os.access(command, os.X_OK))
    done = subprocess.run([command, "--help"], capture_output=True, text=True, timeout=120)
    self.assertEqual(done.returncode, 0, done.stderr)
    assert "Wi-Fi" in done.stdout
