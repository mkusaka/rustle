"""Keep rustdoc and rustc settings separate while linking the same collector."""
from pathlib import Path
import runpy
import unittest

helpers = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/native_flags.py"))
instrument = helpers["instrument"]


class NativeFlags(unittest.TestCase):
    def test_documentation_flags(self):
        env = {"CARGO_ENCODED_RUSTFLAGS": "--cfg\x1fcrate_only",
               "RUSTDOCFLAGS": "--cfg docs_only"}
        flags = ["-Zno-profiler-runtime", "-Clink-arg=with spaces/collector.o"]
        instrument(env, flags)
        self.assertEqual(env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f"),
                         ["--cfg", "crate_only", *flags])
        self.assertEqual(env["CARGO_ENCODED_RUSTDOCFLAGS"].split("\x1f"),
                         ["--cfg", "docs_only", *flags])

    def test_counter_link_order(self):
        rust = ["-Clinker=gcc", "-Clink-arg=-fuse-ld=bfd", "-Clink-arg=-Wl,--as-needed"]
        docs = ["-Clink-arg=-Wl,--gc-sections"]
        env = {"CARGO_ENCODED_RUSTFLAGS": "\x1f".join(rust),
               "CARGO_ENCODED_RUSTDOCFLAGS": "\x1f".join(docs)}
        instrument(env, helpers["counter_flags"](Path("with spaces/collector.o"), "coverage.o"))
        tail = ["-Zpre-link-arg=with spaces/collector.o", "-Zpre-link-arg=coverage.o"]
        self.assertEqual(env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f"), [*rust, *tail])
        self.assertEqual(env["CARGO_ENCODED_RUSTDOCFLAGS"].split("\x1f"), [*docs, *tail])

    def test_system_runtime_keeps_its_only_pre_link_argument(self):
        for name in ("asan", "tsan", "lsan"):
            pre = f"-Zpre-link-arg=-Wl,--push-state,--no-as-needed,-l:lib{name}.so,--pop-state"
            env = {"CARGO_ENCODED_RUSTFLAGS": pre}
            flags = ["-Cinstrument-coverage", "-Zno-profiler-runtime"]
            instrument(env, flags, Path("trace data/collector.o"))
            self.assertEqual(env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f"),
                             [pre, *flags, "-Clink-arg=trace data/collector.o", "-Clink-arg=-lc"])
            self.assertEqual(env["CARGO_ENCODED_RUSTDOCFLAGS"].split("\x1f"),
                             [*flags, "-Zpre-link-arg=trace data/collector.o"])

    def test_encoded_flags_take_precedence(self):
        env = {"CARGO_ENCODED_RUSTDOCFLAGS": "--cfg=docs",
               "RUSTDOCFLAGS": "--cfg ignored", "CARGO_ENCODED_RUSTFLAGS": ""}
        instrument(env, ["--cfg=collect"])
        self.assertEqual(env["CARGO_ENCODED_RUSTFLAGS"], "--cfg=collect")
        self.assertEqual(env["CARGO_ENCODED_RUSTDOCFLAGS"], "--cfg=docs\x1f--cfg=collect")


class StandaloneCoverage(unittest.TestCase):
    def prepare(self, *args):
        coverage = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/coverage.py"))
        env = {"CARGO_ENCODED_RUSTDOCFLAGS": "\x1f".join(args)}
        instrument(env, ["-Cinstrument-coverage", "-Zno-profiler-runtime"])
        coverage["coverage_levels"](env, "condition")
        coverage["standalone_doctests"](env)
        return env["CARGO_ENCODED_RUSTDOCFLAGS"].split("\x1f")

    def test_snippet_hits_cannot_be_silently_disabled(self):
        child = "--doctest-build-arg"
        for args in (
            [child + "=-Cinstrument-coverage=off"],
            [child, "-C", child + "=instrument_coverage=0"],
            [child + "=--codegen=instrument-coverage=false"],
            [child, "--codegen", child, "instrument-coverage=n"],
            [child + "=-Zcoverage-options=condition,discard-all-spans-in-codegen"],
            ["-Z", "coverage_options=discard-all-spans-in-codegen"],
        ):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "--standalone-doctests"):
                self.prepare(*args)

    def test_final_doctest_codegen_setting_wins(self):
        child = "--doctest-build-arg"
        flags = self.prepare("-Cinstrument-coverage=no", child + "=-Cinstrument-coverage=no",
                             child, "-Zunstable-options", child, "-Cinstrument-coverage=all")
        self.assertEqual(flags[-2:], ["-Zunstable-options", "--merge-doctests=no"])
        self.assertIn("-Zcoverage-options=condition", flags)
