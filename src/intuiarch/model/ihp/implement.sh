#!/usr/bin/env bash
# Input design.sv in a private, empty build folder. Outputs stay in this folder.
set -eu -o pipefail
: "${PLATFORM:?absolute path to the frozen IHP SG13G2 directory}"
: "${TOP:?DUT top module}"
export PERIOD_NS=20
here=$(cd "$(dirname "$0")" && pwd)
timeout 900 yosys -c "$here/synth.tcl" > synth.log 2>&1
timeout 3600 openroad -no_init -no_splash -threads 3 -exit "$here/route.tcl" > route.rpt 2>&1
grep -q '^INTUIARCH_ROUTED' route.rpt
timeout 300 sta -no_init -no_splash -exit "$here/timing.tcl" > timing.rpt 2>&1
grep -q '^INTUIARCH_STA_DONE' timing.rpt
