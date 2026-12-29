"""Compare every pair of integer casts through Quick with an LLVM control."""
import itertools
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_hosted import NIGHTLY, PLUGIN

TYPES = [sign + str(width) for width in (8, 16, 32, 64) for sign in "iu"]
CHAINS = list(itertools.product(TYPES, repeat=3))


def fixture():
    leaves, calls = [], []
    for i, (source, intermediate, target) in enumerate(CHAINS):
        leaves.append(f"#[inline(never)] fn f{i}(x:{source})->{target} {{"
                      f"x as {intermediate} as {target} }}")
        calls.append(f"f{i}(x as {source}) as u64")
    return "\n".join(leaves) + """
fn main() {
    for n in 0..64 {
        let bit = 1u64 << n;
        for value in [bit, !bit, bit-1] {
            let x = std::hint::black_box(value);
            let row = [""" + ",".join(calls) + """];
            for value in row { println!("{value}"); }
        }
    }
}
"""


@unittest.skipUnless(PLUGIN.is_file() and os.getenv("RUSTLE_SYSROOT")
                     and os.getenv("RUSTLE_MIR_ADAPTER"), "build the backend, adapter and sysroot")
class CastMatrix(unittest.TestCase):
    def test_intermediate_width_and_signedness(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "main.rs").write_text(fixture())
            for opt in (0, 3):
                with self.subTest(opt=opt):
                    control = self.run_build(root, opt, False)
                    actual = self.run_build(root, opt, True)
                    self.assertEqual(len(control), 192 * len(CHAINS))
                    self.assertEqual(len(actual), len(control))
                    for index, (expected, result) in enumerate(zip(control, actual)):
                        if expected != result:
                            sample, chain = divmod(index, len(CHAINS))
                            self.fail(f"{CHAINS[chain]} sample {sample}: {expected} != {result}")

    def test_negation_and_unchecked_arithmetic(self):
        leaves, calls = [], []
        for ty in TYPES:
            if ty.startswith("i"):
                leaves.append(f"#[inline(never)] fn neg_{ty}(x:{ty})->{ty} {{ -x }}")
                calls.append(f"neg_{ty}(x as {ty}) as u64")
            for op in ("add", "sub", "mul"):
                leaves.append(f"#[inline(never)] fn {op}_{ty}(x:{ty},y:{ty})->{ty} {{"
                              f" unsafe {{ x.unchecked_{op}(y) }} }}")
                # Keep every input in the defined domain, including i8.
                calls.append(f"{op}_{ty}((x % 8 + 4) as {ty}, (x % 4) as {ty}) as u64")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "main.rs").write_text("\n".join(leaves) + """
fn main() {
    for n in 0..64 {
        let bit = 1u64 << n;
        for x in std::hint::black_box([bit, !bit, bit-1]) {
            for result in [""" + ",".join(calls) + """] { println!("{result}"); }
        }
    }
}
""")
            for opt in (0, 3):
                with self.subTest(opt=opt):
                    baseline = self.run_build(root, opt, False, 0, "-Coverflow-checks=no")
                    result = self.run_build(root, opt, True, 4 if not opt else len(leaves),
                                            "-Coverflow-checks=no")
                    self.assertEqual(len(result), 192 * len(leaves))
                    self.assertEqual(result, baseline)

    def test_mixed_width_shifts(self):
        leaves, calls = [], []
        for i, (lhs, rhs, op) in enumerate(itertools.product(TYPES, TYPES, ("<<", ">>"))):
            leaves.append(f"#[inline(never)] fn s{i}(x:{lhs},y:{rhs})->{lhs} {{ x {op} y }}")
            calls.append(f"s{i}(x as {lhs}, y as {rhs}) as u64")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "main.rs").write_text("\n".join(leaves) + """
fn main() {
    for x in std::hint::black_box([0x8123_4567_89ab_cdefu64, 1, !0, 127]) {
        for y in std::hint::black_box([0u64, 1, 7, 8, 15, 16, 31, 32, 63, 64, 65, !0, !127]) {
            for result in [""" + ",".join(calls) + """] { println!("{result}"); }
        }
    }
}
""")
            for opt in (0, 3):
                with self.subTest(opt=opt):
                    baseline = self.run_build(root, opt, False, 0, "-Coverflow-checks=no")
                    result = self.run_build(root, opt, True, len(leaves), "-Coverflow-checks=no")
                    self.assertEqual(len(result), 52 * len(leaves))
                    self.assertEqual(baseline, result)

    def run_build(self, root, opt, quick, minimum=len(CHAINS), *flags):
        cmd = ["rustc", NIGHTLY, "--edition=2024", "main.rs", "-Cpanic=abort",
               f"-Copt-level={opt}", "-Cembed-bitcode=no", "-Clinker=gcc",
               "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd", "-o", "app", *flags]
        env = {k: v for k, v in os.environ.items() if not k.startswith("RUSTLE_")}
        if quick:
            env.update(RUSTLE_ENGINE="cranelift", RUSTLE_HOSTED="1", RUSTLE_TRACE="1",
                       RUSTLE_MIR_ADAPTER=str(Path(os.environ["RUSTLE_MIR_ADAPTER"]).resolve()))
            if os.getenv("RUSTLE_CLIF_BACKEND"):
                env["RUSTLE_CLIF_BACKEND"] = str(Path(os.environ["RUSTLE_CLIF_BACKEND"]).resolve())
            else:
                sysroot = subprocess.check_output(
                    ["rustc", NIGHTLY, "--print", "sysroot"], env=env, text=True).strip()
                backend, = Path(sysroot).glob(
                    "lib/rustlib/x86_64-unknown-linux-gnu/codegen-backends/librustc_codegen_cranelift*.so")
                env["RUSTLE_CLIF_BACKEND"] = str(backend)
            cmd += ["--sysroot", str(Path(os.environ["RUSTLE_SYSROOT"]).resolve()),
                    "-Zcodegen-backend=" + str(PLUGIN.resolve())]
        result = subprocess.run(cmd, cwd=root, env=env, text=True, capture_output=True, timeout=180)
        self.assertEqual(result.returncode, 0, "rustc failed" if env.get("CI") else result.stderr)
        if quick:
            stats, = [json.loads(s[8:]) for s in result.stderr.splitlines() if s.startswith("rustle: {")]
            self.assertEqual(stats["backend"], "cranelift")
            self.assertFalse(stats["llvm"] or stats["llvm_items"])
            self.assertGreaterEqual(stats["rattle_functions"], minimum)
        return subprocess.check_output([root / "app"], cwd=root, timeout=30).splitlines()
