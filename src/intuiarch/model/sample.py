"""Stand-alone public independent design checks outside all model cohorts."""


from ..batch import exclusive, persist
from ..protocol import digest, encode, require
from ..session import installed_tools
from ..evidence import read, sha
from .control import BUDGET, code_lock, packet
from .eligibility import ADMISSION, check_registry, derive
from .hardware import implement, platform
from .judge import measure
from .macro import technology


def sample(root, tech, task, rtl, seed=0, route=None, offline=False, registry=None, *, objective=None):
    require(seed in (0,1,123),"only public development seeds")
    require(route is None or route in BUDGET["route_seeds"],"unplanned route")
    raw = rtl.read_bytes()
    require(0<len(raw)<=packet(task)["limit_bytes"], "invalid source size")
    key = digest(raw)
    base = root/"sources"/task/key
    if not offline:
        base.mkdir(parents=True,exist_ok=True)
    with exclusive(base):
        persist(base/"design.sv",raw,offline)
        lock = base/"implementation.json"
        fixed = dict(technology=sha(technology(tech.resolve())), task=task, source=key, code=code_lock(),
                     registry=sha(registry) if registry is not None else None,
                     objective=sha(objective) if objective is not None else None)
        if registry is not None:
            require(key in registry["roster"][task]["designs"],"unregistered design")
        if not offline:
            entry = dict(**fixed,tools=installed_tools(),hardware=platform())
            if registry is not None:
                check_registry(registry,seed,entry["hardware"],fixed["technology"],entry["tools"])
            persist(lock,encode(entry))
        expected = read(lock)
        require(all(expected[k]==v for k,v in fixed.items()),"independent sample drift")
        if registry is not None and offline:
            check_registry(registry,seed,expected["hardware"],fixed["technology"],expected["tools"])
        result = measure(base/str(seed)/"functional",task,raw.decode(),seed,tech,offline=offline,
                         stress=registry is not None or objective is not None)
        answer = dict(task=task,submission=key,seed=seed,status=result["status"],
                      functional=sha(result),detail=result["detail"])
        if result["status"]=="PASS" and route:
            point = implement(root,tech,result,raw.decode(),route,sha(expected),offline)
            persist(base/str(seed)/f"route-{route}.json",encode(point),offline)
            answer.update(route=route,physical=disposition(point),gates=point.get("gates"),
                          physical_sha256=sha(point))
        return answer


def disposition(point):
    """A worker exiting cleanly does not imply timing or electrical acceptance."""
    from ..scoring import GATES
    if point["status"] != "PASS":
        return point["status"]
    gates = point["gates"]
    require(gates.keys()==set(GATES) and all(type(v) is bool for v in gates.values()),
            "incomplete physical constraints")
    if not gates["post_route"] or not gates["macro_power"]:
        return "INFRA_ERROR"
    if not gates["activity"] or not gates["transactions"]:
        return "INSUFFICIENT_EVIDENCE"
    if not gates["qos"]:
        return "QOS_FAIL"
    return "PASS" if all(gates.values()) else "PHYSICAL_FAIL"


def study(paths, tech, seed=0, controls=None, registry=None):
    """Verify independent measurement archives before deriving any calibration.

    Directories organize files. Only the prior registry supplies lineages.
    A study without registration cannot produce targets, even provisional ones.
    Never mix participant submissions or combine measurements across platforms.
    """
    from ..contracts import TASKS
    require(len(paths)>=2 and len(set(p.resolve() for p in paths))==len(paths),
            "supply separate independent design cohorts")
    require(controls is None or registry is not None,"need prior reference registration")
    if registry is not None:
        require(seed == registry["seed"],"unplanned reference workload")
    controls = controls or {}
    evidence = {}
    platform_id = None
    environment = None
    tasks = {}
    for task in TASKS:
        pool, missing, summary = [], [], []
        for i,root in enumerate(paths,1):
            require(root.is_dir() and not (root/"plan.json").exists(),"need independent samples")
            designs = sorted((root/"sources"/task).glob("*/design.sv"))
            if not designs and registry is None:
                missing.append(dict(lineage=i,reason="missing design"))
            for rtl in designs:
                base = rtl.parent
                lock = read(base/"implementation.json")
                current = sha(lock["hardware"])
                if platform_id is None:
                    platform_id,environment = current,lock["tools"]
                require(platform_id==current and environment==lock["tools"],"incompatible platforms")
                key = digest(rtl.read_bytes())
                require(base.name==key and lock["source"]==key,"source mismatch")
                require(lock.get("registry")== (sha(registry) if registry is not None else None),
                        "reference registration mismatch")
                if not (base/str(seed)/"functional/report.json").exists():
                    missing.append(dict(lineage=i,reason="missing functional report"))
                    continue
                result = sample(root,tech,task,rtl,seed,offline=True,registry=registry)
                snapshot = dict(status=result["status"],submission=key,detail=result["detail"])
                state = dict(directory=i,submission=key,functional=result["status"],physical={})
                summary.append(state)
                if snapshot["status"]=="PASS":
                    runs = {}
                    for route in BUDGET["route_seeds"]:
                        native = base/str(seed)/f"route-{route}.json"
                        if not native.exists():
                            missing.append(dict(lineage=i,submission=key,route=route,reason="missing route"))
                            continue
                        sample(root,tech,task,rtl,seed,route,offline=True,registry=registry)
                        point = read(native)
                        state["physical"][str(route)] = disposition(point)
                        runs[str(route)] = point
                    if len(runs)!=3:
                        continue
                    snapshot["runs"] = runs
                if registry is not None:
                    identity = registry["roster"][task]["designs"][key]
                    pool.append(dict(purpose="external-reference",task=task,submission=key,
                                     registry=sha(registry),root_sha256=identity["root_sha256"],
                                     lineage=identity["lineage"].casefold(),snapshot=snapshot))
        if registry is not None:
            expected = set(registry["roster"][task]["designs"])
            missing.extend(dict(submission=k,reason="missing registered measurement")
                           for k in sorted(expected-{row["submission"] for row in pool}))
        if registry is None or missing:
            reason = "missing prior reference registration" if registry is None else "incomplete inventory"
            row = dict(admitted=False, reasons=[reason], target=None, provisional=None,
                       missing=missing, designs=summary)
        else:
            row = derive(task,registry,pool,controls.get(task))
            evidence[task] = dict(candidates=pool,controls=controls.get(task))
            if not row["admitted"]:
                row["designs"] = summary
        tasks[task] = row
    return dict(protocol=ADMISSION,platform=platform_id,tasks=tasks,registry=registry,
                evidence=evidence,admitted=all(item["admitted"] for item in tasks.values()))

def reach(root, tech, task, rtl, goal=None, seed=0, offline=False):
    """Test one fixed goal against one witness, without deriving a benchmark target."""
    from . import ppa
    from ..contracts import plugin
    from .calibration import proposed_target, witnesses

    families = plugin(task).FAMILIES
    bounds = None
    rule = ppa.policy(families)
    if goal is not None:
        require(goal["task"] == task and isinstance(goal["source"],str) and goal["source"].strip(),
                "need the task and a traceable source for the goal")
        bounds = proposed_target(families,goal.get("limits"),goal)
        if goal.get("limits") is not None:
            rule = ppa.policy(families,area_max=bounds["area_max"],
                              power_max={k:v["power_max"] for k,v in bounds["families"].items()},
                              throughput_min={k:v["throughput_min"] for k,v in bounds["families"].items()})
    key = digest(rtl.read_bytes())
    fixed = dict(protocol="intuiarch.reach/v2",rule=rule,goal=goal,seed=seed,source=key,
                 technology=sha(technology(tech.resolve())),code=code_lock())
    if not offline:
        root.mkdir(mode=0o700,parents=True,exist_ok=True)
    persist(root/"objective.json",encode(fixed),offline)
    results, points = {}, {}
    for route in BUDGET["route_seeds"]:
        result = sample(root,tech,task,rtl,seed,route,offline,objective=fixed)
        require(result["submission"]==key,"witness changed")
        results[str(route)] = result
        if result["status"]!="PASS":
            break
        path = root/"sources"/task/key/str(seed)/f"route-{route}.json"
        point = read(path)
        require(sha(point)==result["physical_sha256"],"changed physical run")
        points[str(route)] = point
    status = result["status"]
    hits = {}
    report = ppa.snapshot(dict(status=status,runs=points),rule)
    if status=="PASS":
        status = report["status"]
        if status=="PASS":
            runs = {k:v for k,v in report["runs"].items() if v["status"]=="PASS"}
            hits = ({key:{rid:r["manifest_sha256"] for rid,r in runs.items()}} if bounds is None
                    else witnesses({key:dict(runs=runs)},bounds))
    summary = dict(task=task,objective_sha256=sha(fixed),evidence_status=status,
                   reached=bool(hits),witnesses=hits,measurements=results,admitted=False,
                   scope="physical feasibility" if bounds is None else "joint goal",ppa=report)
    persist(root/"reachability.json",encode(summary),offline)
    return summary
