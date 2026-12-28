import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from rustle.codegen import lower, validate_calls
from rustle.daemon import Cache
from rustle.engine import Rattle

RATTLE = shutil.which(os.getenv("RUSTLE_RATTLE", "rattle"))


def function(*instructions):
    return json.dumps(dict(args=0, locals=["u8", "u8"], blocks=[instructions]))


class Codegen(unittest.TestCase):
    def test_invalid_input(self):
        for instr in (["const", 0, 256], ["const", 1, -1], ["copy", 0, 2],
                      ["mul", 0, 1, 0], ["jump", 0], ["const", 0, True]):
            with self.subTest(instr=instr), self.assertRaises(ValueError):
                lower("entry", function(instr, ["return", 0]))
        for data in ("{", function(["jump", 1]), function(["const", 0, 1])):
            with self.assertRaises(ValueError):
                lower("entry", data)

    @unittest.skipUnless(RATTLE, "Rattle required")
    def test_wrapping_arithmetic(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "program"
            for op, a, b, expected in [("add", 255, 2, 1), ("sub", 0, 1, 255)]:
                value = function(["const", 0, a], ["const", 1, b],
                                 [op, 0, 0, 1], ["return", 0])
                Cache(lower, Rattle(RATTLE, False)).build("test", {"entry": value}, output)
                self.assertEqual(subprocess.run([output], timeout=5).returncode, expected)

    def test_reject_incompatible_manifest(self):
        caller = json.loads(function(["call", 0, "callee", [], 0]))
        graph = dict(version=1, entry="entry", functions={"entry": caller})
        with self.assertRaisesRegex(ValueError, "unresolved"):
            validate_calls(graph)
        graph["functions"]["callee"] = dict(args=0, locals=["bool"], blocks=[])
        with self.assertRaisesRegex(ValueError, "incompatible"):
            validate_calls(graph)
        graph["version"] = 2
        with self.assertRaisesRegex(ValueError, "version"):
            validate_calls(graph)
