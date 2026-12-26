"""Dimensionless Model points derived exclusively from the published contracts."""
from math import exp, fsum, log

from ..contracts import plugin
from ..protocol import require

PROTOCOL = "intuiarch.contract-scale/v1"


def contract(task):
    """Freeze the cycle allowance for each complete measured work window."""
    p = plugin(task)
    if task == "T09":
        # Both YUV 4:2:0 frames count towards the deadline. Work is luma only.
        windows = {family: p.CYCLES_PER_PIXEL * p._count({"width": width}) + 8192
                   for family, width in zip(p.FAMILIES, p._WIDTH, strict=True)}
    else:
        if task == "T01":
            cycles = p._LIMIT
        elif task == "T05":
            cycles = p.pins.MAX_CYCLES  # Saturated pass only.
        elif task == "T10":
            cycles = p.detector.LIMIT
        elif task == "T11":
            cycles = 2 * p.radar.LIMIT  # Per-frame allowance, two frames.
        else:
            cycles = p.LIMIT
        windows = dict.fromkeys(p.FAMILIES, cycles)
    return dict(protocol=PROTOCOL, task=task, cycles=windows, area_um2=1_000_000, power_w=0.001)


def points(scale, area, families, alpha):
    """Map one passing route to [0,100]. Inputs have passed PPA validation.

    T / T0 = (work * Hz / actual cycles) / (work * Hz / allowed cycles).
    This makes the ratio invariant to the units of work. Average in log space
    before applying the bounded map once to the joint ratio.
    """
    windows = scale["cycles"]
    require(families.keys() == windows.keys(), "scale workload mismatch")
    log_ratio = fsum(
        alpha * log(windows[name] / families[name]["cycles"])
        + 0.5 * (log(scale["power_w"]) - log(families[name]["power"]))
        for name in sorted(windows)
    ) / len(windows) + 0.5 * (log(scale["area_um2"]) - log(area))
    if log_ratio >= 0:
        return 100 / (1 + exp(-log_ratio))
    ratio = exp(log_ratio)
    return 100 * ratio / (1 + ratio)


def bounds(rows):
    """Conservative limits, preserving every observed checkpoint and its weight."""
    def endpoint(point, missing):
        return missing if point["score"] is None else point["score"]

    return [fsum((0.25 * endpoint(row["C0"], missing) + 0.75 * endpoint(row["C4"], missing))
                 / len(rows) for row in rows) for missing in (0, 100)]
