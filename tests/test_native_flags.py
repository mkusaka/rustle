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
        tail = ["-Clink-arg=with spaces/collector.o", "-Clink-arg=coverage.o", "-Clink-arg=-lc"]
        self.assertEqual(env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f"), [*rust, *tail])
        self.assertEqual(env["CARGO_ENCODED_RUSTDOCFLAGS"].split("\x1f"), [*docs, *tail])

    def test_encoded_flags_take_precedence(self):
        env = {"CARGO_ENCODED_RUSTDOCFLAGS": "--cfg=docs",
               "RUSTDOCFLAGS": "--cfg ignored", "CARGO_ENCODED_RUSTFLAGS": ""}
        instrument(env, ["--cfg=collect"])
        self.assertEqual(env["CARGO_ENCODED_RUSTFLAGS"], "--cfg=collect")
        self.assertEqual(env["CARGO_ENCODED_RUSTDOCFLAGS"], "--cfg=docs\x1f--cfg=collect")
