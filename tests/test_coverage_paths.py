"""LCOV paths for ordinary projects, remapped builds and merged doctests."""
import os
from pathlib import Path
import runpy
import struct
import tempfile
import unittest

lcov = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/coverage.py"))["lcov"]


def record(path, kind=0):
    data = os.fsencode(path) + (b"\0example::run" if kind == 3 else b"")
    pad = bytes(-len(data) % 8)
    return struct.pack("<7Q", 2, 56 + len(data) + len(pad), 1, kind << 62, 1, 3, len(data)) + data + pad


class CoveragePaths(unittest.TestCase):
    def test_relative_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            root = folder / "app"
            root.mkdir()
            source = root / "lib.rs"
            source.touch()
            external = folder / "dependency.rs"
            external.touch()
            link = root / "link.rs"
            link.symlink_to(external)
            (folder / "regions.a").write_bytes(
                record(source) + record(source, 3) + record(source, 1) +
                record(external) + record(link) + record(root / "missing.rs"))
            lines = list(lcov(folder, root))
            self.assertEqual([line for line in lines if line.startswith("SF:")], ["SF:lib.rs"])
            self.assertIn("FNDA:2,example::run", lines)
            self.assertIn("BRDA:1,0,0,2", lines)
            self.assertIn("DA:1,2", lines)
            self.assertNotIn(tmp, "\n".join(lines))
            (folder / "regions.a").write_bytes(record(root / "missing.rs"))
            with self.assertRaisesRegex(ValueError, "No source files matched"):
                list(lcov(folder, root))

    def test_doctest_filter_is_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "regions.a").write_bytes(
                record("tmp/rustdoctestXYZ/doctest_runner_2024.rs") +
                record("tmp/rustdoctestXYZ/doctest_bundle_2024.rs", 3) +
                record("remapped/src/doctest_bundle_2024.rs") +
                record("tmp/rustdoctestXYZ/ordinary.rs"))
            self.assertEqual([line for line in lcov(folder) if line.startswith("SF:")],
                             ["SF:remapped/src/doctest_bundle_2024.rs", "SF:tmp/rustdoctestXYZ/ordinary.rs"])

    def test_existing_doctest_fixture_is_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / "rustdoctest-fixtures" / "doctest_runner_2024.rs"
            source.parent.mkdir()
            source.touch()
            (folder / "regions.a").write_bytes(record(source) + record(source, 3))
            self.assertIn("SF:" + str(source), lcov(folder))
            lines = list(lcov(folder, folder))
            self.assertIn("SF:rustdoctest-fixtures/doctest_runner_2024.rs", lines)
            self.assertIn("FNDA:2,example::run", lines)
