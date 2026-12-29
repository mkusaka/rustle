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


def record(path, kind=0, *, line=1, column=0, hits=2):
    data = os.fsencode(path) + (b"\0example::run" if kind == 3 else b"")
    pad = bytes(-len(data) % 8)
    return struct.pack("<7Q", hits, 56 + len(data) + len(pad), line, (kind << 62) | column,
                       line, column + 3, len(data)) + data + pad


class CoveragePaths(unittest.TestCase):
    def test_distinct_definitions_sharing_a_function_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "regions.a").write_bytes(
                record("lib.rs", 3, line=5) + record("lib.rs", 3, line=5, hits=3))
            (folder / "regions.b").write_bytes(
                record("lib.rs", 3, line=9, hits=0) + record("lib.rs", 3, line=9, column=16, hits=1))
            lines = set(lcov(folder))
            self.assertTrue({"FNDA:5,example::run@5:0", "FNDA:0,example::run@9:0",
                             "FNDA:1,example::run@9:16", "FNF:3", "FNH:2"} <= lines)
            file, = coverage["span_report"](folder)["files"]
            self.assertEqual([(f["line"], f["hits"]) for f in file["functions"]],
                             [(5, 5), (9, 0), (9, 1)])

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

    def test_virtual_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            root = folder / "checkout"
            src = root / "member" / "src"
            src.mkdir(parents=True)
            (src / "lib.rs").touch()
            (folder / "external.rs").touch()
            (src / "link.rs").symlink_to(folder / "external.rs")
            data = folder / "regions.a"
            for prefix in (Path("/project"), Path("workspace"), Path(".")):
                source = prefix / "member/src/lib.rs"
                data.write_bytes(
                    record(source) + record(source, 3) + record(source, 1) +
                    record(prefix / "member/src/link.rs") +
                    record(prefix / "../checkout/member/src/lib.rs") +
                    record(prefix / "missing.rs") + record("/project2/member/src/lib.rs"))
                lines = list(lcov(folder, root, prefix))
                self.assertEqual([s for s in lines if s.startswith("SF:")], ["SF:member/src/lib.rs"])
                self.assertIn("DA:1,2", lines)
                self.assertIn("FNDA:2,example::run", lines)
                self.assertIn("BRDA:1,0,0,2", lines)
                file, = coverage["span_report"](folder, root, prefix)["files"]
                self.assertEqual(file["path"], "member/src/lib.rs")
                self.assertEqual(file["regions"][0]["hits"], 2)
            with self.assertRaisesRegex(ValueError, "requires --source-root"):
                list(lcov(folder, source_prefix="/project"))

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


class CoverageLevels(unittest.TestCase):
    def test_inherit_target_level_only(self):
        for level in ("block", "branch", "condition"):
            flags = f"-Copt-level=2\x1f-Z\x1fcoverage_options=discard-all-spans-in-codegen,{level}"
            env = {"CARGO_ENCODED_RUSTFLAGS": flags, "RUSTDOCFLAGS": "--cfg docs"}
            instrument(env, ["-Cinstrument-coverage"])
            coverage["coverage_levels"](env, None)
            self.assertEqual(env["CARGO_ENCODED_RUSTFLAGS"], flags + "\x1f-Cinstrument-coverage")
            self.assertEqual(env["CARGO_ENCODED_RUSTDOCFLAGS"].split("\x1f"), [
                "--cfg", "docs", "-Cinstrument-coverage", f"-Zcoverage-options={level}",
            ])

    def test_rustdoc_level_and_order(self):
        for flags in (
            "-Zcoverage-options=condition -Zcoverage-options=block,branch",
            "--doctest-build-arg=-Zcoverage-options=branch",
            "--doctest-build-arg -Z --doctest-build-arg coverage-options=branch",
        ):
            env = {"RUSTDOCFLAGS": flags}
            instrument(env, ["-Cinstrument-coverage"])
            coverage["coverage_levels"](env, None)
            self.assertEqual(env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f"),
                             ["-Cinstrument-coverage", "-Zcoverage-options=branch"])
            before = env.copy()
            coverage["coverage_levels"](env, "branch")
            self.assertEqual(env, before)

    def test_internal_controls_are_not_levels(self):
        env = {"CARGO_ENCODED_RUSTFLAGS": "-Zcoverage-options=discard-all-spans-in-codegen"}
        instrument(env, ["-Cinstrument-coverage"])
        before = env.copy()
        coverage["coverage_levels"](env, None)
        self.assertEqual(env, before)
        coverage["coverage_levels"](env, "block")
        self.assertEqual(env["CARGO_ENCODED_RUSTDOCFLAGS"],
                         "-Cinstrument-coverage\x1f-Zcoverage-options=block")

    def test_conflicting_levels(self):
        for flags, requested in (
            ("", "block"),
            ("-Z coverage-options=condition", None),
            ("--doctest-build-arg=-Zcoverage-options=block", "branch"),
        ):
            env = {"CARGO_ENCODED_RUSTFLAGS": "-Zcoverage-options=branch", "RUSTDOCFLAGS": flags}
            instrument(env, ["-Cinstrument-coverage"])
            with self.assertRaisesRegex(ValueError, "conflicting coverage levels"):
                coverage["coverage_levels"](env, requested)
