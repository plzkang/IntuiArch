"""Atomic evidence files and exclusive access to batch directories."""
from contextlib import contextmanager
import fcntl
import os
import tempfile

from .protocol import require


def persist(path, data, verify=False):
    """Publish a complete file atomically. Never replace a recorded, different result."""
    require(not path.is_symlink(), f"redirected output {path.name}")
    if path.exists() or verify:
        require(path.is_file() and path.stat().st_size == len(data) and path.read_bytes() == data,
                f"missing or changed {path.name}")
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    os.replace(tmp.name, path)


@contextmanager
def exclusive(directory):
    require(directory.is_dir() and not directory.is_symlink(), "invalid results directory")
    descriptor = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(descriptor)
