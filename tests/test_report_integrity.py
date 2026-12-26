"""Synthetic signoff archives with valid digests even for contradictory reports."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from intuiarch.contracts import plugin
from intuiarch.protocol import ProtocolError, digest, encode
from intuiarch.scoring import GATES
from intuiarch.evidence import sha

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts/ihp"), *sys.path]):
    from report_integrity import verify_reports


FAMILIES = tuple(plugin("T11").FAMILIES)
SOURCE = digest(b"synthetic RTL")
REPORT = "b" * 64


def sta(hold, family=False, setup=1.5):
    lines = [] if family else ["SPEF_ANNOTATION unconnected=1 loaded_missing=0 partial=0"]
    lines.extend(["CHECK_CONSTRAINTS", "COVERAGE_OK 1"])
    for kind, slack in (("min", hold), ("max", setup)):
        lines.extend([f"Path Type: {kind}", f" {slack} slack ({'MET' if slack >= 0 else 'VIOLATED'})"])
    lines.extend([f"worst slack max {setup}", f"worst slack min {hold}"])
    if family:
        lines.append("Annotated 32 pin activities.")
    return "\n".join(lines + ["INTUIARCH_STA_DONE", ""])


def seal(directory, request, files):
    directory.mkdir(parents=True)
    hashes = {}
    for name, text in files.items():
        raw = text.encode() if isinstance(text, str) else text
        (directory / name).write_bytes(raw)
        hashes[name] = digest(raw)
    doc = dict(request=request, files=hashes)
    (directory / "manifest.json").write_bytes(encode(doc))
    return sha(doc)


class ReportIntegrity(unittest.TestCase):
    def fixture(self, holds=(0.12,), *, broken=None, stage=None, edit=None, probe=None, family_log=None):
        root = Path(self.enterContext(TemporaryDirectory()))
        identity = dict(task="T11", source=SOURCE, route=1)
        attempts = []
        for i, hold in enumerate(holds):
            name = ("base", "hold")[i]
            path = root / name
            request = dict(identity, script=name)
            worker = dict(code=1 if name == broken else 0, expired=False, timeout=3600,
                          command=["bash", "/example/implement.sh"], log="implementation.log")
            files = {"design.sv": b"synthetic RTL", "worker.json": encode(worker)}
            if name == broken:
                status, failed = "INFRA_ERROR", []
                point = dict(status=status)
            else:
                failed = [] if hold >= 0 else ["hold"]
                status = "PHYSICAL_FAIL" if failed else "PASS"
                files.update({"timing.rpt": sta(hold), "route.rpt": "INTUIARCH_ROUTED\n",
                              "area.rpt": "macros 0\ncells 10\narea_um2 42.0\n", "drc.rpt": "",
                              "parasitic-coverage.rpt": "Found 1 unannotated drivers.\n"
                              " _driver_/Q\nFound 0 partially unannotated drivers.\n"})
                gates = dict.fromkeys(GATES, True)
                gates["hold"] = not failed
                point = dict(status="PASS", hold_ns=hold, setup_ns=1.5, gates=gates, area=42.,
                             cells=10, macros={}, drc_violations=0)
            if name == stage:
                edit(files)
            point["manifest_sha256"] = seal(path / "build", dict(identity, platform=sha(request)), files)
            doc = dict(identity, implementation=sha(request), physical=point, placement_route_sta=status == "PASS")
            (path / "implementation.json").write_bytes(encode(request))
            (path / "implementation-result.json").write_bytes(encode(doc))
            attempts.append(dict(step=name, status=status, failed=failed, evidence=sha(point),
                                 retry=i < len(holds) - 1))

        result = dict(identity, report=REPORT, attempts=attempts, retries=len(holds)-1,
                      initial_status=attempts[0]["status"], status=status,
                      recovered=status == "PASS" and len(holds) == 2)
        if status == "PASS":
            families = {}
            for family in FAMILIES:
                folder = root / "measurements" / REPORT / "power" / family
                request = dict(family=family, implementation=point["manifest_sha256"])
                log = family_log if family == probe else sta(hold, family=True)
                checksum = seal(folder, request, {family + ".sta.log": log})
                families[family] = [dict(status="PASS", manifest_sha256=checksum, power=dict(annotated=32))]
            result.update(selected=name, physical=dict(point, families=families,
                          implementation_sha256=point["manifest_sha256"], manifest_sha256=sha([point, families])))
        return root, result

    def test_first_pass_recovery_at_limit_and_closed_failures(self):
        for holds in ((0.,), (-0.25, 0.01), (-0.01, -0.02), (-0.250001,)):
            with self.subTest(holds=holds):
                verify_reports(*self.fixture(holds))

    def test_unfinished_attempt_stays_failed(self):
        for holds, stage in (((0.,), "base"), ((-0.01, 0.), "hold")):
            root, result = self.fixture(holds, broken=stage)
            verify_reports(root, result)
            self.assertEqual(result["status"], "INFRA_ERROR")
            result["status"] = result["attempts"][-1]["status"] = "PASS"
            with self.assertRaises(ProtocolError):
                verify_reports(root, result)

    def test_reject_unearned_extra_or_missing_retry(self):
        for holds, broken in (((-0.250001, 0.02), None), ((0., 0.02), None),
                              ((-0.02,), None), ((0., 0.02), "base")):
            with self.subTest(holds=holds, broken=broken), self.assertRaises(ProtocolError):
                verify_reports(*self.fixture(holds, broken=broken))

    def test_every_stage_rejects_ambiguous_or_incomplete_reports(self):
        for stage in ("base", "hold"):
            for addition in ("worst slack min -0.251", "worst slack max -0.1", "COVERAGE_OK 0",
                             "SPEF_ANNOTATION unconnected=0 loaded_missing=1 partial=0",
                             "INTUIARCH_STA_DONE", "pin/X 8 13 -5 (VIOLATED)"):
                def edit(files):
                    files["timing.rpt"] = files["timing.rpt"].replace(
                        "INTUIARCH_STA_DONE", addition + "\nINTUIARCH_STA_DONE")
                with self.subTest(stage=stage, addition=addition), self.assertRaises(ProtocolError):
                    verify_reports(*self.fixture((-0.1, 0.2), stage=stage, edit=edit))
            for defect in ({"worker.json": encode(dict(code=0, expired=True, timeout=3600,
                            command=["bash", "/example/implement.sh"], log="implementation.log"))},
                           {"parasitic-coverage.rpt": "Found 1 partially unannotated drivers.\n"},
                           {"area.rpt": "macros 0\ncells 10\narea_um2 42\narea_um2 43\n"},
                           {"route.rpt": "INTUIARCH_ROUTED\nINTUIARCH_ROUTED\n"},
                           {"drc.rpt": "violation type: Short\n"}, {"timing.rpt": ""}):
                with self.subTest(stage=stage, defect=defect), self.assertRaises(ProtocolError):
                    verify_reports(*self.fixture((-0.1, 0.2), stage=stage, edit=lambda f: f.update(defect)))

    def test_inconsistent_path_and_summary(self):
        def edit(files):
            files["timing.rpt"] = sta(-0.3).replace("worst slack min -0.3", "worst slack min -0.1")
        with self.assertRaisesRegex(ProtocolError, "path and worst slack"):
            verify_reports(*self.fixture((-0.1, 0.2), stage="base", edit=edit))

    def test_every_family_must_match_selected_build(self):
        for family in FAMILIES:
            log = sta(0.12, family=True)
            for altered in (sta(0.13, family=True), log.replace("32 pin", "31 pin"),
                            log.replace("COVERAGE_OK 1", "COVERAGE_OK 0"), log + log,
                            log.replace("INTUIARCH_STA_DONE", "worst slack max -9\nINTUIARCH_STA_DONE")):
                with self.subTest(family=family, log=altered), self.assertRaises(ProtocolError):
                    verify_reports(*self.fixture(probe=family, family_log=altered))

    def test_timeout_does_not_exempt_completed_build_from_audit(self):
        root, result = self.fixture()
        result.pop("physical")
        result.pop("selected")
        timer = dict(timed_out=True)
        (root/"measurements"/REPORT/"backend-clock.json").write_bytes(encode(timer))
        result.update(status="BUDGET_EXCEEDED", timed_out=True, backend_seconds=3600,
                      clock_sha256=sha(timer))
        verify_reports(root, result)
        result["clock_sha256"] = "0"*64
        with self.assertRaisesRegex(ProtocolError, "invalid backend timeout"):
            verify_reports(root, result)
        result["clock_sha256"] = sha(timer)
        (root/"base/build/timing.rpt").write_text(sta(-0.1))
        with self.assertRaisesRegex(ProtocolError, "changed"):
            verify_reports(root, result)

    def test_mismatch_after_closed_layout_is_bound_to_failed_gate_evidence(self):
        root, result = self.fixture()
        result.pop("physical")
        result.pop("selected")
        row = dict(status="INSUFFICIENT_EVIDENCE", detail="gate mismatch",
                   manifest_sha256="f"*64)
        (root/"measurements"/REPORT/"power/route.json").write_bytes(encode(row))
        result.update(status=row["status"], detail=row["detail"], mismatch=row["manifest_sha256"])
        verify_reports(root, result)
        result["mismatch"] = "0"*64
        with self.assertRaisesRegex(ProtocolError, "different gate failure"):
            verify_reports(root, result)

    def test_reject_changed_report_or_inconsistent_measurement(self):
        root, result = self.fixture()
        (root / "base/build/timing.rpt").write_text(sta(-0.1))
        with self.assertRaisesRegex(ProtocolError, "changed"):
            verify_reports(root, result)
        root, result = self.fixture()
        result["physical"]["implementation_sha256"] = "f" * 64
        with self.assertRaises(ProtocolError):
            verify_reports(root, result)


if __name__ == "__main__":
    unittest.main()
