"""OpenSTA signoff and activity logs can contain several clock path groups."""
from decimal import Decimal
import unittest
from unittest.mock import patch

from intuiarch.model.report_integrity import _sta, verify_reports
from intuiarch.protocol import ProtocolError

if __package__:
    from . import test_report_integrity as archive
else:
    import test_report_integrity as archive


def path(group, kind, value):
    status = "MET" if value >= 0 else "VIOLATED"
    return (f"Path Group: {group}\nPath Type: {kind}\n"
            f"          {value:.6f}   slack ({status})\n")


def grouped(hold, family=False, setup=1.5):
    # The critical groups differ between hold and setup. A negative hold also
    # makes the second group fail, without introducing an electrical failure.
    paths = [
        path("core_clk", "min", hold),
        path("gated clock", "min", hold + .005),
        path("core_clk", "max", setup + .250),
        path("gated clock", "max", setup),
    ]
    head = "CHECK_CONSTRAINTS\nCOVERAGE_OK 1\n"
    if not family:
        head = "SPEF_ANNOTATION unconnected=1 loaded_missing=0 partial=0\n" + head
    tail = f"worst slack max {setup:.6f}\nworst slack min {hold:.6f}\n"
    if family:
        tail += "Annotated 32 pin activities.\n"
    return head + "".join(paths) + tail + "INTUIARCH_STA_DONE\n"


class StaPathGroups(unittest.TestCase):
    def fixture(self, *args, **kwargs):
        # The same fixture seals all changed logs before computing the parent
        # digests. These tests exercise STA semantics, not hash mismatches.
        with patch.object(archive, "sta", grouped):
            return archive.ReportIntegrity.fixture(self, *args, **kwargs)

    def test_group_extrema_and_backward_compatibility(self):
        for family in (False, True):
            for generator in (grouped, archive.sta):
                with self.subTest(family=family, generator=generator.__name__):
                    log = generator(.12, family=family)
                    values, covered, electrical, unused = _sta(log, annotated=32 if family else None)
                    self.assertEqual(values["min"], Decimal(".12"))
                    self.assertEqual(values["max"], Decimal("1.5"))
                    self.assertEqual((covered, electrical, unused), (True, True, None if family else 1))
        verify_reports(*archive.ReportIntegrity.fixture(self))
        verify_reports(*self.fixture())

    def test_each_negative_slack_is_a_path_violation(self):
        log = grouped(-.25)
        self.assertEqual(log.count("(VIOLATED)"), 2)
        self.assertTrue(_sta(log)[2])
        self.assertFalse(_sta(log.replace("INTUIARCH_STA_DONE",
                                          "pin/X 8 13 -5 (VIOLATED)\nINTUIARCH_STA_DONE"))[2])
        # Two bad hold paths remain a hold-only failure. The worst, not the
        # closest one to zero, determines eligibility for the single retry.
        verify_reports(*self.fixture((-.25, .12)))
        verify_reports(*self.fixture((-.250001,)))
        with self.assertRaises(ProtocolError):
            verify_reports(*self.fixture((-.250001, .12)))

    def test_incomplete_duplicate_or_contradictory_paths(self):
        original = grouped(.12)
        extra = path("gated clock", "min", .125)
        cases = {
            "wrong hold summary": original.replace("worst slack min 0.120000", "worst slack min 0.125000"),
            "wrong setup summary": original.replace("worst slack max 1.500000", "worst slack max 1.750000"),
            "duplicate summary": original.replace("worst slack max", "worst slack min 0.120000\nworst slack max"),
            "duplicate path": original.replace(extra, extra + extra),
            "missing companion": original.replace(extra, ""),
            "different group sets": original.replace(extra, path("other_clk", "min", .125)),
            "missing label": original.replace("Path Group: core_clk\n", "", 1),
            "empty label": original.replace("Path Group: core_clk", "Path Group: ", 1),
            "orphan group": original.replace(extra, extra + "Path Group: spare\n"),
            "missing slack": original.replace("0.125000   slack (MET)", ""),
            "false violation": original.replace("0.125000   slack (MET)", "0.125000   slack (VIOLATED)"),
            "anonymous duplicate": archive.sta(.12).replace("Path Type: max", "Path Type: min"),
        }
        for label, text in cases.items():
            with self.subTest(case=label), self.assertRaises(ProtocolError):
                _sta(text)

    def test_electrical_failure_cannot_pass_or_trigger_hold_repair(self):
        def violate(files):
            files["timing.rpt"] = files["timing.rpt"].replace(
                "INTUIARCH_STA_DONE", "pin/X 8 13 -5 (VIOLATED)\nINTUIARCH_STA_DONE")

        for holds, stage in (((.12,), "base"), ((-.10, .12), "base"), ((-.10, .12), "hold")):
            with self.subTest(holds=holds, stage=stage), self.assertRaises(ProtocolError):
                verify_reports(*self.fixture(holds, stage=stage, edit=violate))

    def test_activity_logs_must_agree_even_on_noncritical_paths(self):
        def check(log):
            verify_reports(*self.fixture(probe=archive.FAMILIES[-1], family_log=log))

        original = grouped(.12, family=True)
        a = path("core_clk", "min", .12)
        b = path("gated clock", "min", .125)
        check(original.replace(a + b, b + a))
        for change in (
            original.replace(b, path("gated clock", "min", .15)),
            original.replace("1.750000   slack", "1.790000   slack"),
            original.replace("gated clock", "another group"),
            original.replace(a + b, path("core_clk", "min", .125) + path("gated clock", "min", .12)),
            original.replace("INTUIARCH_STA_DONE", "pin/X 8 13 -5 (VIOLATED)\nINTUIARCH_STA_DONE"),
            archive.sta(.12, family=True),
        ):
            with self.subTest(change=change), self.assertRaises(ProtocolError):
                check(change)
