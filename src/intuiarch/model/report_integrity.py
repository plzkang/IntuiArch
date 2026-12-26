"""Additional report checks after a pinned common-flow engine has replayed its archive.

The engine authenticates the requests, raw artifacts and gate transactions. This
layer checks signoff semantics, including the initial build of a repaired route.
"""
from decimal import Decimal
from pathlib import Path
import re

from intuiarch.contracts import plugin
from intuiarch.protocol import ProtocolError, decode, digest, require
from intuiarch.scoring import GATES
from intuiarch.evidence import read, sha


def _artifact(folder, manifest, name):
    path = folder / name
    require(not path.is_symlink(), f"redirected {path}")
    raw = path.read_bytes()
    require(digest(raw) == manifest["files"][name], f"changed {path}")
    return raw


def _one(lines, prefix):
    matches = [s for s in lines if s.startswith(prefix)]
    require(len(matches) == 1, f"expected one {prefix} record")
    return matches[0]


def _sta(text, *, annotated=None):
    """Read each authoritative field once, distinct from pre-route estimates."""
    lines = [s.strip() for s in text.splitlines() if s.strip()]
    require("Error:" not in text and "[ERROR" not in text and "MISSING_SPEF" not in text
            and _one(lines, "CHECK_CONSTRAINTS") == "CHECK_CONSTRAINTS"
            and _one(lines, "INTUIARCH_STA_DONE") == lines[-1] == "INTUIARCH_STA_DONE",
            "incomplete STA")
    coverage = _one(lines, "COVERAGE_OK")
    require(coverage in ("COVERAGE_OK 0", "COVERAGE_OK 1"), "invalid constraint coverage")
    if annotated is None:
        spef = re.fullmatch(r"SPEF_ANNOTATION unconnected=(\d+) loaded_missing=0 partial=0",
                            _one(lines, "SPEF_ANNOTATION"))
        require(spef, "incomplete SPEF annotation")
        unused = int(spef[1])
    else:
        require(type(annotated) is int and annotated > 0
                and _one(lines, "Annotated ") == f"Annotated {annotated} pin activities."
                and not any(s.startswith("SPEF_ANNOTATION") for s in lines),
                "inconsistent measurement annotation")
        unused = None

    # report_checks emits a worst path per delay type *and path group*.
    # A single clock can still have a distinct gated-clock group.
    fields = [s for s in lines if s.startswith(("Path Type:", "Path Group:"))
              or re.search(r"\bslack\s*\(", s)]
    grouped = any(s.startswith("Path Group:") for s in fields)
    stride = 3 if grouped else 2
    require(fields and len(fields) % stride == 0, "incomplete STA path")
    paths = {"min": {}, "max": {}}
    number = r"([+-]?\d+(?:\.\d+)?)"
    for i in range(0, len(fields), stride):
        group = ""
        if grouped:
            header = re.fullmatch(r"Path Group:\s+(.+)", fields[i])
            require(header, "invalid STA path group")
            group = header[1]
        kind = re.fullmatch(r"Path Type:\s+(min|max)", fields[i + stride - 2])
        path = re.fullmatch(number + r"\s+slack \((MET|VIOLATED)\)", fields[i + stride - 1])
        require(kind and path and group not in paths[kind[1]], "invalid or duplicate STA path")
        value = Decimal(path[1])
        require((value < 0) == (path[2] == "VIOLATED"), "contradictory path slack")
        paths[kind[1]][group] = value
    require(paths["min"] and paths["min"].keys() == paths["max"].keys(),
            "incomplete STA path groups")
    values = {kind: min(groups.values()) for kind, groups in paths.items()}
    worst = [s for s in lines if s.startswith("worst slack")]
    require(len(worst) == 2, "ambiguous worst slack")
    for kind, value in values.items():
        prefix = "worst slack " + kind
        summary = re.fullmatch(prefix + r"\s+" + number, _one(worst, prefix))
        require(summary and Decimal(summary[1]) == value, "path and worst slack disagree")
    violations = sum(v < 0 for groups in paths.values() for v in groups.values())
    electrical = text.count("(VIOLATED)") == violations
    # Compare all group slacks against each workload's STA, not just the two minima.
    if grouped:
        values["groups"] = paths
    return values, coverage == "COVERAGE_OK 1", electrical, unused


def verify_signoff(build, manifest, point):
    def text(name):
        return _artifact(build, manifest, name).decode()

    route = text("route.rpt")
    require(route.count("INTUIARCH_ROUTED") == 1 and "INTUIARCH_ROUTED" in route.splitlines() and "[ERROR" not in route,
            "missing or duplicate routing completion")
    values, coverage, electrical, unused = _sta(text("timing.rpt"))
    pins = text("parasitic-coverage.rpt").splitlines()
    require(len(pins) == unused + 2 and pins[0] == f"Found {unused} unannotated drivers."
            and pins[-1] == "Found 0 partially unannotated drivers."
            and all(p.strip() and not p.strip().startswith("Found ") for p in pins[1:-1])
            and len({p.strip() for p in pins[1:-1]}) == unused,
            "SPEF coverage disagrees with timing report")
    area = text("area.rpt").splitlines()
    require(len(area) == 3 and area[0] == f"macros {sum(point['macros'].values())}"
            and area[1] == f"cells {point['cells']}" and point["cells"] > 0
            and area[2].startswith("area_um2 ") and float(area[2].split(maxsplit=1)[1]) == point["area"]
            and point["area"] > 0, "inconsistent area report")
    drc = text("drc.rpt")
    violations = drc.count("violation type")
    require((not drc.strip() or violations) and type(point["drc_violations"]) is int
            and point["drc_violations"] == violations, "DRC evidence mismatch")
    gates = dict.fromkeys(GATES, True)
    gates.update(setup=values["max"] >= 0, hold=values["min"] >= 0, constrained=coverage,
                 electrical=electrical, drc=not violations)
    require(sha(point["gates"]) == sha(gates)
            and point["hold_ns"] == float(values["min"]) and point["setup_ns"] == float(values["max"]),
            "contradictory signoff summary")
    return values, sorted(k for k, passed in gates.items() if not passed)


def _attempt(root, result, attempt):
    stage = root / attempt["step"]
    build = stage / "build"
    doc = read(stage / "implementation-result.json")
    point = doc["physical"]
    manifest = read(build / "manifest.json")
    key = manifest["request"]
    request = read(stage / "implementation.json")
    require(sha(point) == attempt["evidence"] and sha(manifest) == point["manifest_sha256"]
            and key["platform"] == doc["implementation"] == sha(request)
            and all(request[k] == result[k] for k in ("task", "route", "source"))
            and key["source"] == doc["source"] == result["source"] == manifest["files"]["design.sv"]
            and key["task"] == doc["task"] == result["task"] and key["route"] == result["route"],
            "attempt is not bound to the implementation")
    job = decode(_artifact(build, manifest, "worker.json"))
    require(type(job["code"]) is int and type(job["expired"]) is bool
            and job["log"] == "implementation.log" and job["timeout"] == 3600
            and len(job["command"]) == 2 and job["command"][0] == "bash"
            and Path(job["command"][1]).name == "implement.sh", "invalid worker outcome")
    if job["code"] != 0:
        # A routing/tool failure need not have produced any STA report.
        budget = job["expired"] or job["code"] in (124, 153)
        require(point["status"] in ("INFRA_ERROR", "PHYSICAL_FAIL", "BUDGET_EXCEEDED")
                and (point["status"] == "BUDGET_EXCEEDED") == budget
                and point["status"] == attempt["status"] and not attempt["failed"]
                and not doc["placement_route_sta"] and attempt["retry"] is False,
                "unfinished build cannot close or trigger a retry")
        return point, None

    require(not job["expired"] and point["status"] == "PASS", "inconsistent worker completion")
    values, failed = verify_signoff(build, manifest, point)
    retry = (attempt["step"] == "base" and failed == ["hold"]
             and Decimal("-0.250") <= values["min"] < 0)
    if result.get("timed_out") and len(result["attempts"]) == 1:
        retry = False
    require(doc["placement_route_sta"] is (not failed) and failed == attempt["failed"]
            and attempt["status"] == ("PHYSICAL_FAIL" if failed else "PASS")
            and attempt["retry"] is retry, "inconsistent signoff or repair eligibility")
    return point, values


def _families(root, result, point, values):
    physical = result["physical"]
    groups = physical["families"]
    require(re.fullmatch("[a-f0-9]{64}", result["report"]) and values is not None
            and physical["implementation_sha256"] == point["manifest_sha256"]
            and physical["manifest_sha256"] == sha([point, groups])
            and all(physical[k] == v for k, v in point.items() if k != "manifest_sha256")
            and set(groups) == set(plugin(result["task"]).FAMILIES), "different measured layout or families")
    for family, samples in groups.items():
        path = root / "measurements" / result["report"] / "power" / family
        manifest = read(path / "manifest.json")
        require(len(samples) == 1 and samples[0]["status"] == "PASS"
                and sha(manifest) == samples[0]["manifest_sha256"]
                and manifest["request"]["family"] == family
                and manifest["request"]["implementation"] == point["manifest_sha256"],
                f"{family} measurement mismatch")
        log = _artifact(path, manifest, family + ".sta.log").decode()
        annotations = samples[0]["power"]["annotated"]
        require(type(annotations) is int and annotations > 0, "missing annotation count")
        fresh, covered, electrical, _ = _sta(log, annotated=annotations)
        require(fresh == values and covered and electrical, f"{family} STA differs from signoff")


def verify_reports(root, result):
    """Raise ProtocolError on ambiguity. Call only on the result of engine.run()."""
    try:
        root = Path(root)
        if result.get("timed_out"):
            clock = read(root/"measurements"/result["report"]/"backend-clock.json")
            require(result["status"]=="BUDGET_EXCEEDED" and result["backend_seconds"]==3600
                    and "physical" not in result and "selected" not in result
                    and result["clock_sha256"]==sha(clock) and clock["timed_out"] is True,
                    "invalid backend timeout")
            attempts = result["attempts"]
            require([a["step"] for a in attempts] in (["base"], ["base", "hold"])
                    and result["retries"] == len(attempts) - 1 and not result["recovered"]
                    and result["initial_status"] == attempts[0]["status"], "invalid timed-out history")
            for i, attempt in enumerate(attempts):
                require(attempt["retry"] is (i+1 < len(attempts)), "invalid timed-out retry")
                if "evidence" in attempt:
                    _attempt(root, result, attempt)
                else:
                    require(i+1 == len(attempts) and attempt["status"] == "BUDGET_EXCEEDED"
                            and not attempt["failed"]
                            and not (root/attempt["step"]/"implementation-result.json").exists(),
                            "invalid unfinished attempt")
            return
        attempts = result["attempts"]
        mismatch = result["status"] == "INSUFFICIENT_EVIDENCE"
        steps = [a["step"] for a in attempts]
        require(steps in (["base"], ["base", "hold"]) and type(result["retries"]) is int
                and result["retries"] == len(steps) - 1
                and result["initial_status"] == attempts[0]["status"]
                and (attempts[-1]["status"] == ("PASS" if mismatch else result["status"])),
                "invalid attempt history")
        if mismatch:
            measurement = read(root/"measurements"/result["report"]/"power"/"route.json")
            require(measurement["status"] == result["status"] and measurement["detail"] == result["detail"]
                    and measurement["manifest_sha256"] == result["mismatch"], "different gate failure")
        for index, attempt in enumerate(attempts):
            point, values = _attempt(root, result, attempt)
            require(attempt["retry"] is (index + 1 < len(steps)), "missing or extra repair")
        passed = result["status"] == "PASS"
        require(result["recovered"] is (passed and len(steps) == 2), "invalid recovery")
        if passed:
            require(result["selected"] == steps[-1], "wrong measured stage")
            _families(root, result, point, values)
        else:
            require("physical" not in result and "selected" not in result, "measurement for failed route")
    except ProtocolError:
        raise
    except (OSError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise ProtocolError(f"incomplete physical evidence: {exc}") from exc
