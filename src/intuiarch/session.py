"""Tool versions, command results and the replay ledger."""
from dataclasses import dataclass
from pathlib import Path
import shutil
import subprocess

from .protocol import ProtocolError, decode, digest, encode, require


def installed_tools():
    versions = {}
    for program in ("iverilog", "vvp", "yosys"):
        exe = shutil.which(program)
        if not exe:
            raise ProtocolError(f"missing executable {program}")
        result = subprocess.run([exe, "-V"], capture_output=True, timeout=10)
        require(result.returncode == 0, f"cannot identify {program}")
        versions[program] = (result.stdout or result.stderr).decode(errors="replace").splitlines()[0]
    return versions


@dataclass
class Output:
    status: str
    code: int
    stdout: bytes
    stderr: bytes
    artifact: bytes

    def describe(self):
        result = dict(status=self.status)
        if self.status != "pass":
            message = (self.stderr or self.stdout).decode(errors="replace").strip()
            result.update(exit_code=self.code, diagnostic=message[-1200:])
        return result


class Ledger:
    def __init__(self, root, replay=False):
        self.root = Path(root)
        self.replay = replay
        self.records = []
        self.evidence = self.root / "evidence"
        self.ledger = self.root / "commands.json"
        if replay:
            require(self.evidence.is_dir() and not self.evidence.is_symlink(), "missing evidence")
            self.original = decode(self.ledger.read_bytes())
        else:
            self.evidence.mkdir()

    def finish(self):
        if self.replay:
            require(len(self.records) == len(self.original), "extra command")
        else:
            self.ledger.write_bytes(encode(self.records))
        return dict(commands=len(self.records), command_digest=digest(encode(self.records)),
                    tool_seconds=round(sum(row["seconds"] for row in self.records), 6))
