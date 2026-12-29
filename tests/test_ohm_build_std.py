"""Guard the installed workspace conversion from raw/linked source edits."""
from hashlib import sha256
import json
from pathlib import Path
import runpy
import tempfile
import tomllib
import unittest

TOOLS = Path(__file__).resolve().parents[1] / "tools"


class OhmBuildStd(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.driver = Path(tmp.name).resolve()
        self.library = self.driver / "lib/rustlib/src/rust/library"
        (self.library / "sysroot").mkdir(parents=True)
        self.manifest = self.library / "Cargo.toml"
        self.manifest.write_text("[workspace]\n[patch.crates-io]\n")
        (self.library / "sysroot/Cargo.toml").write_text('[package]\nname="sysroot"\n')
        self.lock = self.library / "Cargo.lock"
        self.lock.write_text("""[[package]]
name="example"
version="1.0.0"
source="registry"
checksum="test"
""")
        crate = self.library / "vendor/example-1.0.0"
        crate.mkdir(parents=True)
        self.vendored = crate / "Cargo.toml"
        self.vendored.write_text("[package]\n")
        (crate / ".cargo-checksum.json").write_text(json.dumps({
            "package": "test", "files": {"Cargo.toml": sha256(self.vendored.read_bytes()).hexdigest()},
        }))
        module = runpy.run_path(str(TOOLS / "prepare-ohm-build-std.py"))
        self.prepare = module["prepare"]
        self.check = module["check"]
        (self.driver / "rustle-sysroot.json").write_text(json.dumps({
            "version": "commit-hash: " + module["OHM"], "target": "x86_64-unknown-linux-gnu",
            "backend": "cranelift", "panic": "unwind", "crates": ["core", "std", "test", "proc_macro"],
        }))
        # Per-test runpy namespace, never the production pins.
        ns = self.prepare.__globals__
        ns["DIGESTS"] = {p: sha256((self.library / p).read_bytes()).hexdigest() for p in module["DIGESTS"]}
        patched = self.manifest.read_bytes() + b'"example" = { path = "vendor/example-1.0.0" }\n'
        ns["PATCHED"] = sha256(patched).hexdigest()

    def test_only_fresh_staged_workspace(self):
        lock = self.lock.read_bytes()
        self.prepare(self.driver)
        self.check(self.driver, prepared=True)
        self.assertEqual(self.lock.read_bytes(), lock)
        table = tomllib.loads(self.manifest.read_text())["patch"]["crates-io"]
        self.assertEqual(table["example"]["path"], "vendor/example-1.0.0")
        with self.assertRaises(SystemExit):
            self.prepare(self.driver)

    def test_rejects_redirected_library(self):
        original = self.driver / "elsewhere"
        self.library.rename(original)
        self.library.symlink_to(original)
        with self.assertRaises(SystemExit):
            self.prepare(self.driver)
        self.assertNotIn("vendor/", self.manifest.read_text())

    def test_rejects_linked_manifest(self):
        (self.driver / "shared").hardlink_to(self.manifest)
        with self.assertRaises(SystemExit):
            self.prepare(self.driver)

    def test_rejects_modified_lock_or_vendor(self):
        for path in (self.lock, self.vendored):
            original = path.read_bytes()
            path.write_bytes(original + b"# changed\n")
            with self.assertRaises(SystemExit):
                self.prepare(self.driver)
            path.write_bytes(original)
            self.assertNotIn("vendor/", self.manifest.read_text())


if __name__ == "__main__":
    unittest.main()
