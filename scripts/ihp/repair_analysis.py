"""Offline sensitivity to a charge for each triggered hold repair.

This analysis consumes three authenticated common-flow routes for a single
checkpoint. It never schedules work or changes a locked score or trial.
"""
import argparse
from pathlib import Path
import sys

from intuiarch.model import common as fixed_flow
from report_integrity import verify_reports
from verify_common import ENGINES, PIN
from intuiarch.model import ppa
from intuiarch.protocol import encode, require
from intuiarch.evidence import read, sha


def analyze(verified, policy, *, retention):
    """Combine three verified fixed_flow.run results. No default charge."""
    require(type(retention) is float and 0.0 < retention < 1.0, "expected 0 < retention < 1")
    rows = list(verified)
    require(len(rows) == 3 and all(type(r["route"]) is int for r in rows)
            and sorted(r["route"] for r in rows) == [1, 2, 3], "expected three different seeds")
    for key in ("flow", "task", "source", "report"):
        require(all(row[key] == rows[0][key] for row in rows), f"mixed {key}")
    require(rows[0]["flow"] in ENGINES, "unknown flow")
    charged, runs = [], {}
    for row in sorted(rows, key=lambda r: r["route"]):
        steps = row["attempts"]
        require(type(row["retries"]) is int and 0 <= row["retries"] <= 1
                and len(steps) == row["retries"] + 1
                and [s["step"] for s in steps] == list(fixed_flow.STEPS[:len(steps)])
                and steps[-1]["retry"] is False and (row["status"] == steps[-1]["status"]
                    or row["status"] == "BUDGET_EXCEEDED" and row.get("timed_out") is True
                    or row["status"] == "INSUFFICIENT_EVIDENCE" and steps[-1]["status"]=="PASS"
                    and row.get("mismatch"))
                and row["initial_status"] == steps[0]["status"], "invalid repair history")
        if len(steps) == 2:
            require(steps[0]["status"] == "PHYSICAL_FAIL" and steps[0]["failed"] == ["hold"]
                    and steps[0]["retry"] is True, "invalid repair trigger")
            charged.append(row["route"])
        ok = row["status"] == "PASS"
        require(row["recovered"] is (ok and len(steps) == 2), "inconsistent recovery")
        if ok:
            require(row["selected"] == steps[-1]["step"] and not steps[-1]["failed"]
                    and row["physical"]["status"] == "PASS", "missing passing measurement")
            runs[str(row["route"])] = row["physical"]
        else:
            runs[str(row["route"])] = dict(status=row["status"])
    result = ppa.snapshot(dict(status="PASS", runs=runs), policy)
    factor = retention ** len(charged)
    score = result["score"]
    return dict(scope="analysis only", task=rows[0]["task"], source=rows[0]["source"],
                flow=rows[0]["flow"], status=result["status"], policy_sha256=sha(policy), triggered=charged,
                retention=retention, factor=factor, original=result,
                proposed_score=None if score is None else score * factor)


def replay(lock, task, tech, rtl, report, roots, policy, retention):
    """Use the physical verifier to reconstruct eligibility from the actual signoffs."""
    require(sha(lock) in ENGINES and len(roots) == 3, "need a pinned flow and three archives")
    results = [ENGINES[sha(lock)].run(lock, tech, rtl, task, report, i, root, offline=True)
               for i, root in enumerate(roots, 1)]
    for root, result in zip(roots, results, strict=True):
        verify_reports(root, result)
    return analyze(results, policy, retention=retention)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", required=True, type=Path)
    parser.add_argument("--task", required=True, choices=fixed_flow.TASKS)
    for name in ("tech", "rtl", "report", "policy"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--retention", required=True, type=float)
    parser.add_argument("routes", type=Path, nargs=3)
    args = parser.parse_args()
    answer = replay(read(args.lock), args.task, args.tech,
                    args.rtl, args.report, args.routes, read(args.policy), args.retention)
    sys.stdout.buffer.write(encode(answer))
