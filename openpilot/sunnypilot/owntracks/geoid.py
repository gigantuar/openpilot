"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Geoid height from the EGM96 model, to turn the GPS receiver's height above the
WGS 84 ellipsoid into altitude above sea level. See openpilot/third_party/egm96.
"""
import math
import os
import zlib

import numpy as np

from openpilot.common.basedir import BASEDIR

GRID_PATH = os.path.join(BASEDIR, "openpilot", "third_party", "egm96", "egm96_30min.bin")
STEP = 0.5  # degrees
ROWS, COLS = 361, 720  # latitude 90 to -90, longitude 0 to 359.5 east


class Geoid:
  def __init__(self, path: str = GRID_PATH):
    with open(path, "rb") as f:
      delta = np.frombuffer(zlib.decompress(f.read()), dtype="<i2").reshape(ROWS, COLS)
    self._grid = np.cumsum(delta.astype(np.int32), axis=1) / 100.0  # meters

  def height(self, lat: float, lon: float) -> float:
    """Geoid height in meters (sea level minus ellipsoid) at a point, by bilinear interpolation."""
    if not (math.isfinite(lat) and math.isfinite(lon)) or abs(lat) > 90:
      raise ValueError("invalid position")
    y = (90.0 - lat) / STEP
    x = (lon % 360.0) / STEP
    y0 = min(int(y), ROWS - 2)
    x0 = int(x) % COLS
    x1 = (x0 + 1) % COLS
    fy, fx = y - y0, x - int(x)
    g = self._grid
    return float(g[y0, x0] * (1 - fy) * (1 - fx) + g[y0, x1] * (1 - fy) * fx +
                 g[y0 + 1, x0] * fy * (1 - fx) + g[y0 + 1, x1] * fy * fx)

  def sea_level_altitude(self, lat: float, lon: float, ellipsoid_height: float) -> float:
    return ellipsoid_height - self.height(lat, lon)
