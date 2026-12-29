import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch


LOCK = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/ohm-lock.py"))


def package(name, version, deps=(), checksum=None):
    result = f'[[package]]\nname = "{name}"\nversion = "{version}"\n'
    if checksum:
        result += f'source = "{LOCK["REGISTRY"]}"\nchecksum = "{checksum}"\n'
    return result + "dependencies = " + json.dumps(list(deps)) + "\n"


class OhmLock(unittest.TestCase):
    def setUp(self):
        self.root = (package("rustc-main", "0.0.0", ["rustc_driver"])
                     + package("rustc_driver", "0.0.0", ["shared", "gimli"])
                     + package("shared", "1.2.3", checksum="a" * 64)
                     + package("gimli", "0.34.0", checksum="b" * 64)
                     + package("unused", "9.0.0", checksum="c" * 64))
        self.backend = (package("rustc_codegen_cranelift", "0.1.0", ["shared", "gimli"])
                        + package("shared", "1.2.5", checksum="d" * 64)
                        + package("gimli", "0.33.0", checksum="e" * 64))
        self.seed, _ = LOCK["merge"](self.root, self.backend, ["rustc_driver"])
        self.metadata = {
            "packages": [{"id": n, "name": n} for n in (*LOCK["ROOTS"], "rustc_llvm")],
            "resolve": {"nodes": [{"id": n, "dependencies": []} for n in LOCK["ROOTS"]]},
        }

    def test_edges_and_checksums(self):
        LOCK["validate"](self.seed, self.seed)
        self.assertIn('"gimli 0.33.0"', self.seed)
        self.assertIn('"gimli 0.34.0"', self.seed)
        self.assertIn('"1.2.5"', self.seed)
        self.assertNotIn("1.2.3", self.seed)
        self.assertNotIn("unused", self.seed)
        reachable = {key[0] for key, _, _ in LOCK["edges"](self.seed, LOCK["CLIF"])}
        self.assertIn("rustc_driver", reachable)
        with self.assertRaises(SystemExit):
            LOCK["validate"](self.seed, self.seed.replace("d" * 64, "f" * 64))
        with self.assertRaises(SystemExit):
            LOCK["merge"](self.root, self.backend.replace("1.2.5", "1.2.3"), ["rustc_driver"])

    def test_cargo_must_accept_locked_result_offline(self):
        success = subprocess.CompletedProcess([], 0, stdout=json.dumps(self.metadata))
        with tempfile.TemporaryDirectory() as tmp, patch("subprocess.run", return_value=success) as run:
            result = LOCK["normalize"](Path(tmp), self.seed, "cargo")
            self.assertNotIn(tmp, result)
            first, second = run.call_args_list
            self.assertIn("--offline", first.args[0])
            self.assertNotIn("--locked", first.args[0])
            self.assertIn("--locked", second.args[0])
            self.assertIn("--offline", second.args[0])

    def test_locked_fetch_only_on_explicit_cache_miss(self):
        success = subprocess.CompletedProcess([], 0, stdout=json.dumps(self.metadata))
        missing = subprocess.CompletedProcess([], 101, stderr=b"no matching package named x")
        other = subprocess.CompletedProcess([], 101, stderr=b"could not parse manifest")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for first, fetch in [(missing, False), (other, True)]:
                with patch("subprocess.run", return_value=first) as run, self.assertRaises(SystemExit):
                    LOCK["normalize"](root, self.seed, "cargo", fetch=fetch)
                self.assertEqual(run.call_count, 1)
            with patch("subprocess.run", side_effect=[missing, success, success, success]) as run:
                LOCK["normalize"](root, self.seed, "cargo", fetch=True)
            commands = [call.args[0] for call in run.call_args_list]
            self.assertEqual([args[1] for args in commands], ["metadata", "fetch", "metadata", "metadata"])
            self.assertIn("--locked", commands[1])
            self.assertTrue(all("--offline" in args for args in commands if args[1] == "metadata"))
            with patch("subprocess.run", return_value=success) as run:
                LOCK["normalize"](root, self.seed, "cargo", fetch=True)
            self.assertEqual(run.call_count, 2)

    def test_vendoring_uses_disposable_config(self):
        import tomllib
        success = subprocess.CompletedProcess([], 0, stdout=json.dumps(self.metadata))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vendor = root / "vendor with spaces"
            vendor.mkdir()
            with patch("subprocess.run", return_value=success) as run:
                result = LOCK["normalize"](root, self.seed, "cargo", vendor=vendor)
            config = tomllib.loads((root / ".cargo/config.toml").read_text())["source"]
            self.assertEqual(config[config["crates-io"]["replace-with"]]["directory"], str(vendor.resolve()))
            self.assertNotIn(str(vendor), result)
            self.assertTrue(all("--offline" in call.args[0] for call in run.call_args_list))

    def test_reject_active_llvm_only(self):
        LOCK["active"](self.metadata)
        self.metadata["resolve"]["nodes"][0]["dependencies"].append("rustc_llvm")
        with self.assertRaisesRegex(SystemExit, "enabled an LLVM"):
            LOCK["active"](self.metadata)


if __name__ == "__main__":
    unittest.main()
