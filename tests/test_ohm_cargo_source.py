"""Offline checks for the detached Ohm Cargo source stage."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
spec = importlib.util.spec_from_file_location("stage_ohm_cargo", TOOLS / "stage-ohm-cargo.py")
cargo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cargo)


class CargoSource(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "input"
        self.output = self.root / "cargo"
        self.repo.mkdir()
        cargo.git(self.repo, "init", "--template=")
        (self.repo / "Cargo.toml").write_text("""
[package]
name = "cargo"
version = "0.101.0"
rust-version = "1.98"
[features]
default = ["http-transport-curl"]
ohm-defaults = ["dep:mimalloc", "dep:object", "dep:toml-spanner"]
""")
        (self.repo / "Cargo.lock").write_text("""
version = 4
[[package]]
name = "cargo"
version = "0.101.0"
""")
        (self.repo / "alias").symlink_to("Cargo.toml")
        cargo.git(self.repo, "add", ".")
        cargo.git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@invalid",
                  "commit", "-m", "Fixture")
        self.sha = cargo.git(self.repo, "rev-parse", "HEAD")
        override = patch.multiple(cargo, REVISION=self.sha,
                                  TREE=cargo.git(self.repo, "rev-parse", "HEAD^{tree}"),
                                  LOCK=cargo.git(self.repo, "rev-parse", "HEAD:Cargo.lock"))
        override.start()
        self.addCleanup(override.stop)

    def test_clean_snapshot_and_archive_version(self):
        (self.repo / "Cargo.lock").write_text("uncommitted")
        (self.repo / "extra").touch()
        cargo.stage(self.output, self.repo)
        self.assertFalse((self.output / ".git").exists())
        self.assertFalse((self.output / "extra").exists())
        self.assertTrue((self.output / "alias").is_symlink())
        info = (self.output / "git-commit-info").read_text().splitlines()
        self.assertEqual(info[:2], [self.sha, self.sha[:9]])
        self.assertEqual(info[2], cargo.git(self.repo, "show", "-s", "--format=%cs", "HEAD"))
        with self.assertRaisesRegex(SystemExit, "new output"):
            cargo.stage(self.output, self.repo)

    def test_mismatch_does_not_publish(self):
        for field in ("TREE", "LOCK"):
            with self.subTest(field=field), patch.object(cargo, field, "0" * 40):
                with self.assertRaisesRegex(SystemExit, "mismatch"):
                    cargo.stage(self.output, self.repo)
                self.assertFalse(self.output.exists())

    def test_compiler_gitlink_must_match(self):
        cargo.git(self.repo, "update-index", "--add", "--cacheinfo",
                  f"160000,{self.sha},src/tools/cargo")
        rust_tree = cargo.git(self.repo, "write-tree")
        with patch("runpy.run_path", return_value={"REVISION": rust_tree}):
            cargo.stage(self.output, self.repo, self.repo)
        with patch("runpy.run_path", return_value={"REVISION": self.sha}):
            with self.assertRaisesRegex(SystemExit, "gitlink mismatch"):
                cargo.stage(self.root / "other", self.repo, self.repo)

    def test_reject_unverified_sources(self):
        with (self.repo / "Cargo.lock").open("a") as lock:
            lock.write('[[package]]\nname = "unknown"\nversion = "1"\nsource = "git+example"\n')
        with self.assertRaisesRegex(SystemExit, "crates.io"):
            cargo.check_inputs(self.repo)


if __name__ == "__main__":
    unittest.main()
