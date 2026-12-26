"""Read-only replay of a public RTL witness bundle. Default to all twelve tasks."""
import argparse
from pathlib import Path
import sys

# Import only the trusted checkout. Archived recipes are data, never module paths.
HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path[:0] = [str(HERE), str(HERE.parents[1]/"src")]

import certify
import review_cases
from intuiarch.model.macro import file_sha
from intuiarch.contracts import TASKS
from intuiarch.protocol import encode, require
from intuiarch.evidence import read, sha


def entry(root, relative, *, directory=False):
    """Reject redirection, including in a parent directory of a locked file."""
    name = Path(relative)
    require(name.parts and not name.is_absolute() and ".." not in name.parts,
            f"invalid relative path {relative}")
    path = root
    for part in name.parts:
        path /= part
        require(not path.is_symlink(), f"redirected entry {path}")
    require(path.is_dir() if directory else path.is_file(), f"missing {path}")
    return path


def verify_recipe(folder, lock):
    code = entry(folder, "recipe/src/intuiarch", directory=True)
    model = entry(code, "model", directory=True)
    hardware = lock["hardware"]
    require(file_sha(entry(model, "hardware.py")) == hardware["driver"], "driver changed")
    require(file_sha(entry(code, "vcd.py")) == hardware["converter"],
            "activity converter changed")
    for base, label, files in [(model, "scripts", hardware["scripts"]), (code, "code", lock.get("code"))]:
        if label == "code" and "code" not in lock:
            continue
        require(isinstance(files, dict) and files, "empty recipe " + label)
        for name, expected in files.items():
            require(file_sha(entry(base, name)) == expected, f"changed recipe {label} file {name}")
    if "recipe" in lock:
        require(file_sha(HERE/"route_proof.py") == lock["recipe"], "route recipe changed")


def prepare(folder, task):
    source = file_sha(entry(folder, "design.sv"))
    entry(folder, "checks", directory=True)
    entry(folder, "witness.json")
    if task in review_cases.PROBES:
        entry(folder, "review", directory=True)
    native = folder/"native"
    if native.exists() or native.is_symlink():
        require(not any((folder/k).exists() or (folder/k).is_symlink()
                        for k in ("layout", "cases.json", "power")), "mixed physical archives")
        options = dict(native_batch=entry(folder, "native", directory=True))
        lock = read(entry(native, f"sources/{task}/{source}/implementation.json"))
    else:
        options = dict(implementation=entry(folder, "layout", directory=True),
                       report=entry(folder, "cases.json"),
                       measured=entry(folder, "power", directory=True))
        lock = read(entry(options["implementation"], "implementation.json"))
    require(lock["source"] == source and lock["task"] == task, "wrong implementation identity")
    verify_recipe(folder, lock)
    return source, sha(lock), options


def verify_task(folder, tech, task, prepared):
    source, implementation, options = prepared
    rtl, output = folder/"design.sv", folder/"witness.json"
    result = certify.certify(task, tech, rtl, folder/"checks", output, offline=True, **options)
    require(result["status"] == "PASS" and result["source"] == source and result["task"] == task
            and result["implementation_sha256"] == implementation and file_sha(output) == sha(result),
            f"{task} certificate mismatch")
    coverage = result["coverage"]
    require(set(coverage) == {"basic", "directed", "random"} and
            all(v["passed"] == v["planned"] > 0 for v in coverage.values()),
            f"{task} incomplete functional coverage")
    review = None
    if task in review_cases.PROBES:
        report = review_cases.run(task, rtl, tech, folder/"review", offline=True)
        require(report["task"] == task and report["source"] == source
                and report["case"] == review_cases.PROBES[task].__name__
                and report["result"]["status"] == "PASS", f"{task} failed review")
        review = dict(case=report["case"], report_sha256=sha(report))
    return dict(task=task, rtl_sha256=source, witness_sha256=sha(result),
                implementation_sha256=implementation, platform=result["platform"],
                method="native" if "native_batch" in options else "accelerated",
                functional_cases=sum(v["passed"] for v in coverage.values()), review=review,
                gate_families=len(result["families"]), area_um2=result["area_um2"],
                setup_ns=result["setup_ns"], hold_ns=result["hold_ns"],
                measurement_hz=result["measurement_hz"], drc_violations=result["drc_violations"])


def run(bundle, tech, tasks=None):
    """Preflight the selected recipes before replaying potentially large traces."""
    tasks = tuple(TASKS if tasks is None else tasks)
    require(tasks and len(set(tasks)) == len(tasks) and set(tasks) <= set(TASKS),
            "select distinct known tasks")
    require(bundle.is_dir() and not bundle.is_symlink() and tech.is_dir(), "invalid bundle or technology")
    plans = {task: prepare(entry(bundle, task, directory=True), task) for task in tasks}
    rows = []
    for task in tasks:
        print("Verifying", task, file=sys.stderr, flush=True)
        rows.append(verify_task(bundle/task, tech, task, plans[task]))
    return dict(protocol="intuiarch.witness-verification/v1", status="PASS",
                scope="existence only", passed=list(tasks), full_bundle=set(tasks) == set(TASKS),
                functional_cases=sum(r["functional_cases"] for r in rows),
                review_cases=sum(r["review"] is not None for r in rows),
                gate_families=sum(r["gate_families"] for r in rows), rows=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--tech", type=Path, required=True)
    parser.add_argument("selection", nargs="*", metavar="TASK")
    parser.add_argument("--tasks", nargs="+", choices=TASKS)
    args = parser.parse_args()
    if args.selection and args.tasks:
        parser.error("use a positional task list or --tasks once")
    try:
        result = run(args.bundle, args.tech, args.selection or args.tasks)
    except (ValueError, OSError, EOFError, KeyError, TypeError, IndexError) as exc:
        parser.exit(1, f"Verification failed: {exc}\n")
    sys.stdout.buffer.write(encode(result))


if __name__ == "__main__":
    main()
