#!/usr/bin/env bash
# Run in a fresh work directory. Keep every caller-owned file outside.
set -euo pipefail
if [[ $# != 7 || ! "$6" =~ ^[0-9]+$ || ! "$7" =~ ^[0-9]+$ ]]; then
  echo "usage: bash replay.sh MODULE_DIR NETLIST CELLS TECHDIR TB FIRST LAST" >&2
  exit 2
fi
here=$(cd -- "$(dirname -- "$0")" && pwd -P)
module=$(cd -- "$1" && pwd -P)
if [[ ! -f "$module/largegate.vpi" ]]; then
  echo "missing largegate.vpi; call build.sh first" >&2
  exit 1
fi
for name in gate tb.sv; do
  if [[ -e "$name" || -L "$name" ]]; then
    echo "expected a fresh directory, found $name" >&2
    exit 1
  fi
done
python3 -B "$here/../../../src/intuiarch/model/largegate/prepare.py" "$2" "$3" "$4"
cp -- "$5" tb.sv
iverilog -g2012 -DFUNCTIONAL -s tb -o gate tb.sv facade.sv
vvp -n -M"$module" -mlargegate gate -none "+intuiarch_begin=$6" "+intuiarch_end=$7"
test -s events.saif && test -s events.json
