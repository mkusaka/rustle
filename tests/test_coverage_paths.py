"""LCOV paths for ordinary projects, remapped builds and merged doctests."""
import os
from pathlib import Path
import runpy
import struct
import tempfile
import unittest

tools = Path(__file__).resolve().parents[1] / "tools"
coverage = runpy.run_path(str(tools / "coverage.py"))
lcov = coverage["lcov"]
instrument = runpy.run_path(str(tools / "native_flags.py"))["instrument"]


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

    def test_standalone_rustdoc_flags(self):
        env = {"RUSTDOCFLAGS": "--cfg example"}
        instrument(env, ["-Cinstrument-coverage"])
        coverage["standalone_doctests"](env)
        self.assertEqual(env["CARGO_ENCODED_RUSTFLAGS"], "-Cinstrument-coverage")
        self.assertEqual(env["CARGO_ENCODED_RUSTDOCFLAGS"].split("\x1f"), [
            "--cfg", "example", "-Cinstrument-coverage", "-Zunstable-options", "--merge-doctests=no",
        ])
        for option in ("--merge-doctests=no", "--merge-doctests\x1foff"):
            env = {"CARGO_ENCODED_RUSTDOCFLAGS": "-Z\x1funstable-options\x1f" + option}
            instrument(env, ["-Cinstrument-coverage"])
            before = env.copy()
            coverage["standalone_doctests"](env)
            self.assertEqual(env, before)

    def test_standalone_conflicts(self):
        for flags in ("--merge-doctests=yes", "--merge-doctests auto", "--merge-doctests",
                      "--merge-doctests=no --merge-doctests=true", "-Zunstable-options=no",
                      "-Z unstable-options=off"):
            with self.subTest(flags=flags), self.assertRaisesRegex(ValueError, "--standalone-doctests"):
                env = {"RUSTDOCFLAGS": flags}
                instrument(env, ["-Cinstrument-coverage"])
                coverage["standalone_doctests"](env)
