"""Shared test vector utilities for the SIMT, GQA and ray-query bus."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from intuiarch.contracts.t02_04_bus import Peer, Tick, TAIL, ready
from intuiarch.interface import ports


class Trace:
    def __init__(self, case):
        self.peer = Peer(case)
        self.events = []

    def step(self, read=None, event=None, done=False):
        if read:
            while not ready(len(self.events)):
                self.step()
        response = self.peer.advance(len(self.events), read)
        self.events.append(Tick(read, response[0] if response else None, event, done))

    def drain(self):
        while self.peer.pending:
            self.step()

    def finish(self):
        self.drain()
        self.step(done=True)
        return self.events + [Tick()]*TAIL


def bridge(module, case, events):
    header = module.SPEC[module.SPEC.index("module " + module.TOP + "("):].split(");")[0] + ");"
    width = ports(module)["event_data"][1]
    vector = []
    for i, tick in enumerate(events):
        if not (tick.read or tick.done or tick.event is not None):
            continue
        tag, addr = tick.read or (0, 0)
        vector.append(f"{i}: p={{1'b{int(bool(tick.read))},6'd{tag},16'd{addr},"
                      f"1'b{int(tick.event is not None)},{width}'h{tick.event or 0:x},"
                      f"1'b{int(tick.done)}}};")
    source = header + f"""
      reg [{width+24}:0] p;
      assign {{read_valid,tag,addr,event_valid,event_data,done}}=p;
      assign cfg_addr=0;
      integer t;
      always @(posedge clk) if (rst) t<=0; else t<=t+1;
      always @* begin
        case (t)
          {" ".join(vector)}
          default: p=0;
        endcase
      end
    endmodule
    """
    with TemporaryDirectory() as tmp:
        Path(tmp, "tb.sv").write_text(source + module.drive(case))
        subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", "sim", "tb.sv"],
                       cwd=tmp, check=True, timeout=20)
        output = subprocess.check_output(["vvp", "sim"], cwd=tmp, text=True, timeout=20)
    return module.observe(output)
