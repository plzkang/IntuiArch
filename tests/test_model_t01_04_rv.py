"""Legal transaction traces, fault injection and replay through the actual SV memory peer."""
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from intuiarch.contracts import t01


def trace(case, delay=0, *, serial=False, narrow=False, late=False):
    steps = t01.reference(case)
    pcmap = {s["commit"][0]: s for s in steps}
    rows, pending, completed = [], {}, set()
    memory = bytearray(b"".join(w.to_bytes(8, "little") for w in case["words"]))

    def tick(pc=0, take=0, read=None, execute=(), commits=()):
        n = len(rows)+1
        if read is not None:
            ip, addr, tag = read
            assert tag not in pending
            pending[tag] = (n+case["latency"][addr//8], int.from_bytes(memory[addr:addr+8], "little"))
        eligible = [t for t, (due, _) in pending.items() if due <= n]
        resp = None
        if eligible:
            t = max(eligible)
            resp = [t, pending.pop(t)[1]]
        write = next((pcmap[p]["write"] for p in commits if pcmap[p]["write"]), None)
        if write:
            addr, mask, value = write
            for i in range(8):
                if mask >> i & 1:
                    memory[addr+i] = value >> (8*i) & 255
        completed.update(execute)
        rows.append(dict(cycle=n, pc=pc, accept=take, read=read, response=resp, write=write,
                         execute=[pcmap[p]["execute"] for p in execute],
                         commits=[pcmap[p]["commit"] for p in commits]))

    for _ in range(delay):
        tick()
    for k in range(16):
        read = None
        if k == 0 or 1 <= k <= 6:
            read = [0 if not k else 4+4*k, 8*k, k]
        if k == 15:
            if serial:
                for _ in range(40):
                    tick()
            read = [120, 56, 7]
        tick(8*k, 3, read)
    if narrow:
        tick(execute=[32])
        tick(execute=[36])
    else:
        tick(execute=[32, 36])
    for ip in range(40, 73, 4):
        tick(execute=[ip])
    while 0 in pending:
        tick()
    tick(execute=[0, 4], commits=[0, 4])
    for s in steps[2:]:
        pc = s["commit"][0]
        if pc == 132 and late:
            while pending:
                tick()
        if pc == 136:
            tick(pc, 3, [136, 72, 0])
            tick(144, 1, [144, 200, 1])
        elif pc > 124 and pc not in (140, 144):
            tick(pc, 1, [pc, s["read"], 0] if s["read"] is not None else None)
        while 0 in pending:
            tick()
        ex = [pc] if s["execute"] and pc not in completed else []
        tick(execute=ex, commits=[pc])
    while pending:
        tick()
    for _ in range(3):
        tick()
    return rows


class Recovery(unittest.TestCase):
    def test_families_and_mechanisms(self):
        for family in t01.FAMILIES:
            case = t01.make_case(family, 1)
            report = t01.check(case, trace(case))
            self.assertEqual(report["status"], "PASS", report)
            self.assertTrue(all(report["evidence"].values()))
            slower = t01.check(case, trace(case, delay=9))
            self.assertEqual(slower["cycles"], report["cycles"]+9)
            self.assertEqual(slower["output_word"], report["output_word"])
        for option, reason in [("serial", "eight_reads"), ("narrow", "dual_alu"), ("late", "recovery")]:
            report = t01.check(case, trace(case, **{option: True}))
            self.assertEqual(report["status"], "MECHANISM_FAIL", report)
            self.assertIn(reason, report["detail"])

    def test_faults(self):
        case = t01.make_case("trap", 11)
        legal = trace(case)
        for i, change, cause in [
                (0, dict(accept=1), "window"),
                (16, dict(write=[216, 255, 99]), "store"),
                (24, dict(execute=[]), "execution"),
                (25, dict(execute=[[72, 128, 0]]), "execution"),
                (-7, dict(commits=[[128, 0, 0, 1]]), "retirement")]:
            rows = legal.copy()
            rows[i] = dict(rows[i], **change)
            result = t01.check(case, rows)
            self.assertEqual(result["work"], 0)
            self.assertIn(cause, result["detail"])

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_replay(self):
        case = t01.make_case("overlap", 5)
        events = trace(case)
        header = t01.SPEC[t01.SPEC.index("module rv64"):t01.SPEC.index(");")+2]
        lines = []
        for t in events:
            if not any(t[k] for k in ("read", "write", "execute", "commits", "accept")):
                continue
            values = [t["pc"], t["accept"], bool(t["read"]), *(t["read"] or [0]*3),
                      bool(t["write"]), *(t["write"] or [0]*3)]
            widths = [10, 2, 1, 10, 8, 3, 1, 8, 8, 64]
            for kind, shape in (("execute", [10, 8, 64]), ("commits", [10, 5, 64, 1])):
                values.append((1 << len(t[kind]))-1)
                widths.extend([2, *shape, *shape])
                for lane in range(2):
                    values.extend(t[kind][lane] if lane < len(t[kind]) else [0]*len(shape))
            content = ",".join(f"{w}'h{v:x}" for w, v in zip(widths, values, strict=True))
            lines.append(f"{t['cycle']}: out={{{content}}};")
        body = f"""
          reg [{sum(widths)-1}:0] out;
          assign {{pc,accept,read_valid,read_pc,read_addr,read_id,write_valid,write_addr,
            write_mask,write_data,execute,ex_pc0,ex_addr0,ex_data0,ex_pc1,ex_addr1,ex_data1,
            retire,pc0,rd0,value0,trap0,pc1,rd1,value1,trap1}}=out;
          integer n;
          always @(posedge clk) if(rst) n<=1; else n<=n+1;
          always @* case(n)
            {" ".join(lines)}
            default: out=0;
          endcase
        endmodule
        """
        with TemporaryDirectory() as d:
            Path(d, "tb.sv").write_text(header+body+t01.drive(case))
            subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", "sim", "tb.sv"],
                           cwd=d, timeout=20, check=True)
            out = subprocess.check_output(["vvp", "sim"], cwd=d, timeout=20, text=True)
        self.assertEqual(t01.observe(out), events)
