"""Differential checks for calls between LLVM Rust code and scalar Quick leaves."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_hosted import NIGHTLY, PLUGIN as BACKEND, requires_llvm

ADAPTER = os.getenv("RUSTLE_MIR_ADAPTER")


def fixture():
    # Cover all six integer argument registers and each integer return width.
    # Noncommuting expressions expose swapped argument order. The LLVM caller
    # consumes the values through std formatting so narrow returns are observed.
    declarations, calls = [], []

    def leaf(name, signature, expression, arguments):
        declarations.append(f"#[inline(never)] fn {name}{signature} {{ {expression} }}")
        calls.append(f'println!("{name} {{}}", {name}({arguments}));')

    for width in (8, 16, 32, 64):
        for ty in (f"i{width}", f"u{width}"):
            a, b = f"x as {ty}", f"y as {ty}"
            pair = f"{a}, {b}"
            leaf("flip_" + ty, f"(a:{ty})->{ty}", "!a ^ 37", a)
            leaf("lt_" + ty, f"(a:{ty},b:{ty})->bool", "a < b", pair)
            leaf("math_" + ty, f"(a:{ty},b:{ty},c:{ty})->{ty}", "a * b - (c + 3)",
                 f"{pair}, z as {ty}")
            leaf("cast_" + ty, f"(a:{ty})->i64", "a as i64", a)
            leaf("narrow_" + ty, f"(a:u64)->{ty}", f"a as {ty}", "x")
        leaf(f"switch_i{width}", f"(a:i{width})->u8",
             "match a { -7 => 4, -1 => 1, 0 => 3, 45 => 2, _ => 17 }", f"x as i{width}")

    # An ABI return can mask missing truncation. Observe the intermediate
    # value through another cast or a comparison inside the Quick leaf.
    leaf("sign_after_narrow", "(a:u64)->i64", "a as i8 as i64", "x")
    leaf("compare_after_narrow", "(a:u64)->bool", "(a as u8) < 1", "x")
    leaf("widen_unsigned", "(a:i8)->u64", "a as u16 as u64", "x as i8")
    leaf("reinterpret_signed", "(a:u8)->i64", "a as i8 as i64", "x as u8")
    leaf("reinterpret_unsigned", "(a:i16)->u64", "a as u16 as u64", "x as i16")
    leaf("choose", "(flag:bool,x:u8,y:i16,k:i32)->i64",
         "if flag { (x as i64) - (y as i64) } else { (k as i64) ^ -7 }",
         "x & 1 == 1, x as u8, y as i16, z as i32")
    leaf("boolean", "(a:bool,b:u8,c:i8,d:bool,e:i64)->bool",
         "(a ^ d) & ((b as i64 - c as i64) >= e)",
         "x == 0, x as u8, y as i8, z > y, y as i64")
    leaf("six", "(a:i8,b:u16,c:i32,d:i64,e:u8,f:bool)->u64",
         "((a as u64) + (b as u64) - (c as u64) * 7) ^ (d as u64) ^ ((e as u64) + (f as u64))",
         "x as i8, y as u16, z as i32, x as i64, z as u8, y & 1 != 0")
    return "\n".join(declarations) + """
fn main() {
    let mut samples: Vec<u64> = vec![0, 1, 45, 127, 128, 255, 256, 32767, 32768, 65535,
        1 << 31, 1 << 32, 1 << 63, u64::MAX, -7i64 as u64, 0xfedcba9876543210];
    for i in 0..64 { samples.push((i as u64).wrapping_mul(0x9e3779b97f4a7c15)); }
    for value in samples {
        let x = std::hint::black_box(value);
        let y = std::hint::black_box(x.rotate_left(19) ^ 0xa301fe0990487ba8);
        let z = std::hint::black_box(!x.rotate_right(13));
""" + "\n".join(calls) + "\n    }\n}\n"


@unittest.skipUnless(ADAPTER and BACKEND.is_file(), "build Rustle backend and adapter")
@requires_llvm
class MixedAbi(unittest.TestCase):
    def run_fixture(self, folder, optimization, hosted):
        env = {k: v for k, v in os.environ.items() if not k.startswith("RUSTLE_")}
        cmd = ["rustc", NIGHTLY, "--edition=2024", "main.rs", "-Csymbol-mangling-version=v0",
               "-Clto=off", "-Ccodegen-units=1", "-Coverflow-checks=no", f"-Copt-level={optimization}",
               "-o", "app"]
        if hosted:
            env.update(RUSTLE_HOSTED="1", RUSTLE_TRACE="1",
                       RUSTLE_MIR_ADAPTER=str(Path(ADAPTER).resolve()))
            cmd.append("-Zcodegen-backend=" + str(BACKEND.resolve()))
        build = subprocess.run(cmd, cwd=folder, env=env, capture_output=True, timeout=90, text=True)
        self.assertEqual(build.returncode, 0, "rustc failed" if env.get("CI") else build.stderr)
        if hosted:
            stats, = [json.loads(s[8:]) for s in build.stderr.splitlines() if s.startswith("rustle: {")]
            self.assertTrue(stats["hosted"] and stats["llvm"])
            self.assertGreater(stats["llvm_items"], 0)
            self.assertGreaterEqual(stats["rattle_functions"], 52)
        proc = subprocess.run([folder / "app"], cwd=folder, capture_output=True, timeout=20, text=True)
        self.assertEqual(proc.returncode, 0)
        return proc.stdout.splitlines()

    def test_scalar_leaves_match_llvm(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "main.rs").write_text(fixture())
            for optimization in (0, 3):
                with self.subTest(optimization=optimization):
                    expected = self.run_fixture(folder, optimization, False)
                    actual = self.run_fixture(folder, optimization, True)
                    self.assertEqual(len(expected), 80 * 52)
                    self.assertEqual(len(expected), len(actual))
                    for i, (lhs, rhs) in enumerate(zip(expected, actual)):
                        self.assertEqual(lhs, rhs, f"sample {i // 52}")
