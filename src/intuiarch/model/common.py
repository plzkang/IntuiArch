"""One precommitted physical procedure for accepted RTL, with no task-specific switches."""
import argparse
from math import isfinite
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
import shutil
import sys
import tempfile

from . import deadline, report_integrity
from .largegate import measure as gls
from intuiarch.batch import exclusive, persist
from intuiarch.model import hardware as hw
from intuiarch.model.macro import file_sha, technology
from intuiarch.contracts import TASKS, plugin
from intuiarch.protocol import digest, encode, require
from intuiarch.session import installed_tools
from intuiarch.scoring import GATES
from intuiarch.evidence import read, sha

HERE = Path(__file__).resolve().parent
BASE = HERE / "flow/route.tcl"
LOCK_PATH = HERE / "common.lock.json"
STEPS = ("base", "hold")
# One immutable hold-only retry per physical seed. The repair headroom is the
# increment in the last pre-route hold margin. Neither margin changes signoff.
BASE_MARGIN_PS, RETRY_MARGIN_PS = 220, 470
RECOVERY = dict(max_retries_per_seed=1, triggers=["hold"], max_deficit_ps=RETRY_MARGIN_PS-BASE_MARGIN_PS,
                requires_complete_route=True, same_rtl=True, same_seed=True)
PROTOCOL = "intuiarch.common-implementation/4"
BINARIES = (*gls.TOOLS, "yosys", "yosys-abc", "openroad")
PHYSICAL = ("constrained", "drc", "electrical", "hold", "routed", "setup")


def script(step):
    """All changes are to implementation effort. Final STA and DRC never change."""
    require(step in STEPS, "unknown physical stage")
    text = BASE.read_text()
    if step == "base":
        return text.encode()
    text = text.replace("\nglobal_route -congestion", "\nreport_worst_slack -max\n"
                        "report_worst_slack -min\nglobal_route -congestion")
    text = text.replace("hold_margin 0.27", "hold_margin 0.51")
    text = text.replace(f"hold_margin {BASE_MARGIN_PS/1000:.2f}", f"hold_margin {RETRY_MARGIN_PS/1000:.2f}")
    text = text.replace("-max_fanout\nreport_worst", "-max_fanout\nreport_worst_slack -max\nreport_worst")
    return text.encode()


def sources():
    return dict(driver=file_sha(Path(__file__)), pdk_catalog=file_sha(HERE/"sha256.txt"),
                steps={name:digest(script(name)) for name in STEPS},
                framework={str(f.relative_to(hw.HERE.parent)):file_sha(f)
                           for f in [hw.HERE/f"{s}.py" for s in ("hardware","judge","macro","activity","supply","deadline","report_integrity")]
                           + [hw.HERE.parent/f"{s}.py" for s in ("protocol","session","batch","evidence","interface","scoring")]
                           + sorted((hw.HERE.parent/"contracts").glob("*.py"))},
                kernel={s:file_sha(gls.HERE/s) for s in gls.KERNEL})


def freeze(tech):
    paths = {key:shutil.which(key) for key in BINARIES}
    require(all(paths.values()), "missing EDA or four-state simulation tools")
    return dict(protocol=PROTOCOL, order=list(STEPS), selection="first closed layout", recovery=RECOVERY,
                backend_seconds=deadline.LIMIT, clock_ns=20, routes=[1,2,3], physical_gates=list(PHYSICAL),
                technology=sha(technology(tech.resolve())), sources=sources(),
                tools=installed_tools(), platform=hw.platform(),
                binaries={key:file_sha(Path(path).resolve()) for key,path in paths.items()})


def validate(lock, tech, offline):
    require(lock["backend_seconds"] == deadline.LIMIT and lock["protocol"] == PROTOCOL and lock["recovery"] == RECOVERY and lock["order"] == list(STEPS)
            and lock["routes"] == [1,2,3] and lock["physical_gates"] == list(PHYSICAL)
            and lock["selection"] == "first closed layout" and lock["clock_ns"] == 20
            and lock["platform"]["clock_ns"] == 20 and lock["sources"] == sources()
            and lock["technology"] == sha(technology(tech.resolve())), "inconsistent common flow")
    if not offline:
        require(lock == freeze(tech), "frozen physical tools or scripts changed")


def platform(lock, step):
    result = deepcopy(lock["platform"])
    result["scripts"]["flow/route.tcl"] = lock["sources"]["steps"][step]
    return result


@contextmanager
def recipe(step, locked, offline):
    """Use trusted sources only. Each job must run in its own worker process."""
    if offline:
        yield
        return
    original = hw.SCRIPTS
    with tempfile.TemporaryDirectory(prefix="intuiarch-common-") as temp:
        root = Path(temp)
        root.chmod(0o755)
        for name, expected in platform(locked, step)["scripts"].items():
            dest = root/name
            dest.parent.mkdir(exist_ok=True)
            dest.parent.chmod(0o755)
            data = script(step) if name == "flow/route.tcl" else (hw.HERE/name).read_bytes()
            require(digest(data) == expected, "physical recipe drift")
            dest.write_bytes(data)
            dest.chmod(0o644)
        try:
            hw.SCRIPTS = root/"flow"
            yield
        finally:
            hw.SCRIPTS = original


def attempt(folder, task, rtl, tech, route, lock, step, offline):
    if not offline:
        folder.mkdir(exist_ok=True)
    with exclusive(folder):
        source = file_sha(rtl)
        request = dict(protocol=PROTOCOL,
                       task=task, source=source, route=route, technology=lock["technology"],
                       recipe=lock["sources"]["driver"],
                       hardware=platform(lock, step), tools=lock["tools"])
        persist(folder/"implementation.json",encode(request),offline)
        with recipe(step,lock,offline):
            built = hw.build(folder/"build",tech,task,rtl.read_text(),route,sha(request),offline)
        result = dict(task=task,source=source,implementation=sha(request),physical=built,
                      placement_route_sta=built["status"] == "PASS" and all(built["gates"].values()))
        persist(folder/"implementation-result.json",encode(result),offline)
        return built


def classify(point):
    """Any other failure or incomplete evidence precludes a second placement."""
    status = point["status"]
    if status != "PASS":
        return status, [], False
    gates = point["gates"]
    require(set(gates) == set(GATES) and all(type(v) is bool for v in gates.values()),
            "missing or invalid physical gate")
    setup, hold = point["setup_ns"], point["hold_ns"]
    require(all(type(v) in (int,float) and isfinite(v) for v in (setup,hold))
            and gates["setup"] == (setup >= 0) and gates["hold"] == (hold >= 0)
            and gates["drc"] == (point["drc_violations"] == 0), "inconsistent signoff evidence")
    failed = sorted(k for k,v in gates.items() if not v)
    if not failed:
        return "PASS", [], False
    allowed = (failed == RECOVERY["triggers"] and -hold*1000 <= RECOVERY["max_deficit_ps"])
    return "PHYSICAL_FAIL", failed, allowed


def select(run_step):
    """No reroll for bad transactions, tool errors, other gates or better PPA."""
    history = []
    for index, step in enumerate(STEPS):
        point = run_step(step)
        status, failed, allowed = classify(point)
        retry = allowed and index < RECOVERY["max_retries_per_seed"]
        history.append(dict(step=step, status=status, failed=failed, retry=retry, evidence=sha(point)))
        if not retry:
            break
    return history


def _window(out, key, report, offline):
    """Allocate one immutable slot per workload. Charge preceding slots once.

    The enclosing route lock serializes acceptance and blind review. Queue time
    between complete workloads is free. An interrupted slot must finish or time
    out before a different workload can be admitted.
    """
    carry, prior = 0, None
    for index in range(len(list(out.glob("window-*.json"))) + 1):
        path = out/f"window-{index}.json"
        slot = read(path) if path.is_file() else dict(report=report, previous=prior)
        name = slot["report"]
        require(isinstance(name, str) and len(name) == 64 and
                all(c in "0123456789abcdef" for c in name), "invalid workload id")
        persist(path, encode(dict(report=name, previous=prior)), offline)
        binding = dict(**key, report=name, window=index, previous=prior)
        if name == report:
            return binding, carry
        dest = out/"measurements"/name
        require(sha(read(dest/"cases.json")) == name, "changed preceding workload")
        with deadline.backend_clock(dest, binding, True, carried_ns=carry) as previous:
            pass
        timer = read(dest/"backend-clock.json")
        result = read(dest/"result.json")
        require(all(result[k] == v for k,v in binding.items()) and
                result["clock_sha256"] == sha(timer) and result["elapsed_ns"] == timer["elapsed_ns"]
                and bool(result.get("timed_out")) == previous.timed_out, "unbound preceding charge")
        carry = (deadline.LIMIT*10**9 if previous.timed_out or result["status"]=="BUDGET_EXCEEDED"
                 else timer["elapsed_ns"])
        prior = sha(result)
    raise ValueError("invalid workload order")


def run(lock, tech, rtl, task, report, route, out, offline=False):
    validate(lock, tech, offline)
    record = read(report)
    source = file_sha(rtl)
    require(task in TASKS and type(route) is int and route in lock["routes"]
            and record["task"] == task and record["source"] == source
            and record["status"] == "PASS" and set(record["cases"]) == set(plugin(task).FAMILIES)
            and all(row["status"] == "PASS" for row in record["cases"].values()),
            "requires accepted RTL with all four matching families")
    if not offline:
        out.mkdir(parents=True, mode=0o700, exist_ok=True)
    with exclusive(out):
        key = dict(flow=sha(lock),task=task,source=source,route=route)
        persist(out/"request.json",encode(key),offline)
        dest = out/"measurements"/sha(record)
        if not offline:
            dest.mkdir(parents=True, exist_ok=True)
        persist(dest/"cases.json", encode(record), offline)
        binding, carry = _window(out, key, sha(record), offline)
        with deadline.backend_clock(dest, binding, offline, carried_ns=carry) as clock:
            if not clock.timed_out:
                answer = _measure(lock, tech, rtl, task, report, route, out, dest, binding, clock.replay)
        timer = read(dest/"backend-clock.json")
        if clock.timed_out:
            answer = _expired(out, binding)
        answer.update(backend_seconds=deadline.LIMIT, elapsed_ns=timer["elapsed_ns"],
                      clock_sha256=sha(timer))
        report_integrity.verify_reports(out, answer)
        persist(dest/"result.json", encode(answer), offline)
        return answer


def _expired(out, binding):
    # A deadline can fall before a worker produces its first signoff record,
    # during the only recovery attempt or while measuring a closed layout.
    # Never start another tool to reconstruct missing evidence.
    history = []
    for i, step in enumerate(STEPS):
        path = out/step/"implementation-result.json"
        if path.is_file():
            point = read(path)["physical"]
            status, failed, eligible = classify(point)
            retry = i == 0 and eligible and (out/STEPS[1]/"implementation.json").is_file()
            history.append(dict(step=step, status=status, failed=failed, retry=retry, evidence=sha(point)))
            if retry:
                continue
        else:
            history.append(dict(step=step, status="BUDGET_EXCEEDED", failed=[], retry=False))
        break
    return dict(**binding, status="BUDGET_EXCEEDED", initial_status=history[0]["status"],
                retries=len(history)-1, attempts=history, recovered=False,
                detail="backend wall-clock deadline", timed_out=True)


def _measure(lock, tech, rtl, task, report, route, out, dest, binding, replay):
    def run_step(step):
        deadline.check()
        point = attempt(out/step,task,rtl,tech,route,lock,step,replay or binding["window"] > 0)
        deadline.check()
        return point

    steps = select(run_step)
    used = [s["step"] for s in steps]
    require(all(not (out/s).exists() for s in STEPS if s not in used), "unplanned attempt")
    last = steps[-1]
    answer = dict(**binding, attempts=steps, status=last["status"],
                  initial_status=steps[0]["status"], retries=len(steps)-1,
                  recovered=len(steps)>1 and last["status"]=="PASS")
    if last["status"] == "PASS":
        build = out/last["step"]/"build"
        point = gls.measure(task,tech,build,report,dest/"power",offline=replay)
        engine = read(dest/"power/measurement.json")["engine"]
        require(engine["tools"] == {k:lock["binaries"][k] for k in gls.TOOLS},
                "unlocked measurement engine")
        if point["status"] == "INSUFFICIENT_EVIDENCE":
            answer.update(status=point["status"], detail=point["detail"], recovered=False,
                          mismatch=point["manifest_sha256"])
            return answer
        require(point["status"] == "PASS" and all(point["gates"].values()),
                "incomplete measurement")
        answer.update(selected=last["step"], physical=point)
    return answer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tech",type=Path,required=True)
    parser.add_argument("--lock",type=Path,required=True)
    parser.add_argument("--freeze",action="store_true")
    parser.add_argument("--offline",action="store_true")
    parser.add_argument("--task",choices=TASKS)
    parser.add_argument("--route",type=int,choices=(1,2,3))
    for name in ("rtl","report","out"):
        parser.add_argument("--"+name,type=Path)
    args = parser.parse_args()
    if args.freeze:
        require(not args.offline and args.task is None, "only freeze a new protocol")
        locked = freeze(args.tech)
        persist(args.lock,encode(locked))
        print(sha(locked))
        return
    if not all((args.task,args.route,args.rtl,args.report,args.out)):
        parser.error("supply task, route, rtl, report and out")
    result = run(read(args.lock),args.tech,args.rtl,args.task,args.report,args.route,args.out,args.offline)
    sys.stdout.buffer.write(encode(result))
    sys.exit(0 if result["status"]=="PASS" else 1)


if __name__=="__main__":
    main()
