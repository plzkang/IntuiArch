"""Verify a single real RTL witness without deriving a reference or score."""
import argparse
from contextlib import redirect_stderr
from copy import deepcopy
from pathlib import Path
import io
import sys

import proof_functional
from intuiarch.batch import persist
from intuiarch.model import hardware as hw
from intuiarch.model.macro import technology
from intuiarch.model.ppa import _family
from intuiarch.contracts import TASKS, plugin
from intuiarch.protocol import digest, encode, require
from intuiarch.scoring import GATES
from intuiarch.evidence import read, sha


def logical(task, tech, rtl, functional):
    with redirect_stderr(io.StringIO()):
        runner = proof_functional.run
        if (functional/"resources.json").is_file():
            from proof_long import run as runner
        proof = runner(task, rtl, tech, functional, offline=True)
    require(proof["status"]=="PASS" and proof["counts"]=={"PASS":proof["total"]},
            "incomplete functional, mechanism or QoS evidence")
    return proof, read(functional/"measurements/basic/0/report.json")


def compare_cases(a, b):
    """Compatible pre-v5 functional reports omit only the per-case TB digest."""
    require(a["task"]==b["task"] and a["source"]==b["source"] and
            a["status"]==b["status"]=="PASS" and a["seed"]==b["seed"]==0,
            "different RTL, task or work window")
    cases = deepcopy(a["cases"])
    for family, sample in cases.items():
        if "stimulus_sha256" not in b["cases"][family]:
            sample.pop("stimulus_sha256")
    require(cases==b["cases"], "routed trace does not match functional witness")


def native(task, source, tech, root, reference):
    """Reparse the build and every per-family gate archive. No model inputs."""
    base = root/"sources"/task/source
    actual = root/"physical"/task/source/"1"
    lock = read(base/"implementation.json")
    require(lock["task"]==task and lock["source"]==source and
            lock["technology"]==sha(technology(tech.resolve())), "wrong implementation lock")
    report = read(base/"0/functional/report.json")
    compare_cases(reference,report)
    original = read(base/"0/route-1.json")
    require(original["status"]=="PASS", "missing physical measurement")
    text = (base/"design.sv").read_text()
    require(digest(text.encode())==source and (actual/"build/design.sv").read_bytes()==text.encode(),
            "build RTL mismatch")
    built = hw.build(actual/"build",tech,task,text,1,sha(lock),offline=True)
    require(built["status"]=="PASS","build failure")
    groups = {}
    p = plugin(task)
    for name in p.FAMILIES:
        directory = actual/sha(report)/name
        data = hw.sample(directory,actual/"build",tech,task,name,report["cases"][name],0,1,built,True)
        worker = read(directory/"worker.json")
        require(worker["stimulus"]==reference["cases"][name]["stimulus_sha256"] and
                worker["trace"]==reference["cases"][name]["trace_sha256"],"gate transaction mismatch")
        require(all(c["code"]==0 and not c["expired"] for c in worker["commands"]),
                "gate simulation or STA failed")
        require(data["status"]=="PASS","missing gate measurement")
        if "latency_ns" not in original["families"][name][0]:
            data.pop("latency_ns")
        groups[name] = [data]
    current = dict(built,families=groups,implementation_sha256=built["manifest_sha256"],
                   manifest_sha256=sha([built,groups]))
    require(current==original,"native PPA archive mismatch")
    return lock,current


def summary(task, proof, ref, lock, point):
    require(proof["source"]==ref["source"]==lock["source"] and
            proof["task"]==task==ref["task"]==lock["task"], "design mismatch")
    require(point["status"]=="PASS" and set(point["gates"])==set(GATES) and
            all(v is True for v in point["gates"].values()), "failed physical or measurement gate")
    require(point["setup_ns"]>=0 and point["hold_ns"]>=0 and point["drc_violations"]==0
            and point["area"]>0 and point["cells"]>0, "unclosed layout")
    require(lock["hardware"]["clock_ns"]==20,"unknown measurement clock")
    p = plugin(task)
    require(set(point["families"])==set(ref["cases"])==set(p.FAMILIES),"incomplete workload set")
    measures = {}
    for k in p.FAMILIES:
        samples = deepcopy(point["families"][k])
        row = samples[0]
        activity = row["activity"]
        row.setdefault("latency_ns",activity["duration_ns"])
        metrics = _family(samples)
        require(metrics["work"]==ref["cases"][k]["work"] and
                metrics["cycles"]==ref["cases"][k]["cycles"],"different work or latency")
        require(activity["instances"]==point["cells"] and
                activity["sram_instances"]==sum(point["macros"].values()),"activity coverage mismatch")
        require(row["power"]["annotated"]>0,"missing power annotations")
        measures[k] = dict(metrics,annotated=row["power"]["annotated"],
                           macro_power_w=row["power"]["macro"]["total_w"],
                           manifest_sha256=row["manifest_sha256"])
    return dict(protocol="intuiarch.witness/v1",task=task,source=proof["source"],
                scope="existence only",functional_sha256=sha(proof),coverage=proof["coverage"],
                implementation_sha256=sha(lock),manifest_sha256=point["manifest_sha256"],
                platform=lock["hardware"]["id"],corner=lock["hardware"]["corner"],
                measurement_hz=50000000,work_unit=p.WORK_UNIT,area_um2=point["area"],
                cells=point["cells"],macros=point["macros"],setup_ns=point["setup_ns"],
                hold_ns=point["hold_ns"],drc_violations=point["drc_violations"],gates=point["gates"],
                families=measures,status="PASS")


def accelerated(task, tech, rtl, implementation, measured, ref, original):
    from intuiarch.model.largegate.measure import measure
    import route_proof
    verified = route_proof.run(task,tech,rtl,implementation,offline=True)
    require(verified["placement_route_sta"],"unqualified physical build")
    compare_cases(ref,read(original))
    point = measure(task,tech,implementation/"build",original,measured,offline=True)
    require(point["implementation_sha256"]==verified["physical"]["manifest_sha256"],
            "different post-route implementation")
    return read(implementation/"implementation.json"),point


def certify(task, tech, rtl, functional, output, native_batch=None, offline=False,
            implementation=None, measured=None, report=None):
    proof, ref = logical(task,tech,rtl,functional)
    if native_batch is not None:
        require(not (implementation or measured or report),"mixed methods")
        lock, point = native(task,proof["source"],tech,native_batch,ref)
    else:
        require(implementation and measured,"need --implementation and --measured")
        lock, point = accelerated(task,tech,rtl,implementation,measured,ref,
                                  report or functional/"measurements/basic/0/report.json")
    result = summary(task,proof,ref,lock,point)
    persist(output,encode(result),offline)
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task",choices=TASKS)
    for key in ("native-batch","implementation","measured","report"):
        parser.add_argument("--"+key,type=Path)
    for key in ("tech","rtl","functional","output"):
        parser.add_argument("--"+key,type=Path,required=True)
    parser.add_argument("--offline",action="store_true")
    sys.stdout.buffer.write(encode(certify(**vars(parser.parse_args()))))
