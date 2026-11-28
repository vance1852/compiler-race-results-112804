"""核对源码和场景确实可以按交接约定读取。"""

import json
from pathlib import Path
import shutil
import tempfile
import unittest

from bundle import read_package


class PackageTests(unittest.TestCase):
    def test_original_bytes(self):
        source, scenario = read_package("examples")
        self.assertEqual(source, Path("examples/source.txt").read_bytes())
        self.assertEqual(scenario, json.loads(Path("examples/scenario.json").read_bytes()))

    def test_changed_scenario(self):
        with tempfile.TemporaryDirectory() as directory:
            copied = Path(directory) / "examples"
            shutil.copytree("examples", copied)
            path = copied / "scenario.json"
            path.write_bytes(path.read_bytes() + b"\n")
            with self.assertRaisesRegex(ValueError, "scenario.json"):
                read_package(copied)
