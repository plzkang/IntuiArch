"""Synthetic evidence tests. None of these observations are release targets."""
from copy import deepcopy
import unittest

from intuiarch import scoring
from intuiarch.model import calibration as c
from intuiarch.protocol import digest

FAMILIES = ("one", "two", "three", "four")


def sha(label):
    return digest(label.encode())


def candidate(name, lineage, root, rate, families=FAMILIES):
    runs = {}
    for run in c.RUNS:
        measured = {}
        for i, family in enumerate(families):
            seconds = 100 / (rate + i + int(run))
            measured[family] = [dict(seconds=seconds, work=100, energy=seconds*(rate + 2*i))]
        runs[run] = dict(status="PASS", area=rate*10+int(run), families=measured,
                         gates=dict.fromkeys(scoring.GATES, True), manifest_sha256=sha(name+"-physical-"+run))
    return dict(purpose="external-reference", lineage=lineage, submission=sha(name), root_sha256=sha(root),
                snapshot=dict(status="PASS", runs=runs))


def controls(pool, task="T01", families=FAMILIES):
    limits = dict(area_max=1000, families={
        k: dict(throughput_min=2, power_max=100, samples=1) for k in families})
    mechanisms = {k: {probe: dict(status=status, trace_sha256=sha(k+probe)) for probe, status in
                      (("trigger", "PASS"), ("disabled", "MECHANISM_FAIL"), ("neutral", "PASS"))}
                  for k in ("recovery", "forwarding", "retire")}
    return dict(task=task, inventory_sha256=c.inventory_hash(pool), limits=limits,
                reviews={k: sha(k) for k in c.REVIEWS}, mechanisms=mechanisms,
                faults={"order": dict(status="BEHAVIOR_FAIL", trace_sha256=sha("order"))},
                contrast=dict(fast=sha("fast"), slow=sha("slow"), family=families[1]))


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.pool = [candidate("slow", "A", "C0", 4), candidate("mid", "A", "C4", 8),
                     candidate("fast", "B", "C1", 16)]

    def assertBlocked(self, result):
        self.assertFalse(result["admitted"])
        self.assertTrue(result["reasons"])
        self.assertIsNone(result["target"])

    def test_joint_target_is_a_real_run_and_permutation_invariant(self):
        review = controls(self.pool)
        result = c.calibrate("T01", FAMILIES, self.pool, review)
        self.assertTrue(result["admitted"], result["reasons"])
        self.assertEqual(result, c.calibrate("T01", reversed(FAMILIES), self.pool[::-1], review))
        selected = result["selected"]
        design = next(v for v in self.pool if v["submission"] == selected["submission"])
        run = design["snapshot"]["runs"][selected["run"]]
        target = result["target"]
        scoring.validate_target(target)
        self.assertEqual(run["manifest_sha256"], selected["manifest_sha256"])
        self.assertEqual(target["area"], run["area"])
        self.assertEqual(target["area_max"], 1000)
        for name, group in target["families"].items():
            sample, = run["families"][name]
            self.assertEqual(group, dict(weight=.25, throughput_min=2, power_max=100, samples=1,
                                        throughput=sample["work"]/sample["seconds"],
                                        power=sample["energy"]/sample["seconds"]))

    def test_unreviewed_and_small_cohorts_are_provisional_only(self):
        for pool in (self.pool, self.pool[:1]):
            result = c.calibrate("T01", FAMILIES, pool)
            self.assertBlocked(result)
            self.assertIsNotNone(result["provisional"])
        self.assertIsNone(c.calibrate("T01", FAMILIES, [])["provisional"])

    def test_lineages_have_equal_weight_even_with_five_distinct_roots(self):
        pool = [candidate(f"low{i}", "A", f"C{i}", 3+i) for i in range(5)]
        pool += [candidate("middle", "B", "root-b", 20), candidate("high", "C", "root-c", 35)]
        result = c.calibrate("T01", FAMILIES, pool)
        self.assertEqual(result["provisional"]["submission"], sha("middle"))

    def test_rollbacks_do_not_create_designs(self):
        pool = [self.pool[0], self.pool[2], dict(self.pool[0])]
        result = c.calibrate("T01", FAMILIES, pool, controls(pool))
        self.assertBlocked(result)
        self.assertEqual(result["feasible"], 2)
        pool[-1]["lineage"] = "B"
        self.assertBlocked(c.calibrate("T01", FAMILIES, pool, controls(pool)))

    def test_failed_design_kept_majority_and_limits_enforced(self):
        failed = dict(self.pool[0], submission=sha("bad"), root_sha256=sha("failed-root"),
                      snapshot=dict(status="COMPILE_FAIL"))
        pool = self.pool + [failed]
        runs = pool[-2]["snapshot"]["runs"]
        runs["1"]["gates"]["drc"] = False
        result = c.calibrate("T01", FAMILIES, pool, controls(pool))
        self.assertTrue(result["admitted"], result["reasons"])
        self.assertEqual(len(result["candidates"]), 4)
        self.assertEqual(result["feasible"], 3)
        # Failing the hard limit on a second run makes the whole design infeasible.
        runs["2"]["area"] = 1001
        result = c.calibrate("T01", FAMILIES, pool, controls(pool))
        self.assertBlocked(result)
        self.assertEqual((result["feasible"], result["lineages"]), (2, 1))

    def test_infrastructure_and_non_calibration_records_block_entire_pool(self):
        for issue in ("trials", "purpose", "identity", "reuse", "work", "missing", "infra", "post_route"):
            with self.subTest(issue=issue):
                pool = deepcopy(self.pool)
                extra = candidate("extra", "A", "extra", 7)
                pool.append(extra)
                snapshot = extra["snapshot"]
                run = snapshot["runs"]["1"]
                if issue == "trials":
                    extra["cohort"] = "trials"
                if issue == "purpose":
                    extra["purpose"] = "qualification"
                if issue == "identity":
                    snapshot["submission"] = sha("other")
                if issue == "reuse":
                    run["manifest_sha256"] = sha("fast-physical-1")
                if issue == "work":
                    run["families"]["two"][0]["work"] = 99
                if issue == "missing":
                    del snapshot["runs"]["3"]
                if issue == "infra":
                    run["status"] = "INFRA_ERROR"
                if issue == "post_route":
                    run["gates"]["post_route"] = False
                result = c.calibrate("T01", FAMILIES, pool, controls(pool))
                self.assertBlocked(result)
                self.assertIsNone(result["provisional"])

    def test_evidence_is_required_for_admission_and_bound_to_inventory(self):
        for field in ("reviews", "faults", "mechanisms", "contrast", "limits", "inventory_sha256"):
            review = controls(self.pool)
            del review[field]
            self.assertBlocked(c.calibrate("T01", FAMILIES, self.pool, review))
        review = controls(self.pool)
        self.pool[1]["checkpoint"] = "C3"
        self.assertBlocked(c.calibrate("T01", FAMILIES, self.pool, review))

    def test_solver_snapshots_and_relabelled_variants_are_never_references(self):
        for change in (dict(purpose="calibration"),dict(purpose="solver-probe"),
                       dict(checkpoint="C0"),dict(cohort="calibration"),
                       dict(root_sha256=self.pool[0]["root_sha256"])):
            pool = deepcopy(self.pool)
            pool[-1].update(change)
            result = c.calibrate("T01", FAMILIES, pool, controls(pool))
            self.assertBlocked(result)
            self.assertIsNone(result["provisional"])

    def test_wrong_control_signals_or_unmeasured_tradeoff_are_blocked(self):
        review = controls(self.pool)
        review["mechanisms"]["recovery"]["disabled"]["status"] = "PASS"
        self.assertBlocked(c.calibrate("T01", FAMILIES, self.pool, review))
        review = controls(self.pool)
        review["reviews"]["independence"] = True
        self.assertBlocked(c.calibrate("T01", FAMILIES, self.pool, review))
        review = controls(self.pool)
        review["contrast"].update(fast=sha("slow"), slow=sha("fast"))
        self.assertBlocked(c.calibrate("T01", FAMILIES, self.pool, review))


class PrecommitmentTests(unittest.TestCase):
    """Synthetic reference data, never a precommitment for an actual task."""

    def setUp(self):
        from intuiarch.model import eligibility as rules
        from intuiarch.contracts import TASKS, plugin
        from intuiarch.evidence import sha as hash_object
        self.hardware, self.technology, self.tools = {"worker":1}, sha("process"), {"tool":2}
        self.env = self.hardware, self.technology, self.tools
        roster, pools = {}, {}
        for task in TASKS:
            families = plugin(task).FAMILIES
            pool = [candidate(name,lineage,task+name,rate,families)
                    for name,lineage,rate in (("slow","a",4),("mid","a",8),("fast","b",16))]
            designs = {row["submission"]:dict(
                root_sha256=row["root_sha256"],lineage=row["lineage"],origin="external",
                provenance_sha256=sha(task+row["submission"]),solver_assisted=False,
                generator_access=False,entrant_access=False) for row in pool}
            roster[task] = dict(requirements_sha256=sha("external "+task),designs=designs,
                                limits=controls(pool,task,families)["limits"])
            pools[task] = pool
        registry = rules.register(roster,0,*self.env)
        self.document = dict(protocol=rules.ADMISSION,platform=hash_object(self.hardware),
                             admitted=True,tasks={},registry=registry,evidence={})
        for task,pool in pools.items():
            for entry in pool:
                entry.update(task=task,registry=hash_object(registry))
            review = controls(pool,task,plugin(task).FAMILIES)
            result = rules.derive(task,registry,pool,review)
            self.assertTrue(result["admitted"],result["reasons"])
            self.document["tasks"][task] = result
            self.document["evidence"][task] = dict(candidates=pool,controls=review)

    def test_recompute_from_complete_roster(self):
        from intuiarch.model import evaluate
        verified = evaluate.targets(self.document,{"hardware":self.hardware},self.technology,self.tools)
        self.assertEqual(len(verified),12)
        self.assertEqual(verified["T01"],self.document["tasks"]["T01"]["target"])

    def test_reject_policy_or_platform_substitution(self):
        from intuiarch.model import eligibility as rules
        for field in ("platform","code","technology","tools","contracts","seed","hard limit",
                      "source","controls","target","selective deletion","missing task"):
            doc = deepcopy(self.document)
            evidence = doc["evidence"]["T01"]
            if field == "hard limit":
                evidence["controls"]["limits"]["area_max"] += 1
            elif field == "source":
                evidence["candidates"][0]["submission"] = sha("other")
            elif field == "controls":
                evidence["controls"]["reviews"]["independence"] = sha("other")
            elif field == "target":
                doc["tasks"]["T01"]["target"]["area"] += 1
            elif field == "selective deletion":
                evidence["candidates"].pop()
            elif field == "missing task":
                del doc["tasks"]["T12"]
            else:
                doc["registry"][field] = 123 if field=="seed" else sha("changed")
            with self.subTest(field=field), self.assertRaises(ValueError):
                rules.verify(doc,*self.env)

    def test_unqualified_sources_and_shared_roots_rejected_at_registration(self):
        from intuiarch.model import eligibility as rules
        for field in ("solver_assisted","generator_access","entrant_access","origin","root_sha256","lineage"):
            roster = deepcopy(self.document["registry"]["roster"])
            designs = roster["T01"]["designs"]
            value = {"origin":"solver","root_sha256":designs[sha("slow")]["root_sha256"],
                     "lineage":"A"}.get(field,True)
            designs[sha("fast")][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                rules.register(roster,0,*self.env)

    def test_score_order_depends_on_target_even_with_fixed_designs(self):
        def score(ratio, target_rate):
            target = dict(area=1,area_max=2,runs=list(c.RUNS),families={
                family:dict(weight=.25,throughput=target_rate,power=1,throughput_min=.1,power_max=2)
                for family in FAMILIES})
            run = dict(status="PASS",area=ratio,gates=dict.fromkeys(scoring.GATES,True),
                       families={f:[dict(work=1,seconds=1/ratio,energy=1)] for f in FAMILIES})
            return scoring.snapshot(dict(status="PASS",runs=dict.fromkeys(c.RUNS,run)),target)["score"]
        self.assertLess(score(1.2,1),score(1,1))
        self.assertGreater(score(1.2,1.5),score(1,1.5))

    def test_study_roundtrip_requires_registration_before_measurement(self):
        from pathlib import Path
        import tempfile
        from unittest.mock import patch
        from intuiarch.model import eligibility, sample
        from intuiarch.contracts import TASKS, plugin
        from intuiarch.evidence import sha as hash_object
        from intuiarch.protocol import encode

        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            roots = [work/"one", work/"two"]
            for root in roots:
                root.mkdir()
            tech = work/"tech"
            tech.mkdir()
            tech_id = hash_object({})
            registry = eligibility.register(self.document["registry"]["roster"],0,
                                            self.hardware,tech_id,self.tools)

            def measure(folder,task,*args,offline,stress):
                self.assertTrue(stress)
                path = folder/"report.json"
                if not offline:
                    folder.mkdir(parents=True,exist_ok=True)
                    path.write_bytes(encode({}))
                return dict(status="PASS",detail="",task=task)

            def implement(root,tech,result,source,route,lock,offline):
                return points[result["task"]][sha(source)]["snapshot"]["runs"][str(route)]

            with (patch.object(sample,"platform",return_value=self.hardware),
                  patch.object(sample,"installed_tools",return_value=self.tools),
                  patch.object(sample,"implement",side_effect=implement),
                  patch.object(sample,"measure",side_effect=measure)):
                rtl = work/"input"
                points = {}
                for task in TASKS:
                    points[task] = {row["submission"]:row for row in self.document["evidence"][task]["candidates"]}
                    for i,name in enumerate(("slow","mid","fast")):
                        rtl.write_text(name)
                        for route in (1,2,3):
                            sample.sample(roots[i//2],tech,task,rtl,route=route,registry=registry)
                pre = sample.study(roots,tech,registry=registry)
                self.assertFalse(pre["admitted"])
                reviews = {task:controls(pre["evidence"][task]["candidates"],task,plugin(task).FAMILIES)
                           for task in TASKS}
                signed = sample.study(roots[::-1],tech,controls=reviews,registry=registry)
                self.assertTrue(signed["admitted"])
                self.assertEqual(len(eligibility.verify(signed,self.hardware,tech_id,self.tools)),12)
                with self.assertRaisesRegex(ValueError,"registration"):
                    sample.study(roots,tech,controls=reviews)
                with self.assertRaisesRegex(ValueError,"unplanned"):
                    sample.study(roots,tech,seed=1,registry=registry)
                changed = deepcopy(registry)
                changed["roster"]["T01"]["limits"]["area_max"] += 1
                with self.assertRaisesRegex(ValueError,"registration"):
                    sample.study(roots,tech,registry=changed)


class EngineeringGoalTests(unittest.TestCase):
    def setUp(self):
        self.pool = [candidate("slow","a","root-1",4),candidate("fast","b","root-2",16)]
        self.goal = dict(basis="interface",rationale=dict(throughput="link rate",
                         power="supply budget",area="reserved region"),area=162,
                         families={f:dict(throughput=12,power=23) for f in FAMILIES})

    def test_goal_is_fixed_without_a_medoid_or_a_third_point(self):
        proof = c.calibrate("T01",FAMILIES,self.pool,controls(self.pool),goal=self.goal)
        self.assertTrue(proof["admitted"],proof["reasons"])
        self.assertEqual(proof["target"]["area"],162)
        self.assertEqual(set(proof["witnesses"][sha("fast")]),{"1","2"})
        self.assertIsNone(proof["provisional"])
        single = c.calibrate("T01",FAMILIES,self.pool[1:],goal=self.goal)
        self.assertTrue(single["reached"])
        self.assertFalse(single["admitted"])

    def test_no_splicing_or_post_hoc_limits(self):
        for issue in ("one_run","two_designs","separate_axes","unexplained","infeasible"):
            goal = deepcopy(self.goal)
            if issue=="one_run":
                goal["area"] = 161
            elif issue=="two_designs":
                goal["area"] = 90
            elif issue=="separate_axes":
                goal["families"]["one"]["throughput"] = 18
            elif issue=="unexplained":
                goal["rationale"]["area"] = " "
            else:
                goal["area"] = 1001
            result = c.calibrate("T01",FAMILIES,self.pool,controls(self.pool),goal=goal)
            with self.subTest(issue=issue):
                self.assertFalse(result["admitted"])
                self.assertFalse(result.get("reached"))
                self.assertIsNone(result["target"])

    def test_single_witness_reach_and_replay(self):
        from intuiarch.model import sample
        from intuiarch.contracts import plugin
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        task = "T05"
        families = plugin(task).FAMILIES
        goal = dict(self.goal,task=task,source="synthetic unit test",
                    families={f:dict(throughput=12,power=23) for f in families})
        point = candidate("demo","b","root-2",16,families)
        for run in point["snapshot"]["runs"].values():
            run["families"] = {f:[dict(work=15,seconds=1,energy=10,latency_ns=10**9)] for f in families}

        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            tech,root,rtl = work/"tech",work/"runs",work/"design.sv"
            tech.mkdir()
            rtl.write_text("demo")
            def measure(directory,*args,**kwargs):
                if not kwargs["offline"]:
                    directory.mkdir(parents=True,exist_ok=True)
                self.assertTrue(kwargs["stress"])
                self.assertTrue((root/"objective.json").exists())
                return dict(status="PASS",detail="")
            def implement(root,tech,record,source,route,lock,offline):
                return point["snapshot"]["runs"][str(route)]
            with (patch.object(sample,"measure",side_effect=measure),
                  patch.object(sample,"implement",side_effect=implement),
                  patch.object(sample,"platform",return_value={}),
                  patch.object(sample,"installed_tools",return_value={})):
                result = sample.reach(root,tech,task,rtl,goal)
                self.assertTrue(result["reached"])
                self.assertFalse(result["admitted"])
                self.assertGreater(result["ppa"]["raw_score"],0)
                self.assertEqual(result,sample.reach(root,tech,task,rtl,goal,offline=True))
                with self.assertRaisesRegex(ValueError,"objective"):
                    sample.reach(root,tech,task,rtl,dict(goal,area=999))
