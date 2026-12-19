#!/bin/sh
# No household credentials, live voice sessions or device actions.
set -eu
cd "$(dirname "$0")/../.."
export JARVIS_FAST_TOOLS_CONFIG=off
export PYTHONPATH="$PWD/Shared:$PWD/Bridge${PYTHONPATH:+:$PYTHONPATH}"
python3 -m unittest discover -s Shared/fast_tools/tests -v "$@"
