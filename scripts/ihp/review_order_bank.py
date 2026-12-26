"""Replay a public T12 order-ID locality probe outside the sealed trial matrix."""
import argparse
from pathlib import Path
import sys

import proof_long
from intuiarch.batch import exclusive, persist
from intuiarch.model import judge
from intuiarch.contracts import t12
from intuiarch.protocol import digest, encode, hashes
from intuiarch.session import installed_tools
from intuiarch.evidence import read


def order_bank(spread=False):
    """Rotate eight best bids through partial fills, removal and ID reuse."""
    lane = []
    for seq in range(t12.INCREMENTS):
        if seq < t12.ORDERS:
            slot = seq
            op, qty = t12.ADD, 31
        else:
            turn, symbol = divmod(seq - t12.ORDERS, 8)
            turn %= 24
            slot = 32 * symbol
            if turn == 22:
                op, qty = t12.DELETE, 1
            elif turn == 23:
                op, qty = t12.ADD, 31
            else:
                op, qty = (t12.CANCEL if turn % 2 else t12.TRADE), 1
        # An invertible ID permutation preserves every visible publication.
        oid = slot ^ (slot >> 5) if spread else slot
        symbol, side = slot >> 5, (slot >> 4) & 1
        rank = slot % 16
        price = 7 - min(rank, 6) if not side else 1 + min(rank, 6)
        packet = (0, seq, op, oid, 0, symbol, side, price, qty)
        lane.append((t12.PERIOD * (seq // t12.GROUP) + seq % t12.GROUP, packet))
    return dict(family="many_symbols", seed=0, lanes=[lane, lane.copy()])


def run(rtl, tech, batch, offline=False, spread=False):
    raw = rtl.read_bytes()
    models, _ = judge.views(tech)
    if not offline:
        batch.mkdir(mode=0o700, exist_ok=True, parents=True)
    with exclusive(batch):
        offline = offline or (batch/"report.json").exists()
        plan = batch/"plan.json"
        tools = read(plan)["tools"] if offline else installed_tools()
        key = "order_bank_spread" if spread else "order_bank"
        spec = dict(task="T12", case=key, source=digest(raw), models=hashes(models),
                    script=digest(Path(__file__).read_bytes()), tools=tools,
                    contract=digest(Path(t12.__file__).read_bytes()),
                    judge=digest(Path(judge.__file__).read_bytes()))
        persist(plan, encode(spec), offline)
        with proof_long.resources(batch, offline):
            session = judge.ModelSession(batch, offline)
            row = judge.simulate(session, t12, raw, models, key, order_bank(spread))
            report = dict(task="T12", source=spec["source"], case=key, result=row,
                          budget=session.finish(), plan_sha256=digest(encode(spec)))
        persist(batch/"report.json", encode(report), offline)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("rtl", "tech", "batch"):
        parser.add_argument("--"+arg, type=Path, required=True)
    parser.add_argument("--spread", action="store_true",
                        help="run the matched low-bit permutation in a separate batch")
    parser.add_argument("--offline", action="store_true")
    report = run(**vars(parser.parse_args()))
    sys.stdout.buffer.write(encode(report))
    sys.exit(0 if report["result"]["status"] == "PASS" else 1)
