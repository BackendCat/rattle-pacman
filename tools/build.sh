#!/bin/sh
# Run from any directory with a bootstrapped Rattle checkout.
set -eu
unset CDPATH
cd "$(dirname "$0")/.."
if [ ! -x .cache/upstream/rattle/build/rattle ]; then
    echo "Expected a bootstrapped compiler at .cache/upstream/rattle/build/rattle. See README.md." >&2
    exit 1
fi
bazel build "$@" //...
install -m 755 bazel-bin/cli/kernel rp/kernel
install -m 755 bazel-bin/solving/planner solving/planner
install -m 755 bazel-bin/placing/decide placing/decide
