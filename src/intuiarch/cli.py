"""Command-line entry point for IntuiArch Model."""
import argparse
import json
import subprocess
import sys

from . import __version__
from .model import cli as model_cli


def cli():
    parser = argparse.ArgumentParser(
        prog="intuiarch",
        description="Evaluate microarchitectural design in SystemVerilog. "
                    "Start with 'intuiarch model spec T03' to read a task without a model account.",
    )
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    model_cli.register(commands.add_parser("model", help="evaluate models on 12 RTL tasks with post-route PPA"))
    return parser


def dispatch(args):
    return model_cli.dispatch(args)


def main():
    args = cli().parse_args()
    try:
        output = dispatch(args)
        print(json.dumps(output, ensure_ascii=False, allow_nan=False, indent=2))
        return 0
    except (ValueError, OSError, KeyError, TypeError, EOFError, subprocess.SubprocessError) as e:
        print(json.dumps(dict(error=str(e))), file=sys.stderr)
        return 2
