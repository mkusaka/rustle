"""Mutable Rust MIR must preserve visible writes on the Rattle path."""
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import unittest

from test_types import LIB, NIGHTLY, PREFIX, RATTLE


@unittest.skipUnless(LIB.is_file() and RATTLE, "build the nightly backend and direct adapter")
class Mutable(unittest.TestCase):
    def compare(self, code, expected, *, reject=None, release=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "app.rs").write_text(PREFIX % 'unsafe { core::arch::asm!("ud2", options(noreturn)) }' + code)
            env = {k: v for k, v in os.environ.items() if not k.startswith("RUSTLE_")}
            env.update(RUSTLE_ENGINE="o3" if release else "direct", RUSTLE_EXTENDED="1",
                       RUSTLE_MIR_ADAPTER=str(RATTLE), RUSTLE_MIR_OUT="graph.json")
            cmd = ["rustc", NIGHTLY, "-Cpanic=abort", "-Zmir-opt-level=4", "-Coverflow-checks=yes"]
            rustle = subprocess.run([*cmd, "-Zcodegen-backend=" + str(LIB.resolve()),
                                     "-o", "app", "app.rs"], env=env, cwd=root,
                                    capture_output=True, text=True, timeout=30)
            if reject:
                self.assertNotEqual(rustle.returncode, 0)
                self.assertTrue(reject in rustle.stderr, "missing rejection diagnostic")
                self.assertFalse((root / "app").exists())
                return
            self.assertEqual(rustle.returncode, 0, "Rustle failed" if os.getenv("CI") else rustle.stderr)
            llvm = subprocess.run([*cmd, "-o", "oracle", "-"], cwd=root, text=True,
                                  input=code + "\nfn main() { std::process::exit(entry() as i32) }",
                                  capture_output=True, timeout=30)
            self.assertEqual(llvm.returncode, 0, "LLVM failed" if os.getenv("CI") else llvm.stderr)
            result = subprocess.run([root / "app"], cwd=root, timeout=5).returncode
            self.assertEqual(result, expected)
            if expected >= 0:
                self.assertEqual(result, subprocess.run([root / "oracle"], timeout=5).returncode)
            return json.loads((root / "graph.json").read_text())["functions"]

    def test_nested_borrows_and_return_values(self):
        code = """
            #[inline(never)] fn bump(x: &mut u8) { *x += 1; }
            #[inline(never)] fn change(x: &mut u8, y: &mut u8) -> u8 {
                let old = *x;
                *x = *y;
                *y = old;
                if *y > 9 { bump(y); }
                old
            }
            pub fn entry() -> u8 {
                let (mut a, mut b) = (40, 43);
                let old = change(&mut a, &mut b);
                old ^ a ^ b
            }
        """
        for release in (False, True):
            graph = self.compare(code, 42, release=release)
            self.assertEqual(set(graph), {"entry"})

    def test_field_alias_and_method(self):
        self.compare("""
            struct Pair { value: u8, changed: bool }
            impl Pair {
                #[inline(never)] fn update(&mut self, bit: u8) {
                    self.value ^= bit;
                    self.changed = !self.changed;
                }
            }
            #[inline(never)] fn adjust(x: &mut u8) { *x ^= 1; }
            pub fn entry() -> u8 {
                let mut p = Pair { value: 41, changed: false };
                p.update(2);
                adjust(&mut p.value);
                if p.changed {p.value} else {0}
            }
        """, 42)

    def test_generic_and_loop(self):
        self.compare("""
            #[inline(never)] fn put<T: Copy>(x:&mut T, v:T) { *x=v; }
            #[inline(never)] fn repeat(x:&mut u8, mut n:u8) {
                while n != 0 { *x ^= n; n -= 1; }
            }
            pub fn entry()->u8 {
                let (mut a,mut b)=(0u8,false);
                put(&mut a, 43);
                put(&mut b, true);
                if b { repeat(&mut a, 1); }
                a
            }
        """, 42)

    def test_array_write(self):
        for index in (0, 1, 2, 3):
            self.compare("""
                #[inline(never)] fn update(a: &mut [u8; 3], i: u8) -> u8 {
                    a[i as usize] ^= 2;
                    a[i as usize]
                }
                pub fn entry() -> u8 {
                    let mut a = [0, 40, 1];
                    let v = update(&mut a, INDEX);
                    v ^ a[1]
                }
            """.replace("INDEX", str(index)), (42, 0, 43, -signal.SIGILL)[index])

    def test_reject_escape_and_rebinding(self):
        for body in (
            """#[inline(never)] fn borrow(x:&mut u8)->&mut u8{x}
               pub fn entry()->u8{let mut x=40; *borrow(&mut x) ^= 2; x}""",
            """#[inline(never)] fn write(x:&mut u8,y:&mut u8,b:bool){
                   let p = if b {x} else {y}; *p ^= 2;
               }
               pub fn entry()->u8 { let(mut x,mut y)=(40,20); write(&mut x,&mut y,true); x^y }""",
            """#[inline(never)] fn rec(x:&mut u8){ if *x != 0 { *x-=1; rec(x); } }
               pub fn entry()->u8{let mut x=4; rec(&mut x); x}""",
        ):
            with self.subTest(body=body):
                self.compare(body, 0, reject="Rustle: unsupported")
