"""Verify one Model RTL design on the complete public functional matrix, without PPA."""
import argparse
from collections import Counter
from copy import deepcopy
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"src"))

from intuiarch.batch import exclusive, persist
from intuiarch.model import judge, stress
from intuiarch.contracts import TASKS, plugin
from intuiarch.protocol import digest, encode, hashes, jsonline, require
from intuiarch.session import installed_tools
from intuiarch.evidence import read, sha


def plan(task, raw, tech, tools):
    families = list(plugin(task).FAMILIES)
    require(len(set(families)) == len(families) == 4, "expected four distinct families")
    profiles = stress.profiles(task)
    slots = [("basic", i) for i in (0, 1, 123)]
    slots.extend((name, i) for name in profiles
                 for i in (range(32) if name.startswith("random_") else [0]))
    models, stubs = judge.views(tech)
    code = {k: v for k, v in stress.code_lock().items()
            if k.startswith(("contracts/", "model/stress")) or k in (
                "model/judge.py", "model/macro.py", "model/deadline.py", "interface.py", "protocol.py",
                "session.py", "evidence.py", "batch.py")}
    return dict(protocol="intuiarch.functional-proof/v1", task=task, source=digest(raw),
                script=digest(Path(__file__).read_bytes()), code=code,
                models=hashes(dict(models, **{"sram.v": stubs})), tools_for_new_runs=tools,
                families=families, profiles=profiles, slots=slots)


def measurement(path, task, raw, tech, name, seed, replay):
    """Replay all tool requests, compressed payloads, traces and original checker calls."""
    if replay:
        require(path.is_dir() and not path.is_symlink(), "missing measurement")
        require(not (path/"commands.json").is_symlink(), "redirected ledger")
    session = judge.ModelSession(path, replay)
    result = judge.acceptance(session, task, raw, seed, tech, only=None if name == "basic" else name)
    if name == "basic" and result.get("cases") and result["status"] != "PASS":
        # The normal judge stops at its first failing family. Retain the failure,
        # then exercise any missing families using the same driver and checker.
        p = plugin(task)
        for family in p.FAMILIES:
            if family not in result["cases"]:
                result["cases"][family] = judge.simulate(
                    session, p, raw, judge.views(tech)[0], family, p.make_case(family, seed))
    return dict(result, task=task, seed=seed, source=digest(raw), budget=session.finish())


def compatible(previous, current):
    """Older basic reports lack stimulus hashes and an empty stress section.

    Current replay already compared the hash of each generated TB with its
    original compile request. No other measurement differences are accepted.
    """
    projected = deepcopy(current)
    if "stress" not in previous and projected.get("stress") == {}:
        projected.pop("stress")
    for name, row in projected.get("cases", {}).items():
        if "stimulus_sha256" not in previous.get("cases", {}).get(name, {}):
            row.pop("stimulus_sha256", None)
    require(encode(previous) == encode(projected), "incompatible original report")


def copy_evidence(src, dst):
    require(src.is_dir() and not src.is_symlink(), "invalid import directory")
    require((src/"evidence").is_dir() and not (src/"evidence").is_symlink(), "missing evidence")
    ledger = read(src/"commands.json")
    require(isinstance(ledger, list), "invalid command ledger")
    persist(dst/"commands.json", encode(ledger))
    (dst/"evidence").mkdir()
    for i in range(len(ledger)):
        for field in ("stdout", "stderr", "artifact"):
            file = src/"evidence"/f"{i:04}-{field}.gz"
            require(file.is_file() and not file.is_symlink(), "missing or redirected artifact")
            shutil.copyfile(file, dst/"evidence"/file.name)
    return read(src/"report.json")


def candidate(root, task, name, seed):
    if root is None:
        return None
    roots = [root/task, root] if root.name != task else [root]
    if name == "basic":
        paths = [r/str(seed)/sub for r in roots for sub in ("functional", "")]
    else:
        paths = [r/name/str(seed) for r in roots]
    return next((p for p in paths if (p/"report.json").is_file()), None)


def receive(path, task, raw, tech, name, seed, source, offline):
    """Install a verified copy atomically. Existing batch evidence is never replaced."""
    args = task, raw, tech, name, seed
    if offline or path.exists():
        result = measurement(path, *args, replay=True)
        persist(path/"report.json", encode(result), True)
        origin = read(path/"origin.json")
        if origin["kind"] == "imported":
            old = read(path/"original.json")
            require(sha(old) == origin["original_sha256"], "import report changed")
            compatible(old, result)
        return result, origin

    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as stage:
        work = Path(stage)/"measured"
        origin = dict(kind="measured")
        if source is not None:
            copy = Path(stage)/"imported"
            copy.mkdir()
            try:
                old = copy_evidence(source, copy)
                result = measurement(copy, *args, replay=True)
                compatible(old, result)
            except (ValueError, OSError, EOFError, KeyError, TypeError, IndexError, AttributeError) as exc:
                # Never search for another outcome. Even failed compatible runs
                # are retained. Only evidence incompatible with this slot is rerun.
                origin = dict(kind="remeasured", rejected_import=str(exc)[:300])
            else:
                work = copy
                persist(work/"original.json", encode(old))
                origin = dict(kind="imported", original_sha256=sha(old))
        if origin["kind"] != "imported":
            work.mkdir()
            result = measurement(work, *args, replay=False)
            require(encode(result) == encode(measurement(work, *args, replay=True)),
                    "measurement did not replay")
        persist(work/"report.json", encode(result))
        persist(work/"origin.json", encode(origin))
        work.rename(path)
    return result, origin


def brief(summary, defects):
    lines = [f"# {summary['task']} 公开功能验收", "", f"**{summary['status']}**", "",
             f"RTL SHA-256 `{summary['source']}`", "",
             "沿用公开裁判的功能、机制与既定 QoS 要求。未进行物理实现或 PPA 评估。", "",
             "| 类型 | 通过 | 计划 |", "|---|---:|---:|"]
    for key, label in (("basic", "常规"), ("directed", "定向"), ("random", "随机")):
        counts = summary["coverage"][key]
        lines.append(f"| {label} | {counts['passed']} | {counts['planned']} |")
    if defects:
        lines.extend(["", "## 未通过项", ""])
        for row in defects:
            detail = " ".join(row["detail"].split())[:200]
            lines.append(f"- {row['name']} / {row['seed']} — {row['status']} {detail}")
    lines.extend(["", "逐项证据见 `receipts.jsonl`，完整缺陷见 `defects.json`。", ""])
    return "\n".join(lines).encode()


def run(task, rtl, tech, batch, *, import_stress=None, import_basic=None, offline=False):
    raw = rtl.read_bytes()
    if not offline:
        batch.mkdir(parents=True, exist_ok=True, mode=0o700)
    with exclusive(batch):
        offline = offline or (batch/"summary.json").exists()
        lock = batch/"plan.json"
        tools = read(lock)["tools_for_new_runs"] if offline else installed_tools()
        matrix = plan(task, raw, tech, tools)
        persist(lock, encode(matrix), offline)
        records, rows, defects = [], [], []
        for name, seed in matrix["slots"]:
            basic = name == "basic"
            path = batch/"measurements"/name/str(seed)
            for ancestor in (path.parent.parent, path.parent, path):
                require(not ancestor.is_symlink(), "redirected measurement")
            source = None if offline else candidate(import_basic if basic else import_stress,
                                                     task, name, seed)
            report, origin = receive(path, task, raw, tech, name, seed, source, offline)
            stamp = dict(slot=name, seed=seed, origin=origin, report_sha256=sha(report),
                         status=report["status"], detail=report.get("detail", ""))
            records.append(stamp)
            print(task, name, seed, stamp["status"], origin["kind"], file=sys.stderr, flush=True)
            kind = "basic" if basic else "random" if name.startswith("random_") else "directed"
            samples = report.get("cases" if basic else "stress", {})
            labels = matrix["families"] if basic else [name]
            for label in labels:
                sample = samples.get(label)
                if sample is None:
                    require(stamp["status"] != "PASS", "missing successful case")
                    sample = dict(status=stamp["status"], detail=stamp["detail"], blocked=True)
                row = dict(kind=kind, name=label, seed=seed, report_sha256=stamp["report_sha256"],
                           result=sample)
                rows.append(row)
                if sample["status"] != "PASS":
                    defects.append(dict(name=label, seed=seed, status=sample["status"],
                                        detail=sample.get("detail", "")))
            if basic and samples and all(r["status"] == "PASS" for r in samples.values()
                                         ) and stamp["status"] != "PASS":
                defects.append(dict(name="elaboration", seed=seed, status=stamp["status"],
                                    detail=stamp["detail"]))
        evidence = b"".join(map(jsonline, rows))
        persist(batch/"receipts.jsonl", evidence, offline)
        persist(batch/"defects.json", encode(defects), offline)
        coverage = {}
        for kind in ("basic", "directed", "random"):
            selected = [r["result"] for r in rows if r["kind"] == kind]
            coverage[kind] = dict(planned=len(selected), passed=sum(r["status"] == "PASS" for r in selected))
        summary = dict(task=task, source=matrix["source"], plan_sha256=sha(matrix),
                       status="FAIL" if defects else "PASS", coverage=coverage, total=len(rows),
                       counts=dict(Counter(r["result"]["status"] for r in rows)),
                       origins=dict(Counter(r["origin"]["kind"] for r in records)),
                       defects_sha256=sha(defects), receipts_sha256=digest(evidence), records=records)
        persist(batch/"summary.md", brief(summary, defects), offline)
        persist(batch/"summary.json", encode(summary), offline)
        return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=TASKS)
    for arg in ("rtl", "tech", "batch"):
        parser.add_argument("--"+arg, type=Path, required=True)
    parser.add_argument("--import-stress", type=Path)
    parser.add_argument("--import-basic", type=Path)
    parser.add_argument("--offline", action="store_true")
    outcome = run(**vars(parser.parse_args()))
    sys.stdout.buffer.write(encode(outcome))
    sys.exit(0 if outcome["status"] == "PASS" else 1)
