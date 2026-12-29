"""Resident publication accounting requires no compiler or running daemon."""
import argparse
import json
import subprocess
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch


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

    def test_lifetime_waits_for_last_prewrite_and_counts_unused_work(self):
        stats = dict(enabled=True, busy=False, completed_images=3, completed_bytes=12288,
                     published_images=2, published_bytes=8192, failed_attempts=1)
        replies = [dict(pid=7, prewrite=dict(stats, busy=True, completed_images=2)),
                   dict(pid=7, prewrite=stats)]
        with patch.object(subprocess, "run", side_effect=[
                subprocess.CompletedProcess([], 0, json.dumps(reply)) for reply in replies]) as run:
            result = resident["prewrite_lifetime"]({"RUSTLE_PREWRITE": "1"}, 7)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(result["unused_completed_bytes"], 4096)
        self.assertEqual(result["unused_completed_images"], 1)
        self.assertEqual(result["failed_attempts"], 1)
        self.assertNotIn("pid", result)

    def test_lifetime_rejects_restarts_and_inconsistent_status(self):
        stats = dict(enabled=True, busy=False, completed_images=1, completed_bytes=4096,
                     published_images=1, published_bytes=4096, failed_attempts=0)
        for reply in (dict(pid=8, prewrite=stats), dict(pid=7),
                      dict(pid=7, prewrite=dict(stats, enabled=False)),
                      dict(pid=7, prewrite=dict(stats, published_bytes=8192)),
                      dict(pid=7, prewrite=dict(stats, completed_images=False))):
            with self.subTest(reply=reply), patch.object(subprocess, "run") as run:
                run.return_value.stdout = json.dumps(reply)
                with self.assertRaises(RuntimeError):
                    resident["prewrite_lifetime"]({"RUSTLE_PREWRITE": "1"}, 7)
        with patch.object(subprocess, "run") as run:
            run.return_value.stdout = '{"pid": 7}'
            self.assertIsNone(resident["prewrite_lifetime"]({"RUSTLE_PREWRITE": "0"}, 7))
