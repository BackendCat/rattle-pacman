#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
export RP_SOURCE="$PWD" RP_DECIDE="$PWD/placing/decide" RP_PLANNER="$PWD/solving/planner"
python3 -IB -m unittest discover -s tests
python3 -IB -c 'import sys, unittest; sys.path.insert(0, sys.argv[1]); unittest.main(argv=["unittest", "discover", "-s", "solving/tests"])' "$PWD"
python3 -IB "$PWD/placing/tests/test_isolation.py"
