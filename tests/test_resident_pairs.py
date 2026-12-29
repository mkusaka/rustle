"""Exercise repeated resident comparisons without a compiler or a daemon."""
import argparse
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import runpy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


script = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/bench-resident-edits.py"))


class ResidentPairTests(unittest.TestCase):
    def test_even_repetitions(self):
        for value in ("-2", "0", "1", "3"):
            with self.assertRaises(argparse.ArgumentTypeError):
                script["paired_runs"](value)
        self.assertEqual(script["paired_runs"]("4"), 4)

    def test_deltas_match_source_positions_before_aggregation(self):
        summary = script["paired_summary"]([
            {"llvm": [10, 90, 20], "resident-watch": [9, 80, 28]},
            {"llvm": [50, 10, 30], "resident-watch": [52, 15, 31]},
        ])
        # LLVM first: -1, 8, 5. Watcher first: -10, 2, 1.
        self.assertEqual(summary["resident_minus_llvm"], dict(samples=6, median_ms=1.5, p95_ms=8))
        self.assertEqual(summary["delta_by_first_mode"]["llvm"]["median_ms"], 5)
        self.assertEqual(summary["delta_by_first_mode"]["resident-watch"]["median_ms"], 1)
        self.assertEqual(summary["run_median_delta_ms"], [-1, 2])
        self.assertEqual(summary["run_median_delta_stdev_ms"], 2.121)

    def simulate(self, count):
        measure = script["measure"]
        order, folders = [], []
        opts = SimpleNamespace(paired_runs=count, n=3, host=Path("."), portable=Path("."),
                               no_sync=False, prewrite=False, timings=False)

        def stock(case, mode, env, step, trace):
            order.append((mode, step))
            return {"ms": 10}

        def launch(command, *, env, **kwargs):
            trace = Path(env["RUSTLE_LINK_TRACE"])
            folders.append(trace.parent)
            trace.write_text('{"hit": false}\n' * (opts.n + 1))
            return SimpleNamespace(step=0, poll=lambda: 0, wait=lambda timeout: None)

        def outcome(proc, *args):
            order.append(("resident-watch", proc.step))
            proc.step += 1
            return 9_000_000

        output = io.StringIO()
        with patch.dict(script["bench"], run=stock), patch.dict(
            measure.__globals__, subprocess=Mock(Popen=launch), outcome=outcome,
            environment=lambda *args: {}, daemon_status=lambda env: {"pid": 1},
            prewrite_lifetime=lambda *args: None, time=SimpleNamespace(monotonic_ns=lambda: 0),
        ), redirect_stdout(output):
            measure(opts, "std")
        self.assertEqual(len(set(folders)), count)
        self.assertTrue(all(not folder.exists() for folder in folders))
        return order, [json.loads(line) for line in output.getvalue().splitlines()]

    def test_default_rows_and_counterbalanced_cold_and_edit_order(self):
        single, rows = self.simulate(1)
        self.assertEqual([row["mode"] for row in rows], ["llvm", "resident-watch"])
        self.assertNotIn("paired_run", rows[0])
        self.assertNotIn("sync", rows[0])
        self.assertEqual(single[:4], [("resident-watch", 0), ("llvm", 0),
                                      ("llvm", 1), ("resident-watch", 1)])
        repeated, rows = self.simulate(2)
        self.assertEqual(repeated[:8], single)
        self.assertEqual(repeated[8:], [single[i ^ 1] for i in range(8)])
        self.assertEqual([row["paired_run"] for row in rows[:-1]], [1, 1, 2, 2])
        self.assertEqual(rows[-1]["mode"], "paired")
        self.assertEqual(rows[-1]["resident_minus_llvm"], dict(samples=6, median_ms=-1, p95_ms=-1))
