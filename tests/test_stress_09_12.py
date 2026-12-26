"""Input invariants and software event witnesses, independent of entrant designs."""
from itertools import combinations
import unittest

from intuiarch.contracts import _stream
from intuiarch.model.stress_09_12 import PROFILES, make_case
from intuiarch.contracts import plugin, t09, t10, t11


def video_events(case, expected):
    events = []
    sent = delivered = 0
    lead = 16*case["width"]
    while delivered < len(expected):
        take = sent < len(expected) and sent-delivered < lead
        pixel = expected[delivered] if sent >= lead else None
        if pixel is not None and t09.ready(case,len(events),delivered):
            delivered += 1
        sent += take
        events.append((int(take),pixel))
    return events + [(0,None)]*4


def mimo_events(case, words):
    events = [(1,None)]*len(case["words"])
    for word in words:
        while not _stream.ready(len(events),case["family"]=="mixed"):
            events.append((0,word))
        events.append((0,word))
    return events + [(0,None)]*4


def radar_events(case, frames):
    events = []
    for points in frames:
        start = len(events)
        events.extend([(None,None)]*4096)
        events.extend((p&4095,None) for p in points if p)
        events.extend([(None,None)]*3)
        for p in points:
            while not t11.radar._ready(len(events)-start,case["family"]=="calibration"):
                events.append((None,p))
            events.append((None,p))
    return events + [(None,None)]*4


def ungray(value):
    return value ^ (value>>1) ^ (value>>2) ^ (value>>3)


class StressInputs(unittest.TestCase):
    def test_profile_contract_and_reproducibility(self):
        for task,names in PROFILES.items():
            p = plugin(task)
            for name,family in names.items():
                with self.subTest(task=task,profile=name):
                    self.assertIn(family,p.FAMILIES)
                    case = make_case(task,name,3)
                    self.assertEqual(case["family"],family)
                    self.assertEqual(case,make_case(task,name,3))
                    driver = p.drive(case)
                    self.assertIn("module tb",driver)
                    changed = driver != p.drive(make_case(task,name,7))
                    self.assertEqual(changed,name.startswith("random_"))
        with self.assertRaises(ValueError):
            make_case("T10","cutoff_ties",0)

    def check_video(self, case):
        w = case["width"]
        self.assertEqual([(width,height) for _,_,width,height in t09._planes(case)],
                         [(w,128),(w//2,64),(w//2,64),(16,128),(8,64),(8,64)])
        expected = t09.reference(case)
        self.assertEqual(len(expected),192*(w+16))
        events = video_events(case,expected)
        result = t09.check(case,events)
        self.assertEqual(result["status"],"PASS",result)
        self.assertEqual(result["work"],128*(case["width"]+16))
        return expected,events

    def test_stripe_first_high_pixel_and_bypass(self):
        case = make_case("T09","stripe_extreme",0)
        planes = list(t09._pixels(case))
        self.assertEqual([set(p[4]) for p in planes],[{1},{2},{3},{2},{3},{0}])
        expected,events = self.check_video(case)
        index = 56*64
        self.assertEqual(planes[0][3][index],1023)
        self.assertEqual(expected[index],1023)
        self.assertLess(expected[index-64],28)
        events[-5] = (0,events[-5][1]^1)
        self.assertEqual(t09.check(case,events)["status"],"BEHAVIOR_FAIL")

    def test_random_stripe_extremes(self):
        widths, hits = set(), set()
        for seed in range(8):
            case = make_case("T09","random_stripe_edges",seed)
            found = set()
            for i,(w,h,sub,raw,_,_) in enumerate(t09._pixels(case)):
                for edge in (56,120):
                    for y in range((edge>>sub)-2,(edge>>sub)+2):
                        for x in (0,1,w//2,w-2,w-1):
                            if raw[y*w+x] == (1023 if i>=3 else 0):
                                found.add((i,x,y))
            self.assertTrue(found)
            hits.add(frozenset(found))
            if case["width"] not in widths:
                self.check_video(case)
                widths.add(case["width"])
        self.assertEqual(widths,{24,32,64})
        self.assertGreater(len(hits),1)

    def check_mimo(self, case):
        words = t10.antenna_reference(case)
        events = mimo_events(case,words)
        result = t10.check(case,events)
        self.assertEqual(result["status"],"PASS",result)
        self.assertEqual(result["work"],sum(v["bits"] for v in result["decisions"].values()))
        return words,events

    def test_zero_and_half_away_from_zero(self):
        case = make_case("T10","rounding_ties",0)
        words,events = self.check_mimo(case)
        # The all-zero channel at N=4 gives [32,-96,0] on each 64-QAM axis.
        self.assertEqual(words[0].to_bytes(6,"little"),bytes([32,160,0]*2))
        # Context 2 has a unit diagonal. At N=15 the Q3 tie rounds to +/-1,
        # so the sign metric is +/-round(32/60), not zero.
        self.assertEqual(words[16].to_bytes(6,"little"),bytes([8,231,255,8,231,1]))
        self.assertEqual(words[17].to_bytes(6,"little"),bytes([8,231,1,8,231,255]))
        events[len(case["words"])] = (0,words[0]^1)
        self.assertEqual(t10.check(case,events)["status"],"BEHAVIOR_FAIL")

    def test_random_column_locations_and_observation_conservation(self):
        profiles = set()
        for seed in (0,1,2):
            case = make_case("T10","random_correlation",seed)
            self.check_mimo(case)
            words = case["words"]
            self.assertEqual(len(words),768)
            for epoch in range(2):
                for c in range(4):
                    start = 384*epoch+c
                    h = [[t10._complex(w>>(16*j),1) for j in range(8)]
                         for w in words[start:start+128:4]]
                    # Recover the planted pairs and exception rows from the wire.
                    links = []
                    for i,j in combinations(range(8),2):
                        for q in (1,1j,-1,-1j):
                            bad = tuple(r for r,row in enumerate(h) if q*row[i]!=row[j])
                            if len(bad)<=4:
                                self.assertGreater(len(bad),0)
                                links.append((i,j,q,bad))
                    self.assertEqual(len(links),2)
                    profiles.add(tuple(links))
                    for group in range(2):
                        pos = start+128*(group+1)
                        bound = 15 if (c+epoch)%2 else 7
                        base = ((2*epoch+group)*4+c)*8
                        tx = [complex(2*ungray(a)-bound,2*ungray(b)-bound)
                              for a,b in case["labels"][base:base+8]]
                        for w,row in zip(words[pos:pos+128:4],h,strict=True):
                            self.assertEqual((w>>131)&1,(c+epoch)%2)
                            y = t10._complex(w,2)
                            delta = y-sum(a*b for a,b in zip(row,tx,strict=True))
                            self.assertLessEqual(max(abs(delta.real),abs(delta.imag)),3)
        self.assertGreater(len(profiles),8)

    def check_radar(self, case):
        frames = [t11.audit(f)[0] for f in case["frames"]]
        events = radar_events(case,frames)
        result = t11.check(case,events)
        self.assertEqual(result["status"],"PASS",result)
        return frames,events,result["coverage"]

    def test_wrap_top_k_and_beam_ties(self):
        case = make_case("T11","cutoff_ties",0)
        frames,events,coverage = self.check_radar(case)
        for i,points in enumerate(frames):
            self.assertEqual(coverage[i]["candidates"],65)
            self.assertEqual(coverage[i]["retained"],64)
            self.assertEqual(points[0],4095 | ((128**2)<<12))
            tied = [32*r+d for r in range(0,128,4) for d in (0,16)]
            self.assertEqual(points[1:],[c | ((64+i)**2<<12) for c in tied[:63]])
        n = next(i for i,(_,p) in enumerate(events) if p is not None)
        events[n] = (None,events[n][1]^(1<<32))
        self.assertEqual(t11.check(case,events)["status"],"BEHAVIOR_FAIL")

    def test_random_aperture_and_exact_candidate_counts(self):
        populations, positions = set(), set()
        for seed in range(4):
            case = make_case("T11","random_aperture",seed)
            _,_,coverage = self.check_radar(case)
            for frame,stats in zip(case["frames"],coverage,strict=True):
                indices = tuple(i for i,w in enumerate(frame["cube"]) if w)
                self.assertIn(len(indices),(63,64,65,96))
                self.assertEqual(stats["candidates"],len(indices))
                self.assertEqual(stats["retained"],min(64,len(indices)))
                self.assertTrue(all(frame["cube"][i]&255 and frame["cube"][i]&65280
                                    for i in indices))
                populations.add(len(indices))
                positions.add(indices)
        self.assertGreater(len(populations),1)
        self.assertEqual(len(positions),8)
