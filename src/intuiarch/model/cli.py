"""Commands for qualification, independent admission and scored Model batches."""
from pathlib import Path

from .. import codex
from ..contracts import TASKS
from ..evidence import read
from . import control, evaluate, macro


def register(parser):
    parser.description = ("Inspect a task with 'spec', check settings with 'providers', "
                          "then use 'init' to freeze a batch before any model calls.")
    actions = parser.add_subparsers(dest="action",required=True)
    providers = actions.add_parser("providers", help="validate model settings without inference")
    providers.add_argument("file", type=Path)
    providers.add_argument("--check-tools", action="store_true", help="also check selected CLI versions")
    spec = actions.add_parser("spec", help="print a task template or a frozen public packet")
    spec.add_argument("task",choices=TASKS)
    spec.add_argument("--batch",type=Path,help="show the actual locked packet including technology")
    stress = actions.add_parser("stress",help="run directed and randomized functional checks")
    stress.add_argument("task",nargs="?",choices=TASKS)
    stress.add_argument("--rtl",type=Path)
    stress.add_argument("--designs",type=Path)
    stress.add_argument("--tech",type=Path)
    stress.add_argument("--batch",type=Path)
    stress.add_argument("--seed",type=int,default=0)
    stress.add_argument("--random-count",type=int,default=1)
    stress.add_argument("--profile")
    stress.add_argument("--jobs",type=int,default=1)
    stress.add_argument("--offline",action="store_true")
    registry = actions.add_parser("register",help="precommit external reference designs and limits")
    registry.add_argument("--tech",type=Path,required=True)
    registry.add_argument("--roster",type=Path,required=True)
    registry.add_argument("--seed",type=int,choices=(0,1,123),default=0)
    studies = actions.add_parser("study",help="replay independent physical calibration samples")
    studies.add_argument("--tech",type=Path,required=True)
    studies.add_argument("--lineage",type=Path,action="append",required=True)
    studies.add_argument("--registry",type=Path)
    studies.add_argument("--controls",type=Path)
    studies.add_argument("--seed",type=int,choices=(0,1,123),default=0)
    commands = {
        "characterize": "check SRAM models and measure their timing and power",
        "init": "lock systems, tasks, inputs and scoring rules without inference",
        "run": "call the configured models and seal their designs",
        "status": "show progress for a batch",
        "adjudicate": "grade sealed designs on acceptance and review inputs",
        "verify": "replay the saved evidence offline",
        "score": "report results under blind system IDs",
        "predictions": "compare sealed PPA estimates with post-route measurements",
        "sample": "measure an independent design on a selected route",
        "reach": "check an independent design over three routes",
        "admit": "inspect calibration results",
    }
    for action, description in commands.items():
        p = actions.add_parser(action, help=description, description=description)
        p.add_argument("--batch",type=Path,required=True,help="batch directory (use a new path for init or characterize)")
        if action not in ("status","admit"):
            p.add_argument("--tech",type=Path,required=True)
        if action=="reach":
            p.add_argument("task",choices=TASKS)
            p.add_argument("--rtl",type=Path,required=True)
            p.add_argument("--goal",type=Path,help="optional joint engineering target")
            p.add_argument("--seed",type=int,default=0,choices=(0,1,123))
            p.add_argument("--offline",action="store_true")
        if action=="sample":
            p.add_argument("task",choices=TASKS)
            p.add_argument("--registry",type=Path)
            p.add_argument("--rtl",type=Path,required=True)
            p.add_argument("--route",type=int,choices=(1,2,3))
            p.add_argument("--seed",type=int,default=0,choices=(0,1,123))
            p.add_argument("--offline",action="store_true")
        if action=="init":
            p.add_argument("--sram",type=Path,required=True)
            p.add_argument("--single",action="store_true",
                           help="diagnostic only: one trial per task, routing seed 1, no public ranking")
            p.add_argument("--match-workloads", type=Path, metavar="PATH",
                           help="reuse the hidden workloads of a compatible --single batch")
            source = p.add_mutually_exclusive_group(required=True)
            source.add_argument("--model", action="append", help="Codex model ID (repeat for comparisons)")
            source.add_argument("--providers", type=Path, help="JSON list of named model providers")
            p.add_argument("--alpha",type=float,default=1.0,help="throughput exponent (default 1)")
            p.add_argument("--limits",type=Path,help="optional per-task engineering limits")
            p.add_argument("--admission",type=Path)
            p.add_argument("--effort",choices=codex.EFFORTS,help="Codex shortcut only (default medium)")
        if action in ("run","verify","adjudicate"):
            p.add_argument("--cohort",choices=("trials","calibration"),required=True)
            p.add_argument("--jobs",type=int,default=2)
            if action!="run":
                p.add_argument("--physical-jobs",type=int,default=1)
        if action=="admit":
            p.add_argument("--controls",type=Path)
        if action=="score":
            p.add_argument("--attestations",type=Path)
            p.add_argument("--private",action="store_true",help="include per-task scores and review details")


def dispatch(a):
    if a.action == "providers":
        from . import providers
        configs = providers.parse(read(a.file))
        versions = providers.versions(configs) if a.check_tools else {}
        return dict(mode="model", systems=list(configs), versions=versions)
    if a.action=="spec":
        return control.public_packet(a.batch,a.task) if a.batch else control.packet(a.task)
    if a.action=="predictions":
        return evaluate.predictions(a.batch,a.tech)
    if a.action=="stress":
        from .stress import profiles, run
        from ..protocol import require
        if not (a.rtl or a.designs or a.batch):
            return {t:profiles(t) for t in TASKS if not a.task or a.task==t}
        require(a.batch and a.tech,"need --batch and --tech")
        require((a.rtl and a.task and not a.designs) or
                (a.designs and not (a.rtl or a.task or a.profile)),
                "use TASK --rtl or --designs DIR")
        paths = {a.task:a.rtl} if a.rtl else {t:a.designs/t/"design.sv" for t in TASKS}
        return run(a.batch,a.tech,paths,a.seed,a.random_count,a.profile,a.jobs,a.offline)
    if a.action=="register":
        from .eligibility import register
        from ..evidence import sha
        return register(read(a.roster),a.seed,evaluate.platform(),sha(macro.technology(a.tech.resolve())),
                        control.installed_tools())
    if a.action=="study":
        from .sample import study
        return study(a.lineage,a.tech,a.seed,read(a.controls) if a.controls else None,
                     read(a.registry) if a.registry else None)
    if a.action=="reach":
        from .sample import reach
        return reach(a.batch,a.tech,a.task,a.rtl,read(a.goal) if a.goal else None,a.seed,a.offline)
    if a.action=="sample":
        from .sample import sample
        return sample(a.batch,a.tech,a.task,a.rtl,a.seed,a.route,a.offline,
                      read(a.registry) if a.registry else None)
    if a.action=="characterize":
        return macro.characterize(a.tech,a.batch)
    if a.action=="init":
        admission = read(a.admission) if a.admission else None
        from ..protocol import require
        require(not (a.providers and a.effort), "set effort on each entry in --providers")
        lock = control.freeze(a.batch,a.tech,a.sram,a.model,a.effort or "medium",admission,
                              providers_file=a.providers,single=a.single,match_workloads=a.match_workloads,
                              alpha=a.alpha,limits=read(a.limits) if a.limits else None)
        evaluate.worker_lock(a.batch,a.tech)
        return dict(plan=lock)
    if a.action=="run":
        evaluate.worker_lock(a.batch,a.tech)
        return control.collect(a.batch,a.tech,a.cohort,a.jobs)
    if a.action in ("adjudicate","verify"):
        return evaluate.adjudicate(a.batch,a.tech,a.cohort,a.jobs,a.physical_jobs,a.action=="verify")
    if a.action=="admit":
        return evaluate.admission(a.batch,read(a.controls) if a.controls else None)
    if a.action=="status":
        return evaluate.progress(a.batch)
    result = evaluate.evaluate(a.batch,a.tech,read(a.attestations) if a.attestations else None)
    return result if a.private else result["public"]
