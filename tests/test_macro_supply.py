"""Power-net continuity alone cannot establish that all macro PORTs are reached."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from intuiarch.model.macro import name
from intuiarch.protocol import ProtocolError

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]/"scripts/ihp"), *sys.path]):
    import supply


class SupplyGrid(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        cell = name(64, 64)
        self.expected = {cell: 1}
        lef = ""
        for pin, lefts in (("VDD!", (0, 2)), ("VSS!", (4,)), ("VDDARRAY!", (6,))):
            lef += f"  PIN {pin}\n"
            for x in lefts:
                lef += f"    PORT\n      LAYER Metal4 ;\n        RECT {x} 0 {x+1} 1 ;\n    END\n"
            lef += f"  END {pin}\n"
        (self.root / (cell+".lef")).write_text(lef)
        self.report = self.root/"route.rpt"
        self.report.write_text("".join(f"[INFO PSM-0040] All shapes on net {n} are connected.\n"
                                       f"INTUIARCH_CONNECTED {n}\n" for n in ("VDD", "VSS")))
        self.layout = f"""UNITS DISTANCE MICRONS 1000 ;
    - via_x + LAYERS Metal4 Via4 Metal5 ;
    - mem {cell} + FIXED ( 2000 500 ) N ;
SPECIALNETS 2 ;
    - VDD ( * VDD! ) ( * VDDARRAY! ) + USE POWER
      + ROUTED Metal4 0 + SHAPE STRIPE ( 2500 1000 ) via_x
      NEW Metal4 0 + SHAPE STRIPE ( 4500 1000 ) via_x
      NEW Metal4 0 + SHAPE STRIPE ( 8500 1000 ) via_x
    - VSS ( * VSS! ) + USE GROUND
      + ROUTED Metal4 0 + SHAPE STRIPE ( 6500 1000 ) via_x
END SPECIALNETS
"""

    def verify(self, layout):
        (self.root / "routed.def").write_text(layout)
        return supply.verify(self.root, self.root, self.expected)

    def test_each_port(self):
        self.assertEqual(self.verify(self.layout), {"VDD!": 2, "VDDARRAY!": 1, "VSS!": 1})

    def test_missing_or_miswired_port(self):
        for before, after in (("4500", "2500"), ("4500", "4000"), ("8500", "6500"),
                              ("( * VDDARRAY! )", ""), ("Via4", "Via3"), (" N ;", " S ;"),
                              ("END SPECIALNETS", ""), ("MICRONS 1000", "MICRONS 2000")):
            with self.subTest(before=before, after=after), self.assertRaises(ProtocolError):
                self.verify(self.layout.replace(before, after))

    def test_grid_check_and_population(self):
        self.expected = {}
        with self.assertRaises(ProtocolError):
            self.verify(self.layout)
        self.expected = {name(64, 64): 1}
        for value in ("", self.report.read_text()*2):
            self.report.write_text(value)
            with self.assertRaises(ProtocolError):
                self.verify(self.layout)
