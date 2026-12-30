"""Verify which upstream cases each cross-target mode selects."""
from pathlib import Path
import runpy
import unittest


RUNNER = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/test-cross-library.py"))
filters = RUNNER["filters"]


class CrossLibrary(unittest.TestCase):
    def test_staged_stress_keeps_every_case(self):
        for suite in RUNNER["MODULES"]:
            self.assertEqual(filters(suite, True, True, True), ([], 0))

    def test_prebuilt_core_uses_exact_names(self):
        names = RUNNER["MAX_UNIT_CASES"]
        self.assertEqual(len(set(names)), 6)
        for stress in (True, False):
            args, skipped = filters("coretests", True, stress, False)
            self.assertEqual(args[0], "--exact")
            self.assertEqual(args[1::2], ["--skip"] * skipped)
            self.assertEqual(args[2::2], names + ([] if stress else ["slice::select_nth_unstable"]))
        self.assertEqual(filters("coretests", True, False, True),
                         (["--exact", "--skip", "slice::select_nth_unstable"], 1))

    def test_alloc_stress_includes_both_sorts(self):
        self.assertEqual(filters("alloctests", True, False, False), (["--skip", "sort::"], 438))
        self.assertEqual(filters("alloctests", True, True, False), ([], 0))
