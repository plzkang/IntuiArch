"""Stress profiles must admit legal transactions under the existing peer rules."""
from collections import Counter
from itertools import groupby
import unittest

from intuiarch.model.stress_05_08 import PROFILES, make_case
from intuiarch.contracts import plugin, t05, t06, t08

if __package__:
    from .test_model_t05_08 import ftl, link
    from .t05_driver import schedule
else:
    from test_model_t05_08 import ftl, link
    from t05_driver import schedule


SEEDS = (0, 1, 23, 2**63+3)


def hbm_schedule(run, fifo=False):
    """Wait for all offers then rotate tenants among independent ready requests."""
    pending = run["requests"].copy()
    order = []
    cursor = 0
    while pending:
        eligible = []
        for i, r in enumerate(pending):
            if not any(r["fence"] or p["fence"] or r["addr"] == p["addr"] for p in pending[:i]):
                eligible.append(r)
        pick = pending[0] if fifo else min(eligible, key=lambda r: ((r["tenant"]-cursor)%4, r["id"]))
        cursor = (pick["tenant"]+1)%4
        order.append(pick)
        pending.remove(pick)
    return schedule(dict(run, requests=order), delay=run["requests"][-1]["arrival"]+1)


def longest(bits):
    return max((sum(1 for _ in group) for flag, group in groupby(bits) if flag), default=0)


class StressProfiles(unittest.TestCase):
    def test_replay_and_interface(self):
        for task, profiles in PROFILES.items():
            p = plugin(task)
            self.assertEqual({name.startswith("random_") for name in profiles}, {False, True})
            for name, family in profiles.items():
                with self.subTest(task=task, profile=name):
                    case = make_case(task, name, 13)
                    self.assertEqual(case, make_case(task, name, 13))
                    self.assertEqual(case["family"], family)
                    self.assertEqual(case["seed"], 13)
                    self.assertEqual(case.keys(), p.make_case(family, 13).keys())
                    self.assertIn("module tb;", p.drive(case))
        for task, name in (("T00", "tenant_burst"), ("T06", "random_tenants")):
            with self.assertRaises(ValueError):
                make_case(task, name, 0)

    def test_hbm(self):
        structures, barriers = set(), set()
        for seed in SEEDS:
            for profile in PROFILES["T05"]:
                case = make_case("T05", profile, seed)
                base = t05.make_case(case["family"], seed)
                for r, original in zip(case["runs"], base["runs"], strict=True):
                    self.assertEqual(r["credit"], original["credit"])
                    requests = r["requests"]
                    tenants = [q["tenant"] for q in requests]
                    fences = [q["id"] for q in requests if q["fence"]]
                    self.assertEqual(Counter(tenants), {i: 16 for i in range(4)})
                    for new, old in zip(requests, original["requests"], strict=True):
                        self.assertEqual(dict(new, tenant=old["tenant"], fence=old["fence"]), old)
                    if profile == "tenant_burst":
                        self.assertEqual(tenants[:13], [0]*12+[1])
                        self.assertEqual(fences, [17, 40])
                        fifo = hbm_schedule(r, fifo=True)
                        self.assertEqual(t05.pins.check(r, fifo)["status"], "PASS")
                        self.assertIn("tenant 1 bypassed 12 times", t05._service(r, fifo)["detail"])
                    else:
                        self.assertEqual(len(set(tenants[:8])), 1)
                        self.assertEqual(len(fences), 2)
                        self.assertTrue(10 <= fences[0] <= 29 and 32 <= fences[1] <= 58)
                result = t05.check(case, [hbm_schedule(r) for r in case["runs"]])
                self.assertEqual(result["status"], "PASS", (profile, seed, result))
                for report in [result, result["latency_pass"]]:
                    self.assertLessEqual(max(report["max_bypass"]), 3)
                    self.assertGreaterEqual(report["productive_banks"], 2)
                if profile == "random_tenants":
                    structures.add(tuple(tenants))
                    barriers.add(tuple(fences))
        self.assertEqual(len(structures), len(SEEDS))
        self.assertGreater(len(barriers), 1)

    def test_flash(self):
        layouts = set()
        for seed in SEEDS:
            for profile in PROFILES["T06"]:
                case = make_case("T06", profile, seed)
                base = t06.make_case(case["family"], seed)
                self.assertEqual(case["groups"], base["groups"])
                signature = []
                for die in range(4):
                    part = slice(die*2048, (die+1)*2048)
                    data = case["image"][part]
                    self.assertEqual(Counter(data), Counter(base["image"][part]))
                    blocks = [data[i:i+32] for i in range(0, 2048, 32)]
                    holes = [i for i, b in enumerate(blocks) if not any(b)]
                    live = [sum(t06.nand._version(w) == 2 for w in b) for b in blocks]
                    self.assertEqual(len(holes), 2)
                    self.assertIn(holes[1]-holes[0], range(2, 63))
                    self.assertEqual(sum(live), 256)
                    self.assertEqual(data.count(0), 64)
                    self.assertTrue(all(2 <= n <= 7 for i, n in enumerate(live) if i not in holes))
                    signature.append(tuple(live))
                    if profile == "split_spares":
                        self.assertEqual(holes, [10, 63])
                if profile == "split_spares":
                    # A fixed factory layout would treat block 62 as free.
                    bad = [(2, 62*32, case["image"][62*32], 0, 0, 0, 0, 0)]
                    self.assertIn("nonblank", t06.check(case, bad)["detail"])
                else:
                    layouts.add(tuple(signature))
                report = t06.check(case, ftl(case, reverse=bool(seed%2)))
                self.assertEqual(report["status"], "PASS", (profile, seed, report))
                self.assertGreater(report["live_reclaims"], 0)
                self.assertGreaterEqual(min(report["free"]), 64)
                self.assertLessEqual(report["write_amplification"], 2)
                if profile == "random_layout":
                    self.assertEqual(set(report["cuts"]), {"prepare", "commit", "relocation", "erase"})
        self.assertEqual(len(layouts), len(SEEDS))

    def test_link(self):
        losses, stalls = set(), set()
        for seed in SEEDS:
            for profile in PROFILES["T08"]:
                case = make_case("T08", profile, seed)
                active = [x for x in case["controls"] if x != 4]
                self.assertEqual(active[:32], [0]*32)
                self.assertLessEqual(longest(x == 4 for x in case["controls"]), 12)
                self.assertLessEqual(longest(case["loss"]), 10)
                for bit in (1, 2):
                    n = longest(not x & bit for x in active[32:])
                    self.assertEqual(n, 6 if profile == "random_replay" else 0)
                for key in ("tx", "rx"):
                    self.assertEqual(len(case[key]), 544)
                    for n, w in enumerate(case[key]):
                        self.assertEqual(w, t08.codec._frame(n, w >> 8 & 1023))
                events = link(case)
                report = t08.check(case, events)
                self.assertEqual(report["status"], "PASS", (profile, seed, report))
                self.assertEqual(report["retries"], sum(case["loss"]))
                self.assertEqual(report["work"], 1088)
                # Verify acceptance from the actual wire word and the
                # nine-bit sequence alone, without looking up expected data.
                next_number = 0
                for e in events:
                    if e[11]:
                        word = e[12]
                        wanted = t08.codec._frame(next_number, word >> 8 & 1023)
                        self.assertEqual(e[3], word == wanted)
                        next_number += e[3]
                self.assertEqual(next_number, 544)
                if profile == "paired_bit":
                    bad, good = case["wire"][:2]
                    self.assertEqual(good^bad, 0x300)
                    self.assertEqual(bad.bit_count()%2, 0)
                    self.assertEqual([e[3] for e in events[:2]], [0, 1])
                    events[0] = (*events[0][:3], 1, *events[0][4:])
                    self.assertIn("CRC", t08.check(case, events)["detail"])
                else:
                    losses.add(tuple(case["loss"]))
                    stalls.add(tuple(case["controls"]))
                    # Check actual receive events across epoch changes and wrap.
                    offered = [(e[12], e[3]) for e in events if e[11]]
                    self.assertEqual([w for w, ack in offered if ack], case["rx"])
                    for n in (255, 256, 511, 512):
                        i = offered.index((case["rx"][n], 1), n)
                        group = offered[i-3:i+1]
                        self.assertEqual([ack for _, ack in group], [0, 0, 0, 1])
                        self.assertEqual(group[0][0], case["rx"][n-1])
                        self.assertEqual((group[1][0]^group[3][0]) >> 18, 256)
                        self.assertEqual((group[2][0]^group[3][0]).bit_count(), 2)
        self.assertEqual(len(losses), len(SEEDS))
        self.assertEqual(len(stalls), len(SEEDS))
