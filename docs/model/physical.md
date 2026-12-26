# From RTL to post-route PPA

[English](physical.md) · [简体中文](physical.zh-CN.md)

[Model guide](README.md) · [Functional and stress tests](stress.md) · [Prove task feasibility](validation.md)

Every design that passes the functional, microarchitectural and service requirements enters the same [physical flow](../../src/intuiarch/model/common.py). The [flow lock](../../src/intuiarch/model/common.lock.json) fixes tool versions and binary digests, technology files, placement settings, clock, gate simulation and report checks. For a scored batch, run `intuiarch model adjudicate` to perform the measurements and `intuiarch model verify` to verify them offline.

## Acceptance criteria

| Stage | What must pass |
| --- | --- |
| Synthesis and routing | Complete placement, clock tree synthesis, global routing and detailed routing on IHP SG13G2. The detailed router must report zero violations. |
| Power connections | OpenROAD checks VDD and VSS connectivity. Each SRAM supply port must have the required via coverage. |
| Timing and electrical limits | Verify parasitic extraction and constraint coverage. Standalone OpenSTA must report nonnegative setup and hold slack and no electrical violations at TT, 1.20 V, 25 °C and a 20 ns period. |
| Gate simulation | Run all four workload families on the same routed netlist. Each gate-level transaction trace must match its RTL trace byte for byte. |
| Power | Collect four-state switching activity during each family's work window, verify annotation coverage and measure power under the same timing conditions. |

The [placement script](../../src/intuiarch/model/flow/route.tcl) sizes the core from cell area and macro dimensions, orders macros by instance name, assigns pins and routes the design. The [supply checker](../../src/intuiarch/model/supply.py) compares macro types and counts in the DEF and netlist. For every LEF port of `VDD!`, `VDDARRAY!` and `VSS!`, it checks the location of Metal4 to Metal5 vias on the corresponding supply net.

## One hour per routing seed

Within a batch, each combination of **task, RTL digest and routing seed** has a 3600 second budget. Timing starts before the first synthesis and includes implementation, any permitted retry, gate simulation, activity collection and power estimation. Model responses and initial RTL verification have separate budgets.

- Acceptance and blind review share the sealed layout. Review measures activity with a fresh workload and inherits the elapsed time. Queueing between completed windows is free.
- The [timer](../../src/intuiarch/model/deadline.py) records each request, start time and final state. An interruption during an unfinished window consumes time. Restarting or switching inputs cannot reset the budget.
- If the route reaches its deadline or a tool reaches its shorter time limit, the seed receives `BUDGET_EXCEEDED` and scores zero.

## When a retry is allowed

A seed gets one fixed retry only if routing finished, the evidence is complete, **hold timing is the only failed check**, and the worst slack satisfies `−0.250 ns ≤ hold < 0 ns`. A hold slack of −0.120 ns qualifies if every other check passes. A simultaneous routing violation or slack of −0.251 ns rules out a retry.

The retry increases hold repair margins during placement and global routing. RTL, seed, clock, technology and final acceptance criteria stay fixed. A successful first attempt stands. If the retry still fails, the seed scores zero. Transaction mismatches, missing activity and anomalous power results cannot trigger another route.

Scored evaluations use three predetermined routing seeds, each with its own budget. If at least two pass, the [scorer](../../src/intuiarch/model/ppa.py) takes the median of all three scores, including any zero. Otherwise the checkpoint scores zero. Tool and evidence system failures block aggregation.

The signed-off timing report determines the gate simulator before any workload runs. Designs with `Path Group: gated clock` use four-state Icarus simulation of the full netlist for every family. Other designs use the accelerated simulator. Both paths check transactions, activity coverage and OpenSTA power reports. A simulation failure cannot switch simulators or reset the clock.

## Inspect the results

Start with the final `status` in each physical measurement's `result.json`. The fields `attempts`, `retries`, `recovered` and `elapsed_ns` record the checks, retry count, recovery outcome and cumulative time. Only a passing result supports using the layout identified by `selected` and its four family measurements.

OpenSTA can report several path groups for a single clock, including clock-gating checks. Each group must supply one minimum-delay path and one maximum-delay path. The lowest slack of each type across all groups must match the corresponding global summary. The checker also compares each group’s slack with every power-analysis window.

The [report checker](../../src/intuiarch/model/report_integrity.py) rereads completion markers, constraints, parasitic coverage, DRC, area and timing reports. Missing first-attempt evidence, conflicting values or inconsistent slack between the final layout and power windows invalidate verification. Offline verification checks the recorded evidence. Independent reproduction requires a fresh build in a new directory with the same flow.

Results cover one process corner and the rules supported by the router. [Four-state gate simulation](../../scripts/ihp/largegate/README.md) uses zero-delay activity. The power estimate excludes glitches, packaging and external memory energy. Voltage drop, electromigration, LVS and the complete foundry rule set require separate signoff.
