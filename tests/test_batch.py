"""Batch storage used by Model."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from intuiarch.batch import exclusive, persist
from intuiarch.protocol import ProtocolError


class Batch(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))

    def test_persist_and_verify(self):
        path = self.base / "record.json"
        with self.assertRaises(ProtocolError):
            persist(path, b"{}", verify=True)
        self.assertFalse(path.exists())
        persist(path, b"{}")
        for verify in (False, True):
            persist(path, b"{}", verify)
            with self.assertRaises(ProtocolError):
                persist(path, b"[]", verify)
        self.assertEqual(path.read_bytes(), b"{}")

    def test_exclusive_lock_released_after_error(self):
        with self.assertRaises(BlockingIOError):
            with exclusive(self.base), exclusive(self.base):
                self.fail("overlapping writers")
        with exclusive(self.base):
            persist(self.base / "record.json", b"{}")

    def test_reject_redirected_outputs(self):
        link = self.base / "output"
        link.symlink_to(self.base)
        with self.assertRaises(ProtocolError):
            with exclusive(link):
                self.fail("linked batch")
        with self.assertRaises(ProtocolError):
            persist(link, b"{}")
