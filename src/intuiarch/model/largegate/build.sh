#!/usr/bin/env bash
set -euo pipefail
if [[ $# != 1 ]]; then
  echo "usage: bash build.sh OUTPUT_DIRECTORY" >&2
  exit 2
fi
here=$(cd -- "$(dirname -- "$0")" && pwd -P)
base=$(dirname "$(dirname "$(readlink -f "$(command -v iverilog-vpi)")")")
mkdir -p -- "$1"
g++ -O3 -std=c++17 -Wall -Wextra -fPIC -shared -I"$base/include/iverilog" \
  "$here/largegate.cc" -o "$1/largegate.vpi"
