"""IHP SG13G2 physical worker. One implementation is reused for both blind sets."""
from collections import Counter
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from ..batch import persist
from ..contracts import plugin
from ..interface import validate_rtl
from ..protocol import digest, encode, require
from ..scoring import GATES
from ..evidence import read, sha
from .activity import convert
from . import deadline, supply
from .judge import execute, views
from .macro import SIZES, TT, file_sha, name

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE/"flow"
MAX_RAM = 12
MAX_FILE = 8 * 1024**3


def platform():
    return dict(id="ihp-sg13g2-tt-50MHz-common4", corner=TT, clock_ns=20, workers=3, seeds=[1,2,3],
                software={x:subprocess.check_output([x,"-version"],text=True,timeout=15).strip()
                          for x in ("openroad","sta")}, driver=file_sha(Path(__file__)),
                scripts={str(f.relative_to(HERE)):file_sha(f) for d in (SCRIPTS,HERE/"ihp")
                         for f in d.iterdir() if f.is_file()},
                converter=file_sha(HERE.parent/"vcd.py"),
                activity="zero delay gate simulation, synchronized to the transaction window",
                backend_seconds=deadline.LIMIT, maximum_ram_gib=MAX_RAM, maximum_file_gib=MAX_FILE//1024**3)


def number(pattern, text):
    m = re.search(pattern,text,re.M)
    require(m, "missing report field "+pattern)
    return float(m[1])


def evidence(folder, key, include):
    return dict(request=key, files={p.name:file_sha(p) for p in sorted(folder.iterdir())
                                    if p.name in include and p.is_file() and not p.is_symlink()})


def verify(folder, key):
    doc = read(folder/"manifest.json")
    require(doc["request"] == key and doc["files"], "physical input mismatch")
    require(doc == evidence(folder,key,doc["files"]), "native evidence changed")
    return sha(doc)


def archive(path, folder, key, include):
    with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        out = Path(tmp)/"sealed"
        out.mkdir()
        doc = evidence(path,key,include)
        for filename in doc["files"]:
            shutil.copyfile(path/filename,out/filename)
        persist(out/"manifest.json",encode(doc))
        out.rename(folder)


def run(path, cmd, timeout, env, log):
    with tempfile.TemporaryFile() as log_file:
        rc, expired = execute(path,cmd,timeout,log_file,subprocess.STDOUT,ram=MAX_RAM,
                              limit=MAX_FILE,extra=env)
        log_file.seek(0)
        with (path/log).open("wb") as output:
            shutil.copyfileobj(log_file,output)
    # A shorter per-tool timeout can leave no gate transcript to verify.
    deadline.check(tool_expired=expired)
    return dict(code=rc, expired=expired, log=log, command=cmd,timeout=timeout)


def environment(tech, task, route):
    return dict(PLATFORM=str(tech.resolve()), TOP=plugin(task).TOP, PERIOD_NS="20",
                ROUTE_SEED=str(route), OMP_NUM_THREADS="3", OPENBLAS_NUM_THREADS="1")


def build(folder, tech, task, source, route, lock, offline=False):
    require(route in (1,2,3),"invalid route")
    validate_rtl(source.encode())
    key = dict(task=task, source=digest(source.encode()), route=route, platform=lock)
    if not offline and not folder.exists():
        folder.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="intuiarch-route-") as tmp:
            path = Path(tmp)
            (path/"design.sv").write_text(source)
            (path/"sram.v").write_bytes(views(tech)[1])
            result = run(path,["bash",str(SCRIPTS/"implement.sh")],deadline.LIMIT,
                         environment(tech,task,route),"implementation.log")
            persist(path/"worker.json",encode(result))
            archive(path, folder, key, {"design.sv","sram.v","mapped.v","netlist.v","cells.v",
                    "routed.def","drc.rpt","route.rpt","synth.log","timing.rpt","area.rpt",
                    "parasitics.spef","parasitic-coverage.rpt","implementation.log","worker.json"})
    checksum = verify(folder,key)
    job = read(folder/"worker.json")
    require(job["timeout"] == deadline.LIMIT, "different backend budget")
    if job["code"]:
        tail = ""
        for f in ("implementation.log","synth.log","route.rpt","timing.rpt"):
            if (folder/f).exists() and (folder/f).stat().st_size:
                with (folder/f).open("rb") as stream:
                    stream.seek(max(0,(folder/f).stat().st_size-1800))
                    tail = stream.read().decode(errors="replace")
        status = "INFRA_ERROR"
        if job["expired"] or job["code"] in (124,153):
            status = "BUDGET_EXCEEDED"
        elif re.search(r"max buffer count reached|congestion too high|routing finished with congestion|unable to place|not enough space|"
                       r"incomplete routing|design has violations|utilization exceeds|"
                       r"syntax error|cannot be mapped|unsupported cell type|logic loop|"
                       r"no valid mapping|multiple conflicting drivers",tail,re.I):
            status = "PHYSICAL_FAIL"
        return dict(status=status,detail=tail[-1000:],manifest_sha256=checksum)
    point = timing(folder)
    from .report_integrity import verify_signoff
    verify_signoff(folder, read(folder/"manifest.json"), point)
    supply.verify(folder, tech, point["macros"])
    return dict(point, manifest_sha256=checksum)


def timing(folder):
    files = read(folder/"manifest.json")["files"]
    require({"routed.def","drc.rpt","netlist.v","cells.v","parasitics.spef","route.rpt",
             "timing.rpt","area.rpt","synth.log","mapped.v"} <= files.keys(), "incomplete route")
    timing = (folder/"timing.rpt").read_text()
    route = (folder/"route.rpt").read_text()
    area = (folder/"area.rpt").read_text()
    drc = (folder/"drc.rpt").read_text()
    require("INTUIARCH_ROUTED" in route and "INTUIARCH_STA_DONE" in timing
            and "Error:" not in timing and "[ERROR" not in route, "incomplete STA")
    require(re.search(r"^SPEF_ANNOTATION unconnected=\d+ loaded_missing=0 partial=0$",timing,re.M),
            "incomplete loaded-driver parasitics")
    require(not drc.strip() or "violation type" in drc,"unknown DRC result")
    counts = Counter(re.findall(r"^\s*(RM_IHPSG13_\w+)\s+",(folder/"netlist.v").read_text(),re.M))
    require(counts.total() == number(r"^macros (\d+)",area)
            and counts.keys() <= {name(*size) for size in SIZES}, "unpriced macro")
    setup = number(r"^worst slack max\s+(\S+)",timing)
    hold = number(r"^worst slack min\s+(\S+)",timing)
    gates = dict.fromkeys(GATES,True)
    gates.update(drc=not drc.strip(),setup=setup>=0,hold=hold>=0,constrained="COVERAGE_OK 1" in timing,
                 electrical=timing.count("(VIOLATED)") == timing.count("slack (VIOLATED)"))
    return dict(status="PASS",gates=gates,area=number(r"^area_um2 (\S+)",area),
                setup_ns=setup,hold_ns=hold,cells=int(number(r"^cells (\d+)",area)),macros=dict(counts),
                drc_violations=drc.count("violation type"),warnings=dict(Counter(
                    re.findall(r"\[WARNING ([-A-Z0-9]+)\]",route))))


def power(folder, family, macros):
    log = (folder/(family+".sta.log")).read_text()
    require("INTUIARCH_STA_DONE" in log and "Error:" not in log, "incomplete power analysis")
    activity = (folder/(family+".activity.rpt")).read_text()
    power = (folder/(family+".power.rpt")).read_text()
    annotated = int(number(r"^saif\s+(\d+)",activity))
    require(annotated>0 and not number(r"^unannotated\s+(\d+)",activity),"missing activity")
    def group(label):
        rows = [line.split() for line in power.splitlines() if line.strip().startswith(label+" ")]
        require(len(rows)==1 and len(rows[0])>=5,"missing power group "+label)
        a,b,c,d = map(float,rows[0][1:5])
        require(abs(a+b+c-d) <= 1e-6*d and min(a,b,c)>=0, "power sum mismatch")
        return dict(internal_w=a,switching_w=b,leakage_w=c,total_w=d)
    total, macro = group("Total"), group("Macro")
    require(total["total_w"] > 0 and macro["total_w"] <= total["total_w"],"invalid total power")
    if macros:
        require(macro["internal_w"] > 0 and macro["leakage_w"] > 0,"SRAM power missing")
    else:
        require(macro["total_w"] == 0,"unknown SRAM power")
    return dict(total=total,macro=macro,annotated=annotated)


def gate_case(path, tech, task, family, seed, reference, route):
    p = plugin(task)
    case = p.make_case(family,seed)
    driver = p.drive(case)
    require("module tb;" in driver and "dut(.*)" in driver,"unknown testbench")
    dump = 'module tb;\ninitial begin $dumpfile("gate.vcd"); $dumpvars(2,tb.dut); end\n'
    (path/"tb.sv").write_text("`timescale 1ns/1ps\n"+driver.replace("module tb;",dump,1))
    env = environment(tech,task,route)
    commands = []
    def invoke(cmd, label, timeout):
        call = run(path,cmd,timeout,env,family+"."+label+".log")
        commands.append(call)
        if call["code"]:
            raise RuntimeError(label)
    try:
        models = list(views(tech)[0])
        invoke(["iverilog","-g2012","-DFUNCTIONAL","-s","tb","-o","gate",
                "tb.sv","cells.v","netlist.v",*models],"compile",300)
        invoke(["vvp","-n","gate"],"gate",1200)
        data = (path/(family+".gate.log")).read_bytes()
        transcript = b"".join(s for s in data.splitlines(keepends=True) if not s.startswith(b"VCD info:"))
        if digest(transcript) != reference["trace_sha256"]:
            return dict(status="INSUFFICIENT_EVIDENCE",detail="gate and RTL trace differ",commands=commands)
        events = p.observe(transcript.decode())
        observed = p.check(case,events)
        require(observed["status"]=="PASS" and observed["cycles"]==reference["cycles"]
                and observed["work"]==reference["work"],"work mismatch")
        first,last = p.activity_window(events)
        require(last-first == observed["cycles"],"activity duration mismatch")
        info = convert(path/"gate.vcd",path/(family+".saif"),first,last)
        env["FAMILY"] = family
        invoke(["sta","-no_init","-no_splash","-exit",str(HERE/"ihp/timing.tcl")],"sta",300)
        return dict(status="PASS",activity=info,trace=digest(transcript),commands=commands,
                    stimulus=digest(driver.encode()),waveform=file_sha(path/"gate.vcd"))
    except RuntimeError as exc:
        call = commands[-1]
        status = "BUDGET_EXCEEDED" if call["expired"] or call["code"]==-25 else "INFRA_ERROR"
        return dict(status=status,detail=str(exc),commands=commands)
    except ValueError as exc:
        return dict(status="INFRA_ERROR",detail=str(exc),commands=commands)


def sample(folder, built, tech, task, family, reference, seed, route, physical, offline):
    key = dict(implementation=physical["manifest_sha256"],reference=sha(reference),seed=seed,family=family)
    if not offline and not folder.exists():
        folder.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="intuiarch-gate-") as tmp:
            path = Path(tmp)
            for filename in ("netlist.v","cells.v","parasitics.spef"):
                shutil.copyfile(built/filename,path/filename)
            for filename, data in views(tech)[0].items():
                (path/filename).write_bytes(data)
            row = gate_case(path,tech,task,family,seed,reference,route)
            persist(path/"worker.json",encode(row))
            archive(path,folder,key,{"worker.json","tb.sv",*(p.name for p in path.glob(family+".*"))})
    checksum = verify(folder,key)
    result = read(folder/"worker.json")
    if result["status"] != "PASS":
        return dict(result,manifest_sha256=checksum)
    data = (folder/(family+".gate.log")).read_bytes()
    transcript = b"".join(s for s in data.splitlines(keepends=True) if not s.startswith(b"VCD info:"))
    require(result["trace"]==reference["trace_sha256"]==digest(transcript),"transaction mismatch")
    info = result["activity"]
    require(info["instances"]==physical["cells"] and info["sram_instances"]==sum(physical["macros"].values()),
            "not all cells or macros captured")
    require(info["clock_toggles"] == 2*reference["cycles"]
            and info["duration_ns"]==20*reference["cycles"], "activity time mismatch")
    analysis = power(folder,family,physical["macros"])
    seconds = reference["cycles"]*20e-9
    return dict(status="PASS",seconds=seconds,latency_ns=20*reference["cycles"],energy=analysis["total"]["total_w"]*seconds,
                work=reference["work"],power=analysis,activity=info,manifest_sha256=checksum)


def implement(root, tech, report, source, route, lock, offline=False):
    task = report["task"]
    require(report["status"]=="PASS" and report["source"] == digest(source.encode()),
            "implement only accepted RTL")
    base = root/"physical"/task/report["source"]/str(route)
    # Use exactly the same implementation, repair policy, wall budget and
    # accelerated gate worker as the public qualification process.
    from . import common
    engine = read(common.LOCK_PATH)
    if not offline:
        (base/"inputs").mkdir(parents=True, mode=0o700, exist_ok=True)
    rtl = base/"inputs"/"design.sv"
    cases = base/"inputs"/(sha(report)+".json")
    persist(rtl, source.encode(), offline)
    persist(cases, encode(report), offline)
    persist(base/"inputs"/"scope.json", encode(dict(authorization=lock, flow=sha(engine))), offline)
    run = common.run(engine, tech, rtl, task, cases, route, base, offline)
    details = {k: run[k] for k in ("attempts","retries","initial_status","recovered",
                                   "elapsed_ns","clock_sha256","backend_seconds","flow")}
    if run["status"] == "PASS":
        return dict(run["physical"], **details)
    return dict(status=run["status"], detail=run.get("detail") or
                ", ".join(run["attempts"][-1]["failed"]), **details)
