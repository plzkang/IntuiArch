"""Validate Model RTL and extract declared ports and public diagnostics."""
import re

from .protocol import check_rtl, encode, require


def ports(plugin):
    # Only parse the simple, trusted public headers. Let Yosys parse submissions.
    header = plugin.SPEC.split("module " + plugin.TOP + "(", 1)[1].split(");", 1)[0]
    expected = {}
    for field in header.split(","):
        m = re.fullmatch(r"(?:(input|output)\s+(?:wire\s+)?(?:\[(\d+):0\]\s+)?)?(\w+)", field.strip())
        require(m, "unsupported public port declaration")
        if m[1]:
            shape = m[1], int(m[2] or 0) + 1
        expected[m[3]] = shape
    return expected


def validate_rtl(raw):
    check_rtl(raw)
    text = re.sub(r"//[^\n]*|/\*.*?\*/", " ", raw.decode(), flags=re.S)
    require(not re.search(r'["`\\]|\b(initial|final|specify|primitive|interface|import|export)\b'
                          r'|\(\*\s*[a-zA-Z_]', text), "need standalone synthesizable RTL")


def failure(status, detail):
    return dict(status=status, detail=detail, cycles=0, work=0)


def tool_failure(result, default):
    diagnostic = result.describe().get("diagnostic", "")
    if result.status == "timeout":
        return failure("BUDGET_EXCEEDED", "EDA tool timeout")
    if result.code < 0:
        return failure("INFRA_ERROR", f"tool stopped by signal {-result.code}")
    return failure(default, diagnostic or "tool did not produce the required output")


def feedback(report):
    # Do not send the solver any evidence paths, task internals or private inputs.
    return encode({k: v for k, v in report.items() if k in ("status", "detail", "cases")}).decode()[:4500]
