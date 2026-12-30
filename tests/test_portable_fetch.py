"""Run portable crate acquisition with a staged Cargo fixture and no rustup."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


TOOLS = Path(__file__).resolve().parents[1] / "tools"
VERIFY = runpy.run_path(str(TOOLS / "verify-cranelift.py"))
BENCH = VERIFY["BENCH"]


class PortableFetch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        host, product = root / "host", root / "portable"
        (host / "bin").mkdir(parents=True)
        (product / "sysroot").mkdir(parents=True)
        (product / "sysroot/rustle-sysroot.json").write_text(
            '{"backend":"cranelift","panic":"unwind"}')
        launcher = product / "cargo-rustle"
        launcher.touch(mode=0o755)
        self.opts = SimpleNamespace(host=host, portable=product, fetch=True,
                                    package=["shlex"], compare=False)
        self.home = root / "cargo-home"
        self.home.mkdir()
        self.env = dict(PATH=str(root / "empty"), HOME=str(root), CARGO_HOME=str(self.home),
                        RUSTUP_TOOLCHAIN="unwanted", RUSTUP_TOOLCHAIN_SOURCE="default",
                        RUSTC="unwanted", CARGO="unwanted", RUSTC_WRAPPER="unwanted")
        self.cargo = host / "bin/cargo"
        self.cargo.write_text(f"#!{sys.executable}\n" + """
import json, os, shutil, sys
from pathlib import Path
home = Path(os.environ["CARGO_HOME"])
with (home / "calls").open("a") as log:
    print(json.dumps([sys.argv, os.environ["RUSTC"], os.environ["LD_LIBRARY_PATH"]]), file=log)
assert not os.environ.get("RUSTUP_TOOLCHAIN")
assert not os.environ.get("RUSTUP_TOOLCHAIN_SOURCE")
assert not os.environ.get("RUSTC_WRAPPER")
assert not shutil.which("rustup")
if sys.argv[1] == "info":
    dst = home / "registry/cache/fixture"
    dst.mkdir(parents=True)
    shutil.copy(home / "source", dst / "shlex-2.0.1.crate")
elif sys.argv[1] == "fetch":
    assert Path("Cargo.lock").is_file()
else:
    sys.exit(1)
""")
        self.cargo.chmod(0o755)
        self.archive = self.home / "source"
        with tarfile.open(self.archive, "w:gz") as data:
            data.addfile(tarfile.TarInfo("shlex-2.0.1/Cargo.lock"), io.BytesIO())

    def validate(self, target=VERIFY["HOST_TARGET"]):
        validate = VERIFY["validate"]

        def run(src, env, args, **kwargs):
            arm = target == "aarch64-unknown-linux-gnu"
            self.assertEqual("RUSTLE_MIR_ADAPTER" in env, not arm)
            self.assertEqual(env.get("RUSTLE_CLIF_ONLY") == "1", arm)
            self.assertIn(f"rustlib/{target}/lib", env["LD_LIBRARY_PATH"])
            return "test result: ok. 8 passed; 0 failed; 0 ignored;", dict(quick=int(not arm), cranelift_items=1)

        with patch.dict(os.environ, self.env, clear=True), \
                patch.dict(validate.__globals__, run=run, HOST_TARGET=target), \
                contextlib.redirect_stdout(io.StringIO()):
            validate(self.opts)

    def test_fetch_and_dependency_resolution_use_staged_cargo(self):
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        with patch.dict(BENCH["PACKAGES"], shlex=("2.0.1", digest, [])):
            self.validate()
        calls = [json.loads(line) for line in (self.home / "calls").read_text().splitlines()]
        self.assertEqual([args for args, _, _ in calls], [
            [str(self.cargo), "info", "shlex@2.0.1"],
            [str(self.cargo), "fetch", "--locked", "--target", VERIFY["HOST_TARGET"]]])
        for _, rustc, libs in calls:
            self.assertEqual(rustc, str(self.opts.host / "bin/rustc"))
            self.assertEqual(libs.split(os.pathsep)[0], str(self.opts.host / "lib"))

    def test_arm64_fetch_uses_native_target_and_no_adapter(self):
        target = "aarch64-unknown-linux-gnu"
        self.env["RUSTLE_MIR_ADAPTER"] = "stale"
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        with patch.dict(BENCH["PACKAGES"], shlex=("2.0.1", digest, [])):
            self.validate(target)
        calls = [json.loads(line) for line in (self.home / "calls").read_text().splitlines()]
        self.assertEqual(calls[-1][0][-2:], ["--target", target])

    def test_arm64_simdutf8_selects_neon_and_requires_streaming(self):
        target = "aarch64-unknown-linux-gnu"
        validate = VERIFY["validate"]
        self.opts.package = ["simdutf8"]
        self.opts.fetch = False
        self.opts.compare = True
        output = "test result: ok. 12 passed; 0 failed; 0 ignored;"

        def run(src, env, args, **kwargs):
            self.assertNotIn("RUSTFLAGS", env)
            self.assertEqual(args, ["test", "--test", "tests", "--features", "public_imp,aarch64_neon"])
            return output, dict(quick=0, cranelift_items=7)

        def compare(src, stdout, skip_unwind, args, **kwargs):
            self.assertIsNone(kwargs["rustflags"])
            return 12

        log = io.StringIO()
        with patch.dict(os.environ, self.env, clear=True), \
                patch.dict(BENCH, package=lambda *args, **kwargs: self.archive), \
                patch.dict(validate.__globals__, run=run, HOST_TARGET=target, compare_tests=compare), \
                contextlib.redirect_stdout(log):
            with self.assertRaisesRegex(RuntimeError, "missing neon streaming test"):
                validate(self.opts)
            output += "\ntest test_neon_chunked_panic - should panic ... ok"
            validate(self.opts)
            self.opts.package = ["safe_arch"]
            with self.assertRaisesRegex(RuntimeError, "require x86-64"):
                validate(self.opts)
        self.assertEqual(json.loads(log.getvalue())["target_features"], ["neon"])

    def test_reject_unpinned_archive_before_dependency_fetch(self):
        with self.assertRaisesRegex(RuntimeError, "no matching archive"):
            self.validate()
        self.assertEqual(len((self.home / "calls").read_text().splitlines()), 1)

    def test_missing_staged_cargo(self):
        self.cargo.unlink()
        with self.assertRaisesRegex(RuntimeError, "missing staged Cargo"):
            self.validate()


if __name__ == "__main__":
    unittest.main()
