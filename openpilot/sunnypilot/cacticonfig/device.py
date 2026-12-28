"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

What the status page shows: the build, the device, its network, the car it has seen, which services are on,
the alerts shown while parked and openpilot's processes. Everything here only reads.
"""
import datetime
import os
import re
from typing import Any

from openpilot.cereal import messaging
from opendbc.car.structs import car
from opendbc.car.vin import VIN_UNKNOWN
from openpilot.common.hardware import HARDWARE
from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.sunnypilot import data_controls
from openpilot.sunnypilot.cacticonfig.live import Live
from openpilot.sunnypilot.cacticonfig.settings import stored

Row = dict[str, str]


def row(label: str, value: Any, tone: str = "") -> Row:
  """A line of the page. A value that isn't known is shown as a dash."""
  return {"label": label, "value": "" if value is None else str(value), "tone": tone}


def on_off(on: bool) -> str:
  return "on" if on else "off"


def _text(params: Params, key: str) -> str | None:
  raw = stored(params, key)
  return raw.decode("utf-8", "replace").strip() or None if raw is not None else None


def _time(params: Params, key: str) -> str | None:
  value = params.get(key)  # saved in UTC, without a zone
  return f"{value:%Y-%m-%d %H:%M} UTC" if isinstance(value, datetime.datetime) else None


def _try(read) -> Any:
  try:
    return read()
  except Exception:
    return None


def _uptime() -> float:
  with open("/proc/uptime") as f:
    return float(f.read().split()[0])


def _duration(seconds: float) -> str:
  minutes = int(seconds // 60)
  days, hours, minutes = minutes // 1440, minutes % 1440 // 60, minutes % 60
  return f"{days} d {hours} h" if days else f"{hours} h {minutes} min" if hours else f"{minutes} min"


def _size(count: float) -> str:
  return f"{count / 1e9:.1f} GB"


def _engaged(live: Live) -> bool:
  """Whether openpilot counts as engaged, as the device's own menus count it: engaged, or steering alone. If
  openpilot reports nothing while driving, it counts as engaged."""
  selfdrive = live.get("selfdriveState")
  if selfdrive is None:
    return True
  mads = (live.get("selfdriveStateSP") or {}).get("mads") or {}
  return bool(selfdrive.get("enabled")) or bool(mads.get("enabled"))


NOT_RUNNING = "openpilot isn't running, so nothing would carry it out"


def not_running(live: Live) -> list[str]:
  """Why something that openpilot's own processes do can't be asked for now. Empty while its manager is reporting."""
  return [] if live.get("managerState") is not None else [NOT_RUNNING]


def state(params: Params, live: Live) -> dict[str, Any]:
  """Parked or driving. openpilot writes IsOffroad while it runs. Without that value nothing is known. If no manager
  is reporting either, openpilot isn't running and the device counts as offroad."""
  flag = stored(params, "IsOffroad")
  offroad = flag == b"1" or (flag is None and live.get("managerState") is None)
  return {
    "offroad": offroad,
    "known": flag is not None,
    "always_offroad": params.get_bool("OffroadMode"),
    "engaged": not offroad and _engaged(live),
  }


def software(params: Params) -> list[Row]:
  commit = _text(params, "GitCommit")
  date = re.search(r"\d{4}-\d\d-\d\d \d\d:\d\d", _text(params, "GitCommitDate") or "")  # saved as '<seconds> <date> <time> <zone>'
  rows = [
    row("Version", _text(params, "Version")),
    row("Branch", _text(params, "GitBranch")),
    row("Commit", f"{commit[:10]}{f' ({date[0]})' if date else ''}" if commit else None),
    row("Remote", _text(params, "GitRemote")),
    row("Installed", _time(params, "InstallDate")),
  ]
  if params.get_bool("UpdateAvailable"):
    rows.append(row("Update", f"ready to install: {_text(params, 'UpdaterNewDescription') or 'a new build'}", "warn"))
  else:
    rows.append(row("Update", _text(params, "UpdaterState")))
  target = _text(params, "UpdaterTargetBranch")
  if target and target != _text(params, "GitBranch"):
    rows.append(row("Update branch", target))
  rows.append(row("Last check", _time(params, "UpdaterLastFetchTime")))
  if params.get_bool("DisableUpdates"):
    rows.append(row("Updates", "switched off", "warn"))
  failed = _try(lambda: params.get("UpdateFailedCount"))
  if failed:
    error = (_text(params, "LastUpdateException") or "").splitlines()
    rows.append(row("Update failed", f"{failed} times{f': {error[-1]}' if error else ''}", "bad"))
  return rows


def hardware(live: Live) -> list[Row]:
  ds = live.get("deviceState") or {}
  rows = [
    row("Device", _try(HARDWARE.get_device_type)),
    row("Serial", _try(HARDWARE.get_serial)),
    row("AGNOS", _try(HARDWARE.get_os_version)),
  ]
  uptime = _try(_uptime)
  rows.append(row("Running for", _duration(uptime) if uptime is not None else None))
  disk = _try(lambda: os.statvfs(Paths.log_root()))
  rows.append(row("Storage", f"{_size(disk.f_bavail * disk.f_frsize)} free of {_size(disk.f_blocks * disk.f_frsize)}" if disk else None))
  if ds:
    status = str(ds.get("thermalStatus", ""))
    rows.append(row("Temperature", f"{ds.get('maxTempC', 0):.0f} °C ({status})", "" if status == "ok" else "bad"))
    cores = ds.get("cpuUsagePercent") or []
    rows.append(row("Processor", f"{sum(cores) / len(cores):.0f} %" if cores else None))
    rows.append(row("Memory", f"{ds.get('memoryUsagePercent', 0)} %"))
    # not every device measures its own power draw, and one that doesn't reports 0
    if ds.get("powerDrawW", 0) > 0:
      rows.append(row("Power", f"{ds['powerDrawW']:.1f} W"))
    elif ds.get("somPowerDrawW", 0) > 0:
      rows.append(row("Power", f"{ds['somPowerDrawW']:.1f} W (processor module)"))
  return rows


def network(live: Live, address: str | None) -> list[Row]:
  ds = live.get("deviceState") or {}
  wifi: dict[str, str] = {}
  try:
    from openpilot.common.hardware.comma.hardware import wpa_supplicant_cmd
    wifi = wpa_supplicant_cmd("STATUS")
  except Exception:
    pass
  rows = [
    row("Wi-Fi network", wifi.get("ssid") if wifi.get("wpa_state") == "COMPLETED" else None),
    row("Address", address),
  ]
  if ds:
    rows.append(row("Connection", f"{ds.get('networkType', '')}, {ds.get('networkStrength', '')}"))
    rows.append(row("Metered", "yes" if ds.get("networkMetered") else "no"))
  return rows


def vehicle(params: Params) -> list[Row]:
  raw = stored(params, "CarParamsPersistent")
  if not raw:
    return [row("Car", "none seen yet")]
  try:
    CP = messaging.log_from_bytes(raw, car.CarParams)
    return [
      row("Car", CP.carFingerprint),
      row("Make", CP.brand),
      row("VIN", CP.carVin if CP.carVin and CP.carVin != VIN_UNKNOWN else "not read from the car"),
      row("Longitudinal control", "openpilot" if CP.openpilotLongitudinalControl else "the car's own cruise"),
    ]
  except Exception:
    return [row("Car", "saved, but it can't be read", "warn")]


def services(params: Params) -> list[Row]:
  from openpilot.sunnypilot.sunnylink.utils import get_sunnylink_status
  _, registered, fault = _try(lambda: get_sunnylink_status(params)) or (False, False, False)
  sunnylink = data_controls.enabled(params, data_controls.SUNNYLINK)
  rows = [
    row("comma connect", on_off(data_controls.connect_enabled(params))),
    row("Firehose", on_off(data_controls.firehose_enabled(params))),
    row("sunnylink", f"on, {'registered' if registered else 'not registered'}{', temporary fault' if fault else ''}" if sunnylink else "off"),
    row("sunnylink telemetry", on_off(data_controls.telemetry_enabled(params))),
    row("Dongle ID", _text(params, "DongleId")),
    row("SSH", on_off(params.get_bool("SshEnabled"))),
  ]
  for label, switch, status in (("OwnTracks", "OwnTracksEnabled", "OwnTracksStatus"), ("rsync backup", "RsyncBackupEnabled", "RsyncBackupStatus")):
    on = params.get_bool(switch)
    detail = _text(params, status) if on else None
    rows.append(row(label, f"on{f': {detail}' if detail else ''}" if on else "off"))
  return rows


def alerts(params: Params) -> list[dict[str, Any]]:
  """The alerts the device shows while parked, as it words them."""
  found = []
  for key in sorted(k.decode() for k in params.all_keys()):
    if not key.startswith("Offroad_"):
      continue
    alert = _try(lambda key=key: params.get(key))
    if isinstance(alert, dict) and alert.get("text"):
      found.append({"key": key, "text": str(alert["text"]).replace("%1", str(alert.get("extra", ""))), "severity": alert.get("severity", 0)})
  return found


def processes(live: Live) -> list[dict[str, Any]] | None:
  """openpilot's processes as its manager reports them, or None when it reports nothing."""
  ms = live.get("managerState")
  if ms is None:
    return None
  return sorted(({"name": p.get("name", ""), "running": bool(p.get("running")), "wanted": bool(p.get("shouldBeRunning")),
                  "pid": p.get("pid", 0), "exit": p.get("exitCode", 0)} for p in ms.get("processes", [])), key=lambda p: p["name"])


def overview(params: Params, live: Live, address: str | None) -> dict[str, Any]:
  return {
    "state": state(params, live),
    "sections": [
      {"title": "Software", "rows": software(params)},
      {"title": "Device", "rows": hardware(live)},
      {"title": "Network", "rows": network(live, address)},
      {"title": "Car", "rows": vehicle(params)},
      {"title": "Services", "rows": services(params)},
    ],
    "alerts": alerts(params),
    "processes": processes(live),
  }
