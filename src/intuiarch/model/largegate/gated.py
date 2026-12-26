"""Four-state Icarus measurement for signed-off gated-clock netlists only."""
from pathlib import Path
import re

from intuiarch.model import hardware as hw
from intuiarch.contracts import plugin
from intuiarch.protocol import digest, require
from intuiarch.evidence import read, sha
from . import measure as gls


def engine(metadata, offline):
    tools = read(metadata)["engine"]["tools"] if offline else gls.tool_hashes()
    require(set(tools) == set(gls.TOOLS) and all(re.fullmatch(gls.HASH, s) for s in tools.values()),
            "incomplete direct engine record")
    return dict(protocol="intuiarch.direct-icarus/v1", tools=tools)


def instances(build, physical):
    require(physical["status"] == "PASS" and all(physical["gates"].values()), "unclosed layout")
    names = re.findall(r"^\s*(?:sg13g2_\w+|RM_IHPSG13_\w+)\s+([^\s(]+)\s*\(",
                       (build/"netlist.v").read_text(), re.M)
    cells = {n.removeprefix("\\") for n in names}
    require(len(names) == len(cells) == physical["cells"], "incomplete gate netlist")
    return cells


def sample(out, build, tech, report, physical, route, cells, family, offline):
    task, seed = report["task"], report["seed"]
    p = plugin(task)
    ref = report["cases"][family]
    folder = out/family
    require(not folder.is_symlink(), "redirected family")
    result = hw.sample(folder, build, tech, task, family, ref, seed, route, physical, offline)
    manifest = read(folder/"manifest.json")
    worker = read(folder/"worker.json")
    case = p.make_case(family, seed)
    driver = p.drive(case)
    dump = 'module tb;\ninitial begin $dumpfile("gate.vcd"); $dumpvars(2,tb.dut); end\n'
    require((folder/"tb.sv").read_text() == "`timescale 1ns/1ps\n" + driver.replace("module tb;", dump, 1),
            "changed direct stimulus")
    raw = (folder/(family+".gate.log")).read_bytes()
    trace = b"".join(s for s in raw.splitlines(keepends=True) if not s.startswith(b"VCD info:"))
    mismatch = digest(trace) != ref["trace_sha256"]
    expected = {"worker.json", "tb.sv", family+".gate.log", family+".compile.log"}
    if not mismatch:
        expected.update(family+suffix for suffix in (".saif", ".sta.log", ".activity.rpt", ".power.rpt"))
    require(manifest["files"].keys() == expected and sha(manifest) == result["manifest_sha256"],
            "incomplete direct evidence")
    commands = worker["commands"]
    models = list(hw.views(tech)[0])
    calls = [("compile", ["iverilog", "-g2012", "-DFUNCTIONAL", "-s", "tb", "-o", "gate",
                          "tb.sv", "cells.v", "netlist.v", *models], 300),
             ("gate", ["vvp", "-n", "gate"], 1200)]
    if not mismatch:
        # Replay can use a different installation root. The script itself
        # is bound by the batch lock and the measurement metadata.
        script = commands[-1]["command"][-1]
        require(Path(script).parts[-2:] == ("ihp", "timing.tcl"), "wrong STA script")
        calls.append(("sta", ["sta", "-no_init", "-no_splash", "-exit", script], 300))
    wanted = [dict(command=cmd, log=family+"."+label+".log", code=0, expired=False, timeout=timeout)
              for label, cmd, timeout in calls]
    require(sha(commands) == sha(wanted), "inconsistent direct worker evidence")
    if mismatch:
        require(result["status"] == "INSUFFICIENT_EVIDENCE", "unconfirmed gate mismatch")
        return dict(status="INSUFFICIENT_EVIDENCE", detail=family+" gate/RTL transaction mismatch",
                    manifest_sha256=result["manifest_sha256"])
    require(result["status"] == "PASS" and worker["stimulus"] == digest(driver.encode())
            and re.fullmatch(gls.HASH, worker["waveform"]), "unverified gate activity")
    events = p.observe(trace.decode())
    observed = p.check(case, events)
    require(observed["status"] == "PASS" and observed["cycles"] == ref["cycles"]
            and observed["work"] == ref["work"] and tuple(p.activity_window(events)) == (0, ref["cycles"]),
            "functional check, work, cycles or activity window mismatch")
    gls.audit_saif(folder/(family+".saif"), result["activity"], cells=cells)
    require(gls.analyze(folder, family, physical["macros"]) == result["power"], "power mismatch")
    return result
