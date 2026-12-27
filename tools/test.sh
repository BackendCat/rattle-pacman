#!/bin/sh
set -eu
unset CDPATH
cd "$(dirname "$0")/.."
: "${TMPDIR:=/tmp}"
export TMPDIR
export RP_SOURCE="$PWD" RP_DECIDE="$PWD/placing/decide" RP_PLANNER="$PWD/solving/planner"
python3 -IB -m unittest discover -s tests
python3 -B -m unittest discover -s solving/tests
python3 -IB -m unittest discover -s placing/tests
