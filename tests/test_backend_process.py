"""Check a real subprocess against the tail of the physical route budget."""
from pathlib import Path
import shutil
import tempfile
import unittest

from intuiarch.model import deadline, hardware
from intuiarch.protocol import decode


@unittest.skipUnless(shutil.which("prlimit") and shutil.which("sleep"), "Linux worker utilities")
class BackendProcess(unittest.TestCase):
    def test_exhausted_worker_is_killed_and_cannot_resume(self):
        # Charge all but the last half second to a prior completed workload.
        carried = deadline.LIMIT * 10**9 - 500_000_000
        request = dict(route=2, workload="review")
        with tempfile.TemporaryDirectory() as run, tempfile.TemporaryDirectory() as work:
            folder = Path(run)
            with deadline.backend_clock(folder, request, False, carried_ns=carried) as clock:
                hardware.run(Path(work), ["sleep", "10"], 20, {}, "sleep.log")
                self.fail("the external tool ran beyond its allowance")
            self.assertTrue(clock.timed_out)
            timer = decode((folder/"backend-clock.json").read_bytes())
            self.assertGreaterEqual(timer["elapsed_ns"], deadline.LIMIT * 10**9)
            self.assertTrue(timer["timeout_raised"])
            self.assertTrue((Path(work)/"sleep.log").is_file())
            with deadline.backend_clock(folder, request, True, carried_ns=carried) as replay:
                self.assertTrue(replay.timed_out)
                deadline.remaining(1)
                self.fail("a timed-out route was allowed to resume")
