"""Check pinned library staging with small local fixtures, without network access."""
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch


TOOLS = Path(__file__).resolve().parents[1] / "tools"
STAGE = runpy.run_path(str(TOOLS / "stage-ohm-library.py"))


class OhmLibrary(unittest.TestCase):
    def test_git_tree_matches_git_with_submodule(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "library"
            src.mkdir()
            (src / "Cargo.lock").write_bytes(b"version = 4\n")
            (src / "core").mkdir()
            (src / "core/mod.rs").write_bytes(b"mod example;\n")
            (src / "core.sh").write_bytes(b"#!/bin/sh\n")
            (src / "core.sh").chmod(0o755)
            (src / "backtrace.rs").write_bytes(b"")
            git = ["git", "--git-dir", str(root / "repo"), "--work-tree", str(src)]
            subprocess.run(["git", "init", "--bare", "-q", root / "repo"], check=True)
            subprocess.run([*git, "add", "-f", "--all"], cwd=src, check=True)
            subprocess.run([*git, "update-index", "--add", "--cacheinfo",
                            "160000," + STAGE["BACKTRACE"] + ",backtrace"], cwd=src, check=True)
            expected = subprocess.check_output([*git, "write-tree"], cwd=src).decode().strip()
            self.assertEqual(STAGE["tree_id"](src, library=True).hex(), expected)
            (src / "Cargo.lock").write_bytes(b"changed")
            self.assertNotEqual(STAGE["tree_id"](src, library=True).hex(), expected)

    def test_fetch_checks_git_objects_before_checkout(self):
        commit = STAGE["BACKTRACE"].encode()
        tree = STAGE["BACKTRACE_TREE"].encode()
        for answers, ok in (([b"0" * 40], False), ([commit, b"0" * 40], False),
                            ([commit, tree], True)):
            with self.subTest(answers=answers), patch("subprocess.run") as run, \
                    patch("subprocess.check_output", side_effect=answers):
                if ok:
                    STAGE["fetch_backtrace"](Path("repo"))
                else:
                    with self.assertRaisesRegex(SystemExit, "Unexpected backtrace commit"):
                        STAGE["fetch_backtrace"](Path("repo"))
                fetch = run.call_args_list[1].args[0]
                self.assertIn("--depth=1", fetch)
                self.assertEqual(fetch[-1], STAGE["BACKTRACE"])
                self.assertEqual(any("checkout" in call.args[0] for call in run.call_args_list), ok)

    def test_local_backtrace_and_vendor_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "library"
            simd = Path("portable-simd/crates/core_simd/src/vendor/x86.rs")
            (src / simd).parent.mkdir(parents=True)
            (src / simd).write_text("mod simd;")
            (src / "sysroot").mkdir()
            (src / "sysroot/Cargo.toml").touch()
            (src / "Cargo.lock").touch()
            library_id = STAGE["tree_id"](src, library=True).hex()
            backtrace = src / "backtrace"
            (backtrace / "src").mkdir(parents=True)
            (backtrace / "src/lib.rs").write_text("mod trace;")
            trace_id = STAGE["tree_id"](backtrace).hex()
            (backtrace / ".git").write_text("gitdir: unused")
            copy = STAGE["copy_sources"]
            with patch.dict(copy.__globals__, LIBRARY=library_id, BACKTRACE_TREE=trace_id), \
                    patch("subprocess.run") as run:
                dst = root / "out"
                copy(src, dst, None, True)
                self.assertTrue((dst / simd).is_file())
                self.assertFalse((dst / "backtrace/.git").exists())
                (backtrace / "src/lib.rs").write_text("changed")
                with self.assertRaisesRegex(SystemExit, "backtrace tree"):
                    copy(src, root / "changed", None, True)
                run.assert_not_called()

    def test_locked_offline_vendor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            checksum = hashlib.sha256(b"archive").hexdigest()
            (root / "Cargo.lock").write_text(
                'version = 4\n[[package]]\nname = "probe"\nversion = "1.2.3"\n'
                f'source = "{STAGE["REGISTRY"]}"\nchecksum = "{checksum}"\n')
            crate = root / "vendor/probe-1.2.3"
            crate.mkdir(parents=True)
            (crate / "Cargo.toml").touch()
            info = crate / ".cargo-checksum.json"
            info.write_text(json.dumps({"package": checksum}))
            with patch("subprocess.run") as run:
                STAGE["vendor"](root, "cargo", False)
                self.assertEqual(run.call_count, 2)
                for call in run.call_args_list:
                    self.assertIn("--locked", call.args[0])
                    self.assertIn("--offline", call.args[0])
                self.assertIn('directory = "vendor"', (root / ".cargo/config.toml").read_text())
                info.write_text('{"package":"mismatch"}')
                with self.assertRaisesRegex(SystemExit, "Unexpected vendored crate"):
                    STAGE["vendor"](root, "cargo", False)


if __name__ == "__main__":
    unittest.main()
