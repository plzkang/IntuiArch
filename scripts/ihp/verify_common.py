"""Recompute the evidence for one common-flow witness per task without invoking EDA."""
import argparse
from pathlib import Path
import sys

import certify
from intuiarch.model import common as fixed_flow, supply
import review_order_bank
import review_refresh
import review_restoration
from report_integrity import verify_reports
import review_cases
import review_switch
from intuiarch.model.macro import file_sha
from intuiarch.contracts import TASKS
from intuiarch.protocol import encode, require
from intuiarch.evidence import read, sha

# Earlier manifests bind different problem statements, drivers and tools.
# Replay them in their own release, never against the current judge.
PIN = "5d18dccdc05698bb2a9a0d1f19e78ca09df7320aa3c5a19d729da56ca741a60d"
require(file_sha(fixed_flow.LOCK_PATH) == PIN, "different installed flow lock")
ENGINES = {PIN: fixed_flow}


def verify_task(folder, tech, task, flow):
    require(folder.is_dir() and not folder.is_symlink()
            and not any(p.is_symlink() for p in folder.rglob("*")), "missing or redirected witness")
    rtl, checks, root = folder/"design.sv", folder/"checks", folder/"physical"
    proof, ref = certify.logical(task, tech, rtl, checks)
    review = None
    runners = {"T05": review_refresh, "T07": review_switch, "T09": review_restoration}
    if task in review_cases.PROBES or task in runners:
        if task in runners:
            r = runners[task].run(rtl, tech, folder/"review", offline=True)
        else:
            r = review_cases.run(task, rtl, tech, folder/"review", offline=True)
        require(r["result"]["status"] == "PASS" and r["source"] == proof["source"],
                f"{task} additional functional case failed")
        review = dict(name=r["case"], evidence=sha(r), cycles=r["result"]["cycles"])
    if task == "T12":
        # The two books have identical visible contents. Only the low bits
        # of order IDs change. Both traces must satisfy every service gate.
        review["paired"] = []
        for label, spread in (("same", False), ("spread", True)):
            r = review_order_bank.run(rtl, tech, folder/"bank"/label, offline=True, spread=spread)
            require(r["result"]["status"] == "PASS" and r["source"] == proof["source"],
                    "order locality probe failed")
            review["paired"].append(dict(name=r["case"], evidence=sha(r), cycles=r["result"]["cycles"],
                                         p99=r["result"]["p99"], worst=r["result"]["worst"]))
    reports = list((root/"measurements").glob("*/cases.json"))
    require(len(reports) == 1, "expected one measurement window")
    report = reports[0]
    certify.compare_cases(ref, read(report))
    pin = sha(flow)
    result = ENGINES[pin].run(flow, tech, rtl, task, report, 1, root, offline=True)
    verify_reports(root, result)
    require(result["flow"] == pin and result["source"] == file_sha(rtl)
            and result["route"] == 1, "physical evidence drift")
    for row in result["attempts"]:
        if result.get("timed_out") and "evidence" not in row:
            continue
        stage = root/row["step"]
        require(file_sha(stage/"build/design.sv") == proof["source"]
                and read(stage/"implementation.json")["source"] == proof["source"],
                "RTL changed between attempts")
    record = dict(task=task, status=result["status"], source=proof["source"],
                  coverage=proof["coverage"], review=review, functional_sha256=sha(proof),
                  route=1, attempts=result["attempts"], triggered=result["retries"] == 1,
                  recovered=result["recovered"], physical_record=sha(result), measurement=None,
                  elapsed_ns=result["elapsed_ns"], backend_seconds=result["backend_seconds"],
                  clock_sha256=result["clock_sha256"])
    if result["status"] == "PASS":
        step = result["selected"]
        implementation = read(root/step/"implementation.json")
        record["measurement"] = certify.summary(task, proof, ref, implementation, result["physical"])
        record["step"] = step
        record["supply_ports"] = supply.verify(root/step/"build", tech, result["physical"]["macros"])
    return record


def verify(bundle, tech, tasks=None):
    tasks = tuple(TASKS if tasks is None else tasks)
    require(tasks and len(set(tasks)) == len(tasks) and set(tasks) <= set(TASKS),
            "select distinct known tasks")
    lock = bundle/"flow.lock.json"
    require(bundle.is_dir() and not bundle.is_symlink() and not lock.is_symlink()
            and file_sha(lock) in ENGINES, "different flow; cannot combine these witnesses")
    flow = read(lock)
    hw = fixed_flow.hw
    require(all(file_sha(hw.HERE/name) == checksum
                for name,checksum in flow["platform"]["scripts"].items())
            and file_sha(hw.HERE.parent/"vcd.py") == flow["platform"]["converter"],
            "different trusted SDC, implementation or activity scripts")
    rows = {}
    for name in tasks:
        print("Checking", name, file=sys.stderr, flush=True)
        rows[name] = verify_task(bundle/name,tech,name,flow)
    passed = [t for t,r in rows.items() if r["status"] == "PASS"]
    first = [t for t in passed if not rows[t]["triggered"]]
    triggered = [t for t,r in rows.items() if r["triggered"]]
    return dict(protocol="intuiarch.common-witness/1", flow=sha(flow),
                scope="existence only", complete=set(tasks)==set(TASKS),
                status="PASS" if len(passed)==len(tasks) else "FAIL",
                qualified=passed, first_pass=first, triggered=triggered,
                recovered=[t for t in passed if rows[t]["recovered"]],
                regular_and_stress=sum(v["passed"] for r in rows.values() for v in r["coverage"].values()),
                additional=sum(1 + len(r["review"].get("paired", [])) for r in rows.values() if r["review"]),
                gate_families=sum(len(rows[t]["measurement"]["families"]) for t in passed), tasks=rows)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--tech", required=True, type=Path)
    parser.add_argument("tasks", nargs="*")
    opts = parser.parse_args()
    report = verify(opts.bundle,opts.tech,opts.tasks or None)
    sys.stdout.buffer.write(encode(report))
    sys.exit(0 if report["status"]=="PASS" else 1)
