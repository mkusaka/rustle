"""Exercise native LCOV and JSON output from binary coverage records."""
import json
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "tools/coverage.py"
lcov = runpy.run_path(str(SCRIPT))["lcov"]


def record(start, low, last, high, hits, name=b"src/main.rs"):
    data = struct.pack("<5Q", start, low, last, high, len(name)) + name
    data += bytes(-len(data) % 8)
    return struct.pack("<QQ", hits, 16 + len(data)) + data


class LcovSegments(unittest.TestCase):
    def report(self, *spans):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "regions.test").write_bytes(b"".join(record(*span) for span in spans))
            return list(lcov(folder))

    def test_wrapped_region_survives_until_inner_scope_closes(self):
        report = self.report((3, 5, 5, 8, 0), (1, 0, 6, 1, 7))
        self.assertEqual(report, [
            "SF:src/main.rs", "DA:1,7", "DA:2,7", "DA:3,7",
            "DA:4,0", "DA:5,0", "DA:6,7", "LF:6", "LH:4", "end_of_record",
        ])

    def test_shared_start_and_distinct_entries(self):
        report = self.report((2, 3, 5, 7, 9), (2, 3, 4, 5, 0), (3, 7, 3, 8, 2),
                             (3, 1, 3, 6, 3), (3, 1, 3, 6, 1))
        self.assertEqual(report[1:5], ["DA:2,0", "DA:3,4", "DA:4,0", "DA:5,9"])

    def test_exclusive_end_and_gaps(self):
        report = self.report((1, 0, 6, 0, 3), (2, 2, 5, 0, 1), (100, 0, 100, 4, 0))
        self.assertEqual(report[1:7], [
            "DA:1,3", "DA:2,3", "DA:3,1", "DA:4,1", "DA:5,3", "DA:100,0",
        ])

    def test_crossing_spans_do_not_reactivate_expired_parent(self):
        report = self.report((2, 0, 4, 3, 6), (3, 2, 5, 1, 1))
        self.assertEqual(report[1:6], ["DA:2,6", "DA:3,6", "DA:4,1", "DA:5,1", "LF:4"])

    def test_json_source_spans_and_short_circuit_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            src = folder / "src"
            src.mkdir()
            source = src / "expr.rs"
            source.write_text("α && b\n")
            other = folder / "private.rs"
            other.touch()
            path = bytes(source)
            data = b"".join([
                record(1, 0, 1, 7, 3, path),
                record(1, 3 << 62, 1, 7, 3, path + b"\0expr::both"),
                record(1, 1 << 62, 1, 2, 0, path),
                record(1, 2 << 62, 1, 2, 3, path),
                record(1, (1 << 62) | 6, 1, 7, 0, path),
                record(1, (2 << 62) | 6, 1, 7, 0, path),
                record(1, 0, 1, 1, 10, bytes(other)),
            ])
            (folder / "sample").write_bytes(data)
            workload = """import os
from pathlib import Path
for kind in ('RUSTFLAGS', 'RUSTDOCFLAGS'):
    flags = os.environ['CARGO_ENCODED_' + kind].split(chr(31))
    assert '-Zcoverage-options=condition' in flags
for run in ('one', 'two'):
    (Path(os.environ['RUSTLE_COVERAGE_DIR']) / ('regions.' + run)).write_bytes(Path('sample').read_bytes())
"""
            subprocess.run([sys.executable, SCRIPT, "--format", "json", "--source-root", "src",
                            "--level", "condition", "-o", "summary.json", "--",
                            sys.executable, "-c", workload], cwd=folder, check=True,
                           env=dict(os.environ, RUSTFLAGS=""))
            raw = (folder / "summary.json").read_text()
            self.assertNotIn("private", raw)
            result = json.loads(raw)
            self.assertEqual(result["format"], "rustle-spans-v1")
            item, = result["files"]
            self.assertEqual(item["path"], "expr.rs")
            self.assertEqual(item["functions"], [{"name": "expr::both", "line": 1, "hits": 6}])
            self.assertEqual(item["regions"], [{"start_line": 1, "start_byte": 0,
                                                "end_line": 1, "end_byte": 7, "hits": 6}])
            left, right = item["branches"]
            self.assertEqual(left, {"start_line": 1, "start_byte": 0, "end_line": 1,
                                    "end_byte": 2, "block": 0, "true_hits": 0, "false_hits": 6,
                                    "evaluated": 6, "never_evaluated": False})
            self.assertEqual(right["block"], 1)
            self.assertEqual(right["start_byte"], 6)
            self.assertEqual(right["evaluated"], 0)
            self.assertTrue(right["never_evaluated"])
