"""Resident publication accounting requires no compiler or running daemon."""
import argparse
from pathlib import Path
import runpy
import unittest


resident = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/bench-resident-edits.py"))
summary = resident["bench"]["link_summary"]


class ResidentStats(unittest.TestCase):
    def test_preparation_counts_only_the_consuming_hit(self):
        legacy = dict(patch_bytes=2, copied_bytes=4096, cloned_bytes=0)
        prepared = dict(legacy, copied_bytes=0, prepared_bytes=4096)
        cloned = dict(legacy, copied_bytes=0, cloned_bytes=8192, prepared_bytes=0)
        result = summary([legacy, prepared, cloned])
        self.assertEqual(result["prepared_hits"], 1)
        self.assertEqual(result["median_bytes_per_hit"]["prepared_bytes"], 0)
        self.assertEqual(result["total_bytes_on_hits"],
                         dict(patch_bytes=6, copied_bytes=4096, cloned_bytes=8192, prepared_bytes=4096))
        self.assertEqual(summary([]), {"prepared_hits": 0})
        for invalid in (-1, True, "4096"):
            with self.assertRaises(RuntimeError):
                summary([dict(legacy, prepared_bytes=invalid)])

    def test_only_paired_synchronized_timing_run_in_perf_ci(self):
        ref = "refs/heads/ci/perf-example"
        opts = argparse.Namespace(prewrite=False, timings=True, no_sync=False, n=10)
        runs = resident["comparisons"](opts, ref)
        self.assertEqual([(r.prewrite, r.no_sync, r.n) for r in runs],
                         [(False, False, 10), (True, False, 10)])
        self.assertEqual(resident["comparisons"](opts, "refs/heads/main"), [opts])
        for override in (dict(no_sync=True), dict(timings=False), dict(prewrite=True)):
            other = argparse.Namespace(**{**vars(opts), **override})
            self.assertEqual(resident["comparisons"](other, ref), [other])
