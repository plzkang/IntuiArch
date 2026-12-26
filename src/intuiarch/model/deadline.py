"""One resumable wall-clock allowance for a complete physical implementation.

The caller owns the directory lock. The immutable start survives interruption.
A terminal record freezes the outcome for both online and offline replay.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
import time

from ..batch import persist
from ..protocol import decode, digest, encode, require, safe_file

LIMIT = 3600
_NS = 1_000_000_000
_START = "backend-start.json"
_FINISH = "backend-clock.json"
_ACTIVE = ContextVar("intuiarch_backend_clock", default=None)


class BackendTimeout(TimeoutError):
    """The backend as a whole exhausted its allowance."""


@dataclass
class _Clock:
    replay: bool
    timed_out: bool
    _elapsed_ns: int
    _start_ns: int = 0
    _resume_ns: int = 0
    _tick_ns: int = 0

    def _left(self):
        if not self.replay:
            # Charge downtime on resume and prevent a wall-clock rollback
            # during this invocation from granting additional tool time.
            now = max(time.time_ns(), self._resume_ns + time.monotonic_ns() - self._tick_ns)
            self._elapsed_ns = max(self._elapsed_ns, now - self._start_ns)
            if self._elapsed_ns >= LIMIT * _NS:
                self.timed_out = True
        return 0 if self.timed_out else (LIMIT * _NS - self._elapsed_ns) / _NS

    def check(self):
        if self._left() <= 0:
            raise BackendTimeout("backend wall-clock budget exhausted")

    def remaining(self, seconds):
        left = self._left()
        if left <= 0:
            raise BackendTimeout("backend wall-clock budget exhausted")
        require(not self.replay, "cannot launch a backend tool during replay")
        require(seconds > 0, "expected a positive tool timeout")
        return min(float(seconds), left)


def check(*, tool_expired=False):
    """Stop a timed route at either the tool limit or the shared deadline."""
    clock = _ACTIVE.get()
    if clock is not None:
        clock.check()
        if tool_expired:
            raise BackendTimeout("backend tool exceeded its time limit")


def remaining(seconds):
    """Limit a subprocess wait. Unrelated calls keep their supplied timeout."""
    clock = _ACTIVE.get()
    return seconds if clock is None else clock.remaining(seconds)


def _record(folder, name):
    data = decode(safe_file(folder, name, 4096))
    require(isinstance(data, dict), "invalid backend time record")
    return data


@contextmanager
def backend_clock(folder: Path, request: dict, offline: bool, *, carried_ns=0):
    """Enter the budget once around all attempts, repairs and gate cases.

    Skip work if timed_out is already true and use evidence only on replay.
    Inspect timed_out again after exit, even if the final tool returned normally.
    Interruptions leave the start intact and propagate to the caller.
    """
    require(_ACTIVE.get() is None, "nested backend clock")
    require(folder.is_dir() and not folder.is_symlink(), "invalid backend directory")
    require(type(carried_ns) is int and 0 <= carried_ns <= LIMIT*_NS, "invalid prior charge")
    binding = digest(encode(request))
    replay = (folder/_FINISH).exists()
    require(not offline or replay, "missing backend completion record")
    existing = replay or (folder/_START).exists()
    start = _record(folder, _START).get("started_ns") if existing else time.time_ns()
    require(type(start) is int and start >= 0, "invalid backend start time")
    initial = dict(request_sha256=binding, limit_seconds=LIMIT, started_ns=start,
                   carried_ns=carried_ns, deadline_ns=start+LIMIT*_NS-carried_ns)
    persist(folder/_START, encode(initial), existing)

    def terminal(elapsed, raised):
        return dict(request_sha256=binding, start_sha256=digest(encode(initial)),
                    elapsed_ns=elapsed, finished_ns=start+elapsed-carried_ns, timeout_raised=raised,
                    timed_out=raised or elapsed >= LIMIT*_NS)

    if replay:
        saved = _record(folder, _FINISH)
        elapsed, raised = saved.get("elapsed_ns"), saved.get("timeout_raised")
        require(type(elapsed) is int and elapsed >= carried_ns and type(raised) is bool,
                "invalid backend completion record")
        persist(folder/_FINISH, encode(terminal(elapsed, raised)), True)
        clock = _Clock(True, saved["timed_out"], elapsed)
    else:
        now = time.time_ns()
        require(now >= start, "backend clock precedes its start")
        clock = _Clock(False, False, carried_ns, start-carried_ns, now, time.monotonic_ns())
        clock._left()

    token = _ACTIVE.set(clock)
    raised = False
    try:
        try:
            yield clock
        except BackendTimeout:
            if replay and not clock.timed_out:
                raise
            clock.timed_out = raised = True
        if not replay:
            clock._left()
            persist(folder/_FINISH, encode(terminal(clock._elapsed_ns, raised)))
    finally:
        _ACTIVE.reset(token)
