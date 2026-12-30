"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

The device's functions, which are what its menus offer as buttons. Each is a row of a settings page with a button,
and does what the menu does in one of three ways:

- a request to openpilot's manager (restart, power off, uninstall)
- a signal to the updater
- writing the saved values the menu itself writes

None is a setting of the device's list, so each is offered only while offroad. The pairing links are the exception,
because they change nothing on the device.
"""
import base64
import re
import subprocess
from typing import Any

import requests

from openpilot.common.api import Api
from openpilot.common.params import Params
from openpilot.sunnypilot import data_controls
from openpilot.sunnypilot.cacticonfig.device import Row, not_running, row, software
from openpilot.sunnypilot.cacticonfig.errors import Refused, not_now
from openpilot.sunnypilot.cacticonfig.live import Live
from openpilot.sunnypilot.cacticonfig.rules import OFFROAD_ONLY, Context, Rule, param, unmet
from openpilot.sunnypilot.sunnylink.api import API_HOST, UNREGISTERED_SUNNYLINK_DONGLE_ID, SunnylinkApi
from openpilot.system.athena.registration import UNREGISTERED_DONGLE_ID

Model = dict[str, Any]

PATH = "/api/actions/"
UPDATER = "openpilot.system.updated.updated"
CHECK, DOWNLOAD = "SIGUSR1", "SIGHUP"  # what the updater takes as "check now" and "download now"
LEARNED = ("CalibrationParams", "LiveTorqueParameters", "LiveParametersV2", "LiveDelay")
UNINSTALL_WORD = "uninstall"
GITHUB_NAME = re.compile(r"(?=.{1,39}$)[A-Za-z0-9](?:-?[A-Za-z0-9])*")
PUBLIC_KEY = re.compile(r"(?:ssh-|ecdsa-|sk-)[\w@.-]+ [A-Za-z0-9+/=]+(?: .*)?")
KEYS_TIMEOUT = 15  # s
PAIR_TEXT = "Open the link within the hour, in a browser signed in to the account the device is to belong to."


def _action(name: str, title: str, description: str, label: str, ctx: Context, rules: list[Rule], *, reasons: list[str] | None = None,
            ask: str = "", typed: str = "", danger: bool = False, value: str = "", choices: Model | None = None, text: Model | None = None) -> Model:
  """A function as a row of a settings page. `ask` is the question shown before it runs, with {value} for what was
  chosen or typed. `typed` is a word the user has to type as well."""
  why = list(dict.fromkeys(unmet(rules, ctx) + (reasons or [])))
  return {"key": name, "path": PATH + name, "widget": "action", "title": title, "description": description, "details": "", "set": True,
          "available": True, "enabled": not why, "reasons": why, "notes": [], "confirm": {}, "items": [],
          "label": label, "ask": ask, "typed": typed, "danger": danger, "value": value, "choices": choices, "text": text}


def _section(title: str, description: str, items: list[Model], rows: list[Row] | None = None) -> Model:
  section: Model = {"title": title, "description": description, "available": True, "groups": [], "items": items}
  return section | ({"rows": rows} if rows is not None else {})


def _text(ctx: Context, key: str) -> str:
  value = ctx.value(key)
  return value.strip() if isinstance(value, str) else ""


# *** the pages' sections ***

def power(ctx: Context, live: Live) -> Model:
  """For the Device page."""
  car_on = bool((live.get("pandaStates") or {}).get("ignition"))
  return _section("Power and calibration", "", [
    _action("restart", "Restart", "Restarts the device. CactiConfig stops with it.", "Restart", ctx, [OFFROAD_ONLY], reasons=not_running(live),
            ask="The device restarts now and CactiConfig stops with it. Start it again once the device is back, from the device's screen or over SSH."),
    _action("power_off", "Power off", "Turns the device off.", "Power off", ctx, [OFFROAD_ONLY],
            reasons=not_running(live) + (["not while the car is on"] if car_on else []), danger=True,
            ask="The device powers off now, and CactiConfig with it."),
    _action("reset_calibration", "Reset calibration", "Clears what the device has learned about how it is mounted and how the car steers: " +
            "the calibration, the steering and tire values and the steering delay. openpilot learns them again over the next drives. " +
            "It calibrates continuously, so resetting is rarely needed.", "Reset", ctx, [OFFROAD_ONLY], danger=True,
            ask="The calibration and the learned steering values are cleared. openpilot learns them again over the next drives."),
  ])


def _update_state(ctx: Context) -> str:
  """What the updater is doing or has found, shown beside the button. Empty while there is nothing to report."""
  state = _text(ctx, "UpdaterState")
  if state not in ("", "idle"):
    return state
  if ctx.value("UpdateAvailable"):
    return "ready to install"
  return "an update can be downloaded" if ctx.value("UpdaterFetchAvailable") else ""


def updates(ctx: Context, live: Live) -> list[Model]:
  """For the Software page."""
  state = _text(ctx, "UpdaterState")
  busy = [f"the updater is busy: {state}"] if state not in ("", "idle") else []
  rules = [OFFROAD_ONLY, param("DisableUpdates", False)]
  target = _text(ctx, "UpdaterTargetBranch")
  first = [branch for branch in (_text(ctx, "GitBranch"), target) if branch]
  branches = sorted({branch for branch in _text(ctx, "UpdaterAvailableBranches").split(",") if branch}, key=lambda branch: (branch not in first, branch))
  new = _text(ctx, "UpdaterNewDescription") or "the new build"
  items = [_action("check_update", "Check for an update", "Asks the updater to look for a newer build of the update branch.", "Check", ctx, rules,
                   reasons=busy, value=_update_state(ctx))]
  if ctx.value("UpdaterFetchAvailable"):
    items.append(_action("download_update", "Download the update", "Downloads the newer build. It is installed by a restart.", "Download", ctx, rules,
                         reasons=busy))
  if ctx.value("UpdateAvailable"):
    items.append(_action("install_update", "Install the update", f"Downloaded and ready: {new}.", "Install and restart", ctx, [OFFROAD_ONLY],
                         reasons=not_running(live), ask=f"The device restarts now into {new}. CactiConfig stops with it."))
  items.append(_action("update_branch", "Update branch", "The branch updates are taken from. Changing it makes the updater look there at once.",
                       "Switch", ctx, rules, choices={"options": branches, "value": target},
                       reasons=busy + ([] if branches else ["the device hasn't read the list of branches yet, so check for an update first"]),
                       ask="Updates are taken from “{value}” from now on. Its build replaces this one when it is installed."))
  return [
    _section("This build and its updates", "", items, software(ctx.params)),
    _section("Uninstall", "", [
      _action("uninstall", "Uninstall", "Removes openpilot from this device and resets it: every setting, every drive and every file kept on " +
              "it is erased, the SSH keys too.", "Uninstall", ctx, [OFFROAD_ONLY], reasons=not_running(live), typed=UNINSTALL_WORD, danger=True,
              ask="The device is reset now and everything on it is erased. This can't be undone."),
    ]),
  ]


def ssh_keys(ctx: Context) -> Model:
  """For the Developer page."""
  name, keys = _text(ctx, "GithubUsername"), [line for line in _text(ctx, "GithubSshKeys").splitlines() if line.strip()]
  return _section("SSH keys", "Who can sign in to the device over SSH: the public keys of a GitHub account, read from GitHub and kept on the device.", [
    _action("ssh_keys", "Keys of a GitHub account", "Reads the account's public keys from GitHub and puts them in place of the ones on the device. " +
            "If they can't be read, the ones on the device are kept.", "Take its keys", ctx, [OFFROAD_ONLY],
            text={"placeholder": "GitHub username", "value": name},
            ask="The SSH keys on the device are replaced by the public keys of the GitHub account “{value}”. Whoever holds one of those " +
                "keys can sign in to the device, so name only an account of your own."),
    _action("remove_ssh_keys", "Remove the keys", "", "Remove", ctx, [OFFROAD_ONLY], reasons=[] if keys else ["there are no keys on the device"], danger=True,
            ask="Without keys nobody can sign in over SSH, so CactiConfig can't be started over SSH again until keys are added at the device's screen."),
  ], [row("GitHub account", name or "none"), row("Keys on the device", len(keys) or "none")])


def pair_connect(ctx: Context) -> Model:
  """For the Data sharing page, with comma's switches."""
  kind = ctx.value("PrimeType")
  registered = (ctx.value("DongleId") or UNREGISTERED_DONGLE_ID) != UNREGISTERED_DONGLE_ID
  return _action("pair_connect", "Pair with comma connect", "Makes a link that adds this device to a comma connect account. Nothing is sent until " +
                 "the link is opened.", "Make the link", ctx, [param(data_controls.CONNECT, True)],
                 reasons=[] if registered else ["the device isn't registered with comma yet"],
                 value="" if not isinstance(kind, int) or kind < -1 else "not paired" if kind == -1 else "paired")


def sunnylink(ctx: Context, live: Live) -> list[Model]:
  """For the Data sharing page, with sunnylink's switches."""
  registered = (ctx.value("SunnylinkDongleId") or UNREGISTERED_SUNNYLINK_DONGLE_ID) != UNREGISTERED_SUNNYLINK_DONGLE_ID
  backups = live.get("backupManagerSP")
  rules = [OFFROAD_ONLY, param(data_controls.SUNNYLINK, True), param(data_controls.TELEMETRY, True)]
  running = {name: (backups or {}).get(f"{name}Status") == "inProgress" for name in ("backup", "restore")}
  reasons = ["sunnylink's backup service isn't running"] if backups is None else ["a backup or a restore is running"] if any(running.values()) else []

  def progress(name: str) -> str:
    status = (backups or {}).get(f"{name}Status")
    if status == "inProgress":
      return f"running: {(backups or {}).get(f'{name}Progress', 0):.0f} %"
    return {"completed": "done", "failed": f"failed{': ' if (backups or {}).get('lastError') else ''}{(backups or {}).get('lastError') or ''}"}.get(status, "")

  return [
    _action("pair_sunnylink", "Pair with sunnylink", "Makes a link that adds this device to a sunnylink account. Nothing is sent until the link " +
            "is opened.", "Make the link", ctx, [param(data_controls.SUNNYLINK, True)],
            reasons=[] if registered else ["the device isn't registered with sunnylink yet"]),
    _action("backup_settings", "Back up the settings", "Sends the device's settings to sunnylink, which keeps them.", "Back up", ctx, rules,
            reasons=reasons, value=progress("backup"), ask="The settings of this device are sent to sunnylink and kept there."),
    _action("restore_settings", "Restore the settings", "Puts the last backup sunnylink holds in place of the settings on the device.", "Restore", ctx,
            rules, reasons=reasons, value=progress("restore"), danger=True,
            ask="The settings on this device are replaced by the last backup sunnylink holds. Restart the device afterwards, so that " +
                "everything reads them."),
  ]


# *** running one ***

def _signal(name: str) -> bool:
  """Signals the updater. False if there is none to signal."""
  try:
    return subprocess.run(["pkill", f"-{name}", "-f", UPDATER], check=False, timeout=5, capture_output=True).returncode == 0
  except (OSError, subprocess.TimeoutExpired):
    return False


def _updater(name: str) -> None:
  if not _signal(name):
    raise not_now("the updater isn't running")


def _github_keys(username: str) -> str:
  """The public keys of a GitHub account, one per line. Refused unless every line of the answer is a key."""
  kept = "the keys on the device are kept"
  try:
    response = requests.get(f"https://github.com/{username}.keys", timeout=KEYS_TIMEOUT)
  except requests.RequestException as e:
    raise not_now(f"GitHub couldn't be reached ({type(e).__name__}): {kept}") from None
  if response.status_code == 404:
    raise Refused(f"GitHub has no account “{username}”: {kept}")
  lines = [line.strip() for line in response.text.splitlines() if line.strip()]
  if response.status_code != 200 or not all(PUBLIC_KEY.fullmatch(line) for line in lines):
    raise not_now(f"GitHub's answer wasn't a list of keys: {kept}")
  if not lines:
    raise Refused(f"the GitHub account “{username}” has no public SSH keys: {kept}")
  return "\n".join(lines)


def _link(make) -> str:
  try:
    return make()
  except Exception as e:
    raise not_now(f"the link couldn't be made ({type(e).__name__})") from None


def run(params: Params, item: Model, data: dict[str, Any]) -> dict[str, str]:
  """Runs one of the pages' functions. Returns a line for the terminal as "done". For a pairing link it also returns
  the link and what to do with it."""
  if not item["enabled"]:
    raise not_now(f"this can't be done now: {'; '.join(item['reasons'])}")
  typed = data.get("typed")
  if item["typed"] and (not isinstance(typed, str) or typed.strip() != item["typed"]):
    raise Refused(f"type “{item['typed']}” to confirm")
  name, value = item["key"], data.get("value")
  if name in ("restart", "install_update"):
    params.put_bool("DoReboot", True, block=True)
    return {"done": "restart asked for" if name == "restart" else "restart asked for, to install the update"}
  if name == "power_off":
    params.put_bool("DoShutdown", True, block=True)
    return {"done": "power off asked for"}
  if name == "uninstall":
    params.put_bool("DoUninstall", True, block=True)
    return {"done": "uninstall asked for"}
  if name == "reset_calibration":
    for key in LEARNED:  # the device's menu also restarts driving, for when the car is on. Here the device is offroad
      params.remove(key)
    return {"done": "calibration and learned steering values cleared"}
  if name == "check_update":
    _updater(CHECK)
    return {"done": "update check asked for"}
  if name == "download_update":
    _updater(DOWNLOAD)
    return {"done": "update download asked for"}
  if name == "update_branch":
    if value not in item["choices"]["options"]:
      raise Refused("that branch isn't on the updater's list")
    before = params.get("UpdaterTargetBranch")
    params.put("UpdaterTargetBranch", value, block=True)
    checking = "" if _signal(CHECK) else " (the updater isn't running, and it reads this when it starts)"
    return {"done": f"update branch: {before or 'not set'} → {value}{checking}"}
  if name == "ssh_keys":
    if not isinstance(value, str) or not GITHUB_NAME.fullmatch(value):
      raise Refused("that isn't a GitHub username")
    keys = _github_keys(value)
    params.put("GithubUsername", value, block=True)
    params.put("GithubSshKeys", keys, block=True)
    return {"done": f"SSH keys: {len(keys.splitlines())} of the GitHub account {value}"}
  if name == "remove_ssh_keys":
    params.remove("GithubUsername")
    params.remove("GithubSshKeys")
    return {"done": "SSH keys removed"}
  if name == "backup_settings":
    params.put_bool("BackupManager_CreateBackup", True, block=True)
    return {"done": "settings backup to sunnylink asked for"}
  if name == "restore_settings":
    params.put("BackupManager_RestoreVersion", "latest", block=True)
    return {"done": "settings restore from sunnylink asked for"}
  if name == "pair_connect":
    link = _link(lambda: f"https://connect.comma.ai/?pair={Api(params.get('DongleId')).get_token({'pair': True})}")
    return {"done": "pairing link for comma connect made", "link": link, "text": PAIR_TEXT}
  if name == "pair_sunnylink":
    def make() -> str:
      dongle = params.get("SunnylinkDongleId")
      state = base64.b64encode(f"1|{dongle}|{SunnylinkApi(dongle).get_token()}".encode()).decode()
      return f"{API_HOST}/sso?state={state}"
    return {"done": "pairing link for sunnylink made", "link": _link(make), "text": PAIR_TEXT}
  raise Refused("that isn't something the device can be asked to do")
