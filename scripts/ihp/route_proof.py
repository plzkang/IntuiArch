"""Build one development RTL at the specified operating point. Never assign a score."""
import argparse
from pathlib import Path
import sys

from intuiarch.batch import exclusive, persist
from intuiarch.model import hardware
from intuiarch.model.macro import technology
from intuiarch.contracts import TASKS
from intuiarch.protocol import digest, encode, require
from intuiarch.session import installed_tools
from intuiarch.evidence import sha, read


def run(task, tech, rtl, batch, offline=False):
    raw = rtl.read_bytes()
    source = digest(raw)
    if not offline:
        batch.mkdir(parents=True, exist_ok=True, mode=0o700)
    with exclusive(batch):
        plan = batch/"implementation.json"
        fixed = dict(protocol="intuiarch.witness-route/v1", task=task, source=source, route=1,
                     technology=sha(technology(tech.resolve())), recipe=digest(Path(__file__).read_bytes()))
        if not offline:
            persist(plan, encode(dict(**fixed, hardware=hardware.platform(), tools=installed_tools())))
        locked = read(plan)
        require(all(locked[k]==v for k,v in fixed.items()), "different implementation request")
        data = hardware.build(batch/"build", tech, task, raw.decode(), 1, sha(locked), offline)
        passed = data.get("status")=="PASS" and all(data["gates"].values())
        # Build covers only placement, routing, timing and electrical checks.
        # Activity, work, mechanisms and functional checks are separate evidence.
        result = dict(placement_route_sta=passed, implementation=sha(locked), source=source,
                      task=task, physical=data)
        persist(batch/"implementation-result.json", encode(result), offline)
        return result


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=TASKS)
    for arg in ("tech","rtl","batch"):
        parser.add_argument("--"+arg, required=True, type=Path)
    parser.add_argument("--offline",action="store_true")
    result = run(**vars(parser.parse_args()))
    sys.stdout.buffer.write(encode(result))
    sys.exit(0 if result["placement_route_sta"] else 1)
