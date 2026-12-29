"""Exercise native LCOV output from binary coverage records."""
from pathlib import Path
import runpy
import struct
import tempfile
import unittest

lcov = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/coverage.py"))["lcov"]


def record(start, low, last, high, hits):
    name = b"src/main.rs"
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
