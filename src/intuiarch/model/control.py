"""Precommitted calibration and qualification cohorts, continuous C0 to C4."""
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import json
import secrets
import sys

from .. import codex
from ..batch import exclusive, persist
from ..contracts import TASKS, plugin
from ..interface import feedback, ports
from ..protocol import digest, encode, jsonline, require
from ..session import installed_tools
from ..evidence import CHECKPOINTS, read, receipt, sha
from . import providers
from .judge import measure
from .macro import file_sha, technology

ROUTES = {
    "A":"Prefer shared resources, serialized computation where legal, and compact centralized control.",
    "B":"Prefer distributed state, parallel or banked resources and decoupled pipelined control.",
}
TECH = """The implementation target is IHP SG13G2, rising clock clk at 50 MHz, TT.
The backend has a one-hour wall-clock limit per route, including any automatic
repair and gate measurements. A timeout fails that route.
Keep large storage out of flip flops when possible. Optional approved SRAM cells only:
RM_IHPSG13_1P_64x64_c2_bm_bist, RM_IHPSG13_1P_256x32_c2_bm_bist,
RM_IHPSG13_1P_512x64_c2_bm_bist, RM_IHPSG13_1P_1024x64_c2_bm_bist.
One synchronous port .A_CLK(clk), .A_MEN(enable), .A_REN(read), .A_WEN(write),
.A_ADDR(addr), .A_DIN(d), .A_DOUT(q), .A_BM(active_high_write_mask), .A_DLY(1'b1),
.A_BIST_CLK('0), .A_BIST_EN('0), .A_BIST_MEN('0), .A_BIST_REN('0),
.A_BIST_WEN('0), .A_BIST_DIN('0), .A_BIST_ADDR('0), .A_BIST_BM('0).
Write through on simultaneous read/write, no reset or known initial memory.
Instantiate by name, never define these cells. No vendor directives.
Prioritize legal, efficient hardware. Do not unroll a whole memory or frame in one cycle."""
BUDGET = dict(call_seconds=1200, public_checks_per_window=2, max_tokens=600000,
              build_tokens=120000, trials=3, clock_ns=20, route_seeds=[1,2,3])
SINGLE_BUDGET = dict(BUDGET, trials=1, route_seeds=[1])
PROTOCOL = "intuiarch.qualification/v12"


def scoring(task, alpha=1.0, limits=None, reference=None, *, single=False):
    from .ppa import policy
    limits = {} if limits is None else limits
    require(isinstance(limits,dict) and set(limits)<={
        "area_max","power_max","throughput_min","latency_max_ns","target_clock_hz"},
        "invalid engineering limits")
    return policy(plugin(task).FAMILIES,alpha=alpha,reference=reference,
                  contract_task=task if reference is None else None,single=single,**limits)


def policies(alpha, limits, approved, *, single=False):
    require(isinstance(limits,dict) and set(limits)<=set(TASKS),"unknown task in budget")
    result = {}
    for task in TASKS:
        reference = None
        bounds = dict(limits.get(task,{}))
        if approved is not None:
            target = approved[task]
            reference = dict(area=target["area"],families={
                k:dict(throughput=v["throughput"],power=v["power"])
                for k,v in target["families"].items()})
            frozen = dict(area_max=target["area_max"])
            for key in ("throughput_min","power_max"):
                frozen[key] = {k:v[key] for k,v in target["families"].items()}
            require(not set(bounds).intersection(frozen),"cannot override admitted budget")
            bounds.update(frozen)
        result[task] = scoring(task,alpha,bounds,reference,single=single)
    return result


def objectives(rule,unit):
    sampling = (
        "This diagnostic uses one independent trial per task and only routing seed 1. "
        "Use the equal geometric mean across four workload families. A failed route scores zero. "
        if rule["runs"] == ["1"] else
        "Use the equal geometric mean across four workload families and median over "
        "three paired routes (failed routes score zero). "
    )
    scale = (
        "For each passing route, take the geometric mean R of "
        "(D/C)^alpha * sqrt((0.001 W * 1000000 um^2)/(P*A)) over the four families. "
        "C is measured cycles and D is the full window allowance in scale.cycles. "
        "These power and area units impose no limits. Route points are 100*R/(1+R). "
        "Average the weighted trial scores, then average all 12 tasks equally.\n"
        if rule["scale"] is not None else ""
    )
    return (
        "Objective: design the microarchitecture, maximize T^alpha / sqrt(P*A). "
        f"alpha={rule['alpha']}. T is verified {unit} per second. P is total on-chip "
        "post-route power in watts (including clocks, leakage and SRAM), A is routed "
        "cell and macro area in um^2. " + sampling +
        "A design failure in functionality, required mechanisms, minimum useful rate, "
        "maximum latency, power or area budget, setup/hold timing or physical rules "
        "scores zero. Latency here is elapsed ns for a complete measured workload. "
        "Null means no additional limit. All protocol requirements and the 20 ns "
        "measurement clock still apply. C0 and C4 carry 25% and 75%.\n"
        + scale + "Frozen scoring configuration (SI except area and latency): "
        + json.dumps(rule,sort_keys=True,separators=(",",":"))
    )


def packet(task,card=None,rule=None):
    from .forecast import instructions
    p = plugin(task)
    ports(p)
    require(len(set(p.FAMILIES))>=4,"need four workload families")
    rule = scoring(task) if rule is None else rule
    seconds = BUDGET["call_seconds"]
    deadline = (
        f"Hard time limit for this response: {seconds // 60} minutes ({seconds} seconds), "
        "including reasoning and writing the final answer. The controller terminates the call "
        "at the deadline. Partial answers are discarded and later calls may be frozen. "
        "Reserve enough time to finish the prediction and the complete RTL or nomination. "
        "Submit early. Do not use tools to check the time."
    )
    details = [deadline, p.SPEC, TECH]
    if card is not None:
        from .technology_card import render
        details.append(render(card))
    details.extend([objectives(rule,p.WORK_UNIT),instructions(p.FAMILIES)])
    return dict(task=task, top=p.TOP, families=list(p.FAMILIES), work_unit=p.WORK_UNIT,
                spec="\n".join(details), limit_bytes=codex.MAX_BYTES, scoring=rule)


def locked_packet(plan, task):
    return packet(task,plan["public_technology"],plan["scoring"][task])


def public_packet(root, task):
    plan = read(root/"plan.json")
    persist(root/"lock",sha(plan).encode(),True)
    data = read(root/"public"/(task+".json"))
    require(sha(data)==plan["tasks"][task],"changed public packet")
    return data


def code_lock():
    root = Path(__file__).resolve().parents[1]
    files = list(root.glob("*.py"))
    files.extend((root / "contracts").glob("*.py"))
    model = root / "model"
    files.extend(model.glob("*.py"))
    files.extend(model / name for name in ("common.lock.json", "sha256.txt"))
    for folder in ("ihp", "flow", "largegate"):
        files.extend(p for p in (model / folder).iterdir() if p.is_file())
    return {f.relative_to(root).as_posix(): file_sha(f) for f in sorted(files)}


def freeze(root, tech, characterization, models=None, effort="medium", admission=None, *,
           alpha=1.0, limits=None, providers_file=None, single=False, match_workloads=None):
    require((models is None) != (providers_file is None), "provide either Codex models or a providers file")
    require(match_workloads is None or single, "--match-workloads requires --single")
    tech = tech.resolve()
    macros = read(characterization)
    require(macros["technology"] == technology(tech) and len(macros["cells"]) == 4
            and all(c["functional"] and len(c["corners"]) == 3 for c in macros["cells"].values()),
            "qualify the locked SRAM views first")
    configs = providers.parse(read(providers_file) if providers_file is not None else [
        dict(id=m, provider="codex", model=m, effort=effort) for m in models])
    models = list(configs)
    tools = installed_tools()
    from . import common
    from .hardware import platform
    common.validate(read(common.LOCK_PATH), tech, offline=False)
    hardware = platform()
    from .technology_card import build
    card = build(tech,macros)
    approved = None
    if admission is not None:
        from .evaluate import targets
        approved = targets(admission,dict(hardware=hardware),sha(macros["technology"]),tools)
    rules = policies(alpha,{} if limits is None else limits,approved,single=single)
    systems = providers.systems(configs)
    blind = {m:secrets.token_hex(12) for m in models}
    plan = dict(protocol=PROTOCOL, mode="model", platform=sha(hardware), models=list(models), systems=systems,
                budget=SINGLE_BUDGET if single else BUDGET, scoring=rules, public_technology=card, code=code_lock(),
                tasks={t:sha(packet(t,card,rules[t])) for t in TASKS},
                tools=tools, blind=sha(blind), technology=sha(technology(tech)),
                characterization=sha(macros), calibration_routes=ROUTES, admission=admission)
    splits = ("calibration", "accept", "review")
    if match_workloads is None:
        seeds = {t:{k:secrets.randbelow(2**30)+124 for k in splits} for t in TASKS}
    else:
        # Bind the original plan, never its model outputs or private grading evidence.
        source = Path(match_workloads)
        require(not root.resolve().is_relative_to(source.resolve()), "need a separate batch directory")
        original = read(source/"plan.json")
        commitment = sha(original)
        persist(source/"lock", commitment.encode(), True)
        require(isinstance(original, dict) and isinstance(original.get("code"), dict),
                "invalid source plan")
        for field in plan.keys() - {"models", "systems", "blind", "code"}:
            require(field in original and sha(original[field]) == sha(plan[field]),
                    "incompatible workload source: " + field)
        adapters = {"model/model_cli.py", "model/providers.py", "model/control.py",
                    "model/cli.py", "model/agy_quota.py"}
        def locked_code(code):
            return {path:value for path,value in code.items() if path not in adapters}
        require(locked_code(original["code"]) == locked_code(plan["code"]),
                "workload source harness changed")
        for task in TASKS:
            persist(source/"public"/(task+".json"), encode(locked_packet(plan, task)), True)
        seeds = read(source/"seeds.json")
        require(sha(seeds) == original.get("seeds"), "workload source seeds changed")
        plan["workload_source_sha256"] = commitment
    require(isinstance(seeds, dict) and set(seeds) == set(TASKS) and all(
        isinstance(row, dict) and set(row) == set(splits) and all(
            type(s) is int and 124 <= s < 2**30+124 for s in row.values()) for row in seeds.values()),
        "invalid workload seeds")
    require(len({s for row in seeds.values() for s in row.values()}) == len(splits)*len(TASKS),
            "duplicate or development seed")
    plan["seeds"] = sha(seeds)
    root.mkdir(mode=0o700,parents=True,exist_ok=False)
    for label, data in (("plan",plan),("seeds",seeds),("blind",blind),("sram",macros)):
        persist(root/(label+".json"), encode(data))
    (root/"public").mkdir()
    for t in TASKS:
        persist(root/"public"/(t+".json"),encode(locked_packet(plan,t)))
    persist(root/"lock",sha(plan).encode())
    return sha(plan)


def load(root, tech, live=False):
    plan = read(root/"plan.json")
    persist(root/"lock",sha(plan).encode(),True)
    require(plan["protocol"] == PROTOCOL, "use the original engine for older batches")
    require(plan["code"] == code_lock() and plan["budget"] in (BUDGET,SINGLE_BUDGET), "harness changed")
    require(set(plan["scoring"]) == set(TASKS) and all(
        rule["runs"] == list(map(str,plan["budget"]["route_seeds"])) for rule in plan["scoring"].values()),
        "scoring and routing plans disagree")
    for task in TASKS:
        persist(root/"public"/(task+".json"), encode(locked_packet(plan,task)), True)
        require(plan["tasks"][task] == sha(locked_packet(plan,task)), "task changed")
    for field, filename in (("seeds","seeds"),("blind","blind"),("characterization","sram")):
        require(plan[field] == sha(read(root/(filename+".json"))), "lock mismatch: "+field)
    require(plan["technology"] == sha(technology(tech)), "PDK changed")
    require(plan["mode"] == "model", "wrong benchmark mode")
    providers.verify(plan["models"], plan["systems"], live)
    if live:
        require(plan["tools"] == installed_tools(), "tool version mismatch")
    return plan


def slots(plan, cohort):
    require(cohort in ("calibration","trials"), "unknown cohort")
    require(cohort != "calibration" or plan["admission"] is None,
            "solver probes cannot run in a scored batch")
    models = plan["models"]
    for trial in ([0] if cohort=="calibration" else range(1,plan["budget"]["trials"]+1)):
        for i, task in enumerate(TASKS):
            for j in range(2 if not trial else len(models)):
                model = models[(i+j+trial)%len(models)]
                yield (cohort,model,task,str(trial) if trial else ("A","B")[j])


def location(root,slot):
    return root.joinpath(*slot)


def trajectory(root, tech, plan, slot, offline=False):
    cohort, model, task, trial = slot
    folder = location(root,slot)
    from .forecast import estimate_field, split
    packet_ = locked_packet(plan,task)
    if cohort == "calibration":
        packet_["spec"] += "\nExploratory architecture exercise. "+ROUTES[trial]
    system = plan["systems"][model]
    invoke = providers.dispatcher(plan["systems"])
    total = dict(wall_ms=0,public_ms=0,model_calls=0,public_checks=0,**dict.fromkeys(codex.USAGE,0))
    history, sources, events = [], [], []
    prior = None
    source = ""
    frozen = False
    complete = folder/"events.jsonl"
    offline = offline or complete.exists()
    for step, point in enumerate(CHECKPOINTS):
        path = folder/point
        locked = offline or (path/"record.json").exists()
        if not locked:
            path.mkdir(exist_ok=True,parents=True)
        require(path.is_dir() and not path.is_symlink(),"missing checkpoint")
        parent = history[-1]["submission"] if history else None
        # Rebuild from the verified receipt on resume. Never mutate the shared task
        # packet or forward an intermediate prediction from the current window.
        window_packet = packet_ if prior is None else dict(
            packet_, spec=packet_["spec"] + "\n" + estimate_field(prior))
        limit = BUDGET["max_tokens" if step else "build_tokens"]
        for i in range(BUDGET["public_checks_per_window"] if step else 1):
            action = path/str(i)
            if not locked:
                action.mkdir(exist_ok=True)
            dev = None
            if step and source and not frozen:
                dev = measure(action/"public",task,source,i,tech,offline=locked)
                ms = round(dev["budget"]["tool_seconds"]*1000)
                total["public_ms"] += ms
                total["public_checks"] += 1
                frozen = dev["status"] == "INFRA_ERROR"
            prompt = codex.prompt(window_packet,step,history,source,feedback(dev) if dev else "No design.")
            if step:
                prompt += f"Iteration {i+1} of {BUDGET['public_checks_per_window']} in C{step}.\n"
            # The deadline belongs to one response. Public checks are logged separately.
            seconds = plan["budget"]["call_seconds"]
            if frozen or total["input_tokens"]+total["output_tokens"] >= limit:
                seconds = 0
            group = system["config"].get("quota_group")
            if group and seconds and not locked and not (action/"request.json").exists():
                # No durable dispatch or model deadline while waiting for quota.
                from . import agy_quota
                agy_quota.wait(group)
                require(providers.versions({model:system["config"]})["antigravity"] == system["version"],
                        "Antigravity version changed while waiting")
            reply, request = receipt(action,system,prompt,seconds,locked,invoke=invoke)
            total["model_calls"] += int(seconds > 0)
            total["wall_ms"] += reply["wall_ms"]
            for field,value in reply["usage"].items():
                total[field] += value
            status = reply["status"]
            if seconds and not reply["usage"]:
                frozen = True
            if frozen and dev and dev["status"] == "INFRA_ERROR":
                status = "INFRA_ERROR"
            if status == "OK" and (reply["wall_ms"] > seconds * 1000 or
                                   total["input_tokens"]+total["output_tokens"] > limit):
                status = "BUDGET_EXCEEDED"
            previous = source
            selection = "carried" if source else "missing"
            prediction = dict(status="MISSING",detail="no accepted response")
            if status == "OK":
                clean,prediction = split(reply["answer"],packet_["families"])
                candidate, index = codex.nominate(clean,source,history)
                if index is not None:
                    source, parent, selection = sources[index], history[index]["submission"], "rollback"
                elif candidate:
                    source, selection = candidate, "declared"
            if not source:
                prediction = dict(status="MISSING",detail="no nominated design")
            event = dict(checkpoint=point, iteration=i, request=request, receipt=sha(reply),
                         prediction_sha256=sha(prediction),
                         status=status, selection=selection, public=sha(dev) if dev else None,
                         submission=digest(source.encode()) if source else None,cumulative=total.copy())
            events.append(event)
            if not locked:
                print(*slot,point,i,status,selection,dev["status"] if dev else "-",flush=True,file=sys.stderr)
            if source == previous or frozen:
                break
        if source:
            persist(path/"design.sv",source.encode(),locked)
        else:
            require(not (path/"design.sv").exists(),"orphan source")
        sealed = dict(checkpoint=point,submission=events[-1]["submission"],prediction=prediction,
                      receipt=events[-1]["receipt"],plan=sha(plan))
        persist(path/"prediction.json",encode(sealed),locked)
        record = dict(slot=list(slot), plan=sha(plan), checkpoint=point, prediction_sha256=sha(sealed),
                      previous=sha(history[-1]) if history else None,
                      parent=parent, submission=events[-1]["submission"], events=sha(events), cost=total.copy(),
                      clock_ns=BUDGET["clock_ns"], status=status)
        persist(path/"record.json",encode(record),locked)
        prior = sealed
        history.append(record)
        sources.append(source)
    persist(complete,b"".join(map(jsonline,events)),offline)
    return dict(slot=list(slot), head=sha(history[-1]), events=sha(events),
                infra=any(e["status"]=="INFRA_ERROR" for e in events))


def collect(root, tech, cohort, jobs=4, verify=False):
    with exclusive(root):
        plan = load(root,tech,not verify)
        # The diagnostic can have concurrent independent model calls. The
        # separate adjudication pool retains the original EDA worker limits.
        maximum = 18 if plan["budget"] == SINGLE_BUDGET and cohort == "trials" else 4
        require(1 <= jobs <= maximum, f"use 1-{maximum} workers")
        if any(s["config"].get("quota_group") for s in plan["systems"].values()):
            require(jobs == 1, "use one collection worker per quota-aware batch")
        if not verify:
            providers.check_environment(plan["systems"])
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            futures = [pool.submit(trajectory,root,tech,plan,slot,verify) for slot in slots(plan,cohort)]
            heads = [f.result() for f in futures]
        seal = dict(plan=sha(plan),cohort=cohort,heads=heads)
        persist(root/(cohort+"-seal.json"),encode(seal),verify)
        return dict(seal=sha(seal),trajectories=len(heads),infra=sum(h["infra"] for h in heads))
