import shutil
import unittest

from intuiarch.contracts import t02
if __package__:
    from .t02_04_driver import Trace, bridge
else:
    from t02_04_driver import Trace, bridge


def schedule(case, reverse=False, serialize=False):
    trace = Trace(case)
    pc, mask = [0]*8, [255]*8
    regs = [bytearray(8) for _ in pc]
    slots = {}
    saved = [[] for _ in pc]

    def advance(w):
        p, r = pc[w], regs[w]
        insn = case["rom"][256*w+p]
        op, arg, g = insn & 15, (insn >> 4) & 255, insn >> 12
        slot = (w//4)*2 + g%2

        def emit(bits, read=None):
            trace.step(read, int.from_bytes(r, "little") << 19 | bits << 11 | p << 3 | w)

        if op == 6:
            slots[slot] = case["mem"][arg].to_bytes(8, "little")
            emit(255, (slot, arg))
            if serialize:
                trace.drain()
        elif op == 9:
            for i in range(8):
                r[i] ^= slots[slot][(i*arg+w%4) & 7]
                emit(1 << i)
        else:
            if op in (0, 1, 12):
                for i in range(8):
                    if mask[w] >> i & 1:
                        r[i] = ((r[i]+arg)%256 if op == 0 else r[i] ^ arg if op == 1 else (r[i]*arg)%256)
            elif op == 2:
                saved[w].append(mask[w])
                mask[w] &= sum((int(bool(x & arg)) << i) for i, x in enumerate(r))
            elif op == 3:
                mask[w] ^= saved[w][-1]
            elif op == 4:
                mask[w] = saved[w].pop()
            elif op == 5:
                r[:] = [r[i ^ (arg & 7)] if mask[w] >> i & 1 else r[i] for i in range(8)]
            elif op == 7:
                trace.drain()
            emit(mask[w])
        pc[w] += 1

    order = [4, 7, 6, 5, 0, 3, 2, 1] if reverse else list(range(8))
    for w in order:
        advance(w)
    for stop in [7, 8]*12 + [10]:
        for w in order:
            while case["rom"][256*w+pc[w]] & 15 != stop:
                advance(w)
            advance(w)
    return trace.finish()


class SIMT(unittest.TestCase):
    def test_schedules(self):
        for family in t02.FAMILIES:
            case = t02.make_case(family, 55)
            self.assertEqual(case, t02.make_case(family, 55))
            for reverse in (False, True):
                result = t02.check(case, schedule(case, reverse))
                self.assertEqual(result["status"], "PASS", result)
                self.assertEqual(result["work"], 2)
                self.assertEqual(result["writes"], 96)
                self.assertEqual(result["barriers"], 48)
            self.assertEqual(t02.check(case, schedule(case, serialize=True))["status"], "MECHANISM_FAIL")

    def test_controls(self):
        case = t02.make_case("banks", 0)
        trace = schedule(case)
        for op, corrupt, reason in [(2, 1 << 11, "mask"), (1, 1 << 19, "value"),
                                     (9, 1 << 15, "bank")]:
            failed = trace.copy()
            i = next(i for i, t in enumerate(trace) if t.event is not None and
                     case["rom"][256*(t.event & 7)+(t.event >> 3 & 255)] & 15 == op)
            failed[i] = failed[i]._replace(event=trace[i].event ^ corrupt)
            self.assertIn(reason, t02.check(case, failed)["detail"])

    @unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")
    def test_bridge(self):
        case = t02.make_case("straggler", 9)
        events = schedule(case)
        self.assertEqual(events, bridge(t02, case, events))
