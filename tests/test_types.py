"""Compile optimized Rust MIR through the real direct adapter."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
LIB = Path(os.environ.get("RUSTLE_BACKEND", ROOT / "crates/backend/target/debug/librustc_codegen_rustle.so"))
RATTLE = os.environ.get("RUSTLE_MIR_ADAPTER") or shutil.which("rustle-mir-adapter")
NIGHTLY = "+nightly-2026-11-13"
PREFIX = """#![no_std]
#![no_main]
#[panic_handler] fn panic(_: &core::panic::PanicInfo<'_>) -> ! { %s }
"""


@unittest.skipUnless(LIB.is_file() and RATTLE, "build Rustle backend and direct adapter")
class Types(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.out = self.root / "sample"

    def compile(self, body, panic="loop {}", reject=None):
        graph = self.root / "graph.json"
        env = dict(os.environ, RUSTLE_ENGINE="direct", RUSTLE_MODE="oneshot",
                   RUSTLE_MIR_ADAPTER=str(RATTLE), RUSTLE_EXTENDED="1", RUSTLE_MIR_OUT=str(graph))
        proc = subprocess.run(["rustc", NIGHTLY, "-Zmir-opt-level=4", "-Cpanic=abort",
                               f"-Zcodegen-backend={LIB}", "-o", self.out, "-"],
                              text=True, input=PREFIX % panic + body, capture_output=True, env=env, timeout=30)
        if reject:
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(reject, proc.stderr)
            self.assertFalse(self.out.exists())
            return
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(graph.read_text())["functions"]

    def run_code(self):
        return subprocess.run([self.out], cwd=self.root, timeout=5).returncode

    def test_shared_struct_and_array(self):
        graph = self.compile("""
            struct Pair { a: u8, b: bool, c: u8 }
            #[inline(never)] fn pair(v: &Pair) -> u8 { if v.b {v.a ^ v.c} else {0} }
            #[inline(never)] fn arr(a: [u8; 3]) -> u8 { a[0] ^ a[2] }
            pub fn entry() -> u8 {
                let x = arr([41, 0, 1]);
                pair(&Pair { a:x, b:true, c:2 })
            }
        """)
        self.assertEqual(sorted(f["args"] for f in graph.values()), [0, 3, 3])
        self.assertEqual(self.run_code(), 42)

    def test_enum_core_closure(self):
        graph = self.compile("""
            enum State { Idle, Hot(u8), Cold(u8) }
            #[inline(never)] fn state(s: State) -> u8 {
                match s { State::Idle=>0, State::Hot(x)=>x, State::Cold(y)=>!y }
            }
            #[inline(never)] fn opt(s: Option<u8>) -> u8 {s.unwrap_or(2)}
            #[inline(never)] fn apply(x:u8) -> u8 { let f = |y:u8| y ^ x; f(1) }
            pub fn entry() -> u8 {
                let v = state(State::Hot(41));
                apply(opt(Some(v))) ^ opt(None) ^ state(State::Cold(255)) ^ state(State::Idle)
            }
        """)
        self.assertEqual(len(graph), 4)
        self.assertEqual(self.run_code(), 42)

    def test_checked_and_indexed(self):
        self.compile("""
            #[inline(never)] fn arr(a:[u8;3], i:u8)->u8 { a[i as usize] }
            #[inline(never)] fn plus(x:u8)->u8 { x + 1 }
            pub fn entry()->u8 { arr([41,42,43],plus(0)) }
        """)
        self.assertEqual(self.run_code(), 42)

    def test_custom_panic_rejected(self):
        self.compile("""
            #[inline(never)] fn plus(x:u8)->u8 { x + 1 }
            pub fn entry()->u8 { plus(255) }
        """, panic='unsafe {core::arch::asm!("nop",options(noreturn))}', reject="custom panic handler")

    def test_pointer_observation_rejected(self):
        self.compile("""
            #[inline(never)] fn observe(x:&u8)->u8 { x as *const u8 as usize as u8 }
            pub fn entry()->u8 { let x=2; observe(&x) }
        """, reject="Rustle: unsupported")

    def test_non_escaping_drop(self):
        self.compile("""
            struct Trace<'a>(&'a mut u8);
            impl Drop for Trace<'_> {
                fn drop(&mut self) { *self.0 ^= 2 }
            }
            #[inline(never)] fn update(mut x:u8)->u8 { {let _guard=Trace(&mut x);} x }
            pub fn entry()->u8 {update(40)}
        """)
        self.assertEqual(self.run_code(), 42)

    def test_overflow_and_bounds_trap(self):
        import signal
        for body in (
            "#[inline(never)] fn plus(x:u8)->u8{x+1} pub fn entry()->u8{plus(255)}",
            "#[inline(never)] fn minus(x:u8)->u8{x-1} pub fn entry()->u8{minus(0)}",
            "#[inline(never)] fn read(x:u8)->u8{ [1,2][x as usize] } pub fn entry()->u8{read(2)}",
        ):
            with self.subTest(body=body):
                self.compile(body, panic='unsafe {core::arch::asm!("ud2",options(noreturn))}')
                self.assertEqual(self.run_code(), -signal.SIGILL)

    def test_niche_and_explicit_discriminants(self):
        self.compile("""
            #[repr(u8)] enum E { Left = 40, Right = 221 }
            #[inline(never)] fn state(x:E)->u8 { x as u8 }
            #[inline(never)] fn flag(v:Option<bool>)->u8 {
                match v { Some(true)=>1, Some(false)=>2, None=>3 }
            }
            pub fn entry()->u8 {
                state(E::Left) ^ flag(Some(false)) ^ flag(Some(true)) ^ flag(None) ^ 2
            }
        """)
        self.assertEqual(self.run_code(), 42)

    def test_unsupported_representations(self):
        for body in (
            """use core::cell::UnsafeCell;
               #[inline(never)] fn f(x:&UnsafeCell<u8>)->u8 {unsafe{*x.get()}}
               pub fn entry()->u8{f(&UnsafeCell::new(42))}""",
            """#[inline(never)] fn f(x:&mut u8)->u8 {*x ^= 2; *x}
               pub fn entry()->u8{let mut x=40; f(&mut x)}""",
            """#[repr(u16)] enum E { A=1, B=257 }
               #[inline(never)] fn f(v:E)->u8 {match v {E::A=>1,E::B=>2}}
               pub fn entry()->u8{f(E::B)}""",
            """#[inline(never)] fn f(_: [[[(); 255]; 255]; 255])->u8 {42}
               pub fn entry()->u8{f([[[();255];255];255])}""",
            """#[inline(never)] fn f(x:u8)->u8 { (x as usize + 300) as u8 }
               pub fn entry()->u8{f(10)}""",
        ):
            with self.subTest(body=body):
                self.compile(body, reject="Rustle: unsupported")

    def test_dynamic_reads_against_llvm(self):
        # Keep dynamic indices in the MIR so the dispatch and its join must run.
        sample = """
            struct Pair(u8,bool);
            #[inline(never)] fn lookup(a:[u8;4],p:&Pair)->u8 {
                let first=a[p.0 as usize];
                let second=a[(p.0 ^ 3) as usize];
                if p.1 {first} else {second}
            }
            pub fn entry()->u8 {
                let i=INDEX;
                lookup([1,42,120,255],&Pair(i,i<2))
            }
        """
        for index in range(4):
            with self.subTest(index=index):
                body = sample.replace("INDEX", str(index))
                self.compile(body)
                oracle = self.root / "oracle"
                proc = subprocess.run(["rustc", NIGHTLY, "-Zmir-opt-level=4", "-Cpanic=abort",
                                       "-o", oracle, "-"], text=True, capture_output=True, timeout=30,
                                      input=body + "fn main(){std::process::exit(entry() as i32)}")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(self.run_code(), subprocess.run([oracle], timeout=5).returncode)
