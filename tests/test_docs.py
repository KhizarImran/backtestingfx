"""Run the Python examples in the guides and compare what they print."""

import ast
import builtins
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import re
import sys
import tempfile
import types
import unittest
from unittest import mock
import warnings

ROOT = Path(__file__).resolve().parents[1]
URL = "https://raw.githubusercontent.com/KhizarImran/backtestingfx/main/data/EURUSD_1H.csv"
PAGES = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
BLOCK = re.compile(r"^```python\n(.*?)^```\n(?:\n```text\n(.*?)^```)?", re.S | re.M)
# Context7 and readers take one example at a time, so only these may come from an earlier one.
SHARED = {"df", "data", "bt", "stats", "MyStrategy", "SmaCross", "TrailingEntry"}
OPTIONAL = {"sambo": "sambo", "bt.plot(": "plotly"}


class DocsTest(unittest.TestCase):
    def test_examples_run_and_print_what_they_show(self):
        for page in PAGES:
            # Later blocks on a page reuse names from earlier ones, as a reader would.
            # A real module lets worker processes find strategy classes, as in a script.
            module = types.ModuleType("docs_example")
            sys.modules[module.__name__] = module
            self.addCleanup(sys.modules.pop, module.__name__, None)
            text = page.read_text(encoding="utf-8")
            for match in BLOCK.finditer(text):
                code, expected = match.groups()
                if any(word in code and importlib.util.find_spec(package) is None
                       for word, package in OPTIONAL.items()):
                    continue
                line = text.count("\n", 0, match.start()) + 1
                code = code.replace(URL, (ROOT / "data" / "EURUSD_1H.csv").as_posix())
                output, previous = io.StringIO(), os.getcwd()
                with self.subTest(page=page.name, line=line), tempfile.TemporaryDirectory() as folder, \
                        mock.patch("webbrowser.open"), warnings.catch_warnings(), \
                        contextlib.redirect_stdout(output):
                    warnings.simplefilter("ignore")
                    os.chdir(folder)
                    try:
                        exec(compile(code, f"{page.name}:{line}", "exec"), vars(module))
                    finally:
                        os.chdir(previous)
                    if expected is not None:
                        self.assertEqual(output.getvalue(), expected)

    def test_examples_import_and_define_what_they_use(self):
        for page in PAGES:
            text = page.read_text(encoding="utf-8")
            for match in BLOCK.finditer(text):
                defined, used = {*dir(builtins), *SHARED}, set()
                for node in ast.walk(ast.parse(match[1])):
                    if isinstance(node, ast.Name):
                        (used if isinstance(node.ctx, ast.Load) else defined).add(node.id)
                    elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                        defined.add(node.name)
                    elif isinstance(node, ast.arg):
                        defined.add(node.arg)
                    elif isinstance(node, ast.alias):
                        defined.add(node.asname or node.name)
                with self.subTest(page=page.name, line=text.count("\n", 0, match.start()) + 1):
                    self.assertEqual(used - defined, set())

    def test_relative_links_point_at_real_pages_and_headings(self):
        for page in PAGES:
            text = re.sub(r"^```.*?^```", "", page.read_text(encoding="utf-8"), flags=re.S | re.M)
            for target in re.findall(r"\]\((?!https?:)([^)\s]+)\)", text):
                path, _, anchor = target.partition("#")
                linked = (page.parent / path).resolve() if path else page
                with self.subTest(page=page.name, link=target):
                    self.assertTrue(linked.exists())
                    if anchor:
                        headings = re.findall(r"^#+ (.+)$", linked.read_text(encoding="utf-8"), re.M)
                        slugs = [re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headings]
                        self.assertIn(anchor, slugs)


if __name__ == "__main__":
    unittest.main()
