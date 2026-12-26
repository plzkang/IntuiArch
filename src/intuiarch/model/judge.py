"""Independent Model functional measurements with frozen inputs and command replay."""
import gzip
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time

from ..batch import persist
from ..contracts import plugin
from ..interface import failure, ports, tool_failure, validate_rtl
from ..protocol import decode, digest, encode, hashes, require
from ..session import Ledger, Output
from .macro import SIZES, name
from .deadline import remaining

TIMEOUT = 180
LIMIT = 512 * 1024**2


def execute(path, argv, seconds, out, err, *, ram=6, limit=LIMIT, extra=None):
    """Only the scratch tree is handed to the low-privilege tool user."""
    env = dict(PATH=os.environ["PATH"], LC_ALL="C", HOME=str(path), TMPDIR=str(path))
    env.update(extra or {})
    kwargs = {}
    if os.geteuid() == 0:
        import pwd
        user = pwd.getpwnam("nobody")
        kwargs.update(user=user.pw_uid, group=user.pw_gid, extra_groups=[])
        os.chown(path, user.pw_uid, user.pw_gid)
        for item in path.iterdir():
            if item.is_file():
                item.chmod(0o644)
    command = ["prlimit", "--core=0", "--as="+str(ram*1024**3), "--fsize="+str(limit), "--", *argv]
    seconds = remaining(seconds)
    proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, cwd=path, stdout=out, stderr=err,
                            env=env, start_new_session=True, **kwargs)
    try:
        return proc.wait(timeout=seconds), False
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        return proc.wait(), True


class ModelSession(Ledger):
    def call(self, key, argv, inputs, artifact=None):
        request = dict(step=key, argv=argv, inputs=hashes(inputs), capture=artifact,
                       timeout_s=TIMEOUT, max_bytes=LIMIT)
        index = len(self.records)
        fields = ("stdout", "stderr", "artifact")
        files = [self.evidence / f"{index:04}-{k}.gz" for k in fields]
        if self.replay:
            require(index < len(self.original), "missing tool evidence")
            item = self.original[index]
            require(item["request"] == request, "tool inputs changed")
            payload = {}
            for field, file in zip(fields, files):
                require(file.is_file() and not file.is_symlink(), "missing tool artifact")
                with gzip.open(file) as stream:
                    payload[field] = stream.read(LIMIT + 1)
                require(len(payload[field]) <= LIMIT, "artifact too large")
            require(hashes(payload) == item["hashes"], "tool outputs changed")
        else:
            with tempfile.TemporaryDirectory(prefix="intuiarch-eda-") as tmp:
                path = Path(tmp)
                for filename, data in inputs.items():
                    (path/filename).write_bytes(data)
                start = time.monotonic()
                with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
                    rc, timeout = execute(path, argv, TIMEOUT, stdout, stderr)
                    stdout.seek(0)
                    stderr.seek(0)
                    payload = dict(stdout=stdout.read(), stderr=stderr.read(), artifact=b"")
                if artifact and not rc and (path/artifact).is_file():
                    require(not (path/artifact).is_symlink(), "redirected tool output")
                    payload["artifact"] = (path/artifact).read_bytes()
                good = not rc and (not artifact or payload["artifact"])
                item = dict(request=request, returncode=rc, seconds=round(time.monotonic()-start, 6),
                            status="timeout" if timeout or rc in (-signal.SIGXFSZ, -signal.SIGXCPU)
                            else "pass" if good else "fail", hashes=hashes(payload))
            for field, file in zip(fields, files):
                file.write_bytes(gzip.compress(payload[field], 2, mtime=0))
        self.records.append(item)
        return Output(item["status"], item["returncode"], **payload)


def views(tech):
    models = {name(d, w)+".v": (tech/(name(d, w)+".v")).read_bytes() for d, w in SIZES}
    stubs = []
    for data in models.values():
        header = re.search(rb"\bmodule RM_.*?A_BIST_BM;", data, re.S)
        require(header, "missing SRAM interface")
        stubs.append(header[0]+b"\nendmodule\n")
    return {"core.v": (tech/"core.v").read_bytes(), **models}, b"".join(stubs)


def elaborate(session, p, raw, stubs):
    rtl = f"read_verilog -lib sram.v; read_verilog -sv design.sv; hierarchy -check -top {p.TOP}; "
    script = rtl + "proc; opt_clean; check -assert; hierarchy -check -top "+p.TOP+"; blackbox *; write_json ports.json"
    out = session.call("ports", ["yosys","-Q","-T","-p",script],
                       {"design.sv":raw, "sram.v":stubs},"ports.json")
    if out.status != "pass":
        return tool_failure(out, "COMPILE_FAIL")
    mods = decode(out.artifact)["modules"]
    used = [m for m in mods if not m.startswith("RM_IHPSG13_")]
    if len(used) < 2:
        return failure("MECHANISM_FAIL", "need two connected RTL modules")
    actual = mods[p.TOP]["ports"]
    expected = ports(p)
    bad = sorted(set(actual) ^ set(expected))
    for key in sorted(set(actual) & set(expected)):
        field = actual[key]
        if (field["direction"],len(field["bits"])) != expected[key] or field.get("offset") or field.get("upto"):
            bad.append(key)
    if bad:
        return failure("MECHANISM_FAIL", "port mismatch: "+", ".join(bad))
    return dict(status="PASS", detail="", modules=len(used))


def simulate(session, p, raw, models, label, case):
    """Exercise one trace using the task's original pin driver and oracle."""
    tb = p.drive(case).encode()
    compiled = session.call("compile-"+label,["iverilog","-g2012","-DFUNCTIONAL","-s","tb",
                            "-o","sim","design.sv","tb.sv",*models],
                            {"design.sv":raw,"tb.sv":tb,**models},"sim")
    if compiled.status != "pass":
        return dict(tool_failure(compiled,"COMPILE_FAIL"),stimulus_sha256=digest(tb))
    sim = session.call("run-"+label,["vvp","-n","sim"],{"sim":compiled.artifact})
    if sim.status != "pass":
        return dict(tool_failure(sim,"BEHAVIOR_FAIL"),stimulus_sha256=digest(tb))
    try:
        row = p.check(case,p.observe(sim.stdout.decode()))
        if row["status"] == "PASS":
            require(row["work"] > 0 and row["cycles"] > 0, "empty measurement")
    except ValueError as exc:
        row = failure("BEHAVIOR_FAIL",str(exc))
    return dict(row,trace_sha256=digest(sim.stdout),stimulus_sha256=digest(tb))


def acceptance(session, task, raw, seed, tech, *, stress=False, only=None):
    p = plugin(task)
    try:
        validate_rtl(raw)
        require(not re.search(rb"\bmodule\s+(?:RM_IHP\w*|sg13g2_\w*|tb|SRAM_\w*)\b",raw),
                "reserved module name")
    except ValueError as exc:
        return failure("COMPILE_FAIL", str(exc))
    models, stubs = views(tech)
    cases, extra = {}, {}
    if only is None:
        for family in p.FAMILIES:
            row = simulate(session,p,raw,models,family,p.make_case(family,seed))
            cases[family] = row
            if row["status"] != "PASS":
                break
    if (only is not None or stress) and all(r["status"]=="PASS" for r in cases.values()):
        from .stress import profiles, stimulus
        for label in ((only,) if only is not None else profiles(task)):
            case = stimulus(task,label,seed)
            row = simulate(session,p,raw,models,label,case)
            extra[label] = row
            if row["status"] != "PASS":
                break
    for name,row in (*cases.items(),*extra.items()):
        if row["status"] != "PASS":
            return dict(status=row["status"],detail=name+" "+row.get("detail",""),cases=cases,stress=extra)
    result = elaborate(session,p,raw,stubs) if only is None else dict(status="PASS",detail="")
    return dict(result,cases=cases,stress=extra)


def measure(directory, task, source, seed, tech, *, offline=False, stress=False, only=None):
    def collect(folder, replay):
        session = ModelSession(folder,replay)
        result = acceptance(session,task,source.encode(),seed,tech,stress=stress,only=only)
        report = dict(result, task=task, seed=seed, source=digest(source.encode()), budget=session.finish())
        persist(folder/"report.json",encode(report),replay)
        return report
    if not offline and not directory.exists():
        directory.parent.mkdir(exist_ok=True,parents=True)
        with tempfile.TemporaryDirectory(dir=directory.parent) as work:
            partial = Path(work)/"pending"
            partial.mkdir()
            report = collect(partial,False)
            partial.rename(directory)
            return report
    require(directory.is_dir() and not directory.is_symlink(), "missing measurement")
    return collect(directory,True)
