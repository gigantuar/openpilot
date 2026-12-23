#!/usr/bin/env python3
"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
from __future__ import annotations

import base64
import errno
import gzip
import json
import math
import multiprocessing
import os
import ssl
import sys
import threading
import time

from functools import cache, partial
from openpilot.system.athena.rpc import MethodMap, boolean, dict_of, dispatcher, list_of, regex
from openpilot.common.params import Params, ParamKeyType
from openpilot.common.realtime import set_core_affinity
from openpilot.common.swaglog import cloudlog
from openpilot.common.hardware.hw import Paths
from openpilot.system.athena import athenad
from openpilot.system.athena.athenad import ws_send, jsonrpc_handler, die_with_parent, fork, get_route_source, \
  recv_queue, UploadQueueCache, upload_queue, backoff, ws_manage, log_handler, start_local_proxy_shim, upload_handler, stat_handler
from websocket import (ABNF, WebSocket, WebSocketException, WebSocketTimeoutException,
                       create_connection, WebSocketConnectionClosedException)

import openpilot.cereal.messaging as messaging
from openpilot.sunnypilot import data_controls
from openpilot.sunnypilot.models.model_name import DEFAULT_MODEL, DEFAULT_BIG_MODEL
from openpilot.sunnypilot.selfdrive.car.sync_sunnylink_params import update_car_list_param
from openpilot.sunnypilot.sunnylink.api import SunnylinkApi
from openpilot.sunnypilot.sunnylink.utils import sunnylink_need_register, sunnylink_ready, get_param_as_byte, save_param_from_base64_encoded_string
from openpilot.sunnypilot.sunnylink.capabilities import generate_capabilities, CAPABILITY_LABELS, CAR_CAPABILITY_FIELDS
from openpilot.sunnypilot.sunnylink.tools.generate_settings_schema import collect_all_keys, generate_schema

SUNNYLINK_ATHENA_HOST = os.getenv('SUNNYLINK_ATHENA_HOST', 'wss://athena.sunnylink.ai')

# upstream's rpc dispatcher rejects any param without a validator (#39190)
PARAM_KEY = regex(r'[A-Za-z0-9_]+')
BASE64 = regex(r'[A-Za-z0-9+/]*={0,2}')
# startLocalProxy sends the sunnylink token to this uri: only sunnypilot/sunnylink hosts (ssh.sunnypilot.ai)
SUNNYLINK_PROXY_URI = regex(r'wss://([a-z0-9-]+\.)*(sunnypilot|sunnylink)\.ai(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?')
HANDLER_THREADS = int(os.getenv('HANDLER_THREADS', "4"))
LOCAL_PORT_WHITELIST = {8022}
SUNNYLINK_LOG_ATTR_NAME = "user.sunny.upload"
SUNNYLINK_RECONNECT_TIMEOUT_S = 70  # FYI changing this will also would require a change on sidebar.cc
# set by an RPC inside a session process, read by the next session after a reconnect
DISALLOW_LOG_UPLOAD = multiprocessing.get_context("fork").Event()

params = Params()

# Parameters that should never be remotely modified
BLOCKED_PARAMS = {
  "AdbEnabled",
  "AthenadUploadQueue",  # an entry names any file and where to send it
  "BootCount",  # the data controls' starting points follow this and RouteCount
  "CommaConnectEnabled",  # data controls are set on the device only
  "CommaConnectFromBoot",
  "CommaConnectFromLog",
  "CommaConnectFromRoute",
  "CommaFirehoseEnabled",
  "CommaFirehoseFromBoot",
  "CommaFirehoseFromLog",
  "CommaFirehoseFromRoute",
  "CompletedSunnylinkConsentVersion",
  "CompletedTrainingVersion",
  "CompletedTrainingVersionSP",
  "GithubUsername",  # Could grant SSH access
  "GithubSshKeys",   # Direct SSH key injection
  "HasAcceptedTerms",
  "HasAcceptedTermsSP",
  "OnroadCycleRequested",      # Prevent remote cycle trigger
  "ParamsVersion",         # Device-managed version counter
  "RadarHandBackRequested",    # Acts on the car, so it is asked for on the device only, with the car parked
  "RadarSilenced",             # The car process's own. It says when stopping openpilot needs a hand-back first
  "RouteCount",
  "SunnylinkUploadQueue",
}

# Parameters sunnylink can neither list nor read, and so can't change either. They are set on the device only
HIDDEN_PARAMS = {
  data_controls.TELEMETRY,  # sunnylink's telemetry, and its starting points
  data_controls.TELEMETRY_FROM_BOOT,
  data_controls.TELEMETRY_FROM_LOG,
  data_controls.TELEMETRY_FROM_ROUTE,
  "CactiConfigEnabled",  # starts a web server on the device, so its switch is on the device's screen only
}
BLOCKED_PARAMS |= HIDDEN_PARAMS

# What sunnylink's site reads by name, besides the settings it shows. CarParamsPersistent is left out because it holds
# the car's VIN
SITE_PARAMS = {
  "CarList", "CarPlatformBundle",
  "GitBranch", "GitCommit", "GitCommitDate", "Version",
  "ModelManager_ActiveBundle", "ModelManager_ActiveBundleChestnut", "ModelManager_ActiveBundleUSBGPU",
  "ModelManager_ActiveJson", "ModelManager_ClearCache", "ModelManager_DownloadRef", "ModelManager_Favs",
  "ModelManager_LastSyncTime", "ModelManager_LastSyncTime_Chestnut", "ModelManager_ModelsCache",
  "ModelManager_ModelsCache_Chestnut",
  "OSMDownloadProgress", "OsmDbUpdatesCheck", "OsmDownloadedDate", "OsmLocal", "OsmLocationName", "OsmLocationTitle",
  "OsmStateName", "OsmStateTitle",
  "OffroadMode",
}

# All sunnylink can call while its telemetry is off: its settings service
SETTINGS_METHODS = ("getParamsAllKeys", "getParamsMetadata", "getParams", "saveParams")
TELEMETRY_FOLLOW_INTERVAL = 1.  # s, while connected, or waiting to connect
TELEMETRY_FOLLOW_INTERVAL_OFF = 5.  # s, while sunnylink is off


@cache
def settings_keys() -> frozenset[str]:
  """The settings sunnylink's site shows, and the values it reads by name"""
  return frozenset(collect_all_keys(generate_schema()) | SITE_PARAMS)


def listed_keys() -> list[str]:
  """What sunnylink may list, read and change. That is everything but the hidden parameters, and only the settings while
  its telemetry is off"""
  params = Params()
  telemetry = data_controls.telemetry_enabled(params)
  keys = (k.decode('utf-8') for k in params.all_keys())
  return [k for k in keys if k not in HIDDEN_PARAMS and (telemetry or k in settings_keys())]


def session_methods(telemetry: bool) -> MethodMap:
  """What sunnylink can call in a session. With its telemetry on that is everything, and without it the settings service alone"""
  return dispatcher if telemetry else {name: dispatcher[name] for name in SETTINGS_METHODS}


def handle_long_poll(ws: WebSocket, exit_event: threading.Event | None) -> None:
  if not sunnylink_ready(params):  # switched off while this session was connecting
    return
  # A session keeps the telemetry setting it started with. A change ends the session, and the next one starts with the
  # new setting
  telemetry = data_controls.telemetry_enabled(params)
  cloudlog.info(f"sunnylinkd.handle_long_poll started, telemetry {telemetry}")
  sm = messaging.SubMaster(['deviceState'])
  end_event = threading.Event()
  comma_prime_cellular_end_event = threading.Event()

  threads = [
              threading.Thread(target=ws_manage, args=(ws, end_event), name='ws_manage'),
              threading.Thread(target=ws_recv, args=(ws, end_event), name='ws_recv'),
              threading.Thread(target=ws_send, args=(ws, end_event), name='ws_send'),
              threading.Thread(target=ws_ping, args=(ws, end_event), name='ws_ping'),
            ] + ([
              threading.Thread(target=upload_handler, args=(end_event,), name='upload_handler'),
              threading.Thread(target=sunny_log_handler, args=(end_event, comma_prime_cellular_end_event), name='log_handler'),
              threading.Thread(target=stat_handler, args=(end_event, Paths.stats_sp_root(), True), name='stat_handler'),
            ] if telemetry else []) + [
              threading.Thread(target=jsonrpc_handler, args=(end_event, partial(startLocalProxy, end_event), SUNNYLINK_PROXY_URI,
                                                             session_methods(telemetry)), name=f'worker_{x}')
              for x in range(HANDLER_THREADS)
            ]

  for thread in threads:
    thread.daemon = True
    thread.start()
  next_follow = 0.
  try:
    while not end_event.wait(0.1):
      if not sunnylink_ready(params):
        cloudlog.warning("Exiting sunnylinkd.handle_long_poll as SunnylinkEnabled is False")
        break

      if time.monotonic() >= next_follow:
        next_follow = time.monotonic() + TELEMETRY_FOLLOW_INTERVAL
        data_controls.follow_telemetry(params)
      if data_controls.telemetry_enabled(params) != telemetry:
        cloudlog.warning("sunnylinkd.handle_long_poll: telemetry switched, starting a new session")
        data_controls.follow_telemetry(params)
        break

      sm.update(0)
      if exit_event is not None and exit_event.is_set():
        end_event.set()
        comma_prime_cellular_end_event.set()

      prime_type = params.get("PrimeType") or 0
      metered = sm['deviceState'].networkMetered

      if DISALLOW_LOG_UPLOAD.is_set() and not comma_prime_cellular_end_event.is_set():
        cloudlog.debug("sunnylinkd.handle_long_poll: DISALLOW_LOG_UPLOAD, setting comma_prime_cellular_end_event")
        comma_prime_cellular_end_event.set()
      elif metered and int(prime_type) > 2:
        cloudlog.debug(f"sunnylinkd.handle_long_poll: PrimeType({prime_type}) > 2 and networkMetered({metered})")
        comma_prime_cellular_end_event.set()
      elif comma_prime_cellular_end_event.is_set() and not DISALLOW_LOG_UPLOAD.is_set():
        cloudlog.debug(
          f"sunnylinkd.handle_long_poll: comma_prime_cellular_end_event is set and not PrimeType({prime_type}) > 2 or not networkMetered({metered})")
        comma_prime_cellular_end_event.clear()
  finally:
    end_event.set()
    comma_prime_cellular_end_event.set()


def ws_recv(ws: WebSocket, end_event: threading.Event) -> None:
  last_ping = int(time.monotonic() * 1e9)
  while not end_event.is_set():
    try:
      opcode, data = ws.recv_data(control_frame=True)
      if opcode in (ABNF.OPCODE_TEXT, ABNF.OPCODE_BINARY):
        if opcode == ABNF.OPCODE_TEXT:
          data = data.decode("utf-8")
        recv_queue.put_nowait(data)
        cloudlog.debug(f"sunnylinkd.ws_recv.recv {data}")
      elif opcode in (ABNF.OPCODE_PING, ABNF.OPCODE_PONG):
        cloudlog.debug("sunnylinkd.ws_recv.pong")
        last_ping = int(time.monotonic() * 1e9)
        Params().put("LastSunnylinkPingTime", last_ping, block=True)
    except WebSocketTimeoutException:
      ns_since_last_ping = int(time.monotonic() * 1e9) - last_ping
      if ns_since_last_ping > SUNNYLINK_RECONNECT_TIMEOUT_S * 1e9:
        cloudlog.warning("sunnylinkd.ws_recv.timeout")
        end_event.set()
    except Exception as e:
      if isinstance(e, WebSocketConnectionClosedException):
        cloudlog.warning(f"sunnylinkd.ws_recv.{type(e).__name__}")
      else:
        cloudlog.exception("sunnylinkd.ws_recv.exception")
      end_event.set()


def ws_ping(ws: WebSocket, end_event: threading.Event) -> None:
  ws.ping()  # Send the first ping
  while not end_event.wait(SUNNYLINK_RECONNECT_TIMEOUT_S * 0.7):  # Sleep about 70% before a timeout
    try:
      ws.ping()
      cloudlog.debug("sunnylinkd.ws_recv.ws_ping: Pinging")
    except Exception:
      cloudlog.exception("sunnylinkd.ws_ping.exception")
      end_event.set()
  cloudlog.debug("sunnylinkd.ws_ping.end_event is set, exiting ws_ping thread")


def sunny_log_handler(end_event: threading.Event, comma_prime_cellular_end_event: threading.Event) -> None:
  while not end_event.wait(0.1):
    if not comma_prime_cellular_end_event.is_set():
      log_handler(comma_prime_cellular_end_event, SUNNYLINK_LOG_ATTR_NAME)
  comma_prime_cellular_end_event.set()


@dispatcher.add_method(enabled=boolean)
def toggleLogUpload(enabled: bool):
  DISALLOW_LOG_UPLOAD.clear() if enabled and DISALLOW_LOG_UPLOAD.is_set() else DISALLOW_LOG_UPLOAD.set()


@dispatcher.add_method
def getParamsAllKeys() -> list[str]:
  return listed_keys()


@dispatcher.add_method
def getParamsMetadata() -> str:
  """Return settings_ui.json + live capabilities as gzip-compressed, base64-encoded string.

  Reads settings_ui.json, injects live capabilities from CarParams, compresses,
  and returns. Single RPC for the frontend to get the complete settings UI and
  runtime capabilities.
  """
  try:
    schema = generate_schema()
    schema["capabilities"] = generate_capabilities()
    schema["capability_labels"] = CAPABILITY_LABELS
    schema["car_capability_fields"] = CAR_CAPABILITY_FIELDS
    schema["default_model"] = DEFAULT_MODEL
    schema["default_big_model"] = DEFAULT_BIG_MODEL
    schema["chestnut_active"] = params.get_bool("ChestnutActive")
    raw = json.dumps(schema, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(gzip.compress(raw)).decode("utf-8")
  except Exception:
    cloudlog.exception("sunnylinkd.getParamsMetadata.exception")
    raise


@dispatcher.add_method(params_keys=list_of(PARAM_KEY), compression=boolean)
def getParams(params_keys: list[str], compression: bool = False) -> str | dict[str, str]:
  params = Params()
  available_keys: list[str] = listed_keys()

  try:
    zero_values: dict[int, bytes] = {
      ParamKeyType.STRING.value: b"",
      ParamKeyType.BOOL.value: b"0",
      ParamKeyType.INT.value: b"0",
      ParamKeyType.FLOAT.value: b"0.0",
      ParamKeyType.TIME.value: b"",
      ParamKeyType.JSON.value: b"{}",
      ParamKeyType.BYTES.value: b"",
    }

    param_keys_validated = [key for key in params_keys if key in available_keys]
    params_dict: dict[str, list[dict[str, str | bool | int]]] = {"params": []}
    for key in param_keys_validated:
      value = get_param_as_byte(key)
      if value is None:
        value = get_param_as_byte(key, get_default=True)
      if value is None:
        param_type = params.get_type(key)
        value = zero_values.get(param_type.value, b"")

      params_dict["params"].append({
        "key": key,
        "value": base64.b64encode(gzip.compress(value) if compression else value).decode('utf-8'),
        "type": int(params.get_type(key).value),
        "is_compressed": compression
      })

    response = {str(param.get('key')): str(param.get('value')) for param in params_dict.get("params", [])}
    response |= {"params": json.dumps(params_dict.get("params", []))} # Upcoming for settings v1
    return response

  except Exception as e:
    cloudlog.exception("sunnylinkd.getParams.exception", e)
    raise


@dispatcher.add_method(params_to_update=dict_of(PARAM_KEY, BASE64), compression=boolean)
def saveParams(params_to_update: dict[str, str], compression: bool = False) -> None:
  settings = None if data_controls.telemetry_enabled(Params()) else settings_keys()
  for key, value in params_to_update.items():
    # disallow modifications to blocked parameters, and while telemetry is off to anything but the settings
    if key in BLOCKED_PARAMS or (settings is not None and key not in settings):
      cloudlog.warning(f"sunnylinkd.saveParams.blocked: Attempted to modify blocked parameter '{key}'")
      continue

    try:
      save_param_from_base64_encoded_string(key, value, compression)
    except Exception as e:
      cloudlog.error(f"sunnylinkd.saveParams.exception {e}")

  # Increment version counter for frontend change detection
  try:
    current = int(params.get("ParamsVersion") or "0")
    params.put("ParamsVersion", str(current + 1), block=True)
  except Exception:
    pass


def startLocalProxy(global_end_event: threading.Event, remote_ws_uri: str, local_port: int) -> dict[str, int]:
  sunnylink_dongle_id = params.get("SunnylinkDongleId")
  sunnylink_api = SunnylinkApi(sunnylink_dongle_id)

  cloudlog.debug("athena.startLocalProxy.starting")
  ws = create_connection(
    remote_ws_uri, header={"Authorization": f"Bearer {sunnylink_api.get_token()}"}, enable_multithread=True, sslopt={"cert_reqs": ssl.CERT_NONE}
  )

  return start_local_proxy_shim(global_end_event, local_port, ws)


def run_session(ws_uri: str, retries: int) -> None:
  # each connection gets a fresh process, as in athenad: killing it on a network change drops all of its sockets and threads at once
  die_with_parent()
  athenad.APPLY_DATA_CONTROLS = False  # what athena's handlers send to sunnylink follows its telemetry
  start = time.monotonic()
  try:
    cloudlog.event("sunnylinkd.main.connecting_ws", ws_uri=ws_uri, retries=retries)
    ws = create_connection(
      ws_uri,
      header={"Authorization": f"Bearer {SunnylinkApi(params.get('SunnylinkDongleId')).get_token()}"},
      enable_multithread=True,
      sslopt={"cert_reqs": ssl.CERT_NONE if "localhost" in ws_uri else ssl.CERT_REQUIRED},
      timeout=SUNNYLINK_RECONNECT_TIMEOUT_S,
    )
    cloudlog.event("sunnylinkd.main.connected_ws", ws_uri=ws_uri, retries=retries, duration=time.monotonic() - start)
    UploadQueueCache.initialize(upload_queue, "SunnylinkUploadQueue")
    handle_long_poll(ws, None)
  except Exception as e:
    if isinstance(e, (ConnectionError, TimeoutError, WebSocketException)):
      cloudlog.warning(f"sunnylinkd.main.{type(e).__name__}")
    elif isinstance(e, OSError):
      name = errno.errorcode.get(e.errno or -1, "UNKNOWN")
      msg = f"sunnylinkd.main.OSError.{name} ({e.errno})"
      is_expected_error = e.errno in (errno.ENETDOWN, errno.ENETRESET, errno.ENETUNREACH)
      cloudlog.warning(msg) if is_expected_error else cloudlog.exception(msg)
    else:
      cloudlog.exception("sunnylinkd.main.exception")
    sys.exit(1)


def main(exit_event: threading.Event | None = None):
  exit_event = exit_event or threading.Event()
  try:
    set_core_affinity([0, 1, 2, 3])
  except Exception:
    cloudlog.exception("failed to set core affinity")

  while sunnylink_need_register(params):
    cloudlog.info("Waiting for sunnylink registration to complete")
    wait_following(10., TELEMETRY_FOLLOW_INTERVAL)

  data_controls.follow_telemetry(params)

  update_car_list_param()

  # this process only supervises, it has no threads so forking is safe
  session = route_source = None
  conn_retries = 0
  next_follow = 0.
  try:
    while not exit_event.is_set() and sunnylink_ready(params):
      if (new_source := get_route_source()) != route_source:
        route_source, conn_retries = new_source, 0

      session, started = fork(run_session, SUNNYLINK_ATHENA_HOST, conn_retries), time.monotonic()
      retry_at = math.inf
      while time.monotonic() < retry_at and get_route_source() == route_source and sunnylink_ready(params) and not exit_event.wait(0.1):
        if time.monotonic() >= next_follow:  # also while a session connects, and while none runs
          next_follow = time.monotonic() + TELEMETRY_FOLLOW_INTERVAL
          data_controls.follow_telemetry(params)
        if retry_at == math.inf and not session.is_alive():
          conn_retries = 0 if session.exitcode == 0 and time.monotonic() - started > 10 else conn_retries + 1
          if conn_retries:
            params.remove("LastSunnylinkPingTime")
          retry_at = time.monotonic() + backoff(conn_retries)
      session.kill()
      session.join()
  finally:
    if session is not None:
      session.kill()

  if not sunnylink_ready(params):
    cloudlog.debug("Reached end of sunnylinkd.main while sunnylink is not ready. Waiting 60s before retrying")
    wait_following(60., TELEMETRY_FOLLOW_INTERVAL_OFF)


def wait_following(seconds: float, interval: float) -> None:
  """Waits, following sunnylink's telemetry meanwhile. Its starting points move no matter how either switch was changed,
  and telemetry is off while sunnylink is off"""
  deadline = time.monotonic() + seconds
  while (left := deadline - time.monotonic()) > 0:
    data_controls.follow_telemetry(params)
    time.sleep(min(interval, left))


if __name__ == "__main__":
  main()
