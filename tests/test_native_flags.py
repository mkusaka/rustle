"""Keep rustdoc and rustc settings separate while linking the same collector."""
from pathlib import Path
import runpy
import unittest

instrument = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/native_flags.py"))["instrument"]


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

    def test_encoded_flags_take_precedence(self):
        env = {"CARGO_ENCODED_RUSTDOCFLAGS": "--cfg=docs",
               "RUSTDOCFLAGS": "--cfg ignored", "CARGO_ENCODED_RUSTFLAGS": ""}
        instrument(env, ["--cfg=collect"])
        self.assertEqual(env["CARGO_ENCODED_RUSTFLAGS"], "--cfg=collect")
        self.assertEqual(env["CARGO_ENCODED_RUSTDOCFLAGS"], "--cfg=docs\x1f--cfg=collect")
