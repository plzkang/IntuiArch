"""Synthetic Model PPA vectors. No task, model, calibration or hardware results."""
from copy import deepcopy
from math import inf, nan, sqrt
import unittest

from intuiarch.model import ppa
from intuiarch.protocol import ProtocolError
from intuiarch.scoring import FULL_TASKS, GATES, paired


FAMILIES = ("slow", "fast", "burst", "long")
FAIL = dict(status="BEHAVIOR_FAIL", detail="bad output")


def reference(throughput=1, power=1, area=1):
    return dict(area=area, families={k:dict(throughput=throughput, power=power) for k in FAMILIES})


def route(rate=1, power=1, area=1, seconds=1):
    return dict(status="PASS", gates=dict.fromkeys(GATES, True), area=area,
                families={k:[dict(work=rate*seconds, seconds=seconds, latency_ns=seconds*1e9,
                                  energy=power*seconds)] for k in FAMILIES})


def point(*runs):
    if not runs:
        runs = [route()]
    if len(runs) == 1:
        runs = [deepcopy(runs[0]) for _ in range(3)]
    return dict(status="PASS", runs={str(i):r for i,r in enumerate(runs,1)})


def row(task, trial, initial, final, **extras):
    return dict(task=task, trial=trial, C0=initial, C4=final, **extras)


class Policy(unittest.TestCase):
    def test_default_and_partial_limits(self):
        rule = ppa.policy(FAMILIES)
        self.assertEqual(rule["measurement_hz"],50_000_000)
        self.assertEqual(rule["runs"],["1","2","3"])
        self.assertEqual(rule["alpha"],1.0)
        for key in ("area_max","target_clock_hz","reference"):
            self.assertIsNone(rule[key])
        self.assertTrue(all(v is None for f in rule["families"].values() for v in f.values()))
        ref = reference()
        limits = {"long":200}
        rule = ppa.policy(FAMILIES,power_max=2,latency_max_ns=limits,reference=ref)
        limits["long"] = 100
        ref["area"] = 2
        self.assertEqual(rule["reference"]["area"],1)
        self.assertEqual(rule["families"]["long"]["latency_max_ns"],200)
        self.assertIsNone(rule["families"]["slow"]["latency_max_ns"])
        self.assertTrue(all(f["power_max"]==2 for f in rule["families"].values()))

    def test_malformed_lock(self):
        for names in (FAMILIES[:3],FAMILIES+("fifth",),FAMILIES[:3]+("burst",),"abcd",None):
            with self.subTest(names=names), self.assertRaises(ProtocolError):
                ppa.policy(names)
        for config in (dict(alpha=0),dict(alpha=inf),dict(alpha=True),dict(area_max=nan),
                       dict(target_clock_hz=-1),dict(power_max={"unknown":1}),
                       dict(throughput_min={"long":False}),dict(latency_max_ns="1"),
                       dict(reference={}),dict(reference=reference(area=-1)),
                       dict(reference=reference(power=0)),dict(reference=reference(throughput=nan))):
            with self.subTest(config=config), self.assertRaises(ProtocolError):
                ppa.policy(FAMILIES,**config)
        for mutate in (dict(measurement_hz=100_000_000),dict(runs=["1","2","2"]),
                       dict(protocol="legacy"),dict(weight=0.2)):
            with self.assertRaises(ProtocolError):
                ppa.validate(ppa.policy(FAMILIES) | mutate)


class ModelMeasurement(unittest.TestCase):
    def test_units_and_single_clock_window(self):
        run = route(rate=5e6,power=.010,area=10_000,seconds=2e-6)
        result = ppa.snapshot(point(run),ppa.policy(FAMILIES))
        self.assertEqual(result["status"],"PASS")
        self.assertAlmostEqual(result["score"],5e5)
        self.assertEqual(result["raw_score"],result["score"])
        f = result["runs"]["1"]["families"]["slow"]
        self.assertEqual(f["cycles"],100)
        self.assertEqual(f["latency_ns"],2000)
        self.assertAlmostEqual(f["energy_per_work"],2e-9)
        self.assertEqual(f["throughput"],5e6)
        self.assertAlmostEqual(f["power"],.010)

    def test_power_area_and_alpha_across_families(self):
        run = route(area=16)
        for k,t,p in zip(FAMILIES,(2,8,32,128),(1,1,4,64),strict=True):
            run["families"][k][0].update(work=t,energy=p)
        # Geometric throughput = 16, geometric power = 4.
        for alpha in (.5,1,2):
            rule = ppa.policy(FAMILIES,alpha,reference=reference(throughput=2,power=1,area=64))
            value = ppa.snapshot(point(run),rule)
            self.assertAlmostEqual(value["raw_score"],16**alpha / 8)
            self.assertAlmostEqual(value["reference_score"],2**alpha / 8)
            self.assertAlmostEqual(value["score"],100 * 8**alpha)
        self.assertEqual(ppa.snapshot(point(),ppa.policy(FAMILIES,reference=reference()))["score"],100)
        # The unbounded scale is independent of numerical admission limits.
        rule = ppa.policy(FAMILIES,reference=reference(power=100,area=100),power_max=1,area_max=1)
        self.assertAlmostEqual(ppa.snapshot(point(),rule)["score"],10_000)

    def test_equal_budget_boundaries_and_floor_without_extrapolation(self):
        run = route(rate=2,power=3,area=5)
        limits = dict(area_max=5,power_max=3,throughput_min=2,
                      latency_max_ns=1e9,target_clock_hz=50_000_000)
        self.assertAlmostEqual(ppa.snapshot(point(run),ppa.policy(FAMILIES,**limits))["score"],
                               2 / sqrt(15))
        for key,value,status in (("area_max",4,"PHYSICAL_FAIL"),
                                  ("target_clock_hz",50_000_001,"PHYSICAL_FAIL"),
                                  ("power_max",{"slow":2.99},"PHYSICAL_FAIL"),
                                  ("throughput_min",{"long":2.01},"QOS_FAIL"),
                                  ("latency_max_ns",{"burst":999_999_999},"QOS_FAIL")):
            with self.subTest(limit=key):
                result = ppa.snapshot(point(run),ppa.policy(FAMILIES,**(limits | {key:value})))
                self.assertEqual(result["score"],0)
                self.assertEqual(result["runs"]["1"]["status"],status)
                self.assertIn(key,result["runs"]["1"]["detail"])

    def test_native_budget_edges(self):
        for cycles, work in ((104, 1), (102, 1), (125, 1200)):
            seconds = cycles * 20e-9
            run = route()
            for samples in run["families"].values():
                samples[0].update(work=work, seconds=seconds, latency_ns=cycles*20,
                                  energy=.03*seconds, power={"total": {"total_w": .03}})
            rate = work * 50_000_000 / cycles
            equal = ppa.policy(FAMILIES, throughput_min=rate, power_max=.03)
            self.assertEqual(ppa.snapshot(point(run),equal)["status"], "PASS")
            smaller = ppa.policy(FAMILIES, power_max=.029999999999999995)
            self.assertEqual(ppa.snapshot(point(run),smaller)["score"], 0)
            self.assertEqual(ppa.snapshot(point(run | {"drc_violations": 1}),equal)["score"], 0)

    def test_route_pairing_and_failure_zeroes(self):
        rule = ppa.policy(FAMILIES)
        a,b,c = route(),route(),route()
        for k,x,y in zip(FAMILIES,(100,100,1,1),(.1,.1,100,100),strict=True):
            a["families"][k][0]["work"] = x
            c["families"][k][0]["work"] = y
        self.assertAlmostEqual(ppa.snapshot(point(a,b,c),rule)["score"],sqrt(10))
        bad = dict(status="PHYSICAL_FAIL")
        slow = route(rate=2)
        fast = route(rate=40)
        result = ppa.snapshot(point(bad,slow,fast),rule)
        self.assertAlmostEqual(result["score"],2)
        self.assertEqual(result["runs"]["1"]["score"],0)
        self.assertEqual(ppa.snapshot(point(bad,bad,fast),rule)["score"],0)
        self.assertIsNone(ppa.snapshot(point(dict(status="INFRA_ERROR"),slow,fast),rule)["score"])
        for status in ppa.FAILURES:
            failed = ppa.snapshot(dict(status=status),rule)
            self.assertEqual((failed["status"],failed["raw_score"],failed["score"]),(status,0,0))

    def test_gates_and_slack(self):
        rule = ppa.policy(FAMILIES)
        for gate in GATES:
            with self.subTest(gate=gate):
                run = route()
                run["gates"][gate] = False
                result = ppa.snapshot(point(run),rule)
                self.assertIn(gate,result["runs"]["1"]["detail"])
                if gate in ("post_route","macro_power"):
                    self.assertEqual(result["status"],"INFRA_ERROR")
                    self.assertIsNone(result["score"])
                else:
                    self.assertEqual(result["score"],0)
                del run["gates"][gate]
                self.assertIsNone(ppa.snapshot(point(run),rule)["score"])
        for field in ("setup_ns","hold_ns"):
            self.assertEqual(ppa.snapshot(point(route() | {field:-.01}),rule)["score"],0)

    def test_missing_or_malformed_evidence_never_scores_zero(self):
        rule = ppa.policy(FAMILIES)
        for k in ("work","seconds","energy","latency_ns"):
            for v in (None,-1,0,nan,inf,"1",True):
                run = route()
                run["families"]["long"][0][k] = v
                with self.subTest(k=k,v=v):
                    result = ppa.snapshot(point(route(),run,route()),rule)
                    self.assertEqual(result["status"],"INFRA_ERROR")
                    self.assertIsNone(result["score"])
        for samples in ([],[{},{}],[dict(work=1,seconds=1,energy=1)],
                        [dict(work=1,seconds=1,energy=1,latency_ns=20)],
                        [dict(work=1,seconds=1.9e-8,energy=1,latency_ns=19)]):
            run = route()
            run["families"]["burst"] = samples
            self.assertIsNone(ppa.snapshot(point(run),rule)["score"])
        for record in (point(route(),route()),point(route() | {"families":{}}),
                       dict(status="UNKNOWN"),dict(status="PASS"),{},None):
            with self.subTest(record=record):
                self.assertEqual(ppa.snapshot(record,rule)["status"],"INFRA_ERROR")

    def test_native_evidence_consistency(self):
        rule = ppa.policy(FAMILIES)
        data = point()
        for name,run in data["runs"].items():
            run["manifest_sha256"] = name*64
            run["families"]["slow"][0].update(
                activity=dict(clock_toggles=100_000_000,duration_ns=1_000_000_000),
                power=dict(total=dict(total_w=1)))
        self.assertEqual(ppa.snapshot(data,rule)["status"],"PASS")
        for extra in (dict(power=dict(total=dict(total_w=2))),
                      dict(activity=dict(clock_toggles=50_000_000,duration_ns=1_000_000_000))):
            altered = deepcopy(data)
            altered["runs"]["1"]["families"]["slow"][0].update(extra)
            self.assertIsNone(ppa.snapshot(altered,rule)["score"])
        data["runs"]["2"]["manifest_sha256"] = "1"*64
        self.assertEqual(ppa.snapshot(data,rule)["status"],"INFRA_ERROR")

    def test_geometric_mean_avoids_overflow_of_intermediate_products(self):
        rule = ppa.policy(FAMILIES)
        result = ppa.snapshot(point(route(rate=1e200,power=1e200,area=1e200)),rule)
        self.assertAlmostEqual(result["score"],1)


class ModelSummary(unittest.TestCase):
    def test_raw_scores_are_task_local(self):
        rows = [row("T09",1,FAIL,point(route(rate=4))),
                row("T10",1,point(route(rate=1000)),FAIL)]
        targets = {t:ppa.policy(FAMILIES) for t in ("T09","T10")}
        for partial in (False,True):
            if partial:
                targets["T10"] = ppa.policy(FAMILIES,reference=reference(throughput=100))
            result = ppa.summarize(targets,1,rows,targets=targets)
            self.assertEqual(result["status"],"DIAGNOSTIC")
            self.assertFalse(result["normalized"])
            for field in ("score","C0_score","C4_score","delta","delta_both_valid"):
                self.assertIsNone(result[field])
            self.assertEqual(result["sensitivity"],{})
            self.assertEqual(result["repair_rate"],.5)
            self.assertEqual(result["regression_rate"],.5)
            self.assertTrue(all(t["contribution"] is None for t in result["tasks"].values()))
            self.assertAlmostEqual(result["tasks"]["T09"]["raw_score"],3)
            self.assertAlmostEqual(result["tasks"]["T10"]["raw_score"],250)
            self.assertAlmostEqual(result["tasks"]["T10"]["raw_C0_score"],1000)
            self.assertAlmostEqual(result["tasks"]["T10"]["raw_C4_score"],0)
            with self.assertRaises(ProtocolError):
                paired(result,result,draws=4)

    def test_normalized_trajectory_and_prescribed_trials(self):
        targets = {"T01":ppa.policy(FAMILIES,reference=reference())}
        good = point()
        rows = [row("T01",1,FAIL,good,C1=good,C2=good,C3=good),
                row("T01",2,good,FAIL),row("T01",3,good,good)]
        result = ppa.summarize(targets,3,rows,targets=targets)
        self.assertTrue(result["normalized"])
        self.assertEqual([r["score"] for r in result["rows"]],[75,25,100])
        self.assertEqual(result["rows"][0]["sensitivity"],{"10":90,"25":75,"40":60})
        self.assertEqual(result["rows"][0]["process_quality"],87.5)
        self.assertAlmostEqual(result["score"],200/3)
        self.assertAlmostEqual(result["C0_score"],200/3)
        self.assertAlmostEqual(result["C4_score"],200/3)
        self.assertAlmostEqual(result["tasks"]["T01"]["raw_score"],2/3)
        self.assertEqual(result["delta"],0)
        self.assertEqual(result["delta_both_valid"],0)
        self.assertEqual(paired(result,result,draws=4)["mean_delta"],0)

    def test_all_36_slots_required_and_diagnostics_keep_cost(self):
        targets = {t:ppa.policy(FAMILIES,reference=reference()) for t in FULL_TASKS}
        success = point()
        rows = [row(task,i,success,success if task!="T12" else FAIL,cost={"tokens":10})
                for task in sorted(targets) for i in (1,2,3)]
        result = ppa.summarize(targets,3,rows,targets=targets,full=True)
        self.assertEqual(result["profile"],"Model")
        self.assertEqual(result["denominator"],36)
        self.assertEqual(result["costs"]["tokens"],dict(reported=36,total=360))
        self.assertAlmostEqual(result["score"],(11*100+25)/12)
        self.assertAlmostEqual(result["tasks"]["T12"]["contribution"],25/12)
        self.assertEqual(result["C4_counts"],{"PASS":33,"BEHAVIOR_FAIL":3})
        missing = ppa.summarize(targets,3,rows[:-1],targets=targets,full=True)
        self.assertEqual(missing["status"],"INFRA_ERROR")
        self.assertEqual(missing["denominator"],36)
        self.assertIsNone(missing["score"])
        self.assertIsNone(missing["tasks"]["T12"]["raw_score"])
        with self.assertRaisesRegex(ProtocolError,"duplicate"):
            ppa.summarize(targets,3,rows+rows[:1],targets=targets,full=True)
        with self.assertRaisesRegex(ProtocolError,"unplanned"):
            ppa.summarize(targets,2,rows,targets=targets)
