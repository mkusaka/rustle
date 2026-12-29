"""Check Ohm rustdoc staging without downloading sources or invoking Cargo."""
import hashlib
import json
from pathlib import Path
import runpy
import tempfile
import tomllib
import unittest
from unittest.mock import patch


TOOLS = Path(__file__).resolve().parents[1] / "tools"
DOC = runpy.run_path(str(TOOLS / "stage-ohm-rustdoc.py"))
LOCK = (TOOLS / "ohm-rustdoc.lock").read_bytes()


class OhmRustdoc(unittest.TestCase):
    def test_staged_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            docs = root / "docs"
            for name, path in DOC["CRATES"].items():
                crate = source / path
                crate.mkdir(parents=True)
                (crate / "Cargo.toml").write_text(f'[package]\nname = "{name}"\n')
            injection = Path("src/librustdoc/doctest/make.rs")
            (source / injection).parent.mkdir()
            original = r'''crate_level_code.push_str(&format!("extern crate r#{crate_name};\n"));
            line_offset += 1;'''
            (source / injection).write_text(original)
            (source / "Cargo.lock").write_bytes(LOCK)
            (root / "ohm-rustdoc.lock").write_bytes(LOCK)
            (root / "ohm-inputs.json").write_text(json.dumps({
                "Cargo.lock": hashlib.sha256(LOCK).hexdigest(),
            }))
            stage = DOC["stage"]
            with patch.dict(stage.__globals__, {"TOOLS": root}):
                stage(source, docs)
                with self.assertRaisesRegex(SystemExit, "fresh"):
                    stage(source, docs)
            self.assertEqual((source / injection).read_text(), original)
            patched = (docs / injection).read_text()
            self.assertEqual(patched.count("line_offset += 1;"), 2)
            self.assertIn("RUSTLE_COVERAGE_DIR", patched)
            self.assertEqual((docs / "Cargo.lock").read_bytes(), LOCK)
            manifest = tomllib.loads((docs / "Cargo.toml").read_text())
            self.assertEqual(manifest["workspace"]["members"], ["src/tools/rustdoc"])
            for path in DOC["CRATES"].values():
                self.assertTrue((docs / path / "Cargo.toml").is_file())
            self.assertFalse((docs / "compiler").exists())

    def test_reject_drift(self):
        lock = LOCK.decode()
        with self.assertRaisesRegex(SystemExit, "Unpinned"):
            DOC["validate"](lock, lock.replace('checksum = "', 'checksum = "0', 1))
        with self.assertRaisesRegex(SystemExit, "injection"):
            DOC["coverage_offset"]("line_offset += 1;")


if __name__ == "__main__":
    unittest.main()
