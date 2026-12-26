"""Run a full two-frame T09 trace with guided restoration in every unit."""
import argparse
from pathlib import Path
from types import FunctionType
import sys

import proof_long
from intuiarch.batch import exclusive, persist
from intuiarch.model import judge
from intuiarch.contracts import t09
from intuiarch.protocol import digest, encode, hashes, require
from intuiarch.session import installed_tools
from intuiarch.evidence import read


def guided_frames():
    # Use the smaller odd-block frame followed by the standard second frame.
    return t09.make_case("switch", 0)


def drive(case):
    original = t09.drive(case)
    mode = "m=((x>>(ru-s))+vg+p+f+KIND)%4;"
    require(original.count(mode) == 1, "unexpected restoration-mode generator")
    return original.replace(mode, "m=3;")


def reference(case):
    pixels, directions = [], {}
    for w, h, sub, raw, _, strengths in t09._pixels(case):
        enhanced = t09.cdef(w, h, sub, raw, strengths, directions)
        cuts = [0, 56 >> sub, 120 >> sub, h]
        for start, end in zip(cuts, cuts[1:]):
            rows = t09.stripe(raw, enhanced, w, h, start, end)
            pixels.extend(t09.restore(rows, [3] * ((end - start) * w), sub))
    return pixels


# Use the original acceptance logic without changing the standard task module.
# Only the mode field and the corresponding reference are different.
check = FunctionType(t09.check.__code__, dict(vars(t09), reference=reference))
observe, activity_window, account_work = t09.observe, t09.activity_window, t09.account_work
TOP = t09.TOP


def run(rtl, tech, batch, offline=False):
    raw = rtl.read_bytes()
    models, _ = judge.views(tech)
    if not offline:
        batch.mkdir(mode=0o700, exist_ok=True, parents=True)
    with exclusive(batch):
        offline = offline or (batch/"report.json").exists()
        plan = batch/"plan.json"
        tools = read(plan)["tools"] if offline else installed_tools()
        case = guided_frames()
        spec = dict(task="T09", case="guided_frames", source=digest(raw), tools=tools,
                    script=digest(Path(__file__).read_bytes()), models=hashes(models),
                    contract=digest(Path(t09.__file__).read_bytes()),
                    judge=digest(Path(judge.__file__).read_bytes()), stimulus=digest(encode(case)))
        persist(plan, encode(spec), offline)
        with proof_long.resources(batch, offline):
            session = judge.ModelSession(batch, offline)
            row = judge.simulate(session, sys.modules[__name__], raw, models, spec["case"], case)
            report = dict(task="T09", source=spec["source"], case=spec["case"], result=row,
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
