"""Differential regression against local, trusted Icarus/VCD sample archives."""
import argparse
import json
import re
import subprocess
import tempfile
from hashlib import sha256
from pathlib import Path
from time import monotonic

from intuiarch.contracts import plugin
from intuiarch.evidence import read, sha

HERE = Path(__file__).resolve().parent


def require(ok, message):
    if not ok:
        raise ValueError(message)


def checksum(path):
    h = sha256()
    with path.open("rb") as data:
        for block in iter(lambda: data.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def compare(module, tech, route, report, family):
    p = plugin(report["task"])
    reference = report["cases"][family]
    require(report["status"] == reference["status"] == "PASS", "expected a passing baseline")
    archive = route / sha(report) / family
    worker = read(archive / "worker.json")
    require(worker["status"] == "PASS", "expected a passing VCD archive")
    baseline = (archive / (family + ".gate.log")).read_bytes()
    trace = baseline.removeprefix(b"VCD info: dumpfile gate.vcd opened for output.\n")
    require(sha256(trace).hexdigest() == reference["trace_sha256"], "baseline trace")
    first, last = p.activity_window(p.observe(trace.decode()))
    require(last - first == reference["cycles"], "baseline window")
    with tempfile.TemporaryDirectory(prefix="largegate-") as tmp:
        path = Path(tmp)
        case = p.make_case(family, report["seed"])
        # Execute only the installed IntuiArch testbench. Check that it is
        # the exact testbench used to prepare the archived reference.
        dump = 'module tb;\ninitial begin $dumpfile("gate.vcd"); $dumpvars(2,tb.dut); end\n'
        tb = "`timescale 1ns/1ps\n" + p.drive(case).replace("module tb;", dump, 1)
        require(tb.encode() == (archive / "tb.sv").read_bytes(), "testbench drift")
        (path / "expected.sv").write_text(tb)
        start = monotonic()
        with (path / "sim.log").open("wb") as out:
            subprocess.run(["bash", HERE / "replay.sh", module, route / "build/netlist.v",
                            route / "build/cells.v", tech, "expected.sv", str(first), str(last)],
                           cwd=path, stdout=out, check=True)
        seconds = monotonic() - start
        actual = (path / "sim.log").read_bytes().removeprefix(b"VCD info: dumping is suppressed.\n")
        require(actual == trace, "full gate transaction log differs")
        events = p.observe(actual.decode())
        result = p.check(case, events)
        require(result["status"] == "PASS" and result["cycles"] == reference["cycles"]
                and result["work"] == reference["work"] and p.activity_window(events) == (first, last),
                "contract or window mismatch")
        activity = read(path / "events.json")
        graph = read(path / "graph.json")
        require(activity == worker["activity"], "activity fields differ")
        for key in ("instances", "sram_instances", "sram_pins"):
            require(activity[key] == graph[key], key)
        require(activity["recorded_pin_ns"] == graph["signals"] * activity["duration_ns"],
                "signal coverage mismatch")
        saif = checksum(path / "events.saif")
        require(saif == checksum(archive / (family + ".saif")), "SAIF differs")
        annotation = (archive / (family + ".activity.rpt")).read_text()
        require(re.search(r"^unannotated\s+0$", annotation, re.M), "baseline missing annotation")
        annotated = int(re.search(r"^saif\s+(\d+)$", annotation, re.M)[1])
        require(annotated > 0, "empty baseline annotation")
        return dict(task=report["task"], family=family, seed=report["seed"], cycles=last-first,
                    work=result["work"], baseline_annotated=annotated, seconds=round(seconds, 3),
                    netlist=graph["netlist_sha256"], transcript=reference["trace_sha256"],
                    saif=saif, activity=activity, status="MATCH")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("module", type=Path, help="directory containing largegate.vpi")
    parser.add_argument("tech", type=Path, help="IHP platform directory")
    parser.add_argument("route", type=Path, help="physical/Txx/submission/route-number")
    parser.add_argument("report", type=Path, help="matching functional/report.json")
    parser.add_argument("--family", help="default checks all families")
    args = parser.parse_args()
    doc = read(args.report)
    families = plugin(doc["task"]).FAMILIES
    if args.family:
        require(args.family in families, "unknown family")
        families = [args.family]
    for family_name in families:
        print(json.dumps(compare(args.module.resolve(), args.tech.resolve(),
                                 args.route.resolve(), doc, family_name), sort_keys=True), flush=True)
