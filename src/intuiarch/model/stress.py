"""Reproducible functional challenges outside the PPA measurement windows."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from importlib import import_module
from pathlib import Path
import re

from ..batch import exclusive, persist
from ..contracts import TASKS, plugin
from ..protocol import digest, encode, require
from ..session import installed_tools
from ..evidence import read, sha
from .control import code_lock
from .judge import measure
from .macro import technology


def suite(task):
    require(task in TASKS, "unknown task")
    name = ("stress_01_04","stress_05_08","stress_09_12")[TASKS.index(task)//4]
    return import_module("."+name,__package__)


def profiles(task):
    selected = suite(task).PROFILES[task]
    require(all(re.fullmatch("[a-z][a-z0-9_]*",name) and base in plugin(task).FAMILIES
                for name,base in selected.items()),"bad stress profile")
    require({name.startswith("random_") for name in selected}=={True,False},
            "need both directed and randomized coverage")
    return selected


def stimulus(task,profile,seed):
    require(profile in profiles(task),"unknown stress profile")
    require(type(seed) is int and seed>=0,"invalid seed")
    # A fixed boundary probe is executed once regardless of the random sample count.
    return suite(task).make_case(task,profile,seed if profile.startswith("random_") else 0)


def run_case(root,tech,slot,source,offline):
    task,profile,seed = slot
    path = root/task/profile/str(seed)
    record = measure(path,task,source,seed,tech,offline=offline,only=profile)
    sample = record.get("stress",{}).get(profile,{})
    return dict(task=task,profile=profile,seed=seed,status=record["status"],
                detail=record["detail"],report_sha256=sha(record),
                stimulus_sha256=sample.get("stimulus_sha256"),trace_sha256=sample.get("trace_sha256"))


def run(root,tech,paths,seed=0,count=1,profile=None,jobs=1,offline=False):
    """Freeze all inputs before execution. Retain failures and never substitute a retry."""
    require(paths and set(paths)<=set(TASKS), "specify one task or a complete design directory")
    require(type(seed) is int and seed>=0 and count>=1 and 1<=jobs<=4,"invalid range or jobs")
    sources = {task:Path(path).read_bytes() for task,path in paths.items()}
    slots = []
    for task in sorted(paths):
        names = profiles(task)
        require(profile is None or profile in names, "unknown stress profile")
        for name in names if profile is None else [profile]:
            seeds = range(seed,seed+count) if name.startswith("random_") else (0,)
            slots.extend((task,name,index) for index in seeds)
    if not offline:
        root.mkdir(mode=0o700,parents=True,exist_ok=True)
    with exclusive(root):
        lock = root/"plan.json"
        shared = {"model/judge.py", "model/macro.py", "model/deadline.py", "interface.py",
                  "session.py", "protocol.py", "batch.py", "evidence.py"}
        code = {k:v for k,v in code_lock().items()
                if k.startswith(("contracts/", "model/stress")) or k in shared}
        plan = dict(protocol="intuiarch.stress/v1",code=code,technology=sha(technology(tech.resolve())),
                    sources={k:digest(v) for k,v in sources.items()},slots=slots,
                    tools=read(lock)["tools"] if offline else installed_tools())
        persist(lock,encode(plan),offline)
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            work = [pool.submit(run_case,root,tech,slot,sources[slot[0]].decode(),offline)
                    for slot in slots]
            results = [f.result() for f in work]
        summary = dict(plan_sha256=sha(plan),counts=dict(Counter(r["status"] for r in results)),
                       total=len(slots),rows=results)
        persist(root/"summary.json",encode(summary),offline)
        return summary
