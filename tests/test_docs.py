"""Check localized guides against the commands and contracts they document."""
from pathlib import Path
import json
import shlex
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
MODEL = DOCS / "model"


def blocks(text):
    return re.findall(r"^~~~(\w+)\n(.*?)^~~~$", text, re.MULTILINE | re.DOTALL)


def shape(text):
    return [line.split(" ", 1)[0] for line in text.splitlines() if line.startswith("#")]


def links(text):
    return re.findall(r"\[[^]]*\]\(([^)]+)\)", text)


def normalized(link):
    return link.replace(".zh-CN.md", ".md").replace(".zh-CN.svg", ".svg")


def quantities(text):
    return sorted(re.findall(r"\d+(?:[,.]\d+)*%?", text))


class Docs(unittest.TestCase):
    def test_score_chart_in_readmes(self):
        chart = DOCS / "assets" / "model-scores.png"
        self.assertTrue(chart.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
        guides = [*ROOT.glob("README*.md"), *DOCS.rglob("README*.md"),
                  *(ROOT / "scripts").rglob("README*.md")]
        for path in guides:
            with self.subTest(guide=path.relative_to(ROOT)):
                images = re.findall(r"!\[[^\]]+\]\(([^)]+)\)", path.read_text())
                self.assertEqual(sum((path.parent / link).resolve() == chart for link in images), 1)

    def test_guides(self):
        folders = (ROOT, DOCS, MODEL)
        originals = sorted(p for folder in folders for p in folder.glob("*.md")
                           if not p.name.endswith(".zh-CN.md"))
        wanted = set()
        for path in originals:
            with self.subTest(guide=str(path.relative_to(ROOT))):
                translated = path.with_suffix(".zh-CN.md")
                wanted.add(translated)
                en, zh = path.read_text(), translated.read_text()
                self.assertEqual(shape(en), shape(zh))
                self.assertEqual(blocks(en), blocks(zh))
                self.assertEqual(sorted(re.findall(r"\x60([^\x60]+)\x60", en)),
                                 sorted(re.findall(r"\x60([^\x60]+)\x60", zh)))
                self.assertEqual([normalized(t) for t in links(en)], [normalized(t) for t in links(zh)])
                self.assertEqual(len(en.splitlines()), len(zh.splitlines()))
                for line, other in zip(en.splitlines(), zh.splitlines(), strict=True):
                    self.assertEqual(line.count("|"), other.count("|"), line)
                    self.assertEqual(quantities(line), quantities(other), line)
        notes = {MODEL / f"{task}.zh-CN.md" for task in ("T03", "T07", "T12")}
        self.assertEqual(wanted | notes, {p for d in folders for p in d.glob("*.zh-CN.md")})

    def test_links(self):
        for path in [*ROOT.glob("README*.md"), *DOCS.rglob("*.md"), *(ROOT / "scripts").rglob("*.md")]:
            for link in links(path.read_text()):
                if not link.startswith("https://"):
                    target = (path.parent / link.split("#")[0]).resolve()
                    self.assertTrue(target.is_relative_to(ROOT) and target.is_file(), (path, link))

    def test_model_examples(self):
        from intuiarch.cli import cli
        from intuiarch.model import control, providers
        parser = cli()
        for path in [ROOT / "README.md", *MODEL.glob("*.md")]:
            with self.subTest(guide=path.name):
                for lang, code in blocks(path.read_text()):
                    if lang == "sh":
                        for line in code.replace("\\\n", " ").splitlines():
                            if line.startswith("intuiarch "):
                                argv = shlex.split(re.split(r" [|>] ", line)[0])
                                self.assertEqual(parser.parse_args(argv[1:]).cmd, "model")
                    if lang == "json" and path.name.startswith("providers"):
                        providers.parse(json.loads(code))
                    if lang == "json" and path.name.startswith("scoring"):
                        control.policies(1.0, json.loads(code), None)
        for suffix in (".md", ".zh-CN.md"):
            catalog = (MODEL / ("tasks" + suffix)).read_text()
            self.assertEqual(re.findall(r"contracts/(t[0-9]+)\.py", catalog),
                             [task.lower() for task in control.TASKS])
