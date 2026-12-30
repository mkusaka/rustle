"""Portable std source staging stays relocatable and scoped to Cargo's std graph."""
from pathlib import Path
import runpy
import tempfile
import tomllib
import unittest

patches = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/stage-build-std.py"))
stage = patches["stage"]


class BuildStd(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.host = Path(tmp.name) / "compiler"
        self.sysroot = Path(tmp.name) / "target"
        self.library = Path("lib/rustlib/src/rust/library")
        source = self.host / self.library
        self.unit = self.library / "core/src/cmp/bytewise.rs"
        (self.host / self.unit).parent.mkdir(parents=True)
        (self.host / self.unit).write_text(
            "is_bytewise_comparable!(bool, char, super::Ordering, crate::ascii::Char);\n")
        self.outline = self.library / patches["OUTLINE"]
        (self.host / self.outline).parent.mkdir(parents=True)
        (self.host / self.outline).write_text('\n'.join(' ' * 28 + line for line in (
            '"b.ne 2f",', '"cbnz w15, 1b",', '"2:",', 'inlateout("x0") expected_lo,',
        )))
        (source / "Cargo.toml").write_text(
            '[workspace]\n[patch.crates-io]\nwindows-sys = { path = "windows-sys" }\n[profile.dev]\n')
        (source / "Cargo.lock").write_text('''[[package]]
name = "core"
version = "0.0.0"
[[package]]
name = "cc"
version = "1.0.0"
source = "registry"
[[package]]
name = "example"
version = "2.1.0"
source = "registry"
''')

    def test_ohm_outline_is_patched_once_and_verified_during_bootstrap(self):
        outline = self.host / self.outline
        outline.write_text("\n".join(" " * 20 + line for line in (
            '"ccmp   x1, x17, #0, eq",', '"bne    1f",',
            'concat!(stxp!($ordering), " w15, x2, x3, [x4]"),',
            '"cbnz   w15, 0b",', '"1:",', '"ret",',
        )))
        patch = patches["patch_ohm_outline"]
        with self.assertRaises(SystemExit):
            patch(outline, verify=True)
        patch(outline)
        staged = outline.read_bytes()
        patch(outline, verify=True)
        self.assertEqual(outline.read_bytes(), staged)
        with self.assertRaises(SystemExit):
            patch(outline)
        outline.write_bytes(staged.replace(b"stxp   w15, x0, x1", b"stxp   w15, x2, x3"))
        with self.assertRaises(SystemExit):
            patch(outline, verify=True)

    def test_paths_stay_in_standard_library_workspace(self):
        vendor = self.library / "vendor/example-2.1.0"
        (self.host / vendor).mkdir(parents=True)
        (self.host / vendor / "Cargo.toml").write_text("[package]\n")
        stage(self.host, self.sysroot)
        marker = "is_bytewise_comparable!(());"
        self.assertNotIn(marker, (self.host / self.unit).read_text())
        self.assertEqual((self.sysroot / self.unit).read_text().count(marker), 1)
        store = "stxp w15, x0, x1, [x4]"
        self.assertNotIn(store, (self.host / self.outline).read_text())
        self.assertEqual((self.sysroot / self.outline).read_text().count(store), 1)
        self.assertNotIn("example", (self.host / self.library / "Cargo.toml").read_text())
        staged = (self.sysroot / self.library / "Cargo.toml").read_text()
        self.assertEqual(tomllib.loads(staged)["patch"]["crates-io"], {
            "windows-sys": {"path": "windows-sys"}, "example": {"path": "vendor/example-2.1.0"},
        })
        self.assertFalse((self.sysroot / ".cargo").exists())
        self.assertTrue((self.sysroot / vendor / "Cargo.toml").is_file())
        self.assertFalse((self.sysroot / vendor / "Cargo.toml").samefile(self.host / vendor / "Cargo.toml"))

    def test_missing_vendor_fails_before_install(self):
        with self.assertRaisesRegex(SystemExit, "Missing vendored"):
            stage(self.host, self.sysroot)
        self.assertFalse(self.sysroot.exists())
