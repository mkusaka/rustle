"""Exercise the isolated Ohm plugin staging path without downloading a compiler."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest


TOOLS = Path(__file__).resolve().parents[1] / "tools"
STAGE = TOOLS / "stage-ohm-plugin.py"


class OhmPlugin(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lock = self.root / "Cargo.lock"
        self.manifest = self.root / "Cargo.toml"
        self.manifest.write_text('[workspace]\nresolver="3"\n'
                                 'members=["compiler/rustc", "compiler/rustc_codegen_cranelift"]\n')
        shutil.copyfile(TOOLS / "ohm-host.lock", self.lock)
        packages = tomllib.loads(self.lock.read_text())["package"]
        self.compiler = self.root / "compiler"
        for package in packages:
            name = package["name"]
            if name.startswith("rustc_") and package["version"] == "0.0.0":
                crate = self.compiler / name
                crate.mkdir(parents=True)
                (crate / "Cargo.toml").write_text(f'[package]\nname="{name}"\nversion="0.0.0"\n')
        self.ssa = self.compiler / "rustc_codegen_ssa/Cargo.toml"
        with self.ssa.open("a") as manifest:
            manifest.write('[dependencies.object]\nversion="0.39.1"\n')
        clif = self.compiler / "rustc_codegen_cranelift/src"
        clif.mkdir(parents=True)
        (clif / "lib.rs").write_text(
            'println!("Cranelift version: {} (rustle-gnu-as-v1)", cranelift_codegen::VERSION);\n'
        )

    def stage(self):
        return subprocess.run([sys.executable, STAGE, self.root], capture_output=True, timeout=30)

    def test_paired_dependencies(self):
        original = tomllib.loads(self.lock.read_text())["package"]
        self.assertEqual(self.stage().returncode, 0)
        packages = tomllib.loads(self.lock.read_text())["package"]
        self.assertEqual(original, packages[:len(original)])
        self.assertEqual(len(packages), len(original) + 3)
        self.assertIn("rustle/backend", tomllib.loads(self.manifest.read_text())["workspace"]["members"])
        copies = self.root / "rustle"
        for crate in ("backend", "transport", "codegen"):
            folder = copies / crate
            data = tomllib.loads((folder / "Cargo.toml").read_text())
            name = data["package"]["name"]
            locked, = (p for p in packages if p["name"] == name)
            edges = set(data["dependencies"]) | set(data.get("dev-dependencies", {}))
            self.assertEqual(sorted(edges), locked["dependencies"])
            for section in ("dependencies", "dev-dependencies"):
                for dep, spec in data.get(section, {}).items():
                    package, = (p for p in packages if p["name"] == dep)
                    if isinstance(spec, dict) and "path" in spec:
                        destination = (folder / spec["path"]).resolve()
                        if dep.startswith("rustc_"):
                            self.assertEqual(destination, self.compiler / dep)
                        self.assertTrue((destination / "Cargo.toml").is_file())
                    else:
                        version = spec["version"] if isinstance(spec, dict) else spec
                        self.assertEqual(version, "=" + package["version"])
        backend = tomllib.loads((copies / "backend/Cargo.toml").read_text())
        self.assertNotIn("llvm", backend["features"])
        self.assertNotIn("rustc_codegen_llvm", backend["dependencies"])
        self.assertIn("rustc_ast", backend["dependencies"])
        self.assertIn("rustc_driver", backend["dependencies"])
        self.assertEqual(backend["dependencies"]["object"]["version"], "=0.39.1")
        for module in ("aggregate", "boxed"):
            body = (copies / "backend/src/lower" / f"{module}.rs").read_text()
            self.assertEqual(body.count("use rustc_middle::ty::consts::ConstExt;"), 1)
        stamp = (copies / "backend/build.rs").read_text()
        self.assertIn("Cranelift version: 0.135.0 (rustle-gnu-as-v1)", stamp)
        self.assertNotIn("Command::new", stamp)
        before = self.lock.read_bytes()
        self.assertNotEqual(self.stage().returncode, 0)
        self.assertEqual(self.lock.read_bytes(), before)

    def test_object_mismatch_leaves_workspace_pristine(self):
        self.ssa.write_text(self.ssa.read_text().replace("0.39.1", "0.40.0"))
        before = self.lock.read_bytes(), self.manifest.read_bytes()
        self.assertNotEqual(self.stage().returncode, 0)
        self.assertEqual((self.lock.read_bytes(), self.manifest.read_bytes()), before)
        self.assertFalse((self.root / "rustle").exists())


if __name__ == "__main__":
    unittest.main()
