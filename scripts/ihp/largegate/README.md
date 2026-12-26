# Check post-route switching activity and power

The [measurement worker](../../../src/intuiarch/model/largegate/measure.py) runs four-state gate simulation and OpenSTA on one routed IHP SG13G2 design. Use it to inspect a measurement or reproduce a power estimate for one workload seed. For a scored Model batch, use `intuiarch model adjudicate` and `intuiarch model verify` so all routing seeds, time limits and evidence checks apply.

## Measure a routed design

Run Bash from the repository root with Python 3.11+, Icarus Verilog and its VPI headers, a C++17 compiler and OpenSTA. Set `tech` to the IHP directory installed with [the platform installer](../install.sh). Supply a completed IntuiArch build and a matching functional report. The task, RTL digest and four passing workload families must agree.

This example uses a T03 proof generated in `runs/proof`. Set `step` to the value of `selected` in the successful physical measurement's `result.json`. Use `base` for a first-pass implementation or `hold` for a successful hold repair. Choose a separate output directory to preserve the original measurement.

~~~bash
export PYTHONPATH="$PWD/src"
base=runs/proof/T03
step=base
build="$base/physical/$step/build"
report="$base/checks/measurements/basic/0/report.json"
args=(--task T03 --tech "$tech" --build "$build" --report "$report" --out runs/power-t03)
python3 -B -m intuiarch.model.largegate.measure "${args[@]}"
python3 -B -m intuiarch.model.largegate.measure "${args[@]}" --offline
~~~

The worker checks the build manifest, route, parasitics, constraints, setup, hold, DRC and electrical limits before simulation. To run one family at a time, append `--family NAME` to the measurement command and run the families sequentially.

## Read the results

| File | What to check |
| --- | --- |
| `measurement.json` | Binding to the original design, workload, route, technology, code and tools. |
| Per-family directories | Testbench, gate transactions, switching activity, SAIF and timing, annotation and power reports. |
| `route.json` | Combined measurements after all four families pass, or evidence of a transaction mismatch. |

Check the returned `status`. A single-family call can return `PARTIAL` while other families are pending. A mismatch with the RTL transcript produces `INSUFFICIENT_EVIDENCE`. Only a complete `PASS` result supports a four-family measurement.

Keep the original build, report, technology files and output together. The `--offline` command rechecks recorded transactions, activity windows, SAIF totals, timing, power and file digests without launching EDA tools. To remeasure independently, select a new output directory and omit `--offline`.

## Check one simulation window

For low-level diagnostics, provide a trusted single-family testbench with a 1 ns time unit as `tb`. Set `first` and `last` to the cycle indices in the workload's `activity_window`. Use the same `build` and `tech` as above. The wrapper requires a fresh working directory.

~~~bash
kernel="$PWD/scripts/ihp/largegate"
module="$PWD/runs/gate-module"
work="$PWD/runs/gate-window"
bash src/intuiarch/model/largegate/build.sh "$module"
build_dir=$(realpath "$build")
tech_dir=$(realpath "$tech")
driver=$(realpath "$tb")
(
  mkdir "$work" && cd "$work" || exit 1
  bash "$kernel/replay.sh" "$module" "$build_dir/netlist.v" "$build_dir/cells.v" \
    "$tech_dir" "$driver" "$first" "$last" > gate.log
)
~~~

Inspect `gate.log`, `events.saif`, `events.json` and `graph.json`. This command runs the simulation kernel alone. Use the measurement worker for a fresh OpenSTA power report.

## Measurement limits

Icarus runs the original driver. A VPI task evaluates the routed network at zero delay and updates flops and SRAM together from the previous stable state. At each timestamp, the final settled value determines the transition count. The driver uses three reset cycles and a 10 ns period. The worker doubles residence times for the 50 MHz measurement and preserves transition counts. OpenSTA uses routed SPEF and TT Liberty views.

The kernel supports flat, single-clock IntuiArch netlists with recognized functional cell models, positive clock buffers, tied-off asynchronous resets and supported single-port SRAM in normal mode. It rejects logic cycles, multiple drivers, gated clocks, unsupported cell or SRAM models and ambiguous rising-edge stimuli. The power estimate excludes glitches within a timestamp and SDF delays.

When the signoff report includes `Path Group: gated clock`, the measurement worker selects [full-netlist Icarus simulation](../../../src/intuiarch/model/largegate/gated.py) before running any family. The worker checks the transaction transcript and verifies that SAIF covers exactly the routed cell instances. This path uses the same route, time budget and OpenSTA checks. A kernel failure does not trigger a simulator change.

## IntuiArch Model scores

![GPT-6.3 Astra Max 58.77, GPT-6.2 Astra Max 51.93, GPT-6.1 Sol Max 34.61, Gemini 4 Neon XHigh 25.06, DeepSeek V4.1 Flash 1214 19.66, GPT-6 Luna Max 11.47.](../../../docs/assets/model-scores.png)

[How Model scores are calculated](../../../docs/model/scoring.md)
