"""Model profile invariants, denial paths and offline evidence reconstruction."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from intuiarch.model import control as c, evaluate as e, hardware as hw, judge
from intuiarch.protocol import encode
from intuiarch.evidence import read


class ModelMatrix(unittest.TestCase):
    models = ("model-a", "model-b")

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.base = Path(t.name)
        self.batch = self.base/"batch"
        self.tech = self.base/"tech"
        self.tech.mkdir()
        (self.tech/"lib").write_text("library")
        macros = self.base/"sram.json"
        macros.write_bytes(encode(dict(technology=c.technology(self.tech),cells={
            str(i):dict(functional=True,corners=[1,2,3]) for i in range(4)})))
        for name,value in (("build",{"test":1}),("render","TEST ONLY - technology summary")):
            stub = patch("intuiarch.model.technology_card."+name,return_value=value)
            stub.start()
            self.addCleanup(stub.stop)
        self.hardware = dict(driver=e.file_sha(e.HERE/"hardware.py"),
                        scripts={str(f.relative_to(e.HERE)):e.file_sha(f)
                                 for d in (e.SCRIPTS,e.HERE/"ihp") for f in d.iterdir() if f.is_file()},
                        converter=e.file_sha(e.HERE.parent/"vcd.py"))
        with (patch.object(c.codex,"version",return_value="codex-cli test"),
              patch.object(hw,"platform",return_value=self.hardware),
              patch("intuiarch.model.common.validate") as preflight,
              patch.object(c,"installed_tools",return_value={})):
            self.sha = c.freeze(self.batch,self.tech,macros,self.models)
            preflight.assert_called_once()
        self.plan = c.load(self.batch,self.tech)

    def test_cardinality_and_commitments(self):
        self.assertEqual(len(set(c.slots(self.plan,"trials"))),72)
        self.assertEqual(len(set(c.slots(self.plan,"calibration"))),24)
        self.assertEqual(len(set(r for d in read(self.batch/"seeds.json").values() for r in d.values())),36)
        self.assertEqual(len(list((self.batch/"public").glob("*.json"))),12)
        self.assertEqual(e.progress(self.batch)["trials"]["planned"],72)
        (self.tech/"lib").write_text("changed")
        with self.assertRaisesRegex(ValueError,"PDK changed"):
            c.load(self.batch,self.tech)

    def test_single_trial_diagnostic_is_sealed_before_collection(self):
        from contextlib import redirect_stderr
        import io
        root = self.base/"single"
        with (patch.object(c.codex,"version",return_value="codex-cli test"),
              patch.object(c,"installed_tools",return_value={}),
              patch.object(e,"installed_tools",return_value={}),
              patch.object(hw,"platform",return_value=self.hardware),
              patch.object(e,"platform",return_value=self.hardware),
              patch("intuiarch.model.common.validate"),
              patch.object(c.codex,"invoke",return_value=dict(status="OK",wall_ms=1,
                 answer="KEEP",usage={"input_tokens":1,"output_tokens":1},tools=[])),
              redirect_stderr(io.StringIO())):
            c.freeze(root,self.tech,self.base/"sram.json",self.models,effort="max",single=True)
            plan = c.load(root,self.tech,live=True)
            self.assertEqual(plan["budget"],c.SINGLE_BUDGET)
            self.assertEqual(set(c.slots(plan,"trials")),
                             {("trials",m,t,"1") for m in self.models for t in c.TASKS})
            for t in c.TASKS:
                packet = c.public_packet(root,t)
                self.assertEqual(packet["scoring"]["runs"],["1"])
                self.assertIn("only routing seed 1",packet["spec"])
                self.assertIn("20 minutes (1200 seconds)",packet["spec"])
                self.assertNotIn("three paired routes",packet["spec"])
            self.assertEqual(c.collect(root,self.tech,"trials",5)["trajectories"],24)
            with self.assertRaisesRegex(ValueError,"workers"):
                c.collect(root,self.tech,"trials",19)
            online = e.adjudicate(root,self.tech,"trials")
            self.assertEqual(online,e.adjudicate(root,self.tech,"trials",offline=True))
            doc = e.evaluate(root,self.tech)
            self.assertFalse(doc["ranked"])
            self.assertIn("SINGLE_TRIAL_SINGLE_ROUTE",doc["blockers"])
            for summary in doc["systems"].values():
                self.assertEqual(summary["denominator"],12)
                self.assertEqual(summary["score_bounds"],[0,0])
            for split in e.predictions(root,self.tech)["splits"].values():
                self.assertEqual(split["counts"],{"MISSING":48})

    def test_continuous_budget_and_replay(self):
        slot = next(c.slots(self.plan,"trials"))
        calls = []
        def invoke(system,prompt,seconds):
            calls.append((prompt,seconds))
            return dict(status="OK",usage=dict(input_tokens=120,output_tokens=12),tools=[],wall_ms=4000,
                        answer=f"module d{len(calls)}; endmodule")
        def measured(path,task,source,seed,tech,offline):
            return dict(status="PASS",cases={},budget={"tool_seconds":1.3})
        with patch.object(c.codex,"invoke",side_effect=invoke),patch.object(c,"measure",side_effect=measured):
            seal = c.trajectory(self.batch,self.tech,self.plan,slot)
            self.assertEqual(c.trajectory(self.batch,self.tech,self.plan,slot,True),seal)
            self.assertEqual(len(calls),9)
            self.assertEqual([x[1] for x in calls], [1200] * 9)
            for prompt, seconds in calls:
                self.assertIn(f"20 minutes ({seconds} seconds)", prompt)
                self.assertIn("Partial answers are discarded", prompt)
            self.assertNotIn("feedback",calls[0][0])
            self.assertIn("Public feedback only",calls[1][0])
            for prompt,_ in calls[1:]:
                self.assert_estimate_line(prompt,None)
            path = c.location(self.batch,slot)
            self.assertEqual(read(path/"C4/record.json")["cost"]["public_checks"],8)
            (path/"C2/design.sv").write_text("changed")
            with self.assertRaisesRegex(ValueError,"changed"):
                c.trajectory(self.batch,self.tech,self.plan,slot,True)

    def test_per_call_timeout_and_late_answers(self):
        slot = next(c.slots(self.plan, "trials"))
        reply = dict(status="OK", usage={"input_tokens":40,"output_tokens":9},
                     wall_ms=1200001, tools=[], answer="module late; endmodule")
        expired = dict(status="BUDGET_EXCEEDED", usage={}, tools=[], answer="", wall_ms=1200010)
        with patch.object(c.codex, "invoke", side_effect=[reply, expired]) as invoke:
            head = c.trajectory(self.batch, self.tech, self.plan, slot)
            self.assertEqual(invoke.call_count, 2)
            self.assertEqual(head, c.trajectory(self.batch, self.tech, self.plan, slot, True))
        folder = c.location(self.batch, slot)
        for n in range(5):
            cp = folder / f"C{n}"
            self.assertFalse((cp/"design.sv").exists())
            self.assertEqual(read(cp/"record.json")["status"], "BUDGET_EXCEEDED")
            self.assertEqual(read(cp/"0/request.json")["seconds"], 1200 if n < 2 else 0)

    def assert_estimate_line(self, prompt, expected):
        lines = [line for line in prompt.splitlines() if '"估计PPA"' in line]
        self.assertEqual(len(lines),1)
        self.assertEqual(json.loads(lines[0]),{"估计PPA":expected})

    def test_unscored_prediction_is_bound_before_feedback(self):
        slot = next(c.slots(self.plan,"trials"))
        packet = c.public_packet(self.batch,slot[2])
        self.assertEqual(packet,c.locked_packet(self.plan,slot[2]))
        families = {k:dict(throughput=37,power_w=0.042,latency_ns=400) for k in packet["families"]}
        source = "module first; endmodule"
        prompts = []
        def invoke(system,prompt,seconds):
            prompts.append(prompt)
            prediction = dict(area_um2=1000+len(prompts),fmax_mhz=72,families=families)
            return dict(status="OK",usage=dict(input_tokens=80,output_tokens=65),tools=[],wall_ms=2000,
                        answer="// INTUIARCH_PREDICT "+json.dumps(prediction)+"\n"+
                               (source if len(prompts)==1 else "KEEP"))
        dev = dict(status="PASS",cases={},budget={"tool_seconds":1.0})
        with patch.object(c.codex,"invoke",side_effect=invoke),patch.object(c,"measure",return_value=dev):
            seal = c.trajectory(self.batch,self.tech,self.plan,slot)
            self.assertEqual(c.trajectory(self.batch,self.tech,self.plan,slot,True),seal)
            self.assertEqual(len(prompts),5)
            path = c.location(self.batch,slot)
            for i,prompt in enumerate(prompts):
                self.assertIn("TEST ONLY - technology summary",prompt)
                self.assertIn("T^alpha / sqrt(P*A)",prompt)
                self.assertNotIn("Return ONLY complete",prompt)
                self.assertNotIn("just KEEP",prompt)
                if i:
                    self.assert_estimate_line(prompt,dict(area_um2=1000+i,fmax_mhz=72,families=families))
                else:
                    self.assertNotIn('"估计PPA"',prompt)
                cp = path/f"C{i}"
                self.assertEqual((cp/"design.sv").read_text().strip(),source)
                saved = read(cp/"prediction.json")
                self.assertEqual(saved["prediction"]["status"],"VALID")
                self.assertEqual(saved["prediction"]["area_um2"],1001+i)
                self.assertEqual(read(cp/"record.json")["prediction_sha256"],c.sha(saved))
            (path/"C0/prediction.json").write_bytes(encode(saved))
            with self.assertRaisesRegex(ValueError,"changed"):
                c.trajectory(self.batch,self.tech,self.plan,slot,True)

    def test_estimate_uses_previous_window_final_reply_per_slot(self):
        # Same task, system and designs across two trials. Only the forecasts differ.
        first = next(c.slots(self.plan,"trials"))
        slots = [s for s in c.slots(self.plan,"trials") if s[1:3] == first[1:3]][:2]
        self.assertEqual(len(slots),2)
        families = c.public_packet(self.batch,first[2])["families"]
        dev = dict(status="PASS",cases={},budget={"tool_seconds":0.1})
        seals = {}
        for trial,slot in enumerate(slots):
            forecasts = [
                dict(area_um2=73000+100*trial+i,fmax_mhz=72.5+i,families={
                    name:dict(throughput=101+j,power_w=0.042,latency_ns=400+i+j)
                    for j,name in enumerate(families)})
                for i in range(9)
            ]
            # In trial two the final C1 estimate is invalid and C2's is absent.
            # Neither may fall back to a valid first iteration or an older window.
            if trial:
                forecasts[2]["fmax_mhz"] = 0
                forecasts[4] = None
            replies = []
            for i,forecast in enumerate(forecasts):
                header = "// INTUIARCH_PREDICT "+json.dumps(forecast)+"\n" if forecast else ""
                # C3 returns to the C0 design with a new estimate for C4.
                design = "REVERT C0" if i == 6 else f"module d{i}; endmodule"
                replies.append(dict(status="OK",usage=dict(input_tokens=80,output_tokens=65),
                                    tools=[],wall_ms=500,answer=header+design))
            with (patch.object(c.codex,"invoke",side_effect=replies) as invoke,
                  patch.object(c,"measure",return_value=dev)):
                seals[slot] = c.trajectory(self.batch,self.tech,self.plan,slot)
            prompts = [call.args[1] for call in invoke.call_args_list]
            self.assertEqual(len(prompts),9)
            self.assertNotIn('"估计PPA"',prompts[0])
            self.assertIn("module d0; endmodule",prompts[7])
            statuses = ("VALID","INVALID","MISSING","VALID") if trial else ("VALID",)*4
            for step,status in enumerate(statuses,1):
                with self.subTest(slot=slot,step=step):
                    saved = read(c.location(self.batch,slot)/f"C{step-1}/prediction.json")
                    self.assertEqual(saved["prediction"]["status"],status)
                    expected = forecasts[2*(step-1)] if status=="VALID" else None
                    for prompt in prompts[2*step-1:2*step+1]:
                        self.assert_estimate_line(prompt,expected)

        # Reconstruct all prompt digests in reverse trial order, without dispatch.
        with (patch.object(c.codex,"invoke",side_effect=AssertionError),
              patch.object(c,"measure",return_value=dev)):
            for slot in reversed(slots):
                self.assertEqual(c.trajectory(self.batch,self.tech,self.plan,slot,True),seals[slot])
            action = "C1/1/request.json"
            other = c.location(self.batch,slots[1])/action
            (c.location(self.batch,slots[0])/action).write_bytes(other.read_bytes())
            with self.assertRaisesRegex(ValueError,"changed"):
                c.trajectory(self.batch,self.tech,self.plan,slots[0],True)

    def test_lost_response_prevents_resampling(self):
        slot = next(c.slots(self.plan,"calibration"))
        with patch.object(c.codex,"invoke",side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                c.trajectory(self.batch,self.tech,self.plan,slot)
        with patch.object(c.codex,"invoke",side_effect=AssertionError):
            self.assertTrue(c.trajectory(self.batch,self.tech,self.plan,slot)["infra"])
        self.assertEqual(e.progress(self.batch)["calibration"]["calls"],{"INFRA_ERROR":1})

    def test_no_blind_before_seal(self):
        with patch.object(e,"validate",side_effect=AssertionError):
            with self.assertRaises((OSError,ValueError)):
                e.inventory(self.batch,self.tech,self.plan,"trials",1)

    def test_failed_design_never_launches_eda(self):
        with self.assertRaisesRegex(ValueError,"accepted RTL"):
            hw.implement(self.batch,self.tech,dict(status="QOS_FAIL",task="T03"),"",1,"lock")
        result = judge.measure(self.batch/"reject","T01","initial begin end",0,self.tech)
        self.assertEqual(result["status"],"COMPILE_FAIL")
        self.assertEqual(judge.measure(self.batch/"reject","T01","initial begin end",0,self.tech,offline=True),result)

    def test_eda_receipts(self):
        out = self.base/"eda"
        out.mkdir()
        session = judge.ModelSession(out)
        argv = ["cat","design"]
        result = session.call("compile",argv,{"design":b"rtl"})
        self.assertEqual(result.stdout,b"rtl")
        session.finish()
        with patch.object(judge,"execute",side_effect=AssertionError):
            replay = judge.ModelSession(out,True)
            self.assertEqual(replay.call("compile",argv,{"design":b"rtl"}),result)
            replay.finish()
            with self.assertRaises(ValueError):
                judge.ModelSession(out,True).call("compile",argv,{"design":b"changed"})

    def test_reject_unadmitted_lock(self):
        with self.assertRaisesRegex(ValueError,"prior admission"):
            e.targets(dict(protocol="intuiarch.admission/v3",admitted=False),{})
        self.assertIsNone(e.targets(None,{}))

    def test_probes_cannot_be_rebranded(self):
        with patch.object(e,"dataset",return_value={t:[{}] for t in c.TASKS}):
            probe = e.admission(self.batch)
            self.assertFalse(probe["admitted"])
            self.assertTrue(all(row["target"] is row["provisional"] is None for row in probe["tasks"].values()))
            with self.assertRaisesRegex(ValueError,"solver probes"):
                e.admission(self.batch,controls={})
        with self.assertRaisesRegex(ValueError,"prior admission"):
            e.targets(dict(protocol="intuiarch.admission/v3",admitted=True),{"hardware":self.hardware})
        with self.assertRaisesRegex(ValueError,"scored batch"):
            list(c.slots(dict(self.plan,admission=probe),"calibration"))
        with (patch.object(hw,"platform",return_value=self.hardware),
              patch.object(c,"installed_tools",return_value={}),
              patch("intuiarch.model.common.validate"),
              self.assertRaisesRegex(ValueError,"prior admission")):
            c.freeze(self.base/"forbidden",self.tech,self.base/"sram.json",self.models,admission=probe)
        self.assertFalse((self.base/"forbidden").exists())

    def test_worker_is_bound_at_init(self):
        self.assertIn("model/hardware.py",self.plan["code"])
        self.assertIn("model/evaluate.py",self.plan["code"])
        self.assertTrue(any(k.startswith("model/flow/") for k in self.plan["code"]))
        with (patch.object(e,"installed_tools",return_value={}),
              patch.object(e,"platform",return_value=dict(self.hardware,corner="changed")),
              self.assertRaisesRegex(ValueError,"unplanned worker")):
            e.worker_lock(self.batch,self.tech)
        self.assertFalse((self.batch/"worker.lock.json").exists())

    def test_power_and_native_binding(self):
        work = self.base/"evidence"
        path = self.base/"path"
        path.mkdir()
        (path/"x.power.rpt").write_text("Macro 1 1 1 3\nTotal 2 2 2 6\n")
        (path/"x.activity.rpt").write_text("saif 3\nunannotated 0\n")
        (path/"x.sta.log").write_text("INTUIARCH_STA_DONE")
        hw.archive(path,work,{"seed":1},{x.name for x in path.iterdir()})
        hw.verify(work,{"seed":1})
        self.assertEqual(hw.power(work,"x",{"sram":1})["macro"]["total_w"],3)
        with self.assertRaisesRegex(ValueError,"input mismatch"):
            hw.verify(work,{"seed":2})
        (work/"x.power.rpt").write_text("Macro 0 0 0 0\nTotal 2 2 2 6\n")
        with self.assertRaisesRegex(ValueError,"power missing"):
            hw.power(work,"x",{"sram":1})
        with self.assertRaisesRegex(ValueError,"native evidence"):
            hw.verify(work,{"seed":1})

    def test_complete_failed_matrix_can_be_replayed(self):
        """No EDA or model dispatch. A complete matrix of non-submissions must stay unranked."""
        from contextlib import redirect_stderr
        import io
        version = self.plan["systems"][self.models[0]]["version"]
        with (patch.object(c.codex,"version",return_value=version),
              patch.object(c,"installed_tools",return_value={}),
              patch.object(e,"installed_tools",return_value={}),
              patch.object(e,"platform",return_value=self.hardware),
              patch.object(c.codex,"invoke",return_value=dict(status="OK",wall_ms=1,
                  answer="KEEP",usage={"input_tokens":1,"output_tokens":1},tools=[])),
              redirect_stderr(io.StringIO())):
            for cohort in ("calibration","trials"):
                result = c.collect(self.batch,self.tech,cohort,2)
                self.assertEqual(result["infra"],0)
                online = e.adjudicate(self.batch,self.tech,cohort)
                self.assertEqual(online,e.adjudicate(self.batch,self.tech,cohort,offline=True))
            self.assertFalse(e.admission(self.batch)["admitted"])
            doc = e.evaluate(self.batch,self.tech)
            self.assertFalse(doc["ranked"])
            self.assertEqual(doc["status"],"DIAGNOSTIC")
            self.assertEqual(len(doc["systems"]),2)
            self.assertIn("NO_SCORE_SIGNAL",doc["blockers"])
            self.assertNotIn("NO_CROSS_TASK_SCALE",doc["blockers"])
            for summary in doc["systems"].values():
                self.assertEqual(summary["score"],0)
                self.assertEqual(summary["score_bounds"],[0,0])
                self.assertEqual(summary["tasks"]["T05"]["raw_score"],0)
            forecasts = e.predictions(self.batch,self.tech)
            for split in forecasts["splits"].values():
                self.assertEqual(split["counts"],{"MISSING":144})

    def test_worker_success_cannot_mask_hold_failure(self):
        from intuiarch.scoring import GATES
        from intuiarch.model.sample import disposition
        record = dict(status="PASS",gates=dict.fromkeys(GATES,True))
        self.assertEqual(disposition(record),"PASS")
        record["gates"]["hold"] = False
        self.assertEqual(disposition(record),"PHYSICAL_FAIL")
        record["gates"]["macro_power"] = False
        self.assertEqual(disposition(record),"INFRA_ERROR")
        del record["gates"]["setup"]
        with self.assertRaisesRegex(ValueError,"incomplete physical"):
            disposition(record)

    def test_independent_study_excludes_model_cohort(self):
        from intuiarch.model.sample import study
        first,second = self.base/"a",self.base/"b"
        first.mkdir()
        second.mkdir()
        result = study([first,second],self.tech)
        self.assertFalse(result["admitted"])
        self.assertEqual(len(result["tasks"]),12)
        with self.assertRaisesRegex(ValueError,"separate"):
            study([first,first],self.tech)
        with self.assertRaisesRegex(ValueError,"independent samples"):
            study([first,self.batch],self.tech)
