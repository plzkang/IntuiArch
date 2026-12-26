"""Allow long-running public witness simulations on a shared CPU.

This is an optional standalone runner for non-entrant engineering designs. It
never changes a DUT cycle budget, stimulus, simulator command, or comparison.
Each actual tool limit is also committed in the ModelSession ledger.
"""
from contextlib import contextmanager
import argparse
from pathlib import Path
import sys

import proof_functional
from intuiarch.batch import persist
from intuiarch.model import judge
from intuiarch.protocol import digest, encode

SECONDS = 1200


@contextmanager
def resources(batch, offline):
    if not offline:
        batch.mkdir(parents=True,exist_ok=True,mode=0o700)
    spec = dict(seconds=SECONDS, script=digest(Path(__file__).read_bytes()), scope="public proof only")
    persist(batch/"resources.json",encode(spec),offline)
    original = judge.TIMEOUT
    try:
        judge.TIMEOUT = SECONDS
        yield
    finally:
        judge.TIMEOUT = original


def run(task, rtl, tech, batch, offline=False):
    with resources(batch, offline):
        return proof_functional.run(task,rtl,tech,batch,offline=offline)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=proof_functional.TASKS)
    for arg in ("rtl","tech","batch"):
        parser.add_argument("--"+arg,type=Path,required=True)
    parser.add_argument("--offline",action="store_true")
    summary=run(**vars(parser.parse_args()))
    sys.stdout.buffer.write(encode(summary))
    sys.exit(0 if summary["status"]=="PASS" else 1)
