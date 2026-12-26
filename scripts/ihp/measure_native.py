"""Apply the ordinary VCD worker to a pre-existing, verified proof build."""
import argparse
from pathlib import Path
import shutil
import sys

import route_proof
from intuiarch.batch import exclusive, persist
from intuiarch.model import hardware
from intuiarch.contracts import TASKS
from intuiarch.protocol import encode, require
from intuiarch.evidence import read, sha


def run(task,tech,rtl,implementation,report,out,offline=False):
    layout=route_proof.run(task,tech,rtl,implementation,offline=True)
    require(layout["placement_route_sta"],"layout not qualified")
    source=layout["source"]
    record=read(report)
    require(record["source"]==source and record["task"]==task and
            record["seed"]==0 and record["status"]=="PASS","incompatible work window")
    if not offline:
        out.mkdir(mode=0o700,parents=True,exist_ok=True)
    with exclusive(out):
        physical=out/"physical"/task/source/"1"
        base=out/"sources"/task/source
        if not offline:
            (base/"0/functional").mkdir(parents=True,exist_ok=True)
            physical.mkdir(parents=True,exist_ok=True)
            if not (physical/"build").exists():
                shutil.copytree(implementation/"build",physical/"build")
        persist(base/"implementation.json",(implementation/"implementation.json").read_bytes(),offline)
        persist(base/"0/functional/report.json",encode(record),offline)
        persist(base/"design.sv",rtl.read_bytes(),offline)
        point=hardware.implement(out,tech,record,rtl.read_text(),1,layout["implementation"],offline)
        persist(base/"0/route-1.json",encode(point),offline)
        require(point["status"]=="PASS" and
                point["implementation_sha256"]==layout["physical"]["manifest_sha256"],
                "measurement failed: "+point.get("detail",point["status"]))
        return dict(task=task,source=source,physical_sha256=sha(point))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task",choices=TASKS)
    for name in ("tech","rtl","implementation","report","out"):
        parser.add_argument("--"+name,type=Path,required=True)
    parser.add_argument("--offline",action="store_true")
    sys.stdout.buffer.write(encode(run(**vars(parser.parse_args()))))
