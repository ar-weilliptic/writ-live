#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Set up Python 3.12 in this folder first. See README.md for the two setup commands."
  exit 1
fi
exec .venv/bin/python ap_server.py --port 8816 --open --lab "$@"
