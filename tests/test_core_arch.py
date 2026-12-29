"""Exercise the core_arch comparison and loader audit without building a toolchain."""
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

driver = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/test-core-arch.py"))
audit = driver["audit"]


def sample():
    return [
        dict(type="suite", event="started", test_count=3),
        dict(type="test", event="started", name="simd::ok"),
        dict(type="test", event="started", name="simd::skip"),
        dict(type="test", event="ok", name="simd::skip",
             stdout="Skipping test `skip` due to missing target features:\n  - avx512f\n"),
        dict(type="test", event="ok", name="simd::ok"),
        dict(type="test", event="started", name="simd::ignore"),
        dict(type="test", event="ignored", name="simd::ignore"),
        dict(type="suite", event="ok", passed=2, ignored=1, failed=0, measured=0, filtered_out=0),
    ]


def report(events):
    return "\n".join(map(json.dumps, events))


class CoreArch(unittest.TestCase):
    def test_counts_and_cpu_skip(self):
        self.assertEqual(driver["outcomes"](report(sample())),
                         {"simd::ok": "ok", "simd::ignore": "ignored", "simd::skip": "cpu_skipped"})

    def test_invalid_or_incomplete(self):
        events = sample()
        for bad in [events[:-1], events + [events[-1]], events[:3] + events[4:],
                    [*events[:3], events[1], *events[3:]],
                    [*events[:3], events[3], *events[3:]]]:
            with self.assertRaises(RuntimeError):
                driver["outcomes"](report(bad))
        for change in (dict(passed=3), dict(failed=1), dict(filtered_out=1), dict(event="failed")):
            with self.assertRaises(RuntimeError):
                driver["outcomes"](report([*events[:-1], {**events[-1], **change}]))

    def test_remove_ambient_filters(self):
        env = driver["settings"]({"STDARCH_TEST_SKIP_FUNCTION": "x", "STDARCH_TEST_SKIP_FEATURE": "f",
                                  "RUST_TEST_NOCAPTURE": "1"}, Path("isolated"))
        self.assertEqual(env["TARGET"], "x86_64-unknown-linux-gnu")
        self.assertEqual(env["STDARCH_DISABLE_ASSERT_INSTR"], "1")
        self.assertEqual(env["CARGO_TARGET_DIR"], env["CARGO_BUILD_BUILD_DIR"])
        self.assertFalse(any(k.startswith(("STDARCH_TEST_", "RUST_TEST_")) for k in env))

    def test_cargo_and_harness_arguments(self):
        def execute(args, **kw):
            sep = args.index("--")
            self.assertEqual(args[:3], ["cargo", "rustle", "test"])
            for flag in ("--offline", "--locked", "--lib", "-j2"):
                self.assertIn(flag, args[:sep])
            for flag in ("--test-threads=2", "--show-output", "--format=json"):
                self.assertIn(flag, args[sep:])
            log = Path(kw["env"]["LD_DEBUG_OUTPUT"] + ".1")
            log.write_text("calling init: librustc_driver.so\ncalling init: librustc_codegen_cranelift.so\n"
                           "calling init: librustc_codegen_rustle.so\n")
            trace = dict(backend="cranelift", llvm=False, llvm_items=0, rattle_functions=0,
                         cranelift_items=42)
            return subprocess.CompletedProcess(args, 0, report(sample()), "rustle: " + json.dumps(trace))

        with patch("subprocess.run", side_effect=execute):
            output, row = audit["run"](Path("."), {"AUDIT_CARGO": "cargo"}, driver["ARGS"], strict=True)
        self.assertEqual(driver["outcomes"](output)["simd::ok"], "ok")
        self.assertFalse(row["llvm_loaded"])
        self.assertEqual(row["cranelift_items"], 42)

    def test_workspace_sources_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "upstream"
            for name in driver["MEMBERS"]:
                (src / name).mkdir(parents=True)
            manifest = src / "stdarch-test/Cargo.toml"
            manifest.write_text("[dependencies]\n[target.'cfg(windows)'.dependencies]\n"
                                "[target.'cfg(wasm)'.dependencies]\nwasmprinter='=0.235'\n")
            (src / "core_arch/lib.rs").write_text("// unmodified\n")
            driver["prepare"](root, src)
            self.assertEqual((root / "core_arch/lib.rs").read_bytes(), (src / "core_arch/lib.rs").read_bytes())
            self.assertIn("wasmprinter", manifest.read_text())
            self.assertEqual((root / "stdarch-test/Cargo.toml").read_text(), "[dependencies]\n")
            self.assertIn('name = "syscalls"', (root / "Cargo.lock").read_text())
