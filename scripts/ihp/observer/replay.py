"""Free-standing differential check for a routed Model sample.

The observer reads settled Icarus values, without replacing the VCD measurement.
Compiled code and input files originate exclusively from the operator's installation.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from intuiarch.model.hardware import run
from intuiarch.model.judge import views
from intuiarch.model.macro import file_sha
from intuiarch.model.sample import sample
from intuiarch.contracts import plugin
from intuiarch.protocol import digest, require
from intuiarch.evidence import read, sha

HERE = Path(__file__).resolve().parent


def build(path):
    src = HERE/"saif.cc"
    compiler = Path(shutil.which("iverilog-vpi")).resolve()
    headers = compiler.parents[1]/"include/iverilog"
    subprocess.run(["g++","-std=c++17","-O3","-Wall","-Wextra","-shared","-fPIC",
                    "-I"+str(headers),str(src),"-o",str(path/"saif.vpi")],check=True,timeout=90)
    path.chmod(0o755)
    (path/"saif.vpi").chmod(0o644)
    return dict(source=file_sha(src),module=file_sha(path/"saif.vpi"),
                compiler=subprocess.check_output(["g++","-dumpfullversion"],text=True).strip())


def replay(build_dir,root,task,tech,rtl,seed,route,registry=None):
    goal = root/"objective.json"
    checked = sample(root,tech,task,rtl,seed,route,True,registry,
                     objective=read(goal) if goal.exists() else None)
    submission = checked["submission"]
    base = root/"sources"/task/submission/str(seed)
    original = read(base/f"route-{route}.json")
    require(original["status"]=="PASS" and sha(original)==checked["physical_sha256"],
            "an archived run with native measurements is required")
    physical = root/"physical"/task/submission/str(route)
    p = plugin(task)
    report = read(base/"functional/report.json")
    result = {}
    for family in p.FAMILIES:
        expected = original["families"][family][0]
        archive = physical/sha(report)/family
        body = (archive/(family+".gate.log")).read_bytes()
        expected_trace = b"".join(s for s in body.splitlines(keepends=True)
                                  if not s.startswith(b"VCD info:"))
        first,last = p.activity_window(p.observe(expected_trace.decode()))
        with tempfile.TemporaryDirectory(prefix="intuiarch-observer-") as tmp:
            path = Path(tmp)
            for name in ("cells.v","netlist.v"):
                shutil.copyfile(physical/"build"/name,path/name)
            shutil.copyfile(archive/"tb.sv",path/"tb.sv")
            models,_ = views(tech)
            for name,data in models.items():
                (path/name).write_bytes(data)
            commands = [
                ["iverilog","-g2012","-DFUNCTIONAL","-s","tb","-o","gate",
                 "tb.sv","cells.v","netlist.v",*models],
                ["vvp","-n","-M"+str(build_dir),"-msaif","gate","-none",
                 "+intuiarch_begin="+str(first),"+intuiarch_end="+str(last)]]
            for cmd in commands:
                out = run(path,cmd,1200,{},cmd[0]+".log")
                require(not out["code"],"failed "+cmd[0])
            trace = (path/"vvp.log").read_bytes()
            raw = read(path/"vpi.json")
            trace = trace.removeprefix(b"VCD info: dumping is suppressed.\n")
            require(trace == expected_trace and raw==expected["activity"],
                    family+" activity or transaction mismatch")
            require(file_sha(path/"vpi.saif")==file_sha(archive/(family+".saif")),
                    family+" SAIF mismatch")
            result[family] = dict(activity=raw,saif=file_sha(path/"vpi.saif"),
                                  transcript=digest(trace),cycles=last-first)
    return dict(task=task,source=submission,route=route,reference=sha(original),families=result)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--registry",type=Path)
    p.add_argument("--tech",type=Path,required=True)
    p.add_argument("--batch",type=Path,required=True)
    p.add_argument("--seed",type=int,default=0)
    p.add_argument("--route",type=int,default=1)
    p.add_argument("task")
    p.add_argument("rtl",type=Path)
    a = p.parse_args()
    with tempfile.TemporaryDirectory(prefix="intuiarch-vpi-") as tmp:
        folder = Path(tmp)
        observer = build(folder)
        result = replay(folder,a.batch,a.task,a.tech,a.rtl,a.seed,a.route,
                        read(a.registry) if a.registry else None)
        print(json.dumps(dict(observer=observer,**result),indent=2,sort_keys=True))


if __name__=="__main__":
    main()
