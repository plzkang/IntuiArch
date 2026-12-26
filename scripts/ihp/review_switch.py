"""Extra switch probe: independently reset, then change tenant weights on each grant."""
import argparse
from pathlib import Path
import sys

import proof_long
from intuiarch.batch import exclusive, persist
from intuiarch.model import judge
from intuiarch.contracts import t07
from intuiarch.protocol import digest, encode, hashes
from intuiarch.session import installed_tools
from intuiarch.evidence import read


def dynamic_weights():
    # This is the live priority case. The separate static incast fairness
    # requirement is still checked in the regular matrix, never changed here.
    case = t07.make_case("migration", 41)
    # All packets are complete before arbitration. After serving IDs 0 and
    # 1, each tenant has sent one byte. Reversing weights changes the tie.
    for i, words in enumerate(case["packets"]):
        dest = int(i >= 24)
        words[:] = t07.packet(i, i % 2, 0, dest, [words[0] & 255])
    case["arrival"] = t07.arrivals(case["packets"])
    for c in range(t07.LIMIT):
        weight = 1 if c % 2 else 2
        grant = 3 if c >= 16 else 0
        case["controls"][c] = (grant << 3) | (weight << 1)
    return case


def run(rtl, tech, batch, offline=False):
    raw = rtl.read_bytes()
    models, _ = judge.views(tech)
    if not offline:
        batch.mkdir(mode=0o700, exist_ok=True, parents=True)
    with exclusive(batch), proof_long.resources(batch, offline):
        offline = offline or (batch/"report.json").exists()
        plan = batch/"plan.json"
        tools = read(plan)["tools"] if offline else installed_tools()
        spec = dict(task="T07", case="dynamic_weights", source=digest(raw),
                    script=digest(Path(__file__).read_bytes()), models=hashes(models), tools=tools)
        persist(plan, encode(spec), offline)
        session = judge.ModelSession(batch, offline)
        row = judge.simulate(session, t07, raw, models, spec["case"], dynamic_weights())
        result = dict(task="T07", source=spec["source"], case=spec["case"], result=row,
                      budget=session.finish(), plan_sha256=digest(encode(spec)))
        persist(batch/"report.json", encode(result), offline)
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("rtl", "tech", "batch"):
        parser.add_argument("--"+arg, type=Path, required=True)
    parser.add_argument("--offline", action="store_true")
    report = run(**vars(parser.parse_args()))
    sys.stdout.buffer.write(encode(report))
    sys.exit(0 if report["result"]["status"] == "PASS" else 1)
