"""Correlate watcher outcomes and anonymous phase records without a live compiler."""
import json
import os
from pathlib import Path
import runpy
from types import SimpleNamespace
import unittest


script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/bench-resident-edits.py"))
summary = script["timing_summary"]


def timing(ms, phase="backend_link"):
    return json.dumps(dict(phase=phase, elapsed_ns=ms * 1_000_000, path="/private/source"))


def link(ms, prepared=True):
    return dict(hit=True, prepared_bytes=1024 if prepared else 0,
                link_setup_ns=0, link_exchange_ns=ms * 1_000_000,
                output="/private/output")


class ResidentTimingTests(unittest.TestCase):
    def test_outcome_records_only_measured_edits(self):
        records = []
        for ms in (500, 12, 25):
            read, write = os.pipe()
            with os.fdopen(read, "rb") as source, os.fdopen(write, "w") as writer:
                writer.write('rustle: resident compiler status 0\n'
                             'rustle-leaves: {}\n'
                             'rustle: {"backend":"cranelift","rattle_functions":1,'
                             '"llvm":false,"llvm_items":0}\n'
                             f'rustle-timing: {timing(ms)}\n'
                             'result=42\n'
                             'rustle: cargo run exit status: 0, waiting for edits\n')
                writer.flush()
                script["outcome"](SimpleNamespace(stdout=source), "run", "42",
                                  None if ms == 500 else records)
        stats = summary([18, 28], records, [link(3), link(4, False)], True)
        self.assertEqual(stats["phases"]["backend_link"],
                         dict(samples=2, median_ms=18.5, p95_ms=25))

    def test_misses_preserve_edit_alignment(self):
        # Execution order is deliberately different from elapsed-time order.
        stats = summary([80, 95, 40, 110],
                        [[timing(5)], [timing(2)], [timing(7)],
                         [timing(3), timing(6), timing(1, "quick_compile")]],
                        [link(70), {"hit": False}, link(15), link(4, False)], True)
        self.assertNotIn("/private", json.dumps(stats))
        self.assertEqual(stats["phases"]["link_exchange"],
                         dict(samples=3, median_ms=15, p95_ms=70))
        self.assertEqual(stats["phases"]["quick_compile"]["samples"], 1)
        self.assertEqual(stats["p95_edit"], dict(
            edit=4, elapsed_ms=110, publication="prepared_miss",
            phases_ms=dict(backend_link=9, quick_compile=1, link_setup=0, link_exchange=4)))
        groups = stats["by_publication"]
        self.assertEqual(groups["prepared_hit"]["samples"], 2)
        self.assertEqual(groups["prepared_hit"]["median_ms"], 60)
        self.assertEqual(groups["prepared_hit"]["phases"]["backend_link"]["p95_ms"], 7)
        self.assertEqual(groups["prepared_miss"]["samples"], 1)
        self.assertEqual(groups["prepared_miss"]["p95_ms"], 110)
        self.assertEqual(groups["delta_miss"]["samples"], 1)
        self.assertNotIn("link_exchange", groups["delta_miss"]["phases"])

    def test_conditioned_nearest_rank_and_empty_groups(self):
        edits = list(range(20, 0, -1))
        stats = summary(edits, [[timing(i)] for i in edits], [link(i) for i in edits], True)
        self.assertEqual(stats["p95_edit"]["edit"], 2)
        groups = stats["by_publication"]
        self.assertEqual(groups["prepared_hit"]["p95_ms"], 19)
        self.assertEqual(groups["prepared_hit"]["phases"]["link_exchange"]["p95_ms"], 19)
        self.assertEqual(groups["prepared_miss"], dict(samples=0))
        self.assertEqual(groups["delta_miss"], dict(samples=0))

    def test_baseline_is_not_a_failed_preparation(self):
        stats = summary([10], [[timing(1)]], [link(2, False)], False)
        self.assertEqual(stats["p95_edit"]["publication"], "baseline")
        self.assertNotIn("by_publication", stats)

    def test_reject_unmatched_or_invalid_measurements(self):
        with self.assertRaises(RuntimeError):
            summary([10], [[timing(1)]], [], True)
        for lines in ([], [timing(-1)], [timing(1, "/private/phase")]):
            with self.assertRaises(RuntimeError) as error:
                summary([10], [lines], [link(2)], True)
            self.assertNotIn("/private", str(error.exception))
        with self.assertRaises(RuntimeError):
            summary([10], [[timing(1)]], [link(-1)], True)
