# Functional and stress tests

[English](stress.md) · [简体中文](stress.zh-CN.md)

[Model guide](README.md) · [Prove task feasibility](validation.md) · [Physical acceptance criteria](physical.md)

Each task uses four regular workload families for functional checks and PPA measurement. Stress tests reset the design separately and vary dependencies, arbitration timing or boundary values within the same protocol. A stress failure affects functional acceptance. Its cycles, work and power stay outside the four measurement windows.

## List the available cases

After installing IntuiArch, you can list the test profiles without a model account, technology files or RTL. The output maps each profile to the regular workload family whose protocol it uses.

~~~sh
intuiarch model stress
intuiarch model stress T05
~~~

For example, T05's `tenant_burst` checks whether an eligible tenant can miss 12 consecutive transfers. The `random_tenants` profile varies burst lengths, tenant order and the positions of two fences while preserving each tenant's request count.

## Test your RTL

Follow the [Model guide](README.md) to prepare the technology directory `$tech` and simulation tools. Run the examples from the repository root with your design in `designs/T05/design.sv`. Each directed profile runs once. Profiles beginning with `random_` use consecutive seeds starting at `--seed`.

~~~sh
intuiarch model stress T05 --rtl designs/T05/design.sv --tech "$tech" \
  --batch runs/stress-t05 --seed 0 --random-count 32
~~~

Inspect `counts` and `rows` in `runs/stress-t05/summary.json`. Each row includes the task, profile, seed, status and report digest. This T05 run has 33 cases. A standalone sweep retains every scheduled result, including failures followed by successes.

- **Verify existing evidence** by appending `--offline` to the original command. IntuiArch rebuilds the inputs from the locked configuration and verifies the evidence without invoking the simulator.
- **Rerun one case** by selecting the profile and seed from the failing row and choosing a new output directory. This example reruns the random tenant test with seed 7.

~~~sh
intuiarch model stress T05 --rtl designs/T05/design.sv --tech "$tech" \
  --profile random_tenants --seed 7 --random-count 1 --batch runs/t05-seed7
~~~

For all 12 tasks, provide `designs/T01/design.sv` through `designs/T12/design.sv`. The next command runs 15 directed cases and 12 random profiles with 3 seeds each, totaling 51 cases.

~~~sh
intuiarch model stress --designs designs --tech "$tech" --batch runs/stress-all \
  --seed 0 --random-count 3 --jobs 3
~~~

## Coverage by task

| Task | Directed case | Random variation |
| --- | --- | --- |
| T01 | Eight distinct sources and 64-bit store forwarding with the high bit set | Registers, addresses, data sources and downstream dependencies |
| T02 | Multiply or XOR before READY to exercise out-of-order replies | Instructions before barriers, prefetch positions, branch masks and strides |
| [T03 (Chinese)](T03.zh-CN.md) | Accuracy after accumulating 127 small attention weights | Cancellation, reissue, session length, page tables, masks and reply delay |
| T04 | Intersecting branches, clipping boundaries and far-subtree pruning | Tree shape, triangles, rotations, translations and rays |
| T05 | Fairness when an eligible tenant misses consecutive transfers | Bursts of 8 to 16 requests, tenant order and two fence positions |
| T06 | Cross-block appends with separated free blocks | Free block positions, live page counts and layout |
| [T07 (Chinese)](T07.zh-CN.md) | Changing priorities, head-of-line blocking on both inputs and simultaneous output marking | Packet length, tenant, flow, route, grants and weight changes |
| T08 | Correct sequence number with two adjacent corrupted payload bits | Sequence wraparound, replay, loss, pauses and flow IDs |
| T09 | Bypass when a stripe starts with pixel value 1023 | First frame width and extreme boundary pixels in both frames |
| T10 | Zero channel and rounding of positive and negative half units | Correlated columns, phases, outlier rows and noise |
| T11 | Candidate count across the cutoff, ties and a late strong peak | 63, 64, 65 or 96 targets and calibration changes |
| [T12](T12.zh-CN.md) (Chinese) | A single price level totaling 7936 and repeated decrements to hot orders | Order lifetimes, reordered dual feeds, snapshots and late duplicates |

See the generators for [T01–T04](../../src/intuiarch/model/stress_01_04.py), [T05–T08](../../src/intuiarch/model/stress_05_08.py) and [T09–T12](../../src/intuiarch/model/stress_09_12.py). The [software transaction check](../../scripts/ihp/check_stress.py) lets you exercise a generator and judge without RTL. It verifies only that a corresponding transaction sequence can pass each generated case.

## Interpret coverage

In a scored batch, acceptance and review each use precommitted inputs. Both run the four families first, then each directed case and one seed for each random profile, stopping at the first failure. A [feasibility proof](validation.md) uses a larger public matrix and eight additional checks. The model receives no hidden results during its public feedback windows.

A random seed changes only what the generator allows. For example, T09 varies widths and boundary pixels while keeping the same intensity formula. To assess coverage, compare a valid trace with one that violates a single rule and check that the judge distinguishes them. Independent model trials measure variation in solutions. Routing seeds measure variation in physical implementation. Neither estimates the error rate on untested scenarios.
