"""Ohm target MIR and build dependencies never share a rustc-private ABI."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "bin/rustle-ohm-host"
TARGET = runpy.run_path(str(ROOT / "tools/audit-native.py"))["native_triple"]()


class OhmHost(unittest.TestCase):
    def test_bridge_does_not_use_host_passthrough(self):
        cli = runpy.run_path(str(ROOT / "bin/rustle-cli.py"))
        env = dict(RUSTLE_OHM_MIR="1", RUSTLE_ENGINE="direct")
        with tempfile.TemporaryDirectory() as tmp:
            metadata = json.dumps(dict(workspace_root=tmp, target_directory=tmp))
            with patch.dict(cli["plan"].__globals__,
                            dict(output=lambda *a, **kw: metadata, configure=lambda env: "probe")):
                cli["plan"]("build", [], env)
            self.assertTrue(Path(env["RUSTC_WRAPPER"]).samefile(ROOT / "bin/rustle-cli.py"))

    def test_opt_in_and_abi_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "toolchains/rustle"
            host, product = bundle / "host", bundle / "product"
            compiler = host / "bin/rustc"
            compiler.parent.mkdir(parents=True)
            version = f"host: {TARGET}\nCranelift version: test"
            compiler.write_text(f"""#!/bin/sh
case " $* " in
    *" -vV "*) echo '{version}' ;;
    *" --print "*) echo "$TEST_HOST" ;;
    *) printf '%s\\n' "$@" ;;
esac
""")
            compiler.chmod(0o755)
            backend = host / "lib/rustlib" / TARGET / "codegen-backends/librustc_codegen_cranelift.so"
            backend.parent.mkdir(parents=True)
            backend.write_bytes(b"clif")
            Path(str(backend) + ".rustc-version").write_text(version + "\n")
            sysroot = product / "sysroot"
            (sysroot / "lib/rustlib" / TARGET / "lib").mkdir(parents=True)
            (product / "librustc_codegen_rustle.so").write_bytes(b"RUSTLE_CLIF_V1\0\0")
            (sysroot / "rustle-sysroot.json").write_text(json.dumps(
                dict(version=version, backend="cranelift", target=TARGET, panic="unwind",
                     backend_sha256=hashlib.sha256(backend.read_bytes()).hexdigest())))
            env = dict(PATH=os.environ["PATH"], RUSTLE_WRAPPING="1", RUSTLE_OHM_MIR="1",
                       RUSTUP_HOME=tmp, TEST_HOST=str(host), RUSTLE_ENGINE="direct")
            wrappers = [ROOT / "bin/rustle-cli.py"]
            native = ROOT / "crates/cli/target/release/cargo-rustle"
            if native.is_file():
                wrappers.append(native)
            flags = ["--crate-name", "build_script_build", "--crate-type", "bin"]

            def invoke(*args):
                return subprocess.run(args, env=env, text=True, capture_output=True, timeout=15)

            for wrapper in wrappers:
                denial = invoke(wrapper, "false", *flags)
                self.assertNotEqual(denial.returncode, 0)
                self.assertIn("RUSTLE_OHM_HOST_TOOLCHAIN", denial.stderr)
                self.assertEqual(invoke(wrapper, "echo", "-vV").stdout, "-vV\n")
                mixed = invoke(wrapper, "false", *flags, "--print=link-args", "--emit=link")
                self.assertIn("RUSTLE_OHM_HOST_TOOLCHAIN", mixed.stderr)
            env["RUSTLE_OHM_HOST_TOOLCHAIN"] = "rustle"
            probe = invoke(HELPER, "--probe")
            self.assertEqual(probe.returncode, 0)
            env.update(RUSTLE_OHM_HOST_SPEC=probe.stdout.strip(), RUSTLE_OHM_HOST_WRAPPER=str(HELPER))
            for wrapper in wrappers:
                for kind in ("lib", "rlib", "bin"):
                    result = invoke(wrapper, "false", *flags[:-1], kind)
                    self.assertEqual(result.returncode, 0)
                    args = result.stdout.splitlines()
                    self.assertIn("-Zcodegen-backend=" + str(backend), args)
                    self.assertIn(str(sysroot), args)
                    self.assertIn("-Clinker-features=-lld", args)
                denied = invoke(wrapper, "false", *flags[:-1], "proc-macro")
                self.assertIn("compiler ABIs", denied.stderr)
                denied = invoke(wrapper, "false", *flags, "-Zcodegen-backend=llvm")
                self.assertIn("conflicting backend", denied.stderr)
            backend.write_bytes(b"wrong")
            self.assertNotEqual(invoke(HELPER, "--probe").returncode, 0)


if __name__ == "__main__":
    unittest.main()
