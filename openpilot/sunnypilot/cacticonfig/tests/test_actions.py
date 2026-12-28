"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import base64
from typing import Any
from unittest import mock

import requests

from openpilot.common.version import sunnylink_consent_version
from openpilot.sunnypilot import data_controls
from openpilot.sunnypilot.cacticonfig import actions, device, pages
from openpilot.sunnypilot.cacticonfig.tests.server_case import Answer
from openpilot.sunnypilot.cacticonfig.tests.test_changes import ChangesTestCase

KEYS = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMadeUpForTheTestOnly\nssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQMadeUpToo=\n"
DO = ("DoReboot", "DoShutdown", "DoUninstall")


class ActionsTestCase(ChangesTestCase):
  def setUp(self):
    super().setUp()
    self.live.put("managerState", {"processes": []})  # openpilot is running
    self.signals: list[str] = []
    self.updater = True

    def signal(name: str) -> bool:
      self.signals.append(name)
      return self.updater

    patch = mock.patch.object(actions, "_signal", side_effect=signal)  # no signal leaves the test
    patch.start()
    self.addCleanup(patch.stop)

  def action(self, name: str) -> dict[str, Any] | None:
    return pages.find(self.get("/api/pages", session=self.session).json, actions.PATH + name)

  def do(self, name: str, **data) -> Answer:
    return self.post(actions.PATH + name, data, session=self.session)

  def done(self, name: str, **data) -> dict[str, str]:
    answer = self.do(name, **data)
    self.assertEqual(answer.status, 200, answer.text)
    return answer.json

  def reasons(self, name: str) -> list[str]:
    item = self.action(name)
    assert item is not None, name
    self.assertEqual(item["enabled"], not item["reasons"])
    return item["reasons"]


class TestPower(ActionsTestCase):
  def test_where_the_functions_are(self):
    listed = {page["id"]: page for page in self.get("/api/pages", session=self.session).json["pages"]}

    def names(page: str) -> list[str]:
      return [item["key"] for section in listed[page]["sections"] for item in section["items"] if item["widget"] == "action"]

    self.assertEqual(names("device"), ["restart", "power_off", "reset_calibration"])
    self.assertEqual(names("software"), ["check_update", "update_branch", "uninstall"])
    self.assertEqual(names("developer"), ["ssh_keys", "remove_ssh_keys"])
    self.assertEqual(names("sharing"), ["pair_connect", "pair_sunnylink", "backup_settings", "restore_settings"])
    self.assertEqual([names(page) for page in ("steering", "models", "maps", "owntracks")], [[]] * 4)
    for page in listed.values():  # each asks before it does anything, but the ones that change nothing
      for section in page["sections"]:
        for item in section["items"]:
          if item["widget"] == "action":
            self.assertEqual(bool(item["ask"]), item["key"] not in ("check_update", "download_update", "pair_connect", "pair_sunnylink"), item["key"])

  def test_restart_and_power_off(self):
    self.assertEqual(self.done("restart"), {"done": "restart asked for"})
    self.assertEqual([self.stored(key) for key in DO], [b"1", None, None])
    self.params.remove("DoReboot")
    self.assertEqual(self.done("power_off"), {"done": "power off asked for"})
    self.assertEqual([self.stored(key) for key in DO], [None, b"1", None])
    assert self.notes[-1].endswith("power off asked for")

  def test_only_while_offroad(self):
    self.onroad()
    for name in ("restart", "power_off", "reset_calibration", "check_update", "update_branch", "uninstall", "ssh_keys", "remove_ssh_keys",
                 "backup_settings", "restore_settings"):
      assert "only while offroad" in self.reasons(name), name
      self.refused(self.do(name, value="x", typed="uninstall"), 409, "only while offroad")
    self.assertEqual([self.stored(key) for key in DO], [None] * 3)
    self.assertEqual((self.notes, self.signals), ([], []))

  def test_not_without_openpilot_to_carry_it_out(self):
    self.live.put("managerState", {}, now=0.)  # its last word is long ago
    for name in ("restart", "power_off", "uninstall"):
      self.assertEqual(self.reasons(name), [device.NOT_RUNNING])
      self.refused(self.do(name, typed="uninstall"), 409, "openpilot isn't running")
    self.assertEqual([self.stored(key) for key in DO], [None] * 3)
    self.assertEqual(self.reasons("reset_calibration"), [])  # that one is done here

  def test_no_power_off_while_the_car_is_on(self):
    self.live.put("pandaStates", {"ignition": True})
    self.assertEqual(self.reasons("power_off"), ["not while the car is on"])
    self.refused(self.do("power_off"), 409, "not while the car is on")
    self.assertIsNone(self.stored("DoShutdown"))
    self.assertEqual(self.reasons("restart"), [])
    self.live.put("pandaStates", {"ignition": False})
    self.assertEqual(self.reasons("power_off"), [])

  def test_reset_calibration(self):
    for key in actions.LEARNED:
      self.params.put(key, b"learned", block=True)
    self.params.put_bool("IsMetric", True, block=True)
    self.assertEqual(self.done("reset_calibration"), {"done": "calibration and learned steering values cleared"})
    self.assertEqual([self.stored(key) for key in actions.LEARNED], [None] * 4)
    self.assertEqual(self.stored("IsMetric"), b"1")

  def test_uninstall_takes_the_word(self):
    item = self.action("uninstall")
    assert item is not None
    self.assertEqual((item["typed"], item["danger"]), ("uninstall", True))
    for typed in (None, "", "Uninstall", "uninstal", "yes", True, ["uninstall"]):
      self.refused(self.post(actions.PATH + "uninstall", {} if typed is None else {"typed": typed}, session=self.session), 400, "type “uninstall”")
    self.assertEqual(([self.stored(key) for key in DO], self.notes), ([None] * 3, []))
    self.assertEqual(self.done("uninstall", typed=" uninstall "), {"done": "uninstall asked for"})
    self.assertEqual([self.stored(key) for key in DO], [None, None, b"1"])

  def test_what_isnt_a_function(self):
    self.assertEqual(self.do("format_everything").status, 404)
    self.assertEqual(self.do("download_update").status, 404)  # not offered until there is one to download
    self.assertEqual(self.get(actions.PATH + "restart", session=self.session).status, 404)
    self.assertEqual(self.post(actions.PATH + "restart", {}).status, 401)
    self.assertEqual(self.post("/api/settings/restart", {"value": True}, session=self.session).status, 404)
    self.assertEqual([self.stored(key) for key in DO], [None] * 3)


class TestUpdates(ActionsTestCase):
  def test_checking(self):
    item = self.action("check_update")
    assert item is not None
    self.assertEqual((item["enabled"], item["value"]), (True, ""))
    self.assertEqual(self.done("check_update"), {"done": "update check asked for"})
    self.assertEqual(self.signals, [actions.CHECK])
    self.updater = False
    self.refused(self.do("check_update"), 409, "the updater isn't running")

  def test_the_updater_one_thing_at_a_time(self):
    self.params.put("UpdaterState", "checking...", block=True)
    self.params.put("UpdaterAvailableBranches", "one,two", block=True)
    for name in ("check_update", "update_branch"):
      self.assertEqual(self.reasons(name), ["the updater is busy: checking..."])
      self.refused(self.do(name, value="two"), 409, "the updater is busy")
    self.assertEqual((self.signals, self.stored("UpdaterTargetBranch")), ([], None))
    self.assertEqual((self.action("check_update") or {})["value"], "checking...")
    self.params.put("UpdaterState", "idle", block=True)
    self.assertEqual((self.reasons("check_update"), (self.action("check_update") or {})["value"]), ([], ""))

  def test_not_with_updates_switched_off(self):
    self.params.put_bool("DisableUpdates", True, block=True)
    self.assertEqual(self.reasons("check_update"), ["needs “Disable Updates” off"])
    self.refused(self.do("check_update"), 409, "needs “Disable Updates” off")
    self.assertEqual(self.signals, [])

  def test_downloading_and_installing(self):
    self.assertIsNone(self.action("download_update"))
    self.assertIsNone(self.action("install_update"))
    self.assertEqual(self.do("install_update").status, 404)
    self.params.put_bool("UpdaterFetchAvailable", True, block=True)
    self.assertEqual((self.action("check_update") or {})["value"], "an update can be downloaded")
    self.assertEqual(self.done("download_update"), {"done": "update download asked for"})
    self.assertEqual(self.signals, [actions.DOWNLOAD])
    self.params.put_bool("UpdateAvailable", True, block=True)
    self.assertEqual((self.action("check_update") or {})["value"], "ready to install")
    self.params.put("UpdaterNewDescription", "1.2 / a-branch / abc1234 / Jan 01", block=True)
    item = self.action("install_update")
    assert item is not None
    assert "1.2 / a-branch / abc1234 / Jan 01" in item["description"] and "1.2 / a-branch" in item["ask"]
    self.assertEqual(self.done("install_update"), {"done": "restart asked for, to install the update"})
    self.assertEqual(self.stored("DoReboot"), b"1")

  def test_the_update_branch(self):
    self.assertEqual(self.reasons("update_branch"), ["the device hasn't read the list of branches yet, so check for an update first"])
    self.params.put("GitBranch", "now", block=True)
    self.params.put("UpdaterTargetBranch", "now", block=True)
    self.params.put("UpdaterAvailableBranches", "zebra,now,alpha,,now", block=True)
    item = self.action("update_branch")
    assert item is not None
    self.assertEqual((item["enabled"], item["choices"]), (True, {"options": ["now", "alpha", "zebra"], "value": "now"}))
    for value in ("elsewhere", "", None, 3, ["alpha"]):
      self.refused(self.post(actions.PATH + "update_branch", {"value": value}, session=self.session), 400, "isn't on the updater's list")
    self.assertEqual((self.stored("UpdaterTargetBranch"), self.signals), (b"now", []))
    self.assertEqual(self.done("update_branch", value="alpha"), {"done": "update branch: now → alpha"})
    self.assertEqual((self.stored("UpdaterTargetBranch"), self.signals), (b"alpha", [actions.CHECK]))  # and the updater looks there at once
    self.updater = False
    assert self.done("update_branch", value="zebra")["done"].endswith("(the updater isn't running, and it reads this when it starts)")
    self.assertEqual(self.stored("UpdaterTargetBranch"), b"zebra")


class TestSshKeys(ActionsTestCase):
  def setUp(self):
    super().setUp()
    self.asked: list[str] = []
    self.github: Any = (200, KEYS)

    def fetch(url: str, timeout: float):
      self.asked.append(url)
      if isinstance(self.github, Exception):
        raise self.github
      return mock.Mock(status_code=self.github[0], text=self.github[1])

    patch = mock.patch.object(actions.requests, "get", side_effect=fetch)
    patch.start()
    self.addCleanup(patch.stop)
    self.params.put("GithubUsername", "before", block=True)
    self.params.put("GithubSshKeys", "ssh-ed25519 AAAAbefore", block=True)

  def kept(self) -> None:
    self.assertEqual((self.stored("GithubUsername"), self.stored("GithubSshKeys")), (b"before", b"ssh-ed25519 AAAAbefore"))

  def test_the_keys_of_a_github_account(self):
    item = self.action("ssh_keys")
    assert item is not None
    self.assertEqual((item["text"], item["enabled"]), ({"placeholder": "GitHub username", "value": "before"}, True))
    self.assertEqual(self.done("ssh_keys", value="some-one"), {"done": "SSH keys: 2 of the GitHub account some-one"})
    self.assertEqual(self.asked, ["https://github.com/some-one.keys"])
    self.assertEqual((self.stored("GithubUsername"), self.stored("GithubSshKeys")), (b"some-one", KEYS.strip().encode()))
    assert "AAAA" not in self.notes[-1]

  def test_a_name_that_isnt_one_asks_nothing_of_github(self):
    for name in ("", " ", "-someone", "someone-", "some--one", "some/one", "someone.keys", "../someone", "someone?x=1", "some one", "a" * 40, None, 7, ["a"]):
      self.refused(self.post(actions.PATH + "ssh_keys", {"value": name}, session=self.session), 400, "isn't a GitHub username")
    self.assertEqual(self.asked, [])
    self.kept()
    self.assertEqual(self.do("ssh_keys", value="a" * 39).status, 200)

  def test_keys_that_cant_be_read_leave_the_ones_there(self):
    for github, status, words in (((404, "Not Found"), 400, "GitHub has no account “someone”"), ((200, ""), 400, "has no public SSH keys"),
                                  ((200, "\n \n"), 400, "has no public SSH keys"),
                                  ((200, "<html>Sign in to this network</html>"), 409, "wasn't a list of keys"),
                                  ((200, KEYS + "and something else\n"), 409, "wasn't a list of keys"), ((500, KEYS), 409, "wasn't a list of keys"),
                                  (requests.ConnectionError("no route"), 409, "GitHub couldn't be reached (ConnectionError)"),
                                  (requests.Timeout(), 409, "GitHub couldn't be reached (Timeout)")):
      self.github = github
      answer = self.do("ssh_keys", value="someone")
      self.refused(answer, status, words)
      assert "the keys on the device are kept" in answer.json["error"]
      self.kept()

  def test_removing_them(self):
    self.assertEqual(self.done("remove_ssh_keys"), {"done": "SSH keys removed"})
    self.assertEqual((self.stored("GithubUsername"), self.stored("GithubSshKeys")), (None, None))
    self.assertEqual(self.reasons("remove_ssh_keys"), ["there are no keys on the device"])
    self.refused(self.do("remove_ssh_keys"), 409, "there are no keys")


class TestSunnylink(ActionsTestCase):
  def sunnylink(self, on: bool = True, telemetry: bool = True) -> None:
    self.params.put("CompletedSunnylinkConsentVersion", sunnylink_consent_version, block=True)
    self.assertEqual(self.change(data_controls.SUNNYLINK, on).status, 200)
    self.assertEqual(self.change(data_controls.TELEMETRY, telemetry).status, 200)
    self.notes.clear()

  def backups(self, **fields) -> None:
    self.live.put("backupManagerSP", {"backupStatus": "idle", "restoreStatus": "idle", "backupProgress": 0., "restoreProgress": 0., "lastError": ""} | fields)

  def test_backups_need_sunnylink_and_its_telemetry(self):
    self.backups()
    self.sunnylink(on=False, telemetry=False)
    self.assertEqual(self.reasons("backup_settings"), ["needs “sunnylink” on", "needs “sunnylink telemetry” on"])
    self.refused(self.do("backup_settings"), 409, "needs “sunnylink” on")
    self.sunnylink(telemetry=False)
    self.assertEqual(self.reasons("restore_settings"), ["needs “sunnylink telemetry” on"])
    self.refused(self.do("restore_settings"), 409, "needs “sunnylink telemetry” on")
    self.assertEqual([self.stored(key) for key in ("BackupManager_CreateBackup", "BackupManager_RestoreVersion")], [None, None])

  def test_backing_up_and_restoring(self):
    self.sunnylink()
    self.assertEqual(self.reasons("backup_settings"), ["sunnylink's backup service isn't running"])
    self.refused(self.do("backup_settings"), 409, "isn't running")
    self.backups()
    self.assertEqual(self.done("backup_settings"), {"done": "settings backup to sunnylink asked for"})
    self.assertEqual(self.stored("BackupManager_CreateBackup"), b"1")
    self.assertEqual(self.done("restore_settings"), {"done": "settings restore from sunnylink asked for"})
    self.assertEqual(self.stored("BackupManager_RestoreVersion"), b"latest")

  def test_a_backup_as_it_goes(self):
    self.sunnylink()
    self.backups(backupStatus="inProgress", backupProgress=41.6)
    item = self.action("backup_settings")
    assert item is not None
    self.assertEqual((item["value"], item["reasons"]), ("running: 42 %", ["a backup or a restore is running"]))
    self.refused(self.do("restore_settings"), 409, "a backup or a restore is running")
    self.backups(backupStatus="completed", restoreStatus="failed", lastError="no backup found")
    self.assertEqual([(self.action(name) or {})["value"] for name in ("backup_settings", "restore_settings")], ["done", "failed: no backup found"])
    self.assertEqual(self.reasons("backup_settings"), [])

  def test_the_pairing_link_for_comma_connect(self):
    self.assertEqual(self.change(data_controls.CONNECT, False).status, 200)
    self.assertEqual(self.reasons("pair_connect"), ["needs “comma connect” on", "the device isn't registered with comma yet"])
    self.refused(self.do("pair_connect"), 409, "needs “comma connect” on")
    self.assertEqual(self.change(data_controls.CONNECT, True).status, 200)
    self.params.put("DongleId", "0123456789abcdef", block=True)
    self.params.put("PrimeType", -1, block=True)
    item = self.action("pair_connect")
    assert item is not None
    self.assertEqual((item["enabled"], item["value"]), (True, "not paired"))
    with mock.patch.object(actions, "Api") as api:
      api.return_value.get_token.return_value = "a.signed.token"
      self.onroad()  # it changes nothing on the device, so it is offered at any time
      answer = self.done("pair_connect")
    api.assert_called_once_with("0123456789abcdef")
    api.return_value.get_token.assert_called_once_with({"pair": True})
    link = "https://connect.comma.ai/?pair=a.signed.token"
    self.assertEqual(answer, {"done": "pairing link for comma connect made", "link": link, "text": actions.PAIR_TEXT})
    assert "a.signed.token" not in "".join(self.notes)  # the link stays off the terminal
    self.params.put("PrimeType", 0, block=True)
    self.assertEqual((self.action("pair_connect") or {})["value"], "paired")
    with mock.patch.object(actions, "Api", side_effect=FileNotFoundError("no key")):
      self.refused(self.do("pair_connect"), 409, "the link couldn't be made (FileNotFoundError)")

  def test_the_pairing_link_for_sunnylink(self):
    self.sunnylink(on=False)
    self.assertEqual(self.reasons("pair_sunnylink"), ["needs “sunnylink” on", "the device isn't registered with sunnylink yet"])
    self.sunnylink(telemetry=False)
    self.params.put("SunnylinkDongleId", "fedcba9876543210", block=True)
    self.assertEqual(self.reasons("pair_sunnylink"), [])
    with mock.patch.object(actions, "SunnylinkApi") as api:
      api.return_value.get_token.return_value = "a.signed.token"
      answer = self.done("pair_sunnylink")
    api.assert_called_once_with("fedcba9876543210")
    state = base64.b64encode(b"1|fedcba9876543210|a.signed.token").decode()
    self.assertEqual(answer["link"], f"{actions.API_HOST}/sso?state={state}")
    assert "a.signed.token" not in "".join(self.notes) and state not in "".join(self.notes)
