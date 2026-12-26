"""Independent protocol controls. Pin playback exercises the SV peers, not a DUT solution."""
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from intuiarch.contracts import t05, t06, t08
from intuiarch.interface import ports
if __package__:
    from .t05_driver import schedule, IDLE, ACT, PRE, WR
else:
    from t05_driver import schedule, IDLE, ACT, PRE, WR

icarus = unittest.skipUnless(shutil.which("iverilog") and shutil.which("vvp"), "needs Icarus")


def playback(plugin, case, names, rows):
    """Play pins through the real SV peer and parse its responses independently."""
    widths = ports(plugin)
    fields = [(k, widths[k][1]) for k in names.split()]
    assert set(names.split()) == {k for k, v in widths.items() if v[0] == "output"}
    size = sum(w for k, w in fields)
    words = []
    for row in rows:
        x = 0
        for (_, bits), value in zip(fields, row, strict=True):
            assert 0 <= value < 2**bits
            x = x << bits | value
        words.append(f"{x:0{(size+3)//4}x}")
    header = plugin.SPEC[plugin.SPEC.index("module "+plugin.TOP+"("):plugin.SPEC.index(");")+2]
    rtl = header + f"""
      integer c=-3;
      reg [{size-1}:0] pins[0:{len(words)-1}];
      initial $readmemh("pins.hex",pins);
      always @(posedge clk) c<=c+1;
      assign {{{','.join(names.split())}}}=c>=0 && c<{len(words)}?pins[c]:0;
    endmodule
""" + plugin.drive(case)
    with TemporaryDirectory() as d:
        Path(d, "pins.hex").write_text("\n".join(words) + "\n")
        Path(d, "peer.sv").write_text(rtl)
        subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", "sim", "peer.sv"],
                       cwd=d, check=True, timeout=15)
        run = subprocess.run(["vvp", "sim"], cwd=d, text=True, capture_output=True,
                             check=True, timeout=15)
    return plugin.observe(run.stdout)


def hbm(case, **opts):
    wait = 240 if case["family"] in ("conflicts", "refresh") else 0
    return [schedule(run, delay=wait, **opts) for run in case["runs"]]


class HBM(unittest.TestCase):
    def test_scheduling_and_service(self):
        for family in t05.FAMILIES:
            case = t05.make_case(family, 9)
            for reorder in (False, True):
                events = hbm(case, reorder=reorder)
                report = t05.check(case, events)
                self.assertEqual(report["status"], "PASS", report)
                self.assertEqual(report["work"], 2048)
                self.assertEqual(report["latency_pass"]["work"], 2048)
                self.assertEqual(t05.account_work(events), report["work"])
                self.assertEqual(t05.activity_window(events), (0, report["cycles"]))
                self.assertEqual(len(report["latency_pass"]["p99"]), 4)
        case = t05.make_case("stream", 9)
        events = hbm(case)
        delayed = [schedule(run, delay=80) for run in case["runs"]]
        slow = t05.check(case, delayed)
        self.assertEqual(slow["status"], "PASS")
        self.assertGreater(slow["cycles"], t05.check(case, events)["cycles"])
        # Two simultaneously open but unused banks cannot meet the parallelism condition.
        dummy = schedule(case["runs"][0], delay=80, overlap=False)
        dummy[23], dummy[25] = (ACT, 0, 0, 0), (ACT, 256, 0, 0)
        dummy[27], dummy[29] = (PRE, 0, 0, 0), (PRE, 256, 0, 0)
        failure = t05.check(case, [dummy, events[1]])
        self.assertIn("productive", failure["detail"])
        early = events[1].copy()
        k = next(i for i, x in enumerate(early) if x[0] == ACT)
        early[k+1] = PRE, early[k][1], 0, 0
        self.assertIn("early PRE", t05.check(case, [events[0], early])["detail"])
        # No protocol violation: move all tenant 1 requests to the end of the first
        # fence-delimited group while respecting address dependencies.
        req = case["runs"][0]["requests"]
        starve = sorted(req[:17], key=lambda r: r["tenant"] == 1) + req[17:]
        biased = schedule(dict(case["runs"][0], requests=starve), delay=80)
        self.assertIn("tenant 1 bypassed", t05.check(case, [biased, events[1]])["detail"])

    def test_hbm_payload_lanes(self):
        self.assertEqual(t05.DATA_BITS, 256)
        for group in ("req_data", "cmd_data"):
            self.assertEqual(ports(t05)[group][1], 256)
        case = t05.make_case("conflicts", 971)
        for phase in range(2):
            for bit in (0, 63, 64, 127, 128, 191, 192, 255):
                with self.subTest(phase=phase, bit=bit):
                    events = hbm(case, reorder=True)
                    trace = events[phase]
                    k = next(i for i, e in enumerate(trace) if e[0] == WR)
                    trace[k] = (*trace[k][:3], trace[k][3] ^ (1 << bit))
                    self.assertNotEqual(t05.check(case, events)["status"], "PASS")

    @icarus
    def test_hbm_icarus(self):
        case = t05.make_case("conflicts", 971)
        first, second = hbm(case, reorder=True)
        rows = [(cmd, addr, tag, data if cmd == WR else 0)
                for cmd, addr, tag, data in first + [IDLE]*3 + second]
        events = playback(t05, case, "cmd cmd_addr cmd_id cmd_data", rows)
        report = t05.check(case, events)
        self.assertEqual(report["status"], "PASS", report)


def ftl(case, reverse=False, serial=False):
    """Scan physical storage, stage changes on distinct dies, commit, then acknowledge."""
    mem = case["image"].copy()
    log, cuts = [], set()
    response = None
    idle = (0,)*8
    ready = [0]*4

    class PowerLoss(Exception):
        pass

    def tick(cmd=0, addr=0, page=0, tag=None, result=0, fault=None):
        nonlocal response
        die = addr >> 11
        if cmd:
            while ready[die] > len(log) or serial and max(ready) > len(log):
                tick()
        if tag is not None:
            while max(ready) > len(log) or len(log) % 7 == 0:
                tick()
        log.append((cmd, addr, page, int(response is not None), response or 0,
                    int(tag is not None), tag or 0, result))
        response = None
        if cmd == 1:
            response = mem[addr]
        elif cmd == 2:
            mem[addr] = page & ((1 << 63)-1)
            ready[die] = len(log)+2
        elif cmd == 4:
            mem[addr] |= 1 << 63
            ready[die] = len(log)+1
        elif cmd == 3:
            mem[addr:addr+32] = [0]*32
            ready[die] = len(log)+5
        if case["family"] == "reboot" and fault and fault not in cuts:
            cuts.add(fault)
            log.append(None)
            ready[:] = [0]*4
            raise PowerLoss

    def scan():
        mapping = {}
        for a, w in enumerate(mem):
            tick(1, a)
            lpn = w >> 50 & 1023
            if w >> 63 and (lpn not in mapping or
                            (w >> 32 & 262143) > (mem[mapping[lpn]] >> 32 & 262143)):
                mapping[lpn] = a
        tick()
        return mapping

    mapping = scan()
    for group in case["groups"]:
        todo = dict(enumerate(group))
        while todo:
            try:
                blanks = []
                for die in range(4):
                    start = die*2048
                    space = range(start, start+2048)
                    free = [a for a in space if not mem[a]]
                    if len(free) < 68:
                        active = set(mapping.values())
                        blocks = range(start, start+2048, 32)
                        victim = max(blocks, key=lambda b: sum(bool(mem[a]) and a not in active
                                                               for a in range(b, b+32)))
                        free = [a for a in free if not victim <= a < victim+32]
                        for a in range(victim, victim+32):
                            if a in active:
                                target = free.pop(0 if reverse else -1)
                                tick(1, a)
                                tick(2, target, mem[a])
                                tick(4, target, fault="relocation")
                                mapping[mem[a] >> 50 & 1023] = target
                        tick(3, victim, fault="erase")
                        free.extend(range(victim, victim+32))
                    blanks.append(free)
                order = sorted(todo, reverse=reverse)
                updates = []
                for i in order:
                    op, lpn, hint, gen, data = todo[i]
                    if op in (1, 2):
                        word = ((2 + int(op == 2)) << 62 | hint << 60 |
                                lpn << 50 | gen << 32 | data)
                        if mem[mapping[lpn]] == word:
                            tick(1, mapping[lpn])
                        else:
                            target = blanks[hint].pop(0 if reverse else -1)
                            tick(2, target, word, fault="prepare" if gen >= 40 else None)
                            updates.append((lpn, target, gen))
                for lpn, target, gen in updates:
                    tick(4, target, fault="commit" if gen >= 80 else None)
                    mapping[lpn] = target
                for i in order:
                    op, lpn, _, _, _ = todo.pop(i)
                    if op == 0:
                        tick(1, mapping[lpn])
                    tick(tag=i, result=mem[mapping[lpn]] & 0xffffffff if op == 0 else 0)
            except PowerLoss:
                mapping = scan()
    return log + [idle]*4


class Flash(unittest.TestCase):
    def test_ftl_gc_and_recovery(self):
        for family in t06.FAMILIES:
            case = t06.make_case(family, 17)
            for reverse in (False, True):
                report = t06.check(case, ftl(case, reverse))
                self.assertEqual(report["status"], "PASS", (family, report))
                self.assertEqual(len(report["cuts"]), 4 if family == "reboot" else 0)
                self.assertGreater(report["live_reclaims"], 0)
                self.assertGreaterEqual(min(report["free"]), 64)
        case = t06.make_case("hot_cold", 102)
        self.assertEqual(t06.check(case, ftl(case, serial=True))["status"], "MECHANISM_FAIL")

    def test_ftl_illegal_transitions(self):
        case = t06.make_case("reboot", 311)
        for cmd, msg in [(3, "only durable"), (4, "without current")]:
            self.assertIn(msg, t06.check(case, [(cmd,)+(0,)*7])["detail"])
        events = ftl(case)
        k = next(i for i, e in enumerate(events) if e and e[0] == 2 and e[2] >> 32 & 262143 >= 40)
        self.assertIsNone(events[k+1])
        bad = events[:k+2]+[(4, events[k][1])+(0,)*6]
        self.assertIn("without current", t06.check(case, bad)["detail"])
        k = next(i for i, e in enumerate(events) if e and e[5] and e[-1])
        events[k] = (*events[k][:-1], events[k][-1]^1)
        self.assertIn("read", t06.check(case, events)["detail"])

    @icarus
    def test_flash_icarus(self):
        case = t06.make_case("reboot", 5)
        expected = ftl(case, reverse=True)
        rows = [(*e[:3], *e[5:]) if e else (0,)*6 for e in expected]
        events = playback(t06, case, "cmd addr page complete tag result", rows)
        self.assertEqual(events, expected)
        report = t06.check(case, events)
        self.assertEqual(report["status"], "PASS", report)


def link(case, alternate=False, stale_release=False):
    tx = case["tx"]
    log = []
    queued = first = t = rxpos = rxn = due_credit = 0
    credits = 32
    window, fifo = {}, []
    responses = {}
    quiet = (0,)*13
    for control in case["controls"]:
        if control == 4:
            log.append(quiet)
            continue
        if credits == 32 and first == len(tx) and not window and rxn == len(tx) and not fifo:
            return log + [quiet[:6]+(1,)+quiet[7:]] + [quiet]*4
        ready = int(queued-min(window, default=queued) < 32)
        space = 32-len(fifo)
        grant = int(bool(control & 2))
        retry = [i for i, stamp in window.items() if stamp is not None and t-stamp >= 8]
        sent = None
        if grant:
            if retry:
                sent = (max if alternate else min)(retry)
            elif credits and first < queued:
                sent = first
                first += 1
                credits -= 1
        if sent is not None:
            lost = window[sent] is None and case["loss"][sent]
            window[sent] = t
            if not lost or case["stale"]:
                responses[t+(5 if t % 2 == 0 else 1)] = sent, lost
        ret = due_credit if t % 48 == 32 else 0
        credits += ret
        due_credit -= ret
        av = int(t in responses)
        ack = 0
        if av:
            seq, stale = responses.pop(t)
            ack = (seq % 512) ^ (256 if stale else 0)
            if not stale or stale_release:
                window.pop(seq)
                due_credit += int(not stale)
        if ready and queued < len(tx):
            window[queued] = None
            queued += 1
        out = int(bool(fifo and control & 1 and (not alternate or t % 7)))
        delivered = fifo.pop(0) if out else 0
        rv = int(bool(space and rxpos < len(case["wire"])))
        rx = case["wire"][rxpos] if rv else 0
        rxpos += rv
        good = int(bool(rv and rx == case["rx"][rxn]))
        if good:
            fifo.append(rx >> 8 & 1023)
            rxn += 1
        log.append((ready, int(sent is not None), tx[sent] if sent is not None else 0,
                    good, out, delivered, 0, space, av, ack, ret, rv, rx))
        t += 1
    return log


class Link(unittest.TestCase):
    def test_replay_and_flow_control(self):
        for family in t08.FAMILIES:
            case = t08.make_case(family, 123)
            for alternate in (False, True):
                report = t08.check(case, link(case, alternate))
                self.assertEqual(report["status"], "PASS", report)
                self.assertEqual(report["work"], 1088)
                self.assertEqual(report["peak_tx"], 32)
                self.assertGreater(report["reordered_acks"], 0)
                self.assertGreater(report["zero_credit_edges"], 0)
                self.assertEqual(report["retries"], sum(case["loss"]))
                if family == "duplex":
                    self.assertEqual(report["peak_rx"], 32)

    def test_bad_crc_retry_and_credit(self):
        case = t08.make_case("wrap", 1)
        report = t08.check(case, link(case, stale_release=True))
        self.assertNotEqual(report["status"], "PASS")
        rows = link(case)
        i = next(i for i, e in enumerate(rows) if e[1])
        j = next(i for i, e in enumerate(rows) if not e[3] and e[11])
        for idx, field, reason in [(i, 2, "corrupted"), (i, 7, "credit"),
                                   (j, 3, "CRC"), (i, 0, "window")]:
            bad = rows.copy()
            e = list(bad[idx])
            e[field] ^= 1
            bad[idx] = tuple(e)
            self.assertIn(reason, t08.check(case, bad)["detail"])
        n = next(n for n in range(i+1, i+8) if rows[n][1])
        rows[n] = (*rows[n][:2], rows[i][2], *rows[n][3:])
        self.assertIn("early retry", t08.check(case, rows)["detail"])

    @icarus
    def test_link_icarus(self):
        case = t08.make_case("resume", 5)
        expected = link(case, alternate=True)
        events = playback(t08, case, "app_ready tx_valid tx rx_ack out_valid delivered done rx_credit",
                          [e[:8] for e in expected])
        self.assertEqual(events, expected)
        result = t08.check(case, events)
        self.assertEqual(result["status"], "PASS", result)
