"""Exercise installation-relative defaults for both CLI entry points."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "crates/cli/target/release/cargo-rustle"


class InstalledOhm(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = self.root = Path(tmp.name).resolve() / "moved"
        for name in ("rustle-cli.py", "rustle-driver", "rustle-rustdoc", "rustle-wrapper",
                     "selected/rustc", "selected/rustdoc"):
            path = root / "bin" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / "bin" / name, path)
        self.cli = runpy.run_path(str(root / "bin/rustle-cli.py"))
        target = self.cli["TARGET"]
        version = f"rustc 1.100.0-dev (ohm-test)\nhost: {target}\nCranelift version: 0.135.0"
        for name in ("cargo", "rustc"):
            tool = root / "bin" / name
            tool.write_text("#!/bin/sh\nif [ \"$1\" = --print ]; then dirname \"$(dirname \"$0\")\"; "
                            f"else echo '{version}'; fi\n")
            tool.chmod(0o755)
        self.plugin = root / "lib/rustle/librustc_codegen_rustle.so"
        self.plugin.parent.mkdir(parents=True)
        self.plugin.write_bytes(b"RUSTLE_CLIF_V1\0\0RUSTLE_RUSTC_V1\0" + version.encode() + b"\n\0")
        libs = root / "lib/rustlib" / target
        (libs / "lib").mkdir(parents=True)
        self.clif = libs / "codegen-backends/librustc_codegen_cranelift-test.so"
        self.clif.parent.mkdir()
        self.clif.write_bytes(b"compiler backend")
        Path(str(self.clif) + ".rustc-version").write_text(version + "\n")
        self.manifest = root / "rustle-sysroot.json"
        self.manifest.write_text(json.dumps(dict(version=version, target=target, panic="unwind",
                                                  backend="cranelift",
                                                  backend_sha256=hashlib.sha256(self.clif.read_bytes()).hexdigest())))

    def configure(self, **overrides):
        env = dict(PATH="/usr/bin:/bin", **overrides)
        self.cli["installed_defaults"](env)
        self.cli["configure"](env)
        return env

    def test_relocated_compiler_and_plugin(self):
        env = self.configure(RUSTLE_NATIVE_RUSTC="stale")
        self.assertNotIn("RUSTLE_NATIVE_RUSTC", env)
        self.assertEqual(env["RUSTLE_BACKEND"], str(self.plugin))
        self.assertEqual(env["RUSTLE_SYSROOT"], str(self.root))
        self.assertEqual(env["RUSTLE_CLIF_BACKEND"], str(self.clif))
        self.assertEqual(env["RUSTC"], str(self.root / "bin/rustc"))
        self.assertEqual(env["RUSTLE_CLIF_ONLY"], "1")
        adapter = str(self.root / "bin/rustc")
        self.assertNotIn("RUSTLE_CLIF_ONLY", self.configure(RUSTLE_MIR_ADAPTER=adapter))
        with self.assertRaisesRegex(self.cli["Error"], "conflicts with RUSTLE_MIR_ADAPTER"):
            self.configure(RUSTLE_MIR_ADAPTER=adapter, RUSTLE_CLIF_ONLY="1")
        explicit = self.root / "alternate.so"
        shutil.copy(self.plugin, explicit)
        self.assertEqual(self.configure(RUSTLE_BACKEND=str(explicit))["RUSTLE_BACKEND"], str(explicit))

    @unittest.skipUnless(NATIVE.is_file(), "build native CLI first")
    def test_native_build_script_and_probe_cache(self):
        root = self.root
        (root / "rustle").mkdir()
        (root / "home").mkdir(mode=0o700)
        (root / "Cargo.toml").write_text('[package]\nname="fixture"\nversion="0.1.0"\n')
        driver = root / "lib/librustc_driver.so"
        driver.write_bytes(b"driver")
        compiler = root / "bin/rustc"
        compiler.write_text("""#!/bin/bash
if [[ $1 == -vV || $2 == -vV ]]; then
    echo probe >>calls
    cat version
else
    printf '%s\\n' "$@"
fi
""")
        (root / "version").write_text(json.loads(self.manifest.read_bytes())["version"] + "\n")
        # Only the native wrapper may service the bare compiler request.
        (root / "bin/rustle-cli.py").write_text("#!/bin/sh\nexit 95\n")
        (root / "bin/cargo").write_text("#!/bin/sh\nexec rustc --print cfg\n")
        env = dict(PATH="/usr/bin:/bin", CARGO_HOME=str(root / "home"), RUSTLE_ROOT=str(root),
                   RUSTLE_NATIVE_RUSTC="stale")

        def launch():
            return subprocess.run([NATIVE, "test"], env=env, cwd=root, timeout=10,
                                  capture_output=True, text=True)

        def swap(path, old, new):
            original = path.stat()
            replacement = path.with_suffix(".new")
            changed = path.read_bytes().replace(old, new)
            self.assertEqual(len(changed), original.st_size)
            self.assertNotEqual(changed, path.read_bytes())
            replacement.write_bytes(changed)
            replacement.chmod(original.st_mode)
            os.utime(replacement, ns=(original.st_atime_ns, original.st_mtime_ns))
            replacement.replace(path)

        for _ in range(2):
            r = launch()
            self.assertEqual(r.returncode, 0)
            self.assertEqual(r.stdout.splitlines().count("-Zcodegen-backend=" + str(self.clif)), 1)
            self.assertEqual((root / "calls").read_text().splitlines(), ["probe"] * 2)

        for count, path, before, after in [(4, driver, b"driver", b"Driver"),
                                           (6, compiler, b"echo probe", b"echo Probe")]:
            swap(path, before, after)
            self.assertEqual(launch().returncode, 0)
            self.assertEqual(len((root / "calls").read_text().splitlines()), count)
        swap(self.clif, b"compiler", b"Compiler")
        self.assertIn("digest mismatch", launch().stderr)
        swap(self.plugin, b"ohm-test", b"ohm-fail")
        self.assertIn("backend/compiler mismatch", launch().stderr)

    def test_missing_plugin_and_invalid_overrides(self):
        for key in ("RUSTLE_BACKEND", "RUSTLE_SYSROOT", "RUSTLE_CLIF_BACKEND"):
            with self.subTest(key=key), self.assertRaises(self.cli["Error"]):
                self.configure(**{key: str(self.root / "missing")})
        self.plugin.unlink()
        with self.assertRaisesRegex(self.cli["Error"], "backend not built"):
            self.configure()

    def test_incomplete_install_does_not_skip_validation(self):
        self.clif.write_bytes(b"changed backend")
        with self.assertRaisesRegex(self.cli["Error"], "backend digest mismatch"):
            self.configure()
        self.manifest.unlink()
        with self.assertRaisesRegex(self.cli["Error"], "missing RUSTLE_SYSROOT"):
            self.configure()


if __name__ == "__main__":
    unittest.main()
