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

    def validate(self):
        validate = VERIFY["validate"]
        result = ("test result: ok. 8 passed; 0 failed; 0 ignored;", dict(quick=1, cranelift_items=1))
        with patch.dict(os.environ, self.env, clear=True), \
                patch.dict(validate.__globals__, run=lambda *a, **kw: result), \
                contextlib.redirect_stdout(io.StringIO()):
            validate(self.opts)

    def test_fetch_and_dependency_resolution_use_staged_cargo(self):
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        with patch.dict(BENCH["PACKAGES"], shlex=("2.0.1", digest, [])):
            self.validate()
        calls = [json.loads(line) for line in (self.home / "calls").read_text().splitlines()]
        self.assertEqual([args for args, _, _ in calls], [
            [str(self.cargo), "info", "shlex@2.0.1"],
            [str(self.cargo), "fetch", "--locked", "--target", BENCH["TARGET"]]])
        for _, rustc, libs in calls:
            self.assertEqual(rustc, str(self.opts.host / "bin/rustc"))
            self.assertEqual(libs.split(os.pathsep)[0], str(self.opts.host / "lib"))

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
