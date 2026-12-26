"""Seal, anonymize, adjudicate, route and independently replay the locked matrix."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import sys

from ..batch import exclusive, persist
from ..contracts import TASKS
from ..protocol import digest, encode, require
from ..session import installed_tools
from ..evidence import CHECKPOINTS, read, sha
from .eligibility import ADMISSION, verify
from .control import load, location, slots, trajectory
from .hardware import HERE, SCRIPTS, implement, platform
from .judge import measure
from .macro import file_sha
from .report import report


def worker_lock(root, tech, offline=False):
    plan = load(root,tech)
    dest = root/"worker.lock.json"
    if not offline:
        require(plan["tools"]==installed_tools(),"EDA environment drift")
        hardware = platform()
        require(plan["platform"] == sha(hardware),"unplanned worker")
        persist(dest,encode(dict(plan=sha(plan),hardware=hardware,adjudicator=file_sha(Path(__file__)))))
    lock = read(dest)
    require(plan["platform"] == sha(lock["hardware"]),
            "worker not bound before solver access")
    require(lock["plan"]==sha(plan) and lock["adjudicator"]==file_sha(Path(__file__)),
            "worker drift")
    require(lock["hardware"]["driver"]==file_sha(Path(__file__).with_name("hardware.py")),
            "physical driver drift")
    require(lock["hardware"]["scripts"]=={str(f.relative_to(HERE)):file_sha(f)
            for d in (SCRIPTS,HERE/"ihp") for f in d.iterdir() if f.is_file()}
            and lock["hardware"]["converter"]==file_sha(HERE.parent/"vcd.py"),
            "measurement scripts changed")
    return lock


def inventory(root, tech, plan, cohort, jobs):
    """No hidden access before the whole cohort can be reconstructed."""
    seal = read(root/(cohort+"-seal.json"))
    selected = list(slots(plan,cohort))
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        futures = [pool.submit(trajectory,root,tech,plan,s,True) for s in selected]
        heads = [f.result() for f in futures]
    require(seal == dict(plan=sha(plan),cohort=cohort,heads=heads),"seal mismatch")
    blind = read(root/"blind.json")
    records, sources = [], {}
    for slot,head in zip(selected,heads,strict=True):
        _,model,task,trial = slot
        base = location(root,slot)
        row = dict(task=task,infra=head["infra"],cost=read(base/"C4/record.json")["cost"])
        if cohort == "calibration":
            row.update(route_hint=trial,trajectory=sha(slot))
        else:
            row.update(system=blind[model],trial=int(trial),predictions={})
        for cp in (CHECKPOINTS if cohort=="calibration" else ("C0","C4")):
            record = read(base/cp/"record.json")
            submission = record["submission"]
            row[cp] = submission
            if cohort == "trials":
                sealed = read(base/cp/"prediction.json")
                require(sha(sealed)==record["prediction_sha256"] and
                        sealed["submission"]==submission and sealed["checkpoint"]==cp and
                        sealed["plan"]==sha(plan),"prediction binding mismatch")
                row["predictions"][cp] = sealed["prediction"]
            if submission:
                path = base/cp/"design.sv"
                require(file_sha(path)==submission,"sealed source changed")
                sources[task,submission] = path
        records.append(row)
    # Keep the order of blinded measurements independent of self-estimates.
    return sorted(records,key=lambda row:sha({k:v for k,v in row.items() if k!="predictions"})),sources


def validate(root, tech, task, source, flow, seed, offline):
    key = digest(source.encode())
    target = root/"acceptance"/flow/task/key
    result = measure(target,task,source,seed,tech,offline=offline,stress=True)
    if not offline:
        print(flow,task,key[:10],result["status"],file=sys.stderr,flush=True)
    return result


def implementation(root,tech,record,path,route,lock,offline):
    source = path.read_text()
    require(digest(source.encode())==record["source"],"source does not match acceptance")
    run = implement(root,tech,record,source,route,lock,offline)
    if not offline:
        print("route",record["task"],record["source"][:10],route,run["status"],
              [k for k,v in run.get("gates",{}).items() if not v],file=sys.stderr,flush=True)
    return run


def adjudicate(root,tech,cohort,jobs=2,physical_jobs=1,offline=False):
    require(1<=jobs<=4 and 1<=physical_jobs<=2,"invalid concurrency")
    plan = load(root,tech)
    lock = sha(worker_lock(root,tech,offline))
    out = root/("grade-"+cohort)
    if not offline:
        out.mkdir(exist_ok=True)
    with exclusive(out):
        matrix,sources = inventory(root,tech,plan,cohort,jobs)
        persist(out/"index.json",encode(matrix),offline)
        seeds = read(root/"seeds.json")
        flows = ("calibration",) if cohort=="calibration" else ("accept","review")
        snapshots = {}
        ordered = sorted(sources)
        measured_sets = {}
        for flow in flows:
            with ProcessPoolExecutor(max_workers=jobs) as pool:
                futures = {(task,key):pool.submit(validate,root,tech,task,path.read_text(),
                           flow,seeds[task][flow],offline) for (task,key),path in sorted(sources.items())}
                measured = {s:f.result() for s,f in futures.items()}
                measured_sets[flow] = measured
            persist(out/(flow+"-functional.json"),encode([measured[k] for k in ordered]),offline)
        for flow in flows:
            measured = measured_sets[flow]
            with ProcessPoolExecutor(max_workers=physical_jobs) as pool:
                work = {}
                for pair,record in measured.items():
                    task,key = pair
                    row = dict(status=record["status"],detail=record.get("detail",""),
                               submission=key,functional_sha256=sha(record))
                    snapshots[flow,task,key] = row
                for route in plan["budget"]["route_seeds"]:
                    for pair,record in measured.items():
                        if record["status"]=="PASS":
                            work[pair,route] = pool.submit(implementation,root,tech,record,
                                                         sources[pair],route,lock,offline)
                for ((task,key),route),future in work.items():
                    row = snapshots[flow,task,key]
                    row.setdefault("runs",{})[str(route)] = future.result()
            dataset = assemble(matrix,flow,snapshots)
            persist(out/(flow+".json"),encode(dataset),offline)
        summary = dict(lock=lock,index=sha(matrix),datasets={f:file_sha(out/(f+".json")) for f in flows})
        persist(out/"seal.json",encode(summary),offline)
        return summary


def assemble(matrix,flow,snapshots):
    def point(row,cp):
        key = row[cp]
        if row["infra"]:
            return dict(status="INFRA_ERROR",detail="solver infrastructure failed",submission=key)
        if not key:
            return dict(status="NO_SUBMISSION",submission=None)
        return snapshots[flow,row["task"],key]
    if flow == "calibration":
        return {t:[dict(purpose="solver-probe",task=t,trajectory=r["trajectory"],
                        route_hint=r["route_hint"],checkpoint=cp,
                        submission=r[cp],snapshot=point(r,cp))
                   for r in matrix if r["task"]==t for cp in CHECKPOINTS if r[cp]] for t in TASKS}
    groups = {}
    for r in matrix:
        groups.setdefault(r["system"],[]).append(dict(task=r["task"],trial=r["trial"],cost=r["cost"],
                                                 C0=point(r,"C0"),C4=point(r,"C4")))
    return groups


def dataset(root,cohort,label):
    out = root/("grade-"+cohort)
    seal = read(out/"seal.json")
    path = out/(label+".json")
    require(sha(read(root/"worker.lock.json"))==seal["lock"] and file_sha(path)==seal["datasets"][label],
            "judgment changed")
    return read(path)


def admission(root, controls=None):
    """Model-generated probes are never a source of calibration targets."""
    require(controls is None, "solver probes cannot be converted to references with controls")
    pool = dataset(root,"calibration","calibration")
    return dict(protocol="intuiarch.solver-diagnostics/v1", admitted=False,
                reasons=["solver trajectories are excluded from reference calibration"],
                tasks={task:dict(admitted=False, target=None, provisional=None,
                                 checkpoints=len(pool[task])) for task in TASKS})


def targets(approved,lock,technology=None,tools=None):
    if approved is None:
        return None
    require(approved.get("protocol")==ADMISSION and approved.get("admitted") is True
            and approved.get("platform")==sha(lock["hardware"])
            and technology is not None and tools is not None,
            "missing prior admission or platform mismatch")
    return verify(approved,lock["hardware"],technology,tools)


def evaluate(root,tech,attestations=None):
    plan = load(root,tech)
    lock = worker_lock(root,tech,True)
    targets(plan["admission"],lock,plan["technology"],plan["tools"])
    return report(dataset(root,"trials","accept"),dataset(root,"trials","review"),
                  plan["scoring"],attestations,commitment=sha(plan))


def predictions(root,tech):
    """Join the sealed self-estimates to measured endpoints only after blind grading."""
    from .forecast import compare
    plan = load(root,tech)
    worker_lock(root,tech,True)
    grade = root/"grade-trials"
    index = read(grade/"index.json")
    require(sha(index)==read(grade/"seal.json")["index"],"changed prediction inventory")
    inventory = {(row["system"],row["task"],row["trial"]):row for row in index}
    require(len(index)==len(inventory)==len(list(slots(plan,"trials"))),"incomplete forecast inventory")
    results = {}
    for split in ("accept","review"):
        rows = []
        counts = Counter()
        for blind,group in dataset(root,"trials",split).items():
            for trial in group:
                entry = inventory[blind,trial["task"],trial["trial"]]
                for cp in ("C0","C4"):
                    observed = trial[cp]
                    require(entry[cp]==observed["submission"],"forecast submission mismatch")
                    prediction = entry["predictions"][cp]
                    counts[prediction["status"]] += 1
                    rows.append(dict(system=blind,task=trial["task"],trial=trial["trial"],
                                     checkpoint=cp,submission=entry[cp],prediction=prediction,
                                     analysis=compare(prediction,observed)))
        require(len(rows)==2*len(index),"incomplete forecast comparison")
        results[split] = dict(counts=dict(counts),rows=rows)
    return dict(plan=sha(plan),protocol="intuiarch.prediction-analysis/v1",splits=results)


def progress(root):
    plan = read(root/"plan.json")
    info = {}
    for cohort in ("calibration","trials"):
        if cohort == "calibration" and plan["admission"] is not None:
            continue
        records = list(slots(plan,cohort))
        points = Counter()
        calls = Counter()
        for slot in records:
            folder = location(root,slot)
            for cp in CHECKPOINTS:
                if (folder/cp/"record.json").exists():
                    points[cp]+=1
            for receipt in folder.glob("C*/*/receipt.json"):
                if read(receipt.with_name("request.json"))["seconds"]:
                    calls[read(receipt)["status"]]+=1
        info[cohort] = dict(planned=len(records),calls=dict(calls),checkpoints=dict(points),
                            sealed=(root/(cohort+"-seal.json")).exists(),
                            adjudicated=(root/("grade-"+cohort)/"seal.json").exists())
    info["physical_builds"] = len(list(root.glob("physical/*/*/*/*/build/manifest.json")))
    return info
