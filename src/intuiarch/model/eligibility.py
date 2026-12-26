"""Provenance and precommitments for external Model calibration.

A registry is private. Independent operators must verify authorship, exposure,
the time of registration, licenses and raw reports. Hashes bind their decisions
to specific inputs but do not establish the truth of those decisions.
"""
from ..contracts import TASKS, plugin
from ..protocol import require
from ..evidence import sha
from .calibration import _bounds, _sha, calibrate, proposed_target
from .control import code_lock, packet

REGISTRY = "intuiarch.reference-registry/v1"
ADMISSION = "intuiarch.admission/v4"


def register(roster, seed, hardware, technology, tools):
    """Lock the complete reference inventory and hard limits before measurement."""
    registry = dict(protocol=REGISTRY, seed=seed, platform=sha(hardware),
                    technology=technology, tools=sha(tools), code=sha(code_lock()),
                    contracts={task:sha(packet(task)) for task in TASKS}, roster=roster)
    check_registry(registry, seed, hardware, technology, tools)
    return registry


def check_registry(registry, seed, hardware, technology, tools):
    require(registry["protocol"] == REGISTRY and type(seed) is int and
            seed in (0,1,123) and registry["seed"] == seed, "unplanned reference workload")
    require(registry["platform"] == sha(hardware) and registry["technology"] == technology
            and registry["tools"] == sha(tools) and registry["code"] == sha(code_lock())
            and registry["contracts"] == {t:sha(packet(t)) for t in TASKS},
            "reference platform, tools or contracts changed")
    roster = registry["roster"]
    require(set(roster) == set(TASKS), "incomplete reference roster")
    for task, spec in roster.items():
        require(_sha(spec["requirements_sha256"]) and isinstance(spec["limits"],dict),
                "need external requirements and hard limits")
        _bounds(plugin(task).FAMILIES,spec["limits"])
        if "goal" in spec:
            proposed_target(plugin(task).FAMILIES,spec["limits"],spec["goal"])
        roots, routes = set(), set()
        for source, design in spec["designs"].items():
            root, route = design["root_sha256"], design["lineage"]
            require(_sha(source) and _sha(root) and _sha(design["provenance_sha256"]),
                    "missing reference provenance")
            require(design["origin"] == "external" and design["solver_assisted"] is False
                    and design["generator_access"] is False and design["entrant_access"] is False,
                    "reference exposed to solvers, generator or entrant results")
            require(isinstance(route,str) and route.strip() == route and route,
                    "invalid design lineage")
            require(root not in roots, "preselect one implementation per design root")
            roots.add(root)
            routes.add(route.casefold())
        require(len(routes)>=2, "admission needs two design lineages")
        require("goal" in spec or len(roots)>=3, "need three roots to infer a goal")


def derive(task, registry, candidates, controls):
    """Re-derive a task from the entire pool, including failed submissions."""
    spec = registry["roster"][task]
    declared = spec["designs"]
    require(len(candidates) == len(declared) and {c["submission"] for c in candidates} == set(declared),
            "incomplete or extra reference inventory")
    for row in candidates:
        entry = declared[row["submission"]]
        require(row["task"] == task and row["registry"] == sha(registry)
                and row["root_sha256"] == entry["root_sha256"]
                and row["lineage"] == entry["lineage"].casefold(),
                "reference identity or registration mismatch")
    if controls is not None:
        require(controls["limits"] == spec["limits"], "hard limits changed after registration")
    if controls is None:
        controls = dict(limits=spec["limits"])
    return calibrate(task,plugin(task).FAMILIES,candidates,controls,goal=spec.get("goal"))


def verify(approved, hardware, technology, tools):
    registry = approved["registry"]
    check_registry(registry, registry["seed"], hardware, technology, tools)
    require(set(approved["tasks"]) == set(approved["evidence"]) == set(TASKS),
            "incomplete admission")
    result = {}
    for task in TASKS:
        evidence = approved["evidence"][task]
        record = derive(task,registry,evidence["candidates"],evidence["controls"])
        require(record["admitted"] and not record["reasons"]
                and sha(record) == sha(approved["tasks"][task]), "unverified admission or target")
        result[task] = record["target"]
    return result
