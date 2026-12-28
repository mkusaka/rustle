"""Keep captured output out of CI diagnostics."""
import json
from pathlib import Path
import runpy
import subprocess
import unittest

audit = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/verify-cranelift.py"))


class Summary(unittest.TestCase):
    def test_failure(self):
        result = subprocess.CompletedProcess(
            [], 101,
            "running 3 tests\ntest vec::push ... FAILED\ntest secret ... FAILED\n"
            "test path/to/file ... FAILED\npanic payload",
            "private message: overflowed its stack\nSIGABRT")
        reference = [("vec::push", "ok"), ("path/to/file", "ok")]
        self.assertEqual(json.loads(audit["failure_summary"](result, reference)), {
            "exit": 101, "failed": 3, "tests": ["vec::push"],
            "stages": ["tests", "abort", "stack_overflow"],
        })

    def test_compiler(self):
        result = subprocess.CompletedProcess([], 1, "", "could not compile private crate")
        self.assertEqual(json.loads(audit["failure_summary"](result)), {
            "exit": 1, "failed": 0, "tests": [], "stages": ["compiler"],
        })
