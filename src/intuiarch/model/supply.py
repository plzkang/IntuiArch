"""Check IHP macro power access on the canonical OpenROAD DEF and pinned LEFs.

OpenROAD checks the whole power net. We additionally require a via centre
inside every individual SRAM supply PORT on the correct net. This is not
an IR-drop, EM or foundry signoff check.
"""
from bisect import bisect_left
from collections import Counter
from decimal import Decimal
import re

from intuiarch.model.macro import name, SIZES
from intuiarch.protocol import require

SUPPLIES = {"VDD!": "VDD", "VDDARRAY!": "VDD", "VSS!": "VSS"}


def _rects(tech, cell):
    require(cell in {name(*size) for size in SIZES}, "unknown SRAM")
    lef = (tech / (cell + ".lef")).read_text()
    result = {}
    for pin in SUPPLIES:
        match = re.search(r"^  PIN " + pin + r"\n(.*?)^  END " + pin + r"$", lef, re.M | re.S)
        require(match, f"missing {cell} supply pin {pin}")
        block = match[1]
        rects = re.findall(r"PORT\s+LAYER Metal4 ;\s+RECT ([\d. ]+) ;\s+END\b", block)
        require(len(rects) == block.count("PORT") > 0, "unexpected SRAM supply geometry")
        result[pin] = [tuple(int(Decimal(v)*1000) for v in r.split()) for r in rects]
    return result


def _layout(path):
    macros, vias = {}, {"VDD": [], "VSS": []}
    via_types, nets = set(), set()
    units = False
    net = None
    with path.open() as f:
        for line in f:
            line = line.strip()
            if line.startswith("UNITS DISTANCE"):
                require(not units and line == "UNITS DISTANCE MICRONS 1000 ;", "DEF unit mismatch")
                units = True
            if line.startswith("- ") and " + LAYERS Metal4 Via4 Metal5 " in line:
                via_types.add(line.split()[1])
            if line.startswith("- ") and " RM_IHPSG13_" in line:
                match = re.fullmatch(r"- (\S+) (RM_IHPSG13_\w+) \+ FIXED \( (\d+) (\d+) \) N ;", line)
                require(match and match[1] not in macros, "ambiguous SRAM placement")
                macros[match[1]] = (match[2], int(match[3]), int(match[4]))
            if line.startswith("SPECIALNETS "):
                require(net is None and line == "SPECIALNETS 2 ;", "ambiguous supply nets")
                net = ""
            if line == "END SPECIALNETS":
                break
            if net is None:
                continue
            if line.startswith("- "):
                net = line.split()[1]
                require(net in vias and net not in nets, "unexpected or repeated power net")
                nets.add(net)
                for pin, supply in SUPPLIES.items():
                    if macros:
                        require((f"( * {pin} )" in line) == (supply == net), "incorrect SRAM power net")
            elif net and "Metal4 0 + SHAPE STRIPE" in line:
                m = re.search(r"Metal4 0 \+ SHAPE STRIPE \( (\d+) (\d+) \) (\S+)", line)
                if m and m[3] in via_types:
                    vias[net].append((int(m[1]), int(m[2])))
        else:
            require(False, "incomplete SPECIALNETS")
    require(units and nets == set(vias), "missing power nets or units")
    for row in vias.values():
        row.sort()
    return macros, vias


def verify(build, tech, expected):
    lines = (build / "route.rpt").read_text().splitlines()
    for net in set(SUPPLIES.values()):
        require(lines.count(f"INTUIARCH_CONNECTED {net}") == 1
                and lines.count(f"[INFO PSM-0040] All shapes on net {net} are connected.") == 1,
                f"missing or ambiguous power grid check for {net}")
    macros, vias = _layout(build / "routed.def")
    require(dict(Counter(c for c, _, _ in macros.values())) == expected, "different SRAM population")
    shapes = {c: _rects(tech, c) for c in expected}
    checked = dict.fromkeys(SUPPLIES, 0)
    for inst, (cell, x, y) in macros.items():
        for pin, net in SUPPLIES.items():
            points = vias[net]
            for left, bottom, right, top in shapes[cell][pin]:
                i = bisect_left(points, (x+left+1,))
                j = bisect_left(points, (x+right,))
                require(any(y+bottom < yy < y+top for _, yy in points[i:j]),
                        f"missing supply via at {inst}/{pin} ({x+left}, {y+bottom})")
                checked[pin] += 1
    return checked
