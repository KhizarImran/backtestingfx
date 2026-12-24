"""Every public name must have a description, and the type file must match the engine."""

import ast
import inspect
from pathlib import Path
import unittest

import backtestingfx
from backtestingfx import _backtestingfx, compat, lib


def members(cls):
    for name, value in vars(cls).items():
        if not name.startswith("_") and (callable(value) or isinstance(value, property)
                                         or inspect.isdatadescriptor(value)):
            yield name, value


class ApiHelpTest(unittest.TestCase):
    def test_every_public_name_has_a_description(self):
        self.assertTrue(backtestingfx.__doc__ and compat.__doc__ and lib.__doc__)
        for module in (backtestingfx, compat, lib):
            for name in module.__all__:
                item = getattr(module, name)
                with self.subTest(module=module.__name__, name=name):
                    self.assertTrue(item.__doc__)
                if inspect.isclass(item):
                    for member, value in members(item):
                        with self.subTest(module=module.__name__, name=f"{name}.{member}"):
                            self.assertTrue(value.__doc__)

    def test_type_file_matches_the_compiled_engine(self):
        path = Path(backtestingfx.__file__).with_name("_backtestingfx.pyi")
        classes = {node.name: node for node in ast.parse(path.read_text(encoding="utf-8")).body
                   if isinstance(node, ast.ClassDef)}
        compiled = {name: item for name, item in vars(_backtestingfx).items() if inspect.isclass(item)}
        self.assertEqual(set(classes), set(compiled))
        for name, node in classes.items():
            described = {item.name: ast.get_docstring(item) for item in node.body
                         if isinstance(item, ast.FunctionDef) and not item.name.startswith("_")}
            actual = {member: inspect.getdoc(value) for member, value in members(compiled[name])}
            with self.subTest(name=name):
                self.assertEqual(ast.get_docstring(node), inspect.getdoc(compiled[name]))
                self.assertEqual(described, actual)


if __name__ == "__main__":
    unittest.main()
