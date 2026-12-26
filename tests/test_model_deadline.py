"""No tools or real sleeps are needed to test the persistent backend allowance."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from intuiarch.model import deadline
from intuiarch.model.deadline import BackendTimeout, backend_clock, check, remaining
from intuiarch.protocol import ProtocolError, decode, encode


class Clock:
    wall = 10000
    tick = 0

    def time_ns(self):
        return int(self.wall * 1e9)

    def monotonic_ns(self):
        return int(self.tick * 1e9)

    def advance(self, seconds):
        self.wall += seconds
        self.tick += seconds


class BackendDeadline(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.request = dict(task="T12", route=2, configuration={"driver": "A"})
        self.time = Clock()
        timer = patch.object(deadline, "time", self.time)
        timer.start()
        self.addCleanup(timer.stop)

    def open(self, offline=False):
        return backend_clock(self.folder, self.request, offline)

    def files(self):
        return {p.name: p.read_bytes() for p in self.folder.iterdir()}

    def test_all_stages_share_one_fractional_budget(self):
        self.assertEqual(deadline.LIMIT, 3600)
        check()
        self.assertEqual(remaining(5000), 5000)
        with self.open() as clock:
            self.assertFalse(clock.replay)
            self.assertEqual(remaining(48000), 3600.0)
            self.time.advance(3100)
            self.assertEqual(remaining(250), 250.0)
            self.time.advance(300)
            self.assertEqual(remaining(1200), 200.0)
            self.time.advance(199.875)
            self.assertEqual(remaining(30), 0.125)
            self.time.advance(0.125)
            check()
            self.fail("deadline did not stop subsequent stages")
        self.assertTrue(clock.timed_out)
        self.assertEqual(remaining(4000), 4000)
        saved = self.files()
        for offline in (False, True):
            with self.open(offline) as replay:
                self.assertTrue(replay.replay and replay.timed_out)
                remaining(1)
                self.fail("expired replay could launch a tool")
        self.assertEqual(self.files(), saved)

    def test_resume_charges_elapsed_and_downtime(self):
        with self.assertRaises(KeyboardInterrupt), self.open():
            self.time.advance(600)
            raise KeyboardInterrupt
        start = self.files()
        self.assertEqual(set(start), {"backend-start.json"})
        with self.assertRaises(ProtocolError), self.open(offline=True):
            self.fail("interrupted run is incomplete")
        self.time.advance(500)
        with self.open() as clock:
            self.assertFalse(clock.replay or clock.timed_out)
            self.assertEqual(remaining(5000), 2500)
            self.time.advance(11)
        self.assertFalse(clock.timed_out)
        self.assertEqual(self.files()["backend-start.json"], start["backend-start.json"])
        saved = self.files()
        self.time.advance(8000)
        for offline in (True, False):
            with self.open(offline) as replay:
                self.assertTrue(replay.replay)
                self.assertFalse(replay.timed_out)
                check()
                with self.assertRaisesRegex(ProtocolError, "replay"):
                    remaining(1)
        self.assertEqual(self.files(), saved)

    def test_expired_interruption_and_slow_final_processing(self):
        with self.assertRaisesRegex(RuntimeError, "break"), self.open():
            self.time.advance(10)
            raise RuntimeError("break")
        self.time.advance(3600)
        with self.open() as resumed:
            self.assertTrue(resumed.timed_out)
            self.assertFalse(resumed.replay)
        with self.open(True) as replay:
            self.assertTrue(replay.timed_out)
        other = self.folder/"other"
        other.mkdir()
        with backend_clock(other, self.request, False) as final:
            self.time.advance(3601)
        self.assertTrue(final.timed_out)
        with backend_clock(other, self.request, True) as replay:
            self.assertTrue(replay.timed_out)

    def test_propagation_and_context_cleanup(self):
        with self.assertRaisesRegex(TimeoutError, "short tool"), self.open():
            raise TimeoutError("short tool")
        self.assertEqual(remaining(4001), 4001)
        with self.open() as clock:
            with self.assertRaises(ProtocolError), self.open():
                self.fail("nested clock would restart the budget")
            self.time.advance(1)
            self.time.wall -= 10
            self.assertEqual(remaining(5000), 3599)
            raise BackendTimeout()
        self.assertTrue(clock.timed_out)
        with self.open(True) as replay:
            self.assertTrue(replay.timed_out)

    def test_offline_requires_complete_bound_records(self):
        with self.assertRaises(ProtocolError), self.open(True):
            self.fail("missing records were accepted")
        self.assertFalse(self.files())
        with self.open():
            self.time.advance(1)
        saved = self.files()
        self.request["route"] = 3
        for offline in (False, True):
            with self.assertRaises(ProtocolError), self.open(offline):
                self.fail("different request accepted")
        self.assertEqual(self.files(), saved)
        self.request["route"] = 2
        for name, field in (("backend-start.json", "started_ns"),
                            ("backend-clock.json", "elapsed_ns"),
                            ("backend-clock.json", "timed_out")):
            path = self.folder/name
            row = decode(saved[name])
            row[field] = True if field == "timed_out" else row[field]+1
            path.write_bytes(encode(row))
            with self.assertRaises(ProtocolError), self.open(True):
                self.fail("changed clock accepted")
            path.write_bytes(saved[name])
        (self.folder/"backend-start.json").unlink()
        with self.assertRaises(ProtocolError), self.open():
            self.fail("orphaned completion accepted")
