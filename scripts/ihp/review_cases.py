"""Supplementary public design-review probes. Keep the sealed solver matrix unchanged."""
import argparse
from pathlib import Path
import sys

import proof_long
from intuiarch.batch import exclusive, persist
from intuiarch.model import judge
from intuiarch.contracts import t01, t02, t12, plugin
from intuiarch.protocol import digest, encode, hashes
from intuiarch.session import installed_tools
from intuiarch.evidence import read


def zero_store():
    # The youngest older matching store supplies a real zero. It cannot be
    # elided, and a matching read request is still forbidden.
    case = t01.make_case("overlap", 0)
    case["program"][10] = t01._store(0, 0, 128)
    return case


def nested_ready():
    # Warp 0 crosses READY inside a full-participation conditional.
    # Warp 1 uses the entire depth-two stack before reaching READY.
    case = t02.make_case("banks", 0)
    rom = case["rom"]
    for w in (0, 1):
        base = 256*w
        words = [rom[k] for k in sorted(k for k in rom if base <= k < base+256)]
        pos = next(i for i, op in enumerate(words) if op & 15 == 7)
        if w == 0:
            words[0] = words[pos-1] = 0
            words[pos:pos+1] = [1 << 4, (255 << 4) | 2, words[pos], 3, 4]
        else:
            words[pos:pos] = [2, 2, 4, 4]
        if len(words) > 256:
            raise ValueError("warp exceeds ROM address space")
        rom.update({base+i: op for i, op in enumerate(words)})
    return case


def alternating_symbols():
    # Identical release schedule, no stale messages. Alternate symbols while
    # repeatedly modifying the same bid price, with the whole ID space live.
    case = t12.make_case("many_symbols", 0)
    for lane in case["lanes"]:
        owners = {}
        for i, (tick, msg) in enumerate(lane):
            gen, seq, op, oid, new, _, _, _, qty = msg
            order = new if op == t12.REPLACE else oid
            # REPLACE must preserve the old symbol, including on later updates.
            if op == t12.ADD:
                owners[oid] = 7*(seq & 1)
            if op == t12.REPLACE:
                owners[new] = owners[oid]
            lane[i] = (tick, (gen, seq, op, oid, new, owners[order], 0, 1, qty))
    return case


PROBES = {"T01": zero_store, "T02": nested_ready, "T12": alternating_symbols}


def run(task, rtl, tech, batch, offline=False):
    raw = rtl.read_bytes()
    if not offline:
        batch.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = PROBES[task].__name__
    case = PROBES[task]()
    models, _ = judge.views(tech)
    with exclusive(batch), proof_long.resources(batch, offline):
        plan = batch/"plan.json"
        offline = offline or (batch/"report.json").exists()
        tools = read(plan)["tools"] if offline else installed_tools()
        spec = dict(task=task, case=key, source=digest(raw), models=hashes(models),
                    script=digest(Path(__file__).read_bytes()), tools=tools)
        persist(plan, encode(spec), offline)
        session = judge.ModelSession(batch, offline)
        result = judge.simulate(session, plugin(task), raw, models, key, case)
        report = dict(task=task, source=spec["source"], case=key, result=result,
                      budget=session.finish(), plan_sha256=digest(encode(spec)))
        persist(batch/"report.json", encode(report), offline)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=PROBES)
    for arg in ("rtl", "tech", "batch"):
        parser.add_argument("--"+arg, type=Path, required=True)
    parser.add_argument("--offline", action="store_true")
    report = run(**vars(parser.parse_args()))
    sys.stdout.buffer.write(encode(report))
    sys.exit(0 if report["result"]["status"] == "PASS" else 1)
