"""Synthetic blind cohorts, release gates and reviewer replay controls."""
from copy import deepcopy
import unittest

from intuiarch import scoring
from intuiarch.model import ppa
from intuiarch.model.report import report
from intuiarch.contracts import TASKS
from intuiarch.protocol import ProtocolError, digest, encode


def point(name, failed=False):
    submission = digest(name.encode())
    if failed:
        return dict(status="BEHAVIOR_FAIL",submission=submission,detail="private-vector-17")
    run = dict(status="PASS",area=1,gates=dict.fromkeys(scoring.GATES,True),
               families={str(i):[dict(work=1,seconds=1,energy=1,latency_ns=1_000_000_000)] for i in range(4)})
    return dict(status="PASS",submission=submission,runs={key:deepcopy(run) for key in ppa.RUNS})


def adjust(point, key, value):
    for run in point["runs"].values():
        run[key] = value


def cohort(system):
    return [dict(task=task,trial=i,cost={"input_tokens":10,"output_tokens":20},
                 C0=point(f"{system}-{task}-{i}-0"),C4=point(f"{system}-{task}-{i}-4"))
            for task in TASKS for i in (1,2,3)]


def signatures(result):
    return [dict(reviewer=reviewer,result_sha256=result["result_sha256"],
                 evidence_sha256=result["evidence_sha256"]) for reviewer in ("Ada","Bob")]


class BlindReport(unittest.TestCase):
    def setUp(self):
        self.rows = {"sys-a":cohort("sys-a")}
        self.review = deepcopy(self.rows)
        reference = dict(area=1, families={str(i):dict(throughput=2,power=1) for i in range(4)})
        self.targets = {task:ppa.policy(reference["families"], reference=reference,
                                        area_max=2, throughput_min=.1, power_max=2)
                        for task in TASKS}

    def test_requires_model_policies(self):
        self.targets = {task:dict(families=policy["families"]) for task,policy in self.targets.items()}
        with self.assertRaisesRegex(ProtocolError, "policy"):
            self.evaluate()

    def evaluate(self,signers=None):
        return report(self.rows,self.review,self.targets,signers,commitment=digest(b"test batch"))

    def test_approval_and_denominator(self):
        self.rows["sys-b"] = cohort("sys-b")
        for row in self.rows["sys-b"][:3]:
            row["C0"] = point("lost-0",True)
            row["C4"] = point("lost-4",True)
        self.review = deepcopy(self.rows)
        self.review["sys-a"].reverse()
        first = self.evaluate()
        self.assertEqual(first["status"],"REVIEW_REQUIRED")
        self.assertFalse(first["ranked"])
        self.assertEqual(first["public"]["ranking"],[])
        self.assertIsNone(first["public"]["systems"]["sys-a"]["score"])
        signed = self.evaluate(signatures(first))
        self.assertEqual(first["result_sha256"],signed["result_sha256"])
        self.assertEqual(signed["status"],"PASS")
        self.assertTrue(signed["ranked"])
        self.assertEqual(signed["ranking"],[dict(rank=1,system="sys-a",score=50),
                                            dict(rank=2,system="sys-b",score=45.83)])
        self.assertEqual(signed["comparisons"][0]["wins"],1)
        self.assertEqual(signed["comparisons"][0]["ties"],11)
        self.assertEqual(signed["public"]["systems"]["sys-b"]["denominator"],36)
        self.assertEqual(signed["public"]["systems"]["sys-b"]["tasks"]["T01"]["score"],0)
        self.assertNotIn(b"private-vector-17",encode(signed["public"]))
        self.assertNotIn(b"submission",encode(signed["public"]))
        self.assertNotIn(b"Ada",encode(signed["public"]))

    def test_identity_and_replay_binding(self):
        result = self.evaluate()
        records = signatures(result)
        self.assertFalse(self.evaluate(records[:1])["ranked"])
        with self.assertRaisesRegex(ProtocolError,"duplicate reviewer"):
            self.evaluate([records[0],records[1] | {"reviewer":"ada"}])
        with self.assertRaisesRegex(ProtocolError,"stale"):
            self.evaluate([records[0],records[1] | {"result_sha256":"a"*64}])
        self.review["sys-a"][0]["C0"]["detail"] = "changed native report"
        with self.assertRaisesRegex(ProtocolError,"stale"):
            self.evaluate(records)

    def test_batch_commitment_binds_identical_rows_to_one_plan(self):
        bare = report(self.rows,self.review,self.targets)
        self.assertFalse(report(self.rows,self.review,self.targets,signatures(bare))["ranked"])
        self.assertIn("MISSING_BATCH_COMMITMENT",bare["blockers"])
        plan = digest(b"synthetic plan one")
        other = digest(b"synthetic plan two")
        first = report(self.rows,self.review,self.targets,commitment=plan)
        records = signatures(first)
        signed = report(self.rows,self.review,self.targets,records,commitment=plan.upper())
        self.assertTrue(signed["ranked"])
        self.assertEqual(signed["commitment"],plan)
        self.assertNotIn(plan.encode(),encode(signed["public"]))
        for changed in (other,None):
            second = report(self.rows,self.review,self.targets,commitment=changed)
            self.assertNotEqual(first["evidence_sha256"],second["evidence_sha256"])
            self.assertNotEqual(first["result_sha256"],second["result_sha256"])
            with self.assertRaisesRegex(ProtocolError,"stale"):
                report(self.rows,self.review,self.targets,records,commitment=changed)
        for bad in ("","a"*63,"b"*65,"x"*64,plan+"\n",123):
            with self.assertRaisesRegex(ProtocolError,"commitment"):
                report(self.rows,self.review,self.targets,commitment=bad)
        with self.assertRaises(TypeError):
            report(self.rows,self.review,self.targets,None,plan)

    def test_strict_reversal_below_winner_blocks_even_with_all_pass(self):
        self.rows["sys-b"] = cohort("sys-b")
        self.rows["sys-c"] = cohort("sys-c")
        adjust(self.rows["sys-a"][0]["C4"], "area", .5)
        self.review = deepcopy(self.rows)
        # Both lower scores round to 50.00. The unrounded order still reverses.
        adjust(self.rows["sys-b"][0]["C4"], "area", 1.0001)
        adjust(self.review["sys-b"][0]["C4"], "area", .9999)
        result = self.evaluate(signatures(self.evaluate()))
        self.assertEqual(result["disagreements"],[])
        self.assertEqual(result["status"],"REVIEW_REQUIRED")
        self.assertEqual(result["blockers"],["REVIEW_RANK_REVERSAL"])
        self.assertFalse(result["ranked"])
        self.assertEqual(result["ranking"],[])
        self.assertEqual(len(result["rank_reversals"]),1)
        pair = result["rank_reversals"][0]
        self.assertEqual((pair["left"],pair["right"]),("sys-b","sys-c"))
        self.assertLess(pair["primary_margin"],0)
        self.assertGreater(pair["review_margin"],0)
        diff = result["review_deltas"]["sys-b"]
        self.assertEqual(set(diff["tasks"]),set(TASKS))
        self.assertEqual(diff["score"],result["review"]["sys-b"]["score"] -
                         result["systems"]["sys-b"]["score"])
        self.assertGreater(diff["tasks"]["T01"],0)
        self.assertEqual(diff["tasks"]["T02"],0)
        self.assertEqual(result["review_deltas"]["sys-c"]["score"],0)
        public = result["public"]
        self.assertNotIn("review_deltas",public)
        self.assertNotIn("rank_reversals",public)
        self.assertFalse(public["comparisons"])
        self.assertIsNone(public["systems"]["sys-b"]["score"])
        self.assertIsNone(public["review"]["sys-b"]["score"])
        reverse = report(self.review,self.rows,self.targets)
        self.assertIn("REVIEW_RANK_REVERSAL",reverse["blockers"])

    def test_tie_on_either_split_is_not_a_strict_reversal(self):
        self.rows["sys-b"] = cohort("sys-b")
        self.review = deepcopy(self.rows)
        adjust(self.review["sys-b"][0]["C4"], "area", .5)
        for ranks in ([1,1],[1,2]):
            signed = self.evaluate(signatures(self.evaluate()))
            self.assertTrue(signed["ranked"])
            self.assertEqual(signed["rank_reversals"],[])
            self.assertEqual([entry["rank"] for entry in signed["ranking"]],ranks)
            self.rows,self.review = self.review,self.rows

    def test_unadmitted_diagnostics_and_physical_failure(self):
        self.targets = None
        for run in self.rows["sys-a"][0]["C0"]["runs"].values():
            run["gates"]["setup"] = False
        self.rows["sys-a"][1]["C0"].pop("runs")
        self.review = deepcopy(self.rows)
        result = self.evaluate()
        self.assertEqual(result["status"],"DIAGNOSTIC")
        self.assertIn("UNADMITTED_TARGETS",result["blockers"])
        self.assertFalse(self.evaluate(signatures(result))["ranked"])
        self.assertEqual(result["public"]["systems"]["sys-a"]["diagnostics"]["C0"],
                         dict(functional_pass=36,physical_pass=34,physical_attempted=35))
        self.assertIsNone(result["systems"]["sys-a"]["score"])
        self.assertFalse(result["comparisons"])
        self.assertEqual(result["review_deltas"],{})
        self.assertEqual(result["rank_reversals"],[])
        self.rows["sys-a"][0]["C4"]["runs"]["1"].pop("area")
        self.assertEqual(self.evaluate()["status"],"INFRA_ERROR")

    def test_seed_disagreement_and_identical_submission(self):
        item = self.review["sys-a"][5]["C4"]
        item["status"] = "QOS_FAIL"
        item["detail"] = "private-vector-17"
        result = self.evaluate()
        self.assertEqual(result["public"]["disagreement_count"],1)
        self.assertEqual(result["disagreements"][0]["task"],"T02")
        self.assertEqual(result["disagreements"][0]["trial"],3)
        self.assertEqual(result["disagreements"][0]["checkpoint"],"C4")
        self.assertIn("REVIEW_DISAGREEMENT",result["blockers"])
        self.assertFalse(self.evaluate(signatures(result))["ranked"])
        self.assertNotIn(b"private-vector-17",encode(result["public"]))
        item["submission"] = "c"*64
        with self.assertRaisesRegex(ProtocolError,"submission"):
            self.evaluate()

    def test_review_cannot_cherry_pick_endpoint(self):
        adjust(self.review["sys-a"][0]["C4"], "area", .5)
        result = self.evaluate()
        self.assertGreater(result["review"]["sys-a"]["score"],50)
        self.assertEqual(result["systems"]["sys-a"]["score"],50)

    def test_incomplete_evidence_and_blank_comparison(self):
        self.review["sys-a"].pop()
        held = self.evaluate()
        self.assertEqual(held["status"],"INFRA_ERROR")
        self.assertEqual(held["review_deltas"],{})
        self.assertEqual(held["rank_reversals"],[])
        self.assertIsNone(held["public"]["systems"]["sys-a"]["score"])
        self.assertEqual(held["review"]["sys-a"]["denominator"],36)
        blank = {"sys-a":[dict(task=t,trial=i,C0=dict(status="NO_SUBMISSION"),
                                C4=dict(status="NO_SUBMISSION"))
                          for t in TASKS for i in range(1,4)]}
        result = report(blank,blank,self.targets)
        self.assertIn("NO_SCORE_SIGNAL",result["blockers"])
        self.assertFalse(report(blank,blank,self.targets,signatures(result))["ranked"])
        self.assertEqual(result["systems"]["sys-a"]["score"],0)

    def test_reject_unplanned_experiment(self):
        with self.assertRaisesRegex(ProtocolError,"system mismatch"):
            report(self.rows,{},self.targets)
        self.rows["sys-a"].append(self.rows["sys-a"][0])
        with self.assertRaisesRegex(ProtocolError,"duplicate"):
            self.evaluate()
        self.targets.pop("T04")
        with self.assertRaisesRegex(ProtocolError,"incomplete target"):
            self.evaluate()
