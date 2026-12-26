"""Four-state power and transaction measurements of a qualified Model build.

The route is never reimplemented. The accelerated four-state GLS and fresh OpenSTA
power reports have their own evidence and do not replace earlier sample archives.
"""
import argparse
import math
from pathlib import Path
import re
import resource
import shutil
import sys
import tempfile

from intuiarch.batch import persist
from intuiarch.model import hardware as hw
from intuiarch.model.activity import FLAT_INSTANCE
from intuiarch.model.macro import SIZES, TT, name, file_sha
from intuiarch.contracts import plugin
from intuiarch.protocol import digest, encode, require
from intuiarch.evidence import read, sha

HERE = Path(__file__).resolve().parent
TCL = ("timing.tcl", "liberty.tcl", "constraints.sdc")
KERNEL = ("largegate.cc", "build.sh", "prepare.py", "measure.py", "gated.py")
TOOLS = ("python3", "g++", "iverilog", "iverilog-vpi", "vvp", "sta")
NETLIST = ("netlist.v", "cells.v", "parasitics.spef")
MACROS = {name(d, w): 10 + 2 * (d.bit_length()-1) + 5*w for d, w in SIZES}
PDK = ("core.v", *(m+".v" for m in MACROS),
       *(m+"_"+TT+".lib" for m in ("sg13g2_stdcell", *MACROS)))
MODULE_BUILD = ["bash", "build.sh", "."]
HASH = r"[a-f0-9]{64}"


def inputs(task, built, report_path):
    """Preserve the original implementation key, even for an older release."""
    doc = read(report_path)
    report = {k: doc[k] for k in ("task", "source", "cases", "seed")}
    families = plugin(task).FAMILIES
    require(doc["status"] == "PASS" and report["task"] == task and
            type(report["seed"]) is int and len(families) == 4 and
            set(report["cases"]) == set(families), "expected four passing Model families")
    for case in report["cases"].values():
        require(case["status"] == "PASS" and type(case["cycles"]) is int and case["cycles"] > 0
                and case["work"] > 0 and re.fullmatch(HASH, case["trace_sha256"]),
                "invalid functional report")
    manifest = read(built/"manifest.json")
    key = manifest["request"]
    require(key["task"] == task and key["source"] == report["source"]
            and re.fullmatch(HASH, key["platform"]) and key["route"] in (1, 2, 3)
            and manifest["files"]["design.sv"] == report["source"]
            and "worker.json" in manifest["files"], "build and report do not match")
    identity = hw.verify(built, key)
    worker = read(built/"worker.json")
    require(worker["code"] == 0 and not worker["expired"], "unsuccessful implementation")
    physical = dict(hw.timing(built), manifest_sha256=identity)
    failed = [k for k, value in physical["gates"].items() if value is not True]
    require(not failed, "implementation gate failure: " + ", ".join(failed))
    require(physical["status"] == "PASS" and physical["cells"] > 0 and physical["area"] > 0
            and all(math.isfinite(physical[k]) for k in ("area", "setup_ns", "hold_ns")),
            "invalid build metrics")
    return report, physical, key["route"], manifest["files"]


def binding(report, physical, route, tech):
    """Lock the exact script, interpreted models, contracts and TT Liberty files."""
    locked = {}
    for line in (HERE.parent/"sha256.txt").read_text().splitlines():
        if line.strip():
            value, filename = line.split()
            locked[filename] = value
    technology = {f: file_sha(tech/f) for f in PDK}
    require(all(locked[f] == h for f, h in technology.items()), "IHP technology changed")
    root = hw.HERE.parent
    contracts = {f.relative_to(root).as_posix(): file_sha(f)
                 for f in sorted((root/"contracts").glob("*.py"))}
    return dict(protocol="intuiarch.largegate/1", scope="one frozen route and workload",
                task=report["task"], source=report["source"], seed=report["seed"], route=route,
                report=sha(report), implementation=physical["manifest_sha256"],
                clock_ns=20, corner=TT, technology=technology, contracts=contracts,
                scripts={f: file_sha(HERE/f) for f in KERNEL},
                framework={f: file_sha(root/f) for f in (
                    "model/hardware.py", "model/judge.py", "model/macro.py", "evidence.py",
                    "batch.py", "protocol.py")},
                sta={f: file_sha(hw.HERE/"ihp"/f) for f in TCL})


def successful(path, command, timeout, env, log, *, early_finish=None):
    result = hw.run(path, command, timeout, env, log)
    if result["expired"] or result["code"]:
        if (type(result["code"]) is int and result["code"] == 1 and result["expired"] is False
                and early_finish is not None and early_finish()):
            return result
        with (path/log).open("rb") as stream:
            stream.seek(max(0, (path/log).stat().st_size - 2000))
            tail = stream.read().decode(errors="replace")
        raise RuntimeError(f"{log} {result}\n{tail}")
    return result


def tool_hashes():
    tools = {}
    for tool in TOOLS:
        path = shutil.which(tool)
        require(path, "missing executable " + tool)
        tools[tool] = file_sha(Path(path).resolve())
    return tools


def compile_module():
    # Build only our own trusted source. Never dlopen a caller-supplied binary.
    tools = tool_hashes()
    with tempfile.TemporaryDirectory(prefix="largegate-build-") as tmp:
        path = Path(tmp)
        for f in ("largegate.cc", "build.sh"):
            shutil.copyfile(HERE/f, path/f)
        job = successful(path, MODULE_BUILD, 180, {}, "build.log")
        module = (path/"largegate.vpi").read_bytes()
        return module, dict(tools=tools, module=digest(module), build=job,
                            compiler_log=file_sha(path/"build.log"))


def calls(cycles):
    return [
        ("prepare", ["python3", "-I", "-B", "prepare.py", "netlist.v", "cells.v", "."], 600),
        ("compile", ["iverilog", "-g2012", "-DFUNCTIONAL", "-s", "tb",
                     "-o", "gate", "tb.sv", "facade.sv"], 300),
        ("gate", ["vvp", "-n", "-M.", "-mlargegate", "gate", "+intuiarch_begin=0", f"+intuiarch_end={cycles}"], 3600),
        ("sta", ["sta", "-no_init", "-no_splash", "-exit", "timing.tcl"], 1800),
    ]


def measurement_steps(cycles, mismatch):
    stages = calls(cycles)
    return stages[:-1] if mismatch else stages


def expected_files(family, mismatch=False, early=False):
    labels = [step + ".log" for step, _, _ in measurement_steps(1, mismatch)]
    if not mismatch:
        labels.extend(("activity.rpt", "power.rpt"))
    files = {"worker.json", "tb.sv", "facade.sv", "graph.json", *(family+"."+f for f in labels)}
    if not early:
        files.update(("events.json", family+".saif"))
    return files


def testbench(driver):
    require("module tb;" in driver and "dut(.*)" in driver, "unknown Model driver")
    return ("`timescale 1ns/1ps\n" + driver).encode()


def early_finish(path, family, ref):
    """Confirm an early numbered END from the raw merged simulator log.

    Four-state data may itself be invalid. This check only admits a negative
    verdict and never supplies repaired data to an observer or score.
    """
    if (path/"events.json").exists() or (path/"events.saif").exists():
        return False
    raw = (path/(family+".gate.log")).read_bytes()
    diagnostic = b"largegate: incomplete clock\n"
    if raw.count(diagnostic) != 1 or digest(raw) == ref["trace_sha256"]:
        return False
    # Buffered simulator output and stderr share a file descriptor. The
    # diagnostic can split a line even though it ran after $finish.
    text = raw.replace(diagnostic, b"")
    if digest(text) == ref["trace_sha256"] or not text.endswith(b"\n"):
        return False
    lines = text[:-1].split(b"\n")
    end = re.fullmatch(rb"END ([1-9]\d{0,8})", lines.pop())
    if not lines or not end or int(end[1]) >= ref["cycles"]:
        return False
    # Require a cycle-indexed trace with a single terminal record. Include
    # quiet guard cycles when comparing with the reference clock window.
    last = -1
    for line in lines:
        row = re.fullmatch(rb"[A-Za-z][A-Za-z0-9_]* (\d{1,9}) [-A-Za-z0-9_ +.]+", line)
        if not row or line.startswith(b"END ") or not last < int(row[1]) < int(end[1]):
            return False
        last = int(row[1])
    return True


def transactions(path, family, p, case, driver, ref):
    require((path/"tb.sv").read_bytes() == testbench(driver), "driver changed")
    raw = (path/(family+".gate.log")).read_bytes()
    trace = digest(raw)
    if trace != ref["trace_sha256"]:
        return trace
    events = p.observe(raw.decode())
    checked = p.check(case, events)
    require(checked["status"] == "PASS" and checked["work"] == ref["work"]
            and checked["cycles"] == ref["cycles"]
            and tuple(p.activity_window(events)) == (0, ref["cycles"]),
            "functional check, work, cycles or activity window mismatch")
    return trace


def graph_evidence(path, physical, files):
    graph = read(path/"graph.json")
    require(graph["netlist_sha256"] == files["netlist.v"] and graph["cells_sha256"] == files["cells.v"]
            and graph["graph_sha256"]["facade.sv"] == file_sha(path/"facade.sv"),
            "input graph changed")
    count = physical["macros"]
    require({k: v for k, v in graph["cells"].items() if k in MACROS} == count
            and graph["instances"] == physical["cells"] == sum(graph["cells"].values())
            and graph["sram_instances"] == sum(count.values())
            and graph["sram_pins"] == sum(MACROS[k]*v for k, v in count.items()),
            "incomplete cell or SRAM coverage")
    return graph


def activity(path, physical, files, ref):
    graph, info = graph_evidence(path, physical, files), read(path/"events.json")
    require(all(info[k] == graph[k] for k in ("instances", "sram_instances", "sram_pins")),
            "incomplete cell or SRAM coverage")
    require(info["duration_ns"] == 20*ref["cycles"] and info["clock_toggles"] == 2*ref["cycles"]
            and info["recorded_pin_ns"] == graph["signals"]*info["duration_ns"]
            and 0 <= info["unknown_pin_ns"] <= info["recorded_pin_ns"], "invalid activity window")
    return info


def audit_saif(path, info, *, cells=None):
    """Recompute the activity totals from the raw native report in one pass."""
    row = re.compile(rb"\((\S+) \(T0 (\d+)\) \(T1 (\d+)\) \(TX (\d+)\) \(TZ (\d+)\) \(TC (\d+)\)\)\n")
    names = sorted(n.encode() for n in cells) if cells is not None else None
    pattern = FLAT_INSTANCE.encode() if names is not None else rb"[a-zA-Z_][a-zA-Z0-9_$]*"
    instance_row = re.compile(rb"\(INSTANCE (" + pattern + rb")\n")
    require(names is None or len(names) == info["instances"], "wrong instance count")
    instances = signals = unknown = macros = macro_pins = 0
    clock = False
    with path.open("rb") as stream:
        require(stream.readline() == b'(SAIFILE (SAIFVERSION "2.0") (DIRECTION "backward") (DIVIDER /)\n',
                "unexpected SAIF header")
        match = re.fullmatch(rb"\(TIMESCALE 1 (ns|ps)\) \(DURATION (\d+)\) \(INSTANCE dut\n", stream.readline())
        require(match, "missing DUT or duration")
        unit = 1 if match[1] == b"ns" else 1000
        duration = int(match[2])
        require(duration == unit*info["duration_ns"], "SAIF duration mismatch")
        previous = b""
        for index in range(info["instances"] + 1):
            if index:
                instance = instance_row.fullmatch(stream.readline())
                require(instance and previous < instance[1], "duplicate or missing gate")
                require(names is None or names[index-1] == instance[1], "wrong annotated cell")
                previous = instance[1]
                instances += 1
            require(stream.readline() == b"(NET\n", "missing SAIF net group")
            pins = set()
            end = b"))\n" if index else b")\n"
            while (line := stream.readline()) != end:
                m = row.fullmatch(line)
                require(m and m[1] not in pins, "invalid or duplicate activity row")
                pins.add(m[1])
                t0, t1, tx, tz, tc = (int(m[k]) for k in range(2, 7))
                require(t0 + t1 + tx + tz == duration, "residency mismatch")
                unknown += tx+tz
                signals += 1
                if not index and m[1] == b"clk":
                    clock = (2*t0 == 2*t1 == duration and tc == info["clock_toggles"])
            require(pins, "empty SAIF instance")
            if index and b"A_CLK" in pins:
                macros += 1
                macro_pins += len(pins)
                require(b"A_BIST_EN" in pins and len(pins) in MACROS.values(), "incomplete SRAM")
        require(stream.read(4) == b"))\n", "unexpected SAIF tail")
    require(clock and instances == info["instances"] and macros == info["sram_instances"]
            and macro_pins == info["sram_pins"] and unknown/unit == info["unknown_pin_ns"]
            and signals*info["duration_ns"] == info["recorded_pin_ns"], "SAIF summary mismatch")


def analyze(path, family, macros):
    analysis = hw.power(path, family, macros)
    coverage = (path/(family+".activity.rpt")).read_text()
    require(re.findall(r"^unannotated\s+(\d+)", coverage, re.M) == ["0"]
            and re.findall(r"^saif\s+(\d+)", coverage, re.M) == [str(analysis["annotated"])],
            "ambiguous or missing SAIF annotation")
    sta = (path/(family+".sta.log")).read_text()
    require("COVERAGE_OK 1" in sta and "(VIOLATED)" not in sta
            and all(hw.number(r"^worst slack "+k+r"\s+(\S+)", sta) >= 0 for k in ("min", "max")),
            "fresh STA failed setup, hold, coverage or electrical checks")
    return analysis


def produce(path, built, tech, module, job, physical, files, family, p, case, driver, ref):
    for f in NETLIST:
        shutil.copyfile(built/f, path/f)
        require(file_sha(path/f) == files[f], f+" changed during copy")
    for f in PDK:
        shutil.copyfile(tech/f, path/f)
        require(file_sha(path/f) == job["technology"][f], "technology changed during copy")
    for f in TCL:
        shutil.copyfile(hw.HERE/"ihp"/f, path/f)
    shutil.copyfile(HERE/"prepare.py", path/"prepare.py")
    (path/"largegate.vpi").write_bytes(module)
    (path/"tb.sv").write_bytes(testbench(driver))
    env = dict(TOP=p.TOP, PERIOD_NS="20", FAMILY=family, PLATFORM=".",
               OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
    commands = []
    for label, command, timeout in calls(ref["cycles"]):
        allow = (lambda: early_finish(path, family, ref)) if label == "gate" else None
        commands.append(successful(path, command, timeout, env, family+"."+label+".log",
                                   early_finish=allow))
        if label == "gate":
            early = commands[-1]["code"] == 1
            if not early:
                (path/"events.saif").rename(path/(family+".saif"))
            trace = transactions(path, family, p, case, driver, ref)
            mismatch = trace != ref["trace_sha256"]
            require(not early or mismatch, "early finish without transaction mismatch")
            if mismatch:
                break
    info = None if early else activity(path, physical, files, ref)
    if not mismatch:
        analyze(path, family, physical["macros"])
    result = dict(status="INSUFFICIENT_EVIDENCE" if mismatch else "PASS",
                  commands=commands, stimulus=digest(driver.encode()),
                  trace=trace, activity=info, saif=None if early else file_sha(path/(family+".saif")),
                  graph=file_sha(path/"graph.json"))
    persist(path/"worker.json", encode(result))
    return mismatch, early


def sample(out, built, tech, job, module, report, physical, files, family, offline):
    folder = out/family
    p = plugin(report["task"])
    ref = report["cases"][family]
    case = p.make_case(family, report["seed"])
    driver = p.drive(case)
    key = dict(family=family, implementation=physical["manifest_sha256"], seed=report["seed"],
               reference=sha(ref), measurement=sha(job), stimulus=digest(driver.encode()))
    fresh = not offline and not folder.exists()
    require(not folder.is_symlink(), "redirected family")
    if fresh:
        with tempfile.TemporaryDirectory(prefix="largegate-power-") as tmp:
            path = Path(tmp)
            mismatch, early = produce(path, built, tech, module, job, physical, files, family, p, case, driver, ref)
            hw.archive(path, folder, key, expected_files(family, mismatch, early))
    checksum = hw.verify(folder, key)
    # Reconstruct the verdict from the sealed raw output, independently of
    # the worker status. Only a proven early finish can explain exit code 1.
    sealed = read(folder/"manifest.json")["files"]
    require(family+".gate.log" in sealed, "missing gate transcript")
    trace = sealed[family+".gate.log"]
    mismatch = trace != ref["trace_sha256"]
    early = "events.json" not in sealed
    require(set(sealed) == expected_files(family, mismatch, early), "incomplete evidence")
    worker = read(folder/"worker.json")
    wanted = [dict(command=cmd, log=family+"."+label+".log", code=0, expired=False, timeout=timeout)
              for label, cmd, timeout in measurement_steps(ref["cycles"], mismatch)]
    if early:
        require(mismatch and early_finish(folder, family, ref),
                "unconfirmed early gate finish")
        graph_evidence(folder, physical, files)
        wanted[-1]["code"] = 1
        info = saif = None
    else:
        info = activity(folder, physical, files, ref)
        saif = file_sha(folder/(family+".saif"))
    status = "INSUFFICIENT_EVIDENCE" if mismatch else "PASS"
    require(sha(worker["commands"]) == sha(wanted) and worker["status"] == status and worker["activity"] == info
            and worker["stimulus"] == key["stimulus"]
            and worker["graph"] == file_sha(folder/"graph.json")
            and worker["saif"] == saif
            and worker["trace"] == trace == file_sha(folder/(family+".gate.log")),
            "inconsistent gate worker evidence")
    if not fresh:
        require(transactions(folder, family, p, case, driver, ref) == trace, "changed gate trace")
    if not early:
        audit_saif(folder/(family+".saif"), info)
    if mismatch:
        return dict(status=status, detail=family+" gate/RTL transaction mismatch",
                    manifest_sha256=checksum)
    analysis = analyze(folder, family, physical["macros"])
    seconds = ref["cycles"]*20e-9
    return dict(status="PASS", seconds=seconds, latency_ns=ref["cycles"]*20, work=ref["work"],
                power=analysis, energy=seconds*analysis["total"]["total_w"], activity=info,
                manifest_sha256=checksum)


def measure(task, tech, build, report, out, *, offline=False, family=None):
    report, physical, route, files = inputs(task, build, report)
    families = plugin(task).FAMILIES
    require(family is None or family in families, "unknown family")
    task_key = binding(report, physical, route, tech)
    metadata = out/"measurement.json"
    module = None
    require(not out.is_symlink(), "redirected output")
    if not offline:
        out.mkdir(parents=True, exist_ok=True)
    # The accelerator assumes all flops use the root clock. Select the
    # full-netlist simulator before any family runs, including on replay.
    direct = ("timing.rpt" in files and
              "Path Group: gated clock" in (build/"timing.rpt").read_text().splitlines())
    if direct:
        from intuiarch.model.largegate import gated
        provenance = gated.engine(metadata, offline)
        cells = gated.instances(build, physical)
    elif not offline:
        module, provenance = compile_module()
    else:
        provenance = read(metadata)["engine"]
        require(set(provenance["tools"]) == set(TOOLS) and
                all(re.fullmatch(HASH, s) for s in (*provenance["tools"].values(), provenance["module"]))
                and provenance["build"]["command"] == MODULE_BUILD and provenance["build"]["code"] == 0,
                "incomplete engine record")
    job = dict(task_key, engine=provenance)
    persist(metadata, encode(job), offline)
    rows = {}
    order = [family, *(f for f in families if f != family)] if family else families
    for f in order:
        replay = offline or (family is not None and f != family)
        if direct:
            row = gated.sample(out, build, tech, report, physical, route, cells, f, replay)
        else:
            row = sample(out, build, tech, job, module, report, physical, files, f, replay)
        if row["status"] == "INSUFFICIENT_EVIDENCE":
            persist(out/"route.json", encode(row), offline)
            return row
        rows[f] = [row]
        if family and not all((out/item).exists() for item in families):
            require(not (out/"route.json").exists(), "incomplete sealed route")
            return dict(status="PARTIAL", family=family, sample=row)
    result = dict(physical, families=rows, implementation_sha256=physical["manifest_sha256"],
                  manifest_sha256=sha([physical, rows]))
    persist(out/"route.json", encode(result), offline)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", required=True)
    for option in ("tech", "build", "report", "out"):
        parser.add_argument("--"+option, type=Path, required=True)
    parser.add_argument("--family", help="run or recheck one family, then seal when all four exist")
    parser.add_argument("--offline", action="store_true", help="verify sealed evidence without invoking EDA")
    args = parser.parse_args()
    # A caller may impose a tighter hard address-space cap than the default
    # implementation worker. Never request a higher prlimit than it allows.
    hard = resource.getrlimit(resource.RLIMIT_AS)[1]
    if hard != resource.RLIM_INFINITY:
        hw.MAX_RAM = min(hw.MAX_RAM, hard // 1024**3)
    result = measure(**vars(args))
    sys.stdout.buffer.write(encode(result))


if __name__ == "__main__":
    main()
