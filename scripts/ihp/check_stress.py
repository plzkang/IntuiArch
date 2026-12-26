"""Reproduce the public coverage study from a source checkout without a solver or EDA."""
import argparse
from collections import Counter
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"src"),str(ROOT/"tests")]

from intuiarch.batch import persist
from intuiarch.model import stress
from intuiarch.contracts import TASKS, plugin
from intuiarch.protocol import digest, encode, jsonline, require
from intuiarch.evidence import sha
import test_stress_01_04 as first
import test_stress_05_08 as second
import test_stress_09_12 as third


def events(task,p,case,seed):
    if task in TASKS[:4]:
        return dict(T01=first.rv_schedule, T02=first.simt.schedule, T03=first.gqa.schedule,
                    T04=first.rays.schedule)[task](case)
    if task=="T05":
        return [second.hbm_schedule(r) for r in case["runs"]]
    if task=="T06":
        return second.ftl(case,reverse=bool(seed%2))
    if task=="T07":
        from test_model_t07 import switch
        return switch(case)
    if task=="T08":
        return second.link(case)
    if task=="T09":
        return third.video_events(case,p.reference(case))
    if task=="T10":
        return third.mimo_events(case,p.antenna_reference(case))
    if task=="T11":
        return third.radar_events(case,[p.audit(f)[0] for f in case["frames"]])
    from test_model_t12 import book_events
    return book_events(case)


def run(out, tasks, seed, count):
    require(seed>=0 and count>0,"invalid random range")
    slots = [(task,label,i) for task in tasks for label in stress.profiles(task)
             for i in (range(seed,seed+count) if label.startswith("random_") else [0])]
    paths = [Path(__file__).resolve(), *sorted((ROOT/"tests").glob("*.py"))]
    sources = {str(f.relative_to(ROOT)):digest(f.read_bytes()) for f in paths}
    plan = dict(slots=slots,code=stress.code_lock(),witness=sources)
    out.mkdir(parents=True,exist_ok=True)
    persist(out/"plan.json",encode(plan))
    rows = []
    for task,label,i in slots:
        p = plugin(task)
        case = stress.stimulus(task,label,i)
        tb = digest(p.drive(case).encode())
        before = sha(case)
        trace = events(task,p,case,i)
        require(sha(case)==before,"witness changed its inputs")
        result = p.check(case,trace)
        require(sha(case)==before,"judge changed its inputs")
        rows.append(dict(task=task,profile=label,seed=i,case_sha256=before,stimulus_sha256=tb,
                         events_sha256=sha(trace),status=result["status"],result=result))
        print(task,label,i,result["status"],flush=True)
    evidence = b"".join(map(jsonline,rows))
    persist(out/"witnesses.jsonl",evidence)
    summary = dict(plan=sha(plan),samples=len(rows),evidence_sha256=digest(evidence),
                   counts=dict(Counter(r["status"] for r in rows)))
    persist(out/"summary.json",encode(summary))
    return summary["counts"].get("PASS",0)==len(rows)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--task",choices=TASKS)
    parser.add_argument("--seed",type=int,default=0)
    parser.add_argument("--random-count",type=int,default=32)
    args = parser.parse_args()
    sys.exit(0 if run(args.out,[args.task] if args.task else TASKS,args.seed,args.random_count) else 1)
