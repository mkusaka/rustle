"""Exercise the isolated Ohm preflight without downloading a Rust checkout."""
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


TOOLS = Path(__file__).resolve().parents[1] / "tools"
PROBE = runpy.run_path(str(TOOLS / "check-ohm-source.py"))


class OhmSources(unittest.TestCase):
    def test_archive_digests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "compiler").mkdir()
            (root / "src").mkdir()
            version = root / "src/version"
            version.write_bytes(b"1.100.0\n")
            self.assertEqual(PROBE["read"](root, "src/version"), "1.100.0\n")
            version.write_bytes(b"1.100.0")
            with self.assertRaisesRegex(SystemExit, "Unexpected Ohm archive bytes"):
                PROBE["read"](root, "src/version")
            with self.assertRaisesRegex(SystemExit, "Unknown Ohm archive"):
                PROBE["read"](root, "src/unknown")

    def test_missing_revision(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(SystemExit, "Missing Ohm"):
                PROBE["read"](root, "src/version")

    def test_ohm_anchors_stay_opt_in(self):
        sources = {
            "compiler/rustc_middle/src/queries.rs":
                "    query size_estimate(key: ty::InstanceKind<'tcx>) -> usize {",
            "compiler/rustc_monomorphize/src/partitioning.rs":
                "    providers.queries.size_estimate = |tcx, def| {\n"
                "    let mut mono_item_placements = UnordMap::default();\n"
                "    if !internalization_candidates.contains(item) {\n"
                "    let mut children = cx.usage_map.used_items(item);",
            "compiler/rustc_session/src/config.rs":
                "    let mut cg = CodegenOptions::build(early_dcx, matches, &mut collected_options);\n"
                "    let target_triple = parse_target_triple(early_dcx, matches);",
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.dict(PROBE["stage"].__globals__, {"read": lambda repo, path: sources[path]}):
                PROBE["stage"](None, root)
            code = (root / "rustc_monomorphize/src/partitioning.rs").read_text()
            self.assertNotIn("usage_map.used_map", code)
            self.assertIn("cx.usage_map.used_items(*item)", code)
            session = (root / "rustc_session/src/config.rs").read_text()
            self.assertIn("-fuse-ld=bfd", session)
            # The pinned nightly still requires the original anchors.
            run = subprocess.run([sys.executable, TOOLS / "host-asm.py", root], capture_output=True)
            self.assertNotEqual(run.returncode, 0)

    def test_cranelift_version_must_be_unambiguous(self):
        entry = '[[package]]\nname = "cranelift-codegen"\nversion = "0.135.0"\n'
        self.assertEqual(PROBE["version"](entry), "0.135.0")
        with self.assertRaises(SystemExit):
            PROBE["version"](entry + entry)


if __name__ == "__main__":
    unittest.main()
