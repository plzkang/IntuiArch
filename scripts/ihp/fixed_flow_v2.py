"""Run the second common physical procedure without altering v1 or its evidence."""
import importlib.util
from pathlib import Path

from intuiarch.model.macro import file_sha

HERE = Path(__file__).resolve().parent


def _worker():
    # A separate namespace pins the version and its Tcl once, including
    # for replay. Keep v1 intact so both archives can be audited together.
    spec = importlib.util.spec_from_file_location("common_worker_v2", HERE/"fixed_flow.py")
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    worker.BASE = HERE/"fixed2/route.tcl"
    worker.PROTOCOL = "intuiarch.common-implementation/2"
    shared = worker.sources

    def sources():
        return {**shared(), "revision_driver": file_sha(Path(__file__))}

    worker.sources = sources
    return worker


engine = _worker()


if __name__ == "__main__":
    engine.main()
