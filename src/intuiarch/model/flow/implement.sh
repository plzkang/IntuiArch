#!/usr/bin/env bash
# Input design.sv in a private, empty build folder. Outputs stay in this folder.
set -eu -o pipefail
: "${PLATFORM:?absolute path to the frozen IHP SG13G2 directory}"
: "${TOP:?DUT top module}"
export PERIOD_NS=20
here=$(cd "$(dirname "$0")" && pwd)
timeout --foreground 3600 yosys -c "$here/../ihp/synth.tcl" > synth.log 2>&1
timeout --foreground 3600 openroad -no_init -no_splash -threads 3 -exit "$here/route.tcl" > route.rpt 2>&1
grep -q '^INTUIARCH_ROUTED' route.rpt
timeout --foreground 300 sta -no_init -no_splash -exit "$here/../ihp/timing.tcl" > timing.rpt 2>&1
grep -q '^INTUIARCH_STA_DONE' timing.rpt
