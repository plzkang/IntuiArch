"""Check productive bank overlap at a fenced T05 transition outside the trial matrix."""
import argparse
from pathlib import Path
import sys

import proof_long
from intuiarch.batch import exclusive, persist
from intuiarch.model import judge
from intuiarch.contracts import t05
from intuiarch.protocol import digest, encode, hashes
from intuiarch.session import installed_tools
from intuiarch.evidence import read


def refresh_overlap(split=29):
    """Two read chains with full credit and a fence on the first bank-1 request."""
    if type(split) is not int or not 1 <= split < 64:
        raise ValueError("both banks need at least one request")
    runs = []
    for sparse in (False, True):
        requests = [dict(id=i, arrival=3*i + 12*(i//8) if sparse else i,
                         tenant=i % 4, addr=0 if i < split else 256,
                         wr=0, fence=int(i == split), data="0"*(t05.DATA_BITS//4))
                    for i in range(64)]
        runs.append(dict(requests=requests, credit="1"*t05.pins.MAX_CYCLES))
    return dict(runs=runs)


def run(rtl, tech, batch, offline=False):
    raw = rtl.read_bytes()
    models, _ = judge.views(tech)
    if not offline:
        batch.mkdir(mode=0o700, exist_ok=True, parents=True)
    with exclusive(batch):
        offline = offline or (batch/"report.json").exists()
        plan = batch/"plan.json"
        tools = read(plan)["tools"] if offline else installed_tools()
        case = refresh_overlap()
        spec = dict(task="T05", case="refresh_overlap", source=digest(raw), tools=tools,
                    script=digest(Path(__file__).read_bytes()), models=hashes(models),
                    contract=digest(Path(t05.__file__).read_bytes()),
                    pins=digest(Path(t05.pins.__file__).read_bytes()),
                    judge=digest(Path(judge.__file__).read_bytes()), stimulus=digest(encode(case)))
        persist(plan, encode(spec), offline)
        with proof_long.resources(batch, offline):
            session = judge.ModelSession(batch, offline)
            row = judge.simulate(session, t05, raw, models, spec["case"], case)
            report = dict(task="T05", source=spec["source"], case=spec["case"], result=row,
                          budget=session.finish(), plan_sha256=digest(encode(spec)))
        persist(batch/"report.json", encode(report), offline)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("rtl", "tech", "batch"):
        parser.add_argument("--"+arg, type=Path, required=True)
    parser.add_argument("--offline", action="store_true")
    report = run(**vars(parser.parse_args()))
    sys.stdout.buffer.write(encode(report))
    sys.exit(0 if report["result"]["status"] == "PASS" else 1)
