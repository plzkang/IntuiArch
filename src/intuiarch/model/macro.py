"""Reconcile IHP's characterized Liberty tables, LEF and functional model."""
from hashlib import file_digest
from math import isclose
from pathlib import Path
import re
import subprocess

from ..protocol import encode, require

SIZES = ((64, 64), (256, 32), (512, 64), (1024, 64))
CORNERS = {"typ_1p20V_25C": (1.2, 25), "slow_1p08V_125C": (1.08, 125),
           "fast_1p32V_m55C": (1.32, -55)}
TT = next(iter(CORNERS))


def name(depth, width):
    return f"RM_IHPSG13_1P_{depth}x{width}_c2_bm_bist"


def file_sha(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def technology(root):
    return {f.name: file_sha(f) for f in sorted(root.iterdir()) if f.is_file()}


def fields(pattern, text):
    match = re.search(pattern, text, re.M)
    require(match, f"missing field {pattern}")
    return match.groups()


def characterization(lib, lef, cell, corner):
    """Energies are clock-pin contributions per active access, not total power."""
    require('time_unit' in lib and re.search(r'time_unit\s*:\s*"1ns"', lib)
            and re.search(r'leakage_power_unit\s*:\s*"1nW"', lib)
            and re.search(r'capacitive_load_unit\s*\(1,pf\)', lib), "unrecognized units")
    require(re.search(r"cell\s*\(\s*\"?" + cell + r'\"?\s*\)', lib)
            and "MACRO " + cell in lef, "macro name mismatch")
    w, h = map(float, fields(r"SIZE ([\d.]+) BY ([\d.]+)", lef))
    for attribute, expected in zip(("nom_voltage", "nom_temperature"), CORNERS[corner]):
        require(float(fields(attribute+r"\s*:\s*([-\d.]+)", lib)[0]) == expected, "corner mismatch")
    area = float(fields(r"^\s*area\s*:\s*([\d.]+)", lib)[0])
    require(isclose(area, w*h, rel_tol=1e-6), "area mismatch")
    leakage = float(fields(r"^\s*cell_leakage_power\s*:\s*([\d.eE+-]+)", lib)[0])
    require(leakage > 0, "missing SRAM leakage")
    clock = lib.split("pin(A_CLK)", 1)[1].split("pin(A_BIST_CLK)", 1)[0]
    modes = {}
    for mode, up, down in re.findall(
            r'internal_power\(\)\s*\{\s*when\s*:\s*"([^"]+)";\s*rise_power\([^)]*\)\s*'
            r'\{\s*values\s*\(([^)]+)\);\s*\}\s*fall_power\([^)]*\)\s*\{\s*values\s*\(([^)]+)\)', clock):
        modes[re.sub(r"\s+", "", mode)] = float(up)+float(down)
    pj = {label: modes[condition] for label, condition in (
        ("idle", "!A_MEN&!A_WEN&!A_REN"), ("read", "A_MEN&!A_WEN&A_REN"),
        ("write", "A_MEN&A_WEN&!A_REN"), ("write_through", "A_MEN&A_WEN&A_REN"))}
    require(pj["read"] > 0 and pj["write"] > 0 and pj["write_through"] > 0, "empty read/write power")
    require("setup_rising" in lib and "hold_rising" in lib, "missing constraints")
    limits = []
    for sense in ("rise", "fall"):
        table, = fields(r"cell_"+sense+r"\([^)]+\)\s*\{[^}]*?values\s*\(([^)]+)\)", lib)
        values = list(map(float, re.findall(r"-?\d+\.\d+(?:[Ee][-+]?\d+)?", table)))
        require(len(values) >= 4 and min(values) > 0, "missing clock-to-output arc")
        limits.extend(values)
    return dict(area_um2=area, leakage_nw=leakage, clock_energy_pj=pj,
                clock_to_q_ns=[min(limits), max(limits)])


def instance(cell, width, addr, we, re_):
    return f"""{cell} u(.A_CLK(clk),.A_MEN(1'b1),.A_WEN({we}),.A_REN({re_}),.A_ADDR(a),
 .A_DIN(d),.A_DOUT(q),.A_BM(mask),.A_DLY(1'b1),.A_BIST_CLK(1'b0),.A_BIST_EN(1'b0),
 .A_BIST_MEN(1'b0),.A_BIST_WEN(1'b0),.A_BIST_REN(1'b0),.A_BIST_DIN({width}'b0),
 .A_BIST_BM({width}'b0),.A_BIST_ADDR({addr}'b0));"""


def check_model(tech, folder, depth, width):
    cell = name(depth, width)
    addr = depth.bit_length()-1
    design = f"""\x60timescale 1ns/1ps
module tb;
reg clk=0,we=1,ren=0;
reg [{addr-1}:0] a;
reg [{width-1}:0] mask='1,d;
wire [{width-1}:0] q;
integer i;
{instance(cell,width,addr,'we','ren')}
always #5 clk=~clk;
initial begin
for(i=0;i<{depth};i=i+1) begin a=i; d=i*37+15; @(negedge clk); end
we=0; ren=1;
for(i={depth-1};i>=0;i=i-1) begin a=i; @(negedge clk); if (q !== i*37+15) $fatal; end
a=0; d='1; mask=16; we=1; @(negedge clk); if(q!==31) $fatal;
we=0; @(negedge clk); if(q!==31) $fatal;
$display("SRAM_PASS"); $finish(0);
end
endmodule
"""
    (folder/"tb.sv").write_text(design)
    subprocess.run(["iverilog","-g2012","-DFUNCTIONAL","-s","tb","-o","sim","tb.sv",
                    tech/"core.v", tech/(cell+".v")], cwd=folder, check=True, timeout=60)
    r = subprocess.run(["vvp","-n","sim"], capture_output=True, cwd=folder, check=True, timeout=60)
    require(r.stdout.strip() == b"SRAM_PASS", f"SRAM functional probe failed: {cell}")
    (folder/"simulation.log").write_bytes(r.stdout)


def probe(tech, folder, depth, width, corner, mode):
    cell = name(depth, width)
    addr = depth.bit_length()-1
    we, ren = {"read":("1'b0","1'b1"), "write":("1'b1","1'b0")}[mode]
    top = f"""module probe(input clk,input [{addr-1}:0] a,input [{width-1}:0] d, mask,
output [{width-1}:0] q);
{instance(cell,width,addr,we,ren)}
endmodule
"""
    key = corner+"-"+mode
    (folder/(key+".v")).write_text(top)
    script = f"""read_liberty {{{tech}/{cell}_{corner}.lib}}
read_verilog {key}.v
link_design probe
create_clock -name core -period 20 [get_ports clk]
set_input_delay 0.2 -clock core [all_inputs -no_clock]
set_output_delay 0.2 -clock core [all_outputs]
set_clock_transition .04 [get_clocks core]
set_input_transition .04 [all_inputs -no_clock]
set_load 0.01 [all_outputs]
set_power_activity -input -activity 0.2 -duty 0.5
report_checks -path_delay min_max -digits 6
report_worst_slack -min -digits 6
report_worst_slack -max -digits 6
report_power -digits 9
puts "PROBE_DONE"
"""
    (folder/(key+".tcl")).write_text(script)
    report = folder/(key+".rpt")
    with report.open("wb") as out:
        subprocess.run(["sta","-no_init","-no_splash","-exit",key+".tcl"], cwd=folder,
                       stdout=out, stderr=subprocess.STDOUT, timeout=60, check=True)
    s = report.read_text()
    require("PROBE_DONE" in s and "Error:" not in s and re.search(r"u/A_(ADDR|BM|DIN)\[", s), "STA macro probe failed")
    internal, switched, leakage, total = map(float, fields(r"^Macro\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)", s))
    require(internal > 0 and leakage > 0 and isclose(internal+switched+leakage,total,rel_tol=1e-5),
            "inconsistent macro power")
    return dict(internal_w=internal, switched_w=switched, leakage_w=leakage, report=file_sha(report),
                **{k+"_slack_ns":float(fields(r"^worst slack "+k+r"\s+(\S+)",s)[0]) for k in ("min","max")})


def characterize(tech, out):
    tech = tech.resolve()
    out.mkdir(parents=True, exist_ok=False)
    result = dict(technology=technology(tech), cells={}, protocol="intuiarch.ihp/v1",
                  method="IHP Liberty characterization and 50 MHz OpenSTA probes, 0.2 input activity")
    for depth, width in SIZES:
        cell = name(depth,width)
        folder = out/cell
        folder.mkdir()
        check_model(tech,folder,depth,width)
        item = dict(depth=depth, width=width, functional=True, corners={})
        for corner in CORNERS:
            lib = (tech/f"{cell}_{corner}.lib").read_text()
            row = characterization(lib,(tech/f"{cell}.lef").read_text(),cell,corner)
            for mode in ("read","write"):
                test = probe(tech,folder,depth,width,corner,mode)
                require(isclose(test["leakage_w"]*1e9,row["leakage_nw"],rel_tol=.001), "leakage mismatch")
                row[mode] = test
            item["corners"][corner] = row
        result["cells"][cell] = item
        print(cell,"OK",flush=True)
    (out/"characterization.json").write_bytes(encode(result))
    return result


if __name__ == "__main__":
    import sys
    characterize(Path(sys.argv[1]), Path(sys.argv[2]))
