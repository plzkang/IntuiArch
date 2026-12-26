"""Executable controls for the four signal-processing and market-data candidates."""
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from intuiarch.contracts import _stream
from intuiarch.contracts import t09,t10,t11,t12
from intuiarch.interface import ports


def simulate(driver, source):
    with TemporaryDirectory() as d:
        Path(d,"tb.sv").write_text(driver)
        Path(d,"design.sv").write_text(source)
        subprocess.run(["iverilog","-g2012","-s","tb","-o","sim","tb.sv","design.sv"],
                       cwd=d,check=True,timeout=60)
        return subprocess.check_output(["vvp","sim"],cwd=d,text=True,timeout=60)


def pixels(case, lead=512):
    expected = t09.reference(case)
    events = []
    sent = delivered = 0
    while delivered < len(expected):
        take = sent<len(expected) and sent-delivered<lead
        data = expected[delivered] if sent>=lead else None
        events.append((int(take),data))
        sent += take
        if data is not None and t09.ready(case,len(events)-1,delivered):
            delivered += 1
    return events+[(0,None)]*4


def detector(case):
    events = [(1,None)]*len(case["words"])
    for word in t10.reference(case):
        while not _stream.ready(len(events),case["family"]=="mixed"):
            events.append((0,word))
        events.append((0,word))
    return events+[(0,None)]*4


def radar(case, serial=False):
    events = []
    for frame in case["frames"]:
        start = len(events)
        points = t11.reference(frame)
        events.extend([(None,None)]*4096)
        for point in reversed(points):
            if point:
                events.append((point & 4095,None))
                if serial:
                    events.extend([(None,None)]*3)
        events.extend([(None,None)]*3)
        for value in points:
            while not t11.radar._ready(len(events)-start,case["family"]=="calibration"):
                events.append((None,value))
            events.append((None,value))
    return events+[(None,None)]*4


ICARUS = shutil.which("iverilog") and shutil.which("vvp")


class Qualification(unittest.TestCase):
    def test_ports(self):
        for plugin in (t09,t10,t11,t12):
            self.assertEqual(ports(plugin)["clk"],("input",1))
            self.assertEqual(len(set(plugin.FAMILIES)),4)
            self.assertIn("module " + plugin.TOP + "(", plugin.SPEC)
            self.assertEqual(plugin.make_case(plugin.FAMILIES[0],17),
                             plugin.make_case(plugin.FAMILIES[0],17))

    def test_video(self):
        case = t09.make_case("switch",7)
        events = pixels(case)
        result = t09.check(case,events)
        self.assertEqual(result["work"],(24+16)*128,result)
        self.assertEqual(result["cycles"],t09.activity_window(events)[1])
        events[-5] = (0,events[-5][1]^1)
        self.assertEqual(t09.check(case,events)["status"],"BEHAVIOR_FAIL")
        self.assertEqual(t09.check(case,[(1,None)]*3073)["status"],"MECHANISM_FAIL")
        self.assertEqual(t09.check(case,[(0,None)]*(6144*24))["status"],"QOS_FAIL")
        with self.assertRaises(ValueError):
            t09.observe("V 0 1 x 000\nEND 1")

    @unittest.skipUnless(ICARUS, "requires Icarus")
    def test_video_peer_wire_stream(self):
        case = t09.make_case("backpressure",91)
        driver = t09.drive(case).replace("endmodule", """
          always @(posedge clk) if(!rst && in_valid && in_ready) $display("I %h",in_data);
          endmodule""")
        source = """module av1_filter(input clk,rst,in_valid,input [28:0] in_data,
          output in_ready,output reg out_valid,output reg [9:0] out_data,input out_ready);
          assign in_ready=!out_valid || out_ready;
          always @(posedge clk) if(rst) out_valid<=0; else if(in_ready) begin
            out_valid<=in_valid; out_data<=in_data[9:0]; end
          endmodule"""
        lines = simulate(driver,source).splitlines()
        captured = [int(line[2:],16) for line in lines if line.startswith("I ")]
        expected = []
        for w,_,sub,raw,modes,strength in t09._pixels(case):
            expected.extend(((w<<sub)<<18)|(m<<16)|(s<<14)|(p<<10)|x
                            for x,m,(p,s) in zip(raw,modes,strength,strict=True))
        self.assertEqual(len(captured),len(expected))
        self.assertTrue(captured==expected)
        trace = t09.observe("\n".join(line for line in lines if not line.startswith("I ")))
        self.assertEqual(t09.check(case,trace)["status"],"BEHAVIOR_FAIL")

    def test_detector(self):
        for family in t10.FAMILIES:
            case = t10.make_case(family,5)
            events = detector(case)
            result = t10.check(case,events)
            self.assertEqual(result["status"],"PASS",result)
            decisions = result["decisions"]
            self.assertEqual(sum(row["bits"] for row in decisions.values()),result["work"])
            words = t10.reference(case)
            words[0] ^= 128
            changed = t10.bit_errors(case,words)
            self.assertEqual(abs(changed["64"]["errors"]-decisions["64"]["errors"]),1)
            self.assertEqual(changed["256"],decisions["256"])
        events = detector(case)
        # Deliver a sign-correct but numerically wrong LLR.
        idx = len(case["words"])
        events[idx] = (0,events[idx][1]^1)
        self.assertEqual(t10.check(case,events)["status"],"BEHAVIOR_FAIL")
        serialized = detector(case)
        serialized[idx//2:idx] = [(0,None)]*(idx//2)
        self.assertEqual(t10.check(case,serialized)["status"],"MECHANISM_FAIL")
        with patch.object(t10,"antenna_reference",return_value=[]):
            self.assertEqual(t10.check(case,events)["status"],"INFRA_ERROR")

    def test_radar(self):
        for family in t11.FAMILIES:
            case = t11.make_case(family,19)
            events = radar(case)
            result = t11.check(case,events)
            self.assertEqual(result["work"],2,result)
            self.assertEqual(result["cycles"],t11.activity_window(events)[1])
            info = result["coverage"][0]
            if family=="dense":
                self.assertGreater(info["candidates"],64)
                self.assertEqual(t11.reference(case["frames"][0])[0] & 4095,4095)
                self.assertEqual(t11.check(case,radar(case,True))["status"],"MECHANISM_FAIL")
            if family=="wrap":
                self.assertGreater(info["threshold_equal"],0)
                self.assertGreater(info["suppressed"],0)
            events[4096] = (None,None)
            self.assertEqual(t11.check(case,events)["status"],"MECHANISM_FAIL")
