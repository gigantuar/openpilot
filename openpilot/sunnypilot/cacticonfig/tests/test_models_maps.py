"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import datetime
import os
from typing import Any
from unittest import mock

from openpilot.common.hardware.hw import Paths
from openpilot.sunnypilot.cacticonfig import maps, models
from openpilot.sunnypilot.cacticonfig.tests.test_changes import ChangesTestCase
from openpilot.sunnypilot.models.fetcher import get_cached_bundles
from openpilot.sunnypilot.models.helpers import REQUIRED_JSON_VERSION
from openpilot.sunnypilot.models.model_name import DEFAULT_MODEL


def bundle(index: int, name: str, folder: str = "", **more) -> dict[str, Any]:
  return {"index": index, "short_name": name.upper(), "display_name": name, "generation": 3, "environment": "release", "runner": "tinygrad",
          "minimum_selector_version": REQUIRED_JSON_VERSION, "ref": f"ref-of-{name.lower()}", "models": [],
          "overrides": {"folder": folder} if folder else {}} | more


LIST = {"bundles": [bundle(1, "Oldest", "Old ones"), bundle(5, "Newest", "New ones"), bundle(3, "Middle", "New ones"), bundle(2, "Loose"),
                    bundle(9, "FromLater", "New ones", minimum_selector_version=REQUIRED_JSON_VERSION + 1)]}


class TestModels(ChangesTestCase):
  def setUp(self):
    super().setUp()
    self.live.put("managerState", {"processes": []})  # openpilot is running
    self.params.put("ModelManager_ModelsCache", LIST, block=True)

  def show(self) -> dict[str, Any]:
    answer = self.get("/api/models", session=self.session)
    self.assertEqual(answer.status, 200)
    return answer.json

  def do(self, action: str, **data):
    return self.post(f"/api/models/{action}", data, session=self.session)

  def test_the_models_to_choose_from(self):
    shown = self.show()
    self.assertEqual([source["id"] for source in shown["sources"]], ["qcom"])  # no added processor, so no big models
    small = shown["sources"][0]
    self.assertEqual((small["chosen"], small["default"]), (f"{DEFAULT_MODEL} (Default)", {"name": f"{DEFAULT_MODEL} (Default)", "chosen": True}))
    # folders by their newest model, models newest first, one without a folder under "Other", one for a later version left out
    self.assertEqual([(folder["name"], [model["name"] for model in folder["models"]]) for folder in small["folders"]],
                     [("New ones", ["Newest", "Middle"]), ("Other", ["Loose"]), ("Old ones", ["Oldest"])])
    self.assertEqual(small["folders"][0]["models"][0],
                     {"ref": "ref-of-newest", "name": "Newest", "index": 5, "runner": "tinygrad", "generation": 3, "favorite": False, "chosen": False})
    self.assertEqual([shown[name] for name in ("reasons", "download", "requested", "clearing", "cache")], [[], None, False, False, 0])
    self.live.put("deviceState", {"chestnutPresent": True})
    self.assertEqual([source["label"] for source in self.show()["sources"]], ["Small models", "Big models"])
    self.assertEqual(self.get("/api/models").status, 401)

  def test_the_model_in_use(self):
    chosen = next(b for b in get_cached_bundles(self.params, "qcom") if b.displayName == "Middle")
    self.params.put("ModelManager_ActiveBundle", chosen.to_dict(), block=True)
    small = self.show()["sources"][0]
    self.assertEqual((small["chosen"], small["default"]["chosen"]), ("Middle", False))
    self.assertEqual([model["chosen"] for model in small["folders"][0]["models"]], [False, True])
    os.makedirs(Paths.model_root(), exist_ok=True)
    with open(os.path.join(Paths.model_root(), "a_model.bin"), "wb") as f:
      f.write(b"x" * 2500)
    self.assertEqual(self.show()["cache"], 2500)

  def test_choosing_asks_the_devices_own_manager(self):
    self.assertEqual(self.do("choose", ref="ref-of-newest").status, 200)
    self.assertEqual((self.stored("ModelManager_DownloadRef"), self.show()["requested"]), (b"ref-of-newest", True))
    assert self.notes[-1].endswith("model asked for: ref-of-new")
    for ref in ("ref-of-nothing", "ref-of-fromlater", "", None, 7, ["ref-of-newest"]):
      self.refused(self.do("choose", ref=ref), 400, "isn't on the device's list")
    self.assertEqual(self.stored("ModelManager_DownloadRef"), b"ref-of-newest")
    self.assertEqual(self.do("cancel").status, 200)
    self.assertIsNone(self.stored("ModelManager_DownloadRef"))

  def test_back_to_the_default(self):
    chosen = get_cached_bundles(self.params, "qcom")[0]
    self.params.put("ModelManager_ActiveBundle", chosen.to_dict(), block=True)
    for source in ("usbgpu", "", None):
      self.refused(self.do("default", source=source), 400, "no default was named")
    self.assertIsNotNone(self.stored("ModelManager_ActiveBundle"))
    self.assertEqual(self.do("default", source="qcom").status, 200)
    self.assertIsNone(self.stored("ModelManager_ActiveBundle"))

  def test_the_lists_and_the_cache(self):
    for key in models.SYNC_KEYS:
      self.params.put(key, 12345, block=True)
    self.assertEqual(self.do("refresh").status, 200)
    self.assertEqual([self.stored(key) for key in models.SYNC_KEYS], [b"0", b"0"])
    self.assertEqual(self.do("clear").status, 200)
    self.assertEqual((self.stored("ModelManager_ClearCache"), self.show()["clearing"]), (b"1", True))
    self.refused(self.do("anything"), 400, "isn't something to do with models")

  def test_favorites(self):
    self.assertEqual(self.do("favorite", ref="ref-of-middle", on=True).status, 200)
    self.assertEqual(self.do("favorite", ref="ref-of-oldest", on=True).status, 200)
    self.assertEqual(self.do("favorite", ref="ref-of-oldest", on=True).status, 200)  # once is enough
    self.assertEqual(self.stored("ModelManager_Favs"), b"ref-of-middle;ref-of-oldest")
    self.assertEqual([m["favorite"] for folder in self.show()["sources"][0]["folders"] for m in folder["models"]], [False, True, False, True])
    self.assertEqual(self.do("favorite", ref="ref-of-middle", on=False).status, 200)
    self.assertEqual(self.stored("ModelManager_Favs"), b"ref-of-oldest")
    self.refused(self.do("favorite", ref="ref-of-nothing", on=True), 400, "isn't on the device's list")
    self.onroad()  # a mark of the menu's own, so the manager isn't asked for anything
    self.assertEqual(self.do("favorite", ref="ref-of-oldest", on=False).status, 200)
    self.assertEqual(self.stored("ModelManager_Favs"), b"")

  def test_only_while_offroad(self):
    self.onroad()
    self.assertEqual(self.show()["reasons"], ["models change only while offroad"])
    for action, data in (("choose", {"ref": "ref-of-newest"}), ("default", {"source": "qcom"}), ("cancel", {}), ("refresh", {}), ("clear", {})):
      self.refused(self.do(action, **data), 409, "only while offroad")
    self.assertEqual([self.stored(key) for key in ("ModelManager_DownloadRef", "ModelManager_ClearCache", *models.SYNC_KEYS)], [None] * 4)
    self.assertEqual(self.notes, [])
    self.assertEqual(self.request("POST", "/api/models/clear", body="{}", content_type="application/json").status, 401)

  def test_only_while_openpilot_runs(self):
    self.live.put("managerState", {}, now=0.)  # the manager last reported long ago, so nothing would act on a request
    self.assertEqual(self.show()["reasons"], ["openpilot isn't running, so nothing would carry it out"])
    for action, data in (("choose", {"ref": "ref-of-newest"}), ("default", {"source": "qcom"}), ("cancel", {}), ("refresh", {}), ("clear", {})):
      self.refused(self.do(action, **data), 409, "openpilot isn't running")
    self.assertEqual([self.stored(key) for key in ("ModelManager_DownloadRef", "ModelManager_ClearCache", *models.SYNC_KEYS)], [None] * 4)
    self.assertEqual(self.do("favorite", ref="ref-of-newest", on=True).status, 200)  # a mark needs nobody

  def test_a_download_as_it_goes(self):
    def downloading(*files: dict[str, Any], status: str = "downloading") -> dict[str, Any] | None:
      self.live.put("modelManagerSP", {"selectedBundle": {"displayName": "Newest", "status": status,
                                                         "models": [{"artifact": {"downloadProgress": file}} for file in files]}})
      return self.show()["download"]

    files = ({"status": "cached", "progress": 100.}, {"status": "downloading", "progress": 50., "speed": 2e6}, {"status": "notDownloading"})
    self.assertEqual(downloading(*files), {"name": "Newest", "state": "downloading", "percent": 50., "speed": 2e6})
    self.assertEqual(downloading({"status": "downloaded"}, {"status": "verifying", "progress": 80.}),
                     {"name": "Newest", "state": "verifying", "percent": 90., "speed": 0.})
    self.assertEqual((downloading({"status": "downloading", "progress": 10., "canceling": True}) or {})["state"], "canceling")
    self.assertEqual(downloading(status="failed"), {"name": "Newest", "state": "failed", "percent": 0., "speed": 0.})
    for status in ("downloaded", "notDownloading"):
      self.assertIsNone(downloading({"status": "downloaded"}, status=status))
    self.assertEqual(downloading(), {"name": "Newest", "state": "downloading", "percent": 0., "speed": 0.})  # before its files are known

  def test_the_models_page_carries_them(self):
    listed = {page["id"]: page for page in self.get("/api/pages", session=self.session).json["pages"]}
    self.assertEqual((listed["models"]["block"], listed["maps"]["block"], listed["maps"]["sections"]), ("models", "maps", []))
    self.assertNotIn("block", listed["steering"])


COUNTRIES = {"US": {"full_name": "United States"}, "NL": {"full_name": "Netherlands"}, "CA": {"full_name": "Canada"}}
STATES = {"OH": {"full_name": "Ohio"}, "AK": {"full_name": "Alaska"}}


class TestMaps(ChangesTestCase):
  def setUp(self):
    super().setUp()
    self.live.put("managerState", {"processes": []})  # openpilot is running
    self.asked: list[str] = []
    self.online = True

    def fetch(url: str, timeout: float):
      self.asked.append(url)
      if not self.online:
        raise OSError("no route")
      return mock.Mock(json=lambda: COUNTRIES if url.endswith("nation_bounding_boxes.json") else STATES)

    patch = mock.patch.object(maps.requests, "get", side_effect=fetch)
    patch.start()
    self.addCleanup(patch.stop)

  def show(self) -> dict[str, Any]:
    answer = self.get("/api/maps", session=self.session)
    self.assertEqual(answer.status, 200)
    return answer.json

  def do(self, action: str, **data):
    return self.post(f"/api/maps/{action}", data, session=self.session)

  def test_nothing_chosen_yet(self):
    self.assertEqual(self.show(), {
      "reasons": [], "country": "", "country_name": "", "state": "", "state_name": "", "with_states": "US", "downloaded": None, "size": 0, "version": "",
      "downloading": False, "asked": False, "deleting": False, "unfinished": False, "total": 0, "done": 0})
    self.assertEqual(self.asked, [])  # looking asks nothing of the map service
    self.assertEqual(self.get("/api/maps").status, 401)

  def test_the_regions_come_from_the_map_service_once(self):
    regions = self.get("/api/maps/regions", session=self.session).json
    self.assertEqual(regions["countries"], [{"ref": "CA", "name": "Canada"}, {"ref": "NL", "name": "Netherlands"}, {"ref": "US", "name": "United States"}])
    self.assertEqual(regions["states"], [maps.ALL_STATES, {"ref": "AK", "name": "Alaska"}, {"ref": "OH", "name": "Ohio"}])
    self.assertEqual(self.get("/api/maps/regions", session=self.session).json, regions)
    self.assertEqual(len(self.asked), 2)
    assert all(url.startswith("https://raw.githubusercontent.com/pfeiferj/openpilot-mapd/") for url in self.asked)
    self.assertEqual(self.get("/api/maps/regions").status, 401)

  def test_without_the_map_service_it_says_so_and_asks_again_later(self):
    self.online = False
    self.refused(self.get("/api/maps/regions", session=self.session), 409, "is the device online?")
    self.refused(self.do("region", country="NL"), 409, "is the device online?")
    self.assertIsNone(self.stored("OsmLocationName"))
    self.online = True
    self.assertEqual(self.get("/api/maps/regions", session=self.session).status, 200)

  def test_choosing_a_country_downloads_its_maps(self):
    self.params.put("OsmStateName", "OH", block=True)
    self.params.put("OsmStateTitle", "Ohio", block=True)
    self.assertEqual(self.do("region", country="NL", state="OH").status, 200)
    self.assertEqual([self.stored(key) for key in ("OsmLocal", "OsmLocationName", "OsmLocationTitle", "OsmStateName", "OsmStateTitle", "OsmDbUpdatesCheck")],
                     [b"1", b"NL", b"Netherlands", None, None, b"1"])
    shown = self.show()
    self.assertEqual((shown["country"], shown["country_name"], shown["state"], shown["asked"]), ("NL", "Netherlands", "", True))
    assert self.notes[-1].endswith("maps asked for: Netherlands")

  def test_the_united_states_by_state(self):
    self.assertEqual(self.do("region", country="US", state="OH").status, 200)
    self.assertEqual([self.stored(key) for key in ("OsmLocationName", "OsmStateName", "OsmStateTitle", "OsmDbUpdatesCheck")], [b"US", b"OH", b"Ohio", b"1"])
    assert self.notes[-1].endswith("maps asked for: United States, Ohio")
    self.params.remove("OsmDbUpdatesCheck")
    self.assertEqual(self.do("region", country="US", state="All").status, 200)
    self.assertEqual((self.stored("OsmStateName"), self.stored("OsmStateTitle")), (b"All", maps.ALL_STATES["name"].encode()))

  def test_a_region_has_to_be_on_the_list(self):
    for data, words in (({"country": "XX"}, "that country"), ({}, "that country"), ({"country": 7}, "that country"),
                        ({"country": "Netherlands"}, "that country"), ({"country": "US"}, "that state"),
                        ({"country": "US", "state": "ZZ"}, "that state"), ({"country": "US", "state": None}, "that state")):
      self.refused(self.do("region", **data), 400, words)
    self.assertEqual([self.stored(key) for key in ("OsmLocal", "OsmLocationName", "OsmStateName", "OsmDbUpdatesCheck")], [None] * 4)

  def test_downloading_again_and_deleting(self):
    self.refused(self.do("download"), 400, "choose a region first")
    self.params.put("OsmLocationName", "NL", block=True)
    self.assertEqual(self.do("download").status, 200)
    self.assertEqual(self.stored("OsmDbUpdatesCheck"), b"1")
    self.assertEqual(self.do("delete").status, 200)
    self.assertEqual((self.stored("Mapd_ClearCache"), self.show()["deleting"]), (b"1", True))
    self.refused(self.do("anything"), 400, "isn't something to do with maps")

  def test_a_download_as_it_goes(self):
    self.params.put("OSMDownloadProgress", {"total_files": 40, "downloaded_files": 10}, block=True)
    shown = self.show()
    self.assertEqual((shown["total"], shown["done"], shown["downloading"], shown["unfinished"]), (40, 10, False, True))
    with mock.patch.object(maps, "_memory", return_value=self.params):  # where the manager keeps what it is doing
      self.params.put("OSMDownloadLocations", {"nations": ["NL"], "states": []}, block=True)
      shown = self.show()
      self.assertEqual((shown["downloading"], shown["unfinished"]), (True, False))
      for action, data in (("region", {"country": "NL"}), ("download", {}), ("delete", {})):  # one thing at a time
        self.refused(self.do(action, **data), 409, "being downloaded")
    self.params.put("OSMDownloadProgress", {"total_files": 40, "downloaded_files": 40}, block=True)
    self.params.remove("OSMDownloadLocations")
    self.assertEqual(self.show()["unfinished"], False)
    for progress in ([40, 10], {"total_files": "many", "downloaded_files": None}, {"total_files": -4}, {}):  # no usable counts
      self.params.put("OSMDownloadProgress", progress, block=True)
      shown = self.show()
      self.assertEqual((shown["total"], shown["done"], shown["unfinished"]), (0, 0, False))

  def test_what_is_on_the_device(self):
    folder = os.path.join(Paths.mapd_root(), "offline", "53", "6")
    os.makedirs(folder)
    for name, size in (("a", 1000), ("b", 234)):
      with open(os.path.join(folder, name), "wb") as f:
        f.write(b"x" * size)
    self.params.put("OsmDownloadedDate", str(datetime.datetime(2026, 3, 1, 12, 30, tzinfo=datetime.UTC).timestamp()), block=True)
    self.params.put("MapdVersion", "v1.2.3", block=True)
    shown = self.show()
    self.assertEqual((shown["size"], shown["version"]), (1234, "v1.2.3"))
    self.assertRegex(shown["downloaded"], r"^2026-03-01 12:30 UTC \(\d{2,} days ago\)$")
    for stamp in ("not a time", "0", "-5", "nan", "inf", "1e30"):
      self.params.put("OsmDownloadedDate", stamp, block=True)
      self.assertIsNone(self.show()["downloaded"], stamp)

  def test_how_old_the_maps_are(self):
    day = 24 * 60 * 60
    for ago, said in ((60, " (less than a day ago)"), (day - 60, " (less than a day ago)"), (day + 60, " (1 day ago)"), (2 * day - 60, " (1 day ago)"),
                      (2 * day + 60, " (2 days ago)"), (400.5 * day, " (400 days ago)"), (-day, "")):  # a clock that was ahead gives no age
      at = datetime.datetime.now(datetime.UTC).timestamp() - ago
      self.params.put("OsmDownloadedDate", str(at), block=True)
      self.assertEqual(self.show()["downloaded"], f"{datetime.datetime.fromtimestamp(at, tz=datetime.UTC):%Y-%m-%d %H:%M} UTC{said}", ago)

  def test_only_while_offroad(self):
    self.params.put("OsmLocationName", "NL", block=True)
    self.onroad()
    self.assertEqual(self.show()["reasons"], ["maps change only while offroad"])
    for action, data in (("region", {"country": "CA"}), ("download", {}), ("delete", {})):
      self.refused(self.do(action, **data), 409, "only while offroad")
    self.assertEqual([self.stored(key) for key in ("OsmLocationName", "OsmDbUpdatesCheck", "Mapd_ClearCache")], [b"NL", None, None])
    self.assertEqual((self.notes, self.asked), ([], []))

  def test_only_while_openpilot_runs(self):
    self.params.put("OsmLocationName", "NL", block=True)
    self.live.put("managerState", {}, now=0.)  # the manager last reported long ago, so nothing would act on a request
    self.assertEqual(self.show()["reasons"], ["openpilot isn't running, so nothing would carry it out"])
    for action, data in (("region", {"country": "CA"}), ("download", {}), ("delete", {})):
      self.refused(self.do(action, **data), 409, "openpilot isn't running")
    self.assertEqual([self.stored(key) for key in ("OsmLocationName", "OsmDbUpdatesCheck", "Mapd_ClearCache")], [b"NL", None, None])
    self.assertEqual((self.notes, self.asked), ([], []))
