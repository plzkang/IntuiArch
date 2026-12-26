"""Convert Icarus gate activity to a 50 MHz SAIF for the IHP Model track.

All 12 drivers use a 10 ns simulated clock and three initial reset edges.
Input cycle 0 starts at 30 ns. Charge time in [start,end), and transitions
in (start,end] so each measured cycle contains both a rise and a fall.
Stretch residence times by two without changing the number of transitions.
This is a zero-delay activity estimate. Timing is verified separately.
"""
from collections import defaultdict
from pathlib import Path
import re

from ..vcd import Bit, _names, _samples
from .macro import SIZES

RESET_CYCLES = 3
SIM_NS = 10
PERIOD_NS = 20
# Escaped flat Verilog identifiers in the routed netlist may retain dots
# and numeric indices. SAIF uses "/" as its hierarchy separator.
FLAT_INSTANCE = r"[A-Za-z_][A-Za-z0-9_$]*(?:\[\d+\])*(?:\.[A-Za-z_][A-Za-z0-9_$]*(?:\[\d+\])*)*"
_SCALES = {"1ns": 1, "100ps": 10, "10ps": 100, "1ps": 1000}
_SRAM_PINS = frozenset("""
    A_CLK A_MEN A_WEN A_REN A_ADDR A_DIN A_DLY A_DOUT A_BM
    A_BIST_CLK A_BIST_EN A_BIST_MEN A_BIST_WEN A_BIST_REN
    A_BIST_ADDR A_BIST_DIN A_BIST_BM
""".split())


def _validate_macro(inst, widths):
    """A missing mode or data pin must not silently turn into zero activity."""
    addr, data = widths.get("A_ADDR"), widths.get("A_DIN")
    if (addr, data) not in {(d.bit_length()-1, w) for d, w in SIZES}:
        raise ValueError(f"unsupported SRAM geometry on {inst}")
    for pin in _SRAM_PINS:
        expected = addr if pin.endswith("_ADDR") else (
            data if pin.endswith(("_DIN", "_DOUT", "_BM")) else 1)
        if widths.get(pin) != expected:
            raise ValueError(f"missing or malformed SRAM pin {inst}/{pin}")


def _header(lines):
    scope, signals, groups = [], {}, defaultdict(dict)
    widths, nested = defaultdict(dict), set()
    ticks = None
    leaf_scopes = set()
    for raw in lines:
        fields = raw.split()
        if not fields:
            continue
        kind = fields[0]
        if kind == "$timescale":
            while fields[-1] != "$end" and len(fields) <= 3:
                more = next(lines, None)
                if more is None:
                    raise ValueError("truncated timescale")
                fields.extend(more.split())
            scale = "".join(fields[1:-1])
            if ticks or fields[-1] != "$end" or scale not in _SCALES:
                raise ValueError("unsupported or duplicate timescale")
            ticks = _SCALES[scale]
        elif kind == "$scope":
            if len(fields) != 4 or fields[-1] != "$end":
                raise ValueError("invalid VCD scope")
            if scope == ["tb", "dut"]:
                if fields[1] != "module" or fields[2] in leaf_scopes:
                    raise ValueError("duplicate or ambiguous gate instance")
                leaf_scopes.add(fields[2])
            scope.append(fields[2])
        elif kind == "$upscope":
            if not scope or fields != ["$upscope", "$end"]:
                raise ValueError("unbalanced VCD scope")
            scope.pop()
        elif kind == "$var" and scope[:2] == ["tb", "dut"]:
            if len(scope) > 3:
                # Behavioral SRAM models contain storage and internal control.
                # Only Liberty pins belong in SAIF. Audit the parent below.
                nested.add(scope[2])
                continue
            if len(fields) not in (6, 7) or fields[-1] != "$end":
                raise ValueError("malformed VCD declaration")
            width, key, name = int(fields[2]), fields[3], fields[4]
            inst = scope[2] if len(scope) == 3 else ""
            if not 1 <= width <= 65536:
                raise ValueError("invalid VCD width")
            if inst and not re.fullmatch(FLAT_INSTANCE, inst):
                raise ValueError(f"unsupported gate instance {inst}")
            if not re.fullmatch(r"[a-zA-Z_]\w*", name):
                # Escaped hierarchical connections are represented by cell pins.
                if inst:
                    raise ValueError(f"unsupported gate pin {inst}/{name}")
                continue
            if inst and name.startswith(("int_fwire", "delayed_", "notifier")):
                continue
            if key not in signals:
                signals[key] = [Bit() for _ in range(width)]
            if len(signals[key]) != width:
                raise ValueError("inconsistent VCD alias")
            bounds = fields[5] if len(fields) == 7 else ""
            for pin, bit in zip(_names(name, width, bounds), signals[key], strict=True):
                if groups[inst].setdefault(pin, bit) is not bit:
                    raise ValueError(f"ambiguous VCD pin {inst}/{pin}")
            if inst:
                widths[inst][name] = width
        elif kind == "$enddefinitions":
            if scope or fields != ["$enddefinitions", "$end"] or not ticks:
                raise ValueError("incomplete VCD header")
            break
    else:
        raise ValueError("no VCD definitions")
    if "clk" not in groups.get("", {}) or len(groups) < 2:
        raise ValueError("missing DUT clock or cell pins")
    macros = {i for i, pins in widths.items() if _SRAM_PINS.intersection(pins)}
    if nested - macros:
        raise ValueError("expected a flat netlist apart from SRAM internals")
    for inst in macros:
        _validate_macro(inst, widths[inst])
        groups[inst] = {p: bit for p, bit in groups[inst].items() if p.split("[")[0] in _SRAM_PINS}
    return ticks, signals, groups, macros


def convert(vcd_path, saif_path, start_cycle, end_cycle):
    """Pass *plugin.activity_window(events) after a successful gate-level check."""
    if (type(start_cycle) is not int or type(end_cycle) is not int or
            not 0 <= start_cycle < end_cycle):
        raise ValueError("invalid activity window")
    cycles = end_cycle-start_cycle
    duration_ns = cycles*PERIOD_NS
    unit = 1
    with Path(vcd_path).open() as stream:
        ticks, signals, groups, macros = _header(stream)
        clock = groups[""]["clk"]
        start = (start_cycle+RESET_CYCLES)*SIM_NS*ticks
        end = start + cycles*SIM_NS*ticks
        half = SIM_NS*ticks//2
        for stamp, updates in _samples(stream, signals, end):
            t = max(0, stamp-start)
            if t*2 % ticks:
                unit = 1000  # Preserve sub-ns data activity exactly in ps.
            for key, values in updates.items():
                for bit, state in zip(signals[key], values, strict=True):
                    if bit is clock and t and state != bit.state:
                        if t != (bit.count+1)*half or state != ("0" if bit.count % 2 else "1"):
                            raise ValueError("wrong simulated clock phase or period")
                    bit.set(t, state)
    for bits in signals.values():
        for bit in bits:
            bit.set(end-start, bit.state)
    if clock.count != 2*cycles or clock.times["1"] != cycles*half:
        raise ValueError("clock does not cover the measured work window")
    unknown = total = 0
    with Path(saif_path).open("w") as out:
        out.write('(SAIFILE (SAIFVERSION "2.0") (DIRECTION "backward") (DIVIDER /)\n')
        scale = "ns" if unit == 1 else "ps"
        out.write(f"(TIMESCALE 1 {scale}) (DURATION {duration_ns*unit}) (INSTANCE dut\n")
        for inst, group in sorted(groups.items()):
            if inst:
                out.write(f"(INSTANCE {inst}\n")
            out.write("(NET\n")
            for name, bit in sorted(group.items()):
                t0, t1, tx, tz = (bit.times[k]*2*unit//ticks for k in "01xz")
                total += duration_ns
                unknown += tx+tz
                out.write(f"({name} (T0 {t0}) (T1 {t1}) (TX {tx}) (TZ {tz}) (TC {bit.count}))\n")
            out.write("))\n" if inst else ")\n")
        out.write("))\n")
    return dict(duration_ns=duration_ns, clock_toggles=clock.count, instances=len(groups)-1,
                sram_instances=len(macros), sram_pins=sum(len(groups[i]) for i in macros),
                unknown_pin_ns=unknown//unit if unknown % unit == 0 else unknown/unit,
                recorded_pin_ns=total)
