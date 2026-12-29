"""Relocation checks for the Python launcher and both rustdoc entry points."""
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
TARGET = "x86_64-unknown-linux-gnu"


class MovedRustdoc(unittest.TestCase):
    def test_packaged_compiler_and_doctest_forwarding(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = Path(tmp) / "original"
            tools = original / "bin"
            (tools / "selected").mkdir(parents=True)
            for file in ("rustle-cli.py", "rustle-rustdoc", "selected/rustdoc", "selected/rustc"):
                shutil.copy2(ROOT / "bin" / file, tools / file)

            def script(path, body):
                path.write_text("#!/bin/sh\n" + body + "\n")
                path.chmod(0o755)

            # Only the portable compiler identifies the expected sysroot.
            version = f"host: {TARGET}\nCranelift version: test"
            script(tools / "cargo", "echo 'cargo test'")
            script(tools / "rustc", 'if [ "$1" = --print ]; then dirname "$(dirname "$0")"; '
                   f"else echo '{version}'; fi")
            script(tools / "rustdoc", 'printf "%s\\0" "$@"')
            for name in ("rustle-wrapper", "rustle-driver"):
                script(tools / name, "exit 90")
            guard = Path(tmp) / "guard"
            guard.mkdir()
            for name in ("rustup", "cargo", "rustc", "rustdoc", "stale-launcher"):
                script(guard / name, "exit 91")

            # Model the binary identifiers and manifest consumed by configure().
            plugin = original / "lib/rustle/librustc_codegen_rustle.so"
            plugin.parent.mkdir(parents=True)
            plugin.write_bytes(b"RUSTLE_RUSTC_V1\0" + version.encode() + b"\n\0RUSTLE_CLIF_V1\0\0")
            libs = original / "lib/rustlib" / TARGET
            (libs / "lib").mkdir(parents=True)
            backend = libs / "codegen-backends/librustc_codegen_cranelift.so"
            backend.parent.mkdir()
            backend.write_bytes(b"test backend")
            (original / "rustle-sysroot.json").write_text(json.dumps(dict(
                version=version, target=TARGET, backend="cranelift", panic="abort",
                backend_sha256=hashlib.sha256(backend.read_bytes()).hexdigest())))

            root = original.rename(Path(tmp) / "moved package")
            cli = runpy.run_path(str(root / "bin/rustle-cli.py"))
            for inherited in (False, True):
                with self.subTest(inherited=inherited):
                    env = dict(PATH=str(guard) + os.pathsep + os.environ["PATH"],
                               LD_LIBRARY_PATH=str(original / "lib"),
                               RUSTLE_NATIVE_RUSTDOC=str(guard / "stale-launcher"))
                    if inherited:
                        env.update(CARGO=str(root / "bin/cargo"), RUSTUP_TOOLCHAIN="stable",
                                   RUSTUP_TOOLCHAIN_SOURCE="default")
                    cli["installed_defaults"](env)
                    cli["configure"](env)
                    env["RUSTLE_WRAPPING"] = "1"
                    self.assertEqual(env["RUSTC"], str(root / "bin/rustc"))
                    self.assertEqual(env["LD_LIBRARY_PATH"].split(os.pathsep),
                                     [str(root / "lib"), str(original / "lib")])
                    self.assertEqual(env["RUSTLE_REAL_RUSTDOC"], str(root / "bin/rustdoc"))
                    for tool in (env["RUSTDOC"], "rustdoc"):
                        args = subprocess.check_output(
                            [tool, "--test", "a file.rs", "--doctest-build-arg=--cfg=check"],
                            env=env, timeout=10).decode().split("\0")
                        self.assertEqual(args[:3], [
                            "-Zcodegen-backend=" + str(root / backend.relative_to(original)),
                            "--sysroot", str(root)])
                        self.assertIn("--doctest-build-arg=--cfg=check", args)
                        self.assertIn("-Clink-arg=-fuse-ld=bfd", args)
