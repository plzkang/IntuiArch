"""VCD bit residence, vector names and coalesced samples for the IHP activity window."""
import re


class Bit:
    __slots__ = ("state", "last", "times", "count")

    def __init__(self):
        self.state = "x"
        self.last = self.count = 0
        self.times = dict.fromkeys("01xz", 0)

    def set(self, time, value):
        self.times[self.state] += time - self.last
        if time > 0 and self.state != value and self.state in "01" and value in "01":
            self.count += 1
        self.state, self.last = value, time


def _names(name, width, bounds):
    if not bounds:
        return [name] if width == 1 else [f"{name}[{i}]" for i in reversed(range(width))]
    m = re.fullmatch(r"\[(-?\d+)(?::(-?\d+))?\]", bounds)
    if not m:
        raise ValueError("invalid VCD range")
    left, right = int(m[1]), int(m[2] or m[1])
    if abs(left-right)+1 != width:
        raise ValueError("inconsistent VCD range")
    step = 1 if right >= left else -1
    return [f"{name}[{i}]" for i in range(left, right+step, step)]


def _samples(lines, signals, end):
    """Coalesce changes including those split across repeated #time labels."""
    time, pending = 0, {}
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if line[0] == "#":
            stamp = int(line[1:])
            if stamp < time:
                raise ValueError("VCD timestamps went backwards")
            if stamp != time:
                yield time, pending
                pending.clear()
                if stamp > end:
                    return
                time = stamp
        elif line[0] in "01xXzZ":
            key = line[1:].strip()
            if not key:
                raise ValueError("missing VCD identifier")
            bits = signals.get(key)
            if bits:
                if len(bits) != 1:
                    raise ValueError("scalar change on a vector")
                pending[key] = line[0].lower()
        elif line[0] in "bB":
            value, key = line[1:].split()
            bits = signals.get(key)
            if bits:
                value = value.lower()
                if len(value) > len(bits) or not re.fullmatch("[01xz]+", value):
                    raise ValueError("invalid VCD binary vector")
                pending[key] = value.rjust(len(bits), value[0] if value[0] in "xz" else "0")
        elif not (line in ("$dumpvars", "$dumpall", "$end") or line.startswith("$comment")):
            raise ValueError("unsupported VCD record")
    if time < end:
        raise ValueError("incomplete activity dump")
    yield time, pending
