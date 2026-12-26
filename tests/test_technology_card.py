"""Portable synthetic Liberty fixtures and optional locked-view reproduction."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from intuiarch.model import macro, technology_card as card
from intuiarch.protocol import decode, digest, encode


def _header(leakage):
    # Deliberately tiny invented tables. The chosen operating point is the
    # middle of each axis and must average the four values on each arc.
    return f"""
nom_process : 1;
nom_temperature : 25;
nom_voltage : 1.2;
time_unit : "1ns";
current_unit : "1uA";
voltage_unit : "1V";
leakage_power_unit : "{leakage}";
capacitive_load_unit (1,pf);
lu_table_template(grid) {{
 variable_1 : input_net_transition;
 variable_2 : total_output_net_capacitance;
}}
"""


def _arc(pin, kind):
    return f"""
timing() {{
 related_pin : "{pin}";
 timing_type : {kind};
 cell_rise(grid) {{
  index_1("0.02, 0.08");
  index_2("0.005, 0.015");
  values("0.04, 0.06", "0.08, 0.10");
 }}
 cell_fall(grid) {{
  index_1("0.02, 0.08");
  index_2("0.005, 0.015");
  values("0.10, 0.12", "0.14, 0.16");
 }}
}}
"""


def _lef(name):
    return f"MACRO {name}\n SIZE 2 BY 3 ;\nEND {name}\n"


def synthetic(tech):
    """A complete synthetic directory, with no proprietary source data."""
    std, lef = _header("1pW"), ""
    for suffix in card._CELLS:
        name = "sg13g2_"+suffix
        lef += _lef(name)
        arc = _arc("A", "combinational")
        if suffix == "dfrbpq_1":
            arc = _arc("CLK", "rising_edge") + _arc("RESET_B", "clear").replace("0.16", "8.16")
        std += f"cell ({name}) {{\n area : 6;\n cell_leakage_power : 80;\n{arc}}}\n"
    (tech/card._STD).write_text(std)
    (tech/"sg13g2_stdcell.lef").write_text(lef)

    cells = {}
    for d, w in macro.SIZES:
        name = macro.name(d, w)
        lib = _header("1nW") + f"cell({name}) {{\n area : 6;\n cell_leakage_power : 2;\n"
        lib += "pin(A_CLK) {\n"
        for i, mode in enumerate(("!A_MEN&!A_WEN&!A_REN", "A_MEN&!A_WEN&A_REN",
                                  "A_MEN&A_WEN&!A_REN", "A_MEN&A_WEN&A_REN")):
            lib += f"""internal_power() {{
 when : "{mode}";
 rise_power(scalar) {{ values({i}); }}
 fall_power(scalar) {{ values({2*i}); }}
}}
"""
        lib += """}
pin(A_BIST_CLK) {}
timing() { timing_type : setup_rising; }
timing() { timing_type : hold_rising; }
"""
        lib += _arc("A_CLK", "rising_edge")+"}\n"
        (tech/f"{name}_{macro.TT}.lib").write_text(lib)
        (tech/f"{name}.lef").write_text(_lef(name))
        row = dict(area_um2=6, leakage_nw=2, clock_to_q_ns=[0.04, 0.16],
                   clock_energy_pj=dict(idle=0, read=3, write=6, write_through=9),
                   read=dict(internal_w=.002, switched_w=.001, leakage_w=2e-9),
                   write=dict(internal_w=.004, switched_w=.0001, leakage_w=2e-9))
        cells[name] = dict(depth=d, width=w, functional=True, corners={macro.TT:row})
    return dict(technology=macro.technology(tech), protocol="intuiarch.ihp/v1", method=card._METHOD,
                cells=cells)


class TechnologyCard(unittest.TestCase):
    def setUp(self):
        self.tech = Path(self.enterContext(TemporaryDirectory()))
        self.report = synthetic(self.tech)

    def test_units_bilinear_envelopes_and_clock_constraints(self):
        data = card.build(self.tech, self.report)
        self.assertEqual(data["constraints"], dict(period_ns=20, frequency_mhz=50,
                         input_delay_ns=[.2,.4], output_delay_ns=[-.02,.4],
                         input_transition_ns=.05, output_load_pf=.01,
                         setup_uncertainty_ns=.1, hold_uncertainty_ns=.01))
        self.assertEqual(len(data["standard_cells"]), 6)
        for row in data["standard_cells"].values():
            self.assertEqual(row["area_um2"], 6)
            self.assertEqual(row["leakage_nw"], .08)
            self.assertEqual(row["delay_ns"], [.07,.13])
            self.assertEqual(row["grid_delay_ns"], [.04,.16])
            self.assertEqual(row["load_pf"], [.005,.015])
        self.assertEqual(data["standard_cells"]["sg13g2_dfrbpq_1"]["arc"], "CLK->Q")
        self.assertEqual(len(data["sram"]), 4)
        for row in data["sram"].values():
            self.assertEqual(row["leakage_nw"], 2)
            self.assertEqual(row["clock_energy_pj"]["read"], 3)
            self.assertEqual(row["clock_energy_pj"]["write"], 6)
            self.assertEqual(row["probe_total_mw"], dict(read=3.000002, write=4.100002))
        text = card.render(data)
        self.assertEqual(text, card.render(decode(encode(data))))
        self.assertEqual(data["source"]["characterization_sha256"], digest(encode(self.report)))
        self.assertIn("Engineering measurement at 20 ns (50 MHz)", text)
        self.assertIn("No release frequency target", text)
        self.assertIn("clock pin only", text)
        for item in ("timing_type", "index_1", "cell_leakage_power", str(self.tech)):
            self.assertNotIn(item, text)

    def test_bad_library_and_units(self):
        path = self.tech/card._STD
        initial = path.read_text()
        for old, new in (("1pW", "1nW"), ("1ns","1ps"), ("nom_voltage : 1.2", "nom_voltage : 1.3"),
                         ("area : 6", "area : 7"), ("0.005, 0.015", "0.02, 0.03"),
                         ("0.04, 0.06", "0.04"), ("input_net_transition", "wrong_axis")):
            with self.subTest(change=new):
                path.write_text(initial.replace(old, new))
                self.report["technology"] = macro.technology(self.tech)
                with self.assertRaises(ValueError):
                    card.build(self.tech, self.report)

    def test_report_binding(self):
        (self.tech/"extra").write_text("unexpected")
        with self.assertRaises(ValueError):
            card.build(self.tech, self.report)
        self.report["technology"] = macro.technology(self.tech)
        row = self.report["cells"][macro.name(64,64)]["corners"][macro.TT]
        row["read"]["leakage_w"] = 2e-6
        with self.assertRaisesRegex(ValueError, "power"):
            card.build(self.tech, self.report)
        row["read"]["leakage_w"] = 2e-9
        row["clock_energy_pj"]["write"] = 18
        with self.assertRaisesRegex(ValueError, "characterization mismatch"):
            card.build(self.tech, self.report)


@unittest.skipUnless(os.getenv("INTUIARCH_CARD_TECH") and os.getenv("INTUIARCH_CARD_REPORT"),
                     "set INTUIARCH_CARD_TECH and INTUIARCH_CARD_REPORT to check the frozen IHP views")
class FrozenCard(unittest.TestCase):
    def test_public_frozen_data(self):
        tech = Path(os.environ["INTUIARCH_CARD_TECH"])
        report = decode(Path(os.environ["INTUIARCH_CARD_REPORT"]).read_bytes())
        manifest = Path(__file__).resolve().parents[1]/"src/intuiarch/model/sha256.txt"
        expected = {name:h for h,name in (line.split() for line in manifest.read_text().splitlines())}
        self.assertEqual(report["technology"], expected)
        data = card.build(tech, report)
        self.assertAlmostEqual(data["standard_cells"]["sg13g2_inv_1"]["leakage_nw"], .0630032)
        self.assertEqual(data["sram"][macro.name(1024,64)]["clock_to_q_ns"], [4.2835,4.5488])
        self.assertEqual(digest(card.render(data).encode()),
                         "b6c170074603d73f3e556196e4c14beaae20c1e208b0287c35f5c93859120a82")
