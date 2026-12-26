#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ -x .venv/bin/python ]; then
  PYTHON=.venv/bin/python
else
  PYTHON=../../vai-weilliptic/.venv/bin/python
fi
exec "$PYTHON" ap_server.py --open "$@"
