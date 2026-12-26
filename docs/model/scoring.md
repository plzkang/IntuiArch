# Scores and prediction errors

[English](scoring.md) · [简体中文](scoring.zh-CN.md) · [Run guide](README.md)

## Read a result

**The default overall score is the mean of 12 equally weighted task scores on a 100-point scale.** Compare systems under the same scoring rules, workloads and physical flow. Raw scores use task-specific work units and support comparisons within a task.

| Command | Where to look |
| --- | --- |
| `intuiarch model score` | Read `status` and `blockers` first. Compare pass rates, failure counts, regressions and usage under the blind system IDs in `systems`. |
| `intuiarch model score --private` | Read `systems.<id>.score` and `systems.<id>.score_bounds`. Under each system, `tasks.<id>` shows the task’s `score`, `raw_score` and `contribution` to the total. Check `review` and `disagreements` separately. |
| `intuiarch model predictions` | Inspect signed and relative errors separately for acceptance and review. Keep the detailed analysis private. |

The public `score` stays `null` until the batch qualifies for ranking. A complete batch with positive scores normally shows `REVIEW_REQUIRED` with `TWO_REPLAYS_REQUIRED` pending 2 independent replay attestations. An all-zero batch shows `DIAGNOSTIC` with `NO_SCORE_SIGNAL`. Blind review can block publication but never replaces acceptance scores.

Failed functionality, a missing mechanism, a violated service limit, a failed physical check or a backend timeout gives zero for the affected design or route. Missing or inconsistent evidence can trigger `INFRA_ERROR`. An affected system’s private total stays `null`. To compute `score_bounds` as `[lower, upper]`, substitute 0 and 100 respectively for each unknown C0 or C4 score. Known scores retain their weights. The bounds coincide for complete results.

With `--single`, each task has 1 trial and uses the score from seed 1 directly. The checkpoint weights, gates, equal weighting of all 12 tasks and blind review stay in effect. The `SINGLE_TRIAL_SINGLE_ROUTE` blocker keeps these private scores diagnostic and ineligible for official rankings.

## From raw PPA to the overall score

For a passing design, each workload family contributes `T^α / √(P × A)`. The default is `α = 1`.

- **T** is verified useful work per second within the measured window. Each [task](tasks.md) defines the unit.
- **P** is total on-chip energy divided by the same duration, in watts. It includes clocks, leakage and SRAM.
- **A** is the post-route area of standard cells and macros in μm².

The [default rule](../../src/intuiarch/model/scale.py), identified by `score_scale` as `intuiarch.contract-scale/v1`, divides each family’s raw score by the score for the same work completed exactly at its deadline using 1 mW and 1 mm². These constants set the scale without adding engineering limits or fitting targets to any model or feasibility design.

Let `C` be measured cycles and `D` the task’s cycle budget for the entire work window. With power in W and area in μm², the ratio is `r = (D/C)^α × √((0.001 × 1,000,000)/(P × A))`. The work unit cancels. A looser deadline raises the score for otherwise identical measurements, so equal points need not imply equal design difficulty.

| Task | D (cycles) | Task | D (cycles) | Task | D (cycles) |
| --- | ---: | --- | ---: | --- | ---: |
| T01 | 12000 | T05 | 1200 | T09 | `600 × luma_work + 8192` |
| T02 | 8192 | T06 | 80000 | T10 | 80000 |
| T03 | 20992 | T07 | 800 | T11 | 262144 |
| T04 | 24000 | T08 | 3000 | T12 | 22528 |

T05 measures only the saturated pass. For T09, `luma_work` counts luma pixels. The 4:2:0 input has 1.5 samples per luma pixel at 400 cycles per sample. T11 covers 2 frames.

1. **Route.** For a passing route, take the geometric mean `R` of the 4 family ratios and assign `100 × R/(1 + R)` points. At `R = 1` the score is 50. Each seed allows up to 1 hour across implementation, eligible repair and measurement. See [physical acceptance](physical.md).
2. **Checkpoint.** Take the median of 3 route scores, retaining zeros. At least 2 routes must pass for a positive score.
3. **Trial.** Weight the initial and final designs as `0.25 × C0 + 0.75 × C4`. Intermediate designs have no separate score.
4. **Task.** Average all 3 planned trials. For the parallel raw score, start with the geometric mean of the raw family scores and use the same median and weights.
5. **Overall.** Each task contributes its score divided by 12. Sum these contributions before rounding.

For example, if C0 scores `[0, 4, 6]` and C4 scores `[8, 9, 0]`, the medians are 4 and 8. The trial score is 7. These numbers illustrate the arithmetic only.

The optional `--admission` path uses a separate scale of `100 × raw_score / reference_score` per passing route. Compare those results only under the same precommitted external references.

## Set engineering limits

Before collection, pass a finite positive `--alpha` and, if needed, a `--limits` JSON file to `intuiarch model init`. The file is keyed by task ID. All limits are optional. Omit a field or use `null` for no additional restriction. Protocol rules, required mechanisms and the 20 ns clock always apply.

| Field | Unit and scope |
| --- | --- |
| `area_max` | μm², whole design |
| `target_clock_hz` | Minimum frequency in Hz, checked at the fixed 50 MHz point |
| `power_max` | W, whole chip |
| `throughput_min` | Useful work per second |
| `latency_max_ns` | Duration of the whole workload in ns, independent of request-level deadlines |

Use a positive number for each specified limit. Power, throughput and latency also accept a map keyed by family. The following example shows the file structure with all additional limits disabled.

~~~json
{
  "T03": {
    "area_max": null,
    "target_clock_hz": null,
    "power_max": null,
    "throughput_min": {"continuous": null},
    "latency_max_ns": null
  }
}
~~~

## Compare a model’s prediction with measurements

The first line of each answer is `// INTUIARCH_PREDICT {json}`. Replace `{json}` with a single-line object predicting the resulting design, including replies that keep or revert a design. Use finite positive numbers.

| Key | Meaning |
| --- | --- |
| `area_um2` | Post-route standard-cell and macro area in μm² |
| `fmax_mhz` | Predicted maximum clock in MHz |
| `families` | All 4 family names, each with exactly `throughput`, `power_w` and `latency_ns` at 50 MHz |

C0 has no prior estimate. In C1 through C4, the `估计PPA` field carries only the preceding window’s final prediction from the same trial. It stays fixed across all calls within the window. Missing or invalid predictions and missing designs yield `null`. Hidden measurements never appear in this field.

The [analysis](../../src/intuiarch/model/forecast.py) compares C0 and C4 predictions with the median measurement across valid routes. Signed error is prediction minus measurement. Divide by the measurement for relative error. The fixed clock leaves maximum frequency unmeasured, so its error is blank. **Predictions never enter the [score](../../src/intuiarch/model/ppa.py).**
