# paho-mqtt (vendored)

Eclipse Paho MQTT Python client, version 2.2.0, unmodified.

- Source: `paho_mqtt-2.2.0-py3-none-any.whl` from PyPI, sha256 `3243630f7c2b05f71d1de8c6f59865eb04d3a59ae8c866e92377faed6753db4d`.
- Licence: EPL-2.0 OR BSD-3-Clause (the Eclipse Distribution License 1.0 is the BSD 3-Clause licence). Used here under the Eclipse Distribution License 1.0; see `LICENSE.txt`, `edl-v10` and `epl-v20`.
- Why vendored: Python packages on the device come from the OS image, and packages installed with pip are removed by OS updates. Shipping it in the repo means it arrives with every install.
- Used by `openpilot/sunnypilot/owntracks`, which adds this folder to the import path, because the package imports itself as `paho.mqtt`.

To update: replace the `paho/` folder and the licence files with those from the new wheel, and update the version and hash above.
