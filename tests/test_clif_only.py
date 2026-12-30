"""Check Cranelift-only launch decisions without needing a compiler or adapter."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "crates/cli/target/release/cargo-rustle"
PYTHON = ROOT / "bin/rustle-cli.py"
TARGET = "x86_64-unknown-linux-gnu"


class ClifOnly(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name).resolve()
        tools = root / "bin"
        tools.mkdir()
        version = f"rustc fixture\nhost: {TARGET}\nCranelift version: fixture\n"
        (root / "version").write_text(version)
        (root / "Cargo.toml").write_text('[package]\nname="fixture"\nversion="0.1.0"\n')
        (root / "metadata").write_text(json.dumps({
            "workspace_root": str(root), "target_directory": str(root / "target"),
            "packages": [], "workspace_default_members": [],
        }))
        component = root / "lib/rustlib" / TARGET / "codegen-backends/librustc_codegen_cranelift.so"
        component.parent.mkdir(parents=True)
        component.touch()
        plugin = root / "rustle.so"
        plugin.write_bytes(b"RUSTLE_CLIF_V1\0\0RUSTLE_RUSTC_V1\0" + version.encode() + b"\0")
        for name, body in (
            ("rustc", 'case "$1" in -vV) cat version;; --print) pwd;; *) exit 93;; esac'),
            ("cargo", """case "$1" in
    -V) echo cargo;;
    metadata) cat metadata;;
    build)
        # Nested Cargo invocations must not inherit the outer cache locks.
        test -z "$CARGO_TARGET_DIR$CARGO_BUILD_BUILD_DIR" || exit 96
        printf '%s\\n' "$@" "$RUSTC_WRAPPER" "$RUSTLE_MIR_ADAPTER";;
    *) exit 94;;
esac"""),
            ("rustle-mir-adapter", "exit 95"),
        ):
            path = tools / name
            path.write_text("#!/bin/sh\n" + body + "\n")
            path.chmod(0o755)
        self.env = dict(HOME=str(root), PATH=str(tools) + os.pathsep + os.environ["PATH"],
                        CARGO=str(tools / "cargo"), RUSTLE_ROOT=str(ROOT),
                        RUSTLE_BACKEND=str(plugin), RUSTLE_ENGINE="cranelift")

    def check_launcher(self, launcher):
        def launch(ok=True, **changes):
            result = subprocess.run([launcher, "rustle", "build"], cwd=self.root, timeout=20,
                                    env={**self.env, **changes}, capture_output=True, text=True)
            self.assertEqual(result.returncode == 0, ok, "unexpected Rustle launch status")
            if not ok:
                self.assertIn("RUSTLE_CLIF_ONLY", result.stderr)
                return None
            *args, wrapper, adapter = result.stdout.splitlines()
            self.assertEqual(args.count("--target-dir"), 1)
            directory = args[args.index("--target-dir") + 1]
            self.assertEqual(Path(directory).parent, self.root / "target/rustle")
            self.assertIn("--config=build.build-dir=" + json.dumps(directory, ensure_ascii=False), args)
            self.assertTrue(Path(wrapper).samefile(launcher))
            return directory, adapter

        default = launch()
        self.assertEqual(default, launch(RUSTLE_CLIF_ONLY="0"))
        self.assertEqual(default[1], str(self.root / "bin/rustle-mir-adapter"))
        only = launch(RUSTLE_CLIF_ONLY="1")
        self.assertEqual(only[1], "")
        self.assertNotEqual(default[0], only[0])
        self.assertEqual(only, launch(RUSTLE_CLIF_ONLY="1"))
        launch(False, RUSTLE_CLIF_ONLY="yes")
        launch(False, RUSTLE_CLIF_ONLY="1", RUSTLE_MIR_ADAPTER="")
        launch(False, RUSTLE_CLIF_ONLY="1", RUSTLE_MIR_ADAPTER=default[1])
        launch(False, RUSTLE_CLIF_ONLY="1", RUSTLE_ENGINE="rattle")
        # A [env] entry in Cargo config can add an adapter after planning.
        env = dict(self.env, RUSTLE_WRAPPING="1", RUSTLE_CLIF_ONLY="1",
                   RUSTLE_MIR_ADAPTER=default[1])
        job = subprocess.run([launcher, "rustc", "-vV"], env=env, cwd=self.root,
                             text=True, capture_output=True, timeout=10)
        self.assertNotEqual(job.returncode, 0)
        self.assertIn("RUSTLE_CLIF_ONLY", job.stderr)

    def test_python(self):
        self.check_launcher(PYTHON)

    @unittest.skipUnless(NATIVE.is_file(), "build the native CLI first")
    def test_native(self):
        self.check_launcher(NATIVE)


if __name__ == "__main__":
    unittest.main()
