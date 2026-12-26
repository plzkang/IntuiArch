"""Common implementation v3 with a supply audit on each completed route."""
import importlib.util
from pathlib import Path

from intuiarch.model.macro import file_sha
import supply

HERE = Path(__file__).resolve().parent


def _worker():
    spec = importlib.util.spec_from_file_location("common_worker_v3", HERE/"fixed_flow.py")
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    worker.BASE = HERE/"fixed3/route.tcl"
    worker.PROTOCOL = "intuiarch.common-implementation/3"
    shared_sources = worker.sources
    shared_attempt = worker.attempt

    def sources():
        return {**shared_sources(), "revision_driver": file_sha(Path(__file__)),
                "supply_audit": file_sha(Path(supply.__file__))}

    def attempt(folder, task, rtl, tech, route, lock, step, offline):
        point = shared_attempt(folder, task, rtl, tech, route, lock, step, offline)
        # A failed supply audit blocks qualification before selecting a
        # retry, starting power measurements or accepting cached evidence.
        if point["status"] == "PASS":
            supply.verify(folder/"build", tech, point["macros"])
        return point

    worker.sources = sources
    worker.attempt = attempt
    return worker


engine = _worker()


if __name__ == "__main__":
    engine.main()
