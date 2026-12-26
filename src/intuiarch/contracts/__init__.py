"""The twelve IntuiArch Model task contracts."""
from importlib import import_module

TASKS = tuple(f"T{i:02}" for i in range(1, 13))


def plugin(task):
    if task not in TASKS:
        raise ValueError("unknown task")
    return import_module("." + task.lower(), __name__)
