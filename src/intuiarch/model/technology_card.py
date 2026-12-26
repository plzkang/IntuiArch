"""Compact public engineering data derived from the locked SG13G2 views."""
from math import isclose, isfinite
from pathlib import Path
import re

from ..protocol import digest, encode, require
from . import macro


PROTOCOL = "intuiarch.technology-card/v1"
_HERE = Path(__file__).parent
_STD = f"sg13g2_stdcell_{macro.TT}.lib"
_CELLS = ("inv_1", "nand2_1", "xor2_1", "mux2_1", "buf_4", "dfrbpq_1")
_NUM = r"([-+0-9.eE]+)"
_METHOD = "IHP Liberty characterization and 50 MHz OpenSTA probes, 0.2 input activity"


def _one(pattern, text):
    matches = re.findall(pattern, text, re.M)
    require(len(matches) == 1, "missing or ambiguous technology field "+pattern)
    return matches[0]


def _value(text, key):
    return float(_one(r"^\s*"+key+r"\s*:\s*"+_NUM+r"\s*;", text))


def _conditions():
    """Read the actual implementation clock and SDC, including signed minima."""
    shell = (_HERE/"flow/implement.sh").read_text()
    sdc = (_HERE/"ihp/constraints.sdc").read_text()
    views = (_HERE/"ihp/liberty.tcl").read_text()
    require(_STD in views and f"RM_*_{macro.TT}.lib" in views
            and _STD in (_HERE/"ihp/synth.tcl").read_text(), "expected TT Liberty views")
    require("create_clock -name core_clk -period $::env(PERIOD_NS) [get_ports clk]" in sdc,
            "unexpected physical clock")
    period = float(_one(r"^export PERIOD_NS="+_NUM+r"\s*$", shell))
    require(period == 20, "clock differs from 50 MHz macro probes")

    def field(cmd):
        return float(_one("^"+cmd+r"\s+"+_NUM+r"\s+", sdc))

    return dict(period_ns=period, frequency_mhz=1000/period,
                input_delay_ns=[field("set_input_delay -"+k) for k in ("min", "max")],
                output_delay_ns=[field("set_output_delay -"+k) for k in ("min", "max")],
                input_transition_ns=field("set_input_transition"), output_load_pf=field("set_load"),
                setup_uncertainty_ns=field("set_clock_uncertainty -setup"),
                hold_uncertainty_ns=field("set_clock_uncertainty -hold"))


def _validate_lib(text, leakage_unit):
    for key, unit in (("time_unit", "1ns"), ("voltage_unit", "1V"), ("current_unit", "1uA"),
                      ("leakage_power_unit", leakage_unit)):
        require(_one(r"^\s*"+key+r'\s*:\s*"([^"]+)"\s*;', text) == unit,
                "unexpected "+key)
    require(re.search(r"capacitive_load_unit\s*\(\s*1\s*,\s*pf\s*\)", text),
            "unexpected capacitance unit")
    require((_value(text, "nom_voltage"), _value(text, "nom_temperature")) == macro.CORNERS[macro.TT]
            and _value(text, "nom_process") == 1, "unexpected TT conditions")


def _groups(text, kind, name=""):
    """Read groups of the pinned Liberty dialect, including nested tables."""
    for start in re.finditer(r"\b"+kind+r'\s*\(\s*"?'+re.escape(name)+r'"?\s*\)\s*\{', text):
        level = 1
        for brace in re.compile(r"[{}]").finditer(text, start.end()):
            level += 1 if brace[0] == "{" else -1
            if level == 0:
                yield text[start.end():brace.start()]
                break
        else:
            raise ValueError("unterminated Liberty group "+kind)


def _numbers(table, key):
    body = _one(r"\b"+key+r"\s*\(([^)]*)\)\s*;", table)
    fields = body.replace('"', '').replace("\\", '').split(',')
    values = [float(x) for x in fields]
    require(all(isfinite(x) for x in values), "non-finite Liberty value")
    return values


def _bracket(axis, target):
    require(len(axis) >= 2 and all(x < y for x, y in zip(axis, axis[1:]))
            and axis[0] <= target <= axis[-1], "outside Liberty interpolation grid")
    i = next(i for i, right in enumerate(axis[1:]) if target <= right)
    return i, (target-axis[i])/(axis[i+1]-axis[i])


def _timing(lib, cell, clock_pin, conditions):
    """Bilinear delay interpolation over slew (rows) and load (columns)."""
    delays, grid, limits = [], set(), []
    for arc in _groups(cell, "timing"):
        kind = _one(r'\btiming_type\s*:\s*"?(\w+)"?\s*;', arc)
        if clock_pin:
            if kind != "rising_edge" or _one(r'\brelated_pin\s*:\s*"([^"]+)"', arc) != clock_pin:
                continue
        elif kind != "combinational":
            continue
        for sense in ("rise", "fall"):
            template, table = _one(r"\bcell_"+sense+r"\s*\((\w+)\)\s*\{([^}]*)\}", arc)
            axis, = _groups(lib, "lu_table_template", template)
            require(re.search(r"variable_1\s*:\s*input_net_transition\s*;", axis)
                    and re.search(r"variable_2\s*:\s*total_output_net_capacitance\s*;", axis),
                    "unexpected delay axes")
            slew, load = (_numbers(table, x) for x in ("index_1", "index_2"))
            values = _numbers(table, "values")
            n = len(load)
            require(len(values) == len(slew)*n, "invalid Liberty table size")
            i, s = _bracket(slew, conditions["input_transition_ns"])
            j, f = _bracket(load, conditions["output_load_pf"])
            a = i*n+j
            top = values[a]*(1-f)+values[a+1]*f
            bottom = values[a+n]*(1-f)+values[a+n+1]*f
            delays.append(top*(1-s)+bottom*s)
            limits.extend(values)
            grid.add((slew[0], slew[-1], load[0], load[-1]))
    require(len(grid) == 1 and delays, "missing or inconsistent Liberty delay grid")
    lo, hi, left, right = grid.pop()
    return dict(delay_ns=[round(min(delays), 9), round(max(delays), 9)],
                grid_delay_ns=[min(limits), max(limits)], transition_ns=[lo, hi],
                load_pf=[left, right])


def _standard_cells(tech, conditions):
    lib = (tech/_STD).read_text()
    lef = (tech/"sg13g2_stdcell.lef").read_text()
    header = re.split(r"\bcell\s*\(", lib, maxsplit=1)[0]
    _validate_lib(header, "1pW")
    cells = {}
    for suffix in _CELLS:
        name = "sg13g2_"+suffix
        cell, = _groups(lib, "cell", name)
        area = _value(cell, "area")
        shape = _one(r"^MACRO\s+"+name+r"\s+([\s\S]*?)^END\s+"+name+r"\s*$", lef)
        width, height = map(float, _one(r"\bSIZE\s+"+_NUM+r"\s+BY\s+"+_NUM, shape))
        require(area > 0 and isclose(area, width*height, rel_tol=1e-6), "LEF area mismatch")
        clock = "CLK" if suffix == "dfrbpq_1" else None
        timing = _timing(header, cell, clock, conditions)
        leakage = _value(cell, "cell_leakage_power")/1000
        require(isfinite(leakage) and leakage >= 0, "invalid standard-cell leakage")
        cells[name] = dict(area_um2=area, leakage_nw=leakage,
                           arc="CLK->Q" if clock else "combinational", **timing)
    return cells


def _sram(tech, records, conditions):
    cells = {}
    for depth, width in macro.SIZES:
        name = macro.name(depth, width)
        item = records[name]
        require(item["functional"] is True and (item["depth"], item["width"]) == (depth, width),
                "invalid SRAM geometry or functional probe")
        lib = (tech/f"{name}_{macro.TT}.lib").read_text()
        lef = (tech/f"{name}.lef").read_text()
        _validate_lib(lib, "1nW")
        row = item["corners"][macro.TT]
        raw = macro.characterization(lib, lef, name, macro.TT)
        require(all(row[k] == value for k, value in raw.items()), "SRAM characterization mismatch")
        timing = _timing(lib, lib, "A_CLK", conditions)
        require(timing["grid_delay_ns"] == raw["clock_to_q_ns"], "SRAM clock-to-Q mismatch")
        power = {}
        for mode in ("read", "write"):
            probe = row[mode]
            parts = [probe[k] for k in ("internal_w", "switched_w", "leakage_w")]
            require(all(isfinite(p) and p >= 0 for p in parts) and parts[0] > 0 and
                    isclose(parts[2]*1e9, raw["leakage_nw"], rel_tol=.001), "invalid macro power")
            power[mode] = round(sum(parts)*1000, 9)
        cells[name] = dict(depth=depth, width=width, probe_total_mw=power, **raw, **timing)
    return cells


def build(tech: Path, characterization: dict) -> dict:
    """Bind compact SI-scaled data to the same technology and SRAM characterization."""
    files = macro.technology(tech)
    require(characterization.get("protocol") == "intuiarch.ihp/v1" and
            characterization.get("method") == _METHOD and
            characterization.get("technology") == files and
            set(characterization["cells"]) == {macro.name(*size) for size in macro.SIZES},
            "expected characterized IHP views for this technology")
    constraints = _conditions()
    source = dict(technology_sha256=digest(encode(files)), standard_liberty=_STD,
                  characterization_sha256=digest(encode(characterization)),
                  scripts={f:macro.file_sha(_HERE/f) for f in
                           ("ihp/constraints.sdc", "ihp/liberty.tcl", "ihp/synth.tcl",
                            "flow/implement.sh", "macro.py")})
    v, c = macro.CORNERS[macro.TT]
    return dict(protocol=PROTOCOL, source=source, corner=dict(name=macro.TT, voltage_v=v, temp_c=c),
                constraints=constraints, standard_cells=_standard_cells(tech, constraints),
                sram=_sram(tech, characterization["cells"], constraints))


def render(card: dict) -> str:
    """Public prompt text with explicit measurement and table conditions."""
    require(card["protocol"] == PROTOCOL, "unknown technology card")
    corner, c = card["corner"], card["constraints"]

    def pair(values):
        return "/".join(f"{x:.5g}" for x in values)

    def span(values):
        return "..".join(f"{x:.4g}" for x in values)

    lines = [
        f"IHP SG13G2 TT, {corner['voltage_v']:.2f} V, {corner['temp_c']} C. "
        f"Engineering measurement at {c['period_ns']:g} ns ({c['frequency_mhz']:g} MHz). "
        "No release frequency target is implied.",
        f"SDC timing in ns. Input delay min/max {pair(c['input_delay_ns'])}, output min/max "
        f"{pair(c['output_delay_ns'])}, setup/hold uncertainty "
        f"{c['setup_uncertainty_ns']:g}/{c['hold_uncertainty_ns']:g}. "
        f"Input transition {c['input_transition_ns']:g} ns, output load {c['output_load_pf']:g} pF.",
        "TT Liberty/LEF examples, sg13g2_ prefix. Area um^2 | leakage nW | delay ns "
        "(rise/fall and arc envelope, bilinear at the above transition/load, DFF CLK->Q) "
        "| characterized load pF.",
    ]
    for suffix in _CELLS:
        row = card["standard_cells"]["sg13g2_"+suffix]
        lines.append(f"{suffix} {row['area_um2']:.5g} | {row['leakage_nw']:.5g} | "
                     f"{span(row['delay_ns'])} | {span(row['load_pf'])}")
    lines += [
        "Single-port SRAM depth x width. TT area um^2 | leakage nW | CLK->Q ns (full grid) "
        "| A_CLK internal pJ per read/write | macro probe mW read/write.",
        "Energy covers the clock pin only. OpenSTA macro power includes internal, switching and "
        "leakage at 50 MHz, 0.2 input activity, 0.5 duty, 40 ps transition and 10 fF load.",
    ]
    for depth, width in macro.SIZES:
        row = card["sram"][macro.name(depth, width)]
        energy = pair(row["clock_energy_pj"][k] for k in ("read", "write"))
        power = pair(row["probe_total_mw"][k] for k in ("read", "write"))
        lines.append(f"{depth}x{width} {row['area_um2']:.1f} | {row['leakage_nw']:.5g} | "
                     f"{span(row['clock_to_q_ns'])} | {energy} | {power}")
    return "\n".join(lines)
