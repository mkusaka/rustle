"""Exercise Ohm's rustc directly. Ohm Cargo with a Rustle host is a different path."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "crates/cli/target/release/cargo-rustle"
TRIPLE = runpy.run_path(str(ROOT / "tools/audit-native.py"))["native_triple"]()


class OhmCompiler(unittest.TestCase):
    def test_release_mir_scalars(self):
        convert = runpy.run_path(str(ROOT / "bin/rustle-ohm-mir"))["convert"]
        source = """fn entry() -> u8 {
    let mut _0: u8;
    let mut _1: u8;
    bb0: {
        StorageLive(_1);
        _1 = const u8::MAX;
        _0 = BitXor(copy _1, const u8::MIN);
        StorageDead(_1);
        return;
    }
}"""
        block, = convert(source)["functions"]["entry"]["blocks"]
        self.assertEqual(block, [["const", 2, 255], ["copy", 1, 2],
                                 ["const", 3, 0], ["xor", 0, 1, 3], ["return", 0]])
        for invalid in (source.replace("Dead(_1)", "Dead(_2)"),
                        source.replace("u8::MAX", "256_u8"),
                        source.replace("u8::MIN", "u16::MIN")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                convert(invalid)

    def unavailable(self, message):
        if os.getenv("RUSTLE_REQUIRE_OHM_LLVM_FREE") == "1":
            self.fail(message)
        self.skipTest(message)

    def test_ohm_rustc_mir_only(self):
        adapter = shutil.which(os.environ.get("RUSTLE_MIR_ADAPTER", "rustle-mir-adapter"))
        if not (adapter and NATIVE.is_file() and shutil.which("rustup")):
            self.unavailable("requires the native CLI, rustup and direct MIR adapter")
        locate = subprocess.run(["rustup", "which", "--toolchain", "ohm", "rustc"],
                                capture_output=True, text=True, timeout=30)
        if locate.returncode:
            self.unavailable("install the Ohm compiler")
        compiler = Path(locate.stdout.strip())
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("RUSTLE_", "RUSTC", "RUSTFLAGS", "CARGO_"))}
        env.update(RUSTLE_WRAPPING="1", RUSTLE_OHM_MIR="1", RUSTLE_ENGINE="direct",
                   RUSTLE_DRIVER=str(ROOT / "bin/rustle-driver"), RUSTLE_MIR_ADAPTER=adapter,
                   LD_LIBRARY_PATH=str(compiler.parents[1] / "lib"), OHM_COMPILER=str(compiler))
        probe = subprocess.run([compiler, "-vV"], env=env, capture_output=True, timeout=30)
        self.assertTrue(probe.returncode == 0 and b"(ohm-" in probe.stdout)
        self.assertTrue(b"host: " + TRIPLE.encode() in probe.stdout)
        # Invoke the two wrappers as Cargo does. Do not let Cargo, rustup or a
        # preactivated Rustle toolchain substitute a different compiler.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proxy = root / "compiler"
            proxy.write_text("""#!/bin/sh
set -eu
seen=no
for arg do
    case "$arg" in
        --emit=mir=*,dep-info=*) seen=yes ;;
        --emit*|*codegen-backend*|-o) exit 78 ;;
    esac
done
[ "$seen" = yes ]
: > called
export LD_DEBUG=libs LD_DEBUG_OUTPUT="$PWD/loader"
exec "$OHM_COMPILER" "$@"
""")
            proxy.chmod(0o700)
            source = (ROOT / "examples/ohm/src/main.rs").read_text()
            env["RUSTLE_MIR_OUT"] = str(root / "graph")
            for wrapper in (NATIVE, ROOT / "bin/rustle-cli.py"):
                for mask, expected in ((3, 42), (2, 43)):
                    with self.subTest(wrapper=wrapper.name, mask=mask):
                        for name in ("called", "app", "app.d", "graph"):
                            (root / name).unlink(missing_ok=True)
                        (root / "app.rs").write_text(source.replace("x ^ 3", f"x ^ {mask}"))
                        result = subprocess.run(
                            [wrapper, proxy, "--crate-name", "app", "--target", TRIPLE,
                             "--crate-type", "bin", "--edition=2021", "--emit=dep-info,link",
                             "--out-dir", root, "app.rs"],
                            env=env, cwd=root, capture_output=True, timeout=60)
                        self.assertEqual(result.returncode, 0, "Ohm compiler or direct adapter failed")
                        self.assertTrue((root / "called").exists())
                        self.assertTrue("app.rs" in (root / "app.d").read_text())
                        graph = json.loads((root / "graph").read_text())
                        self.assertEqual(set(graph["functions"]), {"entry", "choose"})
                        run = subprocess.run([root / "app"], capture_output=True, timeout=10)
                        self.assertEqual(run.returncode, expected)
            # Emitting only MIR does not imply an LLVM-free compiler process.
            loaded = {line.partition("calling init:")[2].strip().rsplit("/", 1)[-1]
                      for log in root.glob("loader.*")
                      for line in log.read_text(errors="replace").splitlines() if "calling init:" in line}
            llvm = any(name.startswith(("libLLVM", "librustc_codegen_llvm")) for name in loaded)
            status = "loaded" if llvm else ("not observed" if loaded else "no loader records")
            print(f"Ohm compiler dynamic LLVM dependency {status}", file=sys.stderr)
            if os.getenv("RUSTLE_REQUIRE_OHM_LLVM_FREE") == "1":
                self.assertTrue(loaded and not llvm, "Ohm compiler failed the dynamic LLVM check")


if __name__ == "__main__":
    unittest.main()
