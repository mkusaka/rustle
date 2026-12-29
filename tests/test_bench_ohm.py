"""Check that Ohm host measurements isolate the backend and profiling flags."""
import json
from pathlib import Path
import runpy
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch


class BenchOhm(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.bench = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/bench-ohm-host.py"))

    def test_shlex_probe_uses_benchmark_archive(self):
        tools = Path(__file__).resolve().parents[1] / "tools"
        probe = runpy.run_path(str(tools / "test-ohm-shlex.py"))
        version, checksum, _ = self.bench["BENCH"]["PACKAGES"]["shlex"]
        self.assertEqual((probe["VERSION"], probe["CHECKSUM"]), (version, checksum))
        archive = self.root / "invalid.crate"
        archive.write_bytes(b"invalid")
        with patch.dict(probe["HOST"]["BENCH"], package=lambda *args: archive):
            with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
                probe["snapshot"](self.root, None, {})

    def test_stamp_and_selection(self):
        triple = self.bench["TARGET"].encode()
        version = b"commit-hash: " + self.bench["OHM"] + b"\nhost: " + triple + b"\nCranelift version: 0.135.0\n"
        plugin = self.root / "rustle.so"
        plugin.write_bytes(b"RUSTLE_RUSTC_V1\0" + version + b"\0")
        tuned = self.root / "librustc_codegen_cranelift.so"
        baseline = self.root / "lib/rustlib" / triple.decode() / "codegen-backends" / tuned.name
        baseline.parent.mkdir(parents=True)
        baseline.touch()
        tuned.touch()
        stamp = Path(str(tuned) + ".rustc-version")
        host = self.bench["host"]
        with patch.dict(host.__globals__, invoke=lambda *_: (SimpleNamespace(stdout=version), 0)):
            stamp.write_bytes(b"wrong")
            with self.assertRaises(RuntimeError):
                host(self.root, plugin, self.root, tuned)
            stamp.write_bytes(version)
            _, first = host(self.root, plugin, self.root)
            _, second = host(self.root, plugin, self.root, tuned)
            self.assertEqual(first.pop("RUSTLE_CLIF_BACKEND"), str(baseline))
            self.assertEqual(second.pop("RUSTLE_CLIF_BACKEND"), str(tuned))
            self.assertEqual(first, second)
            with self.assertRaises(RuntimeError):
                host(self.root, plugin, self.root, baseline)

    def test_dynamic_pair(self):
        modes = ["nightly-llvm", "ohm-rustle"]
        hosts = {name: ("cargo", dict(CARGO_ENCODED_RUSTFLAGS=name)) for name in modes}
        self.bench["dynamic_pair"](modes, hosts)
        self.assertEqual(modes, ["nightly-llvm", "ohm-rustle", "nightly-llvm-dynamic", "ohm-rustle-dynamic"])
        for name in modes[:2]:
            self.assertEqual(hosts[name][1]["CARGO_ENCODED_RUSTFLAGS"], name)
            self.assertEqual(hosts[name + "-dynamic"][1]["CARGO_ENCODED_RUSTFLAGS"],
                             name + "\x1f-Cprefer-dynamic")

    def test_target_std_dependency(self):
        lib = self.root / "lib/rustlib" / self.bench["TARGET"] / "lib"
        lib.mkdir(parents=True)
        check = self.bench["check_std"]
        env = {"RUSTC": str(self.root / "bin/rustc")}
        std = b" 0x01 (NEEDED) Shared library: [libstd-0123abc.so]\n"
        result = SimpleNamespace(stdout=b" 0x01 (NEEDED) Shared library: [libc.so.6]\n")
        with patch.dict(check.__globals__, invoke=lambda *_: (result, 0)):
            check(self.root / "test", env, False)
            with self.assertRaises(RuntimeError):
                check(self.root / "test", env, True)
            result.stdout += std
            with self.assertRaises(RuntimeError):
                check(self.root / "test", env, True)
            (lib / "libstd-0123abc.so").touch()
            check(self.root / "test", env, True)
            with self.assertRaises(RuntimeError):
                check(self.root / "test", env, False)

    def test_semver_touches_only_library_and_checks_both_units(self):
        src = self.root / "src/lib.rs"
        test = self.root / "tests/test_version_req.rs"
        for path in (src, test):
            path.parent.mkdir()
            path.touch()
        sample = self.bench["sample"]
        fresh_lib = False

        def invoke(cwd, command, child, label):
            self.assertEqual(command[1:4], ["test", "--test", "test_version_req"])
            rows = []
            for path, kind, name in ((src, "lib", "semver"), (test, "test", "test_version_req")):
                rows.append(json.dumps(dict(reason="compiler-artifact", fresh=path == src and fresh_lib,
                                            target=dict(name=name, src_path=str(path), kind=[kind]),
                                            executable=str(cwd / name) if path == test else None,
                                            profile={"test": path == test})))
            rows.extend(f"test case_{i} ... ok" for i in range(20))
            rows.append("test result: ok. 20 passed; 0 failed; 0 ignored;")
            return SimpleNamespace(stdout="\n".join(rows).encode(), stderr=b""), 15

        touched = []
        with patch.dict(sample.__globals__, invoke=invoke, touch=touched.append):
            args = ("nightly-llvm", ("cargo", {}), self.root, self.root, "touched")
            names, _ = sample(*args, package="semver")
            self.assertEqual(len(names), 20)
            self.assertEqual(touched, [src])
            fresh_lib = True
            with self.assertRaises(RuntimeError):
                sample(*args, package="semver")

    def test_separate_profiles(self):
        source = self.root / "src/lib.rs"
        source.parent.mkdir()
        source.touch()
        env = {"CARGO_ENCODED_RUSTFLAGS": "-Clinker=gcc"}
        sample = self.bench["sample"]
        calls = []

        def invoke(cwd, command, child, label):
            calls.append(child)
            event = dict(reason="compiler-artifact", fresh=False, profile={"test": True},
                         target={"name": "shlex", "src_path": str(source)}, executable=str(cwd / "shlex"))
            output = json.dumps(event) + "\ntest example ... ok\ntest result: ok. 1 passed; 0 failed; 0 ignored;\n"
            trace = dict(hosted=True, backend="cranelift", cranelift_items=1, llvm=False,
                         llvm_items=0, rattle_functions=0)
            err = ["rustle: " + json.dumps(trace)]
            for key in ("total", "codegen_crate", "run_linker", "monomorphization_collector_graph_walk",
                        "incr_comp_serialize_result_cache", "never-print-this"):
                err.append('time: {"pass":"' + key + '","time":0.017,"rss_start":0,"rss_end":0}')
            for key in ("backend_codegen", "backend_join", "backend_link"):
                err.append("rustle-timing: " + json.dumps(dict(phase=key, elapsed_ns=1500000)))
            return SimpleNamespace(stdout=output.encode(), stderr="\n".join(err).encode()), 23

        with patch.dict(sample.__globals__, invoke=invoke), patch("builtins.print") as report:
            for profile in (False, True):
                sample("ohm-rustle-tuned", ("cargo", env), self.root, self.root, "cold", profile)
        self.assertNotIn("RUSTLE_TIMINGS", calls[0])
        self.assertEqual(calls[0]["CARGO_ENCODED_RUSTFLAGS"], "-Clinker=gcc")
        self.assertEqual(calls[1]["RUSTLE_TIMINGS"], "1")
        self.assertIn("-Ztime-passes-format=json", calls[1]["CARGO_ENCODED_RUSTFLAGS"])
        report.assert_called_once()
        values = json.loads(report.call_args.args[0])["profile_ms"]
        self.assertEqual(values["total"], 17)
        self.assertEqual(values["monomorphization_collector_graph_walk"], 17)
        self.assertEqual(values["incr_comp_serialize_result_cache"], 17)
        self.assertEqual(values["backend_link"], 1.5)
        self.assertNotIn("never-print-this", values)


if __name__ == "__main__":
    unittest.main()
