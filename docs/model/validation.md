# Prove task feasibility with your own RTL

[English](validation.md) · [简体中文](validation.zh-CN.md)

[Model guide](README.md) · [Stress tests](stress.md) · [Physical acceptance criteria](physical.md)

One RTL design can establish that a task has a solution. It must pass all public functional, microarchitectural and service requirements, then complete a qualifying physical implementation and power measurement. All evidence must refer to the same source. The design and its PPA have no role in model ranking, threshold selection or score normalization.

You can run these checks without a model account. To investigate a particular corner case, start with [`intuiarch model stress`](stress.md).

## 1. Prepare the design and technology

Use Bash at the repository root. Follow the [Model guide](README.md) to install the tools and technology files required by the flow lock. Set `tech` to the technology directory. For this T02 example, put your design in `designs/T02/design.sv`. Start with a fresh evidence directory and run the remaining steps in the same shell.

~~~sh
export PYTHONPATH="$PWD/src" PYTHONDONTWRITEBYTECODE=1
umask 077
bundle=runs/proof
t=T02
base="$bundle/$t"
rtl="$base/design.sv"
mkdir -p "$base"
cp "designs/$t/design.sv" "$rtl"
cp src/intuiarch/model/common.lock.json "$bundle/flow.lock.json"
~~~

## 2. Check functionality and microarchitecture

~~~sh
python3 scripts/ihp/proof_functional.py "$t" --rtl "$rtl" --tech "$tech" --batch "$base/checks"
~~~

Check `status` and `coverage` in `checks/summary.json`. For failures, find the case and seed in `checks/defects.json` and the individual results in `checks/receipts.jsonl`. Use a new evidence directory after changing RTL. Review the source as well to confirm that it implements the required mechanisms.

The [public test matrix](../../scripts/ihp/proof_functional.py) has the following totals across 12 tasks. A single task runs only its own cases.

| Category | Scope | Cases |
| --- | --- | ---: |
| Regular | Four workload families per task with seeds 0, 1 and 123 | 144 |
| Directed | Two cases for T02, three for T07 and one for each remaining task | 15 |
| Constrained random | One random profile per task with seeds 0 through 31 | 384 |

## 3. Run the additional checks

Six tasks require eight additional checks. The following commands select the correct scripts from `t`. Other tasks can proceed directly to physical measurement.

~~~sh
args=(--rtl "$rtl" --tech "$tech")
case "$t" in
  T01|T02|T12) python3 scripts/ihp/review_cases.py "$t" "${args[@]}" --batch "$base/review" ;;
  T05) python3 scripts/ihp/review_refresh.py "${args[@]}" --batch "$base/review" ;;
  T07) python3 scripts/ihp/review_switch.py "${args[@]}" --batch "$base/review" ;;
  T09) python3 scripts/ihp/review_restoration.py "${args[@]}" --batch "$base/review" ;;
esac
if [[ "$t" == T12 ]]; then
  python3 scripts/ihp/review_order_bank.py "${args[@]}" --batch "$base/bank/same"
  python3 scripts/ihp/review_order_bank.py "${args[@]}" --batch "$base/bank/spread" --spread
fi
~~~

| Task | What the check exercises |
| --- | --- |
| T01 | Forwarding from an unretired store of zero. |
| T02 | Independent recovery of nested branches across warps. |
| T05 | Bank parallelism when a refresh coincides with a fence. |
| [T07 (Chinese)](T07.zh-CN.md) | Arbitration on the actual packet start cycle as tenant weights alternate. |
| T09 | Throughput and latency under continuous SGRPROJ restoration. |
| [T12](T12.zh-CN.md) (Chinese) | Concentrated updates at one bid price, then two workloads that differ only in the mapping of hot order IDs. |

## 4. Implement and measure

After all functional checks pass, use the four-family report from regular seed 0 and run the [common physical flow](physical.md) with routing seed 1. A proof requires one qualifying layout. Scored model evaluations use three routing seeds.

~~~sh
report="$base/checks/measurements/basic/0/report.json"
python3 scripts/ihp/fixed_flow_v4.py --tech "$tech" --lock "$bundle/flow.lock.json" \
  --task "$t" --rtl "$rtl" --report "$report" --route 1 --out "$base/physical"
~~~

## 5. Verify offline

The [verifier](../../scripts/ihp/verify_common.py) reads the source, functional checks, additional cases and post-route measurements. It checks transactions, power connections, timing and power without launching EDA tools. Keep the original files and avoid symlinks in the evidence directory.

~~~sh
python3 scripts/ihp/verify_common.py --bundle "$bundle" --tech "$tech" "$t"
~~~

For one task, `status=PASS` confirms that its evidence passed. The field `complete=false` indicates partial suite coverage. For the full suite, repeat the steps in separate T01 through T12 subdirectories of the same `bundle`, then omit the task argument.

~~~sh
python3 scripts/ihp/verify_common.py --bundle "$bundle" --tech "$tech"
~~~

A complete pass requires both `status=PASS` and `complete=true`. Expect `regular_and_stress=543` and `additional=8`, totaling 551 functional cases. The field `gate_families=48` counts the four gate-level windows per task separately. The proof covers the tested inputs and technology conditions.
