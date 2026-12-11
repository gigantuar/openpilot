#!/usr/bin/env bash
# Starts CactiConfig: a web page for this device's settings, served on its Wi-Fi address until Ctrl-C.
# Run it over SSH:
#
#   /data/openpilot/cacticonfig.sh
#
# It prints the address to open and the token to give. Options: --help.
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PYTHONPATH="$DIR${PYTHONPATH:+:$PYTHONPATH}"

PYTHON=/usr/local/venv/bin/python3  # the device's own
[ -x "$PYTHON" ] || PYTHON=python3
exec "$PYTHON" -m openpilot.sunnypilot.cacticonfig "$@"
